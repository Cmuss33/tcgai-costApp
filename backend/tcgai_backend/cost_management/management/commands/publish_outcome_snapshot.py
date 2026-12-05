"""Publish one dated outcome snapshot for the Verity HQ Morning Glance.

Usage:
    python manage.py publish_outcome_snapshot <shop> <product> \
        --source "<provenance>" --metrics '<json object>'

Pulse and Shelf outcomes are measured in the Verity catalogue / pricing
estate, not in this app; HQ renders them from ProductOutcomeSnapshot
records (see the model). This command is the publisher half of that
contract -- the daily-rhythm counterpart to the seeded snapshots: a
measurement job (or a person recording a verified measurement) runs it
once per store/product/day and HQ then serves the new snapshot as the
latest, WITH its as-of date and source on the owner screen.

The command always creates a NEW row stamped with today's date (UTC);
it never edits an existing snapshot. One snapshot per store/product/day
is the model's own uniqueness rule, so a second publish for the same
day fails with a clear error instead of overwriting history -- correct
the record in the admin if a day's figure was genuinely wrong.

``--metrics`` must be a JSON object of owner-altitude figures only
(counts and percentages an owner may see). Internal numbers -- costs,
tokens, per-chat grades, model detail -- must never be published into
a snapshot; the HQ payload scan test pins that boundary at the
endpoint, and the discipline starts here.

Validation and creation are shared with the HQ ingest endpoint
(POST /api/cost/hq/ingest_snapshot/) via cost_management.hq_snapshots,
so the two publishers can never drift apart: this command only parses
its CLI arguments and translates the shared outcomes into
CommandErrors.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from cost_management.hq_snapshots import (
    PRODUCTS as _PRODUCTS,
    SnapshotAlreadyExists,
    SnapshotValidationError,
    create_outcome_snapshot,
)


class Command(BaseCommand):
    help = "Publish a new dated ProductOutcomeSnapshot for one store + product (HQ)."

    def add_arguments(self, parser):
        parser.add_argument("shop", help="The store's Shopify domain, e.g. pvpshoppe.myshopify.com")
        parser.add_argument(
            "product",
            help="One of: " + ", ".join(sorted(_PRODUCTS)),
        )
        parser.add_argument(
            "--source",
            required=True,
            help="Provenance of the measurement, shown on the HQ card, "
            "e.g. 'Pulse watchdog measurement, Dec 5, 2026'",
        )
        parser.add_argument(
            "--metrics",
            required=True,
            help="Owner-altitude metrics as a JSON object, "
            "e.g. '{\"priced_pct\": 94.1, \"priced_count\": 67325}'",
        )

    def handle(self, *args, **options):
        shop = options["shop"]
        product = options["product"]
        source = options["source"]

        try:
            metrics = json.loads(options["metrics"])
        except json.JSONDecodeError as exc:
            raise CommandError(f"--metrics is not valid JSON: {exc}") from exc

        try:
            snapshot = create_outcome_snapshot(
                shop=shop,
                product=product,
                source=source,
                metrics=metrics,
            )
        except SnapshotValidationError as exc:
            raise CommandError(str(exc)) from exc
        except SnapshotAlreadyExists as exc:
            raise CommandError(
                f"A {product} snapshot for {shop} dated "
                f"{exc.as_of.isoformat()} already exists. Snapshots are "
                "never edited by this command; publish again tomorrow, "
                "or correct the existing record in the admin if it was "
                "genuinely wrong."
            ) from None

        self.stdout.write(
            f"Published {_PRODUCTS[product]} snapshot for {shop} "
            f"as of {snapshot.as_of.isoformat()} (source: {source})."
        )
