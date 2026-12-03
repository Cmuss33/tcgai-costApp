"""Month-scoped cost / token / engagement stats for the home dashboard."""
import calendar
import os
import re
from datetime import datetime
from decimal import Decimal

from .api_auth import api_login_or_token_required, api_login_required
from django.conf import settings
from django.core.cache import cache
from django.db.models import Avg, Count, Min, Q, Sum
from django.db.models.functions import TruncDate
from django.http import JsonResponse
from django.utils import timezone

from . import views as base_views
from .llm_provider_adapter_implementations import app_api_key_ids, chat_api_key_ids
from .anthropic_archive import KEY_GROUP_PRODUCT
from .models import AnthropicCostArchiveDay, AttributedOrder, CartEvent, Chat, Message

# Trailing dated snapshot suffix on model IDs, e.g. "-20251001" in
# "claude-haiku-4-5-20251001". Stripped from both sides before rate matching
# (mirrors the frontend's DATE_SUFFIX_RE in chatSummary/pricing.js).
_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")
from .month_utils import (
    CONVERSATION_START_DATE,
    apply_shop_filter,
    current_month_start,
    lifetime_months,
    month_iter,
    month_range,
    parse_month_param,
    prev_month,
    real_chats,
)

CURRENT_TTL = 900       # 15 min — the current month's cost figures still move
PAST_TTL = 86400        # a day — past months are effectively fixed

# Billed Anthropic spend the live API can no longer see, by month. Jun-Sep
# 2026 ran on a pre-rotation API key that carried every surface (the
# per-surface key split came later); that key was retired in the Oct 2026
# rotation, its ID is not in ANTHROPIC_CHATBOT_API_KEY_IDS, and its archived
# usage reports $0, so get_cost returns ~$0 for those months even though
# the traffic -- and its logged conversations -- is real. These are the old
# key's whole-key monthly totals from the Anthropic console, supplied by
# Prof 2026-10-12, folded into _spend_for so the monthly views and the
# lifetime sum (the months added up) both reflect what was actually
# billed. Monthly totals only -- no daily series exists for them.
LEGACY_MONTHLY_SPEND = {
    "2026-06": 39.61,
    "2026-07": 19.93,
    "2026-08": 21.94,
    "2026-09": 25.37,
}


def _legacy_spend_for(month_start):
    """Console-reported billed spend for `month_start` from the retired
    pre-rotation key (see LEGACY_MONTHLY_SPEND); 0.0 for any other month."""
    return LEGACY_MONTHLY_SPEND.get(f"{month_start:%Y-%m}", 0.0)


def _is_production_filter(shops):
    """True when the request's shop filter is exactly the production shop
    set (settings.PRODUCTION_SHOPS) -- the dashboard's default view. The
    retired pre-rotation key was the production key, so its legacy spend
    belongs to this view even though shop-filtered figures are priced from
    logged tokens rather than billed totals."""
    if not shops:
        return False
    production = list(getattr(settings, "PRODUCTION_SHOPS", []) or [])
    return bool(production) and sorted(shops) == sorted(production)


def _shop_key_suffix(shops):
    """Cache-key suffix isolating shop-filtered payloads from unfiltered ones."""
    if not shops:
        return ""
    return ":shop=" + ",".join(sorted(shops))


def _request_shops(request):
    """Shop domains selected via repeatable ?shop= params; None = no filtering."""
    shops = request.GET.getlist("shop")
    return shops or None


def _pct_delta(current, previous):
    if not previous or current is None:
        return None
    return round((current - previous) / previous * 100, 1)


def _spend_for(month_start, rates_resp):
    """(total_usd, [{day, amount}], error) from the Anthropic cost report,
    scoped to the chat surface's own key(s) -- see chat_api_key_ids -- so
    AI Search Curator/narrative/report spend can't inflate cost/conversation
    against a denominator that only ever counts chat conversations.

    `rates_resp` (see _rates_resp_for) is this month's already-fetched
    get_model_rates() response, passed straight through to get_cost so it
    doesn't derive its own -- get_cost needs a whole-org rate to estimate
    spend either way, and callers of _spend_for also need that same rate
    for their own proration math, so fetching it once and sharing it avoids
    hitting cost_report+usage_report a second time for the same month.

    Request coalescing: same lock pattern as _rates_resp_for -- concurrent
    dashboard loaders share one Anthropic call instead of each firing their
    own and tripping the 429 rate limiter."""
    import time
    key = f"spend_for:{month_start:%Y-%m}"
    lock_key = f"lock:{key}"
    cached = cache.get(key)
    if cached is not None and cached[0] is not None and not cached[2]:
        return cached

    if cache.add(lock_key, True, timeout=120):
        try:
            resp = base_views.llmprovider.get_cost(
                year=month_start.year, month=month_start.month, key_ids=chat_api_key_ids(), rates_resp=rates_resp
            )
        except Exception:
            resp = {"error": "cost source unavailable"}
        finally:
            cache.delete(lock_key)
        if not isinstance(resp, dict) or resp.get("error"):
            err = resp.get("error") if isinstance(resp, dict) else "cost source unavailable"
            return None, [], err
        costs = resp.get("costs") or []
        # Plus any legacy total for the month (LEGACY_MONTHLY_SPEND) --
        # billed on the retired pre-rotation key, invisible to the API.
        total = round(
            sum(float(c.get("total_cost") or 0) for c in costs) + _legacy_spend_for(month_start), 2
        )
        daily = [
            {"day": c.get("day"), "amount": round(float(c.get("total_cost") or 0), 2)}
            for c in costs
        ]
        result = (total, daily, None)
        current = current_month_start()
        cache.set(key, result, CURRENT_TTL if month_start == current else PAST_TTL)
        return result
    else:
        for _ in range(60):
            time.sleep(1)
            cached = cache.get(key)
            if cached is not None and cached[0] is not None and not cached[2]:
                return cached
        return None, [], "spend derivation timed out waiting for coalesced request"


def _tokens_for(month_start):
    """(input, output, [{day, input, output}], cache_info, error) from the
    Anthropic usage report. `input` is the TRUE total (uncached + cache
    creation + cache read, per AnthropicAdapter.get_tokens -- ENG-148),
    not just uncached input as before. cache_info is {creation_tokens,
    read_tokens, hit_rate} -- defaults to all-zero/None if the adapter
    response doesn't carry a "cache" key at all (an older/unpatched adapter,
    or an error response), so callers never need a None-check of their own.
    Scoped to the chat surface's own key(s) -- see chat_api_key_ids -- to
    stay consistent with _spend_for above."""
    key = f"tokens_for:{month_start:%Y-%m}"
    cached = cache.get(key)
    if cached is not None and cached[0] is not None and not cached[4]:
        return cached

    resp = base_views.llmprovider.get_tokens(
        year=month_start.year, month=month_start.month, key_ids=chat_api_key_ids()
    )
    if not isinstance(resp, dict) or resp.get("error"):
        err = resp.get("error") if isinstance(resp, dict) else "usage source unavailable"
        return None, None, [], {"creation_tokens": 0, "read_tokens": 0, "hit_rate": None}, err
    rows = resp.get("tokens") or []
    total_in = sum(int(r.get("input_tokens") or 0) for r in rows)
    total_out = sum(int(r.get("output_tokens") or 0) for r in rows)
    daily = [
        {"day": r.get("day"), "input": int(r.get("input_tokens") or 0),
         "output": int(r.get("output_tokens") or 0)}
        for r in rows
    ]
    cache_info = resp.get("cache") or {}
    cache_info = {
        "creation_tokens": cache_info.get("creation_tokens", 0),
        "read_tokens": cache_info.get("read_tokens", 0),
        "hit_rate": cache_info.get("hit_rate"),
    }
    result = (total_in, total_out, daily, cache_info, None)
    current = current_month_start()
    cache.set(key, result, CURRENT_TTL if month_start == current else PAST_TTL)
    return result


def _rates_resp_for(month_start):
    """Raw get_model_rates() response for the month (whole-org) -- never
    raises, degrading to {"error": ...} on an exception so callers can
    treat "adapter threw" and "adapter returned an error payload" the same
    way. Callers that need to tell a real rate failure apart from "nothing
    priceable this month" (e.g. get_cost, via _spend_for's rates_resp) use
    this directly; _rates_for below is the error-swallowing convenience
    wrapper for callers that already have a fallback.

    Request coalescing: when the cache misses, multiple concurrent requests
    (e.g. the dashboard's 8 parallel loaders) would all hit Anthropic's
    rate-limited API simultaneously, causing 429s. A cache-based lock ensures
    only one request fetches while others wait for the cached result."""
    import time
    key = f"model_rates:{month_start:%Y-%m}"
    lock_key = f"lock:{key}"
    cached = cache.get(key)
    if cached is not None and not cached.get("error") and cached.get("rates"):
        return cached
    # Try to acquire lock; if another request is already fetching, wait for it
    if cache.add(lock_key, True, timeout=120):
        try:
            resp = base_views.llmprovider.get_model_rates(year=month_start.year, month=month_start.month)
        except Exception:
            resp = {"error": "rate derivation failed"}
        finally:
            cache.delete(lock_key)
        if isinstance(resp, dict) and not resp.get("error") and resp.get("rates"):
            current = current_month_start()
            cache.set(key, resp, CURRENT_TTL if month_start == current else PAST_TTL)
        return resp
    else:
        # Another request is fetching; wait up to 60s for the cached result
        for _ in range(60):
            time.sleep(1)
            cached = cache.get(key)
            if cached is not None and not cached.get("error") and cached.get("rates"):
                return cached
        return {"error": "rate derivation timed out waiting for coalesced request"}


def _raw_usage_by_key(month_start):
    """Raw get_usage_by_key() response for the month, shared between
    usage_by_key and _chat_cache_buckets so the same upstream usage_report
    and /api_keys calls are not made twice in parallel."""
    key = f"raw_usage_by_key:{month_start:%Y-%m}"
    cached = cache.get(key)
    if cached is not None and not cached.get("error") and "keys" in cached:
        return cached
    try:
        resp = base_views.llmprovider.get_usage_by_key(year=month_start.year, month=month_start.month)
    except Exception:
        return {"error": "usage source unavailable"}

    if isinstance(resp, dict) and not resp.get("error") and "keys" in resp:
        current = current_month_start()
        cache.set(key, resp, CURRENT_TTL if month_start == current else PAST_TTL)
    return resp


def _rates_from_resp(resp):
    """Unwrap a get_model_rates()-shaped response to its rates dict, or {}
    on any error -- the pure part of _rates_for's contract, split out so
    _build_stats/cost_reconciliation can reuse a `resp` they already fetched
    via _rates_resp_for instead of calling get_model_rates a second time."""
    if not isinstance(resp, dict) or resp.get("error"):
        return {}
    return resp.get("rates") or {}


def _rates_for(month_start):
    """This month's effective $/token rate per model, from get_model_rates --
    or {} on any error/exception (a missing rate source must degrade the
    cost/conversation KPI to its unadjusted figure, never break the whole
    dashboard). Whole-org, like get_model_rates itself -- see that
    function's docstring for why it must never be key-scoped.

    On day 1 of the month, Anthropic's daily cost_report hasn't closed yet,
    so current month rates may be empty while token usage has already begun.
    If current month rates are empty, falls back to the previous month's
    rates so token usage is immediately priceable."""
    rates = _rates_from_resp(_rates_resp_for(month_start))
    if not rates and month_start == current_month_start():
        rates = _rates_from_resp(_rates_resp_for(prev_month(month_start)))
    return rates


def _rate_for(rates, model):
    """Bidirectional, date-suffix-tolerant match against `rates` -- mirrors
    the frontend's getModelRate (chatSummary/pricing.js, fixed in PR #80).
    Chat/Message `model` values and rate-map keys can each carry a dated
    snapshot suffix (e.g. "claude-haiku-4-5-20251001") -- or not. The chat
    used to log the long form while Anthropic's reports keyed the short
    form; since the claude-haiku-5-5 switch the chat logs the short form
    while the reports may key the long one. So: strip any trailing
    -YYYYMMDD suffix from both sides, then match when either normalized
    string is a prefix of the other, longest normalized key wins. An exact
    dict lookup would silently price a whole model at $0."""
    if not model or not rates:
        return None
    norm_model = _DATE_SUFFIX_RE.sub("", str(model))
    best_key, best_len = None, -1
    for k in rates:
        nk = _DATE_SUFFIX_RE.sub("", str(k))
        if not nk:
            continue
        if norm_model.startswith(nk) or nk.startswith(norm_model):
            if len(nk) > best_len:
                best_key, best_len = k, len(nk)
    return rates[best_key] if best_key is not None else None


def _logged_spend_split(month_start, rates, shops=None):
    """{"real": $, "bot": $} -- this month's LOGGED (Chat/Message) token
    counts priced via `rates` and split by likely_automated. Chat.tokens_in/
    tokens_out are the non-cache totals (ENG-148 -- cache tokens are
    additive on Message, not folded into Chat's running total), so they're
    priced at "input"/"output"; Message.cache_creation_tokens/
    cache_read_tokens are priced separately at their own, steeply
    different rates. A model with no entry in `rates` contributes $0 rather
    than erroring -- same "missing rate prices at zero" rule as
    stats_views.usage_by_key."""
    start_dt, end_dt = month_range(month_start)
    real = 0.0
    bot = 0.0

    chat_rows = Chat.objects.filter(timestamp__gte=start_dt, timestamp__lt=end_dt)
    msg_rows = Message.objects.filter(
        chat__timestamp__gte=start_dt, chat__timestamp__lt=end_dt
    )
    if shops:
        shop_list = list(shops)
        chat_rows = chat_rows.filter(shop__in=shop_list)
        msg_rows = msg_rows.filter(chat__shop__in=shop_list)

    for row in (
        chat_rows.values("model", "likely_automated", "is_probe").annotate(
            tin=Sum("tokens_in"), tout=Sum("tokens_out")
        )
    ):
        rate = _rate_for(rates, row["model"])
        if not rate:
            continue
        cost = (row["tin"] or 0) * rate.get("input", 0) + (row["tout"] or 0) * rate.get("output", 0)
        # Probe chats (Plan 10) bucket with bot spend, same as the ENG-164
        # heuristic probes did via likely_automated: their tokens are real
        # spend, but on AOP verification traffic, not on shopper demand --
        # counting them as "real" would inflate cost per real conversation.
        if row["likely_automated"] or row["is_probe"]:
            bot += cost
        else:
            real += cost

    for row in (
        msg_rows.values("model", "chat__likely_automated", "chat__is_probe").annotate(
            ccreate=Sum("cache_creation_tokens"), cread=Sum("cache_read_tokens")
        )
    ):
        rate = _rate_for(rates, row["model"])
        if not rate:
            continue
        cost = (row["ccreate"] or 0) * rate.get("cache_creation", 0) + (row["cread"] or 0) * rate.get("cache_read", 0)
        if row["chat__likely_automated"] or row["chat__is_probe"]:
            bot += cost
        else:
            real += cost

    return {"real": real, "bot": bot}


def _surface_spend(month_start, rates, shops=None):
    """{surface: $} -- this month's LOGGED (Chat/Message) token counts priced
    via `rates`, grouped by surface ('chat' | 'advisor' | 'curator' |
    'narrative' | 'report'). Uses the same pricing as _logged_spend_split
    (Chat.tokens priced at input/output, Message cache tokens at their own
    rates). A model with no rate contributes $0. Real traffic only --
    likely_automated chats are left out, so the surfaces add up to
    _logged_spend_split's "real" (the shop-filtered operating cost the
    Command Center shows next to this breakdown)."""
    start_dt, end_dt = month_range(month_start)
    by_surface = {}

    chat_rows = Chat.objects.filter(
        timestamp__gte=start_dt, timestamp__lt=end_dt, likely_automated=False,
        is_probe=False,
    )
    msg_rows = Message.objects.filter(
        chat__timestamp__gte=start_dt, chat__timestamp__lt=end_dt,
        chat__likely_automated=False, chat__is_probe=False,
    )
    if shops:
        shop_list = list(shops)
        chat_rows = chat_rows.filter(shop__in=shop_list)
        msg_rows = msg_rows.filter(chat__shop__in=shop_list)

    for row in (
        chat_rows.values("surface", "model").annotate(
            tin=Sum("tokens_in"), tout=Sum("tokens_out")
        )
    ):
        rate = _rate_for(rates, row["model"])
        if not rate:
            continue
        cost = (row["tin"] or 0) * rate.get("input", 0) + (row["tout"] or 0) * rate.get("output", 0)
        surf = row["surface"] or "chat"
        by_surface[surf] = by_surface.get(surf, 0.0) + cost

    for row in (
        msg_rows.values("chat__surface", "model").annotate(
            ccreate=Sum("cache_creation_tokens"), cread=Sum("cache_read_tokens")
        )
    ):
        rate = _rate_for(rates, row["model"])
        if not rate:
            continue
        cost = (row["ccreate"] or 0) * rate.get("cache_creation", 0) + (row["cread"] or 0) * rate.get("cache_read", 0)
        surf = row["chat__surface"] or "chat"
        by_surface[surf] = by_surface.get(surf, 0.0) + cost

    return {k: round(v, 4) for k, v in by_surface.items()}


def _bot_spend_share(month_start, rates):
    """Cost-weighted fraction of this month's LOGGED spend attributable to
    likely_automated chats (see _logged_spend_split) -- cost-weighted, not
    token-weighted, because cache reads bill at a steep discount and cache
    writes at a premium; a token-count share would badly mis-state a
    cache-heavy population's true cost share. None -- not 0 -- when there's
    no rate source or nothing priceable was logged this month, so a missing
    rate/model mapping degrades _real_spend_for to the unadjusted billed
    figure instead of silently claiming zero bot spend."""
    if not rates:
        return None
    split = _logged_spend_split(month_start, rates)
    total = split["real"] + split["bot"]
    if not total:
        return None
    return split["bot"] / total


def _real_spend_for(spend, month_start, rates):
    """(prorated_spend, bot_share) -- billed `spend` with the bot's
    cost-weighted share (see _bot_spend_share) removed, so cost_pc's
    numerator reflects what real shoppers' conversations actually cost
    instead of the full billed total (which includes the ENG-149/150 bot's
    traffic -- it hits the same chat API key as real shoppers). Degrades to
    (spend, None) -- the old, unadjusted figure -- when spend is None or
    there's no bot share to apply, rather than guessing."""
    if spend is None:
        return spend, None
    share = _bot_spend_share(month_start, rates)
    if share is None:
        return spend, None
    return spend * (1 - share), share


def _shop_filtered_figures(month_start, rates, shops):
    """(spend, tok_in, tok_out, cache_creation, cache_read) for a shop-filtered
    population, priced from its own logged tokens. spend is real-only
    (likely_automated excluded), mirroring real_spend's semantics -- used
    wherever billed org-wide figures can't be attributed to shops."""
    start_dt, end_dt = month_range(month_start)
    chats = _chat_qs(month_start, shops)  # real-only, shop-filtered
    tok = chats.aggregate(tin=Sum("tokens_in"), tout=Sum("tokens_out"))
    cache = Message.objects.filter(
        chat__timestamp__gte=start_dt,
        chat__timestamp__lt=end_dt,
        chat__likely_automated=False,
        chat__is_probe=False,
        chat__shop__in=list(shops),
    ).aggregate(cc=Sum("cache_creation_tokens"), cr=Sum("cache_read_tokens"))
    split = _logged_spend_split(month_start, rates, shops=shops)
    return {
        "spend": round(split["real"], 2),
        "tok_in": tok["tin"] or 0,
        "tok_out": tok["tout"] or 0,
        "cache_creation": cache["cc"] or 0,
        "cache_read": cache["cr"] or 0,
    }


def _chat_scope_is_app_wide():
    """True when ANTHROPIC_CHATBOT_API_KEY_IDS isn't set -- chat_api_key_ids()
    then falls back to app_api_key_ids(), so cost_pc's numerator (and
    cost_reconciliation below) still includes AI Search Curator/narrative/
    report spend, not chat traffic alone."""
    raw = os.environ.get('ANTHROPIC_CHATBOT_API_KEY_IDS') or os.environ.get('ANTHROPIC_CHAT_API_KEY_IDS') or ''
    return not bool([k.strip() for k in raw.split(',') if k.strip()])


def _chat_cache_buckets(month_start):
    """({model: {uncached_input_tokens, output_tokens, cache_creation_tokens,
    cache_read_tokens}}, error) for the chat surface this month, summed from
    AnthropicAdapter.get_usage_by_key's per-key by_model breakdown.
    get_usage_by_key is deliberately never scoped by itself (it exists to
    show every key with usage) -- the chat_api_key_ids() filter is applied
    here, mirroring how stats_views.usage_by_key filters the same raw
    response to app_api_key_ids() one layer up. Model keys come straight
    from Anthropic's usage report; consumers match them against the rate
    map with _rate_for (never an exact dict lookup), since Anthropic
    doesn't always key a model identically across its own reports."""
    resp = _raw_usage_by_key(month_start)
    if not isinstance(resp, dict) or resp.get("error"):
        err = resp.get("error") if isinstance(resp, dict) else "usage source unavailable"
        return {}, err

    allowed_ids = set(chat_api_key_ids())
    buckets = {}
    for k in resp.get("keys", []):
        if allowed_ids and k.get("api_key_id") not in allowed_ids:
            continue
        for model, tok in k.get("by_model", {}).items():
            agg = buckets.setdefault(model, {
                "uncached_input_tokens": 0, "output_tokens": 0,
                "cache_creation_tokens": 0, "cache_read_tokens": 0,
            })
            agg["uncached_input_tokens"] += tok.get("uncached_input_tokens", 0)
            agg["output_tokens"] += tok.get("output_tokens", 0)
            agg["cache_creation_tokens"] += tok.get("cache_creation_tokens", 0)
            agg["cache_read_tokens"] += tok.get("cache_read_tokens", 0)
    return buckets, None


def _chat_qs(month_start, shops=None):
    start_dt, end_dt = month_range(month_start)
    return apply_shop_filter(
        real_chats(Chat.objects.filter(timestamp__gte=start_dt, timestamp__lt=end_dt)),
        shops,
    )


def _daily_counts(month_start, shops=None):
    """Per-day conversation counts, split real vs. automated/bot (ENG-149/150
    -- see month_utils.real_chats). `count` is real-only, same population as
    the "Conversations" KPI/busiest-day logic below -- `bot_count` is purely
    additive so the stacked-bar chart can show both without changing what
    counts as a "real" conversation anywhere else. Non-chat surface rows
    (chatbot PR #553) are AI calls, not conversations, so neither series
    counts them. Probe chats (Plan 10, Chat.is_probe) are excluded from
    the query outright: they are AOP verification traffic, neither real
    conversations nor organic bot traffic."""
    start_dt, end_dt = month_range(month_start)
    rows = (
        apply_shop_filter(
            Chat.objects.filter(timestamp__gte=start_dt, timestamp__lt=end_dt, surface="chat", is_probe=False),
            shops,
        )
        .annotate(day=TruncDate("timestamp"))
        .values("day", "likely_automated")
        .annotate(count=Count("chat_id"))
        .order_by("day")
    )
    by_day = {}
    for r in rows:
        day = r["day"].isoformat()
        entry = by_day.setdefault(day, {"day": day, "count": 0, "bot_count": 0})
        if r["likely_automated"]:
            entry["bot_count"] += r["count"]
        else:
            entry["count"] += r["count"]
    return [by_day[day] for day in sorted(by_day)]


def _daily_mean(qs, field):
    """Unweighted mean of daily means for a Chat numeric field (mirrors get_avg_*)."""
    rows = (
        qs.annotate(day=TruncDate("timestamp")).values("day").annotate(v=Avg(field))
    )
    vals = [r["v"] for r in rows if r["v"] is not None]
    return round(sum(vals) / len(vals), 1) if vals else 0.0


def _eval_avg(month_start, shops=None):
    """The period's accuracy: the plain mean of evaluation_score over the
    period's graded real chats -- every graded conversation counts once.

    Until 2026-11 this was a mean of DAILY means (a one-chat day weighed
    the same as a twenty-chat day), which disagreed with the chat-list
    average by ~3 points on the same corpus (69.7 chat-weighted vs ~73
    day-weighted, Jun-Nov 2026). The homepage hero shows this number as
    "the accuracy of those conversations", so it is the chat-weighted
    mean, and it is the only formula the app uses for it."""
    qs = _chat_qs(month_start, shops).filter(evaluation_score__isnull=False)
    val = qs.aggregate(v=Avg("evaluation_score"))["v"]
    return round(val, 1) if val is not None else None


def _build_stats(month_start, shops=None):
    current = current_month_start()
    is_current = month_start == current
    previous = prev_month(month_start)
    label = month_start.strftime("%Y-%m")

    # Fetched once per month and shared with get_cost (via _spend_for's
    # rates_resp) below instead of each deriving its own -- get_cost needs
    # this month's whole-org rate to estimate spend either way, and the
    # bot-proration step further down needs the same rate again; without
    # sharing it here, a single monthly_stats request used to make this
    # exact cost_report+usage_report pair 3x per month (current & previous).
    rates_resp = _rates_resp_for(month_start)
    prev_rates_resp = _rates_resp_for(previous)
    if is_current and (rates_resp.get("error") or not rates_resp.get("rates")) and prev_rates_resp.get("rates"):
        rates_resp = prev_rates_resp

    rates = _rates_from_resp(rates_resp)
    prev_rates = _rates_from_resp(prev_rates_resp)
    if shops:
        # Billed spend and usage-report tokens are org-wide and can't be
        # attributed to shops; price the filtered population from its own
        # logged tokens instead (same methodology as _logged_spend_split).
        figs = _shop_filtered_figures(month_start, rates, shops)
        prev_figs = _shop_filtered_figures(previous, prev_rates, shops)
        spend, prev_spend = figs["spend"], prev_figs["spend"]
        if _is_production_filter(shops):
            # Production view: include the retired production key's legacy
            # totals (see LEGACY_MONTHLY_SPEND) -- real billed production
            # spend that predates per-shop token attribution.
            spend = round(spend + _legacy_spend_for(month_start), 2)
            prev_spend = round(prev_spend + _legacy_spend_for(previous), 2)
        spend_daily, cost_err = [], None
        real_spend, bot_share = spend, None
        prev_real_spend = prev_spend
        tok_in, tok_out = figs["tok_in"], figs["tok_out"]
        prev_in, prev_out = prev_figs["tok_in"], prev_figs["tok_out"]
        tok_daily, tok_err = [], None
        cache_info = {
            "creation_tokens": figs["cache_creation"],
            "read_tokens": figs["cache_read"],
            "hit_rate": round(figs["cache_read"] / figs["tok_in"], 3) if figs["tok_in"] else None,
        }
    else:
        spend, spend_daily, cost_err = _spend_for(month_start, rates_resp)
        prev_spend, _, _ = _spend_for(previous, prev_rates_resp)
        tok_in, tok_out, tok_daily, cache_info, tok_err = _tokens_for(month_start)
        prev_in, prev_out, _, _, _ = _tokens_for(previous)

    convs = _chat_qs(month_start, shops).count()
    prev_convs = _chat_qs(previous, shops).count()
    daily_counts = _daily_counts(month_start, shops)
    busiest = max(daily_counts, key=lambda d: d["count"], default=None)

    days_in_month = calendar.monthrange(month_start.year, month_start.month)[1]
    days_elapsed = timezone.now().day if is_current else days_in_month
    per_day_avg = round(convs / days_elapsed, 1) if days_elapsed else 0.0

    eval_avg = _eval_avg(month_start, shops)
    prev_eval = _eval_avg(previous, shops)
    scored = _chat_qs(month_start, shops).filter(evaluation_score__isnull=False).count()

    in_pc = _daily_mean(_chat_qs(month_start, shops), "tokens_in")
    out_pc = _daily_mean(_chat_qs(month_start, shops), "tokens_out")
    prev_in_pc = _daily_mean(_chat_qs(previous, shops), "tokens_in")
    prev_out_pc = _daily_mean(_chat_qs(previous, shops), "tokens_out")

    # Cost-weighted proration: billed spend this month includes the
    # ENG-149/150 bot's own traffic (same chat API key as real shoppers),
    # but `convs` above already excludes it -- dividing raw billed spend by
    # a bot-free denominator overstates cost/conversation by roughly the
    # bot's share of logged spend. See _real_spend_for/_bot_spend_share.
    # Reuses rates_resp/prev_rates_resp fetched above rather than calling
    # get_model_rates again -- _real_spend_for only touches `rates` at all
    # when `spend` isn't None, so this is exactly equivalent to the old
    # "only derive rates when there's a spend figure to prorate" guard.
    if not shops:
        real_spend, bot_share = _real_spend_for(spend, month_start, rates)
        prev_real_spend, _prev_bot_share = _real_spend_for(prev_spend, previous, prev_rates)

    # Per-surface spend breakdown (chatbot PR #553): logged tokens priced
    # by surface so the dashboard can show chat vs advisor vs curator vs
    # narrative vs report spend.
    surface_spend = _surface_spend(month_start, rates, shops)

    cost_pc = round(real_spend / convs, 4) if (real_spend is not None and convs) else None
    prev_cost_pc = round(prev_real_spend / prev_convs, 4) if (prev_real_spend is not None and prev_convs) else None

    # Retail Labor Substitution calculation:
    # Benchmark: $18.00/hour retail associate, avg conversation = 4 minutes (0.0667 hrs)
    labor_rate = 18.0
    labor_hours = round((convs * 4.0) / 60.0, 1)
    labor_value = round(labor_hours * labor_rate, 2)
    net_savings = round(labor_value - (real_spend if real_spend is not None else 0.0), 2)

    # 24/7 After-hours coverage: inquiries received outside physical store hours (before 10:00 or after 19:00)
    chat_timestamps = list(_chat_qs(month_start, shops).values_list("timestamp", flat=True))
    after_hours_count = sum(1 for ts in chat_timestamps if ts and (ts.hour < 10 or ts.hour >= 19))
    after_hours_pct = round((after_hours_count / convs * 100), 1) if convs else 0.0

    # Low score count: chats this month with evaluation_score < 65
    low_score_count = _chat_qs(month_start, shops).filter(
        evaluation_score__isnull=False, evaluation_score__lt=65
    ).count()

    projected = None
    if not shops and is_current and spend is not None and timezone.now().day:
        projected = round(spend / timezone.now().day * days_in_month, 2)

    model_mix = [
        {
            "model": row["model"] or "unknown",
            "conversations": row["c"],
            "share_pct": round(row["c"] / convs * 100, 1) if convs else 0.0,
        }
        for row in _chat_qs(month_start, shops).values("model").annotate(c=Count("chat_id")).order_by("-c")
    ]

    return {
        "month": label,
        "is_current": is_current,
        "generated_at": timezone.now().isoformat(),
        "currency": "USD",
        "workspace_id": os.environ.get('ANTHROPIC_WORKSPACE_ID') or None,
        "cost_source_error": cost_err or tok_err,
        "shop_filtered": bool(shops),
        "spend_source": "logged_estimate" if shops else "billed",
        "spend": {
            "total": spend,
            "prev_total": prev_spend,
            "delta_pct": _pct_delta(spend, prev_spend),
            "projected_month_end": projected,
            "daily": spend_daily,
            "by_surface": surface_spend,
        },
        "tokens": {
            "input": tok_in,
            "output": tok_out,
            "prev_input": prev_in,
            "prev_output": prev_out,
            "input_delta_pct": _pct_delta(tok_in, prev_in),
            "output_delta_pct": _pct_delta(tok_out, prev_out),
            "daily": tok_daily,
            # ENG-148: "input" above already includes cache tokens (see
            # _tokens_for) -- these are the breakdown + the actual "how well
            # is caching doing" metric the store owner asked to see. A high
            # hit_rate means most input tokens are billed at Anthropic's
            # cache-read discount rather than full price -- caching reduces
            # cost, it does not make those calls free.
            "cache_creation": cache_info["creation_tokens"],
            "cache_read": cache_info["read_tokens"],
            "cache_hit_rate": cache_info["hit_rate"],
        },
        "conversations": {
            "total": convs,
            "prev_total": prev_convs,
            "delta_pct": _pct_delta(convs, prev_convs),
            "per_day_avg": per_day_avg,
            "busiest": busiest,
            "daily": daily_counts,
        },
        "eval_score": {
            "avg": eval_avg,
            "prev_avg": prev_eval,
            "delta_pct": _pct_delta(eval_avg, prev_eval),
            "scored": scored,
            "total": convs,
            "coverage_pct": round(scored / convs * 100, 1) if convs else 0.0,
        },
        "labor_savings": {
            "labor_rate_hourly": labor_rate,
            "estimated_labor_hours": labor_hours,
            "estimated_labor_value": labor_value,
            "net_savings": net_savings,
            "after_hours_count": after_hours_count,
            "after_hours_pct": after_hours_pct,
        },
        "low_score_count": low_score_count,
        "per_conversation": {
            "tokens_in": in_pc,
            "tokens_out": out_pc,
            "prev_tokens_in": prev_in_pc,
            "prev_tokens_out": prev_out_pc,
            "tokens_in_delta_pct": _pct_delta(in_pc, prev_in_pc),
            "tokens_out_delta_pct": _pct_delta(out_pc, prev_out_pc),
            "cost": cost_pc,
            "prev_cost": prev_cost_pc,
            "cost_delta_pct": _pct_delta(cost_pc, prev_cost_pc),
            # Leave `spend.total` above (the "Anthropic spend" KPI) whole --
            # the bot's cost was real money. Only cost_pc's numerator is
            # adjusted; these three fields show the adjustment itself.
            "billed_spend": spend,
            "spend_excl_bot": round(real_spend, 2) if real_spend is not None else None,
            "bot_share_pct": round(bot_share * 100, 1) if bot_share is not None else None,
        },
        "model_mix": model_mix,
    }



def _build_lifetime_stats(shops=None):
    months = lifetime_months()

    total_spend = 0.0
    all_spend_daily = []
    cost_err = None
    has_spend = False
    total_real_spend = 0.0
    production_filter = _is_production_filter(shops)

    for m in months:
        rates_resp = _rates_resp_for(m)
        if m == current_month_start() and (rates_resp.get("error") or not rates_resp.get("rates")):
            prev_rates_resp = _rates_resp_for(prev_month(m))
            if prev_rates_resp.get("rates"):
                rates_resp = prev_rates_resp
        rates = _rates_from_resp(rates_resp)
        if shops:
            # Billed spend is org-wide; sum the shop-filtered population's
            # own logged spend instead (real-only, like real_spend).
            figs = _shop_filtered_figures(m, rates, shops)
            m_spend, m_err = figs["spend"], None
            if production_filter:
                # Retired production key's legacy total for the month --
                # see _build_stats' production branch.
                m_spend = round(m_spend + _legacy_spend_for(m), 2)
            has_spend = True
            total_spend += m_spend
            total_real_spend += m_spend
        else:
            m_spend, m_spend_daily, m_err = _spend_for(m, rates_resp)
            if m_err and not cost_err:
                cost_err = m_err
            if m_spend is not None:
                has_spend = True
                total_spend += m_spend
                all_spend_daily.extend(m_spend_daily)
                m_real, _ = _real_spend_for(m_spend, m, rates)
                total_real_spend += (m_real if m_real is not None else m_spend)

    spend = round(total_spend, 2) if has_spend else None
    real_spend = round(total_real_spend, 2) if has_spend else None
    all_spend_daily.sort(key=lambda d: d.get("day", ""))

    # Per-surface spend breakdown for lifetime (sum across months)
    lifetime_surface_spend = {}
    for m in months:
        m_rates = _rates_from_resp(_rates_resp_for(m))
        for surf, cost in _surface_spend(m, m_rates, shops).items():
            lifetime_surface_spend[surf] = lifetime_surface_spend.get(surf, 0.0) + cost
    lifetime_surface_spend = {k: round(v, 2) for k, v in lifetime_surface_spend.items()}

    total_in = 0
    total_out = 0
    all_tok_daily = []
    total_creation = 0
    total_read = 0
    tok_err = None
    has_tokens = False

    for m in months:
        if shops:
            rates = _rates_from_resp(_rates_resp_for(m))
            figs = _shop_filtered_figures(m, rates, shops)
            has_tokens = True
            total_in += figs["tok_in"]
            total_out += figs["tok_out"]
            total_creation += figs["cache_creation"]
            total_read += figs["cache_read"]
            continue
        m_in, m_out, m_daily, m_cache, m_err = _tokens_for(m)
        if m_err and not tok_err:
            tok_err = m_err
        if m_in is not None and m_out is not None:
            has_tokens = True
            total_in += m_in
            total_out += m_out
            all_tok_daily.extend(m_daily)
            total_creation += m_cache.get("creation_tokens", 0)
            total_read += m_cache.get("read_tokens", 0)

    tok_in = total_in if has_tokens else None
    tok_out = total_out if has_tokens else None
    cache_hit_rate = round(total_read / total_in, 3) if total_in else None
    all_tok_daily.sort(key=lambda d: d.get("day", ""))

    lifetime_qs = apply_shop_filter(
        real_chats(Chat.objects.filter(timestamp__gte=CONVERSATION_START_DATE)),
        shops,
    )
    convs = lifetime_qs.count()

    # Non-chat surfaces (chatbot PR #553) are left out, as in _daily_counts,
    # and so are probe chats (Plan 10) -- see _daily_counts.
    rows = (
        apply_shop_filter(
            Chat.objects.filter(timestamp__gte=CONVERSATION_START_DATE, surface="chat", is_probe=False),
            shops,
        )
        .annotate(day=TruncDate("timestamp"))
        .values("day", "likely_automated")
        .annotate(count=Count("chat_id"))
        .order_by("day")
    )
    by_day = {}
    for r in rows:
        day = r["day"].isoformat()
        entry = by_day.setdefault(day, {"day": day, "count": 0, "bot_count": 0})
        if r["likely_automated"]:
            entry["bot_count"] += r["count"]
        else:
            entry["count"] += r["count"]
    daily_counts = [by_day[day] for day in sorted(by_day)]
    busiest = max(daily_counts, key=lambda d: d["count"], default=None)

    days_elapsed = max(1, (timezone.now().date() - CONVERSATION_START_DATE.date()).days + 1)
    per_day_avg = round(convs / days_elapsed, 1) if days_elapsed else 0.0

    all_up = lifetime_qs.aggregate(
        audited_count=Count('chat_id', filter=Q(evaluation_score__isnull=False)),
        avg_score=Avg('evaluation_score'),
        needs_attention_count=Count('chat_id', filter=Q(evaluation_score__lt=65) | Q(investigation_status="flagged")),
    )
    eval_avg = round(all_up["avg_score"], 1) if all_up["avg_score"] is not None else None
    scored = all_up["audited_count"] or 0
    low_score_count = all_up["needs_attention_count"] or 0

    in_pc = _daily_mean(lifetime_qs, "tokens_in")
    out_pc = _daily_mean(lifetime_qs, "tokens_out")

    cost_pc = round(real_spend / convs, 4) if (real_spend is not None and convs) else None
    bot_share = (spend - real_spend) / spend if (spend and real_spend is not None) else None

    labor_rate = 18.0
    labor_hours = round((convs * 4.0) / 60.0, 1)
    labor_value = round(labor_hours * labor_rate, 2)
    net_savings = round(labor_value - (real_spend if real_spend is not None else 0.0), 2)

    chat_timestamps = list(lifetime_qs.values_list("timestamp", flat=True))
    after_hours_count = sum(1 for ts in chat_timestamps if ts and (ts.hour < 10 or ts.hour >= 19))
    after_hours_pct = round((after_hours_count / convs * 100), 1) if convs else 0.0

    model_mix = [
        {
            "model": row["model"] or "unknown",
            "conversations": row["c"],
            "share_pct": round(row["c"] / convs * 100, 1) if convs else 0.0,
        }
        for row in lifetime_qs.values("model").annotate(c=Count("chat_id")).order_by("-c")
    ]

    return {
        "month": "lifetime",
        "label": "Lifetime (Since June 1, 2026)",
        "is_lifetime": True,
        "is_current": False,
        "generated_at": timezone.now().isoformat(),
        "currency": "USD",
        "workspace_id": os.environ.get('ANTHROPIC_WORKSPACE_ID') or None,
        "cost_source_error": cost_err or tok_err,
        "shop_filtered": bool(shops),
        "spend_source": "logged_estimate" if shops else "billed",
        "spend": {
            "total": spend,
            "prev_total": None,
            "delta_pct": None,
            "projected_month_end": None,
            "daily": all_spend_daily,
            "by_surface": lifetime_surface_spend,
        },
        "tokens": {
            "input": tok_in,
            "output": tok_out,
            "prev_input": None,
            "prev_output": None,
            "input_delta_pct": None,
            "output_delta_pct": None,
            "daily": all_tok_daily,
            "cache_creation": total_creation,
            "cache_read": total_read,
            "cache_hit_rate": cache_hit_rate,
        },
        "conversations": {
            "total": convs,
            "prev_total": None,
            "delta_pct": None,
            "per_day_avg": per_day_avg,
            "busiest": busiest,
            "daily": daily_counts,
        },
        "eval_score": {
            "avg": eval_avg,
            "prev_avg": None,
            "delta_pct": None,
            "scored": scored,
            "total": convs,
            "coverage_pct": round(scored / convs * 100, 1) if convs else 0.0,
        },
        "labor_savings": {
            "labor_rate_hourly": labor_rate,
            "estimated_labor_hours": labor_hours,
            "estimated_labor_value": labor_value,
            "net_savings": net_savings,
            "after_hours_count": after_hours_count,
            "after_hours_pct": after_hours_pct,
        },
        "low_score_count": low_score_count,
        "per_conversation": {
            "tokens_in": in_pc,
            "tokens_out": out_pc,
            "prev_tokens_in": None,
            "prev_tokens_out": None,
            "tokens_in_delta_pct": None,
            "tokens_out_delta_pct": None,
            "cost": cost_pc,
            "prev_cost": None,
            "cost_delta_pct": None,
            "billed_spend": spend,
            "spend_excl_bot": round(real_spend, 2) if real_spend is not None else None,
            "bot_share_pct": round(bot_share * 100, 1) if bot_share is not None else None,
        },
        "model_mix": model_mix,
    }


_COMPONENT_CACHE_PREFIXES = ("model_rates", "spend_for", "tokens_for", "raw_usage_by_key")


def _bust_component_caches(month_starts):
    """Delete the per-month component caches the spend payloads are
    assembled from. A refresh that deletes only the assembled payload's
    own key quietly recomputes from these component caches instead --
    past months live in them for 24h, so the "refreshed" figures were
    the stale ones. That was the Lifetime Refresh bug: the lifetime
    branch deleted its shell key and nothing else."""
    for m in month_starts:
        for prefix in _COMPONENT_CACHE_PREFIXES:
            cache.delete(f"{prefix}:{m:%Y-%m}")


@api_login_required
def monthly_stats(request):
    refresh = request.GET.get("refresh", "").lower() in ("1", "true", "yes")
    month_param = request.GET.get("month")

    shops = _request_shops(request)
    if month_param == "lifetime":
        key = "monthly_stats:lifetime" + _shop_key_suffix(shops)
        if refresh:
            cache.delete(key)
            _bust_component_caches(lifetime_months())
        else:
            cached = cache.get(key)
            if cached is not None:
                return JsonResponse({**cached, "cached": True})
        payload = _build_lifetime_stats(shops)
        if not payload.get("cost_source_error") and not payload.get("error"):
            cache.set(key, payload, CURRENT_TTL)
        return JsonResponse(payload)

    current = current_month_start()

    month_start = current
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return JsonResponse({"error": "invalid month; expected YYYY-MM"}, status=400)
        month_start = parsed

    key = f"monthly_stats:{month_start:%Y-%m}" + _shop_key_suffix(shops)
    if refresh:
        cache.delete(key)
        _bust_component_caches([month_start])
    else:
        cached = cache.get(key)
        if cached is not None:
            return JsonResponse({**cached, "cached": True})

    payload = _build_stats(month_start, shops)
    if not payload.get("cost_source_error") and not payload.get("error"):
        cache.set(key, payload, CURRENT_TTL if month_start == current else PAST_TTL)
    return JsonResponse(payload)


@api_login_required
def model_rates(request):
    """Effective $/token rate per model this month, straight from Anthropic's
    own billing data (see AnthropicAdapter.get_model_rates) - not a hardcoded
    price table, so it stays correct if Anthropic changes prices."""
    refresh = request.GET.get("refresh", "").lower() in ("1", "true", "yes")
    month_param = request.GET.get("month")
    current = current_month_start()

    month_start = current
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return JsonResponse({"error": "invalid month; expected YYYY-MM"}, status=400)
        month_start = parsed

    key = f"model_rates:{month_start:%Y-%m}"
    if refresh:
        cache.delete(key)
    else:
        cached = cache.get(key)
        if cached is not None:
            return JsonResponse({**cached, "cached": True})

    payload = _rates_resp_for(month_start)
    return JsonResponse(payload)


@api_login_or_token_required
def usage_by_key(request):
    """Per-API-key token usage + an estimated $ cost this month, combining
    AnthropicAdapter.get_usage_by_key (real per-key token counts) with
    get_model_rates (this month's real effective $/token per model, from
    model_rates above). The per-key dollar figure is necessarily an
    estimate -- Anthropic's cost_report has no per-key breakdown to derive a
    real billed figure from (see get_usage_by_key's docstring) -- so this
    multiplies each key's per-model token counts by that model's blended
    rate rather than reporting Anthropic's own billed cost per key. Each
    token type (uncached input, output, cache creation, cache read) is
    priced at its own rate -- lumping cache tokens into the plain input/
    output rate (or dropping them) would misprice every cache-hit turn and
    make this panel's rows unable to sum to the "Anthropic spend" KPI,
    which does include cache costs (see get_cost).

    Unlike get_usage_by_key itself (deliberately unscoped -- it exists to
    show every key with usage, expected or not), this VIEW filters its
    output down to ANTHROPIC_COSTAPP_API_KEY_IDS when set, the same key-id list
    that already scopes the "Anthropic spend"/"Tokens" KPIs -- so this
    panel reads as "usage by *our* keys" rather than every key in the org,
    and its rows sum to the same spend total shown elsewhere on the page.

    The keys the filter drops are NOT discarded: they come back as
    "untracked_keys" (same row shape, priced the same way). A key the
    estate forgot to register -- a rotated key whose new id never made it
    into ANTHROPIC_COSTAPP_API_KEY_IDS, say -- is otherwise invisible in
    every total while it keeps spending; returning it here makes the
    blind spot itself visible on the panel (and alarmable) instead of
    silent. When the id list is unset there is no filter, so every key
    lands in "keys" and "untracked_keys" is empty."""
    refresh = request.GET.get("refresh", "").lower() in ("1", "true", "yes")
    month_param = request.GET.get("month")

    if month_param == "lifetime":
        key = "usage_by_key:lifetime"
        if not refresh:
            cached = cache.get(key)
            if cached is not None:
                return JsonResponse({**cached, "cached": True})

        months = lifetime_months()
        allowed_ids = set(app_api_key_ids())
        aggregated_keys = {}
        aggregated_untracked = {}
        ws_id = None
        err = None

        for m in months:
            usage_resp = base_views.llmprovider.get_usage_by_key(year=m.year, month=m.month)
            if not isinstance(usage_resp, dict) or usage_resp.get("error"):
                if not err and isinstance(usage_resp, dict):
                    err = usage_resp.get("error")
                continue
            if not ws_id:
                ws_id = usage_resp.get("workspace_id")
            rates = _rates_for(m)
            raw_keys = usage_resp.get("keys", [])

            for k in raw_keys:
                kid = k["api_key_id"]
                target = aggregated_keys
                if allowed_ids and kid not in allowed_ids:
                    target = aggregated_untracked
                if kid not in target:
                    target[kid] = {
                        "api_key_id": kid,
                        "name": k.get("name") or kid,
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "estimated_cost": 0.0,
                    }
                target[kid]["input_tokens"] += k.get("input_tokens", 0)
                target[kid]["output_tokens"] += k.get("output_tokens", 0)
                for model, tok in k.get("by_model", {}).items():
                    rate = _rate_for(rates, model) or {}
                    cost = (
                        tok.get("uncached_input_tokens", 0) * rate.get("input", 0)
                        + tok.get("output_tokens", 0) * rate.get("output", 0)
                        + tok.get("cache_creation_tokens", 0) * rate.get("cache_creation", 0)
                        + tok.get("cache_read_tokens", 0) * rate.get("cache_read", 0)
                    )
                    target[kid]["estimated_cost"] += cost

        keys = list(aggregated_keys.values())
        for k in keys:
            k["estimated_cost"] = round(k["estimated_cost"], 2)
        keys.sort(key=lambda k: k["estimated_cost"], reverse=True)

        untracked_keys = list(aggregated_untracked.values())
        for k in untracked_keys:
            k["estimated_cost"] = round(k["estimated_cost"], 2)
        untracked_keys.sort(key=lambda k: k["estimated_cost"], reverse=True)

        payload = {
            "month": "lifetime",
            "is_lifetime": True,
            "keys": keys,
            "untracked_keys": untracked_keys,
            "workspace_id": ws_id,
            "estimated": True,
            "error": err if not keys else None,
        }
        cache.set(key, payload, CURRENT_TTL)
        return JsonResponse(payload)

    current = current_month_start()

    month_start = current
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return JsonResponse({"error": "invalid month; expected YYYY-MM"}, status=400)
        month_start = parsed

    key = f"usage_by_key:{month_start:%Y-%m}"
    if refresh:
        cache.delete(key)
        cache.delete(f"raw_usage_by_key:{month_start:%Y-%m}")
    else:
        cached = cache.get(key)
        if cached is not None:
            return JsonResponse({**cached, "cached": True})

    usage_resp = _raw_usage_by_key(month_start)
    if not isinstance(usage_resp, dict) or usage_resp.get("error"):
        err = usage_resp.get("error") if isinstance(usage_resp, dict) else "usage source unavailable"
        payload = {"keys": [], "untracked_keys": [], "workspace_id": None, "estimated": True, "error": err}
        return JsonResponse(payload)

    rates = _rates_for(month_start)

    allowed_ids = set(app_api_key_ids())
    raw_keys = usage_resp.get("keys", [])

    keys = []
    untracked_keys = []
    for k in raw_keys:
        estimated_cost = 0.0
        for model, tok in k.get("by_model", {}).items():
            # _rate_for, not an exact dict lookup: Anthropic doesn't always
            # key a model identically across its own reports (seen with
            # claude-haiku-5-5), and the rate map keys are normalized.
            rate = _rate_for(rates, model) or {}
            estimated_cost += tok.get("uncached_input_tokens", 0) * rate.get("input", 0)
            estimated_cost += tok.get("output_tokens", 0) * rate.get("output", 0)
            estimated_cost += tok.get("cache_creation_tokens", 0) * rate.get("cache_creation", 0)
            estimated_cost += tok.get("cache_read_tokens", 0) * rate.get("cache_read", 0)
        row = {
            "api_key_id": k["api_key_id"],
            "name": k["name"],
            "input_tokens": k["input_tokens"],
            "output_tokens": k["output_tokens"],
            "estimated_cost": round(estimated_cost, 2),
        }
        if allowed_ids and k["api_key_id"] not in allowed_ids:
            untracked_keys.append(row)
        else:
            keys.append(row)
    keys.sort(key=lambda k: k["estimated_cost"], reverse=True)
    untracked_keys.sort(key=lambda k: k["estimated_cost"], reverse=True)

    payload = {
        "keys": keys,
        "untracked_keys": untracked_keys,
        "workspace_id": usage_resp.get("workspace_id"),
        "estimated": True,
    }
    cache.set(key, payload, CURRENT_TTL if month_start == current else PAST_TTL)
    return JsonResponse(payload)


def _cost_reconciliation_for(month_start, shops=None):
    """Single-month reconciliation payload, shared by the cost_reconciliation
    endpoint and C3's verdict cards: billed Anthropic spend (chat-key-scoped,
    the same numerator cost_pc uses) vs. this month's summed per-chat/
    per-message LOGGED token estimates. Returns the payload dict the view
    JSON-serializes; no request parsing or cache handling here."""
    current = current_month_start()

    # Same one-fetch-per-month sharing as _build_stats above -- get_cost
    # needs this month's whole-org rate regardless, and _logged_spend_split
    # below needs the identical rate for its own pricing.
    rates_resp = _rates_resp_for(month_start)
    if month_start == current and (rates_resp.get("error") or not rates_resp.get("rates")):
        prev_rates_resp = _rates_resp_for(prev_month(month_start))
        if prev_rates_resp.get("rates"):
            rates_resp = prev_rates_resp
    spend, _, cost_err = _spend_for(month_start, rates_resp)
    rates = _rates_from_resp(rates_resp) if spend is not None else {}
    split = _logged_spend_split(month_start, rates, shops=shops)
    logged_spend = round(split["real"] + split["bot"], 2)

    if shops:
        # Billed spend is org-wide and can't be split by shop; the logged
        # side is still meaningful for the filtered population.
        return {
            "month": month_start.strftime("%Y-%m"),
            "billed_spend": None,
            "logged_spend": logged_spend,
            "real_spend": round(split["real"], 2),
            "bot_spend": round(split["bot"], 2),
            "unaccounted": None,
            "shop_filtered": True,
            "shop_note": "Billed spend is org-wide and can't be split by shop.",
            "chat_scope_is_app_wide": _chat_scope_is_app_wide(),
            "cost_source_error": cost_err,
        }

    return {
        "month": month_start.strftime("%Y-%m"),
        "billed_spend": spend,
        "logged_spend": logged_spend,
        "real_spend": round(split["real"], 2),
        "bot_spend": round(split["bot"], 2),
        "unaccounted": round(spend - logged_spend, 2) if spend is not None else None,
        "chat_scope_is_app_wide": _chat_scope_is_app_wide(),
        "cost_source_error": cost_err,
    }


@api_login_required
def cost_reconciliation(request):
    """Billed Anthropic spend (chat-key-scoped -- the same numerator cost_pc
    uses) vs. this month's summed per-chat/per-message LOGGED token
    estimates (_logged_spend_split's real+bot total). The gap
    ("unaccounted") is chat-key spend with no matching Message row --
    rejected probes, failed requests, calls the chatbot never logged.
    `chat_scope_is_app_wide` warns when ANTHROPIC_CHATBOT_API_KEY_IDS isn't
    set: in that state both sides of this reconciliation (and cost_pc's own
    numerator) are still scoped to every key this app has issued -- AI
    Search Curator/narrative/report included, not chat alone."""
    refresh = request.GET.get("refresh", "").lower() in ("1", "true", "yes")
    month_param = request.GET.get("month")
    shops = _request_shops(request)

    if month_param == "lifetime":
        key = "cost_reconciliation:lifetime" + _shop_key_suffix(shops)
        if refresh:
            cache.delete(key)
        else:
            cached = cache.get(key)
            if cached is not None:
                return JsonResponse({**cached, "cached": True})

        months = lifetime_months()
        total_billed = 0.0
        total_real = 0.0
        total_bot = 0.0
        cost_err = None
        has_billed = False

        for m in months:
            rates_resp = _rates_resp_for(m)
            if m == current_month_start() and (rates_resp.get("error") or not rates_resp.get("rates")):
                prev_rates_resp = _rates_resp_for(prev_month(m))
                if prev_rates_resp.get("rates"):
                    rates_resp = prev_rates_resp
            spend, _, m_cost_err = _spend_for(m, rates_resp)
            if m_cost_err and not cost_err:
                cost_err = m_cost_err
            rates = _rates_from_resp(rates_resp) if spend is not None else {}
            split = _logged_spend_split(m, rates, shops=shops)
            total_real += split.get("real", 0.0)
            total_bot += split.get("bot", 0.0)
            if spend is not None:
                has_billed = True
                total_billed += spend

        billed_spend = round(total_billed, 2) if has_billed and not shops else None
        logged_spend = round(total_real + total_bot, 2)
        payload = {
            "month": "lifetime",
            "is_lifetime": True,
            "billed_spend": billed_spend,
            "logged_spend": logged_spend,
            "real_spend": round(total_real, 2),
            "bot_spend": round(total_bot, 2),
            "unaccounted": round(billed_spend - logged_spend, 2) if billed_spend is not None else None,
            "shop_filtered": bool(shops),
            "chat_scope_is_app_wide": _chat_scope_is_app_wide(),
            "cost_source_error": cost_err,
        }
        if not cost_err:
            cache.set(key, payload, CURRENT_TTL)
        return JsonResponse(payload)

    current = current_month_start()

    month_start = current
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return JsonResponse({"error": "invalid month; expected YYYY-MM"}, status=400)
        month_start = parsed

    key = f"cost_reconciliation:{month_start:%Y-%m}" + _shop_key_suffix(shops)
    if refresh:
        cache.delete(key)
        cache.delete(f"spend_for:{month_start:%Y-%m}")
        cache.delete(f"model_rates:{month_start:%Y-%m}")
    else:
        cached = cache.get(key)
        if cached is not None:
            return JsonResponse({**cached, "cached": True})

    payload = _cost_reconciliation_for(month_start, shops)
    if not payload["cost_source_error"]:
        cache.set(key, payload, CURRENT_TTL if month_start == current else PAST_TTL)
    return JsonResponse(payload)


def _shop_cache_buckets(month_start, shops):
    """Per-model cache token buckets for a shop-filtered population, built
    from Message rows (Chat.tokens_in stands in for uncached input -- the
    usage report's per-key breakdown can't be split by shop)."""
    start_dt, end_dt = month_range(month_start)
    buckets = {}
    rows = (
        Message.objects.filter(
            chat__timestamp__gte=start_dt,
            chat__timestamp__lt=end_dt,
            chat__likely_automated=False,
            chat__is_probe=False,
            chat__shop__in=list(shops),
        )
        .values("model")
        .annotate(
            uncached=Sum("tokens_in"),
            out=Sum("tokens_out"),
            cc=Sum("cache_creation_tokens"),
            cr=Sum("cache_read_tokens"),
        )
    )
    for r in rows:
        buckets[r["model"] or "unknown"] = {
            "uncached_input_tokens": r["uncached"] or 0,
            "output_tokens": r["out"] or 0,
            "cache_creation_tokens": r["cc"] or 0,
            "cache_read_tokens": r["cr"] or 0,
        }
    return buckets


def _cache_economics_for(month_start, shops=None):
    """Single-month cache-economics payload, shared by the cache_economics
    endpoint and C3's verdict cards: reads-per-write reuse ratio plus the
    estimated $ actually spent on cached input vs. a baseline pricing the
    same tokens as though none had ever been cached. Returns the payload
    dict the view JSON-serializes; no request parsing or cache handling
    here. The deterministic `verdict` ("helping"/"hurting"/"no_data") is a
    clean savings>0 check, not a judgment call, so it's computed here rather
    than routed through the LLM-generated cost commentary elsewhere."""
    if shops:
        buckets, usage_err = _shop_cache_buckets(month_start, shops), None
    else:
        buckets, usage_err = _chat_cache_buckets(month_start)
    rates = _rates_for(month_start)

    total_creation = sum(b["cache_creation_tokens"] for b in buckets.values())
    total_read = sum(b["cache_read_tokens"] for b in buckets.values())
    reads_per_write = round(total_read / total_creation, 2) if total_creation else None

    actual_cost = 0.0
    baseline_cost = 0.0
    # "Investment" is the write premium over plain input (what you paid extra
    # to put content in the cache); "return" is the read discount off plain
    # input (what you got back for reading it). roi_multiple = return /
    # investment, so a non-technical reader can read it as "$X back for
    # every $1 spent enabling caching" instead of a token-count ratio.
    investment = 0.0
    returned = 0.0
    priced_any = False
    for model, tok in buckets.items():
        # _rate_for, not an exact dict lookup: the usage report's model
        # key and the rate map's key don't always match exactly.
        rate = _rate_for(rates, model) or {}
        input_rate = rate.get("input")
        if not input_rate:
            continue
        priced_any = True
        uncached = tok["uncached_input_tokens"]
        creation = tok["cache_creation_tokens"]
        read = tok["cache_read_tokens"]
        cache_creation_rate = rate.get("cache_creation")
        cache_read_rate = rate.get("cache_read")
        actual_cost += uncached * input_rate
        actual_cost += creation * (cache_creation_rate or 0)
        actual_cost += read * (cache_read_rate or 0)
        baseline_cost += (uncached + creation + read) * input_rate
        if cache_creation_rate is not None:
            investment += creation * max(cache_creation_rate - input_rate, 0)
        if cache_read_rate is not None:
            returned += read * max(input_rate - cache_read_rate, 0)

    savings = round(baseline_cost - actual_cost, 2) if priced_any else None
    savings_pct = round(savings / baseline_cost * 100, 1) if priced_any and baseline_cost else None
    roi_multiple = round(returned / investment, 2) if investment else None

    if total_creation == 0 or not priced_any:
        verdict = "no_data"
    elif savings is not None and savings > 0:
        verdict = "helping"
    else:
        verdict = "hurting"

    return {
        "month": month_start.strftime("%Y-%m"),
        "cache_read_tokens": total_read,
        "cache_creation_tokens": total_creation,
        "reads_per_write": reads_per_write,
        "actual_cost": round(actual_cost, 2) if priced_any else None,
        "baseline_cost": round(baseline_cost, 2) if priced_any else None,
        "savings": savings,
        "savings_pct": savings_pct,
        "roi_multiple": roi_multiple,
        "verdict": verdict,
        "shop_filtered": bool(shops),
        "chat_scope_is_app_wide": _chat_scope_is_app_wide(),
        "cost_source_error": usage_err,
    }


@api_login_required
def cache_economics(request):
    """Prompt-cache economics for the chat surface this month: a reads-per-
    write reuse ratio (a plain token-count ratio, so it degrades gracefully
    without rate data) plus an estimated $ actually spent on that input vs.
    a baseline of pricing the same tokens as though none of them had ever
    been cached -- the "no caching at all" comparison the break-even framing
    needs, not a different-TTL comparison. Cache reads bill at Anthropic's
    steep discount and cache writes at a premium over plain input, so this
    prices each token type at its own rate via _rates_for's whole-org unit
    rates, same as cost_reconciliation/usage_by_key. Same chat_api_key_ids()
    scope as cost_reconciliation, so it carries the same chat_scope_is_app_wide
    caveat when ANTHROPIC_CHATBOT_API_KEY_IDS is unset.

    Also returns `roi_multiple` ($ returned via the read discount per $1
    "invested" via the write premium -- see the inline comment above the
    loop) and a deterministic `verdict` ("helping"/"hurting"/"no_data") so
    the frontend can render a plain-language take for a non-technical
    reader instead of just the raw numbers. The verdict is a clean
    savings>0 check, not a judgment call, so it's computed here rather
    than routed through the LLM-generated cost commentary elsewhere on
    the dashboard."""
    refresh = request.GET.get("refresh", "").lower() in ("1", "true", "yes")
    month_param = request.GET.get("month")
    shops = _request_shops(request)

    if month_param == "lifetime":
        key = "cache_economics:lifetime" + _shop_key_suffix(shops)
        if refresh:
            cache.delete(key)
        else:
            cached = cache.get(key)
            if cached is not None:
                return JsonResponse({**cached, "cached": True})

        months = lifetime_months()
        total_creation = 0
        total_read = 0
        actual_cost = 0.0
        baseline_cost = 0.0
        investment = 0.0
        returned = 0.0
        priced_any = False
        usage_err = None

        for m in months:
            if shops:
                buckets, m_err = _shop_cache_buckets(m, shops), None
            else:
                buckets, m_err = _chat_cache_buckets(m)
                if m_err and not usage_err:
                    usage_err = m_err
            rates = _rates_for(m)
            for model, tok in buckets.items():
                creation = tok.get("cache_creation_tokens", 0)
                read = tok.get("cache_read_tokens", 0)
                uncached = tok.get("uncached_input_tokens", 0)
                total_creation += creation
                total_read += read
                rate = _rate_for(rates, model) or {}
                input_rate = rate.get("input")
                if not input_rate:
                    continue
                priced_any = True
                cache_creation_rate = rate.get("cache_creation")
                cache_read_rate = rate.get("cache_read")
                actual_cost += uncached * input_rate
                actual_cost += creation * (cache_creation_rate or 0)
                actual_cost += read * (cache_read_rate or 0)
                baseline_cost += (uncached + creation + read) * input_rate
                if cache_creation_rate is not None:
                    investment += creation * max(cache_creation_rate - input_rate, 0)
                if cache_read_rate is not None:
                    returned += read * max(input_rate - cache_read_rate, 0)

        reads_per_write = round(total_read / total_creation, 2) if total_creation else None
        savings = round(baseline_cost - actual_cost, 2) if priced_any else None
        savings_pct = round(savings / baseline_cost * 100, 1) if priced_any and baseline_cost else None
        roi_multiple = round(returned / investment, 2) if investment else None

        if total_creation == 0 or not priced_any:
            verdict = "no_data"
        elif savings is not None and savings > 0:
            verdict = "helping"
        else:
            verdict = "hurting"

        payload = {
            "month": "lifetime",
            "is_lifetime": True,
            "cache_read_tokens": total_read,
            "cache_creation_tokens": total_creation,
            "reads_per_write": reads_per_write,
            "actual_cost": round(actual_cost, 2) if priced_any else None,
            "baseline_cost": round(baseline_cost, 2) if priced_any else None,
            "savings": savings,
            "savings_pct": savings_pct,
            "roi_multiple": roi_multiple,
            "verdict": verdict,
            "shop_filtered": bool(shops),
            "chat_scope_is_app_wide": _chat_scope_is_app_wide(),
            "cost_source_error": usage_err,
        }
        if not usage_err:
            cache.set(key, payload, CURRENT_TTL)
        return JsonResponse(payload)

    current = current_month_start()

    month_start = current
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return JsonResponse({"error": "invalid month; expected YYYY-MM"}, status=400)
        month_start = parsed

    key = f"cache_economics:{month_start:%Y-%m}" + _shop_key_suffix(shops)
    if refresh:
        cache.delete(key)
        cache.delete(f"raw_usage_by_key:{month_start:%Y-%m}")
        cache.delete(f"model_rates:{month_start:%Y-%m}")
    else:
        cached = cache.get(key)
        if cached is not None:
            return JsonResponse({**cached, "cached": True})

    payload = _cache_economics_for(month_start, shops)
    if not payload["cost_source_error"]:
        cache.set(key, payload, CURRENT_TTL if month_start == current else PAST_TTL)
    return JsonResponse(payload)


COMMERCIAL_IMPACT_METHODOLOGY = (
    "Influenced revenue = revenue from products the assistant recommended (main + add-on picks), "
    "at price paid after discounts. Excludes shipping/tax. Spend = this app's Anthropic API cost "
    "(same chat-surface scoping as the dashboard). A conversation counts as converting when at "
    "least one attributed order links to its chat id. Orders linked to test (probe) chats are "
    "excluded from revenue, just as test chats are excluded from spend; orders with no linked "
    "chat are included and counted as unlinked."
)

# --- Curator-vs-chat surface split (AI Curator redesign, PR 3) -------------
# Additive only: every pre-existing response field is unchanged. The split
# answers "can the cost app tell curator conversion from chat conversion?"
# which it previously could not (AttributedOrder.surfaces was stored but
# never read, and CartEvent had no surface at all).
#
# Bucketing rule (documented choice): an AttributedOrder whose `surfaces`
# list includes "ai_curator" counts in the curator bucket; one that
# includes "chat" counts in the chat bucket. An order with BOTH surfaces
# counts in BOTH buckets (it was genuinely influenced by both) AND is
# broken out separately in the `both_surfaces_*` figures, so
# curator + chat - both == orders with at least one known surface.
# Orders with no/unknown surfaces count only in the totals.
CURATOR_SURFACE = "ai_curator"
CHAT_SURFACE = "chat"


def _order_surface_split(orders):
    """Surface split over an iterable of AttributedOrder rows (or dicts
    with `surfaces` / `influenced_revenue`). Returns flat fields safe to
    splat into a payload dict."""
    curator_rev = Decimal("0")
    chat_rev = Decimal("0")
    both_rev = Decimal("0")
    curator_count = 0
    chat_count = 0
    both_count = 0
    for o in orders:
        if isinstance(o, dict):
            surfaces = o.get("surfaces")
            amount = o.get("influenced_revenue") or Decimal("0")
        else:
            surfaces = getattr(o, "surfaces", None)
            amount = getattr(o, "influenced_revenue", None) or Decimal("0")
        if not isinstance(amount, Decimal):
            try:
                amount = Decimal(str(amount))
            except Exception:
                amount = Decimal("0")
        surface_set = set(surfaces) if isinstance(surfaces, (list, tuple, set)) else set()
        is_curator = CURATOR_SURFACE in surface_set
        is_chat = CHAT_SURFACE in surface_set
        if is_curator:
            curator_rev += amount
            curator_count += 1
        if is_chat:
            chat_rev += amount
            chat_count += 1
        if is_curator and is_chat:
            both_rev += amount
            both_count += 1
    return {
        "curator_influenced_revenue": float(curator_rev),
        "chat_influenced_revenue": float(chat_rev),
        "both_surfaces_influenced_revenue": float(both_rev),
        "curator_orders_count": curator_count,
        "chat_orders_count": chat_count,
        "both_surfaces_orders_count": both_count,
    }


def _cart_event_surface_split(event_rows):
    """Surface split over CartEvent dict rows (values() with surface /
    is_bundle / session_id). Event counts are literal add-to-cart events;
    session counts are distinct session_ids per surface."""
    curator_events = chat_events = storefront_events = bundle_events = 0
    curator_sessions = set()
    chat_sessions = set()
    storefront_sessions = set()
    for ev in event_rows:
        surface = ev.get("surface") or "storefront"
        session_id = ev.get("session_id")
        if ev.get("is_bundle"):
            bundle_events += 1
        if surface == CURATOR_SURFACE:
            curator_events += 1
            if session_id:
                curator_sessions.add(session_id)
        elif surface == CHAT_SURFACE:
            chat_events += 1
            if session_id:
                chat_sessions.add(session_id)
        elif surface == "storefront":
            storefront_events += 1
            if session_id:
                storefront_sessions.add(session_id)
    return {
        "curator_cart_events": curator_events,
        "chat_cart_events": chat_events,
        "storefront_cart_events": storefront_events,
        "bundle_cart_events": bundle_events,
        "curator_cart_sessions": len(curator_sessions),
        "chat_cart_sessions": len(chat_sessions),
        "storefront_cart_sessions": len(storefront_sessions),
    }


def _impact_orders(month_param, shops):
    """The AttributedOrder queryset behind commercial_impact's revenue --
    shared verbatim by the headline view and the orders drill-down
    (commercial_impact_orders) so the per-order list always ties to the
    card's figure for the same window and shop filter.

    Revenue follows the test-traffic doctrine spend uses: orders linked
    to a probe (test) chat are excluded. Orders with NO linked chat
    cannot be proven tests, so they stay in -- commercial_impact
    surfaces them as unlinked_orders, the join-key canary.

    Returns (orders, month_label, is_lifetime, error_response); on an
    invalid month param orders/month_label are None and error_response
    is the same 400 commercial_impact returns.
    """
    if month_param == "lifetime":
        range_start = timezone.make_aware(datetime(2026, 6, 1))
        orders = AttributedOrder.objects.filter(
            order_created_at__gte=range_start
        ).exclude(chat__is_probe=True)
        if shops:
            orders = orders.filter(shop__in=list(shops))
        return orders, "lifetime", True, None

    month_start = current_month_start()
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return None, None, False, JsonResponse(
                {"error": "invalid month; expected YYYY-MM"}, status=400
            )
        month_start = parsed
    start, end = month_range(month_start)
    orders = AttributedOrder.objects.filter(
        order_created_at__gte=start, order_created_at__lt=end
    ).exclude(chat__is_probe=True)
    if shops:
        orders = orders.filter(shop__in=list(shops))
    return orders, month_start.strftime("%Y-%m"), False, None


@api_login_or_token_required
def commercial_impact(request):
    """Rufus-style commercial metrics for the store, in plain numbers: AI spend
    vs chat-influenced revenue, return per $1 of AI spend, and the share of
    conversations ending in purchase. Revenue comes from AttributedOrder rows
    ingested via log_attribution/ (the chatbot's ENG-161 attribution pipeline);
    spend reuses _spend_for's chat-surface-scoped figure so both sides of the
    ratio describe the same traffic.

    The methodology string is part of the response on purpose -- the brief's
    $12B figure ships with "methodology undisclosed"; this panel shows its work.
    """
    month_param = request.GET.get("month")
    shops = _request_shops(request)
    refresh = request.GET.get("refresh", "").lower() in ("1", "true", "yes")

    if month_param == "lifetime":
        key = "commercial_impact:lifetime" + _shop_key_suffix(shops)
        if refresh:
            cache.delete(key)
            _bust_component_caches(lifetime_months())
        else:
            cached = cache.get(key)
            if cached is not None:
                return JsonResponse({**cached, "cached": True})

        months = lifetime_months()
        total_spend = 0.0
        cost_err = None
        production_filter = _is_production_filter(shops)
        for m in months:
            rates_resp = _rates_resp_for(m)
            rates = _rates_from_resp(rates_resp)
            if shops:
                m_spend = _shop_filtered_figures(m, rates, shops)["spend"]
                if production_filter:
                    # Retired production key's legacy total for the month --
                    # keeps this panel's spend in step with the dashboard's
                    # (see _build_stats' production branch).
                    m_spend = round(m_spend + _legacy_spend_for(m), 2)
                m_err = None
            else:
                m_spend, _, m_err = _spend_for(m, rates_resp)
            if m_err and not cost_err:
                cost_err = m_err
            if m_spend:
                total_spend += m_spend

        # The revenue queryset lives in _impact_orders, shared with the
        # orders drill-down so the list ties to this headline.
        orders, _label, _is_lt, _err = _impact_orders(month_param, shops)
        revenue = sum((o.influenced_revenue for o in orders), Decimal("0"))
        by_currency = {}
        for o in orders:
            by_currency[o.currency] = by_currency.get(o.currency, Decimal("0")) + o.influenced_revenue
        currency = max(by_currency, key=by_currency.get) if by_currency else "USD"
        convs = sum(_chat_qs(m, shops).count() for m in months)
        converting = orders.values("chat_id_raw").distinct().count()
        unlinked = orders.filter(chat__isnull=True).count()
        surface_split = _order_surface_split(list(orders))
        payload = {
            **surface_split,
            "surface_split": surface_split,
            "month": "lifetime",
            "is_lifetime": True,
            "spend": round(total_spend, 2),
            "influenced_revenue": float(revenue),
            "revenue_per_dollar": round(float(revenue) / total_spend, 2) if total_spend else None,
            "currency": currency,
            "mixed_currencies": len(by_currency) > 1,
            "orders_count": orders.count(),
            "conversations": convs,
            "converting_conversations": converting,
            "conversion_rate": round(converting / convs, 4) if convs else None,
            "unlinked_orders": unlinked,
            "shop_filtered": bool(shops),
            "spend_source": "logged_estimate" if shops else "billed",
            "methodology": COMMERCIAL_IMPACT_METHODOLOGY,
            "data_as_of": timezone.now().isoformat(),
            "cost_source_error": cost_err,
        }
        if not cost_err:
            cache.set(key, payload, CURRENT_TTL)
        return JsonResponse(payload)

    current = current_month_start()

    month_start = current
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return JsonResponse({"error": "invalid month; expected YYYY-MM"}, status=400)
        month_start = parsed

    key = f"commercial_impact:{month_start:%Y-%m}" + _shop_key_suffix(shops)
    if refresh:
        cache.delete(key)
        _bust_component_caches([month_start])
    else:
        cached = cache.get(key)
        if cached is not None:
            return JsonResponse({**cached, "cached": True})

    rates_resp = _rates_resp_for(month_start)
    rates = _rates_from_resp(rates_resp)
    if shops:
        # Billed spend is org-wide; price the filtered population from its
        # own logged tokens instead.
        spend = _shop_filtered_figures(month_start, rates, shops)["spend"]
        if _is_production_filter(shops):
            # Retired production key's legacy total for the month -- see
            # the lifetime branch above.
            spend = round(spend + _legacy_spend_for(month_start), 2)
        cost_err = None
    else:
        spend, _, cost_err = _spend_for(month_start, rates_resp)

    # Same shared queryset as the lifetime branch (see _impact_orders);
    # an invalid month already returned 400 above, so _err is None here.
    orders, _label, _is_lt, _err = _impact_orders(month_param, shops)

    revenue = sum((o.influenced_revenue for o in orders), Decimal("0"))
    by_currency = {}
    for o in orders:
        by_currency[o.currency] = by_currency.get(o.currency, Decimal("0")) + o.influenced_revenue
    currency = max(by_currency, key=by_currency.get) if by_currency else "USD"

    convs = _chat_qs(month_start, shops).count()
    converting = orders.values("chat_id_raw").distinct().count()
    unlinked = orders.filter(chat__isnull=True).count()
    surface_split = _order_surface_split(list(orders))

    payload = {
        **surface_split,
        "surface_split": surface_split,
        "month": month_start.strftime("%Y-%m"),
        "spend": spend,
        "influenced_revenue": float(revenue),
        "revenue_per_dollar": round(float(revenue) / spend, 2) if spend else None,
        "currency": currency,
        "mixed_currencies": len(by_currency) > 1,
        "orders_count": orders.count(),
        "conversations": convs,
        "converting_conversations": converting,
        "conversion_rate": round(converting / convs, 4) if convs else None,
        "unlinked_orders": unlinked,
        "shop_filtered": bool(shops),
        "spend_source": "logged_estimate" if shops else "billed",
        "methodology": COMMERCIAL_IMPACT_METHODOLOGY,
        "data_as_of": timezone.now().isoformat(),
        "cost_source_error": cost_err,
    }
    if not cost_err:
        cache.set(key, payload, CURRENT_TTL if month_start == current else PAST_TTL)
    return JsonResponse(payload)


@api_login_or_token_required
def commercial_impact_orders(request):
    """Per-order drill-down behind commercial_impact's headline revenue:
    every AttributedOrder in the SAME filtered queryset (see
    _impact_orders -- probe-linked orders excluded, unlinked orders in),
    newest first, with the totals computed over the returned rows so the
    list provably ties to the card's influenced_revenue / orders_count
    for the same window and shop filter.

    Rows carry `linked` / `chat_id` so the dashboard can link each order
    to its conversation's page (/chats?chat=<id>); an unlinked order is
    a real state (attribution arrived for a chat that was never logged),
    not an error, and renders as "No linked chat".
    """
    shops = _request_shops(request)
    orders, month_label, is_lifetime, error = _impact_orders(
        request.GET.get("month"), shops
    )
    if error is not None:
        return error

    rows = []
    revenue = Decimal("0")
    by_currency = {}
    unlinked = 0
    for o in orders.order_by("-order_created_at", "-id"):
        revenue += o.influenced_revenue
        by_currency[o.currency] = (
            by_currency.get(o.currency, Decimal("0")) + o.influenced_revenue
        )
        linked = o.chat_id is not None
        if not linked:
            unlinked += 1
        rows.append(
            {
                "order_id": o.order_id,
                "shop": o.shop,
                "order_date": (
                    o.order_created_at.isoformat() if o.order_created_at else None
                ),
                "influenced_revenue": float(o.influenced_revenue),
                "currency": o.currency,
                "chat_id": o.chat_id,
                "linked": linked,
            }
        )
    currency = max(by_currency, key=by_currency.get) if by_currency else "USD"
    return JsonResponse(
        {
            "month": month_label,
            "is_lifetime": is_lifetime,
            "influenced_revenue": float(revenue),
            "orders_count": len(rows),
            "unlinked_orders": unlinked,
            "currency": currency,
            "mixed_currencies": len(by_currency) > 1,
            "shop_filtered": bool(shops),
            "orders": rows,
            "data_as_of": timezone.now().isoformat(),
        }
    )


# The accuracy feed's attention line: the same "< 65 needs attention"
# definition the investigation queue and verdicts apply to v5-rubric
# grades (the line moved 75 -> 65 with the v5 Sonnet judge, PR #149).
ACCURACY_ATTENTION_LINE = 65


def _accuracy_month(month_start, shops):
    """One month of the accuracy series, over exactly the population the
    dashboard headline uses: _chat_qs (real chats only) with a grade.
    mean_score reuses _eval_avg so the feed can never drift from the
    homepage number; the breakdown querysets below apply the same
    scored filter to the same queryset."""
    qs = _chat_qs(month_start, shops).filter(evaluation_score__isnull=False)
    scored = qs.count()
    below = qs.filter(evaluation_score__lt=ACCURACY_ATTENTION_LINE).count()
    bands = {
        "ge_90": qs.filter(evaluation_score__gte=90).count(),
        "75_89": qs.filter(
            evaluation_score__gte=75, evaluation_score__lt=90
        ).count(),
        "65_74": qs.filter(
            evaluation_score__gte=65, evaluation_score__lt=75
        ).count(),
        "40_64": qs.filter(
            evaluation_score__gte=40, evaluation_score__lt=65
        ).count(),
        "lt_40": qs.filter(evaluation_score__lt=40).count(),
    }
    rubric_versions = sorted(
        v
        for v in qs.values_list("evaluation_rubric_version", flat=True).distinct()
        if v
    )
    intents = [
        {
            "intent": row["intent_primary_v3"],
            "mean_score": round(row["mean"], 1),
            "scored_chats": row["n"],
        }
        for row in qs.exclude(intent_primary_v3__isnull=True)
        .exclude(intent_primary_v3="")
        .values("intent_primary_v3")
        .annotate(mean=Avg("evaluation_score"), n=Count("chat_id"))
        .order_by("intent_primary_v3")
    ]
    return {
        "month": f"{month_start:%Y-%m}",
        "mean_score": _eval_avg(month_start, shops),
        "scored_chats": scored,
        "below_attention": below,
        "below_attention_pct": round(below * 100 / scored, 1) if scored else None,
        "rubric_versions": rubric_versions,
        "bands": bands,
        "intents": intents,
    }


@api_login_or_token_required
def accuracy(request):
    """Monthly chatbot-accuracy series (Accuracy Phase 1): this app's
    judge grades are the business's source of truth for how the chatbot
    is performing (Prof's standing directive, 2026-11-11), and AOP reads
    this feed to show the score, its trend, and -- joined on its own
    side against the fix record -- why it moved.

    Always the full series, first scored month through the current
    month, ascending, with empty months rendered as nulls rather than
    skipped: a gap AOP has to guess at would become an invented trend.
    Means are chat-weighted throughout (see _eval_avg), scores are read
    as currently stored (post-retro-grade values), and the population is
    the dashboard headline's real-chat population -- probe, harness,
    automated and empty rows never count. Same token scope as the
    commercial-impact endpoints; ?shop= filters like them.
    """
    shops = _request_shops(request)

    population = apply_shop_filter(real_chats(Chat.objects.all()), shops).filter(
        evaluation_score__isnull=False
    )
    lifetime_row = population.aggregate(mean=Avg("evaluation_score"), n=Count("chat_id"))
    lifetime = {
        "mean_score": (
            round(lifetime_row["mean"], 1) if lifetime_row["mean"] is not None else None
        ),
        "scored_chats": lifetime_row["n"],
    }

    months = []
    first_seen = population.aggregate(first=Min("timestamp"))["first"]
    if first_seen is not None:
        first_month = first_seen.date().replace(day=1)
        for month_start in month_iter(first_month, current_month_start()):
            months.append(_accuracy_month(month_start, shops))

    return JsonResponse(
        {
            "generated_at": timezone.now().isoformat(),
            "attention_line": ACCURACY_ATTENTION_LINE,
            "months": months,
            "lifetime": lifetime,
        }
    )


@api_login_or_token_required
def accuracy_chats(request):
    """Per-chat grades (Accuracy Phase 2): the row-level companion to the
    Phase 1 monthly series above, for AOP's fix attribution -- it forms
    date-windowed cohorts of chats (by intent) around a fix's deploy and
    joins them against its own issue/evaluation records by conversation
    id, neither of which monthly aggregates can do.

    The queryset is the accuracy view's population verbatim -- real_chats
    + the shop filter + the scored filter, unbounded by month -- so a
    month counted from these rows always equals that month's
    scored_chats in the series (a test pins exactly that). `date` is the
    chat's start date (Chat.timestamp, the same field _chat_qs buckets
    by), so `month` is always the month the chat contributed to in the
    aggregates. Scores are read as stored; nothing is re-graded. No
    pagination: the scored corpus is a few hundred rows. Same token
    scope as the accuracy feed; ?shop= filters like it.
    """
    shops = _request_shops(request)

    qs = (
        apply_shop_filter(real_chats(Chat.objects.all()), shops)
        .filter(evaluation_score__isnull=False)
        .order_by("timestamp", "chat_id")
    )
    chats = []
    for chat in qs:
        day = chat.timestamp.date().isoformat()
        chats.append(
            {
                "chat_id": chat.chat_id,
                "date": day,
                "month": day[:7],
                "score": chat.evaluation_score,
                "rubric_version": chat.evaluation_rubric_version,
                "intent": chat.intent_primary_v3 or None,
            }
        )

    return JsonResponse(
        {
            "generated_at": timezone.now().isoformat(),
            "chats": chats,
        }
    )


CART_FUNNEL_METHODOLOGY = (
    "Shopping chats = conversations with shopping intent, plus cart/order "
    "sessions with no logged chat. A chat whose only intent is a policy, "
    "store-info, events or order-tracking question is excluded unless it "
    "added to cart or bought -- shopping behaviour wins. A cart is "
    "abandoned when no attributed order lands for the same chat/session; "
    "its value is the most recent cart total seen."
)

# Chatbot intents that are service/policy Q&A rather than shopping. A chat
# carrying one of these is only in the funnel when its behaviour (a cart
# event or an attributed order) says otherwise. 'NOT FOUND' is unknown,
# not policy, so it stays in.
NON_SHOPPING_INTENTS = {"policy", "store_info", "store_events", "order_tracking"}


def _cart_funnel_payload(start, end, shops):
    """Cart funnel over the union of chats, cart-event sessions, and
    attributed orders in [start, end) -- so every step's numerator is a
    subset of the shopping denominator by construction:

    - chat units, keyed by chat_id (real chats only, via real_chats --
      the same population every other conversion denominator here uses);
    - session units, keyed by session_id, from CartEvents whose
      conversation_id is null or matches no in-range chat, and from
      AttributedOrders matching neither a chat nor a cart session
      (search-only orders carry chat_id = session id, the chatbot's
      fallback, so they join session units on that key).
    """
    chat_qs = Chat.objects.filter(timestamp__gte=start)
    if end is not None:
        chat_qs = chat_qs.filter(timestamp__lt=end)
    chats = apply_shop_filter(real_chats(chat_qs), shops)
    chat_intents = dict(chats.values_list("chat_id", "intent"))
    chat_ids = set(chat_intents)

    # Probe chats (test/replay traffic) are excluded from chat units by
    # real_chats, but their cart events and attributed orders would
    # otherwise re-enter the funnel as session units and count as real
    # demand. Collect their ids in the same window/shop scope so those
    # rows can be dropped before units are built.
    probe_chat_ids = set(
        apply_shop_filter(chat_qs.filter(is_probe=True), shops)
        .values_list("chat_id", flat=True)
    )

    events = CartEvent.objects.filter(occurred_at__gte=start)
    if end is not None:
        events = events.filter(occurred_at__lt=end)
    if shops:
        events = events.filter(shop__in=list(shops))
    event_rows = list(events.values(
        "session_id", "conversation_id", "cart_value", "currency", "occurred_at",
        "surface", "is_bundle",
    ))

    orders = AttributedOrder.objects.filter(order_created_at__gte=start)
    if end is not None:
        orders = orders.filter(order_created_at__lt=end)
    if shops:
        orders = orders.filter(shop__in=list(shops))
    order_rows = list(orders.values(
        "chat_id_raw", "influenced_revenue", "currency", "surfaces"
    ))

    if probe_chat_ids:
        event_rows = [
            ev for ev in event_rows
            if ev["conversation_id"] not in probe_chat_ids
        ]
        order_rows = [
            o for o in order_rows
            if o["chat_id_raw"] not in probe_chat_ids
        ]

    units = {}

    def _unit(key):
        return units.setdefault(key, {
            "cart": False, "order": False,
            "latest_at": None, "latest_value": Decimal("0"),
        })

    for chat_id in chat_ids:
        _unit(("chat", chat_id))

    for ev in event_rows:
        conv = ev["conversation_id"]
        if conv and conv in chat_ids:
            u = _unit(("chat", conv))
        else:
            u = _unit(("session", ev["session_id"]))
        u["cart"] = True
        if u["latest_at"] is None or ev["occurred_at"] >= u["latest_at"]:
            u["latest_at"] = ev["occurred_at"]
            u["latest_value"] = ev["cart_value"] or Decimal("0")

    revenue = Decimal("0")
    by_currency = {}
    for o in order_rows:
        amount = o["influenced_revenue"] or Decimal("0")
        revenue += amount
        by_currency[o["currency"]] = by_currency.get(o["currency"], Decimal("0")) + amount
        raw = o["chat_id_raw"]
        if raw in chat_ids:
            _unit(("chat", raw))["order"] = True
        else:
            _unit(("session", raw))["order"] = True

    # Intent filter, chat units only: a non-shopping chat with no cart
    # event and no order never enters the funnel. Behaviour wins.
    for chat_id, intent in chat_intents.items():
        if (intent or "").strip() in NON_SHOPPING_INTENTS:
            u = units.get(("chat", chat_id))
            if u is not None and not u["cart"] and not u["order"]:
                del units[("chat", chat_id)]

    shopping = len(units)
    cart_units = [u for u in units.values() if u["cart"]]
    purchased = sum(1 for u in units.values() if u["order"])
    purchased_with_cart = sum(1 for u in cart_units if u["order"])
    abandoned = [u for u in cart_units if not u["order"]]
    abandoned_value = sum((u["latest_value"] for u in abandoned), Decimal("0"))

    if by_currency:
        currency = max(by_currency, key=by_currency.get)
    elif event_rows:
        event_currency = {}
        for ev in event_rows:
            event_currency[ev["currency"]] = event_currency.get(ev["currency"], 0) + 1
        currency = max(event_currency, key=event_currency.get)
    else:
        currency = "USD"

    # Surface split is computed over the probe-filtered rows above, so
    # it describes exactly the same population as the funnel totals.
    cart_surface_split = _cart_event_surface_split(event_rows)
    order_surface_split = _order_surface_split(order_rows)

    return {
        **cart_surface_split,
        **order_surface_split,
        "surface_split": {**cart_surface_split, **order_surface_split},
        "shopping_chats": shopping,
        "cart_sessions": len(cart_units),
        "purchased": purchased,
        "cart_add_rate": round(len(cart_units) / shopping, 4) if shopping else None,
        "purchase_rate": round(purchased / shopping, 4) if shopping else None,
        "cart_to_purchase_rate": (
            round(purchased_with_cart / len(cart_units), 4) if cart_units else None
        ),
        "abandoned_carts": len(abandoned),
        "abandoned_value": float(abandoned_value),
        "influenced_revenue": float(revenue),
        "revenue_per_shopping_chat": (
            round(float(revenue) / shopping, 2) if shopping else None
        ),
        "currency": currency,
        "mixed_currencies": len(by_currency) > 1,
        # The capture emit is flag-gated upstream; until it is on, a range
        # legitimately has chats and orders but zero cart events. The
        # panel renders an honest empty state off this flag instead of a
        # misleading all-zero funnel.
        "has_cart_events": bool(event_rows),
    }


@api_login_required
def cart_funnel(request):
    """Owner-facing cart funnel next to commercial_impact: shopping chats
    -> added to cart -> purchased, with the rates between steps, abandoned
    carts and their value, and revenue per shopping chat. Data comes from
    CartEvent rows (log_cart_event/, cart funnel Step 2), Chat rows, and
    AttributedOrder rows, aggregated by _cart_funnel_payload. Cached like
    commercial_impact: 15 min for the current month / lifetime, a day for
    past months."""
    month_param = request.GET.get("month")
    shops = _request_shops(request)
    refresh = request.GET.get("refresh")

    if month_param == "lifetime":
        key = "cart_funnel:lifetime" + _shop_key_suffix(shops)
        if refresh:
            cache.delete(key)
        else:
            cached = cache.get(key)
            if cached is not None:
                return JsonResponse({**cached, "cached": True})
        payload = _cart_funnel_payload(CONVERSATION_START_DATE, None, shops)
        payload.update({
            "month": "lifetime",
            "is_lifetime": True,
            "shop_filtered": bool(shops),
            "methodology": CART_FUNNEL_METHODOLOGY,
            "data_as_of": timezone.now().isoformat(),
        })
        cache.set(key, payload, CURRENT_TTL)
        return JsonResponse(payload)

    current = current_month_start()
    month_start = current
    if month_param:
        parsed = parse_month_param(month_param)
        if parsed is None:
            return JsonResponse({"error": "invalid month; expected YYYY-MM"}, status=400)
        month_start = parsed
    start, end = month_range(month_start)

    key = f"cart_funnel:{month_start:%Y-%m}" + _shop_key_suffix(shops)
    if refresh:
        cache.delete(key)
    else:
        cached = cache.get(key)
        if cached is not None:
            return JsonResponse({**cached, "cached": True})

    payload = _cart_funnel_payload(start, end, shops)
    payload.update({
        "month": month_start.strftime("%Y-%m"),
        "is_lifetime": False,
        "shop_filtered": bool(shops),
        "methodology": CART_FUNNEL_METHODOLOGY,
        "data_as_of": timezone.now().isoformat(),
    })
    cache.set(key, payload, CURRENT_TTL if month_start == current else PAST_TTL)
    return JsonResponse(payload)


@api_login_or_token_required
def llm_spend_by_product(request):
    """Per-product LLM spend by month -- the contract the Verity Ops
    screen reads (Prof's first-screen ruling, 2026-12-03: AWS infra and
    LLM costs since 2026-06-01, broken down by product).

    GET /api/cost/llm-spend-by-product/?since=YYYY-MM-DD (default
    2026-06-01, the ledger's lifetime start). One entry per month from
    `since`'s month through the current month -- months with no archive
    coverage still appear, with billed 0, never a fabricated figure.

    Two figures per product, kept as SEPARATE fields so they can be
    cross-checked against each other, never blended:

    - billed_usd: Anthropic's billed spend, from the ARCHIVE
      (AnthropicCostArchiveDay rows written by sync_anthropic_archive),
      key groups mapped to products via
      anthropic_archive.KEY_GROUP_PRODUCT (chatbot -> shopper;
      app + costapp -> ops). No live Anthropic call is made for this
      figure -- if the archive has not been synced for a month, the
      month reports what the archive holds (0), which is the honest
      state of our own copy.
    - computed_usd: our own per-conversation metering. For shopper,
      the month's Chat/Message rows priced with the existing logged-
      spend logic (_logged_spend_split at the month's derived rates --
      real + bot, i.e. every logged conversation). Null when the
      month's rates can't be derived (no rate source prices at zero
      and calls it computed). For ops, null BY DESIGN: Ops' own
      per-call cost stamps live in the Ops (AOP) database and are
      cross-checked there, not re-derived here.

    archive_earliest is the earliest day in the whole archive (or
    null) -- the archive's true coverage floor, so the reader can see
    if the backfill reached 2026-06-01 or the API window stopped
    short of it.
    """
    raw_since = request.GET.get("since") or "2026-06-01"
    try:
        since = datetime.strptime(raw_since, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return JsonResponse({"error": "invalid since; expected YYYY-MM-DD"}, status=400)
    first_month = since.replace(day=1)

    billed_by_month = {}
    for row in (
        AnthropicCostArchiveDay.objects.filter(day__gte=since)
        .values("day", "key_group")
        .annotate(total=Sum("billed_usd"))
    ):
        product = KEY_GROUP_PRODUCT.get(row["key_group"])
        if product is None:
            continue
        entry = billed_by_month.setdefault(f"{row['day']:%Y-%m}", {})
        entry[product] = entry.get(product, Decimal("0")) + row["total"]

    earliest = AnthropicCostArchiveDay.objects.aggregate(m=Min("day"))["m"]

    months = []
    totals = {p: {"billed_usd": 0.0, "computed_usd": None} for p in ("shopper", "ops")}
    for month_start in month_iter(first_month, current_month_start()):
        month_key = f"{month_start:%Y-%m}"
        billed = billed_by_month.get(month_key, {})
        rates = _rates_for(month_start)
        if rates:
            split = _logged_spend_split(month_start, rates)
            shopper_computed = round(split["real"] + split["bot"], 2)
        else:
            shopper_computed = None
        products = {}
        for product in ("shopper", "ops"):
            billed_usd = round(float(billed.get(product, Decimal("0"))), 2)
            computed_usd = shopper_computed if product == "shopper" else None
            products[product] = {"billed_usd": billed_usd, "computed_usd": computed_usd}
            totals[product]["billed_usd"] = round(totals[product]["billed_usd"] + billed_usd, 2)
            if computed_usd is not None:
                totals[product]["computed_usd"] = round(
                    (totals[product]["computed_usd"] or 0) + computed_usd, 2
                )
        months.append({"month": month_key, "products": products})

    return JsonResponse({
        "since": since.isoformat(),
        "archive_earliest": earliest.isoformat() if earliest else None,
        "months": months,
        "totals": totals,
    })
