"""Tests for GET /api/cost/hq/morning_glance/ -- Verity HQ v1.

The HQ/Ops split spec (verity-engine, 2026-12-03) makes this endpoint a
security boundary, not just a new screen, so the tests pin the boundary
as much as the numbers:

- session login only -- the machine token that AOP uses on internal
  feeds must NOT open the owner surface;
- one store per glance, scoped at the store level (the app has no
  owner-user concept yet): another store's chats never move this
  store's headline, and several stores with no selection never blend;
- the Shopper headline is the score of record's own formula (the
  chat-weighted mean over the real-chat population), so probe/test
  traffic cannot move it;
- no internal number crosses: the payload carries no cost, token,
  model/provider, per-chat or grading-internals keys at any depth;
- products with no data source in this app (Pulse, Shelf, Backoffice)
  and the plan line report honest empty states, never sample figures.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Chat, Message, ProductOutcomeSnapshot, StorePlan

URL = "/api/cost/hq/morning_glance/"
SHOP_A = "shop-a.myshopify.com"
SHOP_B = "shop-b.myshopify.com"

FORBIDDEN_KEY_PARTS = (
    "cost",
    "token",
    "model",
    "provider",
    "justification",
    "rubric",
    "chat_id",
    "samples",
    "evidence",
    "intent",
)


def _all_keys(node):
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _all_keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from _all_keys(item)


class MorningGlanceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="pw")
        first = timezone.now().replace(day=1, hour=12, minute=0, second=0, microsecond=0)
        self.this_month = first
        self.prev_month = (first - timedelta(days=2)).replace(day=1)
        self.two_months_ago = (self.prev_month - timedelta(days=2)).replace(day=1)
        self._n = 0

    def _chat(self, when, shop=SHOP_A, score=None, with_message=True, **kwargs):
        self._n += 1
        chat = Chat.objects.create(
            chat_id=kwargs.pop("chat_id", f"hq-{self._n}"),
            model="claude-sonnet-5",
            shop=shop,
            evaluation_score=score,
            evaluation_rubric_version="v5" if score is not None else None,
            **kwargs,
        )
        if with_message:
            Message.objects.create(
                chat=chat, content="hi", llm_formatted_message="{}",
                returned_content="hello", llm_formatted_returned_message="{}",
                tokens_in=0, tokens_out=0, model="claude-sonnet-5",
            )
        Chat.objects.filter(pk=chat.pk).update(timestamp=when)
        return chat

    def _get(self, params=None):
        self.client.force_login(self.user)
        return self.client.get(URL, params or {})

    # --- Auth: session only -------------------------------------------

    def test_requires_login(self):
        resp = self.client.get(URL)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    @override_settings(COSTAPP_API_TOKEN="hq-test-machine-token")
    def test_machine_token_does_not_open_owner_surface(self):
        resp = self.client.get(URL, HTTP_X_COSTAPP_TOKEN="hq-test-machine-token")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    # --- Shopper headline: real data, score-of-record formula ---------

    def test_single_store_is_auto_selected_with_real_headline(self):
        self._chat(self.two_months_ago.replace(day=5), score=80)
        self._chat(self.prev_month.replace(day=5), score=90)
        self._chat(self.prev_month.replace(day=6), score=70)
        self._chat(self.this_month.replace(day=5), score=100)
        self._chat(self.this_month.replace(day=6), score=None)  # unscored

        payload = self._get().json()
        self.assertFalse(payload["needs_store_selection"])
        self.assertEqual(payload["store"], SHOP_A)

        shopper = payload["products"]["shopper"]
        self.assertEqual(shopper["status"], "live")
        # Headline = latest scored month (this month): one scored chat.
        self.assertEqual(shopper["headline_score"], 100.0)
        self.assertEqual(shopper["headline_month"], f"{self.this_month:%Y-%m}")
        # Trend delta vs previous scored month (mean of 90 and 70 = 80).
        self.assertEqual(shopper["trend_delta"], 20.0)
        self.assertEqual(
            [(t["month"], t["mean_score"], t["scored_chats"]) for t in shopper["trend"]],
            [
                (f"{self.two_months_ago:%Y-%m}", 80.0, 1),
                (f"{self.prev_month:%Y-%m}", 80.0, 2),
                (f"{self.this_month:%Y-%m}", 100.0, 1),
            ],
        )
        # Conversations handled counts real chats, scored or not.
        self.assertEqual(shopper["conversations"], {"this_month": 2, "last_month": 2})
        self.assertIsNone(payload["attention"])

    def test_probe_and_empty_rows_never_move_the_headline(self):
        self._chat(self.this_month.replace(day=5), score=90)
        self._chat(self.this_month.replace(day=6), score=10, is_probe=True)
        self._chat(self.this_month.replace(day=7), score=10, with_message=False)
        self._chat(self.this_month.replace(day=8), score=10, chat_id="diagnostic-test-1")

        shopper = self._get().json()["products"]["shopper"]
        self.assertEqual(shopper["headline_score"], 90.0)
        self.assertEqual(shopper["conversations"]["this_month"], 1)

    def test_below_line_headline_raises_exactly_one_gentle_attention(self):
        self._chat(self.this_month.replace(day=5), score=50)
        self._chat(self.this_month.replace(day=6), score=60)

        payload = self._get().json()
        self.assertEqual(payload["products"]["shopper"]["headline_score"], 55.0)
        self.assertIsNotNone(payload["attention"])
        self.assertEqual(payload["attention"]["kind"], "score_below_line")
        # The attention item is a single object, never a list of nags.
        self.assertIsInstance(payload["attention"], dict)

    # --- Store scoping --------------------------------------------------

    def test_two_stores_require_selection_and_never_blend(self):
        self._chat(self.this_month.replace(day=5), shop=SHOP_A, score=100)
        self._chat(self.this_month.replace(day=5), shop=SHOP_B, score=20)

        payload = self._get().json()
        self.assertTrue(payload["needs_store_selection"])
        self.assertIsNone(payload["products"])
        self.assertEqual(
            {s["shop"] for s in payload["stores"]}, {SHOP_A, SHOP_B}
        )

        scoped = self._get({"shop": SHOP_B}).json()
        self.assertEqual(scoped["store"], SHOP_B)
        self.assertEqual(scoped["products"]["shopper"]["headline_score"], 20.0)

    def test_unattributed_rows_are_not_a_store(self):
        self._chat(self.this_month.replace(day=5), shop="", score=100)
        self._chat(self.this_month.replace(day=5), shop=SHOP_A, score=80)

        payload = self._get().json()
        self.assertEqual(payload["store"], SHOP_A)
        self.assertEqual([s["shop"] for s in payload["stores"]], [SHOP_A])
        self.assertEqual(payload["products"]["shopper"]["headline_score"], 80.0)

    # --- Honest empty states -------------------------------------------

    def test_store_with_no_data_gets_honest_empty_states(self):
        payload = self._get({"shop": "not-opened.myshopify.com"}).json()
        shopper = payload["products"]["shopper"]
        self.assertEqual(shopper["status"], "no_data")
        self.assertIsNone(shopper["headline_score"])
        self.assertEqual(shopper["trend"], [])
        self.assertIsNone(payload["attention"])
        for product in ("pulse", "shelf", "backoffice"):
            panel = payload["products"][product]
            self.assertEqual(panel["status"], "not_running")
            self.assertTrue(panel["message"])
        self.assertEqual(payload["plan"]["status"], "not_recorded")
        self.assertIsNone(payload["plan"]["line"])

    def test_no_stores_at_all_still_renders_the_glance(self):
        payload = self._get().json()
        self.assertFalse(payload["needs_store_selection"])
        self.assertIsNone(payload["store"])
        self.assertEqual(payload["stores"], [])
        self.assertEqual(payload["products"]["shopper"]["status"], "no_data")
        self.assertEqual(payload["products"]["pulse"]["status"], "not_running")

    def test_chats_without_scores_report_scores_pending(self):
        self._chat(self.this_month.replace(day=5), score=None)
        payload = self._get().json()
        shopper = payload["products"]["shopper"]
        self.assertEqual(shopper["status"], "no_scores_yet")
        self.assertIsNone(shopper["headline_score"])
        self.assertEqual(shopper["conversations"]["this_month"], 1)
        self.assertEqual(payload["attention"]["kind"], "scores_pending")

    def test_pulse_shelf_backoffice_are_never_invented(self):
        self._chat(self.this_month.replace(day=5), score=95)
        products = self._get().json()["products"]
        for product in ("pulse", "shelf", "backoffice"):
            self.assertEqual(products[product]["status"], "not_running")
            self.assertNotIn("headline_score", products[product])

    # --- The plan line: recorded source only ----------------------------

    def test_recorded_plan_renders_one_plain_line(self):
        self._chat(self.this_month.replace(day=5), score=90)
        StorePlan.objects.create(
            shop=SHOP_A,
            plan_name="Verity Shopper",
            price_cad=Decimal("199.00"),
            cadence="month",
            source="Owner agreement, 2026-11-12.",
            recorded_date=date(2026, 12, 5),
        )
        plan = self._get().json()["plan"]
        self.assertEqual(plan["status"], "recorded")
        self.assertEqual(plan["line"], "Your plan: Verity Shopper -- CA$199/month")
        self.assertEqual(plan["price_cad"], "199.00")
        self.assertEqual(plan["cadence"], "month")
        self.assertEqual(plan["recorded_date"], "2026-12-05")

    def test_plan_price_keeps_cents_when_not_whole(self):
        self._chat(self.this_month.replace(day=5), score=90)
        StorePlan.objects.create(
            shop=SHOP_A,
            plan_name="Verity Shopper",
            price_cad=Decimal("199.50"),
            cadence="month",
            source="Owner agreement.",
            recorded_date=date(2026, 12, 5),
        )
        plan = self._get().json()["plan"]
        self.assertEqual(plan["line"], "Your plan: Verity Shopper -- CA$199.50/month")

    def test_store_without_a_plan_record_stays_not_recorded(self):
        self._chat(self.this_month.replace(day=5), shop=SHOP_B, score=90)
        plan = self._get({"shop": SHOP_B}).json()["plan"]
        self.assertEqual(plan["status"], "not_recorded")
        self.assertIsNone(plan["line"])

    def test_seeded_pvpshoppe_plan_is_the_verified_agreement(self):
        # Migration 0036 seeds exactly one plan: PvpShoppe's verified
        # Verity Shopper agreement (CA$199/month, agreed 2026-11-12).
        plan = StorePlan.objects.get(shop="pvpshoppe.myshopify.com")
        self.assertEqual(plan.plan_name, "Verity Shopper")
        self.assertEqual(plan.price_cad, Decimal("199.00"))
        self.assertIn("2026-11-12", plan.source)

    # --- Product snapshots: measured panels carry their date ------------

    def test_snapshot_panel_renders_metrics_with_as_of_and_source(self):
        self._chat(self.this_month.replace(day=5), score=90)
        ProductOutcomeSnapshot.objects.create(
            shop=SHOP_A,
            product="pulse",
            as_of=date(2026, 12, 4),
            source="Verity Pulse watchdog measurement, Dec 4, 2026",
            metrics={"priced_pct": 94.0, "priced_count": 67217},
        )
        pulse = self._get().json()["products"]["pulse"]
        self.assertEqual(pulse["status"], "measured")
        self.assertEqual(pulse["as_of"], "2026-12-04")
        self.assertEqual(
            pulse["source"], "Verity Pulse watchdog measurement, Dec 4, 2026"
        )
        self.assertEqual(pulse["metrics"]["priced_pct"], 94.0)
        # Shelf has no snapshot for this store: still honest.
        shelf = self._get().json()["products"]["shelf"]
        self.assertEqual(shelf["status"], "not_running")

    def test_latest_snapshot_wins(self):
        self._chat(self.this_month.replace(day=5), score=90)
        ProductOutcomeSnapshot.objects.create(
            shop=SHOP_A, product="shelf", as_of=date(2026, 11, 1),
            source="Older run", metrics={"ready_to_sell_pct": 50.0},
        )
        ProductOutcomeSnapshot.objects.create(
            shop=SHOP_A, product="shelf", as_of=date(2026, 12, 5),
            source="Shelf re-price run 20261205T050201Z, Dec 5, 2026",
            metrics={"ready_to_sell_pct": 87.8},
        )
        shelf = self._get().json()["products"]["shelf"]
        self.assertEqual(shelf["as_of"], "2026-12-05")
        self.assertEqual(shelf["metrics"]["ready_to_sell_pct"], 87.8)

    def test_snapshot_for_another_store_never_leaks(self):
        self._chat(self.this_month.replace(day=5), shop=SHOP_A, score=90)
        self._chat(self.this_month.replace(day=5), shop=SHOP_B, score=90)
        ProductOutcomeSnapshot.objects.create(
            shop=SHOP_B, product="pulse", as_of=date(2026, 12, 4),
            source="Other store's measurement", metrics={"priced_pct": 12.0},
        )
        payload = self._get({"shop": SHOP_A}).json()
        self.assertEqual(payload["products"]["pulse"]["status"], "not_running")

    def test_shelf_outcome_metrics_pass_through_verbatim(self):
        # The Prices view's Shelf outcomes section renders the newest
        # Shelf snapshot's metrics as published (the estate's field
        # spec: policy identity, run counts, holds in owner terms).
        # The glance payload -- the Prices view's data source -- must
        # carry every key verbatim, untransformed.
        self._chat(self.this_month.replace(day=5), score=90)
        metrics = {
            "policy_version": 3,
            "policy_rule": "Market price × 1.43",
            "priced_count": 351,
            "products_total": 400,
            "ready_to_sell_pct": 87.8,
            "held_count": 2,
            "prices_changed_count": 33,
            "holds": [
                {"item": "Kabuto 141/102", "reason": "No market price for its own printing"},
                {"item": "Meowth 53/102", "reason": "Market price too old to trust"},
            ],
            "last_run_at": "2026-12-05T05:02:01Z",
        }
        ProductOutcomeSnapshot.objects.create(
            shop=SHOP_A, product="shelf", as_of=date(2026, 12, 5),
            source="Shelf re-price run 20261205T050201Z, Dec 5, 2026",
            metrics=metrics,
        )
        shelf = self._get().json()["products"]["shelf"]
        self.assertEqual(shelf["status"], "measured")
        self.assertEqual(shelf["as_of"], "2026-12-05")
        self.assertEqual(
            shelf["source"], "Shelf re-price run 20261205T050201Z, Dec 5, 2026"
        )
        self.assertEqual(shelf["metrics"], metrics)

    def test_shelf_outcome_payload_carries_no_internal_numbers(self):
        # A fully populated Shelf outcomes payload is still inside the
        # boundary: no internal key at any depth, holds included.
        self._chat(self.this_month.replace(day=5), score=90)
        ProductOutcomeSnapshot.objects.create(
            shop=SHOP_A, product="shelf", as_of=date(2026, 12, 5),
            source="Shelf re-price run 20261205T050201Z, Dec 5, 2026",
            metrics={
                "policy_version": 3,
                "policy_rule": "Market price × 1.43",
                "priced_count": 351,
                "products_total": 400,
                "ready_to_sell_pct": 87.8,
                "held_count": 1,
                "prices_changed_count": 33,
                "holds": [{"item": "Kabuto 141/102", "reason": "No market price"}],
                "last_run_at": "2026-12-05T05:02:01Z",
            },
        )
        payload = self._get().json()
        for key in _all_keys(payload):
            for part in FORBIDDEN_KEY_PARTS:
                self.assertNotIn(
                    part, key.lower(), f"internal key leaked into HQ payload: {key}"
                )

    def test_seeded_snapshots_are_the_verified_measurements(self):
        # Migrations 0037 + 0039 seed only verified measurements.
        # The latest PvpShoppe Pulse snapshot is the Dec 5 per-game
        # production measurement; the Dec 4 row stays as history.
        pvp_pulse = ProductOutcomeSnapshot.objects.get(
            shop="pvpshoppe.myshopify.com", product="pulse",
            as_of=date(2026, 12, 5),
        )
        self.assertEqual(pvp_pulse.metrics["priced_pct"], 94.1)
        self.assertEqual(pvp_pulse.metrics["priced_count"], 67325)
        self.assertEqual(pvp_pulse.metrics["catalogue_total"], 71520)
        self.assertEqual(pvp_pulse.metrics["verified_within_7d_pct"], 97.7)
        self.assertEqual(pvp_pulse.metrics["verified_within_7d_count"], 65761)
        self.assertEqual(pvp_pulse.metrics["not_verified_over_14d_count"], 979)
        dec4 = ProductOutcomeSnapshot.objects.get(
            shop="pvpshoppe.myshopify.com", product="pulse",
            as_of=date(2026, 12, 4),
        )
        self.assertEqual(dec4.metrics["priced_count"], 67217)
        self.assertNotIn("completeness_by_game", dec4.metrics)
        # Per-game completeness, measured Dec 5 (held with photo /
        # known printings), with the per-game priced figures alongside.
        by_game = {
            row["game"]: row for row in pvp_pulse.metrics["completeness_by_game"]
        }
        self.assertEqual(
            set(by_game),
            {
                "Pokémon", "One Piece", "Dragon Ball Masters",
                "Dragon Ball Fusion World", "Union Arena", "Gundam",
            },
        )
        self.assertEqual(by_game["Pokémon"]["pct"], 99.1)
        self.assertEqual(by_game["Pokémon"]["priced_count"], 35038)
        self.assertEqual(by_game["Pokémon"]["known_count"], 37201)
        self.assertEqual(by_game["Pokémon"]["with_photo_count"], 36876)
        self.assertEqual(by_game["Dragon Ball Masters"]["priced_pct"], 88.4)
        self.assertEqual(by_game["Union Arena"]["pct"], 94.0)
        self.assertEqual(
            sum(row["known_count"] for row in by_game.values()), 71520
        )
        self.assertEqual(
            sum(row["priced_count"] for row in by_game.values()), 67325
        )
        tcg_shelf = ProductOutcomeSnapshot.objects.get(
            shop="tcg-ai.myshopify.com", product="shelf"
        )
        self.assertEqual(tcg_shelf.as_of, date(2026, 12, 5))
        self.assertEqual(tcg_shelf.metrics["ready_to_sell_pct"], 87.8)
        self.assertEqual(tcg_shelf.metrics["priced_count"], 351)
        # PvpShoppe has no Shelf; Backoffice runs nowhere.
        self.assertFalse(
            ProductOutcomeSnapshot.objects.filter(
                shop="pvpshoppe.myshopify.com", product="shelf"
            ).exists()
        )
        self.assertFalse(
            ProductOutcomeSnapshot.objects.filter(product="backoffice").exists()
        )

    # --- The boundary: no internal numbers at any depth -----------------

    def test_payload_carries_no_internal_numbers(self):
        self._chat(self.this_month.replace(day=5), score=95)
        self._chat(self.prev_month.replace(day=5), shop=SHOP_B, score=30)
        payload = self._get({"shop": SHOP_A}).json()
        for key in _all_keys(payload):
            for part in FORBIDDEN_KEY_PARTS:
                self.assertNotIn(
                    part, key.lower(), f"internal key leaked into HQ payload: {key}"
                )
