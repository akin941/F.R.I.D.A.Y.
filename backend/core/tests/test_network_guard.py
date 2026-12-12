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


# A fake resolver (the guard never patches getaddrinfo; tests inject theirs).
FAKE_DNS = {
    "browser": "198.51.100.10",
    "egress-proxy": "198.51.100.11",
    "code-runner": "198.51.100.12",
}


def fake_resolver(host, port, *args, **kwargs):
    if host not in FAKE_DNS:
        raise socket.gaierror(socket.EAI_NONAME, "unknown host")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (FAKE_DNS[host], 0))]


def hosts_for(node, env):
    return root_conftest.live_marker_hosts(node, env, resolver=fake_resolver)


def test_exemption_needs_the_marker_and_every_env_value():
    env = {**BROWSER_ENV, **SANDBOX_ENV}
    assert hosts_for(_node(), env) == frozenset()
    assert hosts_for(_node("browser_live"), env) == {
        "browser",
        "198.51.100.10",
        "egress-proxy",
        "198.51.100.11",
    }
    assert hosts_for(_node("sandbox_live"), env) == {"code-runner", "198.51.100.12"}
    missing_token = {**BROWSER_ENV, "EGRESS_PROXY_LIVE_TOKEN": ""}
    assert hosts_for(_node("browser_live"), missing_token) == frozenset()
    # srt has no exemption: its suite runs commands in a subprocess.
    assert hosts_for(_node("srt"), env) == frozenset()
    hosts = hosts_for(_node("sandbox_live"), env)
    assert root_conftest.connect_allowed(("code-runner", 8080), hosts)
    assert root_conftest.connect_allowed(("198.51.100.12", 8080), hosts)
    assert not root_conftest.connect_allowed(("browser", 8080), hosts)
    assert not root_conftest.connect_allowed(("198.51.100.10", 8080), hosts)


def test_an_unresolvable_live_host_allows_nothing():
    env = {"CODE_RUNNER_LIVE_URL": "http://nowhere-sidecar:8080", "CODE_RUNNER_LIVE_TOKEN": "t"}
    assert hosts_for(_node("sandbox_live"), env) == frozenset()


def test_a_resolved_exemption_passes_through_the_real_hook(monkeypatch, _no_live_network):
    """An HTTP client connects to the RESOLVED address, never the name: the
    installed hook lets the marker's resolved IP through, and still refuses
    any other non-loopback address. The real connect is replaced by a
    recorder, so nothing is sent."""
    hosts = hosts_for(_node("sandbox_live"), SANDBOX_ENV)
    sent = []
    blocked = root_conftest.install_network_guard(
        monkeypatch,
        hosts,
        real_connect=lambda sock, address: sent.append(address),
        real_connect_ex=lambda sock, address: sent.append(address) or 0,
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.connect(("198.51.100.12", 8080))
        assert sock.connect_ex(("198.51.100.12", 8080)) == 0
        with pytest.raises(root_conftest.NetworkBlocked):
            sock.connect(("198.51.100.10", 8080))
    finally:
        sock.close()
    assert sent == [("198.51.100.12", 8080)] * 2
    assert blocked == ["('198.51.100.10', 8080)"]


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
