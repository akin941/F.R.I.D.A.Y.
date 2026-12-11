"""GitHub connector support (Phase 5 branch 5, brief D7): the repository
scope check, per-call data classification and the Friday-internal reads the
harness PR panel and the deploy snapshot use.

**Scope.** Every GitHub call names an `owner/repo`. Before any network
traffic, `github.com/<owner>/<repo>` is canonicalized with
`core.repo_identity.canonicalize_git_url` and must equal the canonical
remote of a `HarnessRepo` of the *calling* workspace -- firm A never reads
firm B's repositories, and a repo nobody registered is never reachable
even if the PAT could see it. `connectors` may not import `harness`
(ADR-010: harness stays a leaf), so the harness registers the lookup at
startup through `register_repo_resolver`; with no resolver registered every
call is out of scope (fail closed).

**Data class.** A `sensitive` `HarnessRepo` makes that call `personal`
(`classify`): web-only, personal-data providers only (D5).
"""

import re
from dataclasses import dataclass

from core.repo_identity import canonicalize_git_url

CONNECTOR = "github"
GITHUB_HOST = "github.com"
# GitHub's own limits: a login is 1-39 alphanumerics or single hyphens; a
# repository name is 1-100 of [A-Za-z0-9._-], never `.` or `..`.
OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# A git ref Friday sends as a branch name: conservative subset of
# `git check-ref-format` (no `..`, no leading `-`/`/`, no control chars).
BRANCH_RE = re.compile(r"^(?!-)(?!/)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]{1,255}(?<!/)(?<!\.lock)$")


@dataclass(frozen=True)
class RepoScope:
    """What the harness tells connectors about an in-scope repository."""

    sensitive: bool
    default_branch: str


_repo_resolver = None


def register_repo_resolver(resolver):
    """`resolver(workspace, canonical_remote) -> RepoScope | None`, set once
    by `harness.apps.HarnessConfig.ready` (and by tests)."""
    global _repo_resolver
    _repo_resolver = resolver


def get_repo_resolver():
    return _repo_resolver


def canonical_remote(owner, repo):
    return canonicalize_git_url(f"https://{GITHUB_HOST}/{owner}/{repo}")


def split_github_remote(git_url):
    """`(owner, repo)` of a github.com remote in any spelling (scp-like,
    https, ssh.github.com, `.git` suffix), else `None`."""
    canonical = canonicalize_git_url(git_url or "")
    parts = canonical.split("/")
    if len(parts) != 3 or parts[0] != GITHUB_HOST:
        return None
    owner, repo = parts[1], parts[2]
    if not OWNER_RE.match(owner) or not REPO_RE.match(repo) or repo in {".", ".."}:
        return None
    return owner, repo


def resolve_scope(workspace, owner, repo):
    """The calling workspace's `RepoScope` for `owner/repo`, or `None`."""
    if _repo_resolver is None or workspace is None:
        return None
    if not isinstance(owner, str) or not isinstance(repo, str):
        return None
    return _repo_resolver(workspace, canonical_remote(owner, repo))


def scope_check(workspace, args):
    """`ToolPolicy.scope_check` of every GitHub tool (runs before any call)."""
    from connectors.manifest import ScopeError

    if resolve_scope(workspace, args.get("owner"), args.get("repo")) is None:
        raise ScopeError("repository is not registered in this workspace")


def classify(workspace, args):
    """`ToolPolicy.classify`: `personal` for a `sensitive` repo."""
    scope = resolve_scope(workspace, args.get("owner"), args.get("repo"))
    return "personal" if scope is not None and scope.sensitive else "firm"


# --- result shapes (parsed defensively: server JSON is low-trust) ---

_PR_URL_RE = re.compile(r"/pull/(\d+)(?:$|[/?#])")
_CI_FAILURES = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}


def _str(value, limit=500):
    return value[:limit] if isinstance(value, str) else ""


def pull_request_ref(data):
    """`{"number", "url"}` from `create_pull_request`'s (or
    `pull_request_read get`'s) JSON; missing fields empty."""
    if not isinstance(data, dict):
        return {"number": None, "url": ""}
    url = _str(data.get("html_url")) or _str(data.get("url"))
    number = data.get("number")
    if not isinstance(number, int) or isinstance(number, bool):
        match = _PR_URL_RE.search(url)
        number = int(match.group(1)) if match else None
    if url and not url.startswith(f"https://{GITHUB_HOST}/"):
        url = ""
    return {"number": number, "url": url}


def commit_sha(data):
    """The SHA of `get_commit`'s JSON, lowercased, or `""`."""
    if not isinstance(data, dict):
        return ""
    sha = _str(data.get("sha"), 64).lower()
    return sha if SHA_RE.match(sha) else ""


def commit_title(data):
    """First line of the commit message (repo text, low-trust)."""
    if not isinstance(data, dict):
        return ""
    commit = data.get("commit") if isinstance(data.get("commit"), dict) else {}
    message = _str(commit.get("message"), 4000) or _str(data.get("message"), 4000)
    return message.splitlines()[0].strip() if message.strip() else ""


def ci_state(data, *, head_sha=""):
    """Collapse `actions_list list_workflow_runs` JSON into one conclusion:
    `success` | `failure` | `pending` | `unknown`, plus bounded run rows.
    Only runs for `head_sha` count when it is given."""
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    rows = []
    for run in runs if isinstance(runs, list) else []:
        if not isinstance(run, dict):
            continue
        sha = _str(run.get("head_sha"), 64).lower()
        if head_sha and sha != head_sha:
            continue
        rows.append(
            {
                "name": _str(run.get("name"), 200),
                "status": _str(run.get("status"), 40),
                "conclusion": _str(run.get("conclusion"), 40),
                "url": _str(run.get("html_url")),
            }
        )
    rows = rows[:20]
    if not rows:
        state = "unknown"
    elif any(row["conclusion"] in _CI_FAILURES for row in rows):
        state = "failure"
    elif any(row["status"] != "completed" for row in rows):
        state = "pending"
    elif all(row["conclusion"] in {"success", "skipped", "neutral"} for row in rows):
        state = "success"
    else:
        state = "unknown"
    return {"state": state, "runs": rows}


# --- issue / pull-request lists (Phase 21 D7, ADR-025 decisions 4-5) ---
#
# `ToolPolicy.reduce` of `github_issues` / `github_pull_requests`: the
# server's JSON-in-text answer becomes a closed, bounded projection --
# number, cleaned title, state, author login, a few labels, timestamps,
# comment count and (PRs) draft/base/head. No body, no URL, no avatar, no
# email: none of them ever leaves this function. The server's order (newest
# created first, as Friday always requests) is kept.

LIST_MAX = 20
TITLE_MAX = 120
TITLE_CUT = 60
TITLE_LAST_RESORT = 30
LABELS_MAX = 3
LABEL_MAX = 30
# A branch name a PR projection keeps (longer -> ""): bounds the worst case
# so 20 items always fit the connector's text cap.
REDUCED_BRANCH_MAX = 80
NUMBER_MAX = 2**31 - 1
COMMENTS_MAX = 10**7
_ISSUE_STATES = frozenset({"open", "closed"})
_PR_STATES = frozenset({"open", "closed", "merged"})
# Strict ISO-8601 (UTC `Z` or a numeric offset); anything else -> "".
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")
_LIST_KEYS = ("issues", "pull_requests", "pullRequests", "items", "nodes")
# Control, format (bidi overrides, zero-width), separator, surrogate,
# private-use and unassigned characters: never kept in a title or label.
_DROPPED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})
# GitHub's own rate-limit error texts (primary, secondary, abuse), matched
# case-insensitively in memory. Never a bare `429`: it would match an issue
# number or any other digits in an error text.
# Closed, case-insensitive phrases. GraphQL (`list_issues`) answers a
# primary limit with "API rate limit already exceeded for user ID ..." and
# an error of type `RATE_LIMITED`; REST with "API rate limit exceeded".
# Never a bare `429` (an issue number would match).
RATE_LIMIT_PATTERNS = (
    "rate limit exceeded",
    "rate limit already exceeded",
    "secondary rate limit",
    "abuse detection mechanism",
)
# The GraphQL error type, matched as a whole token (`"type": "RATE_LIMITED"`
# or a bare `RATE_LIMITED`), case-sensitive as GitHub sends it.
RATE_LIMIT_TYPE_RE = re.compile(r"(?<![A-Za-z0-9_])RATE_LIMITED(?![A-Za-z0-9_])")


def clean_text(value, limit):
    """Untrusted repo text made inert for display: NFC, every control,
    format and separator character removed (whitespace controls become a
    space first), whitespace collapsed, cut to `limit` characters.
    Non-strings become ""."""
    import unicodedata

    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFC", value[: limit * 8])
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in text
        if ch.isspace() or unicodedata.category(ch) not in _DROPPED_CATEGORIES
    )
    return " ".join(kept.split())[:limit]


def _int(value, *, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if minimum <= value <= maximum else None


def _timestamp(item, *names):
    for name in names:
        value = item.get(name)
        if isinstance(value, str) and ISO_RE.match(value):
            return value
    return ""


def _login(value):
    if isinstance(value, dict):
        value = value.get("login")
    return value if isinstance(value, str) and OWNER_RE.match(value) else ""


def _labels(value):
    if isinstance(value, dict):
        value = value.get("nodes")
    names = []
    for label in value if isinstance(value, list) else []:
        name = clean_text(label.get("name") if isinstance(label, dict) else label, LABEL_MAX)
        if name:
            names.append(name)
        if len(names) >= LABELS_MAX:
            break
    return names


def _comments(value):
    if isinstance(value, dict):
        value = value.get("totalCount")
    return _int(value, minimum=0, maximum=COMMENTS_MAX) or 0


def _branch(value):
    if isinstance(value, dict):
        value = value.get("ref")
    if not isinstance(value, str) or len(value) > REDUCED_BRANCH_MAX:
        return ""
    return value if BRANCH_RE.match(value) else ""


def _state(value, allowed):
    state = value.lower() if isinstance(value, str) else ""
    return state if state in allowed else ""


def _project(item, *, pull_request):
    number = _int(item.get("number"), minimum=1, maximum=NUMBER_MAX)
    projected = {
        "number": number if number is not None else "",
        "title": clean_text(item.get("title"), TITLE_MAX),
        "state": _state(item.get("state"), _PR_STATES if pull_request else _ISSUE_STATES),
        "author": _login(item.get("user") or item.get("author")),
        "labels": _labels(item.get("labels")),
        "created_at": _timestamp(item, "created_at", "createdAt"),
        "updated_at": _timestamp(item, "updated_at", "updatedAt"),
        "comments": _comments(item.get("comments")),
    }
    if pull_request:
        draft = item.get("draft", item.get("isDraft"))
        projected["draft"] = draft if isinstance(draft, bool) else False
        projected["base"] = _branch(item.get("base") or item.get("baseRefName"))
        projected["head"] = _branch(item.get("head") or item.get("headRefName"))
    return projected


def _server_list(result):
    from connectors.reads import parse_json_result

    data = parse_json_result(result)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in _LIST_KEYS:
            if isinstance(data.get(key), list):
                return data[key]
    return None


def reduced_text_size(reduced):
    """The length of the text a chat turn sees for `reduced` (the same
    serialisation as `connectors.reads.compose_result_text`)."""
    import json

    return len(json.dumps(reduced, ensure_ascii=False, sort_keys=True, default=str))


def _fit(items):
    """Cut until the reduced text fits `CONNECTOR_RESULT_MAX_CHARS`, never
    dropping an item: titles to 60, then no labels; as a last resort (not
    reachable with ordinary titles) titles to 30, then no branch names."""
    from django.conf import settings

    limit = settings.CONNECTOR_RESULT_MAX_CHARS

    def cut_title(size):
        def step(item):
            item["title"] = item["title"][:size]

        return step

    def drop_labels(item):
        item["labels"] = []

    def drop_branches(item):
        if "base" in item:
            item["base"] = item["head"] = ""

    for step in (cut_title(TITLE_CUT), drop_labels, cut_title(TITLE_LAST_RESORT), drop_branches):
        if reduced_text_size({"items": items, "count": len(items)}) <= limit:
            break
        for item in items:
            step(item)
    return {"items": items, "count": len(items)}


def _reduce(result, *, pull_request):
    rows = _server_list(result)
    if rows is None:
        return None
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not pull_request and "pull_request" in row:
            # A REST-shaped issue list includes pull requests: dropped.
            continue
        items.append(_project(row, pull_request=pull_request))
        if len(items) >= LIST_MAX:
            break
    return _fit(items)


def reduce_issues(result):
    """`ToolPolicy.reduce` of `github_issues`: `{"items": [...], "count": n}`
    or `None` for an unknown shape."""
    return _reduce(result, pull_request=False)


def reduce_pull_requests(result):
    """`ToolPolicy.reduce` of `github_pull_requests`."""
    return _reduce(result, pull_request=True)


def classify_error(result):
    """`ToolPolicy.classify_error` of the list reads: `rate_limited` when the
    error text carries one of GitHub's rate-limit messages, else
    `tool_error`. The text is read in memory only."""
    raw = " ".join(t for t in (result.texts or ()) if isinstance(t, str))
    text = raw.lower()
    if any(pattern in text for pattern in RATE_LIMIT_PATTERNS):
        return "rate_limited"
    if RATE_LIMIT_TYPE_RE.search(raw):
        return "rate_limited"
    return "tool_error"


# --- Friday-internal reads (same refusals, pins and audit as chat reads) ---


def _read(workspace, actor, tool, args, channel):
    from connectors.manifest import get_manifest
    from connectors.reads import perform_read

    manifest = get_manifest(CONNECTOR)
    policy = manifest.get_tool(tool) if manifest is not None else None
    if policy is None:
        from tools.registry import ReadToolError

        raise ReadToolError("not_available")
    return perform_read(
        manifest,
        policy,
        workspace=workspace,
        actor=actor,
        args=args,
        channel=channel,
        as_data=True,
    ).structured


def read_ci(*, workspace, actor, owner, repo, head_sha, branch="", channel):
    """CI conclusion of `head_sha` (optionally on `branch`). Raises
    `tools.registry.ReadToolError` on any refusal/failure."""
    args = {"owner": owner, "repo": repo}
    if branch:
        args["workflow_runs_filter"] = {"branch": branch}
    return ci_state(_read(workspace, actor, "github_ci_status", args, channel), head_sha=head_sha)


def read_commit(*, workspace, actor, owner, repo, ref, channel):
    """`get_commit` JSON for a SHA or branch name (its `sha` argument)."""
    return _read(
        workspace, actor, "github_branch_head", {"owner": owner, "repo": repo, "sha": ref}, channel
    )


def workspace_has_github(workspace):
    from connectors.services import enabled_binding

    return enabled_binding(workspace, CONNECTOR) is not None
