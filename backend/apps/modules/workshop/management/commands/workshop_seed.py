"""`manage.py workshop_seed` (Phase 7 brief D6): re-create the Workshop's
three prompt templates (version 1) and the `workshop` AIBudget row when the
owner deleted them. Idempotent; never changes an existing row."""

from django.conf import settings
from django.core.management.base import BaseCommand

from ai_core.models import AIBudget, PromptTemplate, PromptVersion
from apps.modules.workshop import seed


class Command(BaseCommand):
    help = "Re-create missing Workshop prompts and the workshop budget row (never edits one)."

    def handle(self, *args, **options):
        created = seed.ensure(PromptTemplate, PromptVersion, AIBudget, settings)
        if created:
            self.stdout.write("created: " + ", ".join(created))
        else:
            self.stdout.write("nothing to create")
