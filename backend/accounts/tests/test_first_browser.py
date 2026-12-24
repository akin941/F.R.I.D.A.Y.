"""The first browser on the owner's Mac (Phase 23): `manage.py pairing_status`,
and the proof that `make friday-pair` may show the short PIN -- a browser at
http://localhost:3001 enrolls with it on the stack `make friday` starts."""

import io
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import DevicePairingCode, TrustedDevice, User
from accounts.services import register_user
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

BACKEND = Path(__file__).resolve().parents[2]
BFF_KEY = "test-bff-shared-secret"


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


def run(name, *args):
    out = io.StringIO()
    call_command(name, *args, stdout=out)
    return out.getvalue()


def status():
    return json.loads(run("pairing_status"))


def trust(owner, name="Mac — Chrome", kind=TrustedDevice.Kind.BROWSER):
    return devices._new_device(
        owner=owner,
        name=name,
        via=TrustedDevice.EnrolledVia.PIN,
        client_ip=None,
        user_agent="",
        now=timezone.now(),
        kind=kind,
    )[0]


# --- pairing_status


def test_it_counts_only_browsers_that_could_open_a_session(owner):
    assert status()["browsers"] == 0
    trust(owner, kind=TrustedDevice.Kind.NODE)
    assert status()["browsers"] == 0
    revoked, idle, live = trust(owner), trust(owner), trust(owner)
    assert status()["browsers"] == 3
    devices.revoke_device(device=revoked, actor=owner)
    TrustedDevice.objects.filter(pk=idle.pk).update(
        last_seen_at=timezone.now() - timedelta(days=4000)
    )
    assert status()["browsers"] == 1
    assert devices.device_session_is_valid(live, owner)


def test_it_prints_one_line_without_names_and_changes_nothing(owner):
    device = trust(owner, name="Gizli ad")
    before = AuditLog.objects.count(), DevicePairingCode.objects.count()
    out = run("pairing_status")
    assert out.count("\n") == 1
    assert set(json.loads(out)) == {"browsers", "local_pin", "owner"}
    for private in ("Gizli ad", owner.email, str(device.pk), str(owner.pk)):
        assert private not in out
    assert (AuditLog.objects.count(), DevicePairingCode.objects.count()) == before


def test_without_an_owner_nothing_is_paired():
    User.objects.create_user(email="agent@test.dev", is_agent=True)
    assert status()["owner"] is False and status()["browsers"] == 0


# --- the PIN from a browser on this Mac


@pytest.fixture
def as_make_friday_runs_it(settings):
    """The pairing settings of the `web` container `make friday` starts: the
    settings module and variables its compose files name, loaded for real."""
    environment = {}
    for name in ("compose.yml", "compose.local-tls.yml"):
        text = (BACKEND.parent / "deploy/docker" / name).read_text(encoding="utf-8")
        environment |= yaml.safe_load(text)["services"]["web"].get("environment", {})
    assert environment["DJANGO_SETTINGS_MODULE"] == "config.settings.dev"
    names = ("DEVICE_PAIRING_ALLOW_UNKNOWN_IP", "DEVICE_PAIRING_NETWORKS")
    # Not passed on, so deploy/docker/.env cannot change them either.
    assert not set(names) & set(environment)

    code = (
        "import json; from django.conf import settings; "
        f"print(json.dumps({{n: getattr(settings, n) for n in {names!r}}}))"
    )
    clean = {key: value for key, value in os.environ.items() if key not in names}
    clean["DJANGO_SETTINGS_MODULE"] = environment["DJANGO_SETTINGS_MODULE"]
    loaded = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env=clean,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    for name, value in json.loads(loaded.stdout.splitlines()[-1]).items():
        setattr(settings, name, value)
    settings.FRIDAY_BFF_SHARED_SECRET = BFF_KEY


def enroll(code, **headers):
    return APIClient().post(
        "/api/v1/auth/enroll", {"code": code, "device_name": "Mac"}, format="json", headers=headers
    )


@pytest.mark.parametrize(
    "address",
    [
        # `next start` without a proxy: the BFF forwards no address
        # (frontend/src/lib/client-ip.test.ts, "bare next start").
        None,
        # With a trusted header configured it is this Mac's own.
        "127.0.0.1",
        "::1",
    ],
)
def test_the_pin_as_shown_enrolls_a_browser_on_this_mac(owner, as_make_friday_runs_it, address):
    assert status() == {"browsers": 0, "local_pin": True, "owner": True}
    pin = run("issue_pairing_code", "--plain").strip()
    headers = {"X-Friday-Client-IP": address, "X-Friday-BFF-Key": BFF_KEY} if address else {}
    assert enroll(f"{pin[:4]} {pin[4:]}", **headers).status_code == 201
    assert status()["browsers"] == 1
    again = enroll(pin, **headers)
    assert (again.status_code, again.json()["code"]) == (400, "invalid_code")


def test_where_the_pin_is_refused_the_status_says_so_and_the_strong_code_works(owner, settings):
    """The production default, as in the daily stack."""
    settings.DEVICE_PAIRING_ALLOW_UNKNOWN_IP = False
    assert status()["local_pin"] is False
    assert enroll(run("issue_pairing_code", "--plain").strip()).status_code == 403
    assert enroll(run("issue_pairing_code", "--strong", "--plain").strip()).status_code == 201


@pytest.mark.parametrize("left_out", ["127.0.0.0/8", "::1/128"])
def test_a_pin_is_not_promised_when_the_loopback_was_left_out(owner, settings, left_out):
    settings.DEVICE_PAIRING_ALLOW_UNKNOWN_IP = True
    networks = [net for net in settings.DEVICE_PAIRING_NETWORKS if net != left_out]
    settings.DEVICE_PAIRING_NETWORKS = networks
    assert status()["local_pin"] is False
