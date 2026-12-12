"""Tests for GET /api/cost/hq/policy_state/ -- the policy editor's read path.

The estate publisher posts each store's current policy state through
the snapshot ingest as the "policy" product (policy API contract
section 10); this endpoint serves the latest post to the store's own
session so the Prices page's editor can seed itself from the truth.
The tests pin the boundary as much as the behaviour:

- session login only -- no session, and the machine token that
  publishes the state, both get 401 (the estate writes state through
  the ingest; it never reads the owner surface);
- an owner is flattened to their own store: a ?shop= naming another
  store never takes effect, and another store's state is never
  served in its place;
- an internal login names the store with ?shop=, and without one
  gets a 400 rather than some blended default;
- a store with no posted state gets the honest not-posted shape --
  families null, never another store's state and never an invented
  one;
- the payload carries no internal key at any depth (the glance's
  forbidden-key scan, applied to this surface too): policy bodies
  are owner terms by construction, and the scan proves the endpoint
  adds nothing of its own.
"""

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import ProductOutcomeSnapshot, StoreOwner

STATE_URL = "/api/cost/hq/policy_state/"
SHOP_A = "shop-a.myshopify.com"
SHOP_B = "shop-b.myshopify.com"
TOKEN = "unit-test-token"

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


def _families(marker):
    """A section-10 families payload, tagged with a store marker."""
    return {
        "pricing": {
            "written": True,
            "current": {
                "version": 2,
                "body": {"rule": "market_fx_v2", "fx_rate": "1.43"},
                "author": "owner",
                "change_note": marker,
                "effective_at": "2026-12-05T12:43:43Z",
                "current": True,
            },
            "versions": [
                {
                    "version": 2,
                    "author": "owner",
                    "change_note": marker,
                    "effective_at": "2026-12-05T12:43:43Z",
                    "superseded_at": None,
                    "current": True,
                }
            ],
        },
        "buylist": {"written": False, "current": None, "versions": []},
    }


@override_settings(COSTAPP_API_TOKEN=TOKEN)
class PolicyStateTests(TestCase):
    def setUp(self):
        self.internal = User.objects.create_user(username="internal", password="pw")
        self.owner = User.objects.create_user(username="owner-a", password="pw")
        StoreOwner.objects.create(user=self.owner, shop=SHOP_A)

    def _post_state(self, shop, marker):
        return ProductOutcomeSnapshot.objects.create(
            shop=shop,
            product="policy",
            as_of=timezone.now().date(),
            source="estate-publisher",
            metrics={"families": _families(marker)},
        )

    # --- Auth: session only -------------------------------------------

    def test_unauthenticated_is_401(self):
        resp = self.client.get(STATE_URL)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    def test_machine_token_alone_is_401(self):
        resp = self.client.get(STATE_URL, HTTP_X_COSTAPP_TOKEN=TOKEN)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    # --- The owner's read ------------------------------------------------

    def test_owner_gets_own_store_families_verbatim(self):
        self._post_state(SHOP_A, "Shop A's note")
        self.client.force_login(self.owner)
        resp = self.client.get(STATE_URL)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["shop"], SHOP_A)
        self.assertEqual(body["status"], "posted")
        self.assertEqual(body["source"], "estate-publisher")
        self.assertEqual(body["as_of"], timezone.now().date().isoformat())
        self.assertEqual(body["families"], _families("Shop A's note"))

    def test_owner_shop_param_never_reaches_another_store(self):
        self._post_state(SHOP_A, "Shop A's note")
        self._post_state(SHOP_B, "Shop B's note")
        self.client.force_login(self.owner)
        resp = self.client.get(STATE_URL, {"shop": SHOP_B})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["shop"], SHOP_A)
        self.assertEqual(
            body["families"]["pricing"]["current"]["change_note"],
            "Shop A's note",
        )

    def test_owner_with_no_posted_state_gets_not_posted(self):
        # Another store HAS state; the owner's store does not. The
        # owner gets the honest empty shape, never the other store's.
        self._post_state(SHOP_B, "Shop B's note")
        self.client.force_login(self.owner)
        resp = self.client.get(STATE_URL, {"shop": SHOP_B})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["shop"], SHOP_A)
        self.assertEqual(body["status"], "not_posted")
        self.assertIsNone(body["families"])
        self.assertIsNone(body["as_of"])

    # --- The internal read ----------------------------------------------

    def test_internal_reads_the_named_store(self):
        self._post_state(SHOP_B, "Shop B's note")
        self.client.force_login(self.internal)
        resp = self.client.get(STATE_URL, {"shop": SHOP_B})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["shop"], SHOP_B)
        self.assertEqual(body["families"], _families("Shop B's note"))

    def test_internal_without_shop_is_400(self):
        self.client.force_login(self.internal)
        resp = self.client.get(STATE_URL)
        self.assertEqual(resp.status_code, 400)

    def test_internal_unknown_store_is_not_posted_not_another_store(self):
        self._post_state(SHOP_A, "Shop A's note")
        self.client.force_login(self.internal)
        resp = self.client.get(STATE_URL, {"shop": "never-seen.myshopify.com"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "not_posted")
        self.assertIsNone(resp.json()["families"])

    # --- The boundary scan -----------------------------------------------

    def test_payload_carries_no_internal_keys_at_any_depth(self):
        self._post_state(SHOP_A, "Shop A's note")
        self.client.force_login(self.owner)
        payload = self.client.get(STATE_URL).json()
        for key in _all_keys(payload):
            for part in FORBIDDEN_KEY_PARTS:
                self.assertNotIn(
                    part,
                    key.lower(),
                    f"internal key part {part!r} crossed in key {key!r}",
                )
