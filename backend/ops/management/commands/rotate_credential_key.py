"""`manage.py rotate_credential_key` (Phase 15 D2).

Re-encrypts every stored secret -- vault credentials (trashed ones
included) and flow webhook secrets -- under the current
FRIDAY_CREDENTIAL_KEY. Rotation: put the old key in
FRIDAY_CREDENTIAL_KEY_PREVIOUS and the new one in FRIDAY_CREDENTIAL_KEY,
restart, run this, then remove the previous key. Prints counts only, never
a value; a row no configured key can read is reported by id prefix and
left untouched."""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from connectors.models import Credential
from core import crypto
from flows.models import Flow


class Command(BaseCommand):
    help = "Re-encrypt stored credentials and webhook secrets under the current key."

    def handle(self, *args, **options):
        if not crypto.key_configured():
            raise CommandError("FRIDAY_CREDENTIAL_KEY is not set or not a valid Fernet key.")
        if crypto.previous_key_invalid():
            raise CommandError("FRIDAY_CREDENTIAL_KEY_PREVIOUS is set but not a valid Fernet key.")
        done, unreadable = 0, []
        with transaction.atomic():
            for row in Credential.all_objects.select_for_update().only("pk", "ciphertext"):
                try:
                    rotated = crypto.rotate(row.ciphertext)
                except crypto.Undecryptable:
                    unreadable.append(f"credential:{str(row.pk)[:8]}")
                    continue
                Credential.all_objects.filter(pk=row.pk).update(ciphertext=rotated)
                done += 1
            for flow in (
                Flow.all_objects.select_for_update()
                .exclude(webhook_secret="")
                .only("pk", "webhook_secret")
            ):
                try:
                    rotated = crypto.rotate(flow.webhook_secret)
                except crypto.Undecryptable:
                    unreadable.append(f"flow:{str(flow.pk)[:8]}")
                    continue
                Flow.all_objects.filter(pk=flow.pk).update(webhook_secret=rotated)
                done += 1
        self.stdout.write(f"re-encrypted {done} secret(s) under the current key")
        if unreadable:
            raise CommandError(
                f"{len(unreadable)} secret(s) unreadable with every configured key "
                "(the others were re-encrypted; re-issue these): " + ", ".join(unreadable)
            )
