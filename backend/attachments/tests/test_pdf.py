"""Phase 22 branch 4a (brief D8, ADR-028 decision 7): PDF text and the child
that reads it. No database here: the lock and the upload are in
test_pdf_upload.py.

The hostile children run the real `pdf_child.main()` -- its alarm, limits and
audit hook -- with the parser replaced. None allocates without a bound of its
own, because macOS has no memory limit."""

import ast
import fcntl
import json
import logging
import os
import re
import signal
import subprocess
import sys
import textwrap
import time
import tomllib
from datetime import date
from pathlib import Path

import pytest

from attachments import pdf, pdf_child
from attachments.tests.conftest import MARKER
from attachments.tests.pdf_files import encrypted_pdf, make_pdf, pdf_of_contents

BACKEND = Path(__file__).resolve().parents[2]
MACOS = sys.platform == "darwin"
MISSING = ("RLIMIT_AS",) if MACOS else ()
TURKISH = "Çağrı Şişli'de ığüşöç İĞÜŞÖÇ"


def refusal(data=pdf.SAMPLE_PDF):
    with pytest.raises(pdf.PdfRefused) as caught:
        pdf._extract(data)
    return caught.value.reason


@pytest.fixture
def hostile(tmp_path, monkeypatch):
    """Replace the child's parser by `body`; `before` runs ahead of `main()`,
    so with no limit and no hook yet."""

    def install(body="pass", before=""):
        script = tmp_path / "hostile_child.py"
        script.write_text(
            "import importlib.util, json, os, resource, signal, sys, time\n"
            f"spec = importlib.util.spec_from_file_location('child', {pdf_child.__file__!r})\n"
            "child = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(child)\n"
            f"{textwrap.dedent(before)}\n"
            "def parse(data, max_pages, max_chars):\n"
            f"{textwrap.indent(textwrap.dedent(body), '    ')}\n"
            "child.main(parse)\n"
        )
        monkeypatch.setattr(pdf, "_CHILD", str(script))

    return install


def probe(hostile, expression, before=""):
    """The value of `expression` inside the limited child."""
    body = f"return {{'status': 'ok', 'pages': 1, 'text': json.dumps({expression})}}"
    hostile(body, before)
    return json.loads(pdf._extract(b"").text)


def run_child(timeout=15, memory_mb=512, max_chars=10_000, data=b""):
    return pdf._run_child(
        data, timeout=timeout, memory_mb=memory_mb, max_pages=10, max_chars=max_chars
    )


# --- text ----------------------------------------------------------------------------


def test_the_text_of_several_pages():
    found = pdf._extract(make_pdf(TURKISH, "", "İkinci sayfa", "son €"))
    assert found.text == f"{TURKISH}\n\nİkinci sayfa\n\nson €"
    assert (found.page_count, found.limits_missing) == (4, MISSING)


def test_the_built_in_page_is_read_at_the_lowest_allowed_memory(settings):
    """The lower bound of ATTACHMENT_PDF_MEMORY_MB; on Linux it is enforced."""
    settings.ATTACHMENT_PDF_MEMORY_MB = 256
    found = pdf._extract(pdf.SAMPLE_PDF)
    assert (found.text, found.page_count) == (pdf.SAMPLE_TEXT, 1)
    assert pdf._extract(make_pdf(*[TURKISH * 20] * 100)).page_count == 100


def test_reading_stops_at_the_character_limit(settings):
    settings.ATTACHMENT_TEXT_MAX_CHARS = 100
    exact = pdf._extract(make_pdf("a" * 100))
    assert exact.text == "a" * 100
    longer = pdf._extract(make_pdf("a" * 60, "b" * 60, "c" * 60))
    assert longer.text == ("a" * 60 + "\n\n" + "b" * 60)[:101]
    assert longer.page_count == 3


def test_the_widest_characters_fit_the_output_cap(hostile, settings):
    """A control character is six bytes of JSON, an emoji four of UTF-8."""
    settings.ATTACHMENT_TEXT_MAX_CHARS = 200_000
    for char in ("\x01", "\U0001f600"):
        hostile(f"return {{'status': 'ok', 'pages': 1, 'text': {char!r} * 200_001}}")
        assert pdf._extract(b"").text == char * 200_001


def test_text_postgres_cannot_hold_is_cleaned():
    assert pdf_child.storable("a\x00b\ud800c") == "ab?c"


# --- refusals ------------------------------------------------------------------------


@pytest.mark.parametrize("algorithm", ["rc4", "aes"])
def test_an_encrypted_file(algorithm):
    assert refusal(encrypted_pdf(algorithm)) == "encrypted"


def test_too_many_pages(settings):
    settings.ATTACHMENT_PDF_MAX_PAGES = 2
    assert pdf._extract(make_pdf("a", "b")).page_count == 2
    assert refusal(make_pdf("a", "b", "c")) == "too_many_pages"


def test_a_scan_without_text():
    assert refusal(make_pdf("", "  ")) == "no_text"


@pytest.mark.parametrize(
    "data",
    [b"", b"merhaba", b"%PDF-1.7\n", os.urandom(5_000), make_pdf("a")[:200]],
    ids=["empty", "text", "header-only", "noise", "cut"],
)
def test_not_a_readable_pdf(data):
    assert refusal(data) == "unreadable"


def test_a_decompression_bomb_is_refused(settings):
    settings.ATTACHMENT_PDF_MEMORY_MB = 256
    # 80 MB of blanks in about 80 KB, over pypdf's own 75 MB limit.
    data = pdf_of_contents(b" " * 80_000_000)
    assert len(data) < 200_000
    assert refusal(data) in ("unreadable", "too_complex")


# --- hostile children ------------------------------------------------------------------


def test_a_sleeping_child_is_killed_at_the_wall_clock(hostile):
    hostile("time.sleep(60)")
    started = time.monotonic()
    code, _ = run_child(timeout=3)
    assert code == -signal.SIGKILL
    assert time.monotonic() - started < 20


def test_a_spinning_child_meets_the_cpu_limit(hostile):
    # The child gets a short limit, the parent a long clock: only the CPU
    # limit can end it first.
    hostile("while True: pass", before="sys.argv[1] = '3'; child.set_alarm = lambda seconds: None")
    assert run_child(timeout=60)[0] == -signal.SIGXCPU


def test_the_alarm_ends_a_child_whose_parent_is_gone(hostile):
    """The parent's clock is not involved, and an ignored or blocked SIGALRM
    does not help the child."""
    hostile(
        "time.sleep(60)",
        before="""
        sys.argv[1] = '3'
        signal.signal(signal.SIGALRM, signal.SIG_IGN)
        signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGALRM])
        """,
    )
    assert run_child(timeout=60)[0] == -signal.SIGALRM


@pytest.mark.skipif(MACOS, reason="macOS refuses RLIMIT_AS: nothing would stop the allocation")
def test_an_allocating_child_meets_the_memory_limit(hostile, settings):
    settings.ATTACHMENT_PDF_MEMORY_MB = 256
    hostile("kept = [bytearray(16 * 1024 * 1024) for _ in range(64)]; os._exit(9)")
    assert run_child(memory_mb=256)[0] == pdf_child.EXIT_MEMORY
    assert refusal() == "too_complex"


def test_a_child_cannot_write_a_file(hostile, tmp_path):
    target = tmp_path / "written"
    hostile(f"open({str(target)!r}, 'wb', 0).write(b'x')")
    assert refusal() == "unreadable"
    assert not target.exists() or target.stat().st_size == 0


def test_a_flood_on_stdout_is_cut_off(hostile):
    hostile("while True: os.write(1, b'x' * 65536)")
    started = time.monotonic()
    code, output = run_child(timeout=30)
    assert (code, output) == (-signal.SIGKILL, None)
    assert time.monotonic() - started < 25
    assert refusal() == "unreadable"


def test_a_child_that_ends_without_reading_is_no_broken_pipe(hostile):
    hostile(before="os._exit(0)")
    assert refusal(b"x" * 5_000_000) == "unreadable"


@pytest.mark.parametrize(
    ("ending", "reason"),
    [
        ("raise MemoryError", "too_complex"),
        ("os.kill(os.getpid(), signal.SIGSEGV)", "too_complex"),
        ("os.kill(os.getpid(), signal.SIGKILL)", "too_complex"),
        ("os.kill(os.getpid(), signal.SIGXCPU)", "too_complex"),
        ("os.kill(os.getpid(), signal.SIGALRM)", "too_complex"),
        ("os.kill(os.getpid(), signal.SIGABRT)", "unreadable"),
        ("raise ValueError", "unreadable"),
        ("os._exit(7)", "unreadable"),
        ("os._exit(0)", "unreadable"),
    ],
)
def test_how_each_ending_is_reported(hostile, ending, reason):
    hostile(ending)
    assert refusal() == reason


@pytest.mark.parametrize(
    "answer",
    [
        b"\xff\xfe",
        b"[" * 60_000,
        b"[]",
        b"{}",
        b'{"limits_missing": "x", "status": "ok", "pages": 1, "text": "a"}',
        b'{"limits_missing": [1], "status": "ok", "pages": 1, "text": "a"}',
        b'{"limits_missing": [], "status": "odd", "pages": 1, "text": "a"}',
        b'{"limits_missing": [], "status": ["ok"], "pages": 1, "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": true, "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": 0, "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": 11, "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": 1, "text": 5}',
        b'{"limits_missing": [], "status": "ok", "pages": 1.0, "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": NaN, "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": ' + b"9" * 5_000 + b', "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": 1, "text": {"tolist": ["a"]}}',
        b'{"limits_missing": [["RLIMIT_AS"]], "status": "ok", "pages": 1, "text": "a"}',
        b'{"limits_missing": [], "status": "ok", "pages": 1, "text": "abcdefg"}',
    ],
)
def test_an_answer_of_the_wrong_shape_is_refused(answer):
    with pytest.raises(pdf.PdfRefused) as caught:
        pdf._result(answer, max_pages=10, max_chars=5)
    assert caught.value.reason == "unreadable"
    assert caught.value.__cause__ is None


def test_an_answer_is_cleaned_again_by_the_parent():
    answer = b'{"limits_missing": [], "status": "ok", "pages": 1, "text": "a\\u0000\\ud800"}'
    assert pdf._result(answer, max_pages=10, max_chars=5).text == "a?"
    with pytest.raises(pdf.PdfRefused) as caught:
        pdf._result(answer.replace(b"a\\u0000\\ud800", b" "), max_pages=10, max_chars=5)
    assert caught.value.reason == "no_text"


# --- nothing is left behind ---------------------------------------------------------------


@pytest.mark.parametrize("body", ["return {'status': 'no_text'}", "time.sleep(60)", "os._exit(7)"])
def test_no_process_is_left(hostile, monkeypatch, body):
    """The child starts another process before the hook exists. That one holds
    stdout open, so a complete output means that it is dead as well."""
    started = []
    real = subprocess.Popen

    def popen(*args, **kwargs):
        started.append(real(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(pdf.subprocess, "Popen", popen)
    hostile(body, before="if os.fork() == 0: time.sleep(120); os._exit(0)")
    _, output = run_child(timeout=3)
    assert output is not None
    [process] = started
    assert process.returncode is not None
    with pytest.raises(ProcessLookupError):  # reaped: not even a zombie
        os.kill(process.pid, 0)


# --- the limits, the environment and the hook ------------------------------------------------


def test_every_limit_is_in_force_before_parsing(hostile):
    names = ["RLIMIT_CPU", "RLIMIT_AS", "RLIMIT_FSIZE", "RLIMIT_NOFILE", "RLIMIT_CORE"]
    limits = probe(hostile, f"{{n: resource.getrlimit(getattr(resource, n)) for n in {names}}}")
    if MACOS:
        del limits["RLIMIT_AS"]
    memory = 512 * 1024 * 1024
    expected = {
        "RLIMIT_CPU": [13, 14],
        "RLIMIT_AS": [memory, memory],
        "RLIMIT_FSIZE": [0, 0],
        "RLIMIT_NOFILE": [32, 32],
        "RLIMIT_CORE": [0, 0],
    }
    assert limits == {name: expected[name] for name in limits}
    assert len(limits) == len(names) - len(MISSING)


@pytest.mark.parametrize(
    "broken",
    ["raise OSError", "return None"],
    ids=["refused", "accepted-but-not-in-force"],
)
def test_a_limit_that_does_not_apply_stops_the_parse(hostile, monkeypatch, caplog, broken):
    """As on Linux, where no limit may be missing."""
    monkeypatch.setattr(pdf_child, "tolerated_limits", lambda platform: frozenset())
    hostile(
        "os._exit(9)",  # the parser would show as exit status 9
        before=f"""
        sys.platform = "linux"
        def setrlimit(kind, limits, real=resource.setrlimit):
            if kind == resource.RLIMIT_AS:
                {broken}
            real(kind, limits)
        resource.setrlimit = setrlimit
        """,
    )
    assert run_child()[0] == pdf_child.EXIT_LIMITS
    with pytest.raises(pdf.PdfRefused) as caught:
        pdf._extract(pdf.SAMPLE_PDF)
    assert (caught.value.reason, caught.value.limits_missing) == ("unreadable", ("RLIMIT_AS",))
    assert "RLIMIT_AS" in caplog.text


def test_the_parent_refuses_a_result_without_every_limit(monkeypatch):
    answer = b'{"limits_missing": ["RLIMIT_CPU"], "status": "ok", "pages": 1, "text": "a"}'
    with pytest.raises(pdf.PdfRefused) as caught:
        pdf._result(answer, max_pages=10, max_chars=5)
    assert caught.value.limits_missing == ("RLIMIT_CPU",)


def test_only_macos_may_lack_the_memory_limit():
    assert pdf_child.tolerated_limits("linux") == frozenset()
    assert pdf_child.tolerated_limits("darwin") == {"RLIMIT_AS"}


def test_the_environment_is_empty(hostile, monkeypatch):
    monkeypatch.setenv("FRIDAY_TEST_SECRET", MARKER)
    assert probe(hostile, "dict(os.environ)") == {}
    at_start = probe(hostile, "START", before="START = dict(os.environ)")
    # Set by the C library or the interpreter itself, not inherited.
    assert set(at_start) <= {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


def test_the_child_is_isolated(hostile):
    assert probe(hostile, "[os.getcwd(), sys.flags.isolated, os.getsid(0) == os.getpid()]") == [
        "/",
        1,
        True,
    ]


def test_no_file_of_the_parent_is_open_in_the_child(hostile):
    with open(os.devnull) as source:
        number = fcntl.fcntl(source, fcntl.F_DUPFD, 25)
    try:
        os.set_inheritable(number, True)
        hostile(f"os.fstat({number})")
        assert refusal() == "unreadable"  # OSError: bad file descriptor
    finally:
        os.close(number)


@pytest.mark.parametrize(
    "action",
    [
        "__import__('socket').socket()",
        "__import__('socket').getaddrinfo('localhost', 80)",
        "__import__('subprocess').run(['/bin/echo'])",
        "os.system('true')",
        "os.fork()",
        "os.execv('/bin/echo', ['echo'])",
        "os.posix_spawn('/bin/echo', ['echo'], {})",
        "__import__('ctypes')",
    ],
)
def test_the_audit_hook_refuses(hostile, action):
    hostile(
        f"""
        try:
            {action}
        except PermissionError:
            return {{'status': 'ok', 'pages': 1, 'text': 'refused'}}
        os._exit(9)
        """
    )
    assert pdf._extract(b"").text == "refused"


# --- pypdf stays in the child, pinned and reviewed ---------------------------------------------


def test_the_parent_never_imports_pypdf():
    code = (
        "import django; django.setup()\n"
        "import sys\n"
        "from attachments import pdf, services, views\n"
        "assert pdf._extract(pdf.SAMPLE_PDF).text == pdf.SAMPLE_TEXT\n"
        "assert pdf.installed_version() == pdf.PYPDF_PIN\n"
        "assert not [name for name in sys.modules if name.partition('.')[0] == 'pypdf']\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr


def test_only_the_child_names_pypdf_in_an_import():
    importers = set()
    folders = [path for path in BACKEND.iterdir() if path.is_dir() and path.name[0] != "."]
    for path in [file for folder in folders for file in folder.rglob("*.py")]:
        relative = path.relative_to(BACKEND)
        source = path.read_text()
        if "pypdf" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            if any(name.partition(".")[0] == "pypdf" for name in names):
                importers.add(str(relative))
    assert importers == {"attachments/pdf_child.py"}


def test_the_pin_is_exact_everywhere():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]
    pins = [line for line in project["dependencies"] if re.match(r"pypdf\b", line)]
    assert pins == [f"pypdf=={pdf.PYPDF_PIN}"]
    lock = tomllib.loads((BACKEND / "uv.lock").read_text())
    [locked] = [package for package in lock["package"] if package["name"] == "pypdf"]
    assert locked["version"] == pdf.PYPDF_PIN == pdf.installed_version()
    assert "dependencies" not in locked
    governance = (BACKEND.parent / "docs/mcp/dependencies/attachments.md").read_text()
    assert f"| `pypdf` | `=={pdf.PYPDF_PIN}` |" in governance
    assert f"**Last review:** {pdf.PYPDF_REVIEWED_ON.isoformat()}" in governance
    for file in [locked["sdist"], *locked["wheels"]]:
        assert file["hash"].removeprefix("sha256:") in governance


def test_the_review_date_is_not_in_the_future():
    assert date(2026, 12, 19) <= pdf.PYPDF_REVIEWED_ON <= date.today()


def test_nothing_of_the_file_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    for data in (make_pdf(MARKER), make_pdf(MARKER)[:200], MARKER.encode()):
        try:
            assert MARKER not in repr(pdf._extract(data))
        except pdf.PdfRefused as exc:
            assert MARKER not in repr(exc) and exc.__context__ is None
    assert MARKER not in caplog.text
