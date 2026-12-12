"""Phase 13 branch 7 (brief D14, Risks "LAN exposure creeps"): every port
any compose file in the repository publishes is bound to 127.0.0.1, no
service uses the host network, and `compose.home.yml` publishes nothing and
binds only the status directory (never a single file), read-only. Docker-published ports bypass
`ufw`, so this test is the guard; the only LAN-facing listener is Caddy on
the host (`deploy/home/Caddyfile.example`). Parsed YAML, no Docker."""

import configparser
import os
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
HOME_COMPOSE = REPO / "deploy" / "docker" / "compose.home.yml"
HOME_DIR = REPO / "deploy" / "home"
_SKIP_DIRS = {".git", "node_modules", ".venv", ".claude", ".next", "__pycache__"}
_COMPOSE_NAME = re.compile(r"^(docker-)?compose(\.[\w-]+)*\.ya?ml$")
LOOPBACK = "127.0.0.1"

if not (REPO / "deploy" / "docker").is_dir():  # a backend-only image, not a checkout
    pytest.skip("no repository checkout around the backend", allow_module_level=True)
HOME_SETTINGS = (
    "HOME_BACKUP_STATUS_PATH",
    "HOME_RESTORE_DRILL_STATUS_PATH",
    "HOME_BACKUP_WARN_HOURS",
    "HOME_BACKUP_FAIL_HOURS",
    "HOME_DRILL_WARN_DAYS",
    "HOME_DRILL_FAIL_DAYS",
    "HOME_FDE_CONFIRMED_ON",
    # Phase 13b D1/D2.
    "HOME_SERVER_PLATFORM",
    "HOME_BACKUP_OFFSITE_REPOSITORY",
)


def compose_files():
    found = []
    for root, dirs, files in os.walk(REPO):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        found.extend(Path(root) / name for name in sorted(files) if _COMPOSE_NAME.match(name))
    return found


def _load(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def port_problems(document):
    """`service: entry` for every published port not bound to 127.0.0.1 and
    every host-network service in one parsed compose document."""
    problems = []
    for service, spec in (document.get("services") or {}).items():
        spec = spec or {}
        if spec.get("network_mode") == "host":
            problems.append(f"{service}: network_mode host")
        for entry in spec.get("ports") or []:
            if isinstance(entry, dict):
                published = entry.get("published")
                if published is not None and entry.get("host_ip") != LOOPBACK:
                    problems.append(f"{service}: {entry}")
                continue
            text = str(entry)
            # host_ip:published:target[/proto] with host_ip 127.0.0.1; a bare
            # "target" or "published:target" binds every interface.
            if not text.startswith(f"{LOOPBACK}:") or text.count(":") != 2:
                problems.append(f"{service}: {text}")
    return problems


def test_the_repository_has_the_expected_compose_files():
    names = {path.relative_to(REPO).as_posix() for path in compose_files()}
    assert {
        "deploy/docker/compose.yml",
        "deploy/docker/compose.daily.yml",
        "deploy/docker/compose.home.yml",
    } <= names


@pytest.mark.parametrize("path", compose_files(), ids=lambda p: p.relative_to(REPO).as_posix())
def test_every_published_port_is_loopback_only(path):
    assert port_problems(_load(path)) == []


@pytest.mark.parametrize(
    "ports",
    [
        ["0.0.0.0:8001:8000"],
        ["8001:8000"],
        ["8000"],
        [8000],
        ["192.168.1.20:443:443"],
        ["[::]:8001:8000"],
        [{"target": 8000, "published": 8001}],
        [{"target": 8000, "published": "8001", "host_ip": "0.0.0.0"}],
    ],
)
def test_the_guard_refuses_non_loopback_ports(ports):
    document = {"services": {"web": {"ports": ports}}}
    assert port_problems(document) != []


def test_the_guard_refuses_the_host_network():
    assert port_problems({"services": {"web": {"network_mode": "host"}}}) == [
        "web: network_mode host"
    ]


@pytest.mark.parametrize(
    "ports",
    [
        ["127.0.0.1:8001:8000"],
        ["127.0.0.1:5353:5353/udp"],
        [{"target": 1, "host_ip": LOOPBACK, "published": 2}],
    ],
)
def test_the_guard_accepts_loopback_ports(ports):
    assert port_problems({"services": {"web": {"ports": ports}}}) == []


def test_the_home_override_publishes_nothing():
    document = _load(HOME_COMPOSE)
    for service, spec in document["services"].items():
        assert "ports" not in (spec or {}), service
        assert (spec or {}).get("network_mode") is None, service


def test_the_home_override_binds_only_the_status_directory_read_only():
    document = _load(HOME_COMPOSE)
    services = document["services"]
    assert set(services) == {"web", "worker"}
    volumes = services["web"]["volumes"]
    assert [v["target"] for v in volumes] == ["/run/friday-home"]
    (volume,) = volumes
    assert volume["type"] == "bind"
    assert volume["read_only"] is True
    # The stack refuses to start without it; Docker never creates it.
    assert volume["bind"]["create_host_path"] is False
    # The status subdirectory, never the backup directory (dumps, env file).
    assert volume["source"].endswith("/status")
    assert "volumes" not in services["worker"]


def test_no_compose_file_bind_mounts_a_single_json_file():
    """The scripts replace status.json / drill.json atomically (rename); a
    single-file bind mount pins the old inode, so the container would read
    a stale status forever. Only directories are bound."""
    for path in compose_files():
        for service, spec in (_load(path).get("services") or {}).items():
            for volume in (spec or {}).get("volumes") or []:
                if isinstance(volume, dict):
                    source = str(volume.get("source", ""))
                else:  # short syntax: SOURCE:TARGET[:MODE]
                    source = str(volume).split(":", 1)[0]
                assert not source.endswith(".json"), (path, service, volume)


def test_the_status_paths_live_in_the_mounted_directory():
    services = _load(HOME_COMPOSE)["services"]
    target = services["web"]["volumes"][0]["target"]
    web = services["web"]["environment"]
    for name in ("HOME_BACKUP_STATUS_PATH", "HOME_RESTORE_DRILL_STATUS_PATH"):
        assert Path(web[name]).parent == Path(target), name


def test_the_scripts_write_the_status_files_into_the_status_directory():
    backup = (HOME_DIR / "friday-backup.sh").read_text(encoding="utf-8")
    drill = (HOME_DIR / "friday-restore-drill.sh").read_text(encoding="utf-8")
    for script in (backup, drill):
        assert "STATUS_DIR=${FRIDAY_STATUS_DIR:-$BACKUP_DIR/status}" in script
        assert "$BACKUP_DIR/status.json" not in script
        assert "$BACKUP_DIR/drill.json" not in script
    assert 'mv "$STATUS_DIR/status.json.part" "$STATUS_DIR/status.json"' in backup
    assert 'mv "$STATUS_DIR/drill.json.part" "$STATUS_DIR/drill.json"' in drill


def test_the_home_override_sets_every_home_setting_in_web_and_worker():
    services = _load(HOME_COMPOSE)["services"]
    web = services["web"]["environment"]
    worker = services["worker"]["environment"]
    for name in HOME_SETTINGS:
        assert name in web
        assert name in worker
    assert web["HOME_BACKUP_STATUS_PATH"] == "/run/friday-home/status.json"
    assert web["HOME_RESTORE_DRILL_STATUS_PATH"] == "/run/friday-home/drill.json"
    # Nothing is mounted in the worker, so its status paths stay unset.
    assert worker["HOME_BACKUP_STATUS_PATH"] == ""
    assert worker["HOME_RESTORE_DRILL_STATUS_PATH"] == ""


def test_every_home_setting_exists_in_django_settings_and_env_example(settings):
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    for name in HOME_SETTINGS:
        assert hasattr(settings, name), name
        assert f"# {name}=" in example, name
    assert settings.HOME_BACKUP_WARN_HOURS == 26
    assert settings.HOME_BACKUP_FAIL_HOURS == 72
    assert settings.HOME_DRILL_WARN_DAYS == 35
    assert settings.HOME_DRILL_FAIL_DAYS == 90


def _unit(name):
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read(HOME_DIR / name, encoding="utf-8")
    return parser


def test_the_backup_timer_is_nightly_and_persistent():
    timer = _unit("friday-backup.timer")
    assert timer["Timer"]["OnCalendar"] == "*-*-* 03:10:00"
    assert timer["Timer"]["Persistent"] == "true"
    assert timer["Install"]["WantedBy"] == "timers.target"


def test_the_backup_service_runs_the_script_as_the_friday_user():
    service = _unit("friday-backup.service")["Service"]
    assert service["Type"] == "oneshot"
    assert service["User"] == "friday"
    assert service["ExecStart"] == "/usr/local/bin/friday-backup"
    assert service["NoNewPrivileges"] == "true"
    assert service["ReadWritePaths"] == "/var/backups/friday"


def test_the_caddyfile_binds_the_lan_address_only():
    text = (HOME_DIR / "Caddyfile.example").read_text(encoding="utf-8")
    directives = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "bind 192.168.1.20" in directives
    assert "admin off" in directives
    assert "auto_https off" in directives
    assert "reverse_proxy 127.0.0.1:8002" in directives
    assert not any("0.0.0.0" in line for line in directives)
    assert not any(line.startswith("bind") and line != "bind 192.168.1.20" for line in directives)


def test_the_channels_poller_publishes_nothing_and_stays_small():
    """Phase 16 D3: the `channels` service only dials out (Telegram long
    polling): no port, no host network, the worker's image and env, a
    256 MB memory cap (8 GB Mac), and the run_channels command; the daily
    and Mac overrides add settings, never a port."""
    docker = REPO / "deploy" / "docker"
    base = _load(docker / "compose.yml")["services"]
    channels = base["channels"]
    worker = base["worker"]
    assert "ports" not in channels and "expose" not in channels
    assert channels.get("network_mode") is None
    assert channels["build"] == worker["build"]
    # The worker's env, minus the browser settings and bearers only the
    # worker holds (Phase 17 D4) and the code runner's (Phase 17 D8).
    worker_env = {
        k: v
        for k, v in worker["environment"].items()
        if not k.startswith(("BROWSER_", "CODE_RUNNER_"))
    }
    assert channels["environment"] == worker_env
    assert channels["command"] == "uv run python manage.py run_channels"
    assert channels["mem_limit"] == "256m"
    assert channels["environment"]["TELEGRAM_MODE"] == "${TELEGRAM_MODE:-poll}"
    for name in ("compose.daily.yml", "compose.mac.yml"):
        override = _load(docker / name)["services"]["channels"]
        assert set(override) == {"environment"}, name


def test_the_signal_daemon_is_opt_in_unpublished_and_pinned_by_the_owner():
    """Phase 16 D5: the signal-cli sidecar runs only under the `signal`
    profile, publishes nothing, is reachable only over the internal `signal`
    network (joined by `channels` and `worker` alone), keeps its linked
    device in a volume no Friday service mounts, stays under 512 MB, and
    its image is either digest-pinned or the owner's SIGNAL_CLI_IMAGE
    (empty by default, so the profile refuses to start unpinned)."""
    document = _load(REPO / "deploy" / "docker" / "compose.yml")
    services = document["services"]
    signal = services["signal-cli"]
    assert signal["profiles"] == ["signal"]
    assert "ports" not in signal and "expose" not in signal
    assert signal.get("network_mode") is None
    assert signal["mem_limit"] == "512m"
    assert signal["read_only"] is True
    assert signal["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in signal["security_opt"]
    image = signal["image"]
    assert image == "${SIGNAL_CLI_IMAGE:-}" or re.search(r"@sha256:[0-9a-f]{64}$", image)
    command = signal["command"]
    assert command[command.index("--http") + 1] == "0.0.0.0:8080"  # in-container only
    assert command[command.index("--receive-mode") + 1] == "manual"
    assert sorted(signal["networks"]) == ["signal", "signal-egress"]
    assert document["networks"]["signal"] == {"internal": True}

    def members(network):
        return sorted(
            name
            for name, spec in services.items()
            if network in ((spec or {}).get("networks") or [])
        )

    assert members("signal") == ["channels", "signal-cli", "worker"]
    assert members("signal-egress") == ["signal-cli"]
    assert signal["volumes"] == ["signal-cli-data:/var/lib/signal-cli"]
    for name, spec in services.items():
        if name != "signal-cli":
            for volume in (spec or {}).get("volumes") or []:
                assert "signal-cli-data" not in str(volume), name
    for name in ("SIGNAL_CLI_URL", "SIGNAL_ACCOUNT"):
        assert services["worker"]["environment"][name] == f"${{{name}:-}}"
    # No override adds a port or a network to it.
    for override in ("compose.daily.yml", "compose.mac.yml"):
        assert "signal-cli" not in (
            _load(REPO / "deploy" / "docker" / override).get("services") or {}
        )


def test_the_search_sidecar_is_opt_in_unpublished_and_pinned_by_the_owner():
    """Phase 17 D2: the SearXNG sidecar runs only under the `search`
    profile, publishes nothing, is reachable only over the internal
    `search` network (joined by `web` and `worker` alone), has its own
    egress network, stays under 256 MB, is read-only with every capability
    dropped, mounts only its settings file read-only, and its image is
    either digest-pinned or the owner's SEARXNG_IMAGE (empty by default, so
    the profile refuses to start unpinned)."""
    document = _load(REPO / "deploy" / "docker" / "compose.yml")
    services = document["services"]
    search = services["searxng"]
    assert search["profiles"] == ["search"]
    assert "ports" not in search and "expose" not in search
    assert search.get("network_mode") is None
    assert search["mem_limit"] == "256m"
    assert search["read_only"] is True
    assert search["cap_drop"] == ["ALL"]
    assert "cap_add" not in search
    assert "no-new-privileges:true" in search["security_opt"]
    image = search["image"]
    assert image == "${SEARXNG_IMAGE:-}" or re.search(r"@sha256:[0-9a-f]{64}$", image)
    assert search["volumes"] == ["../searxng/settings.yml:/etc/searxng/settings.yml:ro"]
    assert all("noexec" in mount for mount in search["tmpfs"])
    assert sorted(search["networks"]) == ["search", "search-egress"]
    assert document["networks"]["search"] == {"internal": True}

    def members(network):
        return sorted(
            name
            for name, spec in services.items()
            if network in ((spec or {}).get("networks") or [])
        )

    assert members("search") == ["searxng", "web", "worker"]
    assert members("search-egress") == ["searxng"]
    assert services["web"]["environment"]["WEB_SEARCH_URL"] == (
        "${WEB_SEARCH_URL:-http://searxng:8080}"
    )
    for override in ("compose.daily.yml", "compose.mac.yml", "compose.home.yml"):
        assert "searxng" not in (_load(REPO / "deploy" / "docker" / override).get("services") or {})


def test_the_searxng_settings_turn_json_on_and_fetching_extras_off():
    config = _load(REPO / "deploy" / "searxng" / "settings.yml")
    assert "json" in config["search"]["formats"]
    assert config["server"]["limiter"] is False
    assert config["server"]["image_proxy"] is False
    assert config["server"]["public_instance"] is False
    assert config["search"]["favicon_resolver"] == ""
    assert config["general"]["enable_metrics"] is False
    engines = config["use_default_settings"]["engines"]["keep_only"]
    assert 1 <= len(engines) <= 6
    # The placeholder SearXNG refuses; the real key comes from SEARXNG_SECRET.
    assert config["server"]["secret_key"] == "ultrasecretkey"
    assert "SEARXNG_SECRET" in (REPO / "deploy" / "docker" / "gen-secrets.sh").read_text()


def test_the_browser_sidecars_are_opt_in_unpublished_and_owner_pinned():
    """Phase 17 D4: `browser` and `egress-proxy` run only under the
    `browser` profile, publish nothing, use no host network, keep every
    capability dropped with no new privileges and a read-only root, stay
    within their memory budget; the browser sits on the internal `browser`
    network ONLY (no route out except the proxy), the proxy alone joins
    `browser-egress`; both base images come from owner env build args that
    are empty by default (the build fails unpinned) and each Dockerfile
    refuses a value without a digest. The bearers are the worker's only."""
    docker = REPO / "deploy" / "docker"
    document = _load(docker / "compose.yml")
    services = document["services"]
    browser, proxy = services["browser"], services["egress-proxy"]
    for spec in (browser, proxy):
        assert spec["profiles"] == ["browser"]
        assert "ports" not in spec and "expose" not in spec
        assert spec.get("network_mode") is None
        assert spec["read_only"] is True
        assert spec["cap_drop"] == ["ALL"] and "cap_add" not in spec
        assert "no-new-privileges:true" in spec["security_opt"]
        assert spec.get("privileged") is not True
        assert isinstance(spec["pids_limit"], int)
        assert "image" not in spec
    assert browser["mem_limit"] == "1g" and browser["shm_size"] == "256m"
    assert proxy["mem_limit"] == "128m"
    assert browser["build"]["args"] == {"PLAYWRIGHT_IMAGE": "${BROWSER_PLAYWRIGHT_IMAGE:-}"}
    assert proxy["build"]["args"] == {"PYTHON_IMAGE": "${EGRESS_PROXY_PYTHON_IMAGE:-}"}
    for dockerfile, arg in (
        ("Dockerfile.browser", "PLAYWRIGHT_IMAGE"),
        ("Dockerfile.egress-proxy", "PYTHON_IMAGE"),
    ):
        text = (REPO / "backend" / "connectors" / "docker" / dockerfile).read_text()
        assert f"FROM ${{{arg}}}" in text
        assert "@sha256:[0-9a-f]{64}$" in text
    assert browser["networks"] == ["browser"]
    assert sorted(proxy["networks"]) == ["browser", "browser-egress"]
    assert document["networks"]["browser"] == {"internal": True}
    # Review hardening: Docker's embedded DNS answers service names only --
    # every other name is forwarded to the browser's own loopback (no DNS
    # tunnel); an init reaps the hard-capped calls' processes.
    assert browser["dns"] == ["127.0.0.1"]
    assert browser["init"] is True
    assert "dns" not in proxy  # the proxy resolves the allowlisted hosts
    # The preflight's private probe: an allowlisted name resolving to the
    # proxy's own private address on `browser`.
    from connectors.bridges.browser import PROBE_PRIVATE_HOST

    assert proxy["networks"]["browser"]["aliases"] == [PROBE_PRIVATE_HOST]

    def members(network):
        return sorted(
            name
            for name, spec in services.items()
            if network in ((spec or {}).get("networks") or [])
        )

    assert members("browser") == ["browser", "egress-proxy", "worker"]
    assert members("browser-egress") == ["egress-proxy"]
    assert set(browser["environment"]) == {"BROWSER_SERVICE_TOKEN", "BROWSER_PROXY_SERVER"}
    assert set(proxy["environment"]) == {"BROWSER_PROXY_TOKEN"}
    # Only the worker (besides the sidecars) holds the bearers.
    for name, spec in services.items():
        env = (spec or {}).get("environment") or {}
        holds = {"BROWSER_SERVICE_TOKEN", "BROWSER_PROXY_TOKEN"} & set(env)
        if name == "worker":
            assert holds == {"BROWSER_SERVICE_TOKEN", "BROWSER_PROXY_TOKEN"}
        elif name not in ("browser", "egress-proxy"):
            assert not holds, name
    for override in ("compose.daily.yml", "compose.mac.yml", "compose.home.yml"):
        overridden = _load(docker / override).get("services") or {}
        assert "browser" not in overridden and "egress-proxy" not in overridden
    secrets = (docker / "gen-secrets.sh").read_text()
    assert "BROWSER_SERVICE_TOKEN" in secrets and "BROWSER_PROXY_TOKEN" in secrets


def test_the_code_runner_is_opt_in_unpublished_network_less_and_owner_pinned():
    """Phase 17 D8: `code-runner` runs only under the `sandbox` profile,
    publishes nothing, uses no host network and sits on the internal
    `sandbox` network ONLY, shared with the worker alone (no route out, no
    Postgres/Redis/web); read-only root, every capability dropped but
    CAP_SETUID/CAP_SETGID (to drop each job to its uid), no new privileges,
    the default seccomp profile, no /dev/shm, pids/memory/CPU capped, noexec
    tmpfs scratch (the runner's 0700 /tmp, the jobs' /jobs owned by the job uid, 0700,
    inode-capped so a file flood is ENOSPC, not an OOM kill), no
    DNS of its own; the base image comes from an owner env build arg that is
    empty by default and the Dockerfile refuses a value without a digest.
    The bearer is the worker's and the runner's only."""
    docker = REPO / "deploy" / "docker"
    document = _load(docker / "compose.yml")
    services = document["services"]
    spec = services["code-runner"]
    assert spec["profiles"] == ["sandbox"]
    assert "ports" not in spec and "expose" not in spec
    assert spec.get("network_mode") is None and spec.get("privileged") is not True
    assert spec["read_only"] is True
    assert spec["cap_drop"] == ["ALL"]
    assert sorted(spec["cap_add"]) == ["SETGID", "SETUID"]
    assert spec["security_opt"] == ["no-new-privileges:true"]  # default seccomp kept
    assert spec["ipc"] == "none"
    assert spec["pids_limit"] == 64 and spec["mem_limit"] == "384m" and spec["cpus"] == 1.0
    assert spec["init"] is True
    assert spec["dns"] == ["127.0.0.1"]
    assert spec["tmpfs"] == [
        "/tmp:rw,noexec,nosuid,nodev,size=8m,mode=0700",
        "/jobs:rw,noexec,nosuid,nodev,size=64m,nr_inodes=20000,mode=0700,uid=10101,gid=10101",
    ]
    assert "image" not in spec and "volumes" not in spec
    assert spec["build"]["args"] == {"PYTHON_IMAGE": "${CODE_RUNNER_PYTHON_IMAGE:-}"}
    text = (REPO / "backend" / "sandbox" / "docker" / "Dockerfile.code-runner").read_text()
    assert "FROM ${PYTHON_IMAGE}" in text and "@sha256:[0-9a-f]{64}$" in text
    assert "pip install" not in text and "apt-get" not in text
    assert spec["networks"] == ["sandbox"]
    assert document["networks"]["sandbox"] == {"internal": True}

    def members(network):
        return sorted(
            name
            for name, other in services.items()
            if network in ((other or {}).get("networks") or [])
        )

    assert members("sandbox") == ["code-runner", "worker"]
    assert set(spec["environment"]) == {"CODE_RUNNER_TOKEN"}
    holders = sorted(
        name
        for name, other in services.items()
        if "CODE_RUNNER_TOKEN" in ((other or {}).get("environment") or {})
    )
    assert holders == ["code-runner", "worker"]
    for name in (
        "compose.daily.yml",
        "compose.home.yml",
        "compose.local-tls.yml",
        "compose.mac.yml",
    ):
        override = _load(docker / name).get("services") or {}
        assert "code-runner" not in override, name
