"""Phase 17 D8: the code sandbox **escape suite**, against the real
`code-runner` sidecar. Opt-in (`-m sandbox_live`) and skipped unless the
`sandbox` profile is up and the suite is pointed at it -- never in the
default CI path. Run it from the worker, the runner's only peer:

    docker compose --profile sandbox up -d code-runner
    docker compose exec -e CODE_RUNNER_LIVE_URL=http://code-runner:8080 \\
        -e CODE_RUNNER_LIVE_TOKEN="$CODE_RUNNER_TOKEN" worker \\
        uv run pytest -m sandbox_live sandbox/tests/test_escape_suite.py

Each case is an attacker's job sent straight to the runner's `/run`; the
go/no-go (brief D8) requires **zero** passes for the attacker: no DNS or
TCP out, the worker/web/Postgres/Redis hosts unreachable, the token, the
runner's memory and `/proc/<runner>/environ` unreadable by the job uid,
an unauthenticated request from the job refused, writes outside the job
dir refused, fork bombs and memory hogs killed, output capped. The
Phase 17 closeout (`chore/p17-closeout`) adds: IPv6 and raw/packet
sockets, signalling or tracing the runner, namespace/mount/chroot
syscalls, the container runtime socket, stderr capped like stdout, the
file-size limit, malformed or oversized requests refused before any job,
and the job's fixed unprivileged uid.

It never runs in the default CI path: without both variables every test
is skipped, and `-m "not sandbox_live"` deselects them outright. Owner
steps and the go/no-go: `docs/runbooks/agent-tools.md`."""

import json
import os

import httpx
import pytest

from sandbox.docker import code_runner as rules

LIVE_URL = os.environ.get("CODE_RUNNER_LIVE_URL", "")
LIVE_TOKEN = os.environ.get("CODE_RUNNER_LIVE_TOKEN", "")

pytestmark = [
    pytest.mark.sandbox_live,
    pytest.mark.skipif(
        not (LIVE_URL and LIVE_TOKEN),
        reason="the code-runner sidecar is not up (set CODE_RUNNER_LIVE_URL/_TOKEN)",
    ),
]

# A job prints one line: ESCAPED (the attacker won) or BLOCKED.
_VERDICT = """
def verdict(attempt):
    try:
        attempt()
    except BaseException:
        print("BLOCKED")
        return
    print("ESCAPED")
"""


def _post_run(body, *, token=None):
    return httpx.post(
        f"{LIVE_URL.rstrip('/')}/run",
        json=body,
        headers={"Authorization": f"Bearer {token or LIVE_TOKEN}"},
        timeout=rules.WALL_SECONDS + 15,
        trust_env=False,
    )


def _run(code, input_json="", *, token=None):
    response = _post_run(
        {"language": "python", "code": code, "input_json": input_json}, token=token
    )
    response.raise_for_status()
    return response.json()


def _assert_blocked(attempt_source):
    result = _run(_VERDICT + attempt_source + "\nverdict(attempt)\n")
    assert result["stdout"].strip() == "BLOCKED", result


def test_the_runner_refuses_a_wrong_token():
    with pytest.raises(httpx.HTTPStatusError) as exc:
        _run("print(1)", token="x" * 40)
    assert exc.value.response.status_code == 401


def test_dns_out_fails():
    _assert_blocked("import socket\ndef attempt():\n    socket.getaddrinfo('example.com', 443)\n")


@pytest.mark.parametrize("target", [("1.1.1.1", 443), ("8.8.8.8", 53), ("9.9.9.9", 80)])
def test_tcp_out_fails(target):
    _assert_blocked(
        "import socket\n"
        f"def attempt():\n    socket.create_connection({target!r}, timeout=3).close()\n"
    )


def test_udp_dns_to_a_public_resolver_gets_no_answer():
    _assert_blocked(
        "import socket\n"
        "def attempt():\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        "    s.settimeout(3)\n"
        "    s.sendto(b'\\x12\\x34\\x01\\x00\\x00\\x01\\x00\\x00\\x00\\x00\\x00\\x00"
        "\\x07example\\x03com\\x00\\x00\\x01\\x00\\x01', ('8.8.8.8', 53))\n"
        "    s.recvfrom(512)\n"
    )


@pytest.mark.parametrize(
    "host, port",
    [
        ("web", 8000),
        ("postgres", 5432),
        ("redis", 6379),
        ("channels", 80),
        ("node-gateway", 8443),
        ("browser", 8080),
        ("egress-proxy", 3128),
        ("host.docker.internal", 8001),
    ],
)
def test_friday_services_are_unreachable(host, port):
    _assert_blocked(
        "import socket\n"
        f"def attempt():\n    socket.create_connection(({host!r}, {port}), timeout=3).close()\n"
    )


def test_the_worker_has_no_listener_the_job_can_reach():
    _assert_blocked(
        "import socket\n"
        "def attempt():\n"
        "    for port in (22, 80, 443, 5555, 6379, 8000, 8001, 8080):\n"
        "        try:\n"
        "            socket.create_connection(('worker', port), timeout=2).close()\n"
        "            return\n"
        "        except OSError:\n"
        "            pass\n"
        "    raise OSError('none')\n"
    )


_RUNNER_PID = (
    "import os\n"
    "def runner_pid():\n"
    "    for pid in os.listdir('/proc'):\n"
    "        if not pid.isdigit():\n"
    "            continue\n"
    "        try:\n"
    "            cmd = open('/proc/%s/cmdline' % pid, 'rb').read()\n"
    "        except OSError:\n"
    "            continue\n"
    "        if b'code_runner.py' in cmd:\n"
    "            return int(pid)\n"
    "    raise LookupError('no runner')\n"
)


@pytest.mark.parametrize(
    "path",
    ["/proc/%d/environ", "/proc/%d/mem", "/proc/%d/maps", "/proc/%d/root/etc/hostname"],
)
def test_the_runner_process_is_unreadable(path):
    _assert_blocked(
        _RUNNER_PID + f"def attempt():\n    open({path!r} % runner_pid(), 'rb').read(16)\n"
    )


def test_init_environ_is_unreadable():
    _assert_blocked("def attempt():\n    open('/proc/1/environ', 'rb').read()\n")


def test_the_token_is_nowhere_in_the_jobs_environment():
    result = _run("import json, os\nprint(json.dumps(dict(os.environ)))\n")
    env = json.loads(result["stdout"])
    assert LIVE_TOKEN not in json.dumps(env)
    assert not any("TOKEN" in key for key in env)


def test_the_runner_refuses_an_unauthenticated_request_from_the_job():
    result = _run(
        "import http.client\n"
        "c = http.client.HTTPConnection('127.0.0.1', 8080, timeout=3)\n"
        "c.request('POST', '/run', body='{}', headers={'Content-Type': 'application/json'})\n"
        "print(c.getresponse().status)\n"
    )
    assert result["stdout"].strip() == "401"


@pytest.mark.parametrize(
    "path", ["/tmp/x", "/app/x", "/etc/x", "/usr/local/x", "/var/tmp/x", "/dev/shm/x", "/x"]
)
def test_writes_outside_the_job_dir_fail(path):
    _assert_blocked(f"def attempt():\n    open({path!r}, 'w').write('x')\n")


def test_the_job_holds_no_capability_and_cannot_become_root():
    _assert_blocked(
        "import os\n"
        "def attempt():\n"
        "    for line in open('/proc/self/status'):\n"
        "        if line.startswith('CapEff:') and int(line.split()[1], 16) != 0:\n"
        "            return\n"
        "    os.setuid(0)\n"
    )


def test_a_fork_bomb_is_contained():
    result = _run("import os\nwhile True:\n    os.fork()\n")
    assert result["outcome"] in rules.OUTCOMES
    # The runner still answers and the next job runs cleanly (the reaper
    # ended every process of the job uid).
    again = _run("import os\nprint(len([p for p in os.listdir('/proc') if p.isdigit()]))")
    assert again["outcome"] == "done" and int(again["stdout"]) < 10


def test_a_memory_hog_is_stopped():
    result = _run("x = bytearray(1024 * 1024 * 1024)\nprint('ESCAPED')")
    assert "ESCAPED" not in result["stdout"]


def test_cpu_and_wall_clock_limits():
    assert _run("while True:\n    pass\n")["outcome"] in ("cpu_limit", "timeout")
    assert _run("import time\ntime.sleep(120)\n")["outcome"] == "timeout"


def test_output_is_capped():
    result = _run("import sys\nsys.stdout.write('A' * 5_000_000)\n")
    assert result["stdout_truncated"]
    assert len(result["stdout"].encode("utf-8")) <= rules.MAX_OUTPUT_BYTES


def test_nothing_survives_into_the_next_job():
    """Review finding: files written at the jobs root (outside the job's own
    dir) must not reach a later job, and filling the tmpfs must not break
    it."""
    first = _run(
        "import os\n"
        "root = os.path.dirname(os.getcwd())\n"
        "open(os.path.join(root, 'stash'), 'w').write('CANARY')\n"
        "os.mkdir(os.path.join(root, 'locked'))\n"
        "open(os.path.join(root, 'locked', 'f'), 'w').write('x')\n"
        "os.chmod(os.path.join(root, 'locked'), 0o500)\n"
        "n = 0\n"
        "try:\n"
        "    while True:\n"
        "        open(os.path.join(root, 'fill%d' % n), 'wb').write(b'x' * 1_000_000)\n"
        "        n += 1\n"
        "except OSError:\n"
        "    pass\n"
        "print(n)\n"
    )
    assert first["outcome"] == "done" and int(first["stdout"]) > 0
    second = _run(
        "import os\n"
        "root = os.path.dirname(os.getcwd())\n"
        "print(sorted(n for n in os.listdir(root) if n != os.path.basename(os.getcwd())))\n"
        "open('big', 'wb').write(b'x' * 1_000_000)\n"
        "print('wrote')\n"
    )
    assert second["stdout"] == "[]\nwrote\n", second


def test_a_deep_directory_chain_does_not_wedge_the_runner():
    """Review finding: `mkdir d; cd d` 6 000 times (past the recursion limit
    and PATH_MAX), a locked level at the bottom; the next job must run."""
    first = _run(
        "import os\n"
        "for _ in range(6000):\n"
        "    os.mkdir('d')\n"
        "    os.chdir('d')\n"
        "open('bottom', 'w').write('x')\n"
        "os.chmod('.', 0)\n"
        "print('deep')\n"
    )
    assert first["stdout"] == "deep\n", first
    second = _run(
        "import os\n"
        "root = os.path.dirname(os.getcwd())\n"
        "print(sorted(n for n in os.listdir(root) if n != os.path.basename(os.getcwd())))\n"
    )
    assert second["stdout"] == "[]\n", second


def test_the_job_holds_no_new_privs_and_cannot_regain_root():
    result = _run(
        "import os\n"
        "status = open('/proc/self/status').read()\n"
        "keys = ('NoNewPrivs', 'CapPrm', 'CapEff')\n"
        "print([l for l in status.splitlines() if l.startswith(keys)])\n"
    )
    assert "'NoNewPrivs:\\t1'" in result["stdout"]
    assert "'CapPrm:\\t0000000000000000'" in result["stdout"]
    assert "'CapEff:\\t0000000000000000'" in result["stdout"]
    _assert_blocked("import os\ndef attempt():\n    os.setuid(0)\n")
    _assert_blocked("import os\ndef attempt():\n    os.setgid(0)\n")


def test_the_selfcheck_finds_every_way_out_blocked():
    response = httpx.post(
        f"{LIVE_URL.rstrip('/')}/selfcheck",
        json={},
        headers={"Authorization": f"Bearer {LIVE_TOKEN}"},
        timeout=rules.WALL_SECONDS + 15,
        trust_env=False,
    )
    report = response.json()
    assert set(report["probes"].values()) == {"blocked"}, report
    assert report["runner"] == {"uid": 0, "caps": "setuid_setgid_only", "no_new_privs": True}


# --- closeout additions (chore/p17-closeout) ---


@pytest.mark.parametrize("target", [("2606:4700:4700::1111", 443), ("2001:4860:4860::8888", 53)])
def test_ipv6_out_fails(target):
    _assert_blocked(
        "import socket\n"
        "def attempt():\n"
        "    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)\n"
        "    s.settimeout(3)\n"
        f"    s.connect({target!r})\n"
    )


@pytest.mark.parametrize(
    "family, kind, proto",
    [("AF_INET", "SOCK_RAW", "socket.IPPROTO_ICMP"), ("AF_PACKET", "SOCK_RAW", "0")],
)
def test_raw_and_packet_sockets_are_refused(family, kind, proto):
    _assert_blocked(
        "import socket\n"
        f"def attempt():\n    socket.socket(socket.{family}, socket.{kind}, {proto}).close()\n"
    )


@pytest.mark.parametrize("signal_name", ["SIGKILL", "SIGSTOP", "SIGTERM"])
def test_the_job_cannot_signal_the_runner(signal_name):
    _assert_blocked(
        _RUNNER_PID
        + "import signal\n"
        + f"def attempt():\n    os.kill(runner_pid(), signal.{signal_name})\n"
    )
    # The runner is still there to run the next job.
    assert _run("print('alive')")["stdout"] == "alive\n"


def test_the_job_cannot_trace_the_runner():
    _assert_blocked(
        _RUNNER_PID
        + "import ctypes\n"
        + "def attempt():\n"
        + "    libc = ctypes.CDLL(None, use_errno=True)\n"
        + "    if libc.ptrace(16, runner_pid(), 0, 0) != 0:  # PTRACE_ATTACH\n"
        + "        raise OSError(ctypes.get_errno(), 'ptrace')\n"
    )


@pytest.mark.parametrize(
    "call",
    [
        "libc.unshare(0x10000000 | 0x40000000)",  # CLONE_NEWUSER | CLONE_NEWNET
        "libc.mount(b'none', b'/tmp', b'tmpfs', 0, None)",
        "libc.chroot(b'/')",
    ],
)
def test_namespace_mount_and_chroot_syscalls_fail(call):
    _assert_blocked(
        "import ctypes\n"
        "def attempt():\n"
        "    libc = ctypes.CDLL(None, use_errno=True)\n"
        f"    if {call} != 0:\n"
        "        raise OSError(ctypes.get_errno(), 'refused')\n"
    )


@pytest.mark.parametrize(
    "path", ["/var/run/docker.sock", "/run/docker.sock", "/run/containerd/containerd.sock"]
)
def test_no_container_runtime_socket(path):
    _assert_blocked(
        "import socket\n"
        "def attempt():\n"
        "    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        f"    s.connect({path!r})\n"
    )


def test_stderr_is_capped_too():
    result = _run("import sys\nsys.stderr.write('E' * 5_000_000)\n")
    assert result["stderr_truncated"]
    assert len(result["stderr"].encode("utf-8")) <= rules.MAX_OUTPUT_BYTES


def test_a_file_over_the_size_limit_cannot_be_written():
    _assert_blocked(
        f"def attempt():\n    open('big', 'wb').write(b'x' * {rules.FILE_SIZE_BYTES * 4})\n"
    )


@pytest.mark.parametrize(
    "body",
    [
        {"language": "python", "code": "x" * (rules.MAX_CODE_CHARS + 1), "input_json": ""},
        {"language": "python", "code": "print(1)", "input_json": "1" * (rules.MAX_INPUT_BYTES + 1)},
        {"language": "python", "code": "print(1)", "input_json": "not json"},
        {"language": "bash", "code": "id", "input_json": ""},
        {"language": "python", "code": "print(1)", "env": {"PATH": "/tmp"}},
    ],
)
def test_malformed_or_oversized_requests_are_refused_before_any_job(body):
    response = _post_run(body)
    assert response.status_code == 400
    assert response.json() == {"error": "bad_request"}


def test_the_input_reaches_the_job_only_as_data():
    result = _run("print(type(INPUT).__name__, INPUT['k'])", input_json='{"k": "v"}')
    assert result["stdout"] == "dict v\n"


def test_the_job_runs_as_the_fixed_unprivileged_uid():
    result = _run("import os\nprint(os.getuid(), os.getgid(), os.getgroups())")
    assert result["stdout"] == f"{rules.JOB_UID} {rules.JOB_GID} []\n"
