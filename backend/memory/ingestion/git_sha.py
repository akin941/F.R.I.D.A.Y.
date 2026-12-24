"""Commit shas read from git are identifiers, not prose (ADR-012 note
2026-12-19).

About 1 random sha in 240 holds a digit run the scrubber reads as a card,
phone or TCKN. The scrubber's rules stay as they are -- a sha in a commit
message, a branch name or any other text is scrubbed like text. Only a field
its producer filled with git's own object id is carried around the scrub, and
only while its value is exactly a sha.
"""

import re

from memory.ingestion.scrubber import scrub_value
from memory.models import IngestionSource

COMMIT_KIND = "git.commit"
COMMIT_SHA_KEY = "sha"

_GIT_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def is_git_sha(value):
    """Exactly one full lowercase sha1 (40) or sha256 (64) object id."""
    return isinstance(value, str) and _GIT_SHA.fullmatch(value) is not None


def scrub_episode_metadata(metadata, *, source_kind, kind, terms=()):
    """`scrub_value` for an episode's metadata, keeping the `sha` the git
    commit producer read from git. Used by the port before storage and by
    the second scrub before the gateway. Returns (metadata, report)."""
    metadata = metadata or {}
    # The column is JSON: a row that holds no object is scrubbed as it is.
    sha = metadata.get(COMMIT_SHA_KEY) if isinstance(metadata, dict) else None
    if source_kind != IngestionSource.Kind.GIT or kind != COMMIT_KIND or not is_git_sha(sha):
        return scrub_value(metadata, terms=terms)
    rest = {key: value for key, value in metadata.items() if key != COMMIT_SHA_KEY}
    clean, report = scrub_value(rest, terms=terms)
    return {COMMIT_SHA_KEY: sha, **clean}, report
