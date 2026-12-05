"""The worker's client of the `code-runner` sidecar (Phase 17 D8).

Only the worker calls it (the `sandbox` compose network joins the runner
and the worker alone). `CODE_RUNNER_URL` is refused unless it is `http://`
on loopback or the `code-runner` service; `CODE_RUNNER_TOKEN` (>= 32
characters) is the bearer. No runner text ever leaves this module but the
job's own output: errors are closed codes, an unknown answer reads
`protocol_error`, and the output is capped again here (bytes, NUL-free).

`RunnerError.sent` says whether the job may have started: `False` when the
runner was never reached or refused before running anything (`not_configured`,
`runner_unavailable`, `busy`, `refused`, `unauthorized`); `True` when the
request went out and no answer came back (`timeout`, `transport_error`) or
the runner failed mid-job (`runner_error`, `protocol_error`).
"""

import json
from dataclasses import dataclass

import httpx
from django.conf import settings

from core.sidecar_url import SidecarUrlRefused, sidecar_base_url
from sandbox.docker import code_runner as rules

SERVICE_NAME = "code-runner"
SERVICE_PORT = 8080
TOKEN_MIN_CHARS = rules.TOKEN_MIN_CHARS
# The worker waits this much longer than the job's wall clock (the runner
# has always ended the job and reaped it by then).
HTTP_MARGIN_SECONDS = 15
# The largest answer the runner can give: two capped streams, JSON-escaped.
MAX_ANSWER_BYTES = rules.MAX_OUTPUT_BYTES * 2 * 6 + 4096

# Test seam: an `httpx` transport (tests never reach a real runner).
_transport = None


class RunnerError(Exception):
    def __init__(self, code, *, sent=False):
        super().__init__(code)
        self.code = code
        self.sent = sent


@dataclass(frozen=True)
class RunResult:
    outcome: str
    exit_code: int | None
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    duration_ms: int


def endpoint() -> str:
    try:
        return sidecar_base_url(
            settings.CODE_RUNNER_URL, service=SERVICE_NAME, default_port=SERVICE_PORT
        )
    except SidecarUrlRefused:
        raise RunnerError("not_configured") from None


def configured() -> bool:
    """A usable URL and token (no network)."""
    try:
        endpoint()
        _token()
    except RunnerError:
        return False
    return True


def _token() -> str:
    value = str(getattr(settings, "CODE_RUNNER_TOKEN", "") or "")
    if len(value) < TOKEN_MIN_CHARS:
        raise RunnerError("not_configured")
    return value


def _client(timeout) -> httpx.Client:
    return httpx.Client(
        transport=_transport, timeout=timeout, follow_redirects=False, trust_env=False
    )


def cap_output(value) -> tuple[str, bool]:
    """At most `MAX_OUTPUT_BYTES` of UTF-8, no NUL (Postgres text refuses
    it). Returns the text and whether it was cut here."""
    if not isinstance(value, str):
        return "", False
    data = value.replace("\x00", "�").encode("utf-8", errors="replace")
    if len(data) <= rules.MAX_OUTPUT_BYTES:
        return data.decode("utf-8"), False
    return data[: rules.MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"), True


def _post(path, body, *, timeout) -> dict:
    url = f"{endpoint()}{path}"
    token = _token()
    try:
        with _client(timeout) as client:
            response = client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
            raw = response.content
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise RunnerError("runner_unavailable") from None
    except httpx.TimeoutException:
        raise RunnerError("timeout", sent=True) from None
    except httpx.HTTPError:
        raise RunnerError("transport_error", sent=True) from None
    if len(raw) > MAX_ANSWER_BYTES:
        raise RunnerError("protocol_error", sent=True)
    try:
        data = json.loads(raw)
    except ValueError:
        raise RunnerError("protocol_error", sent=True) from None
    if not isinstance(data, dict):
        raise RunnerError("protocol_error", sent=True)
    if response.status_code == 200:
        return data
    if response.status_code == 401:
        raise RunnerError("unauthorized")
    if response.status_code == 503:
        # `jobs_not_clean`: the runner could not empty /jobs before the job
        # (nothing ran); anything else on 503 is `busy`.
        raise RunnerError("jobs_not_clean" if data.get("error") == "jobs_not_clean" else "busy")
    if response.status_code == 400:
        raise RunnerError("refused")
    raise RunnerError("runner_error", sent=True)


def run(*, language, code, input_json) -> RunResult:
    """Run one job; `RunnerError` when there is no result."""
    data = _post(
        "/run",
        {"language": language, "code": code, "input_json": input_json or ""},
        timeout=rules.WALL_SECONDS + HTTP_MARGIN_SECONDS,
    )
    outcome = data.get("outcome")
    if outcome not in rules.OUTCOMES:
        raise RunnerError("protocol_error", sent=True)
    exit_code = data.get("exit_code")
    if exit_code is not None and (
        not isinstance(exit_code, int) or isinstance(exit_code, bool) or not 0 <= exit_code <= 255
    ):
        raise RunnerError("protocol_error", sent=True)
    duration = data.get("duration_ms")
    if not isinstance(duration, int) or isinstance(duration, bool) or duration < 0:
        duration = 0
    stdout, stdout_cut = cap_output(data.get("stdout"))
    stderr, stderr_cut = cap_output(data.get("stderr"))
    return RunResult(
        outcome=outcome,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        stdout_truncated=bool(data.get("stdout_truncated") is True or stdout_cut),
        stderr_truncated=bool(data.get("stderr_truncated") is True or stderr_cut),
        duration_ms=min(duration, 3_600_000),
    )


def health(*, timeout=5.0) -> str:
    """`ok` / `not_configured` / `unreachable` / `unauthorized` / `unhealthy`."""
    try:
        url = f"{endpoint()}/healthz"
        token = _token()
    except RunnerError as exc:
        return exc.code
    try:
        with _client(timeout) as client:
            response = client.get(url, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError:
        return "unreachable"
    if response.status_code == 401:
        return "unauthorized"
    if response.status_code != 200:
        return "unhealthy"
    return "ok"


def selfcheck_report() -> dict:
    """The preflight `code_sandbox` report, closed values only:
    `{"health": ..., "probes": {name: blocked|open|unknown}, "runner": {...}}`
    (`probes` only when the runner answered)."""
    status = health()
    report = {"health": status}
    if status != "ok":
        return report
    try:
        data = _post("/selfcheck", {}, timeout=rules.WALL_SECONDS + HTTP_MARGIN_SECONDS)
    except RunnerError as exc:
        report["health"] = f"selfcheck_{exc.code}"
        return report
    probes = data.get("probes") if isinstance(data.get("probes"), dict) else {}
    report["probes"] = {
        name: probes.get(name) if probes.get(name) in ("blocked", "open") else "unknown"
        for name in rules.SELFCHECK_PROBES
    }
    runner = data.get("runner") if isinstance(data.get("runner"), dict) else {}
    report["runner"] = {
        "root": runner.get("uid") == 0,
        "caps": runner.get("caps") if runner.get("caps") in ("setuid_setgid_only",) else "other",
        "no_new_privs": runner.get("no_new_privs") is True,
    }
    return report
