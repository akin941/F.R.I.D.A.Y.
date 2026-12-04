from assistant.services import create_conversation
from channels.services import pair_linked_peer


def pair(account, owner, external_id="peer-1", display="Peer"):
    conversation = create_conversation(
        workspace=account.workspace,
        actor=owner,
        private=not account.personal,
        channel=account.kind,
    )
    return pair_linked_peer(
        account=account,
        external_id=external_id,
        user=owner,
        conversation=conversation,
        display=display,
    )
