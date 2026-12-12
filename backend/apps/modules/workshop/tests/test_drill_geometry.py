"""Phase 7 D9, the runtime drill for branch 2b: a build whose title and
labels hold hostile strings exports an STL whose bytes contain none of
them (the 80-byte header is fixed) and download filenames that carry only
the build id prefix and the version number; the mesh body carries no text
at all; the JSON export keeps the strings byte-for-byte as JSON string
data, served as an `application/json` attachment; no audit row holds
them."""

import json
import logging
import re

import pytest
from django.core.cache import cache

from apps.modules.workshop.geometry.stl import HEADER
from apps.modules.workshop.tests.conftest import BASE, make_spec, new_build, part
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

HOSTILE = (
    "<img src=x onerror=alert(1)>",
    "</script><script>",
    "{{7*7}}",
    "${7*7}",
    "__import__('os').system('id')",
)


@pytest.fixture(autouse=True)
def _empty_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def hostile_build(owner, workspace):
    parts = [
        part(f"part_{index}", label={"text": text, "anchor": "top"})
        for index, text in enumerate(HOSTILE)
    ]
    return new_build(owner, workspace, make_spec(*parts, title=HOSTILE[0]))


def _needles(text):
    encoded = text.encode("utf-8")
    return [encoded, text.encode("utf-16-le"), encoded[:6]]


def test_hostile_text_never_reaches_the_stl_or_a_filename(owner, hostile_build, web_client, caplog):
    caplog.set_level(logging.DEBUG)
    client = web_client(owner)
    base = f"{BASE}/builds/{hostile_build.pk}/versions/1"
    stl = client.get(f"{base}/export.stl")
    assert stl.status_code == 200
    data = stl.content
    assert data[:80] == HEADER
    for text in HOSTILE:
        for needle in _needles(text):
            assert needle not in data
    exported = client.get(f"{base}/export.json")
    for response, extension in ((stl, "stl"), (exported, "json")):
        assert re.fullmatch(
            rf'attachment; filename="workshop-[0-9a-f]{{8}}-v1\.{extension}"',
            response["Content-Disposition"],
        )
    # The JSON export: the strings are JSON string data, byte-for-byte.
    assert exported["Content-Type"] == "application/json; charset=utf-8"
    assert exported["X-Content-Type-Options"] == "nosniff"
    body = json.loads(exported.content)
    assert body["title"] == HOSTILE[0]
    assert [row["label"]["text"] for row in body["parts"]] == list(HOSTILE)
    # The mesh body carries numbers and part ids only.
    mesh = client.get(f"{base}/mesh")
    assert mesh["Content-Type"] == "application/json"
    for text in HOSTILE:
        assert text.encode("utf-8") not in mesh.content
        assert json.dumps(text).encode("utf-8") not in mesh.content
    # No audit row and no log line carries the text.
    for row in AuditLog.objects.all():
        flattened = json.dumps(row.metadata, ensure_ascii=False) + str(row.action)
        assert not any(text in flattened for text in HOSTILE)
    assert not any(text in caplog.text for text in HOSTILE)
