"""The Mac's own model in `make friday` / `make friday-stop` (Phase 23 D13):
deploy/host/friday_model.py on the pretend Mac of test_friday_start.py. Nothing
is built, started or asked for real; the shared fixture's closing checks (no
secret in an argument, the output or the log) run here too."""

import json
import os
import subprocess
import sys

import pytest

from ops.tests import test_friday_start as shared
from ops.tests.test_friday_start import REPO, Result, friday  # noqa: F401 -- the fixture

friday_model = sys.modules["friday_model"]

TOKEN = "apple-token-" + "7c" * 20
ON = f"FRIDAY_START_APPLE_MODEL=true\nAPPLE_LOCAL_API_KEY={TOKEN}\n"
AVAILABLE = {"context": 8192, "state": "available", "turkish": True}


@pytest.fixture
def mac(friday, monkeypatch):  # noqa: F811
    """The pretend Mac with the helper's sources, `swift` and the helper."""
    monkeypatch.setattr(shared, "SECRETS", (*shared.SECRETS, TOKEN))
    friday.put("node/friday-model/Package.swift", "// one\n")
    friday.put("node/friday-model/Sources/ModelCore/Chat.swift", "// one\n")
    mac = friday.mac
    mac.report = dict(AVAILABLE)
    mac.model_starts = True
    run, spawn = mac.run, mac.spawn

    def pretend_run(args, cwd=None, env=None, timeout=60):
        words = [str(arg) for arg in args]
        if words[0] not in ("swift", "xcode-select") and not words[0].endswith("friday-model"):
            return run(args, cwd=cwd, env=env, timeout=timeout)
        mac.commands.append(words)
        if any(word in " ".join(words) for word in mac.fail):
            return Result(1, b"", b"no")
        if words[0] == "swift":
            mac.events.append("swift build")
            built = friday.repo / "node/friday-model/.build/release/friday-model"
            built.parent.mkdir(parents=True, exist_ok=True)
            built.write_text("program")
        if words[-1] == "check":
            return Result(0, json.dumps(mac.report).encode(), b"")
        return Result(0, b"", b"")

    def pretend_spawn(args, cwd, log, env=None):
        words = [str(arg) for arg in args]
        if not words[0].endswith("friday-model"):
            return spawn(args, cwd, log, env)
        mac.commands.append(words)
        mac.events.append("model start")
        mac.model_env = env
        return mac.add_process(" ".join(words), cwd, port=8007 if mac.model_starts else None)

    monkeypatch.setattr(mac, "run", pretend_run)
    monkeypatch.setattr(mac, "spawn", pretend_spawn)
    return mac


def switch_on(friday, lines=ON):  # noqa: F811
    path = friday.repo / "deploy/docker/.env"
    path.write_text(path.read_text() + lines)


def model_events(mac):
    return [event for event in mac.events if event in ("swift build", "model start")]


@pytest.mark.parametrize("value", [None, "false", "", "0", "maybe"])
def test_it_is_off_unless_switched_on(friday, mac, value):  # noqa: F811
    if value is not None:
        switch_on(friday, f"FRIDAY_START_APPLE_MODEL={value}\nAPPLE_LOCAL_API_KEY={TOKEN}\n")
    for argument in (("start", "--dry-run"), ("start",), ("stop",)):
        code, output = friday.run(*argument)
        assert code == 0 and friday_model.LABEL not in output
    assert model_events(mac) == [] and mac.ran("friday-model") == []


def test_the_first_start_builds_asks_and_starts_it(friday, mac):  # noqa: F811
    switch_on(friday)
    code, output = friday.run()
    assert code == 0, output
    assert model_events(mac) == ["swift build", "model start"]
    assert len(mac.ran("friday-model check")) == 1
    (serve,) = mac.ran("friday-model serve")
    folder = friday.home / "Library/Application Support/Friday/apple-model"
    assert serve == f"{folder / 'friday-model'} serve"
    assert mac.model_env == {"FRIDAY_MODEL_TOKEN": TOKEN, "FRIDAY_MODEL_PORT": "8007"}
    assert os.stat(folder / "friday-model").st_mode & 0o777 == 0o700
    state = (friday.home / "Library/Application Support/Friday/start/state.json").read_text()
    assert TOKEN not in state and "apple-model" in state


def test_a_second_start_leaves_it_running(friday, mac):  # noqa: F811
    switch_on(friday)
    friday.started()
    pid = mac.ports[8007][0]
    assert friday.run()[0] == 0
    assert model_events(mac) == [] and mac.ports[8007][0] == pid


def test_new_sources_or_a_new_token_restart_it(friday, mac):  # noqa: F811
    switch_on(friday)
    friday.started()
    friday.put("node/friday-model/Sources/ModelCore/Chat.swift", "// two\n")
    assert friday.run()[0] == 0
    assert model_events(mac) == ["swift build", "model start"]
    mac.events.clear()
    path = friday.repo / "deploy/docker/.env"
    path.write_text(path.read_text().replace(TOKEN, TOKEN[::-1]))
    assert friday.run()[0] == 0
    assert model_events(mac) == ["model start"]
    assert mac.model_env["FRIDAY_MODEL_TOKEN"] == TOKEN[::-1]


@pytest.mark.parametrize(
    ("report", "words"),
    [
        ({"state": "not_enabled", "turkish": True}, "Apple Intelligence açık değil"),
        ({"state": "not_ready", "turkish": True}, "henüz hazır değil"),
        ({"state": "device_not_eligible"}, "bu Mac'te kullanılamıyor"),
        ({"state": "available", "turkish": False}, "Türkçe bilmiyor"),
        ({"state": "something new"}, "şu an kullanılamıyor"),
        ([], "sorulamadı"),
    ],
)
def test_a_model_macos_does_not_offer_is_only_reported(friday, mac, report, words):  # noqa: F811
    switch_on(friday)
    mac.report = report
    code, output = friday.run()
    assert code == 0 and words in output
    assert "model start" not in mac.events
    # Nothing was switched on or fetched for it.
    asked = [line for line in mac.ran("") if "apple-model" in line or "swift" in line]
    assert [line.split()[-1] for line in asked if "swift" not in line] == ["check"]


def test_trouble_never_fails_the_command(friday, mac):  # noqa: F811
    switch_on(friday, "FRIDAY_START_APPLE_MODEL=true\n")
    code, output = friday.run()
    assert code == 0 and "belirteci yok" in output
    switch_on(friday, f"APPLE_LOCAL_API_KEY={TOKEN}\n")
    for word, tool in (("xcode-select", "xcode-select"), ("swift build", "swift")):
        mac.fail = {word: "no"}
        code, output = friday.run()
        assert code == 0 and "derlenemedi" in output, tool
    assert model_events(mac) == []
    mac.fail = {}
    mac.model_starts = False
    code, output = friday.run()
    assert code == 0 and "Mac'in kendi modeli açılmadı" in output


def test_a_foreign_program_on_the_port_survives(friday, mac):  # noqa: F811
    switch_on(friday)
    pid = mac.add_process("/usr/local/bin/other serve", friday.home, port=8007)
    code, output = friday.run()
    assert code == 0 and "8007" in output
    assert "model start" not in mac.events
    friday.run("stop")
    assert pid in mac.processes


def test_stop_ends_it_even_after_the_switch_was_turned_off(friday, mac):  # noqa: F811
    switch_on(friday)
    friday.started()
    pid = mac.ports[8007][0]
    path = friday.repo / "deploy/docker/.env"
    path.write_text(path.read_text().replace("MODEL=true", "MODEL=false"))
    code, output = friday.run("stop")
    assert code == 0 and "Mac'in kendi modeli: kapatıldı" in output
    assert pid not in mac.processes and "apple-model" not in friday.state()["processes"]
    code, output = friday.run("stop")
    assert code == 0 and "Mac'in kendi modeli: zaten kapalı" in output


def test_a_dry_run_builds_and_starts_nothing(friday, mac):  # noqa: F811
    switch_on(friday)
    code, output = friday.run("start", "--dry-run")
    assert code == 0 and "yardımcı programı derler" in output
    assert model_events(mac) == []
    friday.started()
    assert "Mac'in kendi modeli: çalışıyor" in friday.run("start", "--dry-run")[1]


@pytest.mark.parametrize(
    ("line", "made"),
    [
        ("FRIDAY_START_APPLE_MODEL=true", True),
        ('FRIDAY_START_APPLE_MODEL="on"  # note', True),
        ("FRIDAY_START_APPLE_MODEL=false", False),
        ("# FRIDAY_START_APPLE_MODEL=true", False),
        ("", False),
    ],
)
def test_the_token_is_made_only_once_switched_on(tmp_path, line, made):
    env_file = tmp_path / ".env"
    env_file.write_text(f"POSTGRES_PASSWORD=x\n{line}\n")
    script = REPO / "deploy/docker/gen-secrets.sh"
    for _ in range(2):
        done = subprocess.run(
            ["sh", str(script), str(env_file)],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
            env={"PATH": "/usr/bin:/bin"},
        )
    values = shared.friday_start.read_env(env_file)
    token = values.get("APPLE_LOCAL_API_KEY", "")
    assert bool(token) is made
    if made:
        assert len(token) == 64 and token not in done.stdout
        assert env_file.read_text().count("APPLE_LOCAL_API_KEY=") == 1


def test_the_port_is_the_same_everywhere():
    compose = (REPO / "deploy/docker/compose.yml").read_text()
    seed = (REPO / "backend/ai_core/management/commands/seed_ai_defaults.py").read_text()
    url = f"http://host.docker.internal:{friday_model.PORT}/v1"
    assert url in compose and url in seed
