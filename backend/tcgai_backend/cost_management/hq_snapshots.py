"""Shared creation path for ProductOutcomeSnapshot records.

Two publishers write HQ outcome snapshots: the publish_outcome_snapshot
management command (the daily rhythm, run by a person or a job inside
this app's own environment) and POST /api/cost/hq/ingest_snapshot/ (the
production transport: Verity-estate publishers posting over HTTPS with
the machine token). Both must apply the SAME validation and the SAME
never-edit-history rule, so the creation logic lives here, once:

- product must be one of the model's choices;
- source must be present -- a snapshot without provenance is exactly
  the unverifiable figure HQ exists to avoid;
- metrics must be a JSON object of owner-altitude figures;
- as_of is always today (UTC): a publisher reports the measurement it
  just took, never a back- or forward-dated one;
- one snapshot per (shop, product, day): a same-day second publish is
  refused (SnapshotAlreadyExists), never an edit. Correcting a day's
  figure is an admin action, not a publisher one.
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import ProductOutcomeSnapshot

PRODUCTS = dict(ProductOutcomeSnapshot.PRODUCT_CHOICES)


class SnapshotValidationError(ValueError):
    """The snapshot payload failed validation; nothing was written."""


class SnapshotAlreadyExists(Exception):
    """A snapshot for this (shop, product, as_of) is already recorded."""

    def __init__(self, shop, product, as_of):
        super().__init__(
            f"A {product} snapshot for {shop} dated {as_of.isoformat()} "
            "already exists."
        )
        self.shop = shop
        self.product = product
        self.as_of = as_of


def create_outcome_snapshot(*, shop, product, source, metrics):
    """Validate and create one ProductOutcomeSnapshot stamped today (UTC).

    Raises SnapshotValidationError for an unknown product, a missing
    source or non-object metrics, and SnapshotAlreadyExists when
    today's snapshot for this store + product is already recorded.
    """
    if not isinstance(product, str) or product not in PRODUCTS:
        raise SnapshotValidationError(
            f"Unknown product '{product}'. Expected one of: "
            + ", ".join(sorted(PRODUCTS))
            + "."
        )
    if not isinstance(source, str) or not source.strip():
        raise SnapshotValidationError("A non-empty source is required.")
    if not isinstance(metrics, dict):
        raise SnapshotValidationError(
            "Metrics must be a JSON object of owner-altitude figures, "
            f"got {type(metrics).__name__}."
        )
    as_of = timezone.now().date()
    try:
        # atomic() so the uniqueness failure rolls back to a savepoint
        # and never poisons a surrounding transaction.
        with transaction.atomic():
            return ProductOutcomeSnapshot.objects.create(
                shop=shop,
                product=product,
                as_of=as_of,
                source=source,
                metrics=metrics,
            )
    except IntegrityError:
        raise SnapshotAlreadyExists(shop, product, as_of) from None
