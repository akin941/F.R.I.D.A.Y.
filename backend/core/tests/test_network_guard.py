"""Phase 19 (ADR-023 implementation policy): the test-suite network guard in
`backend/conftest.py` -- `socket.socket.connect` / `connect_ex` refuse every
non-loopback destination, injected resolvers are untouched, and a live
marker's exemption needs both the marker and its env values."""

import socket
from types import SimpleNamespace

import pytest

import conftest as root_conftest

TEST_NET = ("203.0.113.7", 443)  # RFC 5737 documentation range


def test_a_non_loopback_connect_is_refused_and_recorded(_no_live_network):
    with pytest.raises(root_conftest.NetworkBlocked):
        socket.create_connection(TEST_NET, timeout=1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(root_conftest.NetworkBlocked):
            sock.connect_ex(TEST_NET)
    finally:
        sock.close()
    assert len(_no_live_network) == 2
    # The guard would fail this test at teardown; it fired as intended here.
    _no_live_network.clear()


def test_a_swallowed_refusal_still_fails_the_test(_no_live_network):
    """Code that catches the error cannot hide a missing mock: the attempt
    is recorded and the fixture fails the test at teardown."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.connect(("198.51.100.9", 443))
    except OSError:
        pass
    finally:
        sock.close()
    assert _no_live_network, "the attempt must be recorded"
    _no_live_network.clear()


def test_loopback_and_unix_sockets_are_allowed(tmp_path):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        client = socket.create_connection(server.getsockname(), timeout=2)
        client.close()
    finally:
        server.close()
    assert root_conftest.connect_allowed(("::1", 80, 0, 0))
    assert root_conftest.connect_allowed(("localhost", 80))
    assert root_conftest.connect_allowed(str(tmp_path / "sock"))
    assert not root_conftest.connect_allowed(("10.0.0.1", 80))
    assert not root_conftest.connect_allowed(("friday-mac.local", 80))


def test_resolvers_are_not_patched():
    """Only connect/connect_ex are guarded: tests inject their own DNS."""
    assert socket.getaddrinfo.__module__ == "socket"
    assert socket.socket.connect.__name__ == "guarded_connect"
    assert socket.socket.connect_ex.__name__ == "guarded_connect_ex"


def _node(*markers):
    return SimpleNamespace(get_closest_marker=lambda name: object() if name in markers else None)


BROWSER_ENV = {
    "BROWSER_LIVE_URL": "http://browser:8080",
    "BROWSER_LIVE_TOKEN": "t",
    "EGRESS_PROXY_LIVE_URL": "http://egress-proxy:3128",
    "EGRESS_PROXY_LIVE_TOKEN": "t",
}
SANDBOX_ENV = {"CODE_RUNNER_LIVE_URL": "http://code-runner:8080", "CODE_RUNNER_LIVE_TOKEN": "t"}


def test_exemption_needs_the_marker_and_every_env_value():
    env = {**BROWSER_ENV, **SANDBOX_ENV}
    assert root_conftest.live_marker_hosts(_node(), env) == frozenset()
    assert root_conftest.live_marker_hosts(_node("browser_live"), env) == {
        "browser",
        "egress-proxy",
    }
    assert root_conftest.live_marker_hosts(_node("sandbox_live"), env) == {"code-runner"}
    missing_token = {**BROWSER_ENV, "EGRESS_PROXY_LIVE_TOKEN": ""}
    assert root_conftest.live_marker_hosts(_node("browser_live"), missing_token) == frozenset()
    # srt has no exemption: its suite runs commands in a subprocess.
    assert root_conftest.live_marker_hosts(_node("srt"), env) == frozenset()
    hosts = root_conftest.live_marker_hosts(_node("sandbox_live"), env)
    assert root_conftest.connect_allowed(("code-runner", 8080), hosts)
    assert not root_conftest.connect_allowed(("browser", 8080), hosts)


def test_an_unmarked_test_cannot_use_an_exemption(monkeypatch, _no_live_network):
    for name, value in {**BROWSER_ENV, **SANDBOX_ENV}.items():
        monkeypatch.setenv(name, value)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(root_conftest.NetworkBlocked):
            sock.connect(("code-runner", 8080))
    finally:
        sock.close()
    _no_live_network.clear()


@pytest.mark.sandbox_live
def test_a_marked_test_without_its_env_is_guarded_as_usual(monkeypatch, _no_live_network):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(root_conftest.NetworkBlocked):
            sock.connect(("203.0.113.8", 8080))
    finally:
        sock.close()
    _no_live_network.clear()
