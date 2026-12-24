"""The anonymous auth views take a JSON POST and nothing else (Phase 23,
ADR-008): what a hostile web page can make the owner's browser send to
127.0.0.1 without a CORS preflight spends neither a PIN guess nor a throttle
counter."""

import pytest
from django.core.cache import cache
from django.urls import get_resolver
from rest_framework.permissions import IsAuthenticated
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import DevicePairingCode, TrustedDevice
from accounts.services import register_user
from config.tests.test_channel_matrix import routed_api_views
from core.json_only import JsonPostOnly

pytestmark = pytest.mark.django_db

ENROLL = "/api/v1/auth/enroll"
PAIR = "/api/v1/nodes/pair"
ANONYMOUS = [
    ENROLL,
    "/api/v1/auth/devices/session",
    "/api/v1/auth/refresh",
    "/api/v1/auth/logout",
    PAIR,
]
# What a page can send across origins without asking: the three form types and
# a body without any type.
FORM_TYPES = [
    "application/x-www-form-urlencoded",
    "multipart/form-data; boundary=x",
    "text/plain",
    "",
]


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def counted(monkeypatch):
    """Every key a throttle writes."""
    keys = []
    real = cache.set

    def spy(key, *args, **kwargs):
        keys.append(str(key))
        return real(key, *args, **kwargs)

    monkeypatch.setattr(cache, "set", spy)
    return lambda: [key for key in keys if "throttle" in key]


def pin(owner, device_kind=TrustedDevice.Kind.BROWSER):
    raw, code = devices.issue_pairing_code(
        owner=owner,
        kind=DevicePairingCode.Kind.PIN,
        issued_via=DevicePairingCode.IssuedVia.MANAGEMENT_COMMAND,
        device_kind=device_kind,
    )
    return raw, code


@pytest.mark.parametrize("path", ANONYMOUS)
def test_only_a_json_post_is_counted(path, counted):
    client = APIClient()
    for content_type in FORM_TYPES:
        response = client.generic("POST", path, b'{"code": "00000000"}', content_type=content_type)
        assert response.status_code == 415, content_type
        assert response.json()["code"] == "unsupported_media_type"
    # An <img> or a link reaches the throttles too, unless refused before them.
    for method in ("GET", "HEAD", "OPTIONS", "PUT"):
        response = client.generic(method, path, b"{}", content_type="application/json")
        assert response.status_code == 405, method
    assert counted() == []
    client.generic("POST", path, b"{}", content_type="application/json; charset=utf-8")
    assert counted()


@pytest.mark.parametrize(
    "path, kind", [(ENROLL, TrustedDevice.Kind.BROWSER), (PAIR, TrustedDevice.Kind.NODE)]
)
def test_a_form_post_spends_no_guess(owner, path, kind):
    _, code = pin(owner, kind)
    before = DevicePairingCode.objects.filter(pk=code.pk).values().get()
    wrong = {"code": "00000000", "device_name": "x", "node_name": "x", "protocol_versions": 1}
    for _ in range(6):  # five wrong guesses end a PIN
        assert APIClient().post(path, wrong, format="multipart").status_code == 415
    assert DevicePairingCode.objects.filter(pk=code.pk).values().get() == before


def test_the_pin_still_works_after_a_page_tried_to_burn_it(owner):
    raw, _ = pin(owner)
    for _ in range(6):
        APIClient().post(ENROLL, {"code": "00000000", "device_name": "x"}, format="multipart")
    response = APIClient().post(ENROLL, {"code": raw, "device_name": "Mac"}, format="json")
    assert response.status_code == 201


def test_every_anonymous_view_of_these_two_apps_is_json_only():
    """A new one must not forget it."""
    anonymous = {
        view
        for view, _ in routed_api_views(get_resolver())
        if view.__module__ in ("accounts.views", "nodes.views")
        and IsAuthenticated not in view.permission_classes
    }
    assert len(anonymous) == len(ANONYMOUS)
    for view in anonymous:
        assert issubclass(view, JsonPostOnly), view
