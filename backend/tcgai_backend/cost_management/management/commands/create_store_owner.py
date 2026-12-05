"""Prepare a Verity HQ owner account for one store.

Usage:
    python manage.py create_store_owner <username> <shop> [--email <email>]

Creates (or reuses) a login user and binds it to exactly one store via
StoreOwner, which is what flattens the account to that store on the HQ
surface. The user is created with an UNUSABLE password on purpose:
provisioning never invents or handles a credential. To hand the owner
working credentials, afterwards either

  * set a password with `python manage.py changepassword <username>`
    and give it to the owner over a secure channel, or
  * set the owner's email (--email) and let them use the app's
    password-reset flow.

The command is idempotent: re-running it for the same username updates
the store mapping and reports the account's current state without
touching its password.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from cost_management.models import StoreOwner


class Command(BaseCommand):
    help = "Create/prepare an HQ owner account bound to one store (password left unusable)."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("shop", help="The store's Shopify domain, e.g. pvpshoppe.myshopify.com")
        parser.add_argument("--email", default="", help="Owner email (enables password-reset handover)")

    def handle(self, *args, **options):
        User = get_user_model()
        username = options["username"]
        shop = options["shop"]
        email = options["email"]

        user, created = User.objects.get_or_create(
            username=username,
            defaults={"email": email, "is_active": True},
        )
        if created:
            user.set_unusable_password()
            user.save(update_fields=["password"])
        elif email and user.email != email:
            user.email = email
            user.save(update_fields=["email"])

        owner, owner_created = StoreOwner.objects.update_or_create(
            user=user, defaults={"shop": shop}
        )

        state = "created" if created else "already existed"
        mapping = "bound" if owner_created else "re-bound"
        self.stdout.write(
            f"Owner account '{username}' {state}; {mapping} to store {shop}."
        )
        if user.has_usable_password():
            self.stdout.write("Password: already set (left untouched).")
        else:
            self.stdout.write(
                "Password: UNUSABLE (none set). Hand over credentials with "
                f"`python manage.py changepassword {username}` or via the "
                "password-reset flow" + (" (email on file)." if user.email else
                " (no email on file -- re-run with --email first).")
            )
