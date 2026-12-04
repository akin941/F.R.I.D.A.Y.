"""Phase 16 D3: every MVP 9 `LinkedTelegramChat` becomes a `ChannelPeer` on
its workspace's Telegram `ChannelAccount` (created `enabled`, `personal` --
today's Telegram turns see the workspace's memory -- and `pairing_mode`
`reply`; an existing account keeps the owner's settings). The peer keeps the
link's user, conversation and chat id (the immutable `external_id`).

Idempotent: a chat already paired on that account is skipped, so running it
again creates nothing. Channels are personal-only (ADR-020), so a link in a
company workspace is left as it was (it has relayed nothing since the
webhook relay moved onto `channels`). The `LinkedTelegramChat` rows stay;
the reverse is a no-op (the peers are ordinary channel rows by then).
"""

from django.db import migrations


def links_to_peers(apps, schema_editor):
    LinkedTelegramChat = apps.get_model("integrations", "LinkedTelegramChat")
    ChannelAccount = apps.get_model("channels", "ChannelAccount")
    ChannelPeer = apps.get_model("channels", "ChannelPeer")
    links = LinkedTelegramChat.objects.select_related("workspace").order_by("created_at")
    for link in links:
        if link.workspace.type != "personal":
            continue
        account, _ = ChannelAccount.objects.get_or_create(
            workspace_id=link.workspace_id,
            kind="telegram",
            defaults={"enabled": True, "personal": True, "pairing_mode": "reply"},
        )
        if ChannelPeer.objects.filter(account=account, external_id=link.chat_id).exists():
            continue
        ChannelPeer.objects.create(
            workspace_id=link.workspace_id,
            account=account,
            external_id=link.chat_id,
            display="",
            user_id=link.user_id,
            conversation_id=link.conversation_id,
            paired_at=link.created_at,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("integrations", "0002_facade_conversation"),
        ("channels", "0001_initial"),
        ("workspaces", "0003_room"),
    ]

    operations = [migrations.RunPython(links_to_peers, migrations.RunPython.noop)]
