"""Archive Anthropic's billed LLM costs into our own database.

Until now every billed figure in this app was fetched LIVE from
Anthropic's Admin API at request time (stats_views._build_stats and
friends) -- nothing was stored, so anything Anthropic stops returning
would be lost. That has already happened once: the pre-rotation key
that carried Jun-Sep 2026 was retired in the Oct 2026 rotation and its
archived usage reports now read $0, which is why stats_views carries
the hand-supplied LEGACY_MONTHLY_SPEND table. Prof's ruling (2026-12-03):
do not lose ANY information from Anthropic -- archive the billed data
into the cost app's own database (AnthropicCostArchiveDay), back to
2026-06-01, and serve per-product spend from the archive.

What a sync stores, per (day, key group, model):

- token usage by type, straight from usage_report/messages grouped by
  [model, api_key_id] -- the report that carries real key ids;
- billed_usd, derived exactly the way AnthropicAdapter.get_cost derives
  spend: get_model_rates turns the cost_report's billed amounts into
  per-model $/token rates, and each key's token counts are priced at
  those rates. cost_report cannot be grouped by api_key_id, so a
  per-key billed figure is necessarily the billed total allocated by
  usage share -- the same allocation the live views already present,
  now persisted instead of recomputed per request.

Key groups come from the env-configured key-id lists (the same lists
the adapter's helpers read):

- "chatbot": ANTHROPIC_CHATBOT_API_KEY_IDS (fallback
  ANTHROPIC_CHAT_API_KEY_IDS) -- the chatbot's keys -> product SHOPPER.
- "app": ANTHROPIC_APP_API_KEY_IDS -- the AOP/loop key list -> OPS.
- "costapp": ANTHROPIC_COSTAPP_API_KEY_IDS -- this app's judge keys
  -> OPS (judging is the quality system, an Ops cost).

A key id listed in more than one group is claimed by the FIRST group
in the order above, so a key's spend is never double-counted. (In the
current production config the app/costapp lists overlap heavily --
they are the pre/post-rename names for the tracked-estate list -- so
most non-chatbot keys land in "app"; product totals are unaffected,
since app and costapp both map to Ops.) Keys in NO configured list are
skipped: this Anthropic org also holds unrelated projects whose spend
must never leak into our numbers (see app_api_key_ids' docstring).

The one piece not taken from the adapter wholesale is the usage fetch
itself: get_cost aggregates the model dimension away and
get_usage_by_key aggregates the day dimension away, and the archive
needs both. The fetch below mirrors get_cost's request (same URL,
headers, and _anthropic_get retry wrapper) and reuses its derivation
primitives -- get_model_rates, cache_creation_tokens, _month_bounds,
_norm_model_key -- so the pricing math cannot drift from the live
views'.

Sync semantics: a month sync fetches and aggregates EVERYTHING in
memory first; only on success does it replace that month's archive
rows in one transaction. A failed fetch writes nothing (the previous
archive for the month survives), and re-running a sync over the same
month reproduces exactly the same rows -- idempotent by construction.
"""

import logging
import os
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Min

from . import views as base_views
from .llm_provider_adapter_implementations import (
    _anthropic_get,
    _is_day_one_date_range_error,
    _month_bounds,
    _norm_model_key,
    cache_creation_tokens,
)
from .models import AnthropicCostArchiveDay
from .month_utils import month_iter

logger = logging.getLogger(__name__)

# Key group -> the Verity product its spend belongs to. The Ops screen
# (and llm-spend-by-product endpoint) report at product level; the
# archive keeps the finer key-group grain so the mapping can be
# re-cut later without re-pulling from Anthropic.
KEY_GROUP_PRODUCT = {
    "chatbot": "shopper",
    "app": "ops",
    "costapp": "ops",
}

PRODUCTS = ("shopper", "ops")

# Claim order for key ids that appear in more than one env list --
# first claim wins, so no key is ever counted twice.
_GROUP_ENV_VARS = (
    ("chatbot", ("ANTHROPIC_CHATBOT_API_KEY_IDS", "ANTHROPIC_CHAT_API_KEY_IDS")),
    ("app", ("ANTHROPIC_APP_API_KEY_IDS",)),
    ("costapp", ("ANTHROPIC_COSTAPP_API_KEY_IDS",)),
)

USAGE_REPORT_URL = "https://api.anthropic.com/v1/organizations/usage_report/messages"


def _env_key_ids(env_names):
    for name in env_names:
        raw = os.environ.get(name) or ""
        ids = [k.strip() for k in raw.split(",") if k.strip()]
        if ids:
            return ids
    return []


def key_group_ids():
    """{group: [api_key_id, ...]} from the env-configured lists, raw --
    deliberately NOT the adapter's app_api_key_ids()/chat_api_key_ids(),
    whose fallback semantics (chat falls back to the whole estate) exist
    for live-view scoping and would mis-assign groups here."""
    return {group: _env_key_ids(names) for group, names in _GROUP_ENV_VARS}


def key_id_to_group():
    """{api_key_id: group} with first-claim-wins in _GROUP_ENV_VARS order."""
    mapping = {}
    for group, _names in _GROUP_ENV_VARS:
        for kid in key_group_ids()[group]:
            mapping.setdefault(kid, group)
    return mapping


def _rates_for_month(year, month):
    """(rates, error) -- this month's get_model_rates, with get_cost's
    day-one fallback: a current month with no closed billed lines yet
    borrows the previous month's rates rather than failing the sync."""
    resp = base_views.llmprovider.get_model_rates(year=year, month=month)
    if isinstance(resp, dict) and not resp.get("error") and resp.get("rates"):
        return resp["rates"], None
    from .llm_provider_adapter_implementations import _today_date

    today = _today_date()
    if (year, month) == (today.year, today.month):
        prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
        resp = base_views.llmprovider.get_model_rates(year=prev_y, month=prev_m)
        if isinstance(resp, dict) and not resp.get("error") and resp.get("rates"):
            return resp["rates"], None
    err = resp.get("error") if isinstance(resp, dict) else "rate derivation failed"
    return None, err or "rate derivation failed"


def sync_month(year, month):
    """Archive one calendar month of Anthropic billed spend.

    Returns {"year", "month", "rows", "days", "billed_usd"} on success
    (days = the sorted ISO days the API actually returned tracked usage
    for -- the archive's real coverage, which for old months may start
    later than the 1st), or {"error": ...} having written NOTHING.
    """
    year, month, starting_at, ending_at = _month_bounds(year, month)

    rates, err = _rates_for_month(year, month)
    if err:
        return {"error": f"rate derivation failed: {err}"}

    headers = {
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
        "x-api-key": os.environ.get("ANTHROPIC_ADMIN_KEY"),
    }
    try:
        response = _anthropic_get(
            USAGE_REPORT_URL,
            params={
                "starting_at": starting_at,
                "ending_at": ending_at,
                "group_by[]": ["model", "api_key_id"],
                "limit": 31,
            },
            headers=headers,
        )
    except Exception:
        logger.exception("[anthropic_archive] usage fetch failed for %04d-%02d", year, month)
        return {"error": "usage source unavailable"}
    if response.status_code != 200:
        if _is_day_one_date_range_error(response.status_code, response.text, year, month):
            # No closed daily buckets yet (day 1) -- an empty month, not
            # a failure; a later sync picks the days up.
            return {"year": year, "month": month, "rows": 0, "days": [], "billed_usd": 0.0}
        return {"error": f"usage_report HTTP {response.status_code}: {response.text[:200]}"}

    group_of = key_id_to_group()
    agg = {}  # (day, group, model) -> {tokens..., billed}
    for day_data in response.json().get("data", []):
        day = day_data["starting_at"][:10]
        for result in day_data.get("results", []):
            group = group_of.get(result.get("api_key_id"))
            if group is None:
                continue  # untracked key -- another project's spend, not ours
            model = _norm_model_key(result.get("model")) or "unknown"
            rate = rates.get(model, {})
            uncached = result.get("uncached_input_tokens", 0)
            output = result.get("output_tokens", 0)
            creation = cache_creation_tokens(result)
            read = result.get("cache_read_input_tokens", 0)
            billed = (
                uncached * rate.get("input", 0)
                + output * rate.get("output", 0)
                + creation * rate.get("cache_creation", 0)
                + read * rate.get("cache_read", 0)
            )
            entry = agg.setdefault(
                (day, group, model),
                {
                    "uncached_input_tokens": 0,
                    "output_tokens": 0,
                    "cache_creation_tokens": 0,
                    "cache_read_tokens": 0,
                    "billed": 0.0,
                },
            )
            entry["uncached_input_tokens"] += uncached
            entry["output_tokens"] += output
            entry["cache_creation_tokens"] += creation
            entry["cache_read_tokens"] += read
            entry["billed"] += billed

    rows = [
        AnthropicCostArchiveDay(
            day=date.fromisoformat(day),
            key_group=group,
            model=model,
            billed_usd=Decimal(str(round(vals["billed"], 6))),
            uncached_input_tokens=vals["uncached_input_tokens"],
            output_tokens=vals["output_tokens"],
            cache_creation_tokens=vals["cache_creation_tokens"],
            cache_read_tokens=vals["cache_read_tokens"],
        )
        for (day, group, model), vals in sorted(agg.items())
    ]
    with transaction.atomic():
        AnthropicCostArchiveDay.objects.filter(
            day__year=year, day__month=month
        ).delete()
        AnthropicCostArchiveDay.objects.bulk_create(rows)

    return {
        "year": year,
        "month": month,
        "rows": len(rows),
        "days": sorted({day for (day, _g, _m) in agg}),
        "billed_usd": round(sum(v["billed"] for v in agg.values()), 2),
    }


def sync_range(start, end):
    """Sync every calendar month overlapping [start, end] (whole months --
    the reports are month-bounded; the endpoint's `since` governs what
    is reported, the archive simply holds whole months).

    Returns {"months": [per-month results], "errors": [...],
    "archive_earliest": ISO day or None} where archive_earliest is the
    earliest day in the WHOLE archive after the sync -- the archive's
    true coverage floor, measured from what the API actually returned,
    never assumed from the requested start."""
    first = start.replace(day=1)
    last = end.replace(day=1)
    results = []
    errors = []
    for month_start in month_iter(first, last):
        result = sync_month(month_start.year, month_start.month)
        results.append(result)
        if result.get("error"):
            errors.append(f"{month_start:%Y-%m}: {result['error']}")
    earliest = AnthropicCostArchiveDay.objects.aggregate(m=Min("day"))["m"]
    return {
        "months": results,
        "errors": errors,
        "archive_earliest": earliest.isoformat() if earliest else None,
    }
