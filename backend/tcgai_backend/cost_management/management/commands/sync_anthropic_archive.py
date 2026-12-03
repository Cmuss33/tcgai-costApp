"""
Archive Anthropic's billed LLM costs into AnthropicCostArchiveDay rows.

Why this exists (Prof's ruling, 2026-12-03): the billed figures behind
the cost views were fetched LIVE from Anthropic's Admin API per request
and stored nowhere, so anything Anthropic stops returning (a retired
key's history -- already lost once for Jun-Sep 2026, see
stats_views.LEGACY_MONTHLY_SPEND) would be gone for good. This command
pulls the cost_report/usage_report pair month by month and persists
per-day, per-key-group, per-model billed rows (see anthropic_archive.py
for the derivation), backfilling from 2026-06-01 by default.

Usage:
    python manage.py sync_anthropic_archive [--from YYYY-MM-DD] [--to YYYY-MM-DD]

Behaviour notes:
- Whole months: the Anthropic reports are month-bounded, so the range
  is rounded out to the calendar months it touches. The archive holds
  whole months; readers (the llm-spend-by-product endpoint) apply
  their own `since`.
- Idempotent: a month's rows are replaced atomically from a fully
  fetched aggregate -- re-running changes nothing, and a failed fetch
  leaves the month's previous archive untouched.
- Exit status is non-zero if ANY month errored (after attempting all
  of them), so a scheduler sees the failure instead of a silent gap.
- Scheduling is deliberately NOT set up by this change. The command is
  cron-ready; when Prof wants it hands-off, point a Render cron job
  (the account already runs tcgai-costapp-alerts / -auto-audit crons)
  at it with a trailing window, e.g. monthly with
  --from set ~40 days back so late-closing days are re-pulled.
"""

from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from cost_management.anthropic_archive import sync_range

DEFAULT_FROM = date(2026, 6, 1)


def _parse_date(value, flag):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise CommandError(f"{flag} must be a YYYY-MM-DD date, got {value!r}.")


class Command(BaseCommand):
    help = (
        "Archive Anthropic billed LLM costs (per day / key group / model) "
        "into AnthropicCostArchiveDay. Idempotent; see module docstring."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--from", dest="from_date", default=None,
            help="First day of the range to pull (default: 2026-06-01). "
                 "Rounded down to the start of its month.",
        )
        parser.add_argument(
            "--to", dest="to_date", default=None,
            help="Last day of the range to pull (default: today). "
                 "Rounded up to the end of its month.",
        )

    def handle(self, *args, **options):
        start = (
            _parse_date(options["from_date"], "--from")
            if options["from_date"] else DEFAULT_FROM
        )
        end = (
            _parse_date(options["to_date"], "--to")
            if options["to_date"] else timezone.now().date()
        )
        if end < start:
            raise CommandError(f"--to ({end}) is before --from ({start}); nothing to do.")

        result = sync_range(start, end)
        for month in result["months"]:
            label = f"{month['year']:04d}-{month['month']:02d}"
            if month.get("error"):
                self.stdout.write(self.style.ERROR(f"{label}: FAILED -- {month['error']}"))
            else:
                self.stdout.write(
                    f"{label}: {month['rows']} rows, "
                    f"${month['billed_usd']:.2f} billed, "
                    f"{len(month['days'])} days covered"
                )
        self.stdout.write(
            f"Archive earliest covered day: {result['archive_earliest'] or '(none -- archive is empty)'}"
        )
        if result["errors"]:
            raise CommandError(
                f"{len(result['errors'])} month(s) failed; see above. "
                "Successful months were archived; re-running is safe."
            )
        self.stdout.write(self.style.SUCCESS("Anthropic cost archive sync complete."))
