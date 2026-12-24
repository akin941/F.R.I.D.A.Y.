"""`make friday-pair` (Phase 23): deploy/host/friday_pair.py against the
pretend Mac of test_friday_start.py. No real process, container or code; every
test ends with a search for the code wherever it must not be."""

import importlib.util
import sys
from unittest import mock

import pytest

from accounts import devices
from accounts.models import DevicePairingCode
from ops.tests.test_friday_start import (
    SCRIPT,
    SECRETS,
    Result,
    Setup,
    _Recorder,
    friday_start,
    next_step,
)

# The script imports `friday_start` by name; give it the module under test.
with (
    mock.patch.dict(sys.modules, {"friday_start": friday_start}),
    mock.patch.object(sys, "path", list(sys.path)),
):
    _spec = importlib.util.spec_from_file_location(
        "friday_pair", SCRIPT.with_name("friday_pair.py")
    )
    friday_pair = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(friday_pair)

PIN = "40718263"
STRONG = "ABCD-EFGH-IJKL-MNOP-QRST-UVWX-YZ23-4567"
CODES = (PIN, "4071 8263", STRONG)


class PairSetup(Setup):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        for name in friday_start.COMPOSE_FILES:
            self.put(f"deploy/docker/{name}", "services: {}\n")
        self.answer(PIN)

    def answer(self, code):
        self.mac.manage_answers = {"issue_pairing_code": Result(0, f"{code}\n".encode(), b"")}

    def pair(self):
        lines = []
        code = friday_pair.main(
            host=self.mac,
            repo=self.repo,
            home=self.home,
            applications=[self.applications],
            write=lines.append,
        )
        return code, "\n".join(lines)


@pytest.fixture
def friday(tmp_path):
    setup = PairSetup(tmp_path)
    setup.mac.commands = everything = _Recorder([])
    setup.started()
    yield setup
    for command in everything.all:
        line = " ".join(command)
        assert " down" not in line and "volume" not in line and "-v" not in command
        assert not any(secret in line for secret in (*SECRETS, *CODES)), line
    for path in tmp_path.rglob("*"):
        if path.is_file():
            text = path.read_text(errors="replace")
            assert not any(code in text for code in CODES), path


def test_what_the_owner_reads(friday):
    friday.mac.pairing["browsers"] = 0
    code, output = friday.pair()
    assert code == 0
    assert output.splitlines() == [
        "Eşleştirme kodu hazırlanıyor (birkaç saniye)",
        "",
        "  Eşleştirme kodun: 4071 8263",
        "",
        "  Adres: http://localhost:3001/enroll (şimdi tarayıcında açılıyor)",
        "  Kod 5 dakika geçerli ve yalnızca bir kez kullanılır.",
        "  Kodu kimseyle paylaşma; onu giren kişi Friday'i senin gibi kullanabilir.",
        "",
        "Sıradaki adım: kodu açılan sayfadaki “Eşleştirme kodu” kutusuna yaz.",
    ]
    # It asked, opened the page and changed nothing else.
    assert friday.mac.events == ["open enroll"]
    assert friday.mac.ran("open") == ["open http://localhost:3001/enroll"]
    assert "issue_pairing_code" not in friday.log()


def test_the_code_as_shown_is_the_code_the_server_takes(friday):
    _, output = friday.pair()
    shown = output.partition("Eşleştirme kodun: ")[2].splitlines()[0]
    assert devices.normalize_code(shown) == (DevicePairingCode.Kind.PIN, PIN)


def test_where_a_pin_does_not_work_the_strong_code_is_used(friday):
    friday.mac.pairing["local_pin"] = False
    friday.answer(STRONG)
    code, output = friday.pair()
    assert code == 0
    assert f"Eşleştirme kodun: {STRONG}\n" in output and "Kod 30 dakika geçerli" in output
    (command,) = friday.mac.ran("issue_pairing_code")
    assert command.endswith("manage.py issue_pairing_code --plain --strong")


def test_the_script_and_the_server_agree_on_the_codes():
    assert friday_pair.PIN_MINUTES * 60 == devices.PIN_TTL_SECONDS
    assert friday_pair.STRONG_MINUTES * 60 == devices.STRONG_TTL_SECONDS
    assert friday_pair.PIN.fullmatch(devices._generate_pin())
    assert friday_pair.STRONG.fullmatch(devices._generate_strong_code())


def test_with_a_paired_browser_it_says_what_the_code_is_for(friday):
    _, output = friday.pair()
    assert "Sayfa kod istemeden açılırsa o tarayıcı zaten eşleşmiş demektir;" in output


def test_without_a_terminal_no_code_is_made(friday):
    friday.mac.terminal = False
    code, output = friday.pair()
    assert code == friday_start.NO_TERMINAL
    assert friday.mac.commands == []
    assert next_step(output) == "Terminal'i aç, Friday klasöründe `make friday-pair` yaz."


def _docker_off(friday):
    friday.mac.docker_up = False


def _stopped(friday):
    friday.run("stop")


def _web_stopped(friday):
    friday.mac.containers["web"]["status"] = "exited"


def _web_not_healthy(friday):
    friday.mac.web_becomes_healthy = False


def _no_containers(friday):
    friday.mac.containers.clear()


def _no_ui(friday):
    friday.mac.end_process(friday.mac.ports[3001][0])


def _somebody_else_on_3001(friday):
    _no_ui(friday)
    friday.mac.add_process("node other.js", "/elsewhere", port=3001)


@pytest.mark.parametrize(
    "break_it",
    [
        _docker_off,
        _stopped,
        _web_stopped,
        _web_not_healthy,
        _no_containers,
        _no_ui,
        _somebody_else_on_3001,
    ],
)
def test_when_friday_does_not_run_it_says_make_friday(friday, break_it):
    break_it(friday)
    friday.mac.events.clear()
    code, output = friday.pair()
    assert code == friday_start.NEEDS_START
    assert "Friday şu an çalışmıyor ya da henüz tam açılmadı." in output
    assert next_step(output) == "Önce `make friday`, o bitince yine `make friday-pair` yaz."
    assert friday.mac.events == [] and not friday.mac.ran("issue_pairing_code")


def test_the_daily_stack_serves_its_page_from_a_container(friday):
    folder = friday.repo.resolve() / "deploy/docker"
    friday.put("deploy/docker/compose.daily.yml", "services: {}\n")
    files = [folder / "compose.yml", folder / "compose.daily.yml"]
    for row in friday.mac.containers.values():
        row["files"] = files
    _somebody_else_on_3001(friday)  # Docker's own port process
    assert friday.pair()[0] == 0
    (command,) = friday.mac.ran("issue_pairing_code")
    assert f"-f {files[0]} -f {files[1]} exec -T web " in command


def test_another_checkouts_stack_is_left_alone(friday, tmp_path):
    other = tmp_path / "other/deploy/docker"
    other.mkdir(parents=True)
    (other / "compose.yml").write_text("")
    for row in friday.mac.containers.values():
        row["folder"] = other
    assert friday.pair()[0] == friday_start.OTHER_INSTALL
    assert not friday.mac.ran("manage.py")


def test_without_an_owner_it_says_where_to_look(friday):
    friday.mac.pairing.update(owner=False, browsers=0)
    code, output = friday.pair()
    assert code == friday_pair.NO_OWNER and not friday.mac.ran("issue_pairing_code")
    assert "docs/runbooks/friday-start.md" in next_step(output)
    guide = SCRIPT.parents[2] / "docs/runbooks/friday-start.md"
    assert "\n### No owner yet\n" in guide.read_text(encoding="utf-8")


def test_a_server_that_cannot_be_asked_makes_no_code(friday):
    friday.mac.manage_answers["pairing_status"] = Result(1, b"", b"error")
    code, output = friday.pair()
    assert code == friday_pair.NO_CODE and not friday.mac.ran("issue_pairing_code")
    assert output.count("Sıradaki adım:") == 1


@pytest.mark.parametrize(
    "answer",
    [
        Result(1, b"", b"CommandError: something"),
        Result(1, PIN.encode(), b""),
        Result(0, b"", b""),
        Result(0, STRONG.encode(), b""),
        Result(0, f"{PIN}0".encode(), b""),
    ],
)
def test_an_answer_that_is_no_code_is_not_shown(friday, answer):
    friday.mac.manage_answers["issue_pairing_code"] = answer
    code, output = friday.pair()
    assert code == friday_pair.NO_CODE
    assert not any(one in output for one in CODES)
    assert friday.mac.events == []


def test_an_unexpected_error_does_not_write_the_code_down(friday, monkeypatch):
    def broken(args, cwd, env):
        raise RuntimeError(f"cannot open with {PIN} or 4071 8263")

    monkeypatch.setattr(friday.mac, "_open", broken)
    code, output = friday.pair()
    assert code == friday_start.UNEXPECTED and "RuntimeError" in output
    assert "cannot open with [gizli]" in friday.log()


def test_it_does_not_run_next_to_make_friday(friday):
    lock = friday.home / "Library/Application Support/Friday/start/lock"
    with open(lock, "w") as other:
        friday_start.fcntl.flock(other, friday_start.fcntl.LOCK_EX)
        assert friday.pair()[0] == friday_start.ALREADY_RUNNING
    assert not friday.mac.ran("manage.py")
