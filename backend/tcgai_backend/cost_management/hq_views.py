"""Verity HQ -- the owner-facing Morning Glance.

HQ is the owner app from the HQ/Ops split spec (verity-engine
docs/product/verity-hq-ops-split-spec-2026-12-03.md): one screen, four
Verity products, one outcome each, readable in ten seconds. This module
is the whole backend of that surface in v1: the read endpoint
GET /api/cost/hq/morning_glance/, returning exactly what the glance
renders and nothing else, plus the write endpoint
POST /api/cost/hq/ingest_snapshot/, the machine-token transport by
which Verity-estate publishers record the outcome snapshots the
glance renders (its contract is pinned at the view below), plus the
policy-intent channel under /api/cost/hq/policy_intents/ -- the
store-and-forward path by which an owner asks their store's Shelf
estate to dry-run, apply or re-apply a pricing policy without HQ
gaining any connection to the estate (pinned at the views below) --
plus the policy-state read under /api/cost/hq/policy_state/, which
serves the estate publisher's latest "policy" snapshot (the current
policy versions and history the Prices page's editor seeds from) to
the store's own session, and to no one else.

The split spec's hard rules shape every choice here:

- **Outcomes only, at owner altitude.** The Shopper panel carries the
  accuracy headline score and its trend -- the spec's section 5 bridge:
  the same chat-weighted mean the internal dashboard and the accuracy
  feed compute (stats_views._eval_avg over month_utils.real_chats), so
  HQ can never drift from the score of record. Per-chat grades, judge
  justifications, rubric versions, grade distributions, token counts,
  per-conversation costs and model/provider detail are Ops content and
  are never selected, let alone returned.
- **Isolation.** Every number is scoped to ONE store (Chat.shop).
  Internal logins choose the store explicitly (?shop=) or, when
  exactly one store has data, by default; with several stores and no
  choice the endpoint returns the store list and asks the UI to pick
  -- it never blends stores into an aggregate. An owner account (a
  user with a StoreOwner mapping) is bound to exactly one store: it
  gets that store's glance, its payload's store list contains only
  that store, and a ?shop= naming another store is ignored.
- **Session login only.** The machine token (X-CostApp-Token) exists
  for Verity-internal server-to-server readers (AOP). An owner surface
  must not be reachable with it, so this view uses api_login_required,
  not api_login_or_token_required.
- **Honesty.** A panel is real data or an honest empty state, never a
  sample figure. Shopper outcomes are real: this app holds the chats
  and grades. Pulse and Shelf outcomes are produced in the Verity
  catalogue/pricing estate, which this app cannot read live, so they
  arrive as dated, sourced ProductOutcomeSnapshot records and render
  with their as-of date; a store/product with no snapshot returns
  status "not_running" with a plain message. Backoffice is parked and
  not running, so its panel is always the honest empty state in v1. The plan line follows the
  same rule: it prints only from a recorded StorePlan agreement for
  that store, and a store with none recorded keeps the honest
  "not recorded" line instead of a fee the app cannot verify.
"""

import json

from django.db.models import Count
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .api_auth import api_login_required, api_token_required
from .hq_intents import (
    IntentValidationError,
    create_policy_intent,
    outcome_from_flat_fields,
    record_intent_result,
    serialize_intent,
)
from .hq_snapshots import (
    SnapshotAlreadyExists,
    SnapshotValidationError,
    create_outcome_snapshot,
)
from .models import Chat, PolicyIntent, ProductOutcomeSnapshot, StorePlan
from .month_utils import (
    CONVERSATION_START_DATE,
    apply_shop_filter,
    conversation_count,
    current_month_start,
    month_iter,
    prev_month,
    real_chats,
)
from .stats_views import ACCURACY_ATTENTION_LINE, _chat_qs, _eval_avg


def _known_stores():
    """Stores (Chat.shop domains) with at least one real conversation.

    Unattributed rows (shop="") are not a store an owner can own, so
    they are excluded -- the same population get_shops offers the
    internal dashboard, minus the "Unknown" bucket.
    """
    rows = (
        real_chats(Chat.objects.filter(timestamp__gte=CONVERSATION_START_DATE))
        .exclude(shop="")
        .values("shop")
        .annotate(chat_count=Count("chat_id"))
        .order_by("-chat_count", "shop")
    )
    return [{"shop": r["shop"], "chat_count": r["chat_count"]} for r in rows]


def _month_scored_count(month_start, shops):
    return (
        _chat_qs(month_start, shops)
        .filter(evaluation_score__isnull=False)
        .count()
    )


def _shopper_outcome(shops):
    """(panel, attention) for the Shopper product, one store only.

    The panel never carries per-chat data: months are the finest grain
    an owner sees. Attention is the glance's single gentle item, or
    None -- at most one, by construction.
    """
    population = apply_shop_filter(real_chats(Chat.objects.all()), shops)
    total_conversations = population.count()

    trend = []
    first_seen = (
        population.filter(evaluation_score__isnull=False)
        .order_by("timestamp")
        .values_list("timestamp", flat=True)
        .first()
    )
    if first_seen is not None:
        first_month = first_seen.date().replace(day=1)
        for month_start in month_iter(first_month, current_month_start()):
            mean = _eval_avg(month_start, shops)
            if mean is None:
                continue
            trend.append(
                {
                    "month": f"{month_start:%Y-%m}",
                    "mean_score": mean,
                    "scored_chats": _month_scored_count(month_start, shops),
                }
            )

    this_month = current_month_start()
    conversations = {
        "this_month": conversation_count(this_month, shops),
        "last_month": conversation_count(prev_month(this_month), shops),
    }

    if trend:
        headline = trend[-1]
        previous = trend[-2] if len(trend) > 1 else None
        trend_delta = (
            round(headline["mean_score"] - previous["mean_score"], 1)
            if previous
            else None
        )
        panel = {
            "product": "Shopper",
            "status": "live",
            "headline_score": headline["mean_score"],
            "headline_month": headline["month"],
            "trend_delta": trend_delta,
            "trend": trend,
            "conversations": conversations,
        }
        attention = None
        if headline["mean_score"] < ACCURACY_ATTENTION_LINE:
            attention = {
                "kind": "score_below_line",
                "text": (
                    "Your assistant's latest score is below where we "
                    "want it -- Verity is already working on it."
                ),
            }
        return panel, attention

    if total_conversations:
        panel = {
            "product": "Shopper",
            "status": "no_scores_yet",
            "headline_score": None,
            "headline_month": None,
            "trend_delta": None,
            "trend": [],
            "conversations": conversations,
            "message": (
                "Your assistant is handling conversations -- its first "
                "scores are on the way."
            ),
        }
        attention = {
            "kind": "scores_pending",
            "text": "Your assistant is new here -- its first scores are on the way.",
        }
        return panel, attention

    panel = {
        "product": "Shopper",
        "status": "no_data",
        "headline_score": None,
        "headline_month": None,
        "trend_delta": None,
        "trend": [],
        "conversations": conversations,
        "message": "No conversations yet -- when shoppers start talking to your assistant, its score will appear here.",
    }
    return panel, None


def _not_running(product, message):
    return {"product": product, "status": "not_running", "message": message}


_PLAN_NOT_RECORDED = {
    "status": "not_recorded",
    "line": None,
    "message": "Your plan isn't recorded in HQ yet.",
}


def _plan_for(shop):
    """The plan line for one store, from its StorePlan record.

    The split spec gives the owner exactly one billing fact -- the plan
    as one plain line -- and it prints only from a recorded, verified
    agreement (StorePlan). A store with no record keeps the honest
    "not recorded" line; the endpoint never invents a fee.
    """
    if not shop:
        return dict(_PLAN_NOT_RECORDED)
    plan = StorePlan.objects.filter(shop=shop).first()
    if plan is None:
        return dict(_PLAN_NOT_RECORDED)
    if plan.price_cad == plan.price_cad.to_integral_value():
        price_text = str(int(plan.price_cad))
    else:
        price_text = f"{plan.price_cad:.2f}"
    return {
        "status": "recorded",
        "line": f"Your plan: {plan.plan_name} -- CA${price_text}/{plan.cadence}",
        "plan_name": plan.plan_name,
        "price_cad": str(plan.price_cad),
        "cadence": plan.cadence,
        "source": plan.source,
        "recorded_date": plan.recorded_date.isoformat(),
    }


_NOT_RUNNING_MESSAGES = {
    "pulse": (
        "Pulse isn't running for this store yet -- when it is, "
        "you'll see how complete and fresh your catalogue is here."
    ),
    "shelf": (
        "Shelf isn't setting prices for this store yet -- when it "
        "is, you'll see the prices it has applied here."
    ),
    "backoffice": (
        "Backoffice isn't running for this store yet -- when it is, "
        "you'll see the work it has taken off your plate here."
    ),
}

_PRODUCT_NAMES = {"pulse": "Pulse", "shelf": "Shelf", "backoffice": "Backoffice"}


def _product_panel(shop, product):
    """One non-Shopper product panel: measured snapshot or not-running.

    Pulse/Shelf outcomes are produced outside this app, so they arrive
    as dated ProductOutcomeSnapshot records; the panel renders the
    latest one WITH its as-of date and source. No snapshot for this
    store means the honest not-running panel -- never an invented or
    undated figure.
    """
    name = _PRODUCT_NAMES[product]
    if shop:
        snapshot = (
            ProductOutcomeSnapshot.objects.filter(shop=shop, product=product)
            .order_by("-as_of", "-id")
            .first()
        )
        if snapshot is not None:
            return {
                "product": name,
                "status": "measured",
                "as_of": snapshot.as_of.isoformat(),
                "source": snapshot.source,
                "metrics": snapshot.metrics,
            }
    return _not_running(name, _NOT_RUNNING_MESSAGES[product])


def _not_running_products(shop=None):
    return {
        "pulse": _product_panel(shop, "pulse"),
        "shelf": _product_panel(shop, "shelf"),
        "backoffice": _not_running(
            "Backoffice", _NOT_RUNNING_MESSAGES["backoffice"]
        ),
    }


def _owner_shop(request):
    """The store an owner account is bound to, or None for internal logins.

    A StoreOwner row is what makes a login an owner account (see the
    model). Owner accounts are flattened to their store on this
    surface: no picker, and a ?shop= naming another store never takes
    effect.
    """
    owner = getattr(request.user, "store_owner", None)
    return owner.shop if owner is not None else None


@api_login_required
def morning_glance(request):
    """GET /api/cost/hq/morning_glance/ -- the Verity HQ home screen.

    One store per glance. ?shop=<domain> selects the store; without it,
    the single store with data is used, several stores return
    needs_store_selection with the store list, and no stores at all
    returns the honest all-empty glance. An owner account (StoreOwner)
    skips all of that: it is bound to its store, and the store list in
    its payload contains only that store.
    """
    stores = _known_stores()
    requested = request.GET.get("shop") or None

    owner_shop = _owner_shop(request)
    if owner_shop:
        requested = owner_shop
        stores = [s for s in stores if s["shop"] == owner_shop]

    if requested:
        selected = requested
    elif len(stores) == 1:
        selected = stores[0]["shop"]
    elif not stores:
        selected = None
    else:
        return JsonResponse(
            {
                "generated_at": timezone.now().isoformat(),
                "needs_store_selection": True,
                "store": None,
                "stores": stores,
                "attention": None,
                "products": None,
                "plan": _plan_for(None),
            }
        )

    if selected is None:
        products = {
            "shopper": {
                "product": "Shopper",
                "status": "no_data",
                "headline_score": None,
                "headline_month": None,
                "trend_delta": None,
                "trend": [],
                "conversations": {"this_month": 0, "last_month": 0},
                "message": "No conversations yet -- when shoppers start talking to your assistant, its score will appear here.",
            },
            **_not_running_products(),
        }
        return JsonResponse(
            {
                "generated_at": timezone.now().isoformat(),
                "needs_store_selection": False,
                "store": None,
                "stores": stores,
                "attention": None,
                "products": products,
                "plan": _plan_for(None),
            }
        )

    shopper, attention = _shopper_outcome([selected])
    products = {"shopper": shopper, **_not_running_products(selected)}
    return JsonResponse(
        {
            "generated_at": timezone.now().isoformat(),
            "needs_store_selection": False,
            "store": selected,
            "stores": stores,
            "attention": attention,
            "products": products,
            "plan": _plan_for(selected),
        }
    )


def _is_known_shop(shop):
    """A store HQ already knows, per the ingest contract.

    Known = the store has chat records here, a recorded StorePlan, or
    an existing outcome snapshot. Anything else is refused: the ingest
    endpoint must not let a typo'd or invented domain start writing
    owner-facing numbers for a store HQ has never seen.
    """
    return (
        Chat.objects.filter(shop=shop).exists()
        or StorePlan.objects.filter(shop=shop).exists()
        or ProductOutcomeSnapshot.objects.filter(shop=shop).exists()
    )


@csrf_exempt
@api_token_required
@require_http_methods(["POST"])
def ingest_snapshot(request):
    """POST /api/cost/hq/ingest_snapshot/ -- publish one outcome snapshot.

    The production transport for the snapshot contract the
    publish_outcome_snapshot command serves inside this app's own
    environment: a Verity-estate publisher (Pulse after its daily
    measurement, Shelf after a re-price run) posts
    {shop, product, source, metrics} with the machine token and HQ
    records a NEW ProductOutcomeSnapshot stamped today (UTC), which
    the Morning Glance then serves as the latest for that store +
    product.

    Machine token ONLY (api_token_required): no session login can
    publish the numbers an owner screen renders. Validation is the
    command's own, via the shared create_outcome_snapshot: an unknown
    shop, an unknown product, a missing source or non-object metrics
    get a 400 and nothing is written; a snapshot already recorded for
    today gets a 409 with history untouched. The response names only
    shop, product and as_of -- no internal data crosses in either
    direction.
    """
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if not isinstance(data, dict):
        return JsonResponse(
            {"error": "Request body must be a JSON object."}, status=400
        )

    shop = data.get("shop")
    if not isinstance(shop, str) or not shop.strip():
        return JsonResponse({"error": "A non-empty 'shop' is required."}, status=400)
    shop = shop.strip()
    if not _is_known_shop(shop):
        return JsonResponse({"error": f"Unknown shop '{shop}'."}, status=400)

    try:
        snapshot = create_outcome_snapshot(
            shop=shop,
            product=data.get("product"),
            source=data.get("source"),
            metrics=data.get("metrics"),
        )
    except SnapshotValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except SnapshotAlreadyExists as exc:
        return JsonResponse({"error": str(exc)}, status=409)

    return JsonResponse(
        {
            "status": "created",
            "shop": snapshot.shop,
            "product": snapshot.product,
            "as_of": snapshot.as_of.isoformat(),
        },
        status=201,
    )


# ---------------------------------------------------------------------
# Policy intents -- the HQ half of the owner policy channel.
#
# The Shelf estate's policy API stays private to the Verity host: HQ
# never calls it and it never calls HQ's owner surface. The channel is
# store-and-forward through PolicyIntent rows:
#
# - the owner surface (session login, the glance's rules: an owner is
#   flattened to their own store, an internal login names the store)
#   records intents from the Prices page;
# - the machine surface (machine token ONLY, like ingest_snapshot)
#   is the estate poller's: GET the pending list, execute each intent
#   against the store's Shelf estate, POST the outcome back.
#
# Results are first-result-wins (see hq_intents.record_intent_result):
# the estate executes before it posts, so a re-post after a crash
# must return the recorded state, never re-record -- and never give
# the estate a second execution's outcome a home here. What the
# estate posts (previews, apply receipts, error detail) is owner
# terms by construction and HQ renders it verbatim.
# ---------------------------------------------------------------------


def _intent_caller_shop(request, body=None):
    """The store an intent-surface caller acts for.

    An owner account is flattened to its own store (a ?shop= naming
    another store never takes effect, exactly as on the glance). An
    internal login names the store with ?shop= (or a "shop" field in
    the body). None when no store can be determined.
    """
    owner_shop = _owner_shop(request)
    if owner_shop:
        return owner_shop
    shop = request.GET.get("shop") or (body or {}).get("shop")
    if isinstance(shop, str) and shop.strip():
        return shop.strip()
    return None


@api_token_required
def _policy_intent_machine_list(request):
    """GET /api/cost/hq/policy_intents/?status=pending -- the poller's queue.

    Machine token only: this list carries owners' policy candidates,
    and the session that created an intent must not double as the
    channel that executes it. ?status= filters (any value; a value
    that matches nothing returns an empty list), ?shop= narrows to
    one store. Oldest first -- execution order. Intent data only.
    """
    intents = PolicyIntent.objects.select_related("author").order_by(
        "created_at", "id"
    )
    status = request.GET.get("status")
    if status:
        intents = intents.filter(status=status)
    shop = request.GET.get("shop")
    if shop:
        intents = intents.filter(shop=shop)
    return JsonResponse(
        {"intents": [serialize_intent(i) for i in intents[:200]]}
    )


@api_login_required
def _policy_intent_owner_create(request):
    """POST /api/cost/hq/policy_intents/ -- record one intent.

    Session login only (the machine token is NOT accepted here: the
    estate executes intents, it does not author them). The intent is
    created for the caller's store -- an owner's own, an internal
    login's ?shop= -- and only for a store HQ already knows, so an
    invented domain cannot queue work the estate would chase. The
    shared validation (hq_intents.create_policy_intent) pins the
    kind and the candidate shape; a bad one is a 400, nothing
    written.
    """
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if not isinstance(data, dict):
        return JsonResponse(
            {"error": "Request body must be a JSON object."}, status=400
        )
    shop = _intent_caller_shop(request, data)
    if shop is None:
        return JsonResponse(
            {"error": "A shop is required (?shop=<domain>)."}, status=400
        )
    if not _is_known_shop(shop):
        return JsonResponse({"error": f"Unknown shop '{shop}'."}, status=400)
    try:
        intent = create_policy_intent(
            shop=shop,
            kind=data.get("kind"),
            family=data.get("family") or "pricing",
            author=request.user,
            change_note=data.get("change_note", ""),
            candidate=data.get("candidate"),
        )
    except IntentValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(serialize_intent(intent), status=201)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def policy_intents(request):
    """The intent collection: machine GET, owner POST.

    One path, two surfaces, each with its own credential -- the GET
    is the poller's (machine token), the POST is the owner's
    (session). Neither credential admits the other method.
    """
    if request.method == "GET":
        return _policy_intent_machine_list(request)
    return _policy_intent_owner_create(request)


@csrf_exempt
@api_token_required
@require_http_methods(["POST"])
def policy_intent_result(request, intent_id):
    """POST /api/cost/hq/policy_intents/<id>/result/ -- record an outcome.

    Machine token only. Two body shapes are accepted (see
    hq_intents): the contract's flat shape {"status":
    "done"|"failed", "preview": {...}, "new_version": n,
    "error": "..."}, and the legacy nested shape {"status":
    "completed"|"failed", "result": {...}}. The "done" spelling is
    stored as "completed". FIRST RESULT
    WINS: an already-resolved intent
    returns its recorded state with 200 and writes nothing, so the
    poller can safely re-post after a crash. A result for a pending
    intent records it (status, payload, resolved_at) and returns the
    updated intent. An invalid status is a 400; an unknown id a 404.
    """
    intent = (
        PolicyIntent.objects.select_related("author")
        .filter(pk=intent_id)
        .first()
    )
    if intent is None:
        return JsonResponse(
            {"error": f"Unknown policy intent {intent_id}."}, status=404
        )
    if intent.status != "pending":
        return JsonResponse(serialize_intent(intent))
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if not isinstance(data, dict):
        return JsonResponse(
            {"error": "Request body must be a JSON object."}, status=400
        )
    try:
        result = data.get("result")
        if not isinstance(result, dict):
            # No nested result object: the contract's flat shape --
            # build the stored outcome from its outcome fields.
            result = outcome_from_flat_fields(data)
        intent, _recorded = record_intent_result(
            intent, status=data.get("status"), result=result
        )
    except IntentValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(serialize_intent(intent))


@api_login_required
@require_http_methods(["GET"])
def policy_intents_mine(request):
    """GET /api/cost/hq/policy_intents/mine/ -- the caller's store's intents.

    Session login only. An owner sees their own store's intents and
    nothing else's (their ?shop= is ignored, as everywhere on this
    surface); an internal login may narrow with ?shop= or see all.
    Newest first -- this is the list the Prices page polls.
    """
    owner_shop = _owner_shop(request)
    intents = PolicyIntent.objects.select_related("author")
    if owner_shop:
        intents = intents.filter(shop=owner_shop)
    else:
        shop = request.GET.get("shop")
        if shop:
            intents = intents.filter(shop=shop)
    return JsonResponse(
        {"intents": [serialize_intent(i) for i in intents[:100]]}
    )


@api_login_required
@require_http_methods(["GET"])
def policy_state(request):
    """GET /api/cost/hq/policy_state/ -- the caller's store's policy state.

    Session login only, with the owner surface's usual rule: an owner
    account is flattened to its own store (a ?shop= naming another
    store never takes effect); an internal login names the store with
    ?shop=. The machine token is NOT accepted -- the estate publishes
    policy state through the snapshot ingest, it does not read the
    owner surface.

    The state is the estate publisher's latest "policy" snapshot for
    the store (policy API contract section 10): both families'
    current versions and history, posted outbound-only by the estate
    because HQ has no inbound path to the policy API. The payload is
    the snapshot's families object verbatim, with its as-of date --
    policy bodies and version records are owner terms by
    construction, and HQ recomputes nothing. A store with no posted
    state yet gets the honest not-posted shape (families null): the
    Prices page then seeds its editor from the store's own intent
    history, exactly as the contract's fallback provides.
    """
    shop = _intent_caller_shop(request)
    if shop is None:
        return JsonResponse(
            {"error": "A shop is required (?shop=<domain>)."}, status=400
        )
    snapshot = (
        ProductOutcomeSnapshot.objects.filter(shop=shop, product="policy")
        .order_by("-as_of", "-id")
        .first()
    )
    if snapshot is None:
        return JsonResponse(
            {
                "shop": shop,
                "status": "not_posted",
                "as_of": None,
                "source": None,
                "families": None,
            }
        )
    metrics = snapshot.metrics if isinstance(snapshot.metrics, dict) else {}
    families = metrics.get("families")
    return JsonResponse(
        {
            "shop": shop,
            "status": "posted",
            "as_of": snapshot.as_of.isoformat(),
            "source": snapshot.source,
            "families": families if isinstance(families, dict) else None,
        }
    )


@api_login_required
@require_http_methods(["GET"])
def policy_intent_detail(request, intent_id):
    """GET /api/cost/hq/policy_intents/<id>/ -- one intent, store-scoped.

    Session login only. Another store's intent is a 404, not a 403:
    on the owner surface a store's intents are simply not there to
    anyone but that store.
    """
    intent = (
        PolicyIntent.objects.select_related("author")
        .filter(pk=intent_id)
        .first()
    )
    owner_shop = _owner_shop(request)
    if intent is None or (owner_shop and intent.shop != owner_shop):
        return JsonResponse(
            {"error": f"Unknown policy intent {intent_id}."}, status=404
        )
    return JsonResponse(serialize_intent(intent))
