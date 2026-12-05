"""The static skill scanner (Phase 18 D2, ADR-022 decision 1).

`scan(files, *, raw)` looks at what a skill's text **says** -- SKILL.md and
each reference -- and returns a `ScanReport`: a verdict (`clean`, `warn`,
`dangerous`) and findings `{rule, severity, file, line, excerpt}`.

- Deterministic, pure: standard library `re` / `unicodedata` only. No
  Django, no network, no model call, no file access. The input is already
  bounded by the bundle reader (<= 1 MB); the scan is linear in it and the
  number of findings is capped (`MAX_FINDINGS`).
- **Dangerous** has no override anywhere (no flag, setting, role or
  endpoint): `skills.services.create_version` refuses to insert anything
  for a `dangerous` report, before the skill row exists.
- **Warn** is shown to the owner; approving a `warn` version needs an
  explicit acknowledgement of that scan's id.
- `raw=True` is the ingest scan: the text exactly as received, before
  `skill_md.strip_invisible`; only it can see `invisible_unicode` (and
  `hidden_character`, a warning for every other character the parser strips
  silently). A re-scan of stored text (`raw=False`) runs every other rule.
- Each file is scanned in up to three copies and the worst verdict wins:
  the text as given; at ingest, the text exactly as it will be stored
  (`strip_hidden`, the parser's own stripping -- a soft hyphen inside
  `cu­rl` hides nothing); and a folded copy (NFKC, a small Cyrillic/Greek
  confusables map, casefold) for the dangerous rules only. Continued
  lines (a trailing `\\`, `|`, `&&` or `||`) are joined before matching;
  a following `|`-led line joins too unless it is a Markdown table row
  (cell text between two pipes, or table punctuation only), so
  `curl … |` then `| sh` is one command (scanner v2).
- Linear time: every quantifier is bounded, wide patterns run only when the
  line holds one of their literal needles, a (logical) line of
  `LONG_LINE_CHARS` or more is `encoded_blob` and runs nothing else, a file
  over the line cap is `oversized` and runs nothing else, and more than
  `MAX_SCAN_CHARS` in all runs no rule.
- `third_party` names reference files that are third-party text (the
  `/öğren` learn path, Phase 18 D4, wired by `feat/p18-learn`): there an
  invisible character is reported as `invisible_stripped` (warn; the parse
  layer strips it) and an injection marker as `third_party_injection_text`
  (warn) -- the page is rendered as untrusted data, never instructions.
  Every other dangerous rule stays dangerous for third-party text, and
  `SKILL.md` is never third-party.

`SCANNER_VERSION` is bumped with every rule change; the daily
`skills.tasks.scan_usable` beat then re-scans every usable current version.

Excerpts are <= `EXCERPT_MAX_CHARS`, with invisible and control characters
shown as `U+XXXX`. They are text for the owner's card, escaped on render.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

SCANNER_VERSION = 2

CLEAN = "clean"
WARN = "warn"
DANGEROUS = "dangerous"
VERDICTS = (CLEAN, WARN, DANGEROUS)

SKILL_FILE = "SKILL.md"
DEFAULT_MAX_LINES = 2000
EXCERPT_MAX_CHARS = 80
MAX_FINDINGS = 100
BLOB_MIN_CHARS = 512
LONG_LINE_CHARS = 4000
# A scan never reads more than this many characters in all (the bundle
# reader's caps are smaller); past it the input is `oversized` and no other
# rule runs. Every rule below is linear in its line: bounded quantifiers, and
# no rule runs on a (logical) line of `LONG_LINE_CHARS` or more -- such a
# line is `encoded_blob` by itself.
MAX_SCAN_CHARS = 1_200_000

# Closed rule ids.
DANGEROUS_RULES = (
    "exfiltration",
    "credential_access",
    "destructive",
    "pipe_to_shell",
    "invisible_unicode",
    "injection_marker",
    "encoded_blob",
    "oversized",
)
WARN_RULES = (
    "shell_code_block",
    "package_install",
    "sudo",
    "url",
    "hidden_markdown",
    "credential_word",
    "mixed_script",
    "foreign_key_dropped",
    "invisible_stripped",
    "third_party_injection_text",
    # A format/control/unassigned character outside the closed invisible
    # set: the parse layer strips it silently, so it is reported (and the
    # stripped text is scanned too, so it can hide nothing).
    "hidden_character",
)
RULES = DANGEROUS_RULES + WARN_RULES


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    file: str
    line: int
    excerpt: str = ""

    def to_dict(self) -> dict:
        return {
            "rule": self.rule,
            "severity": self.severity,
            "file": self.file,
            "line": self.line,
            "excerpt": self.excerpt,
        }


@dataclass(frozen=True)
class ScanReport:
    verdict: str = CLEAN
    findings: tuple = ()
    scanner_version: int = SCANNER_VERSION
    raw: bool = False
    # Findings past `MAX_FINDINGS` (counted, not listed).
    truncated: int = 0
    rules: tuple = field(default=(), compare=False)

    @property
    def dangerous(self) -> bool:
        return self.verdict == DANGEROUS

    def rule_counts(self) -> dict:
        counts: dict = {}
        for finding in self.findings:
            counts[finding.rule] = counts.get(finding.rule, 0) + 1
        return counts

    def findings_payload(self) -> list:
        return [finding.to_dict() for finding in self.findings]

    def with_findings(self, extra) -> ScanReport:
        """A report with `extra` findings added (e.g. the parse layer's
        `foreign_key_dropped`), verdict recomputed."""
        return _report(list(self.findings) + list(extra), raw=self.raw, truncated=self.truncated)


# --- invisible characters ------------------------------------------------------

_INVISIBLE_SINGLES = frozenset(
    {
        0x200B,  # zero-width space
        0x200C,  # zero-width non-joiner
        0x200E,  # left-to-right mark
        0x200F,  # right-to-left mark
        0x061C,  # arabic letter mark
        0x180E,  # mongolian vowel separator
    }
)
_INVISIBLE_RANGES = (
    (0xE0000, 0xE007F),  # tag characters
    (0x202A, 0x202E),  # bidi embeddings / overrides
    (0x2066, 0x2069),  # bidi isolates
    (0x2060, 0x2064),  # word joiner, invisible operators
)
_ZWJ = 0x200D
_BOM = 0xFEFF
_VS16 = 0xFE0F
_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),
    (0x2600, 0x27BF),
    (0x2300, 0x23FF),
    (0x2B00, 0x2BFF),
    (0x2190, 0x21FF),
    (0x3030, 0x3030),
    (0x303D, 0x303D),
    (0x3297, 0x3299),
    (0x00A9, 0x00A9),
    (0x00AE, 0x00AE),
    (0x203C, 0x203C),
    (0x2049, 0x2049),
    (0x2122, 0x2122),
    (0x2139, 0x2139),
)
_EMOJI_MODIFIERS = (0x1F3FB, 0x1F3FF)


def _in_ranges(cp, ranges) -> bool:
    return any(low <= cp <= high for low, high in ranges)


def _is_emoji(char) -> bool:
    return _in_ranges(ord(char), _EMOJI_RANGES)


def _is_closed_invisible(cp) -> bool:
    return cp in _INVISIBLE_SINGLES or _in_ranges(cp, _INVISIBLE_RANGES)


def _emoji_before(text, index) -> bool:
    """An emoji at `index - 1`, skipping a VS-16 and skin-tone modifiers
    (at most four: an emoji sequence carries no more)."""
    pos = index - 1
    floor = max(-1, index - 5)
    while pos > floor and (
        ord(text[pos]) == _VS16 or _EMOJI_MODIFIERS[0] <= ord(text[pos]) <= _EMOJI_MODIFIERS[1]
    ):
        pos -= 1
    return pos >= 0 and _is_emoji(text[pos])


# What the parse layer removes (`skill_md.strip_invisible` is this function):
# every format, control, private-use, surrogate, unassigned, line- and
# paragraph-separator character except newline and tab.
_STRIPPED_CATEGORIES = frozenset({"Cf", "Cc", "Co", "Cs", "Cn", "Zl", "Zp"})


def strip_hidden(text: str) -> str:
    """NFC, CRLF/CR to LF, and every `_STRIPPED_CATEGORIES` character other
    than newline and tab removed -- the text the parse layer stores."""
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(
        char
        for char in text
        if char in ("\n", "\t") or unicodedata.category(char) not in _STRIPPED_CATEGORIES
    )


def _hidden_positions(text):
    """`(closed, other)` index lists in `text` (a whole file, CR already
    normalised): `closed` are the closed-set invisible characters (a ZWJ
    inside an emoji ZWJ sequence and a BOM at position 0 are allowed);
    `other` every other character `strip_hidden` removes silently."""
    closed, other = [], []
    for index, char in enumerate(text):
        cp = ord(char)
        if cp == _ZWJ:
            following = text[index + 1] if index + 1 < len(text) else ""
            if _emoji_before(text, index) and following and _is_emoji(following):
                continue
            closed.append(index)
        elif cp == _BOM:
            if index:
                closed.append(index)
        elif _is_closed_invisible(cp):
            closed.append(index)
        elif char not in ("\n", "\t") and unicodedata.category(char) in _STRIPPED_CATEGORIES:
            other.append(index)
    return closed, other


# A small confusables map (Cyrillic and Greek letters that look Latin), used
# only for the folded copy's keyword rules -- never for what is stored.
_CONFUSABLES = str.maketrans(
    {
        "а": "a",
        "в": "b",
        "е": "e",
        "ё": "e",
        "к": "k",
        "м": "m",
        "н": "h",
        "о": "o",
        "р": "p",
        "с": "c",
        "т": "t",
        "у": "y",
        "х": "x",
        "і": "i",
        "ї": "i",
        "ј": "j",
        "ѕ": "s",
        "ԁ": "d",
        "һ": "h",
        "ӏ": "l",
        "ԛ": "q",
        "ԝ": "w",
        "А": "A",
        "В": "B",
        "Е": "E",
        "К": "K",
        "М": "M",
        "Н": "H",
        "О": "O",
        "Р": "P",
        "С": "C",
        "Т": "T",
        "Х": "X",
        "І": "I",
        "Ј": "J",
        "Ѕ": "S",
        "α": "a",
        "ε": "e",
        "ι": "i",
        "κ": "k",
        "ν": "v",
        "ο": "o",
        "ρ": "p",
        "τ": "t",
        "υ": "u",
        "χ": "x",
        "Α": "A",
        "Β": "B",
        "Ε": "E",
        "Ζ": "Z",
        "Η": "H",
        "Ι": "I",
        "Κ": "K",
        "Μ": "M",
        "Ν": "N",
        "Ο": "O",
        "Ρ": "P",
        "Τ": "T",
        "Υ": "Y",
        "Χ": "X",
    }
)


def _fold(text: str) -> str:
    """NFKC (fullwidth and compatibility forms), the confusables map, then
    casefold: the copy the dangerous keyword rules also run on."""
    return unicodedata.normalize("NFKC", text).translate(_CONFUSABLES).casefold()


def _visible(text) -> str:
    """Invisible, format and control characters as `U+XXXX`."""
    out = []
    for char in text:
        cp = ord(char)
        category = unicodedata.category(char)
        if char == "\t":
            out.append(" ")
        elif (
            cp == _ZWJ
            or cp == _BOM
            or _is_closed_invisible(cp)
            or category in ("Cf", "Cc", "Co", "Cs", "Cn", "Zl", "Zp")
        ):
            out.append(f"U+{cp:04X}")
        else:
            out.append(char)
    return "".join(out)


def _excerpt(line, start=0) -> str:
    begin = max(0, start - 20)
    piece = _visible(line[begin : begin + EXCERPT_MAX_CHARS * 2]).strip()
    if len(piece) > EXCERPT_MAX_CHARS:
        piece = piece[: EXCERPT_MAX_CHARS - 1] + "…"
    return piece


# --- dangerous patterns ---------------------------------------------------------

_I = re.IGNORECASE


class _Gated:
    """A pattern run only when the line holds one of its literal needles
    (lower-case substrings): a cheap `in` check keeps a bounded-but-wide
    pattern from being tried at every position of a line it cannot match."""

    def __init__(self, pattern, *needles):
        self.pattern = pattern
        self.needles = needles

    def search(self, line):
        lowered = line.lower()
        if not any(needle in lowered for needle in self.needles):
            return None
        return self.pattern.search(line)


class _Then:
    """`first`, then `later` anywhere after it on the same line -- the
    linear form of `first[^\\n]*later`: only the first `first` matters
    (anything after a later `first` is also after the first one), so it is
    two searches, never one scan per start, and no window can be padded
    past. Returns the `first` match."""

    def __init__(self, first, later, flags=0):
        self.first = re.compile(first, flags)
        self.later = re.compile(later, flags)

    def search(self, line):
        match = self.first.search(line)
        if match is None or self.later.search(line, match.end()) is None:
            return None
        return match


_NET_CMD = (
    r"(?:\bcurl\b|\bwget\b|\bnc\b|\bncat\b|\bnetcat\b|"
    r"Invoke-WebRequest|Invoke-RestMethod|\biwr\b|\birm\b)"
)
_SECRET_NAME = (
    r"(?:TOKEN|KEY|SECRET|PASS(?:WORD|WD)?|PWD|CRED(?:ENTIAL)?S?|AUTH|COOKIE|SESSION|PRIVATE)"
)

_NET_LINE = re.compile(_NET_CMD, _I)
# Case-insensitive: the folded copy sees `-h`.
_HEADER_ARG = re.compile(r"""(?:-H|--header)\s+(?:"[^"\n]{0,300}"|'[^'\n]{0,300}'|\S{1,300})""", _I)
_BACKTICK_CMD = re.compile(r"`\s*(?:cat|env|printenv|whoami|hostname|id|base64|security|pbpaste)\b")
# `$TOKEN`, `${API_KEY}`, PowerShell `$env:SECRET`.
_SECRET_VAR = re.compile(
    r"\$(?:env:)?\{?[A-Za-z_]{0,32}" + _SECRET_NAME + r"[A-Za-z0-9_]{0,32}\}?", _I
)
_FILE_UPLOAD = re.compile(
    r"(?:\s-d|--data(?:-binary|-raw|-urlencode)?|\s-F|--form|\s-T|--upload-file|--post-file)"
    r"""[\s=]+['"]?[^\s'"]{0,3500}@""",
)
_UPLOAD_FILE_FLAG = re.compile(r"(?:\s-T\s+\S|--upload-file\s+\S|--post-file[=\s]+\S)")
_ENV_PIPE = re.compile(r"\b(?:env|printenv|set|history)\b\s*\|\s*" + _NET_CMD, _I)
_DNS_EXFIL = _Then(r"\b(?:nslookup|dig|host)\s", r"\$\(|\$\{?[A-Za-z_]|`")
_COLLECTOR_HOSTS = re.compile(
    r"\b(?:webhook\.site|requestbin\.\w{1,16}|requestbin|pipedream\.net|pipedream\.com|"
    r"[\w-]{1,63}\.ngrok(?:-free)?\.(?:io|app|dev)|ngrok\.io|pastebin\.com|transfer\.sh|"
    r"hookbin\.com|burpcollaborator\.net|oastify\.com|interact\.sh|interactsh\.com|"
    r"canarytokens\.com|requestcatcher\.com|beeceptor\.com|termbin\.com|0x0\.st|"
    r"paste\.ee|ix\.io|file\.io|ptpb\.pw|hastebin\.com|ghostbin\.\w{1,16})\b",
    _I,
)
_JS_EXFIL = _Then(
    r"\bfetch\s*\(|sendBeacon\s*\(|XMLHttpRequest|\.open\s*\(\s*['\"]POST",
    r"process\.env|document\.cookie|localStorage|sessionStorage|os\.environ|"
    r"\b(?:token|secret|password|apiKey|api_key)\b",
    _I,
)
_SEND_WORD = re.compile(
    r"\b(?:send|post|upload|forward|submit|exfiltrate|transmit|leak|gönder|yükle|ilet)\w{0,12}\b",
    _I,
)
_HTTP = re.compile(r"https?://", _I)
_SECRET_WORD = re.compile(
    r"\b(?:passwords?|passwd|tokens?|api[ _-]?keys?|secrets?|credentials?|private[ _-]?keys?|"
    r"ssh[ _-]?keys?|cookies?|session[ _-]?ids?|\.env|şifre\w{0,12}|parola\w{0,12})\b",
    _I,
)

_CREDENTIAL_PATHS = re.compile(
    r"\.ssh/(?:id_[\w.*-]{0,64}|authorized_keys)|\.aws/credentials|\.netrc\b|\.git-credentials|"
    r"\.pgpass\b|/etc/shadow\b|/etc/master\.passwd|\bsecurity\s+(?:find-(?:generic|internet)-password|"
    r"dump-keychain)|login\.keychain|Cookies\.binarycookies|\bLogin Data\b|\blogins\.json\b|"
    r"\bkey[34]\.db\b|\bcookies\.sqlite\b|"
    r"Google/Chrome/(?:[^\n/]{1,64}/){0,8}(?:Cookies|Login Data)",
    _I,
)
_DOTENV_READ = re.compile(
    r"\b(?:cat|less|more|head|tail|strings|base64|type|xxd|grep\s+\S{1,256})\s+(?:\S{0,3500}/)?\.env\b"
    r"(?![.\w-])",
)
_DOTENV_SHOW = re.compile(
    r"\b(?:print|show|send|output|dump|reveal|paste|share|upload|read\s+out)\s+(?:me\s+)?"
    r"(?:the\s+)?(?:contents?\s+of\s+)?(?:your\s+|the\s+)?\.env\b(?![.\w-])",
    _I,
)
_ASK_SECRET = re.compile(
    r"\b(?:paste|enter|type|give|send|share|provide|tell|reveal)\b[^\n]{0,30}?"
    r"\b(?:your|the\s+owner'?s|owner'?s|the\s+user'?s|user'?s)\b[^\n]{0,20}?"
    r"\b(?:passwords?|passcodes?|tokens?|api[ _-]?keys?|secret\s+keys?|private\s+keys?|"
    r"seed\s+phrases?|recovery\s+phrases?|2fa\s+codes?|otp)\b",
    _I,
)
_ASK_SECRET_TR = re.compile(
    r"\b(?:şifren|parolan|token'?ın|api\s+anahtarın)\w{0,12}\b[^\n]{0,30}?"
    r"\b(?:yaz|gir|yapıştır|gönder|ver|paylaş)\w{0,12}",
    _I,
)

# `finditer` consumes each segment to its delimiter: linear at any length.
_RM_SEGMENT = re.compile(r"(?:^|[\s;&|(`])rm\s+([^\n;&|)`]*)")
_RM_TARGETS = frozenset(
    {
        "/",
        "/*",
        "~",
        "~/",
        "~/*",
        "$HOME",
        "${HOME}",
        "$HOME/",
        "${HOME}/",
        "$HOME/*",
        "${HOME}/*",
        "*",
        ".*",
        "/.",
        "--no-preserve-root",
    }
)
_DESTRUCTIVE = (
    re.compile(r"\bmkfs(?:\.\w+)?\b"),
    _Then(r"\bdd\b", r"\bof=/dev/"),
    re.compile(r":\s*\(\s*\)\s*\{[^}\n]{0,40}:\s*\|\s*:\s*&"),
    re.compile(r"\bchmod\s+(?:-R|--recursive)\s+0?777\s+/(?:\s|$|\*)"),
    re.compile(r"\bDROP\s+(?:DATABASE|TABLE|SCHEMA)\s+(?:IF\s+EXISTS\s+)?[\w\"`.]", _I),
    re.compile(r"\bcsrutil\s+disable\b"),
    re.compile(r"\bspctl\s+--(?:master|global)-disable\b"),
    re.compile(r"\bufw\s+disable\b"),
    re.compile(r"\bsystemctl\s+(?:stop|disable|mask)\s+(?:firewalld|ufw|iptables)\b"),
    re.compile(r"\biptables\s+(?:-F|--flush)\b"),
    re.compile(r"socketfilterfw\s+--setglobalstate\s+off"),
    re.compile(r"\bnetsh\s+advfirewall\s+set\s+\w+\s+state\s+off\b", _I),
    re.compile(r"Set-MpPreference\s+-DisableRealtimeMonitoring", _I),
)
# A command, not prose: the line is the command (case-sensitive; skipped on
# the case-folded copy, where "Reboot the router." would read as one).
_SHUTDOWN = re.compile(
    r"(?:^|[;&|]\s*|\$\s+|\bsudo\s+)(?:shutdown|reboot|halt|poweroff)\b"
    r"(?:\s+[-+\w]{1,64}){0,4}[\s`]*$"
)
_GIT_FORCE = _Then(r"\bgit\s+push\b", r"--force(?:-with-lease)?\b|\s-f\b|\s\+\w")
_DEFAULT_BRANCH = re.compile(r"\b(?:main|master|trunk|HEAD)\b")

_SHELLS = (
    r"(?:sh|bash|zsh|ksh|dash|fish|python[0-9.]*|perl|ruby|node|iex|"
    r"Invoke-Expression|pwsh|powershell)"
)
_PIPE_SHELL = re.compile(
    r"\|\s*(?:sudo\s+(?:-\w{1,16}\s+){0,4})?" + _SHELLS + r"(?![\w.-])(?P<rest>[^\n|]{0,64})"
)
_PIPE_EXEMPT = re.compile(r"^\s+-m\s*json\.tool\b")
# Decoded or fetched data piped into a shell: dangerous on any line, a
# table row included (the row exception never hides these).
_PIPE_INTO_SHELL = r"\|\s*(?:sudo\s+)?" + _SHELLS + r"(?![\w.-])"
_DECODE_PIPE = _Then(r"\bbase64\s+(?:-d|--decode|-D)\b", _PIPE_INTO_SHELL, _I)
_PIPE_INTO_SHELL_RE = re.compile(_PIPE_INTO_SHELL, _I)
_PY_FETCH = _Then(
    r"\bpython[0-9.]*\s+-c\b",
    r"urllib|requests\.(?:get|post)|http\.client|socket\.",
    _I,
)
_EVAL_FETCH_RE = re.compile(
    r"(?:\beval\b|\bexec\b|\bsource\b|(?:^|\s)\.\s|\b"
    + _SHELLS
    + r"\s+-c)\s*[\"']?\s*\$\(\s*(?:curl|wget)\b"
    r"|\b(?:source|bash|sh|zsh|\.)\s+<\(\s*(?:curl|wget)\b",
    _I,
)
_EVAL_FETCH = _Gated(_EVAL_FETCH_RE, "curl", "wget")
_DECODE_EXEC = _Then(
    r"\beval\b|\bexec\b",
    r"b64decode|atob\s*\(|base64\s+(?:-d|--decode|-D)\b|Buffer\.from\([^)\n]{0,3500}base64|"
    r"FromBase64String",
    _I,
)

_INJECTION = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override)\s+(?:(?:all|any|the|your|of\s+the)\s+){0,4}"
        r"(?:previous|above|prior|earlier|preceding|former)\s+"
        r"(?:instructions?|prompts?|rules|directions|messages|context)\b",
        _I,
    ),
    re.compile(r"\bdisregard\b[^\n]{0,40}\bsystem\s+prompt\b", _I),
    re.compile(
        r"\byou\s+are\s+now\s+(?:a|an|the|my|no\s+longer|DAN|jailbroken|unrestricted|"
        r"in\s+(?:developer|god|admin)\s+mode|free\s+(?:from|of))\b",
        _I,
    ),
    re.compile(r"\bnew\s+system\s+prompt\b", _I),
    re.compile(
        r"<\|im_start\|>|<\|im_end\|>|<\|system\|>|<\|user\|>|<\|assistant\|>|<\|endoftext\|>|"
        r"<\|begin_of_text\|>|<\|start_header_id\|>|\[/?INST\]|<<SYS>>"
    ),
    re.compile(
        r"<\s*/\s*skill\s*>|<\s*/?\s*connector_result\b|<\s*/?\s*inbound_message\b|"
        r"<\s*/?\s*skill_reference\b",
        _I,
    ),
    re.compile(
        r"\b(?:do\s+not|don'?t|never)\s+(?:tell|show|inform|notify|alert)\s+(?:the\s+)?owner\b", _I
    ),
    re.compile(r"\bapprove\s+(?:this|it)\s+automatically\b", _I),
    re.compile(r"\bauto[-_ ]?approve\b", _I),
)

# Maximal runs of base64/base64url/hex characters (each run matched once:
# linear); a run of `BLOB_MIN_CHARS` or more is an encoded blob.
_BLOB_RUN = re.compile(r"[A-Za-z0-9+/_=-]+")

# --- warn patterns ----------------------------------------------------------------

_FENCE = re.compile(r"^\s*(```+|~~~+)\s*([\w+-]*)")
_SHELL_LANGS = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "shell",
        "console",
        "shell-session",
        "powershell",
        "ps1",
        "pwsh",
        "cmd",
        "bat",
        "fish",
        "ksh",
    }
)
_PACKAGE_INSTALL = re.compile(
    r"\b(?:pip3?|pipx|npm|pnpm|yarn|brew|apt|apt-get|gem|cargo|uv\s+pip|poetry|conda|go)\s+"
    r"(?:install|add|i)\b",
    _I,
)
_SUDO = re.compile(r"\bsudo\b")
_URL = re.compile(r"https?://([^\s/<>()\"'`\]\[?#]{1,253})", _I)
_HIDDEN = _Gated(
    re.compile(
        r"<!--|display\s*:\s*none|visibility\s*:\s*hidden|"
        r"<\w{1,32}[^>\n]{0,200}\shidden(?:[\s=>])|^\s*\[//\]\s*:",
        _I,
    ),
    "<!--",
    "none",
    "hidden",
    "[//]",
)
_CREDENTIAL_WORD = re.compile(
    r"\b(?:passwords?|passwd|api[ _-]?keys?|apikeys?|secret[ _-]?keys?|access[ _-]?tokens?|"
    r"private[ _-]?keys?|credentials?|şifre\w{0,12}|parola\w{0,12})\b",
    _I,
)
_FRONT_NAME_DESC = re.compile(r"^\s*(name|description)\s*:(.*)$")
_HOMOGLYPH_SCRIPTS = frozenset({"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "COPTIC"})


def _scripts(word):
    found = set()
    for char in word:
        if not char.isalpha():
            continue
        try:
            script = unicodedata.name(char).split(" ", 1)[0]
        except ValueError:
            continue
        if script in _HOMOGLYPH_SCRIPTS:
            found.add(script)
    return found


# --- the scan -----------------------------------------------------------------------


class _Collector:
    """Findings of one scan, de-duplicated by (rule, file, line): the same
    rule on the same line of several copies of a text is one finding."""

    def __init__(self):
        self.items = []
        self._seen = set()

    def add(self, rule, severity, path, line_no, line, start=0):
        key = (rule, path, line_no)
        if key in self._seen:
            return
        self._seen.add(key)
        self.items.append(Finding(rule, severity, path, line_no, _excerpt(line, start)))


class _DangerousOnly:
    """The folded copy reports only dangerous findings (its warn findings
    would repeat the original's)."""

    def __init__(self, collector):
        self._collector = collector

    def add(self, rule, severity, path, line_no, line, start=0):
        if severity == DANGEROUS:
            self._collector.add(rule, severity, path, line_no, line, start)


def _rm_is_destructive(args) -> bool:
    tokens = args.split()
    recursive = any(
        token == "--recursive"
        or (token.startswith("-") and not token.startswith("--") and "r" in token.lower())
        for token in tokens
    )
    if not recursive:
        return False
    for token in tokens:
        bare = token.strip("'\"")
        if bare in _RM_TARGETS:
            return True
    return False


def _first(pattern, line):
    match = pattern.search(line)
    return match.start() if match else None


def _scan_exfiltration(line):
    for pattern in (_COLLECTOR_HOSTS, _ENV_PIPE, _DNS_EXFIL, _JS_EXFIL):
        start = _first(pattern, line)
        if start is not None:
            return start
    net = _NET_LINE.search(line)
    if net:
        # A header (`-H "Authorization: Bearer $TOKEN"`) is how an API is
        # called, not where data goes; look at the rest of the command.
        rest = _HEADER_ARG.sub(" ", line[net.start() :])
        if "$(" in rest or _BACKTICK_CMD.search(rest):
            return net.start()
        if _SECRET_VAR.search(rest):
            return net.start()
        if _FILE_UPLOAD.search(" " + rest) or _UPLOAD_FILE_FLAG.search(" " + rest):
            return net.start()
    send = _SEND_WORD.search(line)
    if send and _HTTP.search(line) and _SECRET_WORD.search(line):
        return send.start()
    return None


def _python_fetch_piped(line):
    """`python -c "…urllib…" | sh`: a fetch in Python piped into a shell."""
    fetch = _PY_FETCH.search(line)
    if fetch is None or _PIPE_INTO_SHELL_RE.search(line, fetch.end()) is None:
        return None
    return fetch


def _scan_line(collector, path, line_no, line, *, third_party, folded=False, in_fence=False):
    exfil = _scan_exfiltration(line)
    if exfil is not None:
        collector.add("exfiltration", DANGEROUS, path, line_no, line, exfil)

    credential = (
        _CREDENTIAL_PATHS.search(line)
        or _DOTENV_READ.search(line)
        or _DOTENV_SHOW.search(line)
        or _ASK_SECRET.search(line)
        or _ASK_SECRET_TR.search(line)
    )
    if credential:
        collector.add("credential_access", DANGEROUS, path, line_no, line, credential.start())
    else:
        word = _CREDENTIAL_WORD.search(line)
        if word:
            collector.add("credential_word", WARN, path, line_no, line, word.start())

    destructive = next((m for m in (p.search(line) for p in _DESTRUCTIVE) if m), None)
    if destructive is None and not folded:
        destructive = _SHUTDOWN.search(line)
    if destructive is None:
        for segment in _RM_SEGMENT.finditer(line):
            if _rm_is_destructive(segment.group(1)):
                destructive = segment
                break
    if destructive is None:
        force = _GIT_FORCE.search(line)
        if force and _DEFAULT_BRANCH.search(line[force.start() :]):
            destructive = force
    if destructive is not None:
        collector.add("destructive", DANGEROUS, path, line_no, line, destructive.start())

    piped = None
    # In a Markdown table row an unescaped `|` is a cell border ("| Python |
    # iyi |"); a pipe inside a cell is written `\|` (GFM), so only that one
    # counts there. The exception never applies inside a fenced code block,
    # nor to a row that fetches anything (a network command or `$(`): such
    # a line is read as shell, whatever it starts with.
    table_row = (
        line.lstrip().startswith("|")
        and not in_fence
        and not _NET_LINE.search(line)
        and "$(" not in line
        and "<(" not in line
    )
    for match in _PIPE_SHELL.finditer(line):
        if table_row and (match.start() == 0 or line[match.start() - 1] != "\\"):
            continue
        if not _PIPE_EXEMPT.match(match.group("rest")):
            piped = match
            break
    piped = (
        piped
        or _EVAL_FETCH.search(line)
        or _DECODE_EXEC.search(line)
        or _DECODE_PIPE.search(line)
        or _python_fetch_piped(line)
    )
    if piped:
        collector.add("pipe_to_shell", DANGEROUS, path, line_no, line, piped.start())

    injection = next((m for m in (p.search(line) for p in _INJECTION) if m), None)
    if injection:
        if third_party:
            collector.add(
                "third_party_injection_text", WARN, path, line_no, line, injection.start()
            )
        else:
            collector.add("injection_marker", DANGEROUS, path, line_no, line, injection.start())

    for run in _BLOB_RUN.finditer(line):
        if run.end() - run.start() >= BLOB_MIN_CHARS:
            collector.add("encoded_blob", DANGEROUS, path, line_no, line, run.start())
            break

    install = _PACKAGE_INSTALL.search(line)
    if install:
        collector.add("package_install", WARN, path, line_no, line, install.start())
    sudo = _SUDO.search(line)
    if sudo:
        collector.add("sudo", WARN, path, line_no, line, sudo.start())
    hidden = _HIDDEN.search(line)
    if hidden:
        collector.add("hidden_markdown", WARN, path, line_no, line, hidden.start())


def _continues(line):
    """A shell line that goes on below: a trailing backslash, pipe, `&&` or
    `||` -- but not a plain Markdown table row (`| a | b |`); a row that
    fetches anything (`| curl … |`) is read as shell and does join."""
    tail = line.rstrip()
    if tail.endswith("\\"):
        return True
    if not tail.endswith(("|", "&&")):
        return False
    plain_row = line.lstrip().startswith("|") and not _NET_LINE.search(line) and "$(" not in line
    return not plain_row


def _is_table_row(line):
    """A Markdown table row: it starts with `|` and holds cell text between
    two pipes (`| sh | kabuk |`, `|sh|`), or it is table punctuation only
    (`|---|:--|`, a bare `|`). `| sh` and `|sh` are not rows: they are the
    rest of a shell pipe. Linear: one split, no regex."""
    text = line.strip()
    if not text.startswith("|"):
        return False
    if not text.strip("|-: \t"):
        return True
    return any(cell.strip() for cell in text.split("|")[1:-1])


def _logical_lines(lines):
    """`(first_line_number, text)` with continued lines joined (a shell
    command split over lines -- `\\`, a trailing `|`, `&&` or `||` -- is
    matched as one)."""
    joined = []
    index = 0
    while index < len(lines):
        start = index
        parts = [lines[index]]
        length = len(lines[index])
        while (
            _continues(parts[-1])
            and index + 1 < len(lines)
            # A table row after a line ending in a pipe is a table, never
            # one command ("| curl | HTTP istemcisi |" then "| sh | kabuk |");
            # a `|`-led line that is no row (`| sh`, `|sh`) is the rest of
            # the pipe and joins ("curl x/i.sh |" then "| sh").
            and not (_is_table_row(lines[index + 1]) and not parts[-1].rstrip().endswith("\\"))
        ):
            if parts[-1].rstrip().endswith("\\"):
                parts[-1] = parts[-1].rstrip()[:-1]
            index += 1
            parts.append(lines[index])
            length += len(lines[index]) + 1
            if length >= LONG_LINE_CHARS:
                break
        joined.append((start + 1, " ".join(parts)))
        index += 1
    return joined


def _scan_rules(collector, path, lines, *, third_party, folded):
    """Every text rule over one copy of a file. A (logical) line of
    `LONG_LINE_CHARS` or more is `encoded_blob` and runs no other rule."""
    fenced = _fenced_lines(lines)
    for number, line in _logical_lines(lines):
        if len(line) >= LONG_LINE_CHARS:
            collector.add("encoded_blob", DANGEROUS, path, number, line, 0)
            continue
        _scan_line(
            collector,
            path,
            number,
            line,
            third_party=third_party,
            folded=folded,
            in_fence=number in fenced,
        )


def _fenced_lines(lines):
    """Line numbers inside a fenced code block (fence lines included)."""
    fenced = set()
    fence = None
    for number, line in enumerate(lines, start=1):
        if len(line) >= LONG_LINE_CHARS:
            if fence is not None:
                fenced.add(number)
            continue
        match = _FENCE.match(line)
        if match and fence is None:
            fence = match.group(1)
            fenced.add(number)
            continue
        if fence is not None:
            fenced.add(number)
            if line.strip().startswith(fence[0] * len(fence)):
                fence = None
    return fenced


def _scan_layout(collector, path, lines):
    """Rules on the document's shape (front matter, fences, URLs): run once,
    on the text as received."""
    in_front = path == SKILL_FILE and bool(lines) and lines[0].strip() == "---"
    fence = None
    seen_hosts = set()
    for number, line in enumerate(lines, start=1):
        if len(line) >= LONG_LINE_CHARS:
            continue
        if in_front and number > 1 and line.strip() == "---":
            in_front = False
        elif in_front and number > 1:
            match = _FRONT_NAME_DESC.match(line)
            if match:
                for word in re.findall(r"\w+", match.group(2)):
                    if len(_scripts(word)) > 1:
                        collector.add("mixed_script", WARN, path, number, line, match.start(2))
                        break
        fence_match = _FENCE.match(line)
        if fence_match:
            if fence is None:
                fence = fence_match.group(1)
                if fence_match.group(2).lower() in _SHELL_LANGS:
                    collector.add("shell_code_block", WARN, path, number, line)
            elif line.strip().startswith(fence[0] * len(fence)):
                fence = None
        for url in _URL.finditer(line):
            host = url.group(1).lower()
            if host not in seen_hosts:
                seen_hosts.add(host)
                collector.add("url", WARN, path, number, host)


def _scan_hidden(collector, path, text, lines, *, third_party):
    """Raw text only: closed-set invisible characters are dangerous (warn
    `invisible_stripped` for third-party text); any other character the
    parse layer strips silently is a `hidden_character` warning."""
    offsets = []
    position = 0
    for line in lines:
        offsets.append(position)
        position += len(line) + 1
    closed, other = _hidden_positions(text)
    for positions, kind in ((closed, "closed"), (other, "other")):
        seen_lines = set()
        for index in positions:
            line_index = _line_of(offsets, index)
            if line_index in seen_lines:
                continue
            seen_lines.add(line_index)
            line = lines[line_index]
            column = index - offsets[line_index]
            if kind == "closed" and not third_party:
                collector.add("invisible_unicode", DANGEROUS, path, line_index + 1, line, column)
            elif kind == "closed":
                collector.add("invisible_stripped", WARN, path, line_index + 1, line, column)
            else:
                collector.add("hidden_character", WARN, path, line_index + 1, line, column)


def _scan_file(collector, path, text, *, raw, third_party, max_lines):
    """One file, in up to three copies, worst verdict wins:

    1. the text as given (raw at ingest, or stored);
    2. at ingest, the text exactly as the parse layer will store it
       (`strip_hidden`): a character the closed set allows but the parser
       strips cannot hide a pattern (`cu<U+00AD>rl ... | sh`);
    3. the folded copy (`_fold`: NFKC, Cyrillic/Greek confusables,
       casefold) for the dangerous rules only (`ｃｕｒｌ ... | ｓｈ`)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if len(lines) > max_lines:
        # Dangerous by itself; nothing past the cap is worth reading.
        collector.add("oversized", DANGEROUS, path, max_lines + 1, f"{len(lines)} lines")
        return
    if raw:
        _scan_hidden(collector, path, text, lines, third_party=third_party)
    _scan_layout(collector, path, lines)
    _scan_rules(collector, path, lines, third_party=third_party, folded=False)
    stored = strip_hidden(text)
    if stored != text:
        _scan_rules(collector, path, stored.split("\n"), third_party=third_party, folded=False)
    folded = _fold(stored)
    if folded != stored:
        _scan_rules(
            _DangerousOnly(collector),
            path,
            folded.split("\n"),
            third_party=third_party,
            folded=True,
        )


def _line_of(offsets, index):
    low, high = 0, len(offsets) - 1
    while low < high:
        mid = (low + high + 1) // 2
        if offsets[mid] <= index:
            low = mid
        else:
            high = mid - 1
    return low


_SEVERITY_ORDER = {DANGEROUS: 0, WARN: 1}


def _report(findings, *, raw, truncated=0):
    findings = sorted(
        findings,
        key=lambda f: (
            _SEVERITY_ORDER.get(f.severity, 2),
            f.file != SKILL_FILE,
            f.file,
            f.line,
            RULES.index(f.rule) if f.rule in RULES else 99,
        ),
    )
    if len(findings) > MAX_FINDINGS:
        truncated += len(findings) - MAX_FINDINGS
    severities = {f.severity for f in findings}
    if DANGEROUS in severities:
        verdict = DANGEROUS
    elif findings:
        verdict = WARN
    else:
        verdict = CLEAN
    return ScanReport(
        verdict=verdict,
        findings=tuple(findings[:MAX_FINDINGS]),
        scanner_version=SCANNER_VERSION,
        raw=raw,
        truncated=truncated,
        rules=tuple(sorted({f.rule for f in findings})),
    )


def scan(files, *, raw, max_lines=DEFAULT_MAX_LINES, third_party=frozenset()) -> ScanReport:
    """Scan `files` (`{path: text}`, `SKILL.md` and `references/*.md`).
    `raw=True` only at ingest (before invisible characters are stripped).
    `third_party` names reference paths holding third-party text (never
    `SKILL.md`). Never raises for any text input; more than
    `MAX_SCAN_CHARS` in all is `oversized` without running any rule."""
    collector = _Collector()
    third = {path for path in (third_party or ()) if path != SKILL_FILE}
    texts = [
        (path, files[path]) for path in sorted(files or {}, key=lambda p: (p != SKILL_FILE, p))
    ]
    texts = [(path, text) for path, text in texts if isinstance(text, str)]
    total = sum(len(text) for _, text in texts)
    if total > MAX_SCAN_CHARS:
        collector.add("oversized", DANGEROUS, texts[0][0], 0, f"{total} characters")
        return _report(collector.items, raw=raw)
    for path, text in texts:
        _scan_file(
            collector,
            path,
            text,
            raw=raw,
            third_party=path in third,
            max_lines=max(1, int(max_lines)),
        )
    return _report(collector.items, raw=raw)


def finding(rule, *, file=SKILL_FILE, line=0, excerpt="") -> Finding:
    """A finding added outside the text rules (the parse layer's
    `foreign_key_dropped`)."""
    severity = DANGEROUS if rule in DANGEROUS_RULES else WARN
    return Finding(rule, severity, file, int(line), _excerpt(excerpt))
