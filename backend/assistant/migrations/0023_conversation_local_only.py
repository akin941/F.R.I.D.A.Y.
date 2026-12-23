"""Phase 23 (ADR-028 amendment): a conversation that holds a file kept from the
cloud stays local. Existing ones are marked from what is stored: a message with
an attachment without consent, or a forked copy that kept only the counts (its
consent is unknown, so it counts as none). Both are `personal_data` already: the
mark was set with the message, and a fork copied it."""

from django.db import migrations, models
from django.db.models import Exists, OuterRef, Q


def mark_existing(apps, schema_editor):
    Conversation = apps.get_model("assistant", "Conversation")
    Message = apps.get_model("assistant", "Message")
    MessageAttachment = apps.get_model("assistant", "MessageAttachment")
    links = MessageAttachment.objects.filter(message=OuterRef("pk"))
    kept = (
        Message.objects.exclude(attachment_counts={})
        .filter(Exists(links.filter(cloud_allowed=False)) | Q(~Exists(links)))
        .values("conversation_id")
    )
    Conversation.objects.filter(pk__in=kept, personal_data=True).update(local_only=True)


class Migration(migrations.Migration):
    dependencies = [("assistant", "0022_message_attachment_counts")]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="local_only",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_existing, migrations.RunPython.noop),
    ]
