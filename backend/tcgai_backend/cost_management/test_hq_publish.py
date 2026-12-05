"""Tests for the publish_outcome_snapshot management command.

The command is the publisher half of the HQ snapshot contract: the
daily rhythm writes a NEW dated ProductOutcomeSnapshot per
store/product and the Morning Glance serves the latest one. The tests
pin that the row lands verbatim, that the endpoint then serves it over
an older snapshot, and that bad input (unknown product, non-object
metrics, a same-day duplicate) fails cleanly without touching history.
"""

import json
from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from .models import ProductOutcomeSnapshot

URL = "/api/cost/hq/morning_glance/"
SHOP = "shop-a.myshopify.com"
SOURCE = "Pulse watchdog measurement (unit test)"
METRICS = {"priced_pct": 94.1, "priced_count": 67325, "catalogue_total": 71520}


class PublishOutcomeSnapshotTests(TestCase):
    def _publish(self, shop=SHOP, product="pulse", source=SOURCE, metrics=None):
        out = StringIO()
        call_command(
            "publish_outcome_snapshot",
            shop,
            product,
            source=source,
            metrics=json.dumps(METRICS if metrics is None else metrics),
            stdout=out,
        )
        return out.getvalue()

    def test_command_creates_the_row_verbatim(self):
        output = self._publish()
        snapshot = ProductOutcomeSnapshot.objects.get(shop=SHOP, product="pulse")
        self.assertEqual(snapshot.metrics, METRICS)
        self.assertEqual(snapshot.source, SOURCE)
        self.assertEqual(snapshot.as_of, timezone.now().date())
        self.assertIn("Published Pulse snapshot", output)

    def test_endpoint_serves_the_newest_snapshot_for_store_and_product(self):
        ProductOutcomeSnapshot.objects.create(
            shop=SHOP,
            product="pulse",
            as_of=timezone.now().date() - timedelta(days=1),
            source="Yesterday's measurement",
            metrics={"priced_pct": 90.0},
        )
        self._publish()
        user = User.objects.create_user(username="internal", password="pw")
        self.client.force_login(user)
        payload = self.client.get(URL, {"shop": SHOP}).json()
        panel = payload["products"]["pulse"]
        self.assertEqual(panel["status"], "measured")
        self.assertEqual(panel["metrics"], METRICS)
        self.assertEqual(panel["source"], SOURCE)
        self.assertEqual(panel["as_of"], timezone.now().date().isoformat())
        # The other products for this store stay honest.
        self.assertEqual(payload["products"]["shelf"]["status"], "not_running")

    def test_unknown_product_is_rejected(self):
        with self.assertRaises(CommandError):
            self._publish(product="shopper")
        self.assertEqual(
            ProductOutcomeSnapshot.objects.filter(shop=SHOP).count(), 0
        )

    def test_non_object_metrics_are_rejected(self):
        with self.assertRaises(CommandError):
            self._publish(metrics=[1, 2, 3])
        with self.assertRaises(CommandError):
            call_command(
                "publish_outcome_snapshot",
                SHOP,
                "pulse",
                source=SOURCE,
                metrics="this is not json",
                stdout=StringIO(),
            )
        self.assertEqual(
            ProductOutcomeSnapshot.objects.filter(shop=SHOP).count(), 0
        )

    def test_same_day_republish_fails_instead_of_editing_history(self):
        self._publish()
        with self.assertRaises(CommandError):
            self._publish(metrics={"priced_pct": 1.0})
        snapshot = ProductOutcomeSnapshot.objects.get(shop=SHOP, product="pulse")
        self.assertEqual(snapshot.metrics, METRICS)
