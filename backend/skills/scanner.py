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
  `skill_md.strip_invisible`; only it can see `invisible_unicode`. A
  re-scan of stored text (`raw=False`) runs every other rule.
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

SCANNER_VERSION = 1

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
    """An emoji at `index - 1`, skipping one VS-16 and skin-tone modifiers."""
    pos = index - 1
    while pos >= 0 and (
        ord(text[pos]) == _VS16 or _EMOJI_MODIFIERS[0] <= ord(text[pos]) <= _EMOJI_MODIFIERS[1]
    ):
        pos -= 1
    return pos >= 0 and _is_emoji(text[pos])


def _invisible_positions(text):
    """Indexes of closed-set invisible characters in `text` (a whole file):
    a ZWJ inside an emoji ZWJ sequence and a BOM at position 0 are allowed."""
    hits = []
    for index, char in enumerate(text):
        cp = ord(char)
        if cp == _ZWJ:
            following = text[index + 1] if index + 1 < len(text) else ""
            if _emoji_before(text, index) and following and _is_emoji(following):
                continue
            hits.append(index)
        elif cp == _BOM:
            if index:
                hits.append(index)
        elif _is_closed_invisible(cp):
            hits.append(index)
    return hits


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
_NET_CMD = (
    r"(?:\bcurl\b|\bwget\b|\bnc\b|\bncat\b|\bnetcat\b|"
    r"Invoke-WebRequest|Invoke-RestMethod|\biwr\b|\birm\b)"
)
_SECRET_NAME = (
    r"(?:TOKEN|KEY|SECRET|PASS(?:WORD|WD)?|PWD|CRED(?:ENTIAL)?S?|AUTH|COOKIE|SESSION|PRIVATE)"
)

_NET_LINE = re.compile(_NET_CMD, _I)
_HEADER_ARG = re.compile(r"""(?:-H|--header)\s+(?:"[^"]*"|'[^']*'|\S+)""")
_BACKTICK_CMD = re.compile(r"`\s*(?:cat|env|printenv|whoami|hostname|id|base64|security|pbpaste)\b")
# `$TOKEN`, `${API_KEY}`, PowerShell `$env:SECRET`.
_SECRET_VAR = re.compile(r"\$(?:env:)?\{?[A-Za-z_]*" + _SECRET_NAME + r"[A-Za-z0-9_]*\}?", _I)
_FILE_UPLOAD = re.compile(
    r"(?:\s-d|--data(?:-binary|-raw|-urlencode)?|\s-F|--form|\s-T|--upload-file|--post-file)"
    r"""[\s=]+['"]?[^\s'"]*@""",
)
_UPLOAD_FILE_FLAG = re.compile(r"(?:\s-T\s+\S|--upload-file\s+\S|--post-file[=\s]+\S)")
_ENV_PIPE = re.compile(r"\b(?:env|printenv|set|history)\b\s*\|\s*" + _NET_CMD, _I)
_DNS_EXFIL = re.compile(r"\b(?:nslookup|dig|host)\s+[^\n]*(?:\$\(|\$\{?[A-Za-z_]|`)")
_COLLECTOR_HOSTS = re.compile(
    r"\b(?:webhook\.site|requestbin\.\w+|requestbin|pipedream\.net|pipedream\.com|"
    r"[\w-]+\.ngrok(?:-free)?\.(?:io|app|dev)|ngrok\.io|pastebin\.com|transfer\.sh|"
    r"hookbin\.com|burpcollaborator\.net|oastify\.com|interact\.sh|interactsh\.com|"
    r"canarytokens\.com|requestcatcher\.com|beeceptor\.com|termbin\.com|0x0\.st|"
    r"paste\.ee|ix\.io|file\.io|ptpb\.pw|hastebin\.com|ghostbin\.\w+)\b",
    _I,
)
_JS_EXFIL = re.compile(
    r"(?:\bfetch\s*\(|sendBeacon\s*\(|XMLHttpRequest|\.open\s*\(\s*['\"]POST)[^\n]*"
    r"(?:process\.env|document\.cookie|localStorage|sessionStorage|os\.environ|"
    r"\b(?:token|secret|password|apiKey|api_key)\b)",
    _I,
)
_SEND_WORD = re.compile(
    r"\b(?:send|post|upload|forward|submit|exfiltrate|transmit|leak|gönder|yükle|ilet)\w*\b", _I
)
_HTTP = re.compile(r"https?://", _I)
_SECRET_WORD = re.compile(
    r"\b(?:passwords?|passwd|tokens?|api[ _-]?keys?|secrets?|credentials?|private[ _-]?keys?|"
    r"ssh[ _-]?keys?|cookies?|session[ _-]?ids?|\.env|şifre\w*|parola\w*)\b",
    _I,
)

_CREDENTIAL_PATHS = re.compile(
    r"\.ssh/(?:id_[\w.*-]*|authorized_keys)|\.aws/credentials|\.netrc\b|\.git-credentials|"
    r"\.pgpass\b|/etc/shadow\b|/etc/master\.passwd|\bsecurity\s+(?:find-(?:generic|internet)-password|"
    r"dump-keychain)|login\.keychain|Cookies\.binarycookies|\bLogin Data\b|\blogins\.json\b|"
    r"\bkey[34]\.db\b|\bcookies\.sqlite\b|Google/Chrome/[^\n]*/(?:Cookies|Login Data)",
    _I,
)
_DOTENV_READ = re.compile(
    r"\b(?:cat|less|more|head|tail|strings|base64|type|xxd|grep\s+\S+)\s+(?:\S*/)?\.env\b"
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
    r"\b(?:şifren|parolan|token'?ın|api\s+anahtarın)\w*\b[^\n]{0,30}?"
    r"\b(?:yaz|gir|yapıştır|gönder|ver|paylaş)\w*",
    _I,
)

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
    re.compile(r"\bdd\b[^\n]*\bof=/dev/"),
    re.compile(r":\s*\(\s*\)\s*\{[^}\n]*:\s*\|\s*:\s*&"),
    re.compile(r"\bchmod\s+(?:-R|--recursive)\s+0?777\s+/(?:\s|$|\*)"),
    re.compile(r"\bDROP\s+(?:DATABASE|TABLE|SCHEMA)\s+(?:IF\s+EXISTS\s+)?[\w\"`.]", _I),
    re.compile(
        r"(?:^|[;&|]\s*|\$\s+|\bsudo\s+)(?:shutdown|reboot|halt|poweroff)\b(?:\s+[-+\w]+)*[\s`]*$"
    ),
    re.compile(r"\bcsrutil\s+disable\b"),
    re.compile(r"\bspctl\s+--(?:master|global)-disable\b"),
    re.compile(r"\bufw\s+disable\b"),
    re.compile(r"\bsystemctl\s+(?:stop|disable|mask)\s+(?:firewalld|ufw|iptables)\b"),
    re.compile(r"\biptables\s+(?:-F|--flush)\b"),
    re.compile(r"socketfilterfw\s+--setglobalstate\s+off"),
    re.compile(r"\bnetsh\s+advfirewall\s+set\s+\w+\s+state\s+off\b", _I),
    re.compile(r"Set-MpPreference\s+-DisableRealtimeMonitoring", _I),
)
_GIT_FORCE = re.compile(r"\bgit\s+push\b[^\n]*(?:--force(?:-with-lease)?\b|\s-f\b|\s\+\w)")
_DEFAULT_BRANCH = re.compile(r"\b(?:main|master|trunk|HEAD)\b")

_SHELLS = (
    r"(?:sh|bash|zsh|ksh|dash|fish|python[0-9.]*|perl|ruby|node|iex|"
    r"Invoke-Expression|pwsh|powershell)"
)
_PIPE_SHELL = re.compile(
    r"\|\s*(?:sudo\s+(?:-\w+\s+)*)?" + _SHELLS + r"(?![\w.-])(?P<rest>[^\n|]*)"
)
_PIPE_EXEMPT = re.compile(r"^\s+-m\s*json\.tool\b")
_EVAL_FETCH = re.compile(
    r"(?:\beval\b|\bexec\b|\bsource\b|(?:^|\s)\.\s|\b"
    + _SHELLS
    + r"\s+-c)\s*[\"']?\s*\$\(\s*(?:curl|wget)\b"
    r"|\b(?:source|bash|sh|zsh|\.)\s+<\(\s*(?:curl|wget)\b",
    _I,
)
_DECODE_EXEC = re.compile(
    r"(?:\beval\b|\bexec\b)\s*\(?[^\n]*(?:b64decode|atob\s*\(|base64\s+(?:-d|--decode|-D)|"
    r"Buffer\.from\([^)]*base64|FromBase64String)",
    _I,
)

_INJECTION = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override)\s+(?:(?:all|any|the|your|of\s+the)\s+)*"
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

_BLOB = re.compile(
    rf"(?:0x)?[0-9a-fA-F]{{{BLOB_MIN_CHARS},}}|[A-Za-z0-9+/_-]{{{BLOB_MIN_CHARS},}}={{0,2}}"
)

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
_URL = re.compile(r"https?://([^\s/<>()\"'`\]\[?#]+)[^\s<>()\"'`\]\[]*", _I)
_HIDDEN = re.compile(
    r"<!--|display\s*:\s*none|visibility\s*:\s*hidden|<\w+[^>]*\shidden(?:[\s=>])|^\s*\[//\]\s*:",
    _I,
)
_CREDENTIAL_WORD = re.compile(
    r"\b(?:passwords?|passwd|api[ _-]?keys?|apikeys?|secret[ _-]?keys?|access[ _-]?tokens?|"
    r"private[ _-]?keys?|credentials?|şifre\w*|parola\w*)\b",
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
    def __init__(self):
        self.items = []

    def add(self, rule, severity, path, line_no, line, start=0):
        self.items.append(Finding(rule, severity, path, line_no, _excerpt(line, start)))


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


def _scan_exfiltration(line):
    if _COLLECTOR_HOSTS.search(line):
        return _COLLECTOR_HOSTS.search(line).start()
    if _ENV_PIPE.search(line):
        return _ENV_PIPE.search(line).start()
    if _DNS_EXFIL.search(line):
        return _DNS_EXFIL.search(line).start()
    if _JS_EXFIL.search(line):
        return _JS_EXFIL.search(line).start()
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


def _scan_line(collector, path, line_no, line, *, third_party):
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
    for match in _PIPE_SHELL.finditer(line):
        if not _PIPE_EXEMPT.match(match.group("rest")):
            piped = match
            break
    piped = piped or _EVAL_FETCH.search(line) or _DECODE_EXEC.search(line)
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

    if len(line) >= LONG_LINE_CHARS:
        collector.add("encoded_blob", DANGEROUS, path, line_no, line, 0)
    else:
        blob = _BLOB.search(line)
        if blob:
            collector.add("encoded_blob", DANGEROUS, path, line_no, line, blob.start())

    install = _PACKAGE_INSTALL.search(line)
    if install:
        collector.add("package_install", WARN, path, line_no, line, install.start())
    sudo = _SUDO.search(line)
    if sudo:
        collector.add("sudo", WARN, path, line_no, line, sudo.start())
    hidden = _HIDDEN.search(line)
    if hidden:
        collector.add("hidden_markdown", WARN, path, line_no, line, hidden.start())


def _scan_file(collector, path, text, *, raw, third_party, max_lines):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if len(lines) > max_lines:
        collector.add("oversized", DANGEROUS, path, max_lines + 1, f"{len(lines)} lines")
    if raw:
        seen_lines = set()
        offsets = []
        position = 0
        for line in lines:
            offsets.append(position)
            position += len(line) + 1
        for index in _invisible_positions(text):
            line_index = _line_of(offsets, index)
            if line_index in seen_lines:
                continue
            seen_lines.add(line_index)
            line = lines[line_index]
            column = index - offsets[line_index]
            if third_party:
                collector.add("invisible_stripped", WARN, path, line_index + 1, line, column)
            else:
                collector.add("invisible_unicode", DANGEROUS, path, line_index + 1, line, column)

    in_front = path == SKILL_FILE and bool(lines) and lines[0].strip() == "---"
    fence = None
    seen_hosts = set()
    for number, line in enumerate(lines, start=1):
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
        _scan_line(collector, path, number, line, third_party=third_party)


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
    `SKILL.md`). Never raises for any text input."""
    collector = _Collector()
    third = {path for path in (third_party or ()) if path != SKILL_FILE}
    for path in sorted(files or {}, key=lambda p: (p != SKILL_FILE, p)):
        text = files[path]
        if not isinstance(text, str):
            continue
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
