"""`make friday` / `make friday-stop` (Phase 23 D8): deploy/host/friday_start.py
against a pretend Mac. No real process, port, container or home folder: `Mac`
stands in for the script's one door to the machine (`Host`), and every test
ends with the same checks -- no volume was named and no secret left the file."""

import ast
import calendar
import importlib.util
import os
import plistlib
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "deploy" / "host" / "friday_start.py"

_spec = importlib.util.spec_from_file_location("friday_start", SCRIPT)
friday_start = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(friday_start)
Result = friday_start.Result

DB_SECRET = "db-secret-4f1c9a7be2"
VOICE_KEY = "voice-key-77aa31c0"
BFF_SECRET = "bff-secret-90ab12cd34"
BRAIN_KEY_VALUE = "sk-or-v1-stored-5d2e8f"
SECRETS = (DB_SECRET, VOICE_KEY, BFF_SECRET, BRAIN_KEY_VALUE)
BRAIN_LINE = f"OPENROUTER_API_KEY={BRAIN_KEY_VALUE}\n"
TEAM = "TEAMID9999"
START = calendar.timegm((2026, 12, 20, 10, 0, 0))


def ui_in(frontend):
    """(build, lock file of its packages) of the UI on disk; fails on a half one."""
    build = (frontend / ".next/BUILD_ID").read_text()
    names = sorted(path.name for path in (frontend / ".next").iterdir() if path.name != "cache")
    assert names == ["BUILD_ID", "server.js"]
    assert (frontend / ".next/server.js").read_text() == build
    packages = frontend / "node_modules"
    lock = (packages / "next/dist/bin/next").read_text()
    assert (packages / "react").read_text() == lock
    return build, lock


class Mac:
    """Docker, processes, ports, npm and the clock, as `Host` shows them."""

    def __init__(self, repo, home):
        self.repo, self.home = repo, home
        self.env = {"PATH": "/usr/bin"}
        self.commands = []  # every command line, as a list of strings
        self.events = []  # what changed, in order
        self.compose_env = []  # what each compose command got on top
        self.clock = 0.0
        self.docker_up = True
        self.docker_opens = True
        self.commit = "a" * 40
        self.disk = 80 * friday_start.GB
        self.containers = {}  # service -> dict
        self.web_becomes_healthy = True
        self.processes = {}  # pid -> dict(ppid, started, args, cwd)
        self.ports = {}  # port -> (pid, address)
        self.next_pid = 500
        self.served_broken = []  # a half-made web UI that was started anyway
        self.fail = {}  # a word in the command line -> what it prints
        self.interrupt_build = False
        self.stubborn = set()  # pids that ignore SIGTERM
        self.ui_starts = True
        self.speech_starts = True
        self.expiry = datetime(2027, 1, 1, 12, tzinfo=UTC)
        self.terminal = True
        self.pairing = {"browsers": 1, "local_pin": True, "owner": True}
        self.manage_answers = {}  # a manage.py command -> what it answers instead

    # --- helpers for the tests

    def wall(self):
        return START + int(self.clock)

    def add_process(self, args, cwd, ppid=1, port=None, address=None, pid=None):
        if pid is None:
            self.next_pid += 1
            pid = self.next_pid
        self.processes[pid] = {
            "ppid": ppid,
            "started": time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(self.wall())),
            "args": args,
            "cwd": str(cwd),
        }
        if port:
            self.ports[port] = (pid, address or f"127.0.0.1:{port}")
        return pid

    def end_process(self, pid):
        self.processes.pop(pid, None)
        self.ports = {port: row for port, row in self.ports.items() if row[0] != pid}

    def ran(self, *words):
        lines = map(" ".join, self.commands)
        return [line for line in lines if all(word in line for word in words)]

    # --- Host

    def is_terminal(self):
        return self.terminal

    def which(self, name):
        return f"/fake/bin/{name}"

    def free_disk(self, path):
        return self.disk

    def sleep(self, seconds):
        self.clock += seconds

    def now(self):
        return self.clock

    def today(self):
        return datetime(2026, 12, 23, tzinfo=UTC)

    def http_status(self, port, path):
        if port == 8001:
            web = self.containers.get("web")
            return 200 if web and web["status"] == "running" and self._health("web") else None
        return 200 if port in self.ports else None

    def port_answers(self, port):
        return port in self.ports

    def signal(self, pid, number):
        self.events.append(f"signal {pid} {signal.Signals(number).name}")
        if number == signal.SIGKILL or pid not in self.stubborn:
            self.end_process(pid)

    def spawn(self, args, cwd, log, env=None):
        args = [str(arg) for arg in args]
        self.commands.append(args)
        self.spawn_env = env or {}
        if any(arg.endswith("next") for arg in args):
            self.events.append("ui start")
            try:
                self.served = ui_in(Path(cwd))[0]
            except (AssertionError, OSError) as error:
                self.served_broken.append(repr(error))
            port = 3001 if self.ui_starts else None
            pid = self.add_process(" ".join(args), cwd, port=port)
            if self.ui_starts:
                self.processes[pid]["args"] = "next-server (v16.4.6)"
            else:
                self.end_process(pid)
            return pid
        self.events.append("speaches start")
        return self.add_process(" ".join(args), cwd, port=8000 if self.speech_starts else None)

    def run(self, args, cwd=None, env=None, timeout=60):
        args = [str(arg) for arg in args]
        self.commands.append(args)
        line = " ".join(args)
        for word, output in self.fail.items():
            if word in line:
                self.events.append(f"failed {word}")
                if word == "npm run build":
                    self._half_a_build(cwd)
                return Result(1, b"", output.encode())
        out = getattr(self, f"_{args[0]}")(args, cwd, env or {})
        return out if isinstance(out, Result) else Result(0, (out or "").encode(), b"")

    # --- the programs

    def _docker(self, args, cwd, env):
        if not self.docker_up:
            return Result(1, b"", b"Cannot connect to the Docker daemon")
        if args[1] == "version":
            return "29.0"
        if args[1] == "ps":
            return "\n".join(f"id-{service}" for service in self.containers)
        if args[1] == "inspect":
            return "\n".join(self._inspect_row(service) for service in self.containers)
        if args[1] == "stop":
            for name in args[2:]:
                service = name.removeprefix("friday-").removesuffix("-1")
                self.containers[service]["status"] = "exited"
            return ""
        assert args[1:4] == ["compose", "-p", "friday"], args
        rest = args[4:]
        self.compose_env.append(env)
        while rest[0] == "-f":
            rest = rest[2:]
        if rest[0] == "exec":
            assert rest[1:7] == ["-T", "web", "uv", "run", "python", "manage.py"], args
            self.compose_env.pop()  # it starts no container
            return self._manage(rest[7:])
        return self._compose(rest[0], [arg for arg in rest[1:] if not arg.startswith("-")])

    def _manage(self, args):
        assert self.containers["web"]["status"] == "running"
        if args[0] in self.manage_answers:
            return self.manage_answers[args[0]]
        assert args == ["pairing_status"], args
        return f"{friday_start.json.dumps(self.pairing)}\n"

    def _compose(self, verb, services):
        self.events.append(" ".join([verb, *services]))
        if verb == "build":
            for service in services:
                self.containers.get(service, {})["old_image"] = True
        elif verb == "up":
            base = ["postgres", "redis"]
            for service in base + (services or ["web", *friday_start.BACKGROUND, "local-tls"]):
                row = self.containers.get(service)
                if row is None or row["status"] != "running" or row.pop("old_image", False):
                    self.start_container(service)
        elif verb == "restart":
            for service in services:
                self.start_container(service)
        elif verb == "stop":
            for row in self.containers.values():
                if not row.get("other_profile"):
                    row["status"] = "exited"
        else:
            raise AssertionError(f"unexpected compose command: {verb}")
        return ""

    def start_container(self, service, **extra):
        self.clock += 1
        folder = self.repo / "deploy/docker"
        self.containers[service] = {
            "status": "running",
            "started": f"t{self.clock}",
            "since": self.clock,
            "folder": folder,
            "files": [folder / name for name in friday_start.COMPOSE_FILES],
            **extra,
        }

    def _health(self, service):
        row = self.containers[service]
        if service in ("channels", "local-tls"):
            return ""
        if service == "web" and not self.web_becomes_healthy:
            return ""
        return "healthy" if self.clock >= row["since"] + 4 else ""

    def _inspect_row(self, service):
        row = self.containers[service]
        health = "" if service in ("channels", "local-tls") else self._health(service) or "starting"
        if service == "web" and health == "healthy" and not row.get("seen"):
            row["seen"] = True
            self.events.append("web healthy")
        files = ",".join(map(str, row["files"]))
        name = f"/friday-{service}-1"
        fields = (name, service, row["status"], health, row["started"], row["folder"], files)
        return "\t".join(map(str, fields))

    def _ps(self, args, cwd, env):
        if "comm=" in args:
            rows = [row.get("program") or row["args"].split()[0] for row in self.processes.values()]
            return "\n".join(["/sbin/launchd", *rows])
        if "-axww" in args:
            rows = [(1, "/sbin/launchd"), *((p, row["args"]) for p, row in self.processes.items())]
            return "\n".join(f"{pid:>5} {args}" for pid, args in rows)
        assert env == {"LC_ALL": "C", "TZ": "UTC"}
        row = self.processes.get(int(args[args.index("-p") + 1]))
        if row is None:
            return Result(1, b"", b"")
        pid = args[args.index("-p") + 1]
        return f"{pid} {row['ppid']} S {row['started']} {row['args']}  \n"

    def _lsof(self, args, cwd, env):
        if "cwd" in args:
            pid = args[args.index("-p") + 1]
            row = self.processes.get(int(pid))
            return f"p{pid}\nfcwd\nn{row['cwd']}\n" if row else Result(1, b"", b"")
        port = int(args[2].removeprefix("-iTCP:"))
        if port not in self.ports:
            return Result(1, b"", b"")
        pid, address = self.ports[port]
        return f"p{pid}\nf12\nn{address}\n"

    def _git(self, args, cwd, env):
        return self.commit

    def _sysctl(self, args, cwd, env):
        return "1"

    def _sh(self, args, cwd, env):
        assert args[1].endswith("gen-secrets.sh")
        assert self.docker_up, "gen-secrets.sh asks Docker about the old database"
        return "secrets: ok"

    def _bash(self, args, cwd, env):
        assert args[1].endswith("gen-local-tls.sh")
        return ""

    def _half_a_build(self, cwd):
        (cwd / ".next").mkdir(exist_ok=True)
        (cwd / ".next/half").write_text("half")
        # Next writes its BUILD_ID before it is done.
        (cwd / ".next/BUILD_ID").write_text("half")

    def _npm(self, args, cwd, env):
        assert 3001 not in self.ports, "npm must not run under a live web UI"
        self.events.append(" ".join(args[:3]))
        if args[1] == "ci":
            folder = cwd / "node_modules/next/dist/bin"
            folder.mkdir(parents=True)
            lock = (cwd / "package-lock.json").read_text()
            (folder / "next").write_text(lock)
            (cwd / "node_modules/react").write_text(lock)
            return ""
        assert args[1:] == ["run", "build"]
        self.cache_at_build = (cwd / ".next/cache/warm").is_file()
        self._half_a_build(cwd)
        if self.interrupt_build:
            raise KeyboardInterrupt
        (cwd / ".next/half").unlink()
        build_id = cwd / ".next/BUILD_ID"
        build_id.write_text(f"build of {(cwd / 'src/page.tsx').read_text()}")
        (cwd / ".next/server.js").write_text(build_id.read_text())
        os.utime(build_id, (self.wall(), self.wall()))
        self.clock += 5
        return ""

    def _open(self, args, cwd, env):
        self.events.append(f"open {Path(args[-1]).name}")
        if args[-1].endswith("Docker.app"):
            self.docker_up = self.docker_opens
            self.add_process(f"{args[-1]}/Contents/MacOS/com.docker.backend", "/")
        if args[-1].endswith("FridayNode.app"):
            self.add_process(f"{args[-1]}/Contents/MacOS/FridayNode", "/")
        return ""

    def _osascript(self, args, cwd, env):
        self.events.append("quit app")
        self.end_process(int(args[-1]))
        return "true"

    def _security(self, args, cwd, env):
        body = {"ExpirationDate": self.expiry.replace(tzinfo=None), "TeamIdentifier": [TEAM]}
        return Result(0, plistlib.dumps(body), b"")


class Setup:
    def __init__(self, tmp_path):
        self.home = tmp_path / "home"
        self.repo = tmp_path / "repo"
        self.applications = tmp_path / "Applications"
        self.output = []
        files = {
            "deploy/docker/compose.yml": "services: {}\n",
            "deploy/docker/Dockerfile.dev": "FROM scratch\n",
            "deploy/docker/.env": f"POSTGRES_PASSWORD={DB_SECRET}\nVOICE_API_KEY={VOICE_KEY}\n"
            f"OPENROUTER_API_KEY={BRAIN_KEY_VALUE}\n",
            "backend/uv.lock": "lock 1\n",
            "backend/pyproject.toml": "[project]\n",
            "frontend/.env.local": f"FRIDAY_BFF_SHARED_SECRET={BFF_SECRET}\n",
            "frontend/package-lock.json": "lock 1",
            "frontend/src/page.tsx": "one",
        }
        for name, text in files.items():
            self.put(name, text)
        uvicorn = self.speaches / ".venv/bin/uvicorn"
        uvicorn.parent.mkdir(parents=True)
        uvicorn.write_text("")
        for app in ("Docker", "FridayNode"):
            (self.applications / f"{app}.app/Contents").mkdir(parents=True)
        (self.applications / "FridayNode.app/Contents/embedded.provisionprofile").write_text("x")
        self.mac = Mac(self.repo.resolve(), self.home)

    @property
    def speaches(self):
        return self.home / "Library/Application Support/Friday/speaches"

    @property
    def frontend(self):
        return self.repo.resolve() / "frontend"

    def put(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run(self, *argv):
        """One `make friday...`: (exit code, what it printed)."""
        lines = []
        code = friday_start.main(
            argv or ("start",),
            host=self.mac,
            repo=self.repo,
            home=self.home,
            applications=[self.applications],
            write=lines.append,
        )
        self.output += lines
        return code, "\n".join(lines)

    def started(self):
        """A Friday that `make friday` already started once; the record is cleared."""
        code, output = self.run()
        assert code == 0, output
        (self.frontend / ".next/cache").mkdir(exist_ok=True)
        (self.frontend / ".next/cache/warm").write_text("warm")
        self.mac.clock += 60
        self.mac.events.clear()
        self.mac.commands.clear()
        return self

    def state(self):
        path = self.home / "Library/Application Support/Friday/start/state.json"
        return friday_start.json.loads(path.read_text())

    def log(self):
        path = self.home / "Library/Logs/Friday/start.log"
        return path.read_text() if path.exists() else ""


@pytest.fixture
def friday(tmp_path):
    setup = Setup(tmp_path)
    recorded = setup.mac.commands
    setup.mac.commands = everything = _Recorder(recorded)
    yield setup
    assert setup.mac.served_broken == []
    for command in everything.all:
        line = " ".join(command)
        assert not re.search(r"\bvolumes?\b|--volumes|\bprune\b|\bdown\b|\brm\b", line), line
        assert "-v" not in command and "-V" not in command, line
        assert "0.0.0.0" not in line, line
        for secret in SECRETS:
            assert secret not in line
    for text in ("\n".join(setup.output), setup.log()):
        for secret in (*SECRETS, TEAM):
            assert secret not in text


class _Recorder(list):
    """A list the tests may clear while the closing checks still see it all."""

    def __init__(self, items):
        super().__init__(items)
        self.all = list(items)

    def append(self, item):
        super().append(item)
        self.all.append(item)


# --- the first start and "nothing changed"


def test_the_first_start_brings_everything_up_in_order(friday):
    code, output = friday.run()
    assert code == 0, output
    assert friday.mac.events == [
        "build web worker node-gateway channels",
        "up web",
        "web healthy",
        "up worker node-gateway channels",
        "up",
        "npm ci --no-audit",
        "npm run build",
        "ui start",
        "speaches start",
        "open FridayNode.app",
        "open localhost:3001",
    ]
    assert friday.mac.served == "build of one"
    assert output.count("Sıradaki adım:") == 1
    assert "Friday hazır: http://localhost:3001" in output


def test_a_second_run_changes_nothing(friday):
    friday.started()
    before = friday.state()
    code, output = friday.run()
    assert code == 0, output
    assert friday.mac.events == ["up web", "up worker node-gateway channels", "up"] + [
        "open localhost:3001"
    ]
    assert not friday.mac.ran("npm") and not friday.mac.ran("compose", "restart")
    assert friday.state() == before


def test_the_web_ui_listens_on_the_loopback_only(friday):
    friday.run()
    (command,) = friday.mac.ran("dist/bin/next start")
    assert command.endswith("start -H 127.0.0.1 --port 3001")


# --- a new commit


def test_a_new_commit_restarts_web_first_and_the_others_after_it_is_healthy(friday):
    friday.started()
    friday.mac.commit = "b" * 40
    code, output = friday.run()
    assert code == 0, output
    assert friday.mac.events[:6] == [
        "up web",
        "restart web",
        "web healthy",
        "up worker node-gateway channels",
        "restart worker node-gateway channels",
        "up",
    ]
    assert not friday.mac.ran("compose", "build")
    assert friday.state()["commit"] == "b" * 40


def test_an_unhealthy_web_leaves_the_others_alone_and_is_tried_again(friday):
    friday.started()
    friday.mac.commit = "b" * 40
    friday.mac.web_becomes_healthy = False
    worker = dict(friday.mac.containers["worker"])
    code, output = friday.run()
    assert code == friday_start.WEB_UNHEALTHY
    assert friday.mac.events == ["up web", "restart web"]
    assert friday.mac.containers["worker"] == worker
    assert friday.state()["commit"] == "a" * 40
    assert "Yardımcı servislere dokunmadım" in output and output.count("Sıradaki adım:") == 1

    friday.mac.web_becomes_healthy = True
    friday.mac.events.clear()
    assert friday.run()[0] == 0
    assert "restart worker node-gateway channels" in friday.mac.events


def test_a_web_container_that_ends_fails_at_once(friday):
    friday.started()
    friday.mac.commit = "b" * 40
    start = friday.mac.start_container

    def crash(service, **extra):
        start(service, **extra)
        if service == "web":
            friday.mac.containers["web"]["status"] = "exited"

    friday.mac.start_container = crash
    before = friday.mac.clock
    assert friday.run()[0] == friday_start.WEB_UNHEALTHY
    assert friday.mac.clock - before < 30


def test_containers_that_were_off_are_not_started_twice(friday):
    friday.started()
    assert friday.run("stop")[0] == 0
    friday.mac.events.clear()
    friday.mac.commit = "b" * 40
    assert friday.run()[0] == 0
    assert not [event for event in friday.mac.events if event.startswith("restart")]


# --- the image


@pytest.mark.parametrize("name", friday_start.IMAGE_INPUTS)
def test_changed_image_inputs_build_first_and_still_start_web_first(friday, name):
    friday.started()
    friday.put(name, "changed\n")
    assert friday.run()[0] == 0
    assert friday.mac.events[:4] == [
        "build web worker node-gateway channels",
        "up web",
        "web healthy",
        "up worker node-gateway channels",
    ]
    friday.mac.events.clear()
    assert friday.run()[0] == 0
    assert not friday.mac.ran("compose", "build")[1:]


def test_a_failed_image_build_is_not_stamped(friday):
    friday.started()
    friday.put("backend/uv.lock", "lock 2\n")
    friday.mac.fail = {" build web": f"boom {DB_SECRET}"}
    code, output = friday.run()
    assert code == friday_start.CONTAINERS_FAILED
    assert friday.mac.events == ["failed  build web"]
    assert "boom [gizli]" in friday.log()
    friday.mac.fail = {}
    friday.mac.events.clear()
    assert friday.run()[0] == 0
    assert friday.mac.events[0].startswith("build")


# --- the web UI


def test_changed_sources_stop_the_old_ui_then_build_with_the_cache(friday):
    friday.started()
    old = friday.mac.ports[3001][0]
    friday.put("frontend/src/page.tsx", "two")
    code, output = friday.run()
    assert code == 0, output
    events = friday.mac.events
    assert events.index(f"signal {old} SIGTERM") < events.index("npm run build")
    assert events.index("npm run build") < events.index("ui start")
    assert "npm ci --no-audit" not in events
    assert friday.mac.cache_at_build and friday.mac.served == "build of two"
    assert (friday.frontend / ".next/cache/warm").is_file()
    assert not list(friday.frontend.glob(".friday-*"))


def test_a_changed_lock_file_installs_after_the_old_ui_stopped(friday):
    friday.started()
    old = friday.mac.ports[3001][0]
    friday.put("frontend/package-lock.json", "lock 2")
    assert friday.run()[0] == 0
    ui = [event for event in friday.mac.events if event.startswith(("signal", "npm", "ui"))]
    assert ui == [f"signal {old} SIGTERM", "npm ci --no-audit", "npm run build", "ui start"]
    assert (friday.frontend / "node_modules/next/dist/bin/next").read_text() == "lock 2"


@pytest.mark.parametrize("name", ["README.md", "e2e/smoke.e2e.ts", ".next/trace", "x.tsbuildinfo"])
def test_files_that_do_not_reach_the_build_do_not_rebuild(friday, name):
    friday.started()
    friday.put(f"frontend/{name}", "changed")
    assert friday.run()[0] == 0
    assert not friday.mac.ran("npm")


def test_a_build_made_by_hand_is_not_mistaken_for_ours(friday):
    friday.started()
    friday.put("frontend/.next/BUILD_ID", "somebody else's")
    friday.put("frontend/.next/server.js", "somebody else's")
    assert friday.run()[0] == 0
    assert friday.mac.ran("npm run build")


@pytest.mark.parametrize("step", ["npm ci", "npm run build"])
def test_a_failed_build_puts_the_old_ui_back_and_serves_it(friday, step):
    friday.started()
    stamps = friday.state()["ui"]
    friday.put("frontend/package-lock.json", "lock 2")
    friday.put("frontend/src/page.tsx", "two")
    friday.mac.fail = {step: f"error in {BFF_SECRET}"}
    code, output = friday.run()
    assert code == friday_start.UI_FAILED
    assert "önceki sürüm geri açıldı" in output and output.count("Sıradaki adım:") == 1
    assert friday.mac.served == "build of one"
    assert not (friday.frontend / ".next/half").exists()
    assert (friday.frontend / ".next/cache/warm").is_file()
    assert (friday.frontend / "node_modules/next/dist/bin/next").read_text() == "lock 1"
    assert friday.state()["ui"] == stamps
    assert not list(friday.frontend.glob(".friday-*"))
    # The rest of Friday still starts, and the next run tries again.
    assert "open localhost:3001" in friday.mac.events
    friday.mac.fail = {}
    assert friday.run()[0] == 0
    assert friday.mac.served == "build of two"


def test_a_failed_first_build_has_nothing_to_go_back_to(friday):
    friday.mac.fail = {"npm run build": "error"}
    code, output = friday.run()
    assert code == friday_start.UI_FAILED
    assert "ui start" not in friday.mac.events
    assert "open localhost:3001" not in friday.mac.events
    assert not (friday.frontend / ".next/half").exists()
    assert friday.state()["ui"] == {}


def test_ctrl_c_during_a_build_puts_the_old_ui_back(friday):
    friday.started()
    friday.put("frontend/src/page.tsx", "two")
    friday.mac.interrupt_build = True
    code, output = friday.run()
    assert code == friday_start.INTERRUPTED
    assert friday.mac.served == "build of one"
    assert friday.mac.events[-1] == "ui start"
    assert not list(friday.frontend.glob(".friday-*"))


def test_a_build_cut_off_by_a_power_cut_is_undone_at_the_next_start(friday):
    friday.started()
    friday.mac.end_process(friday.mac.ports[3001][0])
    app = friday_start.Friday(friday.repo, friday.home, friday.mac)
    app.set_aside(install=True)
    friday.mac._half_a_build(friday.frontend)
    assert friday.run()[0] == 0
    # The sources are what the old build was made of: nothing to build again.
    assert not friday.mac.ran("npm")
    assert friday.mac.served == "build of one"
    assert (friday.frontend / ".next/cache/warm").is_file()


def test_an_older_server_of_a_newer_build_is_restarted(friday):
    friday.started()
    old = friday.mac.ports[3001][0]
    newer = friday.mac.wall() + 100
    os.utime(friday.frontend / ".next/BUILD_ID", (newer, newer))
    assert friday.run()[0] == 0
    assert f"signal {old} SIGTERM" in friday.mac.events and not friday.mac.ran("npm")


def test_a_ui_open_to_the_network_is_replaced(friday):
    friday.started()
    pid = friday.mac.ports[3001][0]
    friday.mac.ports[3001] = (pid, "*:3001")
    assert friday.run()[0] == 0
    assert friday.mac.ports[3001][1] == "127.0.0.1:3001"
    assert not friday.mac.ran("npm")


def test_a_hand_started_next_start_of_this_repository_is_ours(friday):
    """What runs today: `npx next start` from frontend/, nothing recorded."""
    parent = friday.mac.add_process("npm exec next start -H 127.0.0.1 --port 3001", friday.frontend)
    pid = friday.mac.add_process("next-server (v16.4.6)", friday.frontend, parent, port=3001)
    assert friday.run()[0] == 0
    assert f"signal {pid} SIGTERM" in friday.mac.events


def test_a_ui_that_ignores_the_polite_stop_is_ended(friday):
    friday.started()
    pid = friday.mac.ports[3001][0]
    friday.mac.stubborn.add(pid)
    friday.put("frontend/src/page.tsx", "two")
    assert friday.run()[0] == 0
    assert [f"signal {pid} SIGTERM", f"signal {pid} SIGKILL"] == [
        event for event in friday.mac.events if event.startswith("signal")
    ]


def test_a_ui_that_does_not_start_fails_the_command(friday):
    friday.mac.ui_starts = False
    code, output = friday.run()
    assert code == friday_start.UI_FAILED and "Arayüz açılmadı" in output


class PowerCut(BaseException):
    """The script is gone at this moment: nothing after it runs."""


class Cutter:
    """Counts every change the script (and npm) makes under frontend/ and to the
    stamps, and breaks change number `at`, just before or just after it."""

    def __init__(self, monkeypatch, friday, at, how, moment):
        self.friday, self.at, self.how, self.moment = friday, at, how, moment
        self.count, self.dead, self.cut_at = 0, False, None
        for name in ("touch", "mkdir", "rename", "unlink"):
            self.wrap(monkeypatch, Path, name)
        self.wrap(monkeypatch, friday_start.os, "replace")
        self.wrap(monkeypatch, friday_start.shutil, "rmtree")
        for name in ("run", "spawn"):
            self.wrap(monkeypatch, friday.mac, name)

    def wrap(self, monkeypatch, owner, name):
        original = getattr(owner, name)

        def wrapped(*args, **options):
            if self.dead:
                raise PowerCut
            if name in ("run", "spawn") or not self.counts(args[0]):
                return original(*args, **options)
            self.count += 1
            mine = self.count == self.at
            if mine and self.moment == "during" and name == "rmtree":
                # Half of a folder is already gone.
                victim = next((path for path in Path(args[0]).rglob("*") if path.is_file()), None)
                if victim:
                    os.unlink(victim)
            if mine and self.moment != "after":
                self.cut(f"{self.moment} {name} {args[0]}", options)
            result = original(*args, **options)
            if mine and self.moment == "after":
                self.cut(f"after {name} {args[0]}", options)
            return result

        monkeypatch.setattr(owner, name, wrapped)

    def counts(self, path):
        path = str(path)
        return path.startswith(str(self.friday.frontend)) or path.endswith("state.json.new")

    def cut(self, where, options):
        self.cut_at = where
        if self.how == "power":
            self.dead = True
            raise PowerCut
        if self.how == "ctrl-c":
            raise KeyboardInterrupt
        if not options.get("ignore_errors"):
            raise PermissionError(where)


@pytest.mark.parametrize(
    ("how", "moment"),
    [
        ("power", "before"),
        ("power", "during"),
        ("power", "after"),
        ("ctrl-c", "before"),
        ("ctrl-c", "during"),
        ("ctrl-c", "after"),
        ("refused", "before"),
    ],
)
@pytest.mark.parametrize("scenario", ["build", "failed build", "first build", "recovery"])
def test_no_moment_of_a_build_can_lose_both_the_old_and_the_new_ui(tmp_path, scenario, how, moment):
    old, new = ("build of one", "lock 1"), ("build of two", "lock 2")
    seen = set()
    for at in range(1, 200):
        friday = Setup(tmp_path / str(at))
        if scenario == "first build":
            old = None
        else:
            friday.started()
        friday.put("frontend/src/page.tsx", "two")
        friday.put("frontend/package-lock.json", "lock 2")
        if scenario == "failed build":
            friday.mac.fail = {"npm run build": "error"}
        if scenario == "recovery":
            friday.mac.end_process(friday.mac.ports[3001][0])
            friday_start.Friday(friday.repo, friday.home, friday.mac).set_aside(install=True)
            friday.mac._half_a_build(friday.frontend)
        with pytest.MonkeyPatch.context() as patch:
            cutter = Cutter(patch, friday, at, how, moment)
            try:
                friday.run()
            except PowerCut:
                friday.mac.processes.clear()
                friday.mac.ports.clear()
        if cutter.cut_at is None:
            break
        seen.add(cutter.cut_at.split()[1])

        assert friday.mac.served_broken == [], cutter.cut_at
        # What the next start does first.
        app = friday_start.Friday(friday.repo, friday.home, friday.mac)
        if app.aside.exists():
            app.put_back()
        modules = friday.frontend / "node_modules"
        if old is None and not (friday.frontend / ".next/BUILD_ID").exists():
            left = [*modules.glob("*"), *(friday.frontend / ".next").glob("*")]
            assert app.state["ui"] == {}, cutter.cut_at
            assert how != "power" or not left, cutter.cut_at
        else:
            assert ui_in(friday.frontend) in (old, new), cutter.cut_at

        friday.mac.fail = {}
        code, output = friday.run()
        assert code == 0, (cutter.cut_at, output)
        assert ui_in(friday.frontend) == new, cutter.cut_at
        assert friday.mac.served == "build of two", cutter.cut_at
        assert not list(friday.frontend.glob(".friday-*")), cutter.cut_at
        assert friday.mac.served_broken == [], cutter.cut_at
        assert friday.run()[0] == 0 and len(friday.mac.ran("npm run build")) <= 3
    assert at > 5 and seen >= {"rename", "mkdir", "rmtree", "replace"} - (
        {"replace"} if scenario == "failed build" else set()
    )


def test_the_old_cache_wins_over_a_new_one(friday):
    friday.started()
    app = friday_start.Friday(friday.repo, friday.home, friday.mac)
    app.set_aside(install=False)
    for folder in (app.next, app.aside / "next"):
        (folder / "cache").mkdir(exist_ok=True)
        (folder / "cache/from").write_text(folder.name)
    app.put_back()
    assert (app.next / "cache/from").read_text() == "next"
    assert ui_in(friday.frontend) == ("build of one", "lock 1")


def test_a_build_is_refused_while_another_next_works_in_the_folder(friday):
    friday.started()
    ours = friday.mac.ports[3001][0]
    parent = friday.mac.add_process("npm run dev -- --port 3005", friday.frontend)
    dev = friday.mac.add_process("next-server (v16.4.6)", friday.frontend, parent, port=3005)
    # Up to date: nothing is moved, so it is none of our business.
    assert friday.run()[0] == 0
    friday.put("frontend/src/page.tsx", "two")
    friday.mac.events.clear()
    code, output = friday.run()
    assert code == friday_start.UI_FAILED and "next dev" in output
    assert {ours, dev} <= set(friday.mac.processes)
    assert not friday.mac.ran("npm run build")
    assert "Burada durur" in friday.run("start", "--dry-run")[1]
    friday.mac.end_process(dev)
    friday.mac.end_process(parent)
    assert friday.run()[0] == 0


def test_an_interrupted_build_is_not_undone_under_another_next(friday):
    friday.started()
    friday.mac.end_process(friday.mac.ports[3001][0])
    friday_start.Friday(friday.repo, friday.home, friday.mac).set_aside(install=True)
    friday.mac.add_process("node node_modules/.bin/next dev --port 3005", friday.frontend)
    assert friday.run()[0] == friday_start.UI_FAILED
    assert (friday.frontend / ".friday-previous/next/BUILD_ID").is_file()


def test_next_in_another_folder_does_not_stop_a_build(friday):
    friday.started()
    friday.mac.add_process("node node_modules/.bin/next dev", friday.home)
    friday.put("frontend/src/page.tsx", "two")
    assert friday.run()[0] == 0


# --- processes that are not ours


@pytest.mark.parametrize(
    ("args", "folder", "parent"),
    [
        ("python3 -m http.server 3001", "repo", None),
        ("next-server (v16.4.6)", "elsewhere", "npm exec next start"),
        ("next-server (v16.4.6)", "repo", "node node_modules/.bin/next dev --port 3001"),
        ("next-server (v16.4.6)", "repo", None),
    ],
)
def test_a_foreign_process_on_3001_is_reported_and_survives(friday, args, folder, parent):
    cwd = friday.frontend if folder == "repo" else friday.home
    ppid = friday.mac.add_process(parent, cwd) if parent else 1
    pid = friday.mac.add_process(args, cwd, ppid, port=3001)
    code, output = friday.run()
    assert code == friday_start.PORT_TAKEN
    assert "3001" in output and "kapatmadım" in output
    assert pid in friday.mac.processes
    assert not [event for event in friday.mac.events if event.startswith(("signal", "npm"))]
    assert friday.run("stop")[0] == 0
    assert pid in friday.mac.processes


def test_a_dev_server_below_an_unrelated_npm_start_is_foreign(friday):
    """A terminal inside some app that was itself opened with `npm start`."""
    shell = friday.mac.add_process("npm start", friday.home)
    dev = friday.mac.add_process("node .bin/next dev --port 3001", friday.frontend, shell)
    pid = friday.mac.add_process("next-server (v16.4.6)", friday.frontend, dev, port=3001)
    assert friday.run()[0] == friday_start.PORT_TAKEN
    assert friday.run("stop")[0] == 0
    assert pid in friday.mac.processes


def test_a_port_held_by_another_user_is_foreign_too(friday, monkeypatch):
    monkeypatch.setattr(friday.mac, "port_answers", lambda port: port == 3001)
    assert friday.run()[0] == friday_start.PORT_TAKEN


def test_a_foreign_process_on_8000_is_only_a_notice(friday):
    pid = friday.mac.add_process("python3 manage.py runserver 8000", friday.home, port=8000)
    code, output = friday.run()
    assert code == 0
    assert "8000" in output and "kapatmadım" in output
    assert "speaches start" not in friday.mac.events and pid in friday.mac.processes


@pytest.mark.parametrize(
    "args",
    [
        "/usr/bin/vim notes.txt",
        "next-server (v16.4.6)",
        "node node_modules/next/dist/bin/next start --port 4001",
        "uvicorn speaches.main:create_app --port 9000",
    ],
)
def test_a_reused_pid_is_never_signalled(friday, args):
    """The recorded pid now belongs to a later process, whatever it is called
    and wherever it runs."""
    friday.started()
    for kind, port in (("web", 3001), ("speaches", 8000)):
        pid = friday.state()["processes"][kind]["pid"]
        assert friday.mac.ports[port][0] == pid
        friday.mac.end_process(pid)
        folder = friday.speaches if "speaches" in args else friday.frontend
        friday.mac.add_process(args, folder, pid=pid)
    code, output = friday.run("stop")
    assert code == 0, output
    assert not [event for event in friday.mac.events if event.startswith("signal")]
    assert friday.state()["processes"] == {}


def test_a_process_is_proved_again_right_before_the_signal(friday):
    friday.started()
    app = friday_start.Friday(friday.repo, friday.home, friday.mac, write=friday.output.append)
    process = app.on_port("web", 3001)[0]
    friday.mac.end_process(process.pid)
    friday.mac.add_process("/usr/bin/vim", friday.home, pid=process.pid)
    assert app.stop_process("web", process) is True
    # Even a server that would pass every other check is a later process.
    friday.mac.end_process(process.pid)
    friday.mac.add_process("npm exec next start", friday.frontend, pid=process.pid)
    assert app.ours("web", process.pid)
    assert app.stop_process("web", process) is True
    assert process.pid in friday.mac.processes and friday.mac.events == []


# --- voice and the Mac app


def test_the_speech_key_goes_through_the_environment(friday):
    friday.run()
    (command,) = friday.mac.ran("speaches.main:create_app")
    assert "--host 127.0.0.1 --port 8000" in command
    assert friday.mac.spawn_env["API_KEY"] == VOICE_KEY


@pytest.mark.parametrize("value", ["false", "FALSE", "0", "off", '"false"', "false  # 8 GB"])
def test_the_voice_can_be_switched_off(friday, value):
    friday.put("deploy/docker/.env", f"VOICE_API_KEY={VOICE_KEY}\nFRIDAY_START_VOICE={value}\n")
    assert friday.run()[0] == 0
    assert "speaches start" not in friday.mac.events


def test_the_voice_switch_also_works_for_one_run(friday):
    friday.mac.env["FRIDAY_START_VOICE"] = "false"
    assert friday.run()[0] == 0
    assert "speaches start" not in friday.mac.events


@pytest.mark.parametrize("name", friday_start.SWITCHES)
def test_a_switch_for_one_run_is_not_for_the_containers(friday, name):
    """It would change their environment, and Compose would recreate them all."""
    friday.put("deploy/docker/.env", "FRIDAY_START_VOICE=off\nFRIDAY_START_MAC_APP=no  # note\n")
    friday.mac.env[name] = "true"
    friday.run()
    assert friday.mac.compose_env
    for env in friday.mac.compose_env:
        assert env == {"FRIDAY_START_VOICE": "off", "FRIDAY_START_MAC_APP": "no"}
    friday.put("deploy/docker/.env", "")
    friday.mac.compose_env.clear()
    friday.run()
    assert set(friday.mac.compose_env[0].values()) == {""}  # compose.yml: on


def test_voice_without_a_key_or_an_install_is_skipped(friday):
    friday.put("deploy/docker/.env", "VOICE_API_KEY=\n")
    assert friday.run()[0] == 0
    (friday.speaches / ".venv/bin/uvicorn").unlink()
    code, output = friday.run()
    assert code == 0 and "kurulu değil" in output
    assert "speaches start" not in friday.mac.events


def test_a_voice_that_does_not_open_never_fails_the_command(friday):
    friday.mac.speech_starts = False
    code, output = friday.run()
    assert code == 0 and "Ses sunucusu açılmadı" in output
    assert output.count("Sıradaki adım:") == 1


def test_an_expired_signing_profile_is_one_line(friday):
    friday.mac.expiry = datetime(2026, 12, 3, 12, tzinfo=UTC)
    code, output = friday.run()
    assert code == 0
    (line,) = [line for line in output.splitlines() if "süresi 03.12.2026" in line]
    assert line.endswith("günü doldu; bir sonraki açılışta açılmayabilir.")
    assert "FridayNode açılmadı" not in output
    assert "open FridayNode.app" in friday.mac.events


def test_an_expired_app_that_did_not_open_is_said_to_be_closed(friday):
    """The first live run said "may not open" about an app that had not."""
    friday.mac.expiry = datetime(2026, 12, 3, 12, tzinfo=UTC)
    friday.mac.fail = {"open -g": "error"}
    code, output = friday.run()
    assert code == 0
    assert "  Not: FridayNode açılmadı: imzasının süresi 03.12.2026 günü doldu.\n" in output
    assert "açılmayabilir" not in output


@pytest.mark.parametrize("value", ["false", "OFF", "0", "no"])
def test_the_mac_app_can_be_switched_off(friday, value):
    friday.put("deploy/docker/.env", f"{BRAIN_LINE}FRIDAY_START_MAC_APP={value}\n")
    friday.mac.expiry = datetime(2026, 12, 3, 12, tzinfo=UTC)
    friday.mac.fail = {"FridayNode.app": "error"}
    code, output = friday.run()
    assert code == 0
    assert [line for line in output.splitlines() if "FridayNode" in line] == [
        "5/5 FridayNode",
        "  FridayNode ayarlarda kapalı; açılmadı.",
    ]
    assert "Not:" not in output
    assert not friday.mac.ran("FridayNode")
    dry = friday.run("start", "--dry-run")[1]
    assert "- FridayNode'u açmaz (ayarlarda kapalı)" in dry
    assert "imzasının" not in dry


def test_the_mac_app_switch_leaves_an_open_app_alone(friday):
    friday.started()
    friday.mac.env["FRIDAY_START_MAC_APP"] = "false"
    assert friday.run()[0] == 0
    assert "quit app" not in friday.mac.events
    assert "open FridayNode.app" not in friday.mac.events


def test_a_valid_or_unreadable_profile_is_said_plainly(friday):
    assert "01.01.2027 gününe kadar geçerli" in friday.run()[1]
    friday.mac.fail = {"security cms": "SecPolicySetValue"}
    code, output = friday.run()
    assert code == 0 and "imza süresi okunamadı" in output


def test_an_app_that_does_not_open_never_fails_the_command(friday):
    friday.mac.fail = {"FridayNode.app": "error"}
    code, output = friday.run()
    assert code == 0 and "Friday hazır" in output
    assert "  Not: FridayNode açılmadı.\n" in output


# --- the one next step


def next_step(output):
    (line,) = [line for line in output.splitlines() if line.startswith("Sıradaki adım: ")]
    return line.removeprefix("Sıradaki adım: ")


def without_a_brain(friday, value=""):
    friday.put("deploy/docker/.env", f"POSTGRES_PASSWORD={DB_SECRET}\n{value}")


def test_full_memory_is_a_note_and_never_the_next_step(friday, monkeypatch):
    monkeypatch.setattr(friday.mac, "_sysctl", lambda args, cwd, env: "2", raising=False)
    code, output = friday.run()
    assert code == 0 and "Not: Bilgisayarın belleği dolmak üzere" in output
    assert next_step(output) == "açılan sayfadan devam et."


@pytest.mark.parametrize(
    "line",
    ["", "OPENROUTER_API_KEY=\n", 'OPENROUTER_API_KEY=""\n', "OPENROUTER_API_KEY=  # note\n"],
)
def test_no_brain_is_the_next_step_before_the_smaller_ones(friday, line):
    without_a_brain(friday, line)
    friday.mac.disk = 8 * friday_start.GB
    friday.mac.fail = {"FridayNode.app": "error"}
    code, output = friday.run()
    assert code == 0
    assert "Not: Diskte 8 GB" in output and "FridayNode açılmadı" in output
    assert "Not: Beyin bağlı değil; Friday açılır ama sorularını yanıtlayamaz." in output
    assert next_step(output) == "beyni bağlamak için `make friday-brain` yaz."


def test_a_core_problem_comes_before_the_brain(friday):
    friday.started()
    without_a_brain(friday)
    friday.put("frontend/src/page.tsx", "two")
    friday.mac.fail = {"npm run build": "error"}
    code, output = friday.run()
    assert code != 0 and "Beyin bağlı değil" in output
    assert next_step(output).startswith("Ayrıntı şu dosyanın sonunda")


def test_the_brain_key_is_only_asked_whether_it_exists(friday):
    _, output = friday.run()
    assert "Beyin" not in output
    assert BRAIN_KEY_VALUE not in output + friday.log()


def test_no_paired_browser_comes_before_the_brain_and_the_rest(friday):
    without_a_brain(friday)
    friday.mac.pairing["browsers"] = 0
    friday.mac.disk = 8 * friday_start.GB
    code, output = friday.run()
    assert code == 0
    assert "Not: Eşleşmiş bir tarayıcı yok; açılan sayfa senden bir kod isteyecek." in output
    assert "Not: Beyin bağlı değil" in output and "Not: Diskte 8 GB" in output
    assert next_step(output) == "tarayıcını eşleştirmek için `make friday-pair` yaz."
    assert not friday.mac.ran("issue_pairing_code")  # only made when asked for


def test_without_an_owner_the_next_step_is_the_owner_account(friday):
    without_a_brain(friday)
    friday.mac.pairing.update(owner=False, browsers=0)
    code, output = friday.run()
    assert code == 0 and "Friday'in sahibi henüz tanımlı değil" in output
    step = next_step(output)
    assert "manage.py bootstrap_owner --email" in step
    assert "friday-pair" not in output
    assert "set_owner" in output  # users exist, but none is the owner
    assert not friday.mac.ran("bootstrap_owner")  # only named
    guide = (SCRIPT.parents[2] / "docs/runbooks/friday-start.md").read_text(encoding="utf-8")
    before_the_first_run = guide.split("\n## Before the first run\n")[1].split("\n## ")[0]
    section = before_the_first_run.split("\n### No owner yet\n")[1]
    command = friday_start.OWNER_COMMAND.removesuffix("E-POSTAN")
    assert command in step and command in section
    assert "manage.py set_owner --email" in section


def test_a_core_problem_comes_before_the_browser(friday):
    friday.started()
    friday.mac.pairing["browsers"] = 0
    friday.put("frontend/src/page.tsx", "two")
    friday.mac.fail = {"npm run build": "error"}
    code, output = friday.run()
    assert code != 0 and "Eşleşmiş bir tarayıcı yok" in output
    assert next_step(output).startswith("Ayrıntı şu dosyanın sonunda")


def test_a_paired_browser_is_not_mentioned(friday):
    _, output = friday.run()
    assert "tarayıcı" not in output
    assert next_step(output) == "açılan sayfadan devam et."


@pytest.mark.parametrize(
    "answer",
    [
        Result(1, b"", b"Unknown command: 'pairing_status'"),
        Result(124, b"", b"timeout"),
        Result(0, b"", b""),
        Result(0, b"\xff\n", b""),
        Result(0, b"[]\n", b""),
        Result(0, b'{"browsers": "0", "local_pin": true, "owner": true}\n', b""),
        Result(0, b'{"browsers": 0}\n', b""),
        Result(1, b'{"browsers": 0, "local_pin": true, "owner": true}\n', b""),
    ],
)
def test_a_browser_check_without_an_answer_never_breaks_the_start(friday, answer):
    without_a_brain(friday)
    friday.mac.manage_answers = {"pairing_status": answer}
    code, output = friday.run()
    assert code == 0 and "Friday hazır" in output
    assert "Not: Eşleşmiş bir tarayıcı olup olmadığına bakamadım." in output
    assert next_step(output) == "beyni bağlamak için `make friday-brain` yaz."


def test_a_dry_run_names_the_missing_brain(friday):
    assert "make friday-brain" not in friday.run("start", "--dry-run")[1]
    without_a_brain(friday)
    assert "- Beyin bağlı değil: `make friday-brain` gerekli" in friday.run("start", "--dry-run")[1]


def test_a_missing_app_is_skipped(friday):
    friday_start.shutil.rmtree(friday.applications / "FridayNode.app")
    code, output = friday.run()
    assert code == 0 and "FridayNode kurulu değil" in output


# --- env files and redaction

# Every value here is what `docker compose config` (v5.8.1) gives for this file.
ENV_FILE = r"""# comment
A="quoted" # note
export B=exported
C=plain value # note
D=no#comment
E='single $A "q" \n # x'
F="esc \" \\ \$A \n end"
G="multi
line two"
H=${A}-x
I="$B/${NOPE:-dflt}"
J: colon
  K = spaced  
L=
M='it\'s'
N=a$$b
O="tab\there"
P=\$A
Q=${NOPE-d2}
R="back\slash"
S='two
lines'
"""
ENV_VALUES = {
    "A": "quoted",
    "B": "exported",
    "C": "plain value",
    "D": "no#comment",
    "E": 'single $A "q" \\n # x',
    "F": 'esc " \\ $A \n end',
    "G": "multi\nline two",
    "H": "quoted-x",
    "I": "exported/dflt",
    "J": "colon",
    "K": "spaced",
    "L": "",
    "M": "it's",
    "N": "a$b",
    "O": "tab\there",
    "P": "\\quoted",
    "Q": "d2",
    "R": "back\\slash",
    "S": "two\nlines",
}


def test_env_files_are_read_the_way_compose_reads_them(tmp_path):
    path = tmp_path / ".env"
    path.write_text(ENV_FILE)
    assert friday_start.read_env(path) == ENV_VALUES
    outside = friday_start.read_env(path, {"A": "outside"})
    assert (outside["A"], outside["H"], outside["P"]) == ("quoted", "outside-x", "\\outside")
    path.write_bytes(ENV_FILE.replace("\n", "\r\n").encode())
    assert friday_start.read_env(path)["B"] == "exported"
    path.write_text("not a statement\nA='never closed\nB=after\n")
    assert friday_start.read_env(path)["B"] == "after"
    assert friday_start.read_env(tmp_path / "missing") == {}


@pytest.mark.parametrize(
    "line", [f'VOICE_API_KEY="{VOICE_KEY}" # local', f"export VOICE_API_KEY='{VOICE_KEY}'"]
)
def test_the_speech_key_arrives_without_its_quotes(friday, line):
    friday.put("deploy/docker/.env", line + "\n")
    assert friday.run()[0] == 0
    assert friday.mac.spawn_env["API_KEY"] == VOICE_KEY


def test_the_environment_wins_over_the_file_as_in_compose(friday):
    friday.mac.env["VOICE_API_KEY"] = "from-the-shell"
    assert friday.run()[0] == 0
    assert friday.mac.spawn_env["API_KEY"] == "from-the-shell"


def test_no_way_of_writing_a_secret_escapes_the_log(friday):
    friday.put(
        "deploy/docker/.env",
        'QUOTED="quoted-secret-1" # note\n'
        "export EXPORTED=exported-secret-2\n"
        'PEM="first-line-secret-3\nsecond-line-secret-4"\n'
        "BROKEN='unclosed-secret-5\n",
    )
    friday.put("frontend/.env.production", "OTHER=frontend-secret-6\n")
    names = ("OPENAI_API_KEY", "MY_SECRET", "gh_token", "PGPASSWORD")
    for number, name in enumerate(names):
        friday.mac.env[name] = f"shell-secret-{number}"
    friday.mac.env["LANG"] = "tr_TR.UTF-8"
    friday.mac.fail = {
        " build web": "quoted-secret-1 exported-secret-2 first-line-secret-3 | "
        "second-line-secret-4 unclosed-secret-5 frontend-secret-6 "
        "shell-secret-0 shell-secret-1 shell-secret-2 shell-secret-3 tr_TR.UTF-8"
    }
    assert friday.run()[0] == friday_start.CONTAINERS_FAILED
    assert "secret-" not in friday.log()
    assert friday.log().count("[gizli]") == 10 and "tr_TR.UTF-8" in friday.log()


# --- the machine


def test_docker_is_opened_before_the_secrets_script_runs(friday):
    friday.mac.docker_up = False
    assert friday.run()[0] == 0
    assert friday.mac.events[0] == "open Docker.app"


def test_docker_that_never_comes_up(friday):
    friday.mac.docker_up = friday.mac.docker_opens = False
    code, output = friday.run()
    assert code == friday_start.NO_DOCKER
    assert friday.mac.events == ["open Docker.app"] and output.count("Sıradaki adım:") == 1


def test_too_little_disk_stops_before_anything(friday):
    friday.mac.disk = friday_start.GB
    assert friday.run()[0] == friday_start.NO_DISK
    assert friday.mac.events == []


def test_another_checkouts_stack_is_left_alone(friday, tmp_path):
    other = tmp_path / "other/deploy/docker"
    other.mkdir(parents=True)
    (other / "compose.yml").write_text("")
    friday.mac.start_container("web", folder=other)
    for action in ("start", "stop"):
        code, output = friday.run(action)
        assert code == friday_start.OTHER_INSTALL and str(tmp_path / "other") in output
    assert friday.mac.events == []
    # The folder was moved or deleted: the stack is this one's now.
    (other / "compose.yml").unlink()
    assert friday.run()[0] == 0


def test_a_running_home_server_stack_is_not_converted(friday):
    folder = friday.repo / "deploy/docker"
    friday.mac.start_container("web", files=[folder / "compose.yml", folder / "compose.daily.yml"])
    code, output = friday.run()
    assert code == friday_start.OTHER_INSTALL and "compose.daily.yml" in output
    assert friday.mac.events == []


def test_a_failing_proxy_is_a_notice_not_a_failure(friday):
    friday.mac.fail = {"gen-local-tls.sh": "no openssl"}
    code, output = friday.run()
    assert code == 0 and "FridayNode bağlanamayabilir" in output


def test_an_unexpected_error_shows_its_type_only(friday, monkeypatch):
    monkeypatch.setattr(friday.mac, "free_disk", lambda path: 1 / 0)
    code, output = friday.run()
    assert code == friday_start.UNEXPECTED
    assert "ZeroDivisionError" in output and "Traceback" not in output
    assert "Traceback" in friday.log()


def test_two_runs_at_once(friday):
    friday.started()
    with open(friday.home / "Library/Application Support/Friday/start/lock", "w") as lock:
        friday_start.fcntl.flock(lock, friday_start.fcntl.LOCK_EX)
        assert friday.run()[0] == friday_start.ALREADY_RUNNING
    assert friday.mac.events == []


@pytest.mark.parametrize("content", ["", "{", "[]", '{"processes": 3, "ui": "x"}'])
def test_a_broken_state_file_means_start_from_scratch(friday, content):
    friday.started()
    path = friday.home / "Library/Application Support/Friday/start/state.json"
    path.write_text(content)
    code, output = friday.run("start", "--dry-run")
    assert code == 0 and "docker compose build" in output


# --- the dry run


def _tree(root):
    return {path: path.stat().st_mtime_ns for path in root.rglob("*")}


def test_a_dry_run_changes_nothing(friday, tmp_path):
    before = _tree(tmp_path)
    code, output = friday.run("start", "--dry-run")
    assert code == 0 and "npm ci" in output
    assert friday.mac.events == [] and _tree(tmp_path) == before


def test_a_dry_run_of_an_up_to_date_friday(friday):
    friday.started()
    code, output = friday.run("start", "--dry-run")
    assert code == 0 and output.count("dokunmaz") == 4
    assert friday.mac.events == []


# --- stop


def test_stop_ends_our_processes_and_only_stops_the_containers(friday):
    friday.started()
    code, output = friday.run("stop")
    assert code == 0, output
    assert friday.mac.processes == {} and friday.mac.ports == {}
    assert {row["status"] for row in friday.mac.containers.values()} == {"exited"}
    assert friday.mac.events[-2:] == ["quit app", "stop"]
    assert output.count("Sıradaki adım:") == 1


def test_stopping_twice_is_safe(friday):
    friday.started()
    friday.run("stop")
    friday.mac.events.clear()
    code, output = friday.run("stop")
    assert code == 0 and output.count("zaten kapalı") == 3
    assert friday.mac.events == []


def test_stop_with_docker_off_does_not_open_it(friday):
    friday.started()
    friday.mac.docker_up = False
    code, output = friday.run("stop")
    assert code == 0 and "Docker kapalı" in output
    assert "open Docker.app" not in friday.mac.events


DOCKER = "/Applications/Docker.app/Contents"


@pytest.mark.parametrize(
    "program",
    [
        f"{DOCKER}/MacOS/com.docker.backend",
        f"{DOCKER}/MacOS/Docker Desktop.app/Contents/MacOS/Docker Desktop",
        "/Users/x/My Apps/OrbStack.app/Contents/MacOS/OrbStack",
    ],
)
def test_stop_does_not_claim_success_when_docker_is_open_but_silent(friday, program):
    friday.started()
    pid = friday.mac.add_process(f"{program} --reason=open-tray", "/")
    friday.mac.processes[pid]["program"] = program
    friday.mac.docker_up = False
    code, output = friday.run("stop")
    assert code == friday_start.NO_DOCKER
    assert "yanıt vermesi bekleniyor" in output.splitlines()[0]
    assert "bakamadım" in output and "Friday kapandı" not in output
    # What does not need Docker is stopped all the same.
    assert 3001 not in friday.mac.ports and 8000 not in friday.mac.ports


@pytest.mark.parametrize(
    ("program", "arguments"),
    [
        ("/bin/zsh", f"-c PATH={DOCKER}/Resources/bin:$PATH make friday-stop"),
        ("/bin/zsh", f"-c {DOCKER}/MacOS/com.docker.backend"),
        (f"{DOCKER}/Resources/bin/docker", "logs -f x"),
        (f"{DOCKER}/Resources/cli-plugins/docker-agent", "serve api"),
        ("/Library/PrivilegedHelperTools/com.docker.vmnetd", ""),
        (f"{DOCKER}/MacOS/com.docker.build", "--log-no-timestamp"),
        (
            f"{DOCKER}/MacOS/Docker Desktop.app/Contents/Frameworks/"
            "Docker Desktop Helper.app/Contents/MacOS/Docker Desktop Helper",
            "--type=gpu-process",
        ),
    ],
)
def test_a_mention_or_a_leftover_of_docker_is_not_an_open_docker(friday, program, arguments):
    friday.started()
    pid = friday.mac.add_process(f"{program} {arguments}", "/")
    friday.mac.processes[pid]["program"] = program
    friday.mac.docker_up = False
    before = friday.mac.clock
    code, output = friday.run("stop")
    assert code == 0 and "Docker kapalı" in output and "bekleniyor" not in output
    assert friday.mac.clock - before < 10


def test_stop_waits_a_moment_for_a_docker_that_is_opening(friday):
    friday.started()
    friday.mac.add_process("/Applications/Docker.app/Contents/MacOS/com.docker.backend", "/")
    friday.mac.docker_up = False
    sleep = friday.mac.sleep

    def opening(seconds):
        sleep(seconds)
        friday.mac.docker_up = True

    friday.mac.sleep = opening
    assert friday.run("stop")[0] == 0
    assert {row["status"] for row in friday.mac.containers.values()} == {"exited"}


def test_stop_also_ends_containers_of_another_profile(friday):
    friday.started()
    friday.mac.start_container("searxng", other_profile=True)
    assert friday.run("stop")[0] == 0
    assert friday.mac.ran("docker stop friday-searxng-1")


def test_start_after_stop_serves_again_without_a_build(friday):
    friday.started()
    friday.run("stop")
    friday.mac.commands.clear()
    assert friday.run()[0] == 0
    assert not friday.mac.ran("npm") and not friday.mac.ran("compose", "build")
    assert 3001 in friday.mac.ports and 8000 in friday.mac.ports


# --- the real door and the repository


def test_the_real_host_runs_without_a_shell_and_kills_the_whole_group(monkeypatch):
    calls = []

    class Child:
        pid = 4242
        returncode = 0

        def __init__(self, args, **options):
            calls.append((args, options))
            self.waits = 0

        def communicate(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("x", timeout)
            return b"", b""

    killed = []
    monkeypatch.setattr(friday_start.subprocess, "Popen", Child)
    monkeypatch.setattr(friday_start.os, "killpg", lambda *args: killed.append(args))
    monkeypatch.setenv("NODE_ENV", "production")
    host = friday_start.Host()
    assert host.run(["npm", "ci"], timeout=1).code == 124
    ((args, options),) = calls
    assert args == ["npm", "ci"] and not options.get("shell")
    assert options["start_new_session"] and "NODE_ENV" not in options["env"]
    assert killed == [(4242, signal.SIGTERM)]


def test_the_service_lists_match_compose():
    services = yaml.safe_load((REPO / "deploy/docker/compose.yml").read_text())["services"]
    ours = {
        name
        for name, spec in services.items()
        if isinstance(spec.get("build"), dict)
        and spec["build"].get("dockerfile") == "deploy/docker/Dockerfile.dev"
    }
    assert ours == {friday_start.WEB, *friday_start.BACKGROUND}
    checked = {name for name in friday_start.BACKGROUND if "healthcheck" in services[name]}
    assert checked == set(friday_start.WITH_HEALTHCHECK)
    for name in friday_start.COMPOSE_FILES + friday_start.IMAGE_INPUTS:
        path = REPO / name if "/" in name else REPO / "deploy/docker" / name
        assert path.is_file(), name


@pytest.mark.parametrize("name", ["friday_start.py", "friday_brain.py", "friday_pair.py"])
def test_the_scripts_run_on_the_macos_python_with_the_standard_library_only(name):
    source = SCRIPT.with_name(name).read_text(encoding="utf-8")
    tree = ast.parse(source, feature_version=(3, 9))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module.split(".")[0])
    assert imported - {"friday_start"} <= set(sys.stdlib_module_names)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's own Python")
@pytest.mark.parametrize("name", ["friday_start.py", "friday_brain.py", "friday_pair.py"])
def test_the_scripts_load_on_the_macos_python(name):
    load = "import runpy, sys; runpy.run_path(sys.argv[1], run_name='loaded')"
    command = ["/usr/bin/python3", "-I", "-c", load, str(SCRIPT.with_name(name))]
    loaded = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert loaded.returncode == 0, loaded.stderr


def test_make_only_calls_the_script():
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    recipe = r"^friday{}:\n\t@python3 -I deploy/host/friday_start\.py {}\n\n"
    assert re.search(recipe.format("", r"start \$\(FRIDAY_ARGS\)"), makefile, re.MULTILINE)
    assert re.search(recipe.format("-stop", "stop"), makefile, re.MULTILINE)
    for name in ("brain", "pair"):
        own = rf"^friday-{name}:\n\t@python3 -I deploy/host/friday_{name}\.py\n\n"
        assert re.search(own, makefile, re.MULTILINE)


def test_the_set_aside_folders_are_ignored_by_git():
    assert "/.friday-*/" in (REPO / "frontend/.gitignore").read_text().splitlines()
