"""Tests for the Anthropic billed-cost archive (anthropic_archive.py),
its sync command, and the llm-spend-by-product endpoint.

The archive exists so Anthropic's billed figures live in OUR database
(Prof's ruling, 2026-12-03) instead of being re-fetched live per
request. These tests pin: the key-group -> product mapping, the sync's
billed derivation (cost_report rates x usage_report tokens, per key
group), sync idempotency and failure atomicity, the archive's true
earliest covered day, and the endpoint's contract shape + token auth.
"""

import os
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import Sum
from django.test import TestCase, override_settings

from .anthropic_archive import KEY_GROUP_PRODUCT, key_id_to_group, sync_month, sync_range
from .models import AnthropicCostArchiveDay, Chat

TOKEN = "<redacted>"
URL = "/api/cost/llm-spend-by-product/"

ENV = {
    "ANTHROPIC_CHATBOT_API_KEY_IDS": "key_chat",
    "ANTHROPIC_CHAT_API_KEY_IDS": "",
    "ANTHROPIC_APP_API_KEY_IDS": "key_app,key_shared",
    "ANTHROPIC_COSTAPP_API_KEY_IDS": "key_judge,key_shared",
    "ANTHROPIC_ADMIN_KEY": "admin-key-for-tests",
}

RATES = {
    "claude-haiku-4-5": {
        "input": 0.000001, "output": 0.000005,
        "cache_creation": 0.00000125, "cache_read": 0.0000001,
    },
    "claude-sonnet-5": {
        "input": 0.000003, "output": 0.000015,
        "cache_creation": 0.00000375, "cache_read": 0.0000003,
    },
}


class _Resp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


def _usage_payload(days):
    """days: {iso_day: [result, ...]} -> usage_report-shaped payload."""
    return {"data": [{"starting_at": f"{day}T00:00:00Z", "results": results}
                     for day, results in days.items()]}


def _result(api_key_id, model, uncached=0, output=0, creation_5m=0, creation_1h=0, read=0):
    return {
        "api_key_id": api_key_id,
        "model": model,
        "uncached_input_tokens": uncached,
        "output_tokens": output,
        "cache_creation": {
            "ephemeral_5m_input_tokens": creation_5m,
            "ephemeral_1h_input_tokens": creation_1h,
        },
        "cache_read_input_tokens": read,
    }


class KeyGroupMappingTests(TestCase):
    def test_env_lists_map_to_groups_with_first_claim_wins(self):
        with patch.dict(os.environ, ENV, clear=False):
            mapping = key_id_to_group()
        self.assertEqual(mapping["key_chat"], "chatbot")
        self.assertEqual(mapping["key_app"], "app")
        self.assertEqual(mapping["key_judge"], "costapp")
        # In both the app and costapp lists: claimed once, by app (the
        # earlier group), so its spend is never double-counted.
        self.assertEqual(mapping["key_shared"], "app")

    def test_product_mapping(self):
        self.assertEqual(KEY_GROUP_PRODUCT["chatbot"], "shopper")
        self.assertEqual(KEY_GROUP_PRODUCT["app"], "ops")
        self.assertEqual(KEY_GROUP_PRODUCT["costapp"], "ops")


class SyncMonthTests(TestCase):
    def _patch_api(self, payload_by_month=None, status=200):
        payload_by_month = payload_by_month or {}

        def fake_get(url, params=None, headers=None):
            start = (params or {}).get("starting_at", "")
            payload = payload_by_month.get(start[:7], {"data": []})
            return _Resp(status_code=status, payload=payload,
                         text="boom" if status != 200 else "")

        p_get = patch(
            "cost_management.anthropic_archive._anthropic_get",
            side_effect=fake_get,
        )
        p_rates = patch.multiple(
            "cost_management.views.llmprovider",
            get_model_rates=MagicMock(return_value={"rates": RATES}),
        )
        p_get.start()
        p_rates.start()
        self.addCleanup(p_get.stop)
        self.addCleanup(p_rates.stop)

    def test_sync_writes_rows_per_day_group_model_with_derived_billed(self):
        payload = _usage_payload({
            "2026-10-05": [
                # Dated model suffix must normalize to the rate key.
                _result("key_chat", "claude-haiku-4-5-20251001",
                        uncached=1_000_000, output=100_000,
                        creation_5m=200_000, read=1_000_000),
                _result("key_app", "claude-sonnet-5", uncached=10_000, output=2_000),
                _result("key_judge", "claude-sonnet-5", uncached=5_000, output=1_000),
                # Untracked key (another project in the org): skipped.
                _result("key_other_project", "claude-sonnet-5", uncached=999_999),
            ],
        })
        with patch.dict(os.environ, ENV, clear=False):
            self._patch_api({"2026-10": payload})
            result = sync_month(2026, 10)

        self.assertNotIn("error", result)
        self.assertEqual(result["rows"], 3)
        self.assertEqual(result["days"], ["2026-10-05"])

        chat_row = AnthropicCostArchiveDay.objects.get(key_group="chatbot")
        self.assertEqual(chat_row.day, date(2026, 10, 5))
        self.assertEqual(chat_row.model, "claude-haiku-4-5")
        # 1e6*1e-6 + 1e5*5e-6 + 2e5*1.25e-6 + 1e6*1e-7 = 1.00+0.50+0.25+0.10
        self.assertEqual(chat_row.billed_usd, Decimal("1.85"))
        self.assertEqual(chat_row.uncached_input_tokens, 1_000_000)
        self.assertEqual(chat_row.cache_creation_tokens, 200_000)
        self.assertEqual(chat_row.cache_read_tokens, 1_000_000)

        app_row = AnthropicCostArchiveDay.objects.get(key_group="app")
        self.assertEqual(app_row.billed_usd, Decimal("0.06"))  # 1e4*3e-6 + 2e3*1.5e-5
        judge_row = AnthropicCostArchiveDay.objects.get(key_group="costapp")
        self.assertEqual(judge_row.billed_usd, Decimal("0.03"))  # 5e3*3e-6 + 1e3*1.5e-5
        self.assertFalse(
            AnthropicCostArchiveDay.objects.filter(model="claude-sonnet-5")
            .exclude(key_group__in=["app", "costapp"]).exists()
        )

    def test_sync_is_idempotent(self):
        payload = _usage_payload({
            "2026-10-05": [_result("key_chat", "claude-haiku-4-5", uncached=1_000_000)],
        })
        with patch.dict(os.environ, ENV, clear=False):
            self._patch_api({"2026-10": payload})
            sync_month(2026, 10)
            first = (
                AnthropicCostArchiveDay.objects.count(),
                AnthropicCostArchiveDay.objects.aggregate(t=Sum("billed_usd"))["t"],
            )
            sync_month(2026, 10)
            second = (
                AnthropicCostArchiveDay.objects.count(),
                AnthropicCostArchiveDay.objects.aggregate(t=Sum("billed_usd"))["t"],
            )
        self.assertEqual(first, second)
        self.assertEqual(first[0], 1)

    def test_failed_sync_writes_nothing_and_preserves_existing_rows(self):
        AnthropicCostArchiveDay.objects.create(
            day=date(2026, 10, 3), key_group="chatbot", model="claude-haiku-4-5",
            billed_usd=Decimal("9.99"),
        )
        with patch.dict(os.environ, ENV, clear=False):
            self._patch_api(status=500)
            result = sync_month(2026, 10)
        self.assertIn("error", result)
        self.assertEqual(AnthropicCostArchiveDay.objects.count(), 1)
        self.assertEqual(
            AnthropicCostArchiveDay.objects.get().billed_usd, Decimal("9.99")
        )

    def test_sync_range_reports_true_earliest_covered_day(self):
        # June's API window only reaches back to the 14th in this fixture
        # -- the archive must report THAT as its floor, not the
        # requested 2026-06-01.
        june = _usage_payload({
            "2026-06-14": [_result("key_chat", "claude-haiku-4-5", uncached=10)],
            "2026-06-15": [_result("key_chat", "claude-haiku-4-5", uncached=10)],
        })
        july = _usage_payload({
            "2026-07-01": [_result("key_app", "claude-sonnet-5", uncached=10)],
        })
        with patch.dict(os.environ, ENV, clear=False):
            self._patch_api({"2026-06": june, "2026-07": july})
            result = sync_range(date(2026, 6, 1), date(2026, 7, 31))
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["archive_earliest"], "2026-06-14")


class SyncCommandTests(TestCase):
    def test_command_reports_and_raises_on_month_errors(self):
        fake = {
            "months": [{"year": 2026, "month": 6, "error": "usage source unavailable"}],
            "errors": ["2026-06: usage source unavailable"],
            "archive_earliest": None,
        }
        with patch(
            "cost_management.management.commands.sync_anthropic_archive.sync_range",
            return_value=fake,
        ):
            with self.assertRaises(CommandError):
                call_command(
                    "sync_anthropic_archive",
                    "--from", "2026-06-01", "--to", "2026-06-30",
                    stdout=StringIO(),
                )

    def test_command_success_prints_earliest_day(self):
        fake = {
            "months": [{"year": 2026, "month": 6, "rows": 3, "days": ["2026-06-01"],
                        "billed_usd": 12.5}],
            "errors": [],
            "archive_earliest": "2026-06-01",
        }
        out = StringIO()
        with patch(
            "cost_management.management.commands.sync_anthropic_archive.sync_range",
            return_value=fake,
        ):
            call_command(
                "sync_anthropic_archive",
                "--from", "2026-06-01", "--to", "2026-06-30",
                stdout=out,
            )
        self.assertIn("Archive earliest covered day: 2026-06-01", out.getvalue())


class LlmSpendByProductEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        p = patch.multiple(
            "cost_management.views.llmprovider",
            get_model_rates=MagicMock(return_value={"rates": RATES}),
        )
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        cache.clear()

    def _seed_archive(self):
        AnthropicCostArchiveDay.objects.create(
            day=date(2026, 6, 1), key_group="chatbot", model="claude-haiku-4-5",
            billed_usd=Decimal("10.00"))
        AnthropicCostArchiveDay.objects.create(
            day=date(2026, 6, 2), key_group="app", model="claude-sonnet-5",
            billed_usd=Decimal("3.00"))
        AnthropicCostArchiveDay.objects.create(
            day=date(2026, 6, 2), key_group="costapp", model="claude-sonnet-5",
            billed_usd=Decimal("2.00"))
        AnthropicCostArchiveDay.objects.create(
            day=date(2026, 7, 1), key_group="chatbot", model="claude-haiku-4-5",
            billed_usd=Decimal("4.00"))

    def _seed_chats(self):
        chat = Chat.objects.create(
            chat_id="conv-june-1", model="claude-haiku-4-5",
            tokens_in=1_000_000, tokens_out=100_000)
        Chat.objects.filter(pk=chat.pk).update(
            timestamp="2026-06-10T12:00:00Z")

    def test_requires_auth(self):
        resp = self.client.get(URL)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    @override_settings(COSTAPP_API_TOKEN=TOKEN)
    def test_wrong_token_rejected(self):
        resp = self.client.get(URL, HTTP_X_COSTAPP_TOKEN="nope")
        self.assertEqual(resp.status_code, 401)

    @override_settings(COSTAPP_API_TOKEN=TOKEN)
    def test_shape_billed_and_computed_kept_separate(self):
        self._seed_archive()
        self._seed_chats()
        resp = self.client.get(URL, HTTP_X_COSTAPP_TOKEN=TOKEN)
        self.assertEqual(resp.status_code, 200)
        d = resp.json()

        self.assertEqual(d["since"], "2026-06-01")
        self.assertEqual(d["archive_earliest"], "2026-06-01")
        months = {m["month"]: m for m in d["months"]}
        self.assertIn("2026-06", months)
        self.assertIn("2026-07", months)
        # Every month from since through the current month is present,
        # including months with no archive coverage (billed 0).
        self.assertEqual(d["months"][0]["month"], "2026-06")
        for m in d["months"]:
            for product in ("shopper", "ops"):
                self.assertIn("billed_usd", m["products"][product])
                self.assertIn("computed_usd", m["products"][product])

        june = months["2026-06"]["products"]
        self.assertEqual(june["shopper"]["billed_usd"], 10.0)
        self.assertEqual(june["ops"]["billed_usd"], 5.0)  # app 3 + costapp 2
        # Computed: 1e6 in * 1e-6 + 1e5 out * 5e-6 = 1.50, from Chat rows.
        self.assertEqual(june["shopper"]["computed_usd"], 1.5)
        self.assertIsNone(june["ops"]["computed_usd"])

        july = months["2026-07"]["products"]
        self.assertEqual(july["shopper"]["billed_usd"], 4.0)
        self.assertEqual(july["ops"]["billed_usd"], 0.0)

        self.assertEqual(d["totals"]["shopper"]["billed_usd"], 14.0)
        self.assertEqual(d["totals"]["ops"]["billed_usd"], 5.0)
        self.assertEqual(d["totals"]["shopper"]["computed_usd"], 1.5)
        self.assertIsNone(d["totals"]["ops"]["computed_usd"])

    @override_settings(COSTAPP_API_TOKEN=TOKEN)
    def test_empty_archive_reports_null_earliest_and_zero_billed(self):
        resp = self.client.get(URL, HTTP_X_COSTAPP_TOKEN=TOKEN)
        self.assertEqual(resp.status_code, 200)
        d = resp.json()
        self.assertIsNone(d["archive_earliest"])
        self.assertTrue(d["months"])
        for m in d["months"]:
            self.assertEqual(m["products"]["shopper"]["billed_usd"], 0.0)
            self.assertEqual(m["products"]["ops"]["billed_usd"], 0.0)

    @override_settings(COSTAPP_API_TOKEN=TOKEN)
    def test_invalid_since_is_a_400(self):
        resp = self.client.get(URL + "?since=June", HTTP_X_COSTAPP_TOKEN=TOKEN)
        self.assertEqual(resp.status_code, 400)
