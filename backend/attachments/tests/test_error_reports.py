"""ADR-028 decision 9: an exception on the upload or extraction path reaches
the error tracker without the file's content. The events go to an in-memory
transport; nothing is sent."""

import json
from unittest import mock

import pytest
import sentry_sdk
from django.conf import settings as django_settings
from sentry_sdk.transport import Transport

from attachments.tests.conftest import MARKER, add_text, png_with_text
from attachments.tests.conftest import add as add_picture

pytestmark = pytest.mark.django_db


class MemoryTransport(Transport):
    def __init__(self):
        super().__init__()
        self.sent = []

    def capture_envelope(self, envelope):
        self.sent.append(envelope.serialize().decode("utf-8", "replace"))


def report(call, **overrides):
    """What Sentry would get for the exception `call` raises."""
    transport = MemoryTransport()
    client = sentry_sdk.Client(
        dsn="https://key@sentry.invalid/1",
        transport=transport,
        default_integrations=False,
        **{**django_settings.SENTRY_OPTIONS, **overrides},
    )
    with sentry_sdk.isolation_scope(), sentry_sdk.new_scope() as scope:
        scope.set_client(client)
        with pytest.raises(RuntimeError) as caught:
            call()
        sentry_sdk.capture_exception(caught.value)
    [event] = transport.sent
    assert "planted" in event
    return event


@pytest.mark.parametrize(
    "broken",
    ["ai_core.images.sanitize_input", "attachments.services._decode_text"],
    ids=["picture", "text"],
)
def test_a_crash_in_cleaning_reports_no_content(owner, workspace, broken):
    def call():
        if broken.endswith("sanitize_input"):
            add_picture(owner, workspace, png_with_text(), name=f"{MARKER}.png")
        else:
            add_text(owner, workspace, MARKER, name=f"{MARKER}.txt")

    with mock.patch(broken, side_effect=RuntimeError("planted")):
        assert MARKER not in report(call)
        # The same crash with Sentry's default: the search would find it.
        assert MARKER in report(call, include_local_variables=True)


def test_a_crash_while_reading_a_pdf_reports_no_content(owner, workspace):
    def call():
        add_picture(
            owner, workspace, MARKER.encode(), name=f"{MARKER}.pdf", declared_type="application/pdf"
        )

    with mock.patch("attachments.pdf._run_child", side_effect=RuntimeError("planted")):
        assert MARKER not in report(call)
        assert MARKER in report(call, include_local_variables=True)


def test_a_crash_while_storing_reports_no_content(owner, workspace):
    with mock.patch("attachments.services._audit", side_effect=RuntimeError("planted")):
        event = report(lambda: add_text(owner, workspace, MARKER, name=f"{MARKER}.txt"))
    assert MARKER not in event and json.dumps(MARKER)[1:-1] not in event
