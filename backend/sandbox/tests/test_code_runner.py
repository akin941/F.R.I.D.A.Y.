"""Phase 17 D8: the `code-runner` sidecar's own code
(`sandbox/docker/code_runner.py`), tested in-process: request rules, auth,
one job at a time, the bootstrap's limits, output caps, the wall clock and
the reaper. The jobs here run **unprivileged** as the test user
(`JobExecutor(privileged=False)`: process-group kill, never `kill(-1)`);
the uid drop, the capabilities and the network are the real container's,
covered by the `sandbox_live` escape suite."""

import ast
import http.client
import json
import os
import resource
import sys
import threading

import pytest

from sandbox.docker import code_runner as cr

TOKEN = "s" * 40
LINUX = sys.platform.startswith("linux")


# --- request rules ---


def _body(**overrides):
    body = {"language": "python", "code": "print(1)", "input_json": ""}
    body.update(overrides)
    return body


def test_a_valid_body():
    assert cr.validate_run(_body(input_json='{"a": 1}')) == {
        "code": "print(1)",
        "input": '{"a": 1}',
    }
    assert cr.validate_run({"language": "python", "code": "print(1)"})["input"] == ""


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        _body(language="bash"),
        _body(code=""),
        _body(code="   "),
        _body(code=5),
        _body(code="x" * (cr.MAX_CODE_CHARS + 1)),
        _body(code="print(1)\x00"),
        _body(code="print(1)\x1b"),
        _body(input_json="{nope"),
        _body(input_json="a\x00"),
        _body(input_json=json.dumps("v" * cr.MAX_INPUT_BYTES)),
        _body(extra=True),
    ],
)
def test_bad_bodies_are_refused(body):
    with pytest.raises(cr.RunnerError) as exc:
        cr.validate_run(body)
    assert exc.value.code == "bad_request"


def test_the_job_environment_is_built_from_nothing(monkeypatch):
    monkeypatch.setenv("CODE_RUNNER_TOKEN", TOKEN)
    env = cr.job_env("/jobs/job-1")
    assert set(env) == {"PATH", "LANG", "LC_ALL", "HOME", "TMPDIR"}
    assert TOKEN not in json.dumps(env)


def test_take_token_removes_it_from_the_environment():
    environ = {"CODE_RUNNER_TOKEN": TOKEN, "PATH": "/bin"}
    assert cr.take_token(environ) == TOKEN
    assert "CODE_RUNNER_TOKEN" not in environ


def test_the_bootstrap_sets_every_limit_before_the_jobs_code():
    tree = ast.parse(cr.BOOTSTRAP)
    source = cr.BOOTSTRAP
    assert source.index("setrlimit") < source.index("exec(_code")
    assert ast.dump(tree)  # parses
    names = {name for name, _soft, _hard in cr.LIMITS}
    assert names == {
        "RLIMIT_CPU",
        "RLIMIT_AS",
        "RLIMIT_FSIZE",
        "RLIMIT_NPROC",
        "RLIMIT_NOFILE",
        "RLIMIT_CORE",
    }
    limits = {name: (soft, hard) for name, soft, hard in cr.LIMITS}
    assert limits["RLIMIT_CPU"] == (10, 11)
    assert limits["RLIMIT_AS"] == (256 * 1024 * 1024,) * 2
    assert limits["RLIMIT_FSIZE"] == (1_048_576,) * 2
    assert limits["RLIMIT_CORE"] == (0, 0)
    assert cr.WALL_SECONDS == 15 and cr.MAX_OUTPUT_BYTES == 16_384


@pytest.mark.parametrize(
    "returncode, timed_out, outcome",
    [
        (0, False, "done"),
        (3, False, "done"),
        (-24, False, "cpu_limit"),  # SIGXCPU
        (-9, False, "killed"),
        (None, False, "killed"),
        (-9, True, "timeout"),
    ],
)
def test_outcomes(returncode, timed_out, outcome):
    assert cr.outcome_for(returncode, timed_out=timed_out) == outcome


def test_decode_caps_bytes_and_never_raises():
    data = "ü".encode() * cr.MAX_OUTPUT_BYTES
    text = cr.decode_capped(data)
    assert len(text.encode("utf-8")) <= cr.MAX_OUTPUT_BYTES + 3


def test_the_jobs_root_must_belong_to_the_job_uid_with_mode_0700(tmp_path):
    with pytest.raises(SystemExit):
        cr.prepare_jobs_root(str(tmp_path))  # owned by the test user


def test_no_new_privs_is_read_from_the_process_status(tmp_path):
    status = tmp_path / "status"
    status.write_text("Name:\tpython3\nNoNewPrivs:\t1\n")
    assert cr.no_new_privs_set(str(status))
    status.write_text("Name:\tpython3\nNoNewPrivs:\t0\n")
    assert not cr.no_new_privs_set(str(status))
    with pytest.raises(SystemExit):
        cr.enforce_no_new_privs(str(status))
    assert not cr.no_new_privs_set(str(tmp_path / "missing"))


def test_connection_threads_have_a_socket_timeout():
    assert 0 < cr.RunnerHandler.timeout <= 30


def test_the_selfcheck_probes_cover_persistence_root_and_no_new_privs():
    assert {"jobs_persistence", "become_root", "without_no_new_privs"} <= set(cr.SELFCHECK_PROBES)
    for name in cr.SELFCHECK_PROBES:
        assert f'probe("{name}", ' in cr.SELFCHECK_CODE


def test_the_service_refuses_a_short_token():
    with pytest.raises(ValueError):
        cr.CodeRunnerService(("127.0.0.1", 0), token="short", executor=None)


# --- the HTTP surface (a fake executor) ---


class FakeExecutor:
    def __init__(self):
        self.jobs = []
        self.block = None

    def run(self, job):
        self.jobs.append(job)
        if self.block is not None:
            self.block.wait(timeout=5)
        return {
            "outcome": "done",
            "exit_code": 0,
            "stdout": "ok\n",
            "stderr": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "duration_ms": 1,
        }


@pytest.fixture
def service():
    executor = FakeExecutor()
    server = cr.CodeRunnerService(("127.0.0.1", 0), token=TOKEN, executor=executor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, executor
    server.shutdown()
    server.server_close()


def _request(server, method, path, body=None, token=TOKEN):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    payload = None if body is None else json.dumps(body)
    connection.request(method, path, body=payload, headers=headers)
    response = connection.getresponse()
    return response.status, json.loads(response.read() or b"null")


def test_every_endpoint_needs_the_token(service):
    server, executor = service
    for method, path, body in (
        ("GET", "/healthz", None),
        ("POST", "/run", _body()),
        ("POST", "/selfcheck", {}),
    ):
        for token in (None, "x" * 40, TOKEN[:-1]):
            status, answer = _request(server, method, path, body, token=token)
            assert (status, answer) == (401, {"error": "unauthorized"})
    assert executor.jobs == []
    assert _request(server, "GET", "/healthz") == (200, {"ok": True})


def test_run_passes_only_the_validated_job(service):
    server, executor = service
    status, answer = _request(server, "POST", "/run", _body(input_json="[1]"))
    assert status == 200 and answer["outcome"] == "done"
    assert executor.jobs == [{"code": "print(1)", "input": "[1]"}]
    assert _request(server, "POST", "/run", _body(language="sh"))[0] == 400
    assert _request(server, "POST", "/nope", {})[0] == 404
    assert len(executor.jobs) == 1


def test_one_job_at_a_time(service):
    server, executor = service
    executor.block = threading.Event()
    first = threading.Thread(target=_request, args=(server, "POST", "/run", _body()))
    first.start()
    for _ in range(100):
        if executor.jobs:
            break
        threading.Event().wait(0.01)
    assert _request(server, "POST", "/run", _body()) == (503, {"error": "busy"})
    executor.block.set()
    first.join(timeout=5)
    assert len(executor.jobs) == 1


# --- a real job, unprivileged (the test user; never kill(-1)) ---


def _limits():
    """The real limits; macOS refuses lowering RLIMIT_AS below its large
    reserved address space, so off Linux that one is left out."""
    return [entry for entry in cr.LIMITS if LINUX or entry[0] != "RLIMIT_AS"]


@pytest.fixture
def executor(tmp_path):
    return cr.JobExecutor(
        privileged=False, jobs_root=str(tmp_path), wall_seconds=3, limits=_limits()
    )


def _run(executor, code, input_json=""):
    return executor.run({"code": code, "input": input_json})


def test_a_job_reads_its_input_and_works_in_its_own_dir(executor, tmp_path):
    result = _run(
        executor,
        "import os, sys\nprint(INPUT['n'] * 2, sys.stdin.read())\nprint(os.getcwd())\n"
        "print(sorted(k for k in os.environ if not k.startswith('__CF')))",
        '{"n": 21}',
    )
    assert result["outcome"] == "done" and result["exit_code"] == 0
    lines = result["stdout"].splitlines()
    assert lines[0] == '42 {"n": 21}'
    assert lines[1].startswith(str(tmp_path)) and "job-" in lines[1]
    assert lines[2] == "['HOME', 'LANG', 'LC_ALL', 'PATH', 'TMPDIR']"
    assert os.listdir(tmp_path) == []  # the job dir is gone


def test_a_job_gets_its_limits(executor):
    result = _run(
        executor,
        "import resource\n"
        "print(resource.getrlimit(resource.RLIMIT_CPU), resource.getrlimit(resource.RLIMIT_FSIZE),"
        " resource.getrlimit(resource.RLIMIT_CORE))",
    )
    assert result["stdout"].strip() == "(10, 11) (1048576, 1048576) (0, 0)"


def test_errors_and_exit_codes_are_reported(executor):
    result = _run(executor, "import sys\nprint('x', file=sys.stderr)\nsys.exit(3)")
    assert (result["outcome"], result["exit_code"], result["stderr"]) == ("done", 3, "x\n")
    result = _run(executor, "raise ValueError('boom')")
    assert result["exit_code"] == 1 and "ValueError: boom" in result["stderr"]


def test_output_is_capped_and_the_rest_drained(executor):
    result = _run(executor, "import sys\nsys.stdout.write('y' * 1_000_000)\nprint('end')")
    assert result["outcome"] == "done" and result["exit_code"] == 0
    assert result["stdout_truncated"] and len(result["stdout"]) == cr.MAX_OUTPUT_BYTES
    assert not result["stderr_truncated"]


def test_the_wall_clock_kills_the_job(executor):
    result = _run(executor, "import time\ntime.sleep(60)")
    assert result["outcome"] == "timeout" and result["exit_code"] is None
    assert result["duration_ms"] < 10_000


def test_a_file_larger_than_the_limit_fails(executor):
    result = _run(executor, "open('big', 'wb').write(b'x' * 2_000_000)")
    assert result["exit_code"] == 1 and "File too large" in result["stderr"]


def test_a_process_the_job_left_behind_is_ended(tmp_path):
    # RLIMIT_NPROC counts every process of the (shared) test user here; the
    # container's job uid has none but the job's own.
    executor = cr.JobExecutor(
        privileged=False,
        jobs_root=str(tmp_path),
        wall_seconds=3,
        limits=[entry for entry in _limits() if entry[0] != "RLIMIT_NPROC"],
    )
    marker = tmp_path.parent / f"{tmp_path.name}-survivor"
    code = (
        "import os, time\n"
        "if os.fork() == 0:\n"
        "    time.sleep(2)\n"
        f"    open({str(marker)!r}, 'w').write('alive')\n"
        "    os._exit(0)\n"
        "print('parent done')\n"
    )
    result = _run(executor, code)
    assert result["stdout"] == "parent done\n"
    threading.Event().wait(2.5)
    assert not marker.exists()


@pytest.mark.skipif(not LINUX, reason="RLIMIT_AS is enforced on Linux only")
def test_a_memory_hog_fails_on_linux(executor):
    result = _run(executor, "x = bytearray(400 * 1024 * 1024)")
    assert result["exit_code"] == 1 and "MemoryError" in result["stderr"]


def test_the_test_process_keeps_its_own_limits():
    # The limits are set in the job's process, never in the runner's.
    soft, _hard = resource.getrlimit(resource.RLIMIT_CPU)
    assert soft != 10


def test_nothing_a_job_writes_into_the_jobs_root_survives_it(executor, tmp_path):
    """Review finding: a file written directly at the jobs root (outside the
    job's own dir) was visible to the next job, and a filled tmpfs broke it.
    The reaper empties the whole root after every job and before the next."""
    stash = (
        "import os\n"
        "root = os.path.dirname(os.getcwd())\n"
        "open(os.path.join(root, 'stash'), 'w').write('secret')\n"
        "os.mkdir(os.path.join(root, 'locked'))\n"
        "open(os.path.join(root, 'locked', 'f'), 'w').write('x')\n"
        "os.chmod(os.path.join(root, 'locked'), 0o500)\n"
        "open('mine', 'w').write('x')\n"
        "print(sorted(os.listdir(root)))\n"
    )
    first = _run(executor, stash)
    assert first["exit_code"] == 0, first["stderr"]
    assert "stash" in first["stdout"] and "locked" in first["stdout"]
    assert os.listdir(tmp_path) == []
    second = _run(executor, "import os\nprint(os.listdir(os.path.dirname(os.getcwd())))")
    names = json.loads(second["stdout"].replace("'", '"'))
    assert len(names) == 1 and names[0].startswith("job-")


def test_a_job_refuses_to_start_on_a_jobs_root_it_cannot_empty(tmp_path, monkeypatch):
    executor = cr.JobExecutor(
        privileged=False, jobs_root=str(tmp_path), wall_seconds=3, limits=_limits()
    )
    (tmp_path / "left-over").write_text("x")
    monkeypatch.setattr(cr, "REAPER", "import sys\nsys.exit(3)\n")
    with pytest.raises(cr.RunnerError) as exc:
        executor.run({"code": "print('ran')", "input": ""})
    assert (exc.value.code, exc.value.status) == ("jobs_not_clean", 503)


def test_a_failed_reaper_pass_is_retried_thoroughly_once(tmp_path, monkeypatch):
    """Only the first, quick pass fails: the thorough retry cleans and the
    job runs -- a reaper hiccup never wedges the runner."""
    executor = cr.JobExecutor(
        privileged=False, jobs_root=str(tmp_path), wall_seconds=3, limits=_limits()
    )
    calls = []
    real = executor._reaper

    def flaky(*, thorough=False):
        calls.append(thorough)
        if len(calls) == 1:
            return False
        return real(thorough=thorough)

    monkeypatch.setattr(executor, "_reaper", flaky)
    result = executor.run({"code": "print('ran')", "input": ""})
    assert result["stdout"] == "ran\n"
    assert calls[:2] == [False, True]


# Linux (the runner's tmpfs): 6 000 levels, past the recursion limit and
# PATH_MAX. macOS APFS makes deep path work quadratic, so off Linux 1 200
# levels -- still past the recursion limit that wedged the old reaper.
DEEP = 6000 if LINUX else 1200


def _deep_tree(root, *, depth=DEEP, locked_every=500):
    """`mkdir d; cd d` `depth` times through dir fds (no path ever longer
    than one name), a file at the bottom, some levels chmod 0."""
    flags = os.O_RDONLY | os.O_DIRECTORY
    current = os.open(root, flags)
    opened = []
    try:
        for _level in range(depth):
            os.mkdir("d", dir_fd=current)
            child = os.open("d", flags, dir_fd=current)
            opened.append(current)
            current = child
        with open(os.open("bottom", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=current), "w") as f:
            f.write("x")
    finally:
        os.close(current)
        for level, fd in enumerate(opened):
            if level and level % locked_every == 0:
                os.chmod("d", 0, dir_fd=fd)
            os.close(fd)


def test_the_reaper_removes_a_6000_level_tree_with_locked_levels(executor, tmp_path):
    """Review finding: a deep `mkdir d; cd d` chain hit the recursion limit
    and PATH_MAX and wedged the runner (`busy` forever)."""
    _deep_tree(str(tmp_path))
    assert executor._reaper()
    assert os.listdir(tmp_path) == []


def test_after_a_job_builds_a_6000_level_tree_the_next_job_runs(tmp_path):
    executor = cr.JobExecutor(
        privileged=False, jobs_root=str(tmp_path), wall_seconds=15, limits=_limits()
    )
    code = (
        "import os\n"
        "os.chdir('..')\n"
        f"for _ in range({DEEP}):\n"
        "    os.mkdir('d')\n"
        "    os.chdir('d')\n"
        "os.chmod('.', 0)\n"
        "print('deep')\n"
    )
    first = _run(executor, code)
    assert first["stdout"] == "deep\n", first["stderr"]
    assert os.listdir(tmp_path) == []
    second = _run(executor, "print('next')")
    assert second["stdout"] == "next\n"


def test_the_reaper_never_follows_a_symlink(executor, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    (tmp_path / "link").symlink_to(outside)
    (tmp_path / "dir").mkdir()
    (tmp_path / "dir" / "link").symlink_to(outside)
    assert executor._reaper()
    assert os.listdir(tmp_path) == []
    assert (outside / "keep").read_text() == "x"


def test_the_reaper_empties_a_full_jobs_root(executor, tmp_path):
    for index in range(50):
        (tmp_path / f"f{index}").write_bytes(b"x" * 1024)
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    (nested / "c").write_text("x")
    os.chmod(tmp_path / "a", 0o500)
    assert executor._reaper()
    assert os.listdir(tmp_path) == []
