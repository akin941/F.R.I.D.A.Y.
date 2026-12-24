"""The Mac's own model, as `make friday` and `make friday-stop` run it (Phase 23
D13; ADR-023; the program itself is node/friday-model).

Off unless deploy/docker/.env says FRIDAY_START_APPLE_MODEL=true. Then this
builds the helper when its sources changed, asks it whether macOS offers the
model, and keeps it running on 127.0.0.1:8007. It never switches Apple
Intelligence on and never downloads a model: what is missing is said, and Friday
goes on without it.

Used by friday_start.py, whose `Friday` every function takes: machine, process
and log handling are its own. Standard library only, macOS's own Python 3.9.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil

SWITCH = "FRIDAY_START_APPLE_MODEL"
ON_VALUES = ("true", "1", "yes", "on")
# gen-secrets.sh makes it once the switch is on; the containers send it.
TOKEN = "APPLE_LOCAL_API_KEY"
SHORTEST_TOKEN = 32
PORT = 8007
# The name of its process in the state file.
KIND = "apple-model"
LABEL = "Mac'in kendi modeli"

UNAVAILABLE = {
    "device_not_eligible": "bu Mac'te kullanılamıyor",
    "not_enabled": "kapalı, çünkü Apple Intelligence açık değil",
    "not_ready": "henüz hazır değil; macOS onu indiriyor olabilir",
}


def enabled(friday):
    return (friday.docker_env().get(SWITCH) or "").strip().lower() in ON_VALUES


def folder(friday):
    """Where the built helper lives and runs: not in the repository, so that a
    build never touches the one that is running."""
    return friday.support / KIND


def program(friday):
    return folder(friday) / "friday-model"


def is_command(friday, args):
    return args == f"{program(friday)} serve"


def package(friday):
    return friday.repo / "node/friday-model"


def sources(friday):
    """One sha256 over everything the build reads."""
    root = package(friday)
    total = hashlib.sha256()
    for path in sorted([root / "Package.swift", *root.glob("Sources/**/*.swift")]):
        content = path.read_bytes() if path.is_file() else b"\0missing"
        name = path.relative_to(root).as_posix()
        total.update(f"{name}\0{hashlib.sha256(content).hexdigest()}\n".encode())
    return total.hexdigest()


def is_built(friday):
    return program(friday).is_file() and friday.state.get("apple_build") == sources(friday)


def build(friday):
    """Build and put the helper in place. False: it did not work."""
    # Without the developer tools `swift` only opens an install window.
    if friday.ask("xcode-select", "-p").code:
        return False
    friday.say("  Yardımcı program derleniyor (bir iki dakika)")
    stamp = sources(friday)
    root = package(friday)
    command = ("swift", "build", "-c", "release", "--package-path", root)
    if friday.do(*command, timeout=900).code:
        return False
    friday._mkdir(folder(friday))
    fresh = program(friday).with_name("friday-model.new")
    try:
        shutil.copyfile(root / ".build/release/friday-model", fresh)
        os.chmod(fresh, 0o700)
        os.replace(fresh, program(friday))
    except OSError:
        return False
    friday.stamp("apple_build", stamp)
    return True


def gap(friday):
    """Why macOS does not offer the model ("" = it does). Only asks."""
    shown = friday.ask(program(friday), "check", timeout=60)
    try:
        report = json.loads(shown.out.decode("utf-8", "replace"))
    except ValueError:
        report = None
    if shown.code or not isinstance(report, dict):
        return "sorulamadı"
    if report.get("state") != "available":
        return UNAVAILABLE.get(report.get("state"), "şu an kullanılamıyor")
    return "" if report.get("turkish") is True else "Türkçe bilmiyor"


def spawn(friday, token):
    friday._mkdir(friday.logs)
    pid = friday.host.spawn(
        [program(friday), "serve"],
        cwd=folder(friday),
        log=friday.logs / f"{KIND}.log",
        # In the environment, never on the command line, where `ps` shows it.
        env={"FRIDAY_MODEL_TOKEN": token, "FRIDAY_MODEL_PORT": str(PORT)},
    )
    return friday._record_new(KIND, pid)


def step(friday):
    """Part of `make friday`. Trouble here never fails the command."""
    if not enabled(friday):
        return
    friday.say(f"  {LABEL}")
    token = friday.docker_env().get(TOKEN) or ""
    if len(token) < SHORTEST_TOKEN:
        friday.notice(
            f"{LABEL} başlamadı: belirteci yok.",
            f"{SWITCH}=true satırını deploy/docker/.env dosyasına yaz, sonra `make friday` yaz.",
        )
        return
    if not is_built(friday) and not build(friday):
        friday.notice(
            f"{LABEL} başlamadı: yardımcı program derlenemedi.",
            f"Ayrıntı şu dosyanın sonunda: {friday.log_file}",
        )
        return
    missing = gap(friday)
    if missing:
        # The owner's decision, in System Settings: nothing is switched on here.
        friday.notice(f"{LABEL} {missing}. Friday onsuz çalışır.")
        return
    ours, foreign, loopback = friday.on_port(KIND, PORT)
    if foreign:
        friday.notice(
            f"{PORT} numaralı kapıyı başka bir program kullanıyor; onu kapatmadım, "
            f"{LABEL} başlamadı.",
            friday._free_the_port(PORT),
        )
        return
    # A server started with another token or from an older build.
    run = hashlib.sha256(f"{friday.state['apple_build']} {token}".encode()).hexdigest()
    if ours and not (loopback and friday.state.get("apple_run") == run):
        friday.stop_process(KIND, ours)
        ours = None
    if ours is None:
        ours = spawn(friday, token)
        friday.stamp("apple_run", run)
    else:
        friday.record(KIND, ours)
    # Without the token it answers 401: enough to know that it listens.
    if ours is None or not friday._answers(KIND, ours, PORT, "/v1/models", 20):
        friday.notice(
            f"{LABEL} açılmadı; Friday onsuz çalışır.",
            f"Ayrıntı şu dosyanın sonunda: {friday.logs / f'{KIND}.log'}",
        )


def plan(friday):
    """Part of `make friday FRIDAY_ARGS=--dry-run`: reads only."""
    if not enabled(friday):
        return
    ours, foreign, _ = friday.on_port(KIND, PORT)
    if foreign:
        friday.say(f"- {LABEL} başlamaz: {PORT} numaralı kapıda başka bir program var")
    elif ours and is_built(friday):
        friday.say(f"- {LABEL}: çalışıyor")
    else:
        first = "" if is_built(friday) else "yardımcı programı derler, "
        friday.say(f"- {LABEL}: {first}macOS sunuyorsa başlatır")


def stop(friday):
    """Part of `make friday-stop`: also after the switch was turned off."""
    if enabled(friday) or friday._recorded(KIND) or program(friday).is_file():
        friday._stop_kind(KIND, PORT, LABEL)
