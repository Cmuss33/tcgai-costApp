"""Tests for POST /api/cost/hq/ingest_snapshot/ -- the HQ snapshot ingest.

The ingest endpoint is the production transport for the snapshot
contract: Verity-estate publishers (Pulse after its daily measurement,
Shelf after a re-price run) post outcome measurements and the Morning
Glance serves them. The tests pin the boundary as much as the
behaviour:

- machine token only -- no token, a wrong token, and a session login
  without the token all get 401, so a person can never publish the
  numbers their own HQ screen renders;
- a shop HQ has never seen (no chats, no recorded plan, no existing
  snapshot) is refused, so a typo'd or invented domain cannot start
  writing owner-facing numbers;
- the validation shared with the publish_outcome_snapshot command:
  bad product, missing source, non-object metrics -> 400, nothing
  written;
- a same-day duplicate -> 409 with the original row untouched;
- a successful post lands verbatim, and the Morning Glance then
  serves it as the store's latest snapshot.
"""

import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Chat, Message, ProductOutcomeSnapshot, StorePlan

INGEST_URL = "/api/cost/hq/ingest_snapshot/"
GLANCE_URL = "/api/cost/hq/morning_glance/"
SHOP = "shop-a.myshopify.com"
TOKEN = "unit-test-token"
SOURCE = "Pulse watchdog measurement (unit test)"
METRICS = {"priced_pct": 94.1, "priced_count": 67325, "catalogue_total": 71520}

# The estate publisher's policy-state post (policy API contract
# section 10): both families' current versions and history, in the
# metrics' "families" object. Bodies are owner terms by construction.
POLICY_METRICS = {
    "families": {
        "pricing": {
            "written": True,
            "current": {
                "version": 3,
                "body": {"rule": "market_fx_v2", "fx_rate": "1.43"},
                "author": "owner",
                "change_note": "Widen the cheap band",
                "effective_at": "2026-12-05T12:43:43Z",
                "current": True,
            },
            "versions": [
                {
                    "version": 3,
                    "author": "owner",
                    "change_note": "Widen the cheap band",
                    "effective_at": "2026-12-05T12:43:43Z",
                    "superseded_at": None,
                    "current": True,
                }
            ],
        },
        "buylist": {"written": False, "current": None, "versions": []},
    }
}


@override_settings(COSTAPP_API_TOKEN=TOKEN)
class IngestSnapshotTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="internal", password="pw")
        self._n = 0

    def _make_known_shop(self, shop=SHOP):
        """A shop with chat records is a shop HQ already knows."""
        self._n += 1
        chat = Chat.objects.create(
            chat_id=f"ingest-{self._n}",
            model="claude-sonnet-5",
            shop=shop,
        )
        Message.objects.create(
            chat=chat,
            content="hi",
            llm_formatted_message="{}",
            returned_content="hello",
            llm_formatted_returned_message="{}",
            tokens_in=0,
            tokens_out=0,
            model="claude-sonnet-5",
        )
        return chat

    def _payload(self, **overrides):
        payload = {
            "shop": SHOP,
            "product": "pulse",
            "source": SOURCE,
            "metrics": METRICS,
        }
        payload.update(overrides)
        return payload

    def _post(self, payload, token=TOKEN, login=False):
        extra = {}
        if token is not None:
            extra["HTTP_X_COSTAPP_TOKEN"] = token
        if login:
            self.client.force_login(self.user)
        return self.client.post(
            INGEST_URL,
            data=json.dumps(payload),
            content_type="application/json",
            **extra,
        )

    def _snapshot_count(self, shop=SHOP):
        # Scoped to the shop: data migrations seed snapshots for the
        # real stores, so a global count is never zero in the test DB.
        return ProductOutcomeSnapshot.objects.filter(shop=shop).count()

    # --- Auth: machine token only --------------------------------------

    def test_missing_token_is_401(self):
        self._make_known_shop()
        resp = self._post(self._payload(), token=None)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})
        self.assertEqual(self._snapshot_count(), 0)

    def test_wrong_token_is_401(self):
        self._make_known_shop()
        resp = self._post(self._payload(), token="not-the-token")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})
        self.assertEqual(self._snapshot_count(), 0)

    def test_session_login_alone_is_401(self):
        self._make_known_shop()
        resp = self._post(self._payload(), token=None, login=True)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})
        self.assertEqual(self._snapshot_count(), 0)

    # --- Validation: 400s, nothing written -----------------------------

    def test_unknown_shop_is_400(self):
        resp = self._post(self._payload(shop="never-seen.myshopify.com"))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._snapshot_count("never-seen.myshopify.com"), 0)

    def test_bad_product_is_400(self):
        self._make_known_shop()
        resp = self._post(self._payload(product="shopper"))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._snapshot_count(), 0)

    def test_non_object_metrics_is_400(self):
        self._make_known_shop()
        resp = self._post(self._payload(metrics=[1, 2, 3]))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._snapshot_count(), 0)

    def test_missing_source_is_400(self):
        self._make_known_shop()
        payload = self._payload()
        del payload["source"]
        resp = self._post(payload)
        self.assertEqual(resp.status_code, 400)
        resp = self._post(self._payload(source=""))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._snapshot_count(), 0)

    # --- Success --------------------------------------------------------

    def test_success_creates_row_verbatim_and_glance_serves_it(self):
        self._make_known_shop()
        resp = self._post(self._payload())
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual(body["shop"], SHOP)
        self.assertEqual(body["product"], "pulse")
        self.assertEqual(body["as_of"], timezone.now().date().isoformat())

        snapshot = ProductOutcomeSnapshot.objects.get(shop=SHOP, product="pulse")
        self.assertEqual(snapshot.metrics, METRICS)
        self.assertEqual(snapshot.source, SOURCE)
        self.assertEqual(snapshot.as_of, timezone.now().date())

        self.client.force_login(self.user)
        payload = self.client.get(GLANCE_URL, {"shop": SHOP}).json()
        panel = payload["products"]["pulse"]
        self.assertEqual(panel["status"], "measured")
        self.assertEqual(panel["metrics"], METRICS)
        self.assertEqual(panel["source"], SOURCE)
        self.assertEqual(panel["as_of"], timezone.now().date().isoformat())

    def test_shop_known_via_store_plan_is_accepted(self):
        plan_shop = "plan-only.myshopify.com"
        StorePlan.objects.create(
            shop=plan_shop,
            plan_name="Verity Shopper",
            price_cad=Decimal("199.00"),
            source="Owner agreement (unit test)",
            recorded_date=date(2026, 11, 12),
        )
        resp = self._post(self._payload(shop=plan_shop))
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(
            ProductOutcomeSnapshot.objects.filter(shop=plan_shop).exists()
        )

    def test_shop_known_via_existing_snapshot_is_accepted(self):
        snap_shop = "snapshot-only.myshopify.com"
        ProductOutcomeSnapshot.objects.create(
            shop=snap_shop,
            product="pulse",
            as_of=timezone.now().date() - timedelta(days=1),
            source="Yesterday's measurement",
            metrics={"priced_pct": 90.0},
        )
        resp = self._post(self._payload(shop=snap_shop))
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(
            ProductOutcomeSnapshot.objects.filter(shop=snap_shop).count(), 2
        )

    # --- The policy product (contract section 10) ------------------------

    def test_policy_product_is_accepted_and_stored_verbatim(self):
        self._make_known_shop()
        resp = self._post(
            self._payload(
                product="policy",
                source="estate-publisher",
                metrics=POLICY_METRICS,
            )
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["product"], "policy")
        snapshot = ProductOutcomeSnapshot.objects.get(shop=SHOP, product="policy")
        self.assertEqual(snapshot.metrics, POLICY_METRICS)
        self.assertEqual(snapshot.source, "estate-publisher")

    def test_policy_snapshot_does_not_disturb_the_glance(self):
        self._make_known_shop()
        resp = self._post(
            self._payload(
                product="policy",
                source="estate-publisher",
                metrics=POLICY_METRICS,
            )
        )
        self.assertEqual(resp.status_code, 201)

        self.client.force_login(self.user)
        payload = self.client.get(GLANCE_URL, {"shop": SHOP}).json()
        # The glance has exactly its four panels -- policy state is not
        # one of them -- and none of the policy payload crosses into it.
        self.assertEqual(
            set(payload["products"]),
            {"shopper", "pulse", "shelf", "backoffice"},
        )
        self.assertEqual(payload["products"]["pulse"]["status"], "not_running")
        self.assertNotIn("Widen the cheap band", json.dumps(payload))

    def test_policy_same_day_duplicate_is_409(self):
        self._make_known_shop()
        payload = self._payload(
            product="policy", source="estate-publisher", metrics=POLICY_METRICS
        )
        self.assertEqual(self._post(payload).status_code, 201)
        self.assertEqual(self._post(payload).status_code, 409)
        snapshot = ProductOutcomeSnapshot.objects.get(shop=SHOP, product="policy")
        self.assertEqual(snapshot.metrics, POLICY_METRICS)

    # --- Same-day duplicate ---------------------------------------------

    def test_same_day_duplicate_is_409_and_original_untouched(self):
        self._make_known_shop()
        resp = self._post(self._payload())
        self.assertEqual(resp.status_code, 201)
        resp = self._post(self._payload(metrics={"priced_pct": 1.0}))
        self.assertEqual(resp.status_code, 409)
        snapshot = ProductOutcomeSnapshot.objects.get(shop=SHOP, product="pulse")
        self.assertEqual(snapshot.metrics, METRICS)
