# Seeded 2026-12-05: the first real per-game Pulse measurement.

import datetime

from django.db import migrations


def seed_dec5_pulse_snapshot(apps, schema_editor):
    """Add the Dec 5, 2026 PvpShoppe / Pulse snapshot.

    Measured Dec 5, 2026 at 13:14 UTC by a read-only query on the
    Verity host against the production Pulse catalogue (the Dec 2
    watchdog method): 94.1% priced (67,325 of 71,520 printings with a
    market price observation), 97.7% of priced verified within 7 days
    (65,761), 979 not verified in over 14 days -- and, for the first
    time, per-game completeness: printings held with a photo out of
    every known printing in the game (98.6% overall, 70,514 of
    71,520). This supersedes the Dec 4 snapshot as the latest; the
    Dec 4 row stays as history.
    """
    Snapshot = apps.get_model("cost_management", "ProductOutcomeSnapshot")
    Snapshot.objects.update_or_create(
        shop="pvpshoppe.myshopify.com",
        product="pulse",
        as_of=datetime.date(2026, 12, 5),
        defaults={
            "source": (
                "Verity Pulse production measurement, Dec 5, 2026 "
                "(per-game read of the production catalogue)"
            ),
            "metrics": {
                "priced_pct": 94.1,
                "priced_count": 67325,
                "catalogue_total": 71520,
                "verified_within_7d_pct": 97.7,
                "verified_within_7d_count": 65761,
                "not_verified_over_14d_count": 979,
                "completeness_by_game": [
                    {
                        "game": "Pokémon",
                        "pct": 99.1,
                        "priced_pct": 94.2,
                        "priced_count": 35038,
                        "known_count": 37201,
                        "with_photo_count": 36876,
                    },
                    {
                        "game": "Dragon Ball Masters",
                        "pct": 99.8,
                        "priced_pct": 88.4,
                        "priced_count": 10586,
                        "known_count": 11978,
                        "with_photo_count": 11958,
                    },
                    {
                        "game": "One Piece",
                        "pct": 98.2,
                        "priced_pct": 95.8,
                        "priced_count": 7622,
                        "known_count": 7960,
                        "with_photo_count": 7817,
                    },
                    {
                        "game": "Union Arena",
                        "pct": 94.0,
                        "priced_pct": 98.4,
                        "priced_count": 7352,
                        "known_count": 7475,
                        "with_photo_count": 7024,
                    },
                    {
                        "game": "Dragon Ball Fusion World",
                        "pct": 99.7,
                        "priced_pct": 97.2,
                        "priced_count": 4440,
                        "known_count": 4570,
                        "with_photo_count": 4555,
                    },
                    {
                        "game": "Gundam",
                        "pct": 97.8,
                        "priced_pct": 97.9,
                        "priced_count": 2287,
                        "known_count": 2336,
                        "with_photo_count": 2284,
                    },
                ],
            },
        },
    )


def unseed_dec5_pulse_snapshot(apps, schema_editor):
    Snapshot = apps.get_model("cost_management", "ProductOutcomeSnapshot")
    Snapshot.objects.filter(
        shop="pvpshoppe.myshopify.com",
        product="pulse",
        as_of=datetime.date(2026, 12, 5),
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('cost_management', '0038_storeowner'),
    ]

    operations = [
        migrations.RunPython(seed_dec5_pulse_snapshot, unseed_dec5_pulse_snapshot),
    ]
