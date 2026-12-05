"""Tests for HQ owner accounts (StoreOwner) on the Morning Glance.

The split spec's isolation rule becomes per-account here: an owner
login is bound to exactly one store and can never see another store's
glance -- no picker, and a ?shop= naming another store is flattened to
its own. Internal logins (no StoreOwner row) keep the v1 behaviour.
The machine token stays rejected, and provisioning via
create_store_owner never sets a password.
"""

from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Chat, Message, StoreOwner

URL = "/api/cost/hq/morning_glance/"
SHOP_A = "shop-a.myshopify.com"
SHOP_B = "shop-b.myshopify.com"


class OwnerAccountTests(TestCase):
    def setUp(self):
        self.internal = User.objects.create_user(username="internal", password="pw")
        self.owner = User.objects.create_user(username="owner-a", password="pw")
        StoreOwner.objects.create(user=self.owner, shop=SHOP_A)
        first = timezone.now().replace(day=1, hour=12, minute=0, second=0, microsecond=0)
        self.this_month = first
        self._n = 0
        self._chat(self.this_month.replace(day=5), shop=SHOP_A, score=90)
        self._chat(self.this_month.replace(day=5), shop=SHOP_B, score=30)

    def _chat(self, when, shop, score):
        self._n += 1
        chat = Chat.objects.create(
            chat_id=f"own-{self._n}",
            model="claude-sonnet-5",
            shop=shop,
            evaluation_score=score,
            evaluation_rubric_version="v5",
        )
        Message.objects.create(
            chat=chat, content="hi", llm_formatted_message="{}",
            returned_content="hello", llm_formatted_returned_message="{}",
            tokens_in=0, tokens_out=0, model="claude-sonnet-5",
        )
        Chat.objects.filter(pk=chat.pk).update(timestamp=when)
        return chat

    def test_owner_sees_only_own_store_without_selection(self):
        self.client.force_login(self.owner)
        payload = self.client.get(URL).json()
        self.assertFalse(payload["needs_store_selection"])
        self.assertEqual(payload["store"], SHOP_A)
        self.assertEqual([s["shop"] for s in payload["stores"]], [SHOP_A])
        self.assertEqual(payload["products"]["shopper"]["headline_score"], 90.0)

    def test_owner_cannot_reach_another_store_via_shop_param(self):
        self.client.force_login(self.owner)
        payload = self.client.get(URL, {"shop": SHOP_B}).json()
        # Flattened to its own store: shop B's 30.0 headline never appears.
        self.assertEqual(payload["store"], SHOP_A)
        self.assertEqual(payload["products"]["shopper"]["headline_score"], 90.0)
        self.assertEqual([s["shop"] for s in payload["stores"]], [SHOP_A])

    def test_internal_login_keeps_picker_behaviour(self):
        self.client.force_login(self.internal)
        payload = self.client.get(URL).json()
        self.assertTrue(payload["needs_store_selection"])
        self.assertEqual(
            {s["shop"] for s in payload["stores"]}, {SHOP_A, SHOP_B}
        )
        scoped = self.client.get(URL, {"shop": SHOP_B}).json()
        self.assertEqual(scoped["products"]["shopper"]["headline_score"], 30.0)

    def test_unauthenticated_is_still_401(self):
        resp = self.client.get(URL)
        self.assertEqual(resp.status_code, 401)

    @override_settings(COSTAPP_API_TOKEN="hq-test-machine-token")
    def test_machine_token_still_rejected(self):
        resp = self.client.get(URL, HTTP_X_COSTAPP_TOKEN="hq-test-machine-token")
        self.assertEqual(resp.status_code, 401)

    def test_create_store_owner_command_prepares_unusable_password(self):
        out = StringIO()
        call_command(
            "create_store_owner", "ivan", "pvpshoppe.myshopify.com",
            email="owner@example.com", stdout=out,
        )
        user = User.objects.get(username="ivan")
        self.assertFalse(user.has_usable_password())
        self.assertEqual(user.store_owner.shop, "pvpshoppe.myshopify.com")
        self.assertIn("UNUSABLE", out.getvalue())
        # Idempotent: a second run does not error or set a password.
        call_command(
            "create_store_owner", "ivan", "pvpshoppe.myshopify.com", stdout=StringIO(),
        )
        user.refresh_from_db()
        self.assertFalse(user.has_usable_password())
