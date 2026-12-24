"""`make friday-brain` (Phase 23 D6): deploy/host/friday_brain.py against the
pretend Mac of test_friday_start.py. No real process, container, terminal or
key; every test ends with a search for the typed key wherever it must not be."""

import getpass
import importlib.util
import os
import stat
import sys
import traceback
from unittest import mock

import pytest

from ops.tests.test_friday_start import (
    BRAIN_KEY_VALUE,
    DB_SECRET,
    SCRIPT,
    SECRETS,
    VOICE_KEY,
    Mac,
    Result,
    Setup,
    _Recorder,
    friday_start,
)

# The script imports `friday_start` by name; give it the module under test.
with (
    mock.patch.dict(sys.modules, {"friday_start": friday_start}),
    mock.patch.object(sys, "path", list(sys.path)),
):
    _spec = importlib.util.spec_from_file_location(
        "friday_brain", SCRIPT.with_name("friday_brain.py")
    )
    friday_brain = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(friday_brain)

NEW_KEY = "sk-or-v1-new-31bd7704aa"
NAME = "OPENROUTER_API_KEY"


class BrainMac(Mac):
    """The Mac with the owner at its terminal."""

    def __init__(self, repo, home):
        super().__init__(repo, home)
        self.typed = []  # what the owner types at the hidden prompt
        self.setup_exit = 0
        self.setups = []
        self.migrate_check = Result(0, b"", b"")

    def read_hidden(self, prompt):
        self.events.append("ask key")
        answer = self.typed.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def interact(self, args):
        args = [str(arg) for arg in args]
        self.commands.append(args)
        self.setups.append(args)
        self.events.append("setup_brain")
        assert NAME not in self.env
        return self.setup_exit

    def _docker(self, args, cwd, env):
        if "--force-recreate" in args:
            for service in args[args.index("--force-recreate") + 1 :]:
                if service in self.containers:
                    self.containers[service]["old_image"] = True  # replaced by `up`
                self.events.append(f"recreate {service}")
        if args[-3:] == ["migrate", "--plan", "--check"]:
            assert args[-8:-3] == ["web", "uv", "run", "python", "manage.py"] and "-T" in args
            return self.migrate_check
        return super()._docker(args, cwd, env)


class BrainSetup(Setup):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        for name in friday_start.COMPOSE_FILES:
            self.put(f"deploy/docker/{name}", "services: {}\n")
        self.mac = BrainMac(self.repo.resolve(), self.home)

    def brain(self, *typed):
        self.mac.typed = list(typed)
        lines = []
        code = friday_brain.main(
            host=self.mac,
            repo=self.repo,
            home=self.home,
            applications=[self.applications],
            write=lines.append,
        )
        self.output += lines
        return code, "\n".join(lines)

    @property
    def env_file(self):
        return self.repo / "deploy/docker/.env"

    def stored(self):
        return friday_start.read_env(self.env_file).get(NAME)


@pytest.fixture
def friday(tmp_path):
    setup = BrainSetup(tmp_path)
    setup.mac.commands = everything = _Recorder([])
    setup.started()
    yield setup
    for command in everything.all:
        line = " ".join(command)
        assert " down" not in line and "volume" not in line and "-v" not in command
        assert not any(secret in line for secret in (*SECRETS, NEW_KEY)), line
    seen = "\n".join(setup.output) + setup.log()
    assert not any(secret in seen for secret in (*SECRETS, NEW_KEY))
    # Nothing else of the run holds it either: state, lock, a file left behind.
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.resolve() != setup.env_file.resolve():
            assert NEW_KEY not in path.read_text(errors="replace"), path
    assert not list(tmp_path.rglob("*.friday-new"))


# --- the way through


def test_a_new_key_is_stored_and_every_reader_recreated_web_first(friday):
    before = friday.env_file.read_text()
    code, output = friday.brain(NEW_KEY)
    assert code == 0, output
    assert friday.env_file.read_text() == before.replace(BRAIN_KEY_VALUE, NEW_KEY)
    assert stat.S_IMODE(friday.env_file.stat().st_mode) == 0o600
    assert friday.mac.events == [
        "ask key",
        "recreate web",
        "up web",
        "web healthy",
        "recreate worker",
        "recreate node-gateway",
        "recreate channels",
        "up worker node-gateway channels",
        "setup_brain",
    ]
    (command,) = friday.mac.setups
    assert command[-7:] == ["web", "uv", "run", "python", "manage.py", "setup_brain", "--new-key"]


def test_what_the_owner_reads_in_order(friday):
    friday.put("deploy/docker/.env", f"POSTGRES_PASSWORD={DB_SECRET}\n")
    _, output = friday.brain(NEW_KEY)
    assert output.splitlines() == [
        "1/4 Bilgisayar kontrol ediliyor",
        "2/4 OpenRouter anahtarı",
        "  Anahtarı https://openrouter.ai/keys sayfasında oluştur, kopyala,",
        "  buraya yapıştır ve Enter'a bas. Yazdığın görünmez.",
        "  Anahtar kaydedildi (yalnızca bu Mac'teki ayar dosyasına).",
        "3/4 Friday'in çekirdeği bu ayarla açılıyor (bir iki dakika sürebilir)",
        "4/4 Beyin ayarları",
        "",
        "",
        "Beyin bağlı.",
        "Sıradaki adım: `make friday` yaz ve Friday'e bir soru sor.",
    ]


@pytest.mark.parametrize("typed", ["", "  ", BRAIN_KEY_VALUE])
def test_enter_keeps_the_key_and_goes_straight_to_the_limit(friday, typed):
    before = friday.env_file.read_bytes(), friday.env_file.stat().st_ino
    code, output = friday.brain(typed)
    assert code == 0 and "Kayıtlı anahtar kullanılıyor." in output
    assert (friday.env_file.read_bytes(), friday.env_file.stat().st_ino) == before
    assert not friday.mac.ran("--force-recreate")
    assert friday.mac.setups[0][-1] == "setup_brain"


def test_a_note_in_place_of_the_key_is_not_a_key(friday):
    friday.put("deploy/docker/.env", f"POSTGRES_PASSWORD={DB_SECRET}\n{NAME}=  # from the site\n")
    code, output = friday.brain("", NEW_KEY)
    assert code == 0 and "Kayıtlı bir anahtar var" not in output
    assert friday.stored() == NEW_KEY
    assert f"{NAME}=  {NEW_KEY} # from the site\n" in friday.env_file.read_text()


@pytest.mark.parametrize("stop", ["web", "setup"])
def test_a_key_that_was_never_tried_is_tried_on_the_next_run(friday, stop):
    if stop == "web":
        friday.mac.web_becomes_healthy = False
    else:
        friday.mac.setup_exit = 1
    assert friday.brain(NEW_KEY)[0] != 0
    friday.mac.web_becomes_healthy, friday.mac.setup_exit = True, 0
    friday.mac.setups.clear()

    assert friday.brain("")[0] == 0  # Enter: the stored key
    assert friday.mac.setups[-1][-1] == "--new-key"
    assert friday.brain("")[0] == 0  # it passed: nothing is pending any more
    assert friday.mac.setups[-1][-1] == "setup_brain"


def test_a_new_version_that_was_not_started_yet_comes_first(friday):
    """With a kept key `web` is not restarted, so nothing migrated."""
    friday.mac.migrate_check = Result(1, b"Planned operations:\nmemory.0099_x\n", b"")
    code, output = friday.brain("")
    assert code == friday_brain.NEEDS_START
    assert friday.mac.setups == []
    assert "Önce `make friday`, o bitince yine `make friday-brain` yaz." in output


@pytest.mark.parametrize(
    "answer",
    [
        Result(1, b"", b"django.db.utils.OperationalError: connection refused"),
        Result(1, b"", b'service "web" is not running'),
        Result(137, b"", b"killed"),
    ],
)
def test_a_database_that_cannot_be_asked_is_not_a_new_version(friday, answer):
    friday.mac.migrate_check = answer
    code, output = friday.brain("")
    assert code == friday_start.CONTAINERS_FAILED and friday.mac.setups == []
    assert "veritabanı kontrol edilemedi" in output and "yeni sürüm" not in output
    assert answer.err.decode() in friday.log()


def test_a_model_that_keeps_failing_does_not_repeat_the_others_trial(friday):
    friday.mac.setup_exit = friday_brain.TRIED
    code, output = friday.brain(NEW_KEY)
    assert code == friday_brain.NOT_CONNECTED
    assert "Sıradaki adım: onu düzelt, sonra yine `make friday-brain` yaz." in output
    friday.mac.commands.clear()
    assert friday.brain("")[0] == friday_brain.NOT_CONNECTED
    assert friday.mac.setups[-1][-1] == "setup_brain"
    assert not friday.mac.ran("--force-recreate")


def test_both_sides_know_the_same_exit_code():
    from ai_core.management.commands import setup_brain

    assert friday_brain.TRIED == setup_brain.TRIED


def test_it_works_from_a_stopped_friday(friday):
    friday.run("stop")
    friday.mac.docker_up = False
    friday.mac.events.clear()
    code, output = friday.brain(NEW_KEY)
    assert code == 0 and "Docker açılıyor" in output
    assert friday.mac.containers["web"]["status"] == "running"


# --- the key


@pytest.mark.parametrize(
    "wrong",
    [
        "not-a-key",
        "sk-or-v1",
        "sk-or-v1-with space inside",
        "sk-or-v1-quo'ted-12",
        "sk-or-v1-ş-12345",
    ],
)
def test_a_wrong_key_is_asked_again_and_never_shown(friday, wrong):
    code, output = friday.brain(wrong, NEW_KEY)
    assert code == 0 and "Bu bir OpenRouter anahtarı değil" in output
    assert wrong not in output + friday.log()
    assert friday.stored() == NEW_KEY


def test_three_wrong_keys_change_nothing(friday):
    before = friday.env_file.read_bytes()
    code, output = friday.brain("one-wrong", "two-wrong", "three-wrong")
    assert code == friday_brain.NO_KEY
    assert friday.env_file.read_bytes() == before
    assert friday.mac.events == ["ask key"] * 3
    assert output.count("Sıradaki adım:") == 1


def test_without_a_stored_key_enter_is_not_an_answer(friday):
    friday.put("deploy/docker/.env", f"{NAME}=\n")
    code, output = friday.brain("", "", "")
    assert code == friday_brain.NO_KEY and "Bir şey girilmedi." in output


def test_without_a_terminal_nothing_starts(friday):
    friday.mac.terminal = False
    code, output = friday.brain()
    assert code == friday_brain.NO_TERMINAL and "Terminal" in output
    assert friday.mac.events == [] and friday.mac.commands == []


def test_a_terminal_that_cannot_hide_what_is_typed_is_refused(friday):
    code, output = friday.brain(None)
    assert code == friday_brain.NO_TERMINAL and "gizleyemiyorum" in output
    assert friday.stored() == BRAIN_KEY_VALUE


@pytest.mark.parametrize("error", [getpass.GetPassWarning("echo"), EOFError(), OSError()])
def test_the_real_prompt_never_falls_back_to_a_visible_one(monkeypatch, error):
    def cannot(prompt):
        if isinstance(error, Warning):
            friday_brain.warnings.warn(error, stacklevel=2)
            raise AssertionError("read visibly")
        raise error

    monkeypatch.setattr(friday_brain.getpass, "getpass", cannot)
    assert friday_brain.Host().read_hidden("? ") is None


def test_the_real_host_hands_the_terminal_over(monkeypatch):
    host = friday_brain.Host()
    assert host.interact([sys.executable, "-c", "raise SystemExit(7)"]) == 7
    assert host.interact(["/nonexistent/program"]) == 127


def test_a_key_in_the_environment_does_not_win_over_the_typed_one(friday):
    friday.mac.env[NAME] = "sk-or-v1-from-the-shell"
    code, output = friday.brain(NEW_KEY)
    assert code == 0 and NAME not in friday.mac.env
    assert f"Bu pencerede {NAME} adında bir ortam değişkeni var" in output
    assert "from-the-shell" not in output + friday.log()


# --- the env file


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("", "K=new\n"),
        ("A=1", "A=1\nK=new\n"),
        ("K=\nB=2\n", "K=new\nB=2\n"),
        ("# K=no\nK=old # note\nB=2", "# K=no\nK=new # note\nB=2"),
        ("export K='old one'\r\nB=2\r\n", "export K=new\r\nB=2\r\n"),
        ('A="x\nK=inside\ny"\nK="old"\n', 'A="x\nK=inside\ny"\nK=new\n'),
        ("K=1\nB=2\nexport K=2\nC=3\n", "B=2\nexport K=new\nC=3\n"),
        ("KK=1\nK_2=3\n", "KK=1\nK_2=3\nK=new\n"),
        ("K=  # note\nB=2\n", "K=  new # note\nB=2\n"),
    ],
)
def test_only_the_one_value_changes(before, after):
    assert friday_brain.with_value(before, "K", "new") == after


def test_an_unusual_value_is_quoted_and_reads_back(tmp_path):
    path = tmp_path / "env"
    path.write_text("A=1\n")
    value = "sk-or-v1-a$b#c=d/e+f"
    friday_brain.store_value(path, "K", value)
    assert path.read_text() == f"A=1\nK='{value}'\n"
    assert friday_start.read_env(path) == {"A": "1", "K": value}


def test_bytes_that_are_not_text_survive(tmp_path):
    path = tmp_path / "env"
    path.write_bytes(b"A=\xff\xfe\r\nK=old\r\n")
    friday_brain.store_value(path, "K", "new")
    assert path.read_bytes() == b"A=\xff\xfe\r\nK=new\r\n"


def test_a_loose_file_is_tightened_and_a_link_stays_a_link(friday, tmp_path):
    real = tmp_path / "elsewhere.env"
    friday.env_file.rename(real)
    real.chmod(0o644)
    friday.env_file.symlink_to(real)
    assert friday.brain(NEW_KEY)[0] == 0
    assert friday.env_file.is_symlink()
    assert friday.stored() == NEW_KEY
    assert stat.S_IMODE(real.stat().st_mode) == 0o600
    friday.env_file.unlink()
    real.rename(friday.env_file)


def test_a_planted_temporary_link_is_not_followed(tmp_path):
    path, victim = tmp_path / "env", tmp_path / "victim"
    path.write_text("K=old\n")
    victim.write_text("mine")
    (tmp_path / "env.friday-new").symlink_to(victim)
    friday_brain.store_value(path, "K", "new")
    assert victim.read_text() == "mine" and path.read_text() == "K=new\n"


STEPS = ["fchmod", "fsync", "replace"]


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("error", [OSError(28, "No space left"), KeyboardInterrupt()])
def test_whatever_stops_the_write_leaves_the_old_file_whole(friday, monkeypatch, step, error):
    before = friday.env_file.read_bytes()

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(friday_brain.os, step, fail)
    code, output = friday.brain(NEW_KEY)
    monkeypatch.undo()
    assert friday.env_file.read_bytes() == before
    assert "setup_brain" not in friday.mac.events
    if isinstance(error, OSError):
        assert code == friday_brain.ENV_FILE_FAILED
        assert "ayar dosyası olduğu gibi duruyor" in output
    else:
        assert code == friday_start.INTERRUPTED


def test_the_new_file_is_never_readable_by_others(tmp_path, monkeypatch):
    path = tmp_path / "env"
    path.write_text("K=old\n")
    modes = []
    original = os.open

    def spy(name, flags, mode=0o777, **kwargs):
        descriptor = original(name, flags, mode, **kwargs)
        if str(name).endswith(".friday-new"):
            modes.append(stat.S_IMODE(os.fstat(descriptor).st_mode))
        return descriptor

    monkeypatch.setattr(friday_brain.os, "open", spy)
    old = os.umask(0)
    try:
        friday_brain.store_value(path, "K", "new")
    finally:
        os.umask(old)
    assert modes == [0o600]


def test_another_entry_on_the_same_line_is_refused():
    with pytest.raises(OSError):
        friday_brain.with_value("K='a' B=2\nK=3\n", "K", "new")


# --- the services and the end


def test_an_unhealthy_web_leaves_the_others_and_the_setup_alone(friday):
    friday.mac.web_becomes_healthy = False
    code, output = friday.brain(NEW_KEY)
    assert code == friday_start.WEB_UNHEALTHY
    assert "setup_brain" not in friday.mac.events
    assert not friday.mac.ran("compose -p", "worker")
    assert "yine `make friday-brain` yaz" in output


@pytest.mark.parametrize(
    ("setup_exit", "code"),
    [(1, friday_brain.NOT_CONNECTED), (127, friday_brain.NOT_CONNECTED), (130, 130)],
)
def test_an_unfinished_setup_is_not_called_connected(friday, setup_exit, code):
    friday.mac.setup_exit = setup_exit
    got, output = friday.brain("")
    assert got == code
    assert "Beyin bağlı." not in output
    if setup_exit != 130:
        assert "Sıradaki adım: onu düzelt, sonra yine `make friday-brain` yaz." in output


def test_without_a_paired_browser_that_is_the_next_step(friday):
    friday.mac.pairing["browsers"] = 0
    code, output = friday.brain("")
    assert code == 0 and "Beyin bağlı." in output
    last = "Sıradaki adım: tarayıcını eşleştirmek için `make friday-pair` yaz."
    assert output.splitlines()[-1] == last

    friday.mac.setup_exit = 1  # what is missing in the brain comes first
    assert "friday-pair" not in friday.brain("")[1]


def test_without_a_web_page_friday_is_started_before_the_browser_is_paired(friday):
    friday.run("stop")
    friday.mac.pairing["browsers"] = 0
    code, output = friday.brain("")
    assert code == 0
    assert output.splitlines()[-1] == (
        "Sıradaki adım: önce `make friday`, o bitince tarayıcını eşleştirmek için "
        "`make friday-pair` yaz."
    )


def test_a_browser_check_without_an_answer_does_not_spoil_the_success(friday):
    friday.mac.manage_answers = {"pairing_status": Result(1, b"", b"error")}
    code, output = friday.brain("")
    assert code == 0
    assert output.splitlines()[-1] == "Sıradaki adım: `make friday` yaz ve Friday'e bir soru sor."


def test_the_compose_files_friday_runs_with_are_kept(friday):
    folder = friday.repo.resolve() / "deploy/docker"
    files = [folder / "compose.yml", folder / "compose.mine.yml"]
    files[1].write_text("services: {}\n")
    for row in friday.mac.containers.values():
        row["files"] = files
    assert friday.brain("")[0] == 0
    for command in (*friday.mac.ran("compose", " up "), " ".join(friday.mac.setups[0])):
        assert f"-f {files[0]} -f {files[1]} " in command
        assert "compose.local-tls.yml" not in command


def test_another_checkouts_stack_is_left_alone(friday, tmp_path):
    other = tmp_path / "other/deploy/docker"
    other.mkdir(parents=True)
    (other / "compose.yml").write_text("")
    for row in friday.mac.containers.values():
        row["folder"] = other
    code, _ = friday.brain(NEW_KEY)
    assert code == friday_start.OTHER_INSTALL
    assert friday.mac.events == [] and friday.stored() == BRAIN_KEY_VALUE


def test_compose_files_from_elsewhere_are_not_used(friday, tmp_path):
    stray = tmp_path / "compose.yml"
    stray.write_text("services: {}\n")
    friday.mac.containers["web"]["files"] = [stray]
    code, _ = friday.brain(NEW_KEY)
    assert code == friday_start.OTHER_INSTALL and friday.mac.events == []


def test_ctrl_c_at_the_key_changes_nothing(friday):
    before = friday.env_file.read_bytes()
    code, _ = friday.brain(KeyboardInterrupt())
    assert code == friday_start.INTERRUPTED
    assert friday.env_file.read_bytes() == before and friday.mac.events == ["ask key"]


def test_an_unexpected_error_does_not_quote_the_key(friday, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError(f"cannot store {NEW_KEY}")

    monkeypatch.setattr(friday_brain, "store_value", broken)
    code, output = friday.brain(NEW_KEY)
    assert code == friday_start.UNEXPECTED and "RuntimeError" in output
    assert "Traceback" in friday.log()  # the closing check looks for the key in it


def test_a_storage_error_carries_no_value(tmp_path):
    path = tmp_path / "missing"
    with pytest.raises(OSError) as caught:
        friday_brain.store_value(path, "K", NEW_KEY)
    assert NEW_KEY not in "".join(traceback.format_exception(caught.value))


def test_it_does_not_run_next_to_make_friday(friday, monkeypatch):
    lock = friday.home / "Library/Application Support/Friday/start/lock"
    with open(lock, "w") as other:
        friday_start.fcntl.flock(other, friday_start.fcntl.LOCK_EX)
        code, output = friday.brain(NEW_KEY)
    assert code == friday_start.ALREADY_RUNNING
    assert "Friday'in bir komutu başka bir pencerede zaten çalışıyor." in output
    assert friday.stored() == BRAIN_KEY_VALUE


def test_other_secrets_of_the_env_file_stay_where_they_are(friday):
    friday.brain(NEW_KEY)
    values = friday_start.read_env(friday.env_file)
    assert (values["POSTGRES_PASSWORD"], values["VOICE_API_KEY"]) == (DB_SECRET, VOICE_KEY)


def test_the_temporary_name_is_ignored_by_git():
    ignored = (SCRIPT.parents[2] / ".gitignore").read_text().splitlines()
    assert ".env.friday-new" in ignored
