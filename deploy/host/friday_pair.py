"""`make friday-pair`: pair a browser on this Mac with a one-time code.

    python3 -I deploy/host/friday_pair.py

Phase 23 brief, D8; runbook docs/runbooks/friday-start.md. It asks the running
Friday for a pairing code (`manage.py issue_pairing_code`, whose rules, limits
and audit entry stay as they are), shows it once and opens /enroll.

Standard library only, on macOS's own Python 3.9. The machine, the compose
helpers, the log and the endings are friday_start.py's.

Rules this file keeps:
- the code appears in the owner's terminal and nowhere else: not in the log, a
  file, a command line or the address that is opened;
- it starts, stops and changes nothing; if Friday is not running it says so.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# `python3 -I` leaves the script's own folder out of the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

import friday_start  # noqa: E402
from friday_start import API_PORT, NEEDS_START, NO_TERMINAL, UI_URL, WEB, Stop  # noqa: E402

# Exit codes next to friday_start.py's and friday_brain.py's.
NO_OWNER = 25
NO_CODE = 26

ENROLL_URL = f"{UI_URL}/enroll"
# accounts/devices.py's two kinds of code and how long each lives.
PIN = re.compile(r"[0-9]{8}")
STRONG = re.compile(r"[A-Z2-7]{4}(?:-[A-Z2-7]{1,4}){6,15}")
PIN_MINUTES = 5
STRONG_MINUTES = 30


class Pair(friday_start.Friday):
    command = "make friday-pair"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.shown = set()

    def secrets(self):
        # Nothing here logs the code; this keeps an unforeseen error from it too.
        return super().secrets() | self.shown

    def pair(self):
        if not self.host.is_terminal():
            raise Stop(
                NO_TERMINAL,
                "Bu komut kodu yalnızca Terminal penceresinde gösterir.",
                f"Terminal'i aç, Friday klasöründe `{self.command}` yaz.",
            )
        self.require_friday()
        self.say("Eşleştirme kodu hazırlanıyor (birkaç saniye)")
        status = self.pairing_status()
        if status is None:
            raise self._no_code()
        if not status["owner"]:
            raise Stop(
                NO_OWNER,
                "Friday'in sahibi henüz tanımlı değil; kod oluşturamadım.",
                'docs/runbooks/friday-start.md rehberindeki "No owner yet" bölümünü uygula.',
            )
        code, minutes = self.new_code(pin=status["local_pin"])

        self.say("")
        self.say(f"  Eşleştirme kodun: {code}")
        self.say("")
        self.say(f"  Adres: {ENROLL_URL} (şimdi tarayıcında açılıyor)")
        self.say(f"  Kod {minutes} dakika geçerli ve yalnızca bir kez kullanılır.")
        self.say("  Kodu kimseyle paylaşma; onu giren kişi Friday'i senin gibi kullanabilir.")
        if status["browsers"]:
            self.say("  Sayfa kod istemeden açılırsa o tarayıcı zaten eşleşmiş demektir;")
            self.say("  bu kodu, eşleştirmek istediğin öbür tarayıcıda aynı adrese gir.")
        self.say("")
        self.do("open", ENROLL_URL)
        self.say("Sıradaki adım: kodu açılan sayfadaki “Eşleştirme kodu” kutusuna yaz.")
        return friday_start.OK

    def require_friday(self):
        """The main server and the web page both answer, or Stop."""
        if self.docker_ready():
            containers = self.containers()
            self.refuse_other_install(containers, check_files=False)
            self.use_files_of(containers)
            web = next((row for row in containers if row.service == WEB), None)
            if (
                web is not None
                and (web.status, web.health) == ("running", "healthy")
                and self.host.http_status(API_PORT, "/healthz") == 200
                and self.ui_answers()
            ):
                return
        raise Stop(
            NEEDS_START,
            "Friday şu an çalışmıyor ya da henüz tam açılmadı.",
            f"Önce `make friday`, o bitince yine `{self.command}` yaz.",
        )

    def new_code(self, pin):
        """(the code as it is shown, how many minutes it lives). The short PIN
        where the server takes one from this Mac, else the strong code."""
        kind = () if pin else ("--strong",)
        # `ask`, not `do`: the output is the code and must not be logged.
        result = self.ask(*self.manage("issue_pairing_code", "--plain", *kind), timeout=60)
        code = (result.out.decode("utf-8", "replace").split() or [""])[-1]
        if result.code or not (PIN if pin else STRONG).fullmatch(code):
            self.log(f"issue_pairing_code: no code, exit {result.code}")
            raise self._no_code()
        shown = f"{code[:4]} {code[4:]}" if pin else code
        self.shown = {code, shown}
        return shown, PIN_MINUTES if pin else STRONG_MINUTES

    def _no_code(self):
        return Stop(
            NO_CODE,
            "Friday yanıt vermedi; kod alamadım.",
            f"`make friday` yaz, o bitince yine `{self.command}` yaz.",
        )


def main(host=None, repo=None, home=None, applications=None, write=None):
    pair = Pair(
        repo or Path(__file__).resolve().parents[2],
        home or Path.home(),
        host or friday_start.Host(),
        applications=applications,
        write=write,
    )
    return friday_start.finish(pair, pair.pair)


if __name__ == "__main__":
    friday_start.run_as_program(main)
