"""`make friday-brain`: connect Friday's brain, or change its monthly limit.

    python3 -I deploy/host/friday_brain.py

Phase 23 brief, D6; runbook docs/runbooks/friday-brain.md. It asks for the
OpenRouter key, stores it in deploy/docker/.env, recreates the services that
read it and hands over to `manage.py setup_brain`, which asks for the limit and
for the owner's consent.

Standard library only, on macOS's own Python 3.9. The machine, the env file
reader, the redaction, the compose helpers and the endings are friday_start.py's.

Rules this file keeps:
- the key is typed by the owner in this terminal and goes into the env file,
  nowhere else: not on a command line, not in the output, the log, an error or
  another process's environment;
- the env file is replaced in one rename at mode 0600; until then the old one is
  untouched, and no other line of it changes;
- `web` restarts first and must be healthy before the others are recreated;
- containers keep the compose files they were created with, and no volume is
  ever touched.
"""

from __future__ import annotations

import getpass
import os
import re
import stat
import subprocess
import sys
import termios
import warnings
from pathlib import Path

# `python3 -I` leaves the script's own folder out of the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

import friday_start  # noqa: E402
from friday_start import BACKGROUND, BRAIN_KEY, WEB, Stop  # noqa: E402

# Exit codes next to friday_start.py's.
NO_TERMINAL = 20
NO_KEY = 21
ENV_FILE_FAILED = 22
NOT_CONNECTED = 23
NEEDS_START = 24
# setup_brain's: every model was tried, something is still missing.
TRIED = 3

# In the state file: a key was typed and the models have not all been tried with
# it since.
TRIAL_PENDING = "brain_trial_pending"

KEYS_PAGE = "https://openrouter.ai/keys"
TRIES = 3
# The shape only: printable ASCII without a space. Quotes and backslashes are
# never in a real key and would need escaping in the env file.
KEY_SHAPE = re.compile(r"sk-or-(?:(?!['\"\\`])[!-~]){8,500}")
# Written as it is; anything else goes between single quotes.
PLAIN_VALUE = re.compile(r"[A-Za-z0-9_.-]+")


class Host(friday_start.Host):
    """The machine, plus the terminal the owner sits at."""

    def is_terminal(self):
        return sys.stdin.isatty() and sys.stdout.isatty()

    def read_hidden(self, prompt):
        """One line typed without echo, or None if the echo cannot be hidden
        (`getpass` would then warn and read it visibly)."""
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                return getpass.getpass(prompt)
            except (getpass.GetPassWarning, EOFError, OSError, termios.error):
                return None

    def interact(self, args):
        """Run a command that talks to the owner in this terminal. Its exit
        code; its output is seen, never kept."""
        try:
            return subprocess.call([str(arg) for arg in args], env=self.env)
        except OSError:
            return 127


def with_value(text, name, value):
    """The env file `text` with `name` set to `value` and every other
    character as it was. Of several entries the last one counts (as in
    Compose), so that one is set and the earlier ones go."""
    written = value if PLAIN_VALUE.fullmatch(value) else f"'{value}'"
    entries = [entry for entry in friday_start.env_entries(text) if entry[0] == name]
    if not entries:
        newline = "" if not text or text.endswith("\n") else "\n"
        return f"{text}{newline}{name}={written}\n"
    _, _, start, end, _ = entries.pop()
    if text[start:end].startswith("#"):  # `NAME=  # note`: the note stays
        end, written = start, f"{written} "
    text = text[:start] + written + text[end:]
    for _, begin, _, end, _ in reversed(entries):
        begin = text.rfind("\n", 0, begin) + 1  # an `export` in front goes too
        rest, newline, after = text[end:].partition("\n")
        if not newline or rest.split("#")[0].strip():
            raise OSError("another entry shares the line")
        text = text[:begin] + after
    return text


def store_value(path, name, value):
    """Set one value of the env file at `path` in a single rename. A link stays
    a link: the file it names is the one replaced."""
    path = Path(os.path.realpath(path))
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid():
        raise OSError("not a file of this user")
    # Unknown bytes survive the round trip, and so do line ends.
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as stream:
        text = with_value(stream.read(), name, value)
    if friday_start.parse_env(text).get(name) != value:
        raise OSError("the value would not read back")

    temporary = path.with_name(f"{path.name}.friday-new")
    try:
        os.unlink(temporary)  # left by a power cut
    except FileNotFoundError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with open(
            descriptor, "w", encoding="utf-8", errors="surrogateescape", newline=""
        ) as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


class Brain(friday_start.Friday):
    command = "make friday-brain"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.env_file = self.docker_dir / ".env"
        self.typed = set()
        # Compose prefers this over the file, which would bring an old key back.
        outside = self.host.env.pop(BRAIN_KEY, "")
        self.outside_key = bool(outside)
        if outside:
            self.typed.add(outside)

    def secrets(self):
        shortest = friday_start.SHORTEST_REDACTED
        return super().secrets() | {value for value in self.typed if len(value) >= shortest}

    def connect(self):
        if not self.host.is_terminal():
            raise Stop(
                NO_TERMINAL,
                "Bu komut anahtarı ve onayı senden ister; yalnızca Terminal'de çalışır.",
                f"Terminal'i aç, Friday klasöründe `{self.command}` yaz.",
            )
        self.say("1/4 Bilgisayar kontrol ediliyor")
        self.docker_step()
        containers = self.containers()
        self.refuse_other_install(containers, check_files=False)
        self.use_files_of(containers)
        self.secrets_step()

        self.say("2/4 OpenRouter anahtarı")
        # Also after a run that stored a key and stopped before its trial.
        changed = self.key_step() or self.state.get(TRIAL_PENDING) is True

        self.say("3/4 Friday'in çekirdeği bu ayarla açılıyor (bir iki dakika sürebilir)")
        self.services_step(changed)
        self.migrations_step()

        self.say("4/4 Beyin ayarları")
        self.say("")
        return self.setup_step(changed)

    def use_files_of(self, containers):
        """Keep the mode Friday runs in: the compose files `web` was made with."""
        web = next((row for row in containers if row.service == WEB), None)
        names = [Path(name) for name in web.files.split(",") if name] if web else []
        if not names:
            return
        for path in names:
            if not path.is_file() or not friday_start.same_folder(path.parent, self.docker_dir):
                raise Stop(
                    friday_start.OTHER_INSTALL,
                    "Friday'in çalışan düzeni bu klasördeki dosyalarla kurulmamış; dokunmadım.",
                    "`make friday-stop`, sonra `make friday` yaz; ardından bu komutu yinele.",
                )
        self.compose_files = names

    # --- the key

    def key_step(self):
        """True when a new key was stored."""
        if self.outside_key:
            self.notice(
                f"Bu pencerede {BRAIN_KEY} adında bir ortam değişkeni var; onu kullanmıyorum."
            )
        stored = friday_start.brain_key(friday_start.read_env(self.env_file))
        if stored:
            self.say("  Kayıtlı bir anahtar var. Onu kullanmak için yalnızca Enter'a bas;")
            self.say("  değiştirmek için yenisini yapıştır. Yazdığın görünmez.")
        else:
            self.say(f"  Anahtarı {KEYS_PAGE} sayfasında oluştur, kopyala,")
            self.say("  buraya yapıştır ve Enter'a bas. Yazdığın görünmez.")
        key = self.ask_key(bool(stored))
        if not key or key == stored:
            self.say("  Kayıtlı anahtar kullanılıyor.")
            return False
        saved = False
        try:
            self.stamp(TRIAL_PENDING, True)  # first: a stop in between costs one more trial
            store_value(self.env_file, BRAIN_KEY, key)
            saved = True
        except (OSError, UnicodeError):
            pass  # not the error itself: it could quote what was being written
        if not saved:
            raise Stop(
                ENV_FILE_FAILED,
                "Anahtar kaydedilemedi; ayar dosyası olduğu gibi duruyor.",
                f"Şu dosyanın senin olduğuna ve diskte yer olduğuna bak: {self.env_file}",
            )
        self.say("  Anahtar kaydedildi (yalnızca bu Mac'teki ayar dosyasına).")
        return True

    def ask_key(self, has_one):
        for _ in range(TRIES):
            key = self.host.read_hidden("  Anahtar: ")
            if key is None:
                raise Stop(
                    NO_TERMINAL,
                    "Bu pencerede yazılanı gizleyemiyorum; anahtarı istemedim.",
                    f"Mac'in kendi Terminal uygulamasında `{self.command}` yaz.",
                )
            key = key.strip()
            if not key and has_one:
                return ""
            if key:
                self.typed.add(key)
            if KEY_SHAPE.fullmatch(key):
                return key
            self.say(
                "  Bu bir OpenRouter anahtarı değil: `sk-or-` ile başlar, içinde boşluk olmaz."
                if key
                else "  Bir şey girilmedi."
            )
        raise Stop(
            NO_KEY,
            "Geçerli bir anahtar girilmedi; hiçbir şey değişmedi.",
            f"{KEYS_PAGE} sayfasında bir anahtar oluştur, sonra yine `{self.command}` yaz.",
        )

    # --- the services

    def services_step(self, changed):
        """`web` first, as after a new version (D8). Compose recreates a service
        whose environment changed by itself; with a new key that is forced."""
        force = ("--force-recreate",) if changed else ()
        if self.compose("up", "-d", *force, WEB).code:
            raise self._containers_failed("Ana sunucu başlatılamadı.")
        self.require_web()
        if self.compose("up", "-d", *force, *BACKGROUND).code:
            raise self._containers_failed("Yardımcı servisler başlatılamadı.")
        if not self.wait(self._background_ready, 240):
            raise self._containers_failed("Yardımcı servisler zamanında hazır olmadı.")

    def migrations_step(self):
        """`web` migrates when it starts. With a kept key it was not restarted, so
        a new version may still wait for that; `make friday` does it in order."""
        check = ("uv", "run", "python", "manage.py", "migrate", "--plan", "--check")
        result = self.do(*self.compose_command("exec", "-T", WEB, *check), timeout=120)
        # Only the plan itself says that migrations wait; a database or container
        # that does not answer ends with 1 as well.
        if result.code and b"Planned operations" not in result.out:
            raise self._containers_failed("Friday'in veritabanı kontrol edilemedi.")
        if result.code:
            raise Stop(
                NEEDS_START,
                "Friday'in yeni sürümü henüz tam açılmamış; beyin ayarlarına başlamadım.",
                f"Önce `make friday`, o bitince yine `{self.command}` yaz.",
            )

    def setup_step(self, changed):
        """`manage.py setup_brain` in `web`, in this terminal."""
        command = ("uv", "run", "python", "manage.py", "setup_brain")
        code = self.host.interact(
            self.compose_command("exec", WEB, *command, *(("--new-key",) if changed else ()))
        )
        self.log(f"$ setup_brain\nexit {code}")
        if code == friday_start.INTERRUPTED:
            raise KeyboardInterrupt
        if code in (friday_start.OK, TRIED):
            self.stamp(TRIAL_PENDING, False)
        self.say("")
        if code:
            self.say("Beyin kurulumu tamamlanmadı; eksik olan yukarıda yazıyor.")
            self.say(f"Sıradaki adım: onu düzelt, sonra yine `{self.command}` yaz.")
            return NOT_CONNECTED
        self.say("Beyin bağlı.")
        self.say("Sıradaki adım: `make friday` yaz ve Friday'e bir soru sor.")
        return friday_start.OK


def main(host=None, repo=None, home=None, applications=None, write=None):
    brain = Brain(
        repo or Path(__file__).resolve().parents[2],
        home or Path.home(),
        host or Host(),
        applications=applications,
        write=write,
    )
    return friday_start.finish(brain, brain.connect)


if __name__ == "__main__":
    friday_start.run_as_program(main)
