"""Phase 15 D2: `manage.py rotate_credential_key` and the
`connectors_credentials` preflight row -- counts only, never a value."""

from io import StringIO

import pytest
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.services import register_user
from connectors import credentials
from core import crypto
from core.channels import CHANNEL_WEB
from flows.models import Flow
from ops import preflight
from ops.preflight import FAIL, PASS
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db
SECRET = "ghp_SUPERSECRETVALUE_0123456789abcd"


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def personal(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


def _row():
    return {r.name: r for r in preflight.check_connectors()}["connectors_credentials"]


def test_rotation_re_encrypts_credentials_and_webhook_secrets(settings, owner, personal):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FRIDAY_CREDENTIAL_KEY = old
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    credentials.create_credential(
        actor=owner,
        workspace=personal,
        channel=CHANNEL_WEB,
        connector="github",
        name="token",
        kind="bearer",
        value=SECRET,
    )
    flow = Flow.objects.create(workspace=personal, name="F", created_by=owner)
    Flow.objects.filter(pk=flow.pk).update(webhook_secret=crypto.encrypt("hook-secret"))
    assert _row().status == PASS

    settings.FRIDAY_CREDENTIAL_KEY = new
    assert _row().status == FAIL
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = old
    out = StringIO()
    call_command("rotate_credential_key", stdout=out)
    assert "re-encrypted 2 secret(s)" in out.getvalue()
    assert SECRET not in out.getvalue() and "hook-secret" not in out.getvalue()
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    assert credentials.credential_value(personal, "github", "token")[1] == SECRET
    flow.refresh_from_db()
    assert crypto.decrypt(flow.webhook_secret) == "hook-secret"
    assert _row().status == PASS


def test_without_a_key(settings, owner, personal):
    settings.FRIDAY_CREDENTIAL_KEY = ""
    assert _row().status == PASS  # nothing stored
    with pytest.raises(CommandError):
        call_command("rotate_credential_key", stdout=StringIO())


def test_rotation_refuses_a_bad_previous_key_and_reports_unreadable_rows(settings, owner, personal):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = "not-a-key"
    with pytest.raises(CommandError):
        call_command("rotate_credential_key", stdout=StringIO())
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    credentials.create_credential(
        actor=owner,
        workspace=personal,
        channel=CHANNEL_WEB,
        connector="github",
        name="token",
        kind="bearer",
        value=SECRET,
    )
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    with pytest.raises(CommandError) as exc:
        call_command("rotate_credential_key", stdout=StringIO())
    assert "unreadable" in str(exc.value) and SECRET not in str(exc.value)
