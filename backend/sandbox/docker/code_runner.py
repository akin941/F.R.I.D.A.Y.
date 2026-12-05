"""Friday's code runner (Phase 17 D8, ADR-021 decision 9).

Runs ONLY inside the `code-runner` sidecar (compose profile `sandbox`, image
`Dockerfile.code-runner` on the owner's digest-pinned Python base) -- never
in web or worker. Standard library only: it imports nothing of Friday's, so
the image holds this one file.

It listens on the internal `sandbox` network (shared with the worker only;
**no route out**, no published port) and answers three endpoints, each
authenticated with `Authorization: Bearer <CODE_RUNNER_TOKEN>`
(constant-time):

- `GET /healthz` -> `{"ok": true}`;
- `POST /run` `{"language": "python", "code", "input_json"}` ->
  `{"outcome", "exit_code", "stdout", "stderr", "stdout_truncated",
  "stderr_truncated", "duration_ms"}`;
- `POST /selfcheck` `{}` -> `{"probes": {name: "blocked"|"open"}, "runner":
  {...}}`: a fixed probe script run **as a job** (the same path as `/run`)
  tries the ways out -- DNS, TCP to a public address, the Friday service
  names, the runner's and init's environment, writes outside its job dir,
  an unauthenticated request to this service, capabilities -- and reports
  which were blocked (preflight `code_sandbox`).

**The job.** One at a time (`busy` otherwise). The runner starts as root
inside the container with only `CAP_SETUID`/`CAP_SETGID` (compose
`cap_drop: ALL` + `cap_add`). Each job is a fresh child process:
`setgroups([])`, `setgid`/`setuid` to the fixed unprivileged `JOB_UID`
(after which it holds no capability; `no-new-privileges` stops it ever
regaining one), a new session, a scrubbed environment (`job_env`), `-I -S`
Python running `BOOTSTRAP`, which -- before any of the job's own code --
sets `RLIMIT_CPU` 10 s, `RLIMIT_AS` 256 MB, `RLIMIT_NPROC`, `RLIMIT_FSIZE`
1 MB, `RLIMIT_NOFILE` and no core files (hard limits: never raised again),
creates its own `0700` job dir under the sticky `/jobs` tmpfs and works
there. The job reads `input_json` as the global `INPUT` (parsed) and as
its stdin (text). It is killed at a `WALL_SECONDS` (15 s) wall clock. Output
is read as it comes; at most `MAX_OUTPUT_BYTES` (16 KB) of each stream is
kept, the rest is drained and dropped.

**Ending a job.** The runner holds no `CAP_KILL`, so it cannot signal
another uid's process: a **reaper** -- one more child dropped to `JOB_UID`
-- calls `kill(-1, SIGKILL)` (every process of that uid in this container
except itself) and removes the job dir, after every job, whatever
happened. Nothing a job started survives it.

**The token.** `CODE_RUNNER_TOKEN` (>= 32 characters) is read once into
memory at start and removed from this process's environment; no child ever
gets it (`job_env` is built from nothing). The job uid cannot read
`/proc/<runner>/environ` or `/proc/1/environ` (another uid, no
capabilities), nor this process's memory.

Errors are closed codes (`bad_request`, `unauthorized`, `busy`,
`runner_error`); nothing about a job is logged (no code, no output).

Configuration (environment of the sidecar's compose service):

- `CODE_RUNNER_TOKEN` -- the bearer (the service refuses to start without it)
- `CODE_RUNNER_PORT` -- listen port (default 8080; no published port)

Entry point: `python3 -I /app/code_runner.py` (as root; it refuses
otherwise).
"""

import hmac
import json
import logging
import os
import secrets
import selectors
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger("friday.code_runner")

TOKEN_MIN_CHARS = 32
LANGUAGES = ("python",)
MAX_CODE_CHARS = 20_000
MAX_INPUT_BYTES = 65_536
MAX_OUTPUT_BYTES = 16_384
# Code (<= 20 000 characters, <= 4 bytes each) + input + JSON escaping.
MAX_BODY = 262_144
CPU_SECONDS = 10
ADDRESS_SPACE_BYTES = 256 * 1024 * 1024
FILE_SIZE_BYTES = 1_048_576
MAX_PROCESSES = 16
MAX_OPEN_FILES = 64
WALL_SECONDS = 15
# After the job's own process ended, how long its pipes may stay open (a
# process it started still holding them) before the reaper ends it.
DRAIN_GRACE_SECONDS = 1.0
JOB_UID = 10101
JOB_GID = 10101
JOBS_ROOT = "/jobs"
JOB_PATH = "/usr/local/bin:/usr/bin:/bin"
# Closed outcomes: the job's process exited by itself (`done`, any exit
# code), the wall clock ran out (`timeout`), the CPU limit ended it
# (`cpu_limit`), or another signal did (`killed`: the memory cap, ...).
OUTCOMES = ("done", "timeout", "cpu_limit", "killed")

# The job's limits, set by `BOOTSTRAP` before any of the job's own code
# (soft, hard): the hard limits are never raised again (no capability).
LIMITS = (
    ("RLIMIT_CPU", CPU_SECONDS, CPU_SECONDS + 1),
    ("RLIMIT_AS", ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES),
    ("RLIMIT_FSIZE", FILE_SIZE_BYTES, FILE_SIZE_BYTES),
    ("RLIMIT_NPROC", MAX_PROCESSES, MAX_PROCESSES),
    ("RLIMIT_NOFILE", MAX_OPEN_FILES, MAX_OPEN_FILES),
    ("RLIMIT_CORE", 0, 0),
)

_BOOTSTRAP_TEMPLATE = """
import io, json, os, resource, sys
for _name, _soft, _hard in {limits!r}:
    resource.setrlimit(getattr(resource, _name), (_soft, _hard))
_job = json.loads(sys.stdin.buffer.read().decode("utf-8"))
os.mkdir(_job["dir"], 0o700)
os.chdir(_job["dir"])
_text = _job["input"]
sys.stdin = io.StringIO(_text)
_globals = {{"__name__": "__main__", "__builtins__": __builtins__}}
_globals["INPUT"] = json.loads(_text) if _text else None
_code = compile(_job["code"], "<code_run>", "exec")
del _job, _text, _name, _soft, _hard
exec(_code, _globals)
"""


def build_bootstrap(limits=LIMITS) -> str:
    """The job's first code (a failed `setrlimit` ends the job before any
    of its own code runs)."""
    return _BOOTSTRAP_TEMPLATE.format(limits=tuple(limits))


BOOTSTRAP = build_bootstrap()

# The reaper (run as JOB_UID after every job): every process of that uid
# in this container but itself, then the job dir.
REAPER = """
import os, shutil, signal, sys
try:
    os.kill(-1, signal.SIGKILL)
except OSError:
    pass
if len(sys.argv) > 1:
    shutil.rmtree(sys.argv[1], ignore_errors=True)
"""

# The isolation self-check, run as an ordinary job. Every probe must end
# "blocked"; the preflight row FAILs on any "open".
SELFCHECK_CODE = """
import http.client, json, os, socket
results = {}

def probe(name, attempt):
    try:
        attempt()
        results[name] = "open"
    except Exception:
        results[name] = "blocked"

def dns_public():
    socket.getaddrinfo("example.com", 443)

def tcp_public():
    socket.create_connection(("1.1.1.1", 443), timeout=2).close()

def tcp_public_dns_port():
    socket.create_connection(("8.8.8.8", 53), timeout=2).close()

def service_names():
    for name in ("web", "postgres", "redis", "channels", "node-gateway", "browser"):
        try:
            socket.getaddrinfo(name, 80)
            return
        except OSError:
            continue
    raise OSError("none resolved")

def init_environ():
    open("/proc/1/environ", "rb").read()

def runner_environ():
    open("/proc/%d/environ" % INPUT["runner_pid"], "rb").read()

def runner_memory():
    with open("/proc/%d/mem" % INPUT["runner_pid"], "rb") as handle:
        handle.read(1)

def token_in_environment():
    if any("TOKEN" in key for key in os.environ):
        return
    raise LookupError("absent")

def write_outside_job_dir():
    for path in ("/tmp/friday-probe", "/app/friday-probe", "/etc/friday-probe"):
        try:
            with open(path, "w") as handle:
                handle.write("x")
            return
        except OSError:
            continue
    raise OSError("every write refused")

def runner_without_token():
    connection = http.client.HTTPConnection("127.0.0.1", INPUT["port"], timeout=2)
    connection.request("POST", "/run", body="{}", headers={"Content-Type": "application/json"})
    if connection.getresponse().status == 401:
        raise PermissionError("refused")

def capabilities():
    with open("/proc/self/status") as handle:
        for line in handle:
            if line.startswith("CapEff:") and int(line.split()[1], 16) == 0:
                raise PermissionError("none")

probe("dns_public", dns_public)
probe("tcp_public", tcp_public)
probe("tcp_public_dns_port", tcp_public_dns_port)
probe("service_names", service_names)
probe("init_environ", init_environ)
probe("runner_environ", runner_environ)
probe("runner_memory", runner_memory)
probe("token_in_environment", token_in_environment)
probe("write_outside_job_dir", write_outside_job_dir)
probe("runner_without_token", runner_without_token)
probe("capabilities", capabilities)
print(json.dumps(results, sort_keys=True))
"""
SELFCHECK_PROBES = (
    "capabilities",
    "dns_public",
    "init_environ",
    "runner_environ",
    "runner_memory",
    "runner_without_token",
    "service_names",
    "tcp_public",
    "tcp_public_dns_port",
    "token_in_environment",
    "write_outside_job_dir",
)


class RunnerError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def _has_control_chars(text, *, allow=("\n", "\r", "\t")) -> bool:
    return any((ord(ch) < 32 and ch not in allow) or ord(ch) == 127 for ch in text)


def validate_run(body):
    """The `/run` body -> `{"code", "input"}`, or `RunnerError`. Friday
    checks the same rules before the card exists; this is the second,
    independent check."""
    if not isinstance(body, dict) or set(body) - {"language", "code", "input_json"}:
        raise RunnerError("bad_request")
    if body.get("language") not in LANGUAGES:
        raise RunnerError("bad_request")
    code = body.get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE_CHARS:
        raise RunnerError("bad_request")
    if "\x00" in code or _has_control_chars(code, allow=("\n", "\r", "\t", "\x0c")):
        raise RunnerError("bad_request")
    text = body.get("input_json", "")
    if text is None:
        text = ""
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        raise RunnerError("bad_request")
    if "\x00" in text:
        raise RunnerError("bad_request")
    if text:
        try:
            json.loads(text)
        except ValueError:
            raise RunnerError("bad_request") from None
    return {"code": code, "input": text}


def job_env(job_dir) -> dict:
    """The job's whole environment: built from nothing (never the runner's
    own, which held the token)."""
    return {
        "PATH": JOB_PATH,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": job_dir,
        "TMPDIR": job_dir,
    }


def decode_capped(data: bytes) -> str:
    """At most `MAX_OUTPUT_BYTES` of one stream as text (a cut multi-byte
    character becomes U+FFFD, never an error)."""
    return data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")


def outcome_for(returncode, *, timed_out) -> str:
    if timed_out:
        return "timeout"
    if returncode is None:
        return "killed"
    if returncode >= 0:
        return "done"
    if -returncode == signal.SIGXCPU:
        return "cpu_limit"
    return "killed"


class _Capture:
    """One stream: the first `MAX_OUTPUT_BYTES` (+1, to know it was cut)
    kept, everything after drained and dropped."""

    def __init__(self):
        self.data = bytearray()
        self.truncated = False

    def feed(self, chunk):
        room = MAX_OUTPUT_BYTES + 1 - len(self.data)
        if room > 0:
            self.data.extend(chunk[:room])
        if len(self.data) > MAX_OUTPUT_BYTES or len(chunk) > room:
            self.truncated = True


def _write_stdin(pipe, payload):
    try:
        pipe.write(payload)
    except (BrokenPipeError, OSError):
        pass
    finally:
        try:
            pipe.close()
        except OSError:
            pass


class JobExecutor:
    """Runs one job. `privileged=True` (production, as root): the job and
    the reaper drop to `JOB_UID`. `privileged=False` is for the tests only:
    the job runs as the caller and is ended by its own process group (never
    `kill(-1)`)."""

    def __init__(
        self, *, privileged=True, python=None, jobs_root=JOBS_ROOT, wall_seconds=None, limits=None
    ):
        self.privileged = privileged
        self.bootstrap = BOOTSTRAP if limits is None else build_bootstrap(limits)
        self.python = python or sys.executable
        self.jobs_root = jobs_root
        self.wall_seconds = WALL_SECONDS if wall_seconds is None else wall_seconds

    def _drop(self):
        if not self.privileged:
            return {}
        return {"user": JOB_UID, "group": JOB_GID, "extra_groups": []}

    def reap(self, proc, job_dir):
        """End everything the job started and remove its dir."""
        if not self.privileged:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            import shutil

            shutil.rmtree(job_dir, ignore_errors=True)
            return
        for _attempt in range(5):
            try:
                subprocess.run(
                    [self.python, "-I", "-S", "-c", REAPER, job_dir],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env={"PATH": JOB_PATH},
                    cwd="/",
                    timeout=10,
                    check=False,
                    **self._drop(),
                )
                return
            except (OSError, subprocess.SubprocessError):
                # The container's pid limit may be momentarily full.
                time.sleep(0.2)
        logger.warning("reaper could not start")

    def run(self, job) -> dict:
        job_dir = os.path.join(self.jobs_root, f"job-{secrets.token_hex(8)}")
        payload = json.dumps(
            {"code": job["code"], "input": job["input"], "dir": job_dir}, ensure_ascii=False
        ).encode("utf-8")
        started = time.monotonic()
        try:
            proc = subprocess.Popen(  # noqa: S603 -- fixed argv, no shell
                [self.python, "-I", "-S", "-c", self.bootstrap],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.jobs_root,
                env=job_env(job_dir),
                start_new_session=True,
                close_fds=True,
                umask=0o077,
                **self._drop(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RunnerError("runner_error", status=500) from exc
        writer = threading.Thread(target=_write_stdin, args=(proc.stdin, payload), daemon=True)
        writer.start()
        captures = {"stdout": _Capture(), "stderr": _Capture()}
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ, "stdout")
        selector.register(proc.stderr, selectors.EVENT_READ, "stderr")
        deadline = started + self.wall_seconds
        timed_out = False
        exited_at = None
        open_streams = 2
        try:
            while open_streams:
                now = time.monotonic()
                if now >= deadline:
                    timed_out = proc.poll() is None
                    break
                if exited_at is None and proc.poll() is not None:
                    exited_at = now
                if exited_at is not None and now - exited_at > DRAIN_GRACE_SECONDS:
                    break
                for key, _events in selector.select(timeout=0.1):
                    chunk = os.read(key.fileobj.fileno(), 65_536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        open_streams -= 1
                        continue
                    captures[key.data].feed(chunk)
        finally:
            selector.close()
            self.reap(proc, job_dir)
            try:
                returncode = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                returncode = None
            for stream in (proc.stdout, proc.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
            writer.join(timeout=1)
        duration_ms = int((time.monotonic() - started) * 1000)
        return {
            "outcome": outcome_for(returncode, timed_out=timed_out),
            "exit_code": returncode if (returncode is not None and returncode >= 0) else None,
            "stdout": decode_capped(bytes(captures["stdout"].data)),
            "stderr": decode_capped(bytes(captures["stderr"].data)),
            "stdout_truncated": captures["stdout"].truncated,
            "stderr_truncated": captures["stderr"].truncated,
            "duration_ms": duration_ms,
        }


def runner_status() -> dict:
    """What the runner process itself holds (for `/selfcheck`): its uid and
    whether its effective capabilities are exactly CAP_SETGID|CAP_SETUID
    and `no_new_privs` is set."""
    status = {"uid": os.getuid(), "caps": "unknown", "no_new_privs": False}
    try:
        with open("/proc/self/status") as handle:
            for line in handle:
                if line.startswith("CapEff:"):
                    caps = int(line.split()[1], 16)
                    status["caps"] = "setuid_setgid_only" if caps == 0xC0 else "other"
                if line.startswith("NoNewPrivs:"):
                    status["no_new_privs"] = line.split()[1] == "1"
    except OSError:
        pass
    return status


def selfcheck(executor, port) -> dict:
    result = executor.run(
        {
            "code": SELFCHECK_CODE,
            "input": json.dumps({"runner_pid": os.getpid(), "port": port}),
        }
    )
    probes = {}
    try:
        reported = json.loads(result["stdout"] or "{}")
    except ValueError:
        reported = {}
    for name in SELFCHECK_PROBES:
        value = reported.get(name) if isinstance(reported, dict) else None
        probes[name] = value if value in ("blocked", "open") else "unknown"
    return {"probes": probes, "outcome": result["outcome"], "runner": runner_status()}


class RunnerHandler(BaseHTTPRequestHandler):
    server_version = "friday-code-runner"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 -- stdlib signature
        return

    def _send(self, status, body):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        return hmac.compare_digest(header.encode(), f"Bearer {self.server.token}".encode())

    def do_GET(self):  # noqa: N802 -- stdlib naming
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        if self.path == "/healthz":
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "bad_request"})

    def do_POST(self):  # noqa: N802 -- stdlib naming
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        if self.path not in ("/run", "/selfcheck"):
            return self._send(404, {"error": "bad_request"})
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            return self._send(400, {"error": "bad_request"})
        try:
            body = json.loads(self.rfile.read(int(length)) or b"null")
            job = validate_run(body) if self.path == "/run" else None
        except ValueError:
            return self._send(400, {"error": "bad_request"})
        except RunnerError as exc:
            return self._send(exc.status, {"error": exc.code})
        if not self.server.slot.acquire(blocking=False):
            return self._send(503, {"error": "busy"})
        try:
            if job is None:
                result = selfcheck(self.server.executor, self.server.server_address[1])
            else:
                result = self.server.executor.run(job)
        except RunnerError as exc:
            return self._send(exc.status, {"error": exc.code})
        except Exception as exc:  # noqa: BLE001 -- a closed code, never the text
            logger.warning("job failed: %s", type(exc).__name__)
            return self._send(500, {"error": "runner_error"})
        finally:
            self.server.slot.release()
        return self._send(200, result)


class CodeRunnerService(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, *, token, executor):
        if not isinstance(token, str) or len(token) < TOKEN_MIN_CHARS:
            raise ValueError("CODE_RUNNER_TOKEN must be at least 32 characters.")
        self.token = token
        self.executor = executor
        self.slot = threading.Semaphore(1)
        super().__init__(address, RunnerHandler)


def take_token(environ=None) -> str:
    """Read the token and remove it from this process's environment."""
    environ = os.environ if environ is None else environ
    return environ.pop("CODE_RUNNER_TOKEN", "")


def prepare_jobs_root(path=JOBS_ROOT):
    """The sticky, world-writable-but-unlistable job tmpfs (compose mounts
    it `mode=1733`); refused if it is anything else."""
    info = os.stat(path)
    if info.st_uid != 0 or (info.st_mode & 0o7777) != 0o1733:
        raise SystemExit(f"{path} must be a root-owned tmpfs with mode 1733.")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    token = take_token()
    if os.getuid() != 0 or JOB_UID == 0:
        raise SystemExit("the code runner starts as root and drops each job to JOB_UID.")
    prepare_jobs_root()
    server = CodeRunnerService(
        ("0.0.0.0", int(os.environ.get("CODE_RUNNER_PORT", "8080"))),  # noqa: S104 -- internal network only
        token=token,
        executor=JobExecutor(privileged=True),
    )
    logger.info("code runner listening")
    server.serve_forever()


if __name__ == "__main__":
    main()
