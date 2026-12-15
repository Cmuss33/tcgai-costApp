"""Tests for the HQ policy-intent channel (/api/cost/hq/policy_intents/).

The channel is store-and-forward: owners record pricing-policy
intents in HQ, the Shelf estate's poller fetches the pending ones and
posts outcomes back. The tests pin the boundary as much as the
behaviour:

- the machine surface takes the machine token ONLY -- no token, a
  wrong token, and a session login without the token all get 401;
- the owner surface takes a session ONLY -- the machine token does
  not author intents;
- an owner is flattened to their own store on create and reads: a
  ?shop= naming another store never takes effect, and another
  store's intent is a 404;
- candidate validation is kind-shaped: a policy body object for
  dry_run / apply, a named source version for reapply;
- results are first-result-wins: a second post returns the recorded
  state and changes nothing, so a poller re-posting after a crash
  can never double-apply.
"""

import json

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from .models import Chat, Message, PolicyIntent, StoreOwner

COLLECTION_URL = "/api/cost/hq/policy_intents/"
MINE_URL = "/api/cost/hq/policy_intents/mine/"
SHOP_A = "shop-a.myshopify.com"
SHOP_B = "shop-b.myshopify.com"
TOKEN = "unit-test-token"
BODY = {"rule": "market_fx_v2", "fx_rate": "1.43", "freshness_days": 14}
PREVIEW = {"counts": {"products": 400, "priced": 351, "held": 49}}


@override_settings(COSTAPP_API_TOKEN=TOKEN)
class PolicyIntentTests(TestCase):
    def setUp(self):
        self.internal = User.objects.create_user(username="internal", password="pw")
        self.owner = User.objects.create_user(username="owner-a", password="pw")
        StoreOwner.objects.create(user=self.owner, shop=SHOP_A)
        self._n = 0
        self._make_known_shop(SHOP_A)
        self._make_known_shop(SHOP_B)

    def _make_known_shop(self, shop):
        """A shop with chat records is a shop HQ already knows."""
        self._n += 1
        chat = Chat.objects.create(
            chat_id=f"intent-{self._n}",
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

    def _intent(self, shop=SHOP_A, author=None, **overrides):
        fields = {
            "shop": shop,
            "kind": "dry_run",
            "author": author or self.owner,
            "change_note": "Test intent",
            "candidate": dict(BODY),
        }
        fields.update(overrides)
        return PolicyIntent.objects.create(**fields)

    def _machine_get(self, params=None, token=TOKEN, login=False):
        extra = {}
        if token is not None:
            extra["HTTP_X_COSTAPP_TOKEN"] = token
        if login:
            self.client.force_login(self.internal)
        return self.client.get(COLLECTION_URL, params or {}, **extra)

    def _machine_post_result(self, intent_id, payload, token=TOKEN, login=False):
        extra = {}
        if token is not None:
            extra["HTTP_X_COSTAPP_TOKEN"] = token
        if login:
            self.client.force_login(self.internal)
        return self.client.post(
            f"{COLLECTION_URL}{intent_id}/result/",
            data=json.dumps(payload),
            content_type="application/json",
            **extra,
        )

    def _owner_post(self, payload, params=None, user=None, token=None):
        extra = {}
        if token is not None:
            extra["HTTP_X_COSTAPP_TOKEN"] = token
        if user is not None:
            self.client.force_login(user)
        return self.client.post(
            COLLECTION_URL,
            data=json.dumps(payload),
            content_type="application/json",
            query_params=params or {},
            **extra,
        )

    # --- Machine surface auth -------------------------------------------

    def test_machine_list_without_token_is_401(self):
        resp = self._machine_get({"status": "pending"}, token=None)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    def test_machine_list_with_wrong_token_is_401(self):
        resp = self._machine_get({"status": "pending"}, token="not-the-token")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    def test_machine_list_with_session_alone_is_401(self):
        resp = self._machine_get({"status": "pending"}, token=None, login=True)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json(), {"error": "unauthenticated"})

    def test_machine_result_post_with_session_alone_is_401(self):
        intent = self._intent()
        resp = self._machine_post_result(
            intent.id,
            {"status": "completed", "result": PREVIEW},
            token=None,
            login=True,
        )
        self.assertEqual(resp.status_code, 401)
        intent.refresh_from_db()
        self.assertEqual(intent.status, "pending")

    def test_owner_create_with_token_alone_is_401(self):
        resp = self._owner_post(
            {"kind": "dry_run", "candidate": BODY}, token=TOKEN
        )
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(PolicyIntent.objects.count(), 0)

    def test_owner_create_unauthenticated_is_401(self):
        resp = self._owner_post({"kind": "dry_run", "candidate": BODY})
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(PolicyIntent.objects.count(), 0)

    # --- Machine list -----------------------------------------------------

    def test_pending_list_returns_only_pending(self):
        pending = self._intent()
        done = self._intent()
        done.status = "completed"
        done.result = PREVIEW
        done.save()
        resp = self._machine_get({"status": "pending"})
        self.assertEqual(resp.status_code, 200)
        ids = [i["id"] for i in resp.json()["intents"]]
        self.assertEqual(ids, [pending.id])

    def test_status_filter_returns_matching_status(self):
        self._intent()
        done = self._intent()
        done.status = "failed"
        done.result = {"error": {"code": "policy_invalid"}}
        done.save()
        resp = self._machine_get({"status": "failed"})
        self.assertEqual(resp.status_code, 200)
        ids = [i["id"] for i in resp.json()["intents"]]
        self.assertEqual(ids, [done.id])
        resp = self._machine_get({"status": "no-such-status"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["intents"], [])

    def test_machine_list_carries_intent_fields_only(self):
        intent = self._intent(change_note="Raise the freshness bar")
        resp = self._machine_get({"status": "pending"})
        self.assertEqual(resp.status_code, 200)
        (row,) = resp.json()["intents"]
        self.assertEqual(row["id"], intent.id)
        self.assertEqual(row["shop"], SHOP_A)
        self.assertEqual(row["kind"], "dry_run")
        # An intent recorded without a family is a pricing intent --
        # every intent from before the family existed reads the same.
        self.assertEqual(row["family"], "pricing")
        self.assertEqual(row["author"], "owner-a")
        self.assertEqual(row["change_note"], "Raise the freshness bar")
        self.assertEqual(row["candidate"], BODY)
        self.assertEqual(row["status"], "pending")
        self.assertIsNone(row["result"])
        self.assertIsNotNone(row["created_at"])
        self.assertIsNone(row["resolved_at"])

    # --- Machine result post ----------------------------------------------

    def test_result_post_completes_intent(self):
        intent = self._intent()
        resp = self._machine_post_result(
            intent.id, {"status": "completed", "result": PREVIEW}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], PREVIEW)
        self.assertIsNotNone(body["resolved_at"])
        intent.refresh_from_db()
        self.assertEqual(intent.status, "completed")
        self.assertEqual(intent.result, PREVIEW)
        self.assertIsNotNone(intent.resolved_at)

    def test_second_result_post_returns_recorded_state_unchanged(self):
        intent = self._intent()
        first = self._machine_post_result(
            intent.id, {"status": "completed", "result": PREVIEW}
        )
        self.assertEqual(first.status_code, 200)
        resolved_at = first.json()["resolved_at"]
        second = self._machine_post_result(
            intent.id,
            {"status": "failed", "result": {"error": {"code": "boom"}}},
        )
        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], PREVIEW)
        self.assertEqual(body["resolved_at"], resolved_at)
        intent.refresh_from_db()
        self.assertEqual(intent.status, "completed")
        self.assertEqual(intent.result, PREVIEW)

    def test_result_post_invalid_status_is_400(self):
        intent = self._intent()
        resp = self._machine_post_result(
            intent.id, {"status": "pending", "result": {}}
        )
        self.assertEqual(resp.status_code, 400)
        intent.refresh_from_db()
        self.assertEqual(intent.status, "pending")
        self.assertIsNone(intent.result)

    def test_result_post_contract_done_status_completes_intent(self):
        # The intent-channel contract names the success outcome
        # "done"; the endpoint accepts it and stores "completed".
        intent = self._intent()
        resp = self._machine_post_result(
            intent.id, {"status": "done", "result": PREVIEW}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], PREVIEW)
        self.assertIsNotNone(body["resolved_at"])
        intent.refresh_from_db()
        self.assertEqual(intent.status, "completed")
        self.assertEqual(intent.result, PREVIEW)
        self.assertIsNotNone(intent.resolved_at)

    def test_result_post_first_result_wins_across_spellings(self):
        # "done" recorded first: a later "completed" post returns the
        # recorded state unchanged.
        intent = self._intent()
        first = self._machine_post_result(
            intent.id, {"status": "done", "result": PREVIEW}
        )
        self.assertEqual(first.status_code, 200)
        resolved_at = first.json()["resolved_at"]
        second = self._machine_post_result(
            intent.id,
            {"status": "completed", "result": {"counts": {"priced": 0}}},
        )
        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], PREVIEW)
        self.assertEqual(body["resolved_at"], resolved_at)
        intent.refresh_from_db()
        self.assertEqual(intent.result, PREVIEW)
        # And the other way round: "completed" first, "done" second.
        other = self._intent()
        first = self._machine_post_result(
            other.id, {"status": "completed", "result": PREVIEW}
        )
        self.assertEqual(first.status_code, 200)
        second = self._machine_post_result(
            other.id, {"status": "done", "result": {"counts": {"priced": 0}}}
        )
        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], PREVIEW)
        other.refresh_from_db()
        self.assertEqual(other.result, PREVIEW)

    def test_result_post_flat_done_preview_completes_intent(self):
        # The contract's result shape is flat: the poller posts the
        # preview at the top level, with no nested "result" object.
        # The stored outcome is {"preview": ...} verbatim.
        intent = self._intent()
        resp = self._machine_post_result(
            intent.id, {"status": "done", "preview": PREVIEW}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], {"preview": PREVIEW})
        self.assertIsNotNone(body["resolved_at"])
        intent.refresh_from_db()
        self.assertEqual(intent.status, "completed")
        self.assertEqual(intent.result, {"preview": PREVIEW})
        self.assertIsNotNone(intent.resolved_at)

    def test_result_post_flat_done_with_new_version_stores_both(self):
        # An apply outcome in the flat shape also carries the version
        # the estate wrote; both fields land in the stored outcome.
        intent = self._intent(kind="apply")
        resp = self._machine_post_result(
            intent.id,
            {"status": "done", "preview": PREVIEW, "new_version": 7},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(
            body["result"], {"preview": PREVIEW, "new_version": 7}
        )
        intent.refresh_from_db()
        self.assertEqual(
            intent.result, {"preview": PREVIEW, "new_version": 7}
        )

    def test_result_post_flat_failed_stores_error(self):
        intent = self._intent()
        resp = self._machine_post_result(
            intent.id,
            {"status": "failed", "error": "policy rejected: bad field"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["result"], {"error": "policy rejected: bad field"})
        self.assertIsNotNone(body["resolved_at"])
        intent.refresh_from_db()
        self.assertEqual(intent.status, "failed")
        self.assertEqual(
            intent.result, {"error": "policy rejected: bad field"}
        )

    def test_result_post_flat_done_without_preview_is_400(self):
        # A flat done post with neither a preview nor a nested result
        # carries no outcome: malformed, nothing written.
        intent = self._intent()
        resp = self._machine_post_result(intent.id, {"status": "done"})
        self.assertEqual(resp.status_code, 400)
        intent.refresh_from_db()
        self.assertEqual(intent.status, "pending")
        self.assertIsNone(intent.result)

    def test_result_post_flat_failed_without_error_is_400(self):
        intent = self._intent()
        resp = self._machine_post_result(intent.id, {"status": "failed"})
        self.assertEqual(resp.status_code, 400)
        intent.refresh_from_db()
        self.assertEqual(intent.status, "pending")
        self.assertIsNone(intent.result)

    def test_result_post_first_result_wins_across_shapes(self):
        # Flat first: a later nested post returns the recorded state.
        intent = self._intent()
        first = self._machine_post_result(
            intent.id, {"status": "done", "preview": PREVIEW}
        )
        self.assertEqual(first.status_code, 200)
        resolved_at = first.json()["resolved_at"]
        second = self._machine_post_result(
            intent.id,
            {"status": "completed", "result": {"counts": {"priced": 0}}},
        )
        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], {"preview": PREVIEW})
        self.assertEqual(body["resolved_at"], resolved_at)
        intent.refresh_from_db()
        self.assertEqual(intent.result, {"preview": PREVIEW})
        # Nested first: a later flat post returns the recorded state.
        other = self._intent()
        first = self._machine_post_result(
            other.id, {"status": "completed", "result": PREVIEW}
        )
        self.assertEqual(first.status_code, 200)
        second = self._machine_post_result(
            other.id, {"status": "done", "preview": {"counts": {"priced": 0}}}
        )
        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["result"], PREVIEW)
        other.refresh_from_db()
        self.assertEqual(other.result, PREVIEW)

    def test_result_post_unknown_status_is_400(self):
        intent = self._intent()
        resp = self._machine_post_result(
            intent.id, {"status": "bogus", "result": {}}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Unknown result status 'bogus'", resp.json()["error"])
        intent.refresh_from_db()
        self.assertEqual(intent.status, "pending")
        self.assertIsNone(intent.result)

    def test_result_post_unknown_id_is_404(self):
        resp = self._machine_post_result(
            999999, {"status": "completed", "result": PREVIEW}
        )
        self.assertEqual(resp.status_code, 404)

    # --- Owner create -------------------------------------------------------

    def test_owner_create_is_201_pending_with_author(self):
        resp = self._owner_post(
            {"kind": "dry_run", "change_note": "Try a wider band", "candidate": BODY},
            user=self.owner,
        )
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual(body["shop"], SHOP_A)
        self.assertEqual(body["kind"], "dry_run")
        self.assertEqual(body["author"], "owner-a")
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["candidate"], BODY)
        intent = PolicyIntent.objects.get(pk=body["id"])
        self.assertEqual(intent.author, self.owner)

    def test_owner_create_for_another_store_is_flattened_to_own(self):
        resp = self._owner_post(
            {"kind": "dry_run", "candidate": BODY},
            params={"shop": SHOP_B},
            user=self.owner,
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["shop"], SHOP_A)
        self.assertEqual(
            PolicyIntent.objects.filter(shop=SHOP_B).count(), 0
        )

    def test_internal_create_with_shop_param_works(self):
        resp = self._owner_post(
            {"kind": "apply", "change_note": "Go", "candidate": BODY},
            params={"shop": SHOP_B},
            user=self.internal,
        )
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual(body["shop"], SHOP_B)
        self.assertEqual(body["author"], "internal")

    def test_internal_create_without_shop_is_400(self):
        resp = self._owner_post(
            {"kind": "dry_run", "candidate": BODY}, user=self.internal
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(PolicyIntent.objects.count(), 0)

    def test_create_unknown_kind_is_400(self):
        resp = self._owner_post(
            {"kind": "delete_everything", "candidate": BODY}, user=self.owner
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(PolicyIntent.objects.count(), 0)

    def test_create_non_object_candidate_is_400(self):
        resp = self._owner_post(
            {"kind": "dry_run", "candidate": [1, 2, 3]}, user=self.owner
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(PolicyIntent.objects.count(), 0)

    def test_reapply_without_source_version_is_400(self):
        for candidate in ({}, {"version": "3"}, {"version": 0}, {"note": "v3"}):
            resp = self._owner_post(
                {"kind": "reapply", "candidate": candidate}, user=self.owner
            )
            self.assertEqual(resp.status_code, 400, candidate)
        self.assertEqual(PolicyIntent.objects.count(), 0)

    def test_reapply_with_source_version_is_201(self):
        resp = self._owner_post(
            {"kind": "reapply", "candidate": {"version": 3}}, user=self.owner
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["kind"], "reapply")
        self.assertEqual(resp.json()["candidate"], {"version": 3})

    # --- Family (contract v2 addendum section 9) ---------------------------

    def test_owner_create_without_family_defaults_to_pricing(self):
        resp = self._owner_post(
            {"kind": "dry_run", "candidate": BODY}, user=self.owner
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["family"], "pricing")
        intent = PolicyIntent.objects.get(pk=resp.json()["id"])
        self.assertEqual(intent.family, "pricing")

    def test_owner_create_buylist_family_round_trips(self):
        ladder = {
            "rule": "buylist_ladder_v1",
            "enabled": True,
            "bands": [{"name": "> $100"}],
        }
        resp = self._owner_post(
            {"kind": "apply", "family": "buylist", "candidate": ladder},
            user=self.owner,
        )
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual(body["family"], "buylist")
        self.assertEqual(body["candidate"], ladder)
        intent = PolicyIntent.objects.get(pk=body["id"])
        self.assertEqual(intent.family, "buylist")

        # The poller's list carries the family through unchanged --
        # it routes on it.
        resp = self._machine_get({"status": "pending"})
        (row,) = [i for i in resp.json()["intents"] if i["id"] == body["id"]]
        self.assertEqual(row["family"], "buylist")

        # And the owner's own reads carry it too.
        self.client.force_login(self.owner)
        resp = self.client.get(f"{COLLECTION_URL}{body['id']}/")
        self.assertEqual(resp.json()["family"], "buylist")

    def test_owner_create_unknown_family_is_400(self):
        for family in ("sideways", "Pricing", 7):
            resp = self._owner_post(
                {"kind": "dry_run", "family": family, "candidate": BODY},
                user=self.owner,
            )
            self.assertEqual(resp.status_code, 400, family)
        self.assertEqual(PolicyIntent.objects.count(), 0)

    # --- Owner reads ---------------------------------------------------------

    def test_mine_lists_only_own_store(self):
        mine = self._intent(shop=SHOP_A)
        self._intent(shop=SHOP_B, author=self.internal)
        self.client.force_login(self.owner)
        resp = self.client.get(MINE_URL, {"shop": SHOP_B})
        self.assertEqual(resp.status_code, 200)
        ids = [i["id"] for i in resp.json()["intents"]]
        self.assertEqual(ids, [mine.id])

    def test_owner_detail_of_another_store_is_404(self):
        other = self._intent(shop=SHOP_B, author=self.internal)
        self.client.force_login(self.owner)
        resp = self.client.get(f"{COLLECTION_URL}{other.id}/")
        self.assertEqual(resp.status_code, 404)

    def test_owner_detail_of_own_intent(self):
        intent = self._intent(shop=SHOP_A)
        self.client.force_login(self.owner)
        resp = self.client.get(f"{COLLECTION_URL}{intent.id}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["id"], intent.id)

    def test_internal_detail_of_any_store(self):
        intent = self._intent(shop=SHOP_B, author=self.internal)
        self.client.force_login(self.internal)
        resp = self.client.get(f"{COLLECTION_URL}{intent.id}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["shop"], SHOP_B)
