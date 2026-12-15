"""Shared creation / resolution path for PolicyIntent records.

Two surfaces write policy intents and their outcomes: the owner
surface (the HQ Prices page, session login -- an owner records an
intent for their own store) and the machine surface (the Shelf
estate's poller, machine token -- it fetches pending intents and
posts each outcome back). Both must apply the SAME validation and
the SAME first-result-wins rule, so the logic lives here, once:

- kind must be one of the model's choices;
- family must be one of the model's choices ("pricing" by default --
  an intent that names no family is a pricing intent, so every intent
  recorded before the buylist family existed is unchanged);
- candidate must fit the kind: for dry_run / apply it is the full
  policy body (the estate policy API contract's section 3 shape; for
  the buylist family, the section 9 ladder) and must be a JSON
  object; for reapply it must name the source version
  ({"version": <positive int>}) -- re-applying is the estate's
  rollback, and a reapply without a version names nothing;
- an intent is created pending, with its author recorded;
- a result may be posted exactly once. record_intent_result on an
  already-resolved intent returns the recorded state and writes
  nothing: the poller executes on its side and posts over the
  network, so a crash between executing and recording the post must
  be safe to retry -- never a double-apply, never an overwritten
  outcome.
"""

from django.db import transaction
from django.utils import timezone

from .models import PolicyIntent

KINDS = dict(PolicyIntent.KIND_CHOICES)
FAMILIES = dict(PolicyIntent.FAMILY_CHOICES)
RESULT_STATUSES = ("completed", "failed")
# The governing intent-channel contract (verity-engine
# docs/product/verity-shelf-policy-intent-channel-contract-2026-12-05.md)
# names the success outcome "done"; the stored state -- and the
# Dec 5-era hand-posted results -- use "completed". Accept the
# contract spelling at the boundary and store the canonical one, so
# the estate poller and HQ record the same outcome either way.
RESULT_STATUS_ALIASES = {"done": "completed"}


class IntentValidationError(ValueError):
    """The intent payload failed validation; nothing was written."""


def validate_candidate(kind, candidate):
    """The candidate shape for a kind, or IntentValidationError."""
    if not isinstance(candidate, dict):
        raise IntentValidationError(
            "Candidate must be a JSON object, "
            f"got {type(candidate).__name__}."
        )
    if kind == "reapply":
        version = candidate.get("version")
        # bool is an int subclass; True is not a version number.
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise IntentValidationError(
                "A reapply candidate must name the source version: "
                '{"version": <positive integer>}.'
            )


def create_policy_intent(
    *, shop, kind, author, change_note, candidate, family="pricing"
):
    """Validate and create one pending PolicyIntent.

    Raises IntentValidationError for an unknown kind or family, or a
    candidate that does not fit the kind; nothing is written in that
    case.
    """
    if not isinstance(kind, str) or kind not in KINDS:
        raise IntentValidationError(
            f"Unknown kind '{kind}'. Expected one of: "
            + ", ".join(sorted(KINDS))
            + "."
        )
    if not isinstance(family, str) or family not in FAMILIES:
        raise IntentValidationError(
            f"Unknown family '{family}'. Expected one of: "
            + ", ".join(sorted(FAMILIES))
            + "."
        )
    validate_candidate(kind, candidate)
    if change_note is None:
        change_note = ""
    if not isinstance(change_note, str):
        raise IntentValidationError("change_note must be a string.")
    return PolicyIntent.objects.create(
        shop=shop,
        kind=kind,
        family=family,
        author=author,
        change_note=change_note,
        candidate=candidate,
    )


def record_intent_result(intent, *, status, result):
    """Record the estate's outcome for an intent -- first result wins.

    Returns (intent, recorded): recorded is True when this call wrote
    the outcome, False when the intent was already resolved and the
    recorded state is returned unchanged. Raises
    IntentValidationError for a status outside RESULT_STATUSES or a
    non-object result; nothing is written in that case.
    """
    if intent.status != "pending":
        return intent, False
    if isinstance(status, str):
        status = RESULT_STATUS_ALIASES.get(status, status)
    if status not in RESULT_STATUSES:
        raise IntentValidationError(
            f"Unknown result status '{status}'. Expected one of: "
            + ", ".join(RESULT_STATUSES)
            + "."
        )
    if not isinstance(result, dict):
        raise IntentValidationError(
            "Result must be a JSON object, "
            f"got {type(result).__name__}."
        )
    with transaction.atomic():
        # Re-read under the row lock so two poller posts racing the
        # same intent cannot both record: the loser sees the resolved
        # state and returns it unchanged.
        locked = PolicyIntent.objects.select_for_update().get(pk=intent.pk)
        if locked.status != "pending":
            return locked, False
        locked.status = status
        locked.result = result
        locked.resolved_at = timezone.now()
        locked.save(update_fields=["status", "result", "resolved_at"])
        return locked, True


def outcome_from_flat_fields(data):
    """Build the stored outcome object from the contract's flat
    result body.

    The intent-channel contract's "Post an intent's result" shape is
    flat -- {"status": "done"|"failed", "preview": {...},
    "new_version": n, "error": "..."} -- with no nested "result"
    object; that nested shape is only what HQ's own Dec 5 hand-posted
    proof used. The estate poller posts the flat shape, so the
    endpoint accepts both: a done post stores {"preview": ...} (plus
    "new_version" when the post carries one), a failed post stores
    {"error": ...} -- the same outcome objects the owner surface
    renders verbatim either way.

    Raises IntentValidationError when the flat body cannot carry an
    outcome: a done post with no preview object, a failed post with
    no error string. Nothing is written in that case.
    """
    status = data.get("status")
    if isinstance(status, str):
        status = RESULT_STATUS_ALIASES.get(status, status)
    if status == "failed":
        error = data.get("error")
        if not isinstance(error, str) or not error:
            raise IntentValidationError(
                "A failed result must carry an error message."
            )
        return {"error": error}
    preview = data.get("preview")
    if not isinstance(preview, dict):
        raise IntentValidationError(
            "A completed result must carry a preview object or a "
            "result object."
        )
    outcome = {"preview": preview}
    if data.get("new_version") is not None:
        outcome["new_version"] = data["new_version"]
    return outcome


def serialize_intent(intent):
    """The wire shape both surfaces return for one intent.

    Intent data only: the author crosses as their username (a
    display-safe identifier the Prices page renders), never an email
    or any other account detail, and no internal record rides along.
    """
    return {
        "id": intent.id,
        "shop": intent.shop,
        "kind": intent.kind,
        "family": intent.family,
        "author": intent.author.get_username() if intent.author_id else None,
        "change_note": intent.change_note,
        "candidate": intent.candidate,
        "status": intent.status,
        "result": intent.result,
        "created_at": intent.created_at.isoformat() if intent.created_at else None,
        "resolved_at": (
            intent.resolved_at.isoformat() if intent.resolved_at else None
        ),
    }
