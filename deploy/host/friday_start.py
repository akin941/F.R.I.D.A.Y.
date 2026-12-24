"""`make friday` / `make friday-stop`: start and stop Friday on the owner's Mac.

    python3 -I deploy/host/friday_start.py start [--dry-run]
    python3 -I deploy/host/friday_start.py stop

Phase 23 brief, D8; runbook docs/runbooks/friday-start.md. The stack is the one
that `make up-local-tls` starts (compose.yml + compose.local-tls.yml) plus the
production web UI as a host process on 127.0.0.1:3001, the speech server on
127.0.0.1:8000 and the FridayNode app.

Standard library only, and it runs on macOS's own Python 3.9. Everything that
touches the machine goes through `Host`, so the tests replace that one class.

Rules this file keeps:
- `web` restarts first (its start command migrates) and must be healthy before
  the worker, the node gateway or the channels restart;
- a stamp is written only after the step it stands for succeeded;
- a process is signalled only after pid, start time, command and working
  directory prove that it is ours; a foreign one on our port is reported;
- no volume is ever touched: containers are only stopped, never removed;
- nothing from an .env file is printed, logged or put on a command line.
"""

from __future__ import annotations

import argparse
import calendar
import fcntl
import hashlib
import http.client
import json
import os
import plistlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import traceback
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

# Exit codes (`make` itself turns every failure into 2 and prints this number).
OK = 0
UNEXPECTED = 1
NO_DOCKER = 10
NO_DISK = 11
CONTAINERS_FAILED = 12
WEB_UNHEALTHY = 13
UI_FAILED = 14
PORT_TAKEN = 15
OTHER_INSTALL = 16
ALREADY_RUNNING = 17
# Shared by the commands that talk to the owner (friday_brain.py, friday_pair.py).
NO_TERMINAL = 20
NEEDS_START = 24
INTERRUPTED = 130

PROJECT = "friday"
# Asks for a password, so the owner types it; runbook friday-start.md has it too.
OWNER_COMMAND = (
    f"docker exec -it {PROJECT}-web-1 uv run python manage.py bootstrap_owner --email E-POSTAN"
)
COMPOSE_FILES = ("compose.yml", "compose.local-tls.yml")
# Every service that runs the backend image, `web` first.
WEB = "web"
BACKGROUND = ("worker", "node-gateway", "channels")
# Those of BACKGROUND with a healthcheck in compose.yml.
WITH_HEALTHCHECK = ("worker", "node-gateway")
# What the owner may tell `make friday` to leave alone, and how. The setup page
# reads the same words (backend/config/setup_page.py).
SWITCHES = ("FRIDAY_START_VOICE", "FRIDAY_START_MAC_APP")
OFF_VALUES = ("false", "0", "no", "off")
IMAGE_INPUTS = (
    "deploy/docker/Dockerfile.dev",
    "backend/uv.lock",
    "backend/pyproject.toml",
)

# The main programs of the two apps. Not their helpers, some of which stay
# behind after a quit, and not the command line tools inside the bundle.
DOCKER_PROGRAMS = (
    "/Docker.app/Contents/MacOS/com.docker.backend",
    "/Docker.app/Contents/MacOS/Docker Desktop.app/Contents/MacOS/Docker Desktop",
    "/OrbStack.app/Contents/MacOS/OrbStack",
)

LOOPBACK = "127.0.0.1"
API_PORT = 8001
UI_PORT = 3001
SPEECH_PORT = 8000
UI_URL = "http://localhost:3001"

GB = 1024**3
DISK_STOP = 3 * GB
DISK_WARN = 10 * GB

# Frontend entries that never change what `next build` produces.
UI_IGNORED_DIRS = {
    "node_modules",
    "coverage",
    "test-results",
    "playwright-report",
    "e2e",
    "out",
    "build",
}
UI_IGNORED_FILES = {".DS_Store", ".env.example", "next-env.d.ts"}
UI_IGNORED_SUFFIXES = (".tsbuildinfo", ".log", ".md")

_NEXT_START = re.compile(r"(?:^|[/\s])next(?:\.js)? start\b|\bnpm (?:run(?:-script)? )?start\b")
_NEXT_DEV = re.compile(r"(?:^|[/\s])next(?:\.js)? dev\b|\bnpm run(?:-script)? dev\b")
_NEXT_BUILD = re.compile(r"(?:^|[/\s])next(?:\.js)? build\b|\bnpm run(?:-script)? build\b")

# An env file as Compose reads it; the values in the tests are Compose's own.
_ENV_KEY = re.compile(
    r"(?:\s|#[^\n]*(?:\n|$))*(?:export\s+)?([A-Za-z_][\w.\[\]-]*)[^\S\n]*[=:][^\S\n]*"
)
_ENV_QUOTED = re.compile(
    r"'(?P<single>(?:[^'\\]|\\.)*)'|\"(?P<double>(?:[^\"\\]|\\.)*)\"", re.DOTALL
)
_VARIABLE = (
    r"\$(?:(?P<dollar>\$)|\{(?P<braced>\w+)(?:(?P<how>:?[-+?])(?P<other>[^}]*))?\}"
    r"|(?P<plain>[A-Za-z_]\w*))"
)
_ENV_VARIABLE = re.compile(_VARIABLE)
_ENV_ESCAPE_OR_VARIABLE = re.compile(r"\\(?P<escape>.)|" + _VARIABLE, re.DOTALL)
# Environment variables whose value never reaches the log.
_SECRET_NAME = re.compile(r"KEY|SECRET|TOKEN|PASSWORD", re.IGNORECASE)
SHORTEST_REDACTED = 6

# Phase 23 D4: the three brain rows read this one key; `make friday-brain` sets it.
BRAIN_KEY = "OPENROUTER_API_KEY"
# What the summary's one next step is chosen by, the most important first.
CORE, BROWSER, BRAIN, REST = range(4)

Result = namedtuple("Result", "code out err")
Process = namedtuple("Process", "pid ppid started args")
Container = namedtuple("Container", "name service status health started workdir files")


class Stop(Exception):
    """The command cannot go on: what happened, and the one thing to do next."""

    def __init__(self, code, message, next_step):
        super().__init__(message)
        self.code = code
        self.message = message
        self.next_step = next_step


class Host:
    """The machine: every command, process, port and clock used below."""

    def __init__(self):
        self.env = {
            key: value
            for key, value in os.environ.items()
            # NODE_ENV=production would make `npm ci` skip the build tools.
            if key not in {"NODE_ENV", "MAKEFLAGS", "MFLAGS", "MAKELEVEL"}
        }
        known = [
            "/opt/homebrew/bin",
            "/usr/local/bin",
            str(Path.home() / ".docker/bin"),
            "/Applications/Docker.app/Contents/Resources/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
        path = [part for part in self.env.get("PATH", "").split(os.pathsep) if part]
        self.env["PATH"] = os.pathsep.join(path + [part for part in known if part not in path])
        self.env["NEXT_TELEMETRY_DISABLED"] = "1"

    def run(self, args, cwd=None, env=None, timeout=60):
        """Run a command to its end. Its whole process group dies with a
        timeout or Ctrl-C, so no half-finished build keeps running."""
        try:
            child = subprocess.Popen(
                [str(arg) for arg in args],
                cwd=cwd,
                env={**self.env, **(env or {})},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as error:
            return Result(127, b"", type(error).__name__.encode())
        try:
            out, err = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._kill_group(child)
            return Result(124, b"", b"timeout")
        except BaseException:
            self._kill_group(child)
            raise
        return Result(child.returncode, out, err)

    @staticmethod
    def _kill_group(child):
        for number, grace in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
            try:
                os.killpg(child.pid, number)
            except OSError:
                pass
            try:
                child.communicate(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                continue

    def spawn(self, args, cwd, log, env=None):
        """Start a process that outlives this command and its terminal."""
        descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            child = subprocess.Popen(
                [str(arg) for arg in args],
                cwd=cwd,
                env={**self.env, **(env or {})},
                stdin=subprocess.DEVNULL,
                stdout=descriptor,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError:
            return None
        finally:
            os.close(descriptor)
        return child.pid

    def signal(self, pid, number):
        try:
            os.kill(pid, number)
        except OSError:
            pass

    def which(self, name):
        return shutil.which(name, path=self.env["PATH"])

    def free_disk(self, path):
        return shutil.disk_usage(path).free

    def http_status(self, port, path):
        """The status of a GET on the loopback, or None. No proxy, no redirect."""
        connection = http.client.HTTPConnection(LOOPBACK, port, timeout=5)
        try:
            connection.request("GET", path)
            return connection.getresponse().status
        except (OSError, http.client.HTTPException):
            return None
        finally:
            connection.close()

    def port_answers(self, port):
        try:
            socket.create_connection((LOOPBACK, port), timeout=2).close()
            return True
        except OSError:
            return False

    def is_terminal(self):
        return sys.stdin.isatty() and sys.stdout.isatty()

    def sleep(self, seconds):
        time.sleep(seconds)

    def now(self):
        return time.monotonic()

    def today(self):
        return datetime.now(timezone.utc)


def env_entries(text):
    """(name, start of the name, start and end of the value as written, the
    match of a quoted value or None) of every entry of an env file."""
    at = 0
    while at < len(text):
        key = _ENV_KEY.match(text, at)
        if key is None:
            at = (text.find("\n", at) + 1) or len(text)
            continue
        quoted = _ENV_QUOTED.match(text, key.end())
        if quoted is None:
            line = text[key.end() :].partition("\n")[0]
            at = key.end() + len(line)
            end = key.end() + len(line.partition(" #")[0].rstrip())
        else:
            at = end = quoted.end()
        yield key[1], key.start(1), key.end(), end, quoted


def read_env(path, outside=None):
    """KEY -> value of an env file, read the way Compose reads it: `export`,
    quotes over several lines, notes after a value, `$OTHER` and `${OTHER:-x}`
    (`outside`, the environment, wins over the file). The values are for a
    child's environment and for redaction only; never print one."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return parse_env(text, outside)


def parse_env(text, outside=None):
    values = {}

    def expand(match):
        parts = match.groupdict()
        if parts.get("escape"):
            known = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "$": "$"}
            return known.get(parts["escape"], match.group())
        if parts["dollar"]:
            return "$"
        name, how, other = parts["braced"] or parts["plain"], parts["how"] or "", parts["other"]
        value = (outside or {}).get(name, values.get(name))
        if value is None or (how.startswith(":") and not value):
            return other if how.endswith("-") else ""
        return other if how.endswith("+") else value

    for name, _, start, end, quoted in env_entries(text):
        if quoted is None:
            value = _ENV_VARIABLE.sub(expand, text[start:end])
        elif quoted["single"] is not None:
            value = quoted["single"].replace("\\'", "'")
        else:
            value = _ENV_ESCAPE_OR_VARIABLE.sub(expand, quoted["double"])
        values[name] = value
    return values


def brain_key(values):
    """The stored OpenRouter key, or "". Compose reads `NAME=  # note` as the
    value `# note`; for a key that means none is stored."""
    value = values.get(BRAIN_KEY, "")
    return "" if value.startswith("#") else value


def digest(root, names):
    """One sha256 over the names and contents of files under `root`."""
    total = hashlib.sha256()
    for name in names:
        path = Path(root) / name
        content = path.read_bytes() if path.is_file() else b"\0missing"
        total.update(f"{name}\0{hashlib.sha256(content).hexdigest()}\n".encode())
    return total.hexdigest()


def same_folder(one, other):
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


class Friday:
    # What the owner typed; the shared messages name it.
    command = "make friday"

    def __init__(self, repo, home, host, applications=None, dry_run=False, write=None):
        self.repo = Path(repo).resolve()
        self.home = Path(home)
        self.host = host
        self.applications = applications or [Path("/Applications"), self.home / "Applications"]
        self.dry_run = dry_run
        self.write = write or (lambda line: print(line, flush=True))

        self.docker_dir = self.repo / "deploy/docker"
        self.frontend = self.repo / "frontend"
        self.next = self.frontend / ".next"
        self.aside = self.frontend / ".friday-previous"
        self.discard = self.frontend / ".friday-discard"
        self.support = self.home / "Library/Application Support/Friday"
        self.speaches = self.support / "speaches"
        self.state_file = self.support / "start/state.json"
        self.logs = self.home / "Library/Logs/Friday"
        self.log_file = self.logs / "start.log"

        self.compose_files = [self.docker_dir / name for name in COMPOSE_FILES]
        self.exit_code = OK
        self.notices = []  # (importance, next step)
        self.state = self._load_state()

    # --- output, log, state

    def say(self, message):
        self.write(message)

    def notice(self, message, next_step=None, importance=REST):
        """Something the owner should know; the command goes on. Without a next
        step it is only a note."""
        if next_step:
            self.notices.append((importance, next_step))
        self.say(f"  Not: {message}")

    def next_step(self, otherwise):
        """The summary's one next step: the most important notice, the earliest
        of equals."""
        return min(self.notices, key=lambda row: row[0], default=(REST, otherwise))[1]

    def secrets(self):
        """What must not reach the log: every value of the env files, whole, by
        line and as written, and the environment's own keys and passwords."""
        found = {value for name, value in self.host.env.items() if _SECRET_NAME.search(name)}
        paths = [path for path in self.frontend.glob(".env*") if path.name != ".env.example"]
        for path in [self.docker_dir / ".env", *paths]:
            found.update(read_env(path, self.host.env).values())
            try:
                written = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            found.update(line.partition("=")[2].strip().strip("\"'") for line in written)
        found.update([line.strip() for value in found for line in value.splitlines()])
        return {value for value in found if len(value) >= SHORTEST_REDACTED}

    def scrub(self, text):
        for value in sorted(self.secrets(), key=len, reverse=True):
            text = text.replace(value, "[gizli]")
        return text

    def log(self, text):
        self._mkdir(self.logs)
        descriptor = os.open(self.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", errors="replace") as stream:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            stream.write(f"[{stamp}] {self.scrub(text).rstrip()}\n")

    def _mkdir(self, path):
        if self.dry_run:
            raise AssertionError("a dry run writes nothing")
        path.mkdir(parents=True, exist_ok=True)

    def _load_state(self):
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        processes = state.get("processes")
        if not isinstance(processes, dict):
            processes = {}
        # Another checkout's stamps say nothing about this one.
        if state.get("repo") != str(self.repo):
            state = {}
        if not isinstance(state.get("ui"), dict):
            state["ui"] = {}
        return {**state, "repo": str(self.repo), "processes": processes}

    def _save_state(self):
        self._mkdir(self.state_file.parent)
        temporary = self.state_file.with_name("state.json.new")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(self.state, stream, indent=2, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.state_file)

    def stamp(self, name, value):
        self.state[name] = value
        self._save_state()

    # --- commands

    def ask(self, *args, env=None, timeout=30):
        """A command that only reads. Its output is never logged."""
        return self.host.run(args, env=env, timeout=timeout)

    def do(self, *args, cwd=None, env=None, timeout=120):
        """A command that changes something. Logged, with .env values removed."""
        if self.dry_run:
            raise AssertionError("a dry run changes nothing")
        result = self.host.run(args, cwd=cwd, env=env, timeout=timeout)
        output = (result.out + b"\n" + result.err).decode("utf-8", "replace")
        self.log(f"$ {' '.join(map(str, args))}\nexit {result.code}\n{output}")
        return result

    def compose_command(self, *args):
        files = [part for path in self.compose_files for part in ("-f", path)]
        return ("docker", "compose", "-p", PROJECT, *files, *args)

    def compose(self, *args, timeout=1800):
        """The containers get the switches of the env file only. One given for
        a single run would change their environment, and so recreate all of
        them now and again next time."""
        kept = read_env(self.docker_dir / ".env", self.host.env)
        env = {name: kept.get(name, "") for name in SWITCHES}
        return self.do(*self.compose_command(*args), env=env, timeout=timeout)

    def wait(self, check, seconds, every=2):
        """`check()` until it is true (True) or the deadline passes (False)."""
        deadline = self.host.now() + seconds
        while True:
            if check():
                return True
            if self.host.now() >= deadline:
                return False
            self.host.sleep(every)

    # --- processes

    def process(self, pid):
        result = self.ask(
            *("ps", "-ww", "-p", str(pid)),
            *("-o", "pid=,ppid=,stat=,lstart=,args="),
            # A fixed language and time zone: the start time is an identity.
            env={"LC_ALL": "C", "TZ": "UTC"},
        )
        fields = result.out.decode("utf-8", "replace").split(None, 8)
        if result.code or len(fields) < 9 or fields[2].startswith("Z"):
            return None
        return Process(int(fields[0]), int(fields[1]), " ".join(fields[3:8]), fields[8].strip())

    def programs(self):
        """(pid, command line) of every running program."""
        listed = self.ask("ps", "-axww", "-o", "pid=,args=")
        rows = (line.split(None, 1) for line in listed.out.decode("utf-8", "replace").splitlines())
        return [(int(row[0]), row[1].strip()) for row in rows if len(row) == 2]

    def folder_of(self, pid):
        result = self.ask("lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn")
        for line in result.out.decode("utf-8", "replace").splitlines():
            if line.startswith("n"):
                return line[1:]
        return None

    def listeners(self, port):
        """pid -> the addresses it listens on."""
        result = self.ask("lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpn")
        found, pid = {}, None
        for line in result.out.decode("utf-8", "replace").splitlines():
            if line.startswith("p") and line[1:].isdigit():
                pid = int(line[1:])
                found[pid] = set()
            elif line.startswith("n") and pid is not None:
                found[pid].add(line[1:])
        return found

    def _lineage(self, process):
        """The command lines of a process and its parents, nearest first."""
        lines = [process.args]
        for _ in range(5):
            process = self.process(process.ppid) if process.ppid > 1 else None
            if process is None:
                break
            lines.append(process.args)
        return lines

    def ours(self, kind, pid):
        """The process if it is provably our `web` UI or `speaches`, else None."""
        process = self.process(pid)
        if process is None:
            return None
        if kind == "speaches":
            command, folder = "speaches.main:create_app" in process.args, self.speaches
        else:
            folder = self.frontend
            command = bool(_NEXT_START.search(process.args))
            if process.args.startswith("next-server"):
                # Next renames its process, for `next dev` too: the recorded
                # identity or the parent's command line tells them apart.
                lineage = self._lineage(process)
                command = self._recorded(kind) == (pid, process.started) or any(
                    _NEXT_START.search(line) for line in lineage
                )
                command = command and not any(_NEXT_DEV.search(line) for line in lineage)
        if not command or not same_folder(self.folder_of(pid) or "", folder):
            return None
        return process

    def _recorded(self, kind):
        record = self.state["processes"].get(kind)
        if not isinstance(record, dict) or not isinstance(record.get("pid"), int):
            return None
        return record["pid"], record.get("started")

    def record(self, kind, process):
        self.state["processes"][kind] = {"pid": process.pid, "started": process.started}
        self._save_state()

    def _record_new(self, kind, pid):
        """Record a process this command just spawned (None: it did not start)."""
        try:
            process = self.process(pid) if pid else None
            if process is not None:
                self.record(kind, process)
            return process
        except BaseException:
            # Unrecorded, it could not be proved ours later: do not leave it.
            self.host.signal(pid, signal.SIGTERM)
            raise

    def on_port(self, kind, port):
        """(our process or None, is somebody else there?, loopback only?)"""
        listeners = self.listeners(port)
        ours, foreign, loopback = None, False, True
        for pid, addresses in listeners.items():
            process = self.ours(kind, pid)
            if process is None:
                foreign = True
            else:
                ours = process
                loopback = addresses <= {f"{LOOPBACK}:{port}"}
        # lsof shows another user's process to root only.
        if not listeners and self.host.port_answers(port):
            foreign = True
        return ours, foreign, loopback

    @staticmethod
    def _free_the_port(port):
        return (
            "O programı kapat, sonra yine `make friday` yaz. "
            f"Hangisi olduğunu `lsof -i :{port}` gösterir."
        )

    def stop_process(self, kind, process):
        """End a process that `ours` just proved. Proves it again before each signal."""
        for number, grace in ((signal.SIGTERM, 15), (signal.SIGKILL, 5)):
            current = self.ours(kind, process.pid)
            if current is None or current.started != process.started:
                return True
            self.host.signal(process.pid, number)

            def gone():
                now = self.process(process.pid)
                return now is None or now.started != process.started

            if self.wait(gone, grace, every=0.5):
                return True
        return False

    # --- 1. the machine

    def docker_ready(self):
        result = self.ask("docker", "version", "--format", "{{.Server.Version}}", timeout=15)
        return result.code == 0

    def docker_open(self):
        """Is the Docker (or OrbStack) app itself running, whatever it answers?"""
        # `comm` is the program's own path, spaces and all, without arguments: a
        # shell or a tool that only mentions Docker does not count.
        listed = self.ask("ps", "-axww", "-o", "comm=")
        programs = [line.strip() for line in listed.out.decode("utf-8", "replace").splitlines()]
        # Without a list of programs nobody can say that it is off.
        return not programs or any(program.endswith(DOCKER_PROGRAMS) for program in programs)

    def docker_app(self):
        for name in ("Docker", "OrbStack"):
            for folder in self.applications:
                if (folder / f"{name}.app").is_dir():
                    return folder / f"{name}.app"
        return None

    def machine_step(self):
        self.say("1/5 Bilgisayar kontrol ediliyor")
        free = self.host.free_disk(self.repo)
        if free < DISK_STOP:
            raise Stop(
                NO_DISK,
                f"Diskte {free / GB:.1f} GB boş yer var; en az {DISK_STOP // GB} GB gerekli.",
                "Diskte yer aç, sonra yine `make friday` yaz.",
            )
        if free < DISK_WARN:
            self.notice(f"Diskte {free / GB:.0f} GB boş yer kaldı.", "Diskte biraz yer aç.")
        pressure = self.ask("sysctl", "-n", "kern.memorystatus_vm_pressure_level")
        if pressure.code == 0 and pressure.out.strip() in (b"2", b"4"):
            # Never the next step: on 8 GB it is nearly always so, and it would
            # hide what really keeps Friday from working.
            self.notice(
                "Bilgisayarın belleği dolmak üzere; Friday yavaş açılabilir. "
                "Kullanmadığın programları kapatmak iyi gelir."
            )
        self.docker_step()

    def docker_step(self):
        """Docker answers, opened if need be."""
        if self.docker_ready():
            return
        app = self.docker_app()
        if app is None or not self.host.which("docker"):
            raise Stop(
                NO_DOCKER,
                "Docker bulunamadı. Friday onsuz çalışamaz.",
                f"Docker Desktop'ı kur ve bir kez aç, sonra yine `{self.command}` yaz.",
            )
        self.say("  Docker açılıyor, bir iki dakika sürebilir")
        self.do("open", "-g", app)
        if not self.wait(self.docker_ready, 180, every=3):
            raise Stop(
                NO_DOCKER,
                "Docker üç dakika içinde hazır olmadı.",
                f"Docker penceresine bak; hazır olunca yine `{self.command}` yaz.",
            )

    # --- 2. the containers

    def secrets_step(self):
        """The env file with every generated secret; nothing in it is replaced."""
        # Only with Docker up: gen-secrets.sh asks it whether an old database
        # exists before it chooses a password for a new one.
        if self.do("sh", self.docker_dir / "gen-secrets.sh", self.docker_dir / ".env").code:
            raise self._containers_failed("Ayar dosyası hazırlanamadı.")

    def containers(self):
        """The project's containers. Labels and state only, never an environment."""
        label = '{{index .Config.Labels "com.docker.compose.%s"}}'
        template = "\t".join(
            (
                # Not .Id: docker then renders from the raw JSON, where a container
                # without a healthcheck has no .State.Health and drops out.
                "{{.Name}}",
                label % "service",
                "{{.State.Status}}",
                "{{if .State.Health}}{{.State.Health.Status}}{{end}}",
                "{{.State.StartedAt}}",
                label % "project.working_dir",
                label % "project.config_files",
            )
        )
        for _ in range(3):
            listed = self.ask(
                *("docker", "ps", "-aq"),
                *("--filter", f"label=com.docker.compose.project={PROJECT}"),
                *("--filter", "label=com.docker.compose.oneoff=False"),
            )
            ids = listed.out.decode().split()
            if listed.code == 0 and not ids:
                return []
            if listed.code == 0:
                command = ("docker", "inspect", "--type", "container", "--format", template)
                shown = self.ask(*command, *ids)
                lines = shown.out.decode("utf-8", "replace").splitlines()
                rows = [line.split("\t") for line in lines]
                if shown.code == 0 and all(len(row) == len(Container._fields) for row in rows):
                    return [Container(*row) for row in rows]
            self.host.sleep(1)  # a container went away in between, or Docker is busy
        # An empty answer would read as "nothing runs here": say so instead.
        raise Stop(
            NO_DOCKER,
            "Docker yanıt vermiyor.",
            "Docker'ı kapatıp aç, sonra komutu yine yaz.",
        )

    def use_files_of(self, containers):
        """Keep the mode Friday runs in: the compose files `web` was made with."""
        web = next((row for row in containers if row.service == WEB), None)
        names = [Path(name) for name in web.files.split(",") if name] if web else []
        if not names:
            return
        for path in names:
            if not path.is_file() or not same_folder(path.parent, self.docker_dir):
                raise Stop(
                    OTHER_INSTALL,
                    "Friday'in çalışan düzeni bu klasördeki dosyalarla kurulmamış; dokunmadım.",
                    "`make friday-stop`, sonra `make friday` yaz; ardından bu komutu yinele.",
                )
        self.compose_files = names

    def running(self):
        """service -> its running container."""
        return {row.service: row for row in self.containers() if row.status == "running"}

    def refuse_other_install(self, containers, check_files=True):
        """Never take over a stack that belongs to another folder or another mode."""
        for row in containers:
            other = Path(row.workdir) if row.workdir else self.docker_dir
            if not same_folder(other, self.docker_dir) and (other / "compose.yml").is_file():
                raise Stop(
                    OTHER_INSTALL,
                    "Bu bilgisayardaki Friday başka bir klasörden kurulmuş; ona dokunmadım.",
                    f"Komutu o klasörde çalıştır: {other.parent.parent}",
                )
            extra = {Path(name).name for name in row.files.split(",") if name} - set(COMPOSE_FILES)
            if check_files and row.status == "running" and extra:
                raise Stop(
                    OTHER_INSTALL,
                    f"Friday şu an başka bir düzenle çalışıyor ({', '.join(sorted(extra))}).",
                    "Bu düzene geçmek istiyorsan önce `make friday-stop`, sonra `make friday` yaz.",
                )

    def commit(self):
        result = self.ask("git", "-C", self.repo, "rev-parse", "HEAD")
        return result.out.decode().strip() if result.code == 0 else None

    def containers_step(self):
        self.say("2/5 Friday'in çekirdeği başlatılıyor")
        self.refuse_other_install(self.containers())
        self.secrets_step()
        proxy = self.do("bash", self.docker_dir / "gen-local-tls.sh").code == 0

        commit = self.commit()
        changed = commit is None or commit != self.state.get("commit")
        image = digest(self.repo, IMAGE_INPUTS)
        if image != self.state.get("image"):
            self.say("  Friday'in altyapısı değişmiş, yeniden hazırlanıyor (birkaç dakika)")
            if self.compose("build", WEB, *BACKGROUND, timeout=3600).code:
                raise self._containers_failed("Friday'in altyapısı hazırlanamadı.")
            self.stamp("image", image)

        before = self.running()
        if changed and WEB in before:
            self.say("  Yeni sürüm bulundu: önce ana sunucu, sonra yardımcıları yenileniyor")
        if self.compose("up", "-d", WEB).code:
            raise self._containers_failed("Ana sunucu başlatılamadı.")
        if changed and self._still_old(WEB, before):
            if self.compose("restart", WEB).code:
                raise self._containers_failed("Ana sunucu yeniden başlatılamadı.")
        self.require_web()

        if self.compose("up", "-d", *BACKGROUND).code:
            raise self._containers_failed("Yardımcı servisler başlatılamadı.")
        old = [name for name in BACKGROUND if changed and self._still_old(name, before)]
        if old and self.compose("restart", *old).code:
            raise self._containers_failed("Yardımcı servisler yeniden başlatılamadı.")
        if not self.wait(self._background_ready, 240):
            raise self._containers_failed("Yardımcı servisler zamanında hazır olmadı.")
        if commit is not None:
            self.stamp("commit", commit)

        # The node's proxy (and any optional profile the owner switched on).
        if not proxy or self.compose("up", "-d").code:
            self.notice(
                "Yan servislerden biri açılmadı; FridayNode bağlanamayabilir.",
                f"Ayrıntı için şu dosyaya bak: {self.log_file}",
            )

    def require_web(self):
        if not self._web_healthy():
            raise Stop(
                WEB_UNHEALTHY,
                "Ana sunucu sağlıklı açılmadı. Yardımcı servislere dokunmadım.",
                f"`make logs` yazıp son satırlara bak; düzelince yine `{self.command}` yaz.",
            )

    def _containers_failed(self, message):
        return Stop(
            CONTAINERS_FAILED,
            message,
            f"Ayrıntı şu dosyanın sonunda: {self.log_file}. Sonra yine `{self.command}` yaz.",
        )

    def _still_old(self, service, before):
        """Did this service run before, and has it not been started since?"""
        now = self.running().get(service)
        old = before.get(service)
        return bool(old and now and (old.name, old.started) == (now.name, now.started))

    def _web_healthy(self):
        ended = []

        def check():
            row = next((row for row in self.containers() if row.service == WEB), None)
            if row is None or row.status in ("exited", "dead"):
                ended.append(True)
                return True
            return (
                row.status == "running"
                and row.health == "healthy"
                and self.host.http_status(API_PORT, "/healthz") == 200
            )

        return self.wait(check, 300) and not ended

    def _background_ready(self):
        running = self.running()
        return all(
            name in running and (name not in WITH_HEALTHCHECK or running[name].health == "healthy")
            for name in BACKGROUND
        )

    # --- 3. the web UI

    def ui_sources(self):
        names = []
        for folder, folders, files in os.walk(self.frontend):
            if Path(folder) == self.frontend:
                folders[:] = [
                    name
                    for name in folders
                    if name not in UI_IGNORED_DIRS and not name.startswith(".")
                ]
            for name in files:
                if name not in UI_IGNORED_FILES and not name.endswith(UI_IGNORED_SUFFIXES):
                    names.append((Path(folder) / name).relative_to(self.frontend).as_posix())
        return digest(self.frontend, sorted(names))

    def build_id(self):
        try:
            return (self.next / "BUILD_ID").read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def ui_work(self):
        """(install?, build?, the stamps a finished build gets)"""
        done = self.state["ui"]
        lock = digest(self.frontend, ["package-lock.json"])
        sources = self.ui_sources()
        next_bin = self.frontend / "node_modules/next/dist/bin/next"
        install = done.get("lock") != lock or not next_bin.is_file()
        build = (
            install
            or done.get("sources") != sources
            or self.build_id() is None
            or done.get("build_id") != self.build_id()
        )
        return install, build, {"lock": lock, "sources": sources}

    def _ui_serves_this_build(self, process):
        started = calendar.timegm(time.strptime(process.started, "%a %b %d %H:%M:%S %Y"))
        return started >= int((self.next / "BUILD_ID").stat().st_mtime)

    def _targets(self):
        return (("node_modules", self.frontend / "node_modules"), ("next", self.next))

    # The set-aside folder says by itself what to undo, whatever moment a power
    # cut picks: `<name>` is the old one, moved here in one rename;
    # `<name>.absent` means that there was no old one. With neither, the
    # original is still (or again) in its place and is left alone.

    def set_aside(self, install):
        """Move what the build replaces out of its way; keep `.next/cache`."""
        self._remove(self.discard)
        self.aside.mkdir()
        for name, target in self._targets():
            if name == "node_modules" and not install:
                continue
            if target.is_dir():
                target.rename(self.aside / name)
            else:
                (self.aside / f"{name}.absent").touch()
        cache = self.aside / "next/cache"
        if cache.is_dir():
            self.next.mkdir()
            cache.rename(self.next / "cache")

    def put_back(self):
        """Undo `set_aside`, also one (or a `put_back`) that was cut short."""
        for name, target in self._targets():
            kept, absent = self.aside / name, self.aside / f"{name}.absent"
            if kept.is_dir():
                cache = self.next / "cache"
                if name == "next" and cache.is_dir() and not (kept / "cache").exists():
                    cache.rename(kept / "cache")
                self._remove(target)
                kept.rename(target)
            elif absent.exists():
                # Leave no half-made result; a warm cache may stay.
                for child in list(target.iterdir()) if target.is_dir() else []:
                    if name != "next" or child.name != "cache":
                        self._remove(child)
                absent.unlink()
        self._remove(self.aside)

    @staticmethod
    def _remove(path):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()

    def build_ui(self, install, stamps):
        """True when the new build is in place; otherwise the old one is back."""
        try:
            self.set_aside(install)
            built = True
            if install:
                self.say("  Arayüzün parçaları indiriliyor (birkaç dakika)")
                command = ("npm", "ci", "--no-audit", "--no-fund")
                built = self.do(*command, cwd=self.frontend, timeout=1800).code == 0
            if built:
                self.say("  Arayüz derleniyor (birkaç dakika, bilgisayar yavaşlayabilir)")
                command = ("npm", "run", "build")
                built = self.do(*command, cwd=self.frontend, timeout=3600).code == 0
            built = built and self.build_id() is not None
            if built:
                # The old build leaves in one rename, and only then is the new one
                # stamped: a crash in between costs a rebuild, never a wrong stamp.
                self.aside.rename(self.discard)
        except BaseException:
            self.put_back()
            raise
        if not built:
            self.put_back()
            return False
        self.stamp("ui", {**stamps, "build_id": self.build_id()})
        shutil.rmtree(self.discard, ignore_errors=True)
        return True

    def spawn_ui(self):
        self._mkdir(self.logs)
        pid = self.host.spawn(
            [
                *(self.host.which("node"), "node_modules/next/dist/bin/next", "start"),
                *("-H", LOOPBACK, "--port", str(UI_PORT)),
            ],
            cwd=self.frontend,
            log=self.logs / "frontend.log",
        )
        return self._record_new("web", pid)

    def ui_ready_to_change(self):
        """(our running UI or None, is it on the loopback only?), or Stop."""
        if not self.host.which("node") or not self.host.which("npm"):
            raise Stop(
                UI_FAILED,
                "Node.js bulunamadı; arayüz onsuz açılmaz.",
                "Node.js 24 kur (nodejs.org), sonra yine `make friday` yaz.",
            )
        if not (self.frontend / ".env.local").is_file():
            raise Stop(
                UI_FAILED,
                "Arayüzün ayar dosyası yok (frontend/.env.local).",
                "`cp frontend/.env.example frontend/.env.local` yaz, sonra yine `make friday` yaz.",
            )
        ours, foreign, loopback = self.on_port("web", UI_PORT)
        if foreign:
            raise Stop(
                PORT_TAKEN,
                f"{UI_PORT} numaralı kapıyı başka bir program kullanıyor; onu kapatmadım.",
                self._free_the_port(UI_PORT),
            )
        return ours, loopback

    def other_next(self, ours):
        """Another Next.js program working in this very folder (say `next dev` on
        another port), or None. A build would move its files away under it."""
        family = set()
        process = ours
        while process is not None and process.pid not in family:
            family.add(process.pid)
            process = self.process(process.ppid) if process.ppid > 1 else None
        for pid, args in self.programs():
            if pid in family or not (
                args.startswith("next-server")
                or any(kind.search(args) for kind in (_NEXT_START, _NEXT_DEV, _NEXT_BUILD))
            ):
                continue
            if same_folder(self.folder_of(pid) or "", self.frontend):
                return pid
        return None

    def _refuse_to_build(self, other):
        if other is not None:
            raise Stop(
                UI_FAILED,
                f"Arayüz klasöründe başka bir Next.js programı çalışıyor (numarası {other}); "
                "onu bozmamak için arayüzü derlemedim.",
                "O programı (örneğin `next dev`) kapat, sonra yine `make friday` yaz.",
            )

    def ui_step(self):
        self.say("3/5 Arayüz hazırlanıyor")
        ours, loopback = self.ui_ready_to_change()
        others = self.other_next(ours)
        # What a finished build could not throw away any more.
        shutil.rmtree(self.discard, ignore_errors=True)
        if self.aside.exists():
            # An earlier run died during a build.
            self._refuse_to_build(others)
            self._stop_ui(ours)
            ours = None
            self.put_back()

        install, build, stamps = self.ui_work()
        if build:
            self._refuse_to_build(others)
            self._stop_ui(ours)
            ours = None
            try:
                built = self.build_ui(install, stamps)
            except BaseException:
                # Never serve a folder that still waits to be put back.
                if self.build_id() and not self.aside.exists():
                    self.spawn_ui()
                raise
            if not built:
                if not self.build_id():
                    raise Stop(
                        UI_FAILED,
                        "Arayüz derlenemedi ve geri dönülecek eski bir sürüm yok.",
                        f"Ayrıntı şu dosyanın sonunda: {self.log_file}",
                    )
                self.exit_code = UI_FAILED
                self.notice(
                    "Yeni arayüz derlenemedi; önceki sürüm geri açıldı.",
                    f"Ayrıntı şu dosyanın sonunda: {self.log_file}. Sonra yine `make friday` yaz.",
                    importance=CORE,
                )
        elif ours and not (loopback and self._ui_serves_this_build(ours)):
            self._stop_ui(ours)
            ours = None

        if ours is None:
            ours = self.spawn_ui()
        else:
            self.record("web", ours)
        if ours is None or not self._answers("web", ours, UI_PORT, "/", 90):
            raise Stop(
                UI_FAILED,
                "Arayüz açılmadı.",
                f"Ayrıntı şu dosyanın sonunda: {self.logs / 'frontend.log'}",
            )

    def _stop_ui(self, process):
        if process is not None and not self.stop_process("web", process):
            raise Stop(
                UI_FAILED,
                "Eski arayüz kapanmadı.",
                "Bilgisayarı yeniden başlat, sonra yine `make friday` yaz.",
            )

    def _answers(self, kind, process, port, path, seconds):
        """Wait until our own process (not somebody else's) answers on `port`."""

        def check():
            now = self.process(process.pid)
            if now is None or now.started != process.started:
                return True
            status = self.host.http_status(port, path)
            return status is not None and status < 500

        return self.wait(check, seconds, every=1) and self.on_port(kind, port)[0] is not None

    # --- 4. the voice

    def voice_state(self):
        """'off', 'missing', 'unset' or 'on'."""
        env = self.docker_env()
        if self.switched_off("FRIDAY_START_VOICE"):
            return "off"
        if not (self.speaches / ".venv/bin/uvicorn").is_file():
            return "missing"
        return "on" if env.get("VOICE_API_KEY") else "unset"

    def switched_off(self, name):
        """Did the owner tell `make friday` to leave this part alone?"""
        return (self.docker_env().get(name) or "true").strip().lower() in OFF_VALUES

    def docker_env(self):
        """What Compose works with: the env file, and the environment over it."""
        return {**read_env(self.docker_dir / ".env", self.host.env), **self.host.env}

    def voice_step(self):
        self.say("4/5 Ses")
        state = self.voice_state()
        if state != "on":
            reason = {
                "off": "Ses sunucusu ayarlarda kapalı; başlatılmadı.",
                "missing": "Ses sunucusu kurulu değil; atlandı.",
                "unset": "Ses sunucusu ayarlanmamış; atlandı.",
            }[state]
            self.say(f"  {reason}")
            return
        ours, foreign, loopback = self.on_port("speaches", SPEECH_PORT)
        if foreign:
            self.notice(
                f"{SPEECH_PORT} numaralı kapıyı başka bir program kullanıyor; onu kapatmadım, "
                "ses başlamadı.",
                self._free_the_port(SPEECH_PORT),
            )
            return
        if ours and not loopback:
            self.stop_process("speaches", ours)
            ours = None
        if ours is None:
            ours = self._spawn_speaches()
        else:
            self.record("speaches", ours)
        if ours is None or not self._answers("speaches", ours, SPEECH_PORT, "/health", 90):
            self.notice(
                "Ses sunucusu açılmadı; Friday yazıyla çalışır.",
                f"Ayrıntı şu dosyanın sonunda: {self.logs / 'speaches.log'}",
            )

    def _spawn_speaches(self):
        """docs/runbooks/voice-setup.md section 1, as a kept process."""
        self._mkdir(self.logs)
        pid = self.host.spawn(
            [
                *(self.speaches / ".venv/bin/uvicorn", "--factory"),
                *("--host", LOOPBACK, "--port", str(SPEECH_PORT)),
                "speaches.main:create_app",
            ],
            cwd=self.speaches,
            log=self.logs / "speaches.log",
            # In the environment, never on the command line, where `ps` shows it.
            env={
                "API_KEY": self.docker_env()["VOICE_API_KEY"],
                "ENABLE_UI": "false",
                "UNSTABLE_ORT_OPTS__EXCLUDE_PROVIDERS": json.dumps(
                    ["TensorrtExecutionProvider", "CoreMLExecutionProvider"]
                ),
            },
        )
        return self._record_new("speaches", pid)

    # --- 5. the Mac app

    def node_app(self):
        for folder in self.applications:
            if (folder / "FridayNode.app").is_dir():
                return folder / "FridayNode.app"
        return None

    def signing_expiry(self, app):
        """When the app's profile ends. Nothing else of it is kept or shown."""
        profile = app / "Contents/embedded.provisionprofile"
        if not profile.is_file():
            return None
        shown = self.ask("security", "cms", "-D", "-i", profile)
        try:
            expiry = plistlib.loads(shown.out)["ExpirationDate"]
        except Exception:  # plistlib raises several types on a broken file
            return None
        return expiry.replace(tzinfo=timezone.utc) if isinstance(expiry, datetime) else None

    def node_pid(self, app):
        """The pid of this very app, found by the path of its program."""
        program = str(app / "Contents/MacOS/FridayNode")
        for pid, args in self.programs():
            if args == program or args.startswith(program + " "):
                return pid
        return None

    def app_step(self):
        self.say("5/5 FridayNode")
        if self.switched_off("FRIDAY_START_MAC_APP"):
            self.say("  FridayNode ayarlarda kapalı; açılmadı.")
            return
        app = self.node_app()
        if app is None:
            self.say("  FridayNode kurulu değil; atlandı.")
            return
        expiry = self.signing_expiry(app)
        day = expiry.astimezone().strftime("%d.%m.%Y") if expiry else None
        expired = expiry is not None and expiry <= self.host.today()
        failed = self.node_pid(app) is None and self.do("open", "-g", app).code != 0
        if expired:
            ended = f"imzasının süresi {day} günü doldu"
            self.notice(
                f"FridayNode açılmadı: {ended}."
                if failed
                else f"FridayNode'un {ended}; bir sonraki açılışta açılmayabilir.",
                'FridayNode\'u yeniden kur (docs/runbooks/friday-start.md, "FridayNode").',
            )
            return
        if day:
            self.say(f"  FridayNode'un imzası {day} gününe kadar geçerli.")
        else:
            self.say("  FridayNode'un imza süresi okunamadı.")
        if failed:
            self.notice("FridayNode açılmadı.", "FridayNode'u Uygulamalar klasöründen aç.")

    # --- the first browser

    def manage(self, *args):
        """The command line of a `manage.py` command inside `web`."""
        return self.compose_command("exec", "-T", WEB, "uv", "run", "python", "manage.py", *args)

    def pairing_status(self):
        """What `manage.py pairing_status` says (a count and yes/no, no names),
        or None when it gives no usable answer."""
        result = self.ask(*self.manage("pairing_status"), timeout=60)
        try:
            status = json.loads(result.out.decode("utf-8", "replace").splitlines()[-1])
        except (ValueError, IndexError):
            status = None
        if (
            result.code == 0
            and isinstance(status, dict)
            and type(status.get("browsers")) is int
            and type(status.get("owner")) is bool
            and type(status.get("local_pin")) is bool
        ):
            return status
        self.log(f"pairing_status: no answer, exit {result.code}")
        return None

    def ui_answers(self):
        """Does Friday's own web UI answer on its port?"""
        # The daily and home stacks serve it from a container instead.
        host_process = {path.name for path in self.compose_files} <= set(COMPOSE_FILES)
        if host_process and self.on_port("web", UI_PORT)[0] is None:
            return False
        status = self.host.http_status(UI_PORT, "/")
        return status is not None and status < 500

    def browser_step(self):
        """Say it when nobody can get past /enroll yet. No code is made here:
        one that nobody asked for would only run out, or be seen by others."""
        status = self.pairing_status()
        if status is None:
            self.notice(
                "Eşleşmiş bir tarayıcı olup olmadığına bakamadım. "
                "Sayfa kod isterse `make friday-pair` yaz."
            )
        elif not status["owner"]:
            # `make friday-pair` could make no code without an owner.
            self.notice(
                "Friday'in sahibi henüz tanımlı değil; o olmadan hiçbir tarayıcı eşleşemez. "
                'Bir kullanıcı zaten varsa docs/runbooks/friday-start.md içindeki "No owner yet" '
                "bölümüne bak (`set_owner`).",
                f"sahip hesabını kendi e-posta adresinle oluştur: `{OWNER_COMMAND}`",
                importance=BROWSER,
            )
        elif status["browsers"] == 0:
            self.notice(
                "Eşleşmiş bir tarayıcı yok; açılan sayfa senden bir kod isteyecek.",
                "tarayıcını eşleştirmek için `make friday-pair` yaz.",
                importance=BROWSER,
            )

    # --- the brain

    def has_brain_key(self):
        """Is a key stored at all? Nothing else about it is looked at."""
        return bool(brain_key(self.docker_env()))

    # --- start

    def start(self):
        self.machine_step()
        self.containers_step()
        self.ui_step()
        self.voice_step()
        self.app_step()
        self.browser_step()
        if not self.has_brain_key():
            self.notice(
                "Beyin bağlı değil; Friday açılır ama sorularını yanıtlayamaz.",
                "beyni bağlamak için `make friday-brain` yaz.",
                importance=BRAIN,
            )
        self.do("open", UI_URL)
        self.say("")
        if self.exit_code == OK:
            self.say(f"Friday hazır: {UI_URL}")
        else:
            self.say(f"Friday açık ama güncellenemedi: {UI_URL}")
        self.say(f"Sıradaki adım: {self.next_step('açılan sayfadan devam et.')}")
        return self.exit_code

    def plan(self):
        """`--dry-run`: what `start` would do. Reads only."""
        self.say("Deneme: hiçbir şey değiştirilmiyor. `make friday` şunları yapardı:")
        try:
            if self.docker_ready():
                self._plan_containers()
            else:
                self.say("- Docker'ı açar ve bekler; sonra çekirdeği başlatır")
            self._plan_ui()
        except Stop as stop:
            self.say(f"- Burada durur: {stop.message}")
            return OK
        state = self.voice_state()
        ours, foreign, _ = self.on_port("speaches", SPEECH_PORT)
        if state != "on":
            self.say("- Ses sunucusunu başlatmaz (kapalı, kurulu değil ya da ayarlanmamış)")
        elif foreign:
            self.say(f"- Ses başlamaz: {SPEECH_PORT} numaralı kapıda başka bir program var")
        else:
            self.say(f"- Ses sunucusu: {'çalışıyor, dokunmaz' if ours else 'başlatır'}")
        app = self.node_app()
        if self.switched_off("FRIDAY_START_MAC_APP"):
            self.say("- FridayNode'u açmaz (ayarlarda kapalı)")
        elif app is None:
            self.say("- FridayNode kurulu değil")
        else:
            expiry = self.signing_expiry(app)
            expired = expiry is not None and expiry <= self.host.today()
            state = "çalışıyor, dokunmaz" if self.node_pid(app) else "açar"
            self.say(f"- FridayNode: {state}{' (imzasının süresi dolmuş)' if expired else ''}")
        if not self.has_brain_key():
            self.say("- Beyin bağlı değil: `make friday-brain` gerekli")
        self.say(f"- {UI_URL} sayfasını açar")
        return OK

    def _plan_containers(self):
        rows = self.containers()
        self.refuse_other_install(rows)
        if digest(self.repo, IMAGE_INPUTS) != self.state.get("image"):
            self.say("- Altyapıyı yeniden hazırlar (docker compose build)")
        running = {row.service for row in rows if row.status == "running"}
        commit = self.commit()
        if commit is None or commit != self.state.get("commit"):
            verb = "yeniden başlatır" if WEB in running else "başlatır"
            self.say(f"- Önce {WEB} servisini {verb} ve sağlıklı olmasını bekler")
            self.say(f"- Sonra yardımcıları {verb}: {', '.join(BACKGROUND)}")
        else:
            missing = [name for name in (WEB, *BACKGROUND) if name not in running]
            text = ", ".join(missing) + " başlatılır" if missing else "hepsi güncel, dokunmaz"
            self.say(f"- Çekirdek: {text}")

    def _plan_ui(self):
        ours, loopback = self.ui_ready_to_change()
        others = self.other_next(ours)
        if self.aside.exists():
            self._refuse_to_build(others)
            self.say("- Yarım kalmış derlemeden önceki arayüzü geri koyar")
        install, build, _ = self.ui_work()
        if build:
            self._refuse_to_build(others)
        if ours and (build or not (loopback and self._ui_serves_this_build(ours))):
            self.say("- Eski arayüzü kapatır")
            ours = None
        if install:
            self.say("- Arayüzün parçalarını yeniden kurar (npm ci)")
        if build:
            self.say("- Arayüzü yeniden derler (next build)")
        self.say(f"- Arayüz: {'güncel ve çalışıyor, dokunmaz' if ours else 'başlatır'}")

    # --- stop

    def stop(self):
        # An app that is just opening gets a moment before it counts as silent.
        docker = self.docker_ready()
        if not docker and self.docker_open():
            self.say("Docker'ın yanıt vermesi bekleniyor (en çok yarım dakika)")
            docker = self.wait(self.docker_ready, 30, every=3)
        if docker:
            self.refuse_other_install(self.containers(), check_files=False)
        self.say("Friday kapatılıyor")
        self._stop_kind("web", UI_PORT, "Arayüz")
        self._stop_kind("speaches", SPEECH_PORT, "Ses sunucusu")
        self._quit_node_app()
        if docker:
            self._stop_containers()
        elif self.docker_open():
            self.exit_code = NO_DOCKER
            self.notice(
                "Docker açık ama yanıt vermiyor; çekirdeğin kapanıp kapanmadığına bakamadım.",
                "Docker'ı kapatıp aç, sonra yine `make friday-stop` yaz.",
            )
        else:
            self.say("  Docker kapalı; çekirdek zaten çalışmıyor.")
        self.say("")
        if self.exit_code == OK:
            self.say("Friday kapandı. Verilerin yerinde duruyor.")
        else:
            self.say("Friday'in bir bölümü kapanmamış olabilir.")
        self.say(f"Sıradaki adım: {self.next_step('yeniden açmak için `make friday` yaz.')}")
        return self.exit_code

    def _stop_kind(self, kind, port, label):
        found = {}
        recorded = self._recorded(kind)
        if recorded:
            process = self.ours(kind, recorded[0])
            # The same pid with another start time is another process.
            if process and process.started == recorded[1]:
                found[process.pid] = process
        listening, foreign, _ = self.on_port(kind, port)
        if listening:
            found[listening.pid] = listening
        stopped = [self.stop_process(kind, process) for process in found.values()]
        if not all(stopped):
            self.exit_code = UNEXPECTED
            self.notice(f"{label} kapanmadı.", "Bilgisayarı yeniden başlat.")
            return
        if self.state["processes"].pop(kind, None) is not None:
            self._save_state()
        self.say(f"  {label}: {'kapatıldı' if stopped else 'zaten kapalı'}.")
        if foreign:
            self.say(f"  {port} numaralı kapıdaki program Friday'in değil; ona dokunmadım.")

    def _quit_node_app(self):
        app = self.node_app()
        pid = self.node_pid(app) if app else None
        if pid is None:
            return
        # An ordinary "quit" to exactly this pid; the app cleans up after itself.
        script = (
            "function run(argv) { ObjC.import('AppKit'); "
            "var app = $.NSRunningApplication"
            ".runningApplicationWithProcessIdentifier(Number(argv[0])); "
            "return app.isNil() ? 'none' : String(app.terminate); }"
        )
        self.do("osascript", "-l", "JavaScript", "-e", script, str(pid), timeout=30)
        if self.wait(lambda: self.node_pid(app) != pid, 15, every=1):
            self.say("  FridayNode: kapatıldı.")
        else:
            self.notice("FridayNode kapanmadı.", "FridayNode'u menü çubuğundaki simgesinden kapat.")

    def _stop_containers(self):
        if not self.running():
            self.say("  Çekirdek: zaten kapalı.")
            return
        self.compose("stop", timeout=300)
        # Containers of a mode or a profile these two files do not name.
        left = [row.name.lstrip("/") for row in self.containers() if row.status == "running"]
        if left:
            self.do("docker", "stop", *left, timeout=300)
        if self.running():
            self.exit_code = CONTAINERS_FAILED
            self.notice("Çekirdek kapanmadı.", f"Ayrıntı şu dosyanın sonunda: {self.log_file}")
        else:
            self.say("  Çekirdek: kapatıldı.")


def _interrupt(number, frame):
    raise KeyboardInterrupt


def finish(friday, action):
    """`action()`, one run at a time, with every ending as a plain message and
    an exit code. A dry run takes no lock and writes no log."""
    lock = None
    try:
        if not friday.dry_run:
            friday.state_file.parent.mkdir(parents=True, exist_ok=True)
            lock = open(friday.state_file.with_name("lock"), "w")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Stop(
                    ALREADY_RUNNING,
                    "Friday'in bir komutu başka bir pencerede zaten çalışıyor.",
                    "Onun bitmesini bekle.",
                ) from None
        return action()
    except Stop as stop:
        friday.say("")
        friday.say(f"Olmadı: {stop.message}")
        friday.say(f"Sıradaki adım: {stop.next_step}")
        return stop.code
    except KeyboardInterrupt:
        friday.say("")
        friday.say("Yarıda kesildi. Hiçbir veri silinmedi.")
        friday.say("Sıradaki adım: kaldığı yerden sürdürmek için aynı komutu yine yaz.")
        return INTERRUPTED
    except Exception as error:
        friday.say("")
        friday.say(f"Olmadı: beklenmeyen bir hata ({type(error).__name__}).")
        if not friday.dry_run:
            friday.log(traceback.format_exc())
            friday.say(f"Sıradaki adım: şu dosyanın sonuna bak: {friday.log_file}")
        return UNEXPECTED
    finally:
        if lock is not None:
            lock.close()


def run_as_program(main):
    """`main()` of a command started from the terminal."""
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    signal.signal(signal.SIGTERM, _interrupt)
    signal.signal(signal.SIGHUP, _interrupt)
    sys.exit(main())


def main(argv=None, host=None, repo=None, home=None, applications=None, write=None):
    parser = argparse.ArgumentParser(prog="friday_start.py")
    parser.add_argument("action", choices=("start", "stop"))
    parser.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    options = parser.parse_args(argv)
    if options.dry_run and options.action == "stop":
        parser.error("--dry-run is for start only")

    friday = Friday(
        repo or Path(__file__).resolve().parents[2],
        home or Path.home(),
        host or Host(),
        applications=applications,
        dry_run=options.dry_run,
        write=write,
    )
    if options.dry_run:
        return finish(friday, friday.plan)
    return finish(friday, friday.start if options.action == "start" else friday.stop)


if __name__ == "__main__":
    run_as_program(main)
