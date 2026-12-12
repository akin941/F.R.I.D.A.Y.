"""Phase 7 D7/D11 (branch 2b): the mesh endpoint (base64 Float32/Uint32 LE,
label anchors, bboxes, totals, immutable caching keyed by `spec_sha256` and
`GEOMETRY_VERSION`), the STL and JSON downloads (filename rule, audit row,
the canonical spec), and the `-0.0` normalisation (branch 1 review
follow-up: `jsonb` has no negative zero, so the stored hash must match a
re-read)."""

import base64
import json
import re
import struct
import time

import pytest
from django.core.cache import cache

from ai_core.models import ModelUsage
from apps.modules.workshop import geometry, views_export
from apps.modules.workshop import preflight as pack
from apps.modules.workshop import spec as spec_module
from apps.modules.workshop.geometry.stl import write_stl
from apps.modules.workshop.models import WorkshopVersion
from apps.modules.workshop.tests.conftest import BASE, clock_spec, make_spec, new_build, part
from audit.models import AuditLog
from ops import preflight as ops_preflight
from ops.preflight import FAIL, PASS

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _empty_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def build(owner, workspace):
    return new_build(owner, workspace, versions=2)


def _url(build, number, tail):
    return f"{BASE}/builds/{build.pk}/versions/{number}/{tail}"


def _decode(fmt, text):
    raw = base64.b64decode(text)
    size = struct.calcsize("<" + fmt)
    assert len(raw) % size == 0
    return list(struct.unpack(f"<{len(raw) // size}{fmt}", raw))


def test_mesh_body_decodes_to_the_tessellated_parts(owner, build, web_client):
    response = web_client(owner).get(_url(build, 1, "mesh"))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response["Cache-Control"] == "private, max-age=31536000, immutable"
    assert response["X-Content-Type-Options"] == "nosniff"
    body = json.loads(response.content)
    version = build.versions.get(number=1)
    meshes = geometry.tessellate(version.spec)
    assert body["geometry_version"] == geometry.GEOMETRY_VERSION
    assert [row["id"] for row in body["parts"]] == [mesh.id for mesh in meshes]
    for row, mesh in zip(body["parts"], meshes, strict=True):
        positions = _decode("f", row["positions"])
        indices = _decode("I", row["indices"])
        assert indices == mesh.indices
        assert positions == pytest.approx(mesh.positions, rel=1e-6, abs=1e-5)
        assert row["vertex_count"] == len(positions) // 3 == mesh.vertex_count
        assert row["triangle_count"] == len(indices) // 3
        assert len(row["bbox"]) == 2 and all(len(corner) == 3 for corner in row["bbox"])
        if mesh.label_anchor is None:
            assert row["label_anchor"] is None
        else:
            # The anchor is one of the decoded vertices, exactly (Float32).
            triples = {tuple(positions[i : i + 3]) for i in range(0, len(positions), 3)}
            assert tuple(row["label_anchor"]) in triples
    assert body["totals"] == {
        "parts": 2,
        "vertices": sum(mesh.vertex_count for mesh in meshes),
        "triangles": version.triangle_count,
    }
    assert body["totals"]["triangles"] == spec_module.spec_triangles(version.spec)
    assert not ModelUsage.objects.exists()


def test_mesh_is_cached_by_spec_hash_and_geometry_version(owner, build, web_client, monkeypatch):
    calls = []
    real = views_export.mesh_body

    def counting(spec):
        calls.append(1)
        return real(spec)

    monkeypatch.setattr(views_export, "mesh_body", counting)
    client = web_client(owner)
    version = build.versions.get(number=1)
    first = client.get(_url(build, 1, "mesh")).content
    assert client.get(_url(build, 1, "mesh")).content == first
    assert len(calls) == 1
    key = views_export.mesh_cache_key(version.spec_sha256)
    assert version.spec_sha256 in key and f"g{geometry.GEOMETRY_VERSION}" in key
    assert cache.get(key) == first.decode()
    # A tessellator change (a new GEOMETRY_VERSION) is a new key: a miss.
    monkeypatch.setattr(geometry, "GEOMETRY_VERSION", geometry.GEOMETRY_VERSION + 1)
    bumped = views_export.mesh_cache_key(version.spec_sha256)
    assert bumped != key
    assert views_export.mesh_cache_key(version.spec_sha256, 1) == key
    again = json.loads(client.get(_url(build, 1, "mesh")).content)
    assert len(calls) == 2 and again["geometry_version"] == geometry.GEOMETRY_VERSION


def test_mesh_survives_a_cache_outage(owner, build, web_client, monkeypatch):
    def broken(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr(views_export.cache, "get", broken)
    monkeypatch.setattr(views_export.cache, "set", broken)
    response = web_client(owner).get(_url(build, 1, "mesh"))
    assert response.status_code == 200
    assert json.loads(response.content)["totals"]["parts"] == 2


def test_stl_download(owner, build, web_client):
    response = web_client(owner).get(_url(build, 2, "export.stl"))
    assert response.status_code == 200
    assert response["Content-Type"] == "model/stl"
    prefix = build.pk.hex[:8]
    assert response["Content-Disposition"] == (f'attachment; filename="workshop-{prefix}-v2.stl"')
    assert response["Cache-Control"] == "private, no-store"
    version = build.versions.get(number=2)
    assert response.content == write_stl(version.spec)
    assert int(response["Content-Length"]) == 84 + 50 * version.triangle_count
    audit = AuditLog.objects.get(action="workshop.exported")
    assert audit.metadata == {"build_id": str(build.pk), "format": "stl", "number": 2}
    assert not ModelUsage.objects.exists()


def test_json_download_is_the_canonical_spec(owner, build, web_client):
    response = web_client(owner).get(_url(build, 1, "export.json"))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json; charset=utf-8"
    assert response["Content-Disposition"] == (
        f'attachment; filename="workshop-{build.pk.hex[:8]}-v1.json"'
    )
    version = build.versions.get(number=1)
    assert response.content.decode("utf-8") == spec_module.canonical_json(version.spec)
    # It validates unchanged (a later import can take it as is).
    parsed = spec_module.parse_output(response.content.decode("utf-8"))
    assert spec_module.validate_spec(parsed) == parsed == version.spec
    assert spec_module.spec_sha256(parsed) == version.spec_sha256
    audit = AuditLog.objects.get(action="workshop.exported")
    assert audit.metadata["format"] == "json" and audit.metadata["number"] == 1


def test_filenames_never_carry_the_title(owner, workspace, web_client):
    build = new_build(owner, workspace, make_spec(part("a"), title="Gizli başlık"))
    client = web_client(owner)
    for tail in ("export.stl", "export.json"):
        disposition = client.get(_url(build, 1, tail))["Content-Disposition"]
        assert re.fullmatch(
            r'attachment; filename="workshop-[0-9a-f]{8}-v1\.(stl|json)"', disposition
        )
        assert "Gizli" not in disposition


def test_missing_version_is_not_found(owner, build, web_client):
    client = web_client(owner)
    for tail in ("mesh", "export.stl", "export.json"):
        assert client.get(_url(build, 9, tail)).status_code == 404
    assert not AuditLog.objects.filter(action="workshop.exported").exists()


# --- -0.0 (branch 1 review follow-up) ---------------------------------------------


def _negative_zero_spec():
    spec = clock_spec()
    spec["parts"][0]["transform"] = {
        "position": [-0.0, 0.0, -0.0],
        "rotation": [0, -0.0, 0],
        "scale": [1, 1, 1],
    }
    spec["parts"][1]["params"]["bore_radius"] = 2.0
    spec["parts"][0]["params"]["x"] = 120.0
    return spec


def test_validate_spec_turns_negative_zero_into_zero():
    clean = spec_module.validate_spec(_negative_zero_spec())
    position = clean["parts"][0]["transform"]["position"]
    assert position == [0.0, 0.0, 0.0]
    assert all(str(value) == "0.0" for value in position)
    assert "-0" not in spec_module.canonical_json(clean)
    # Integers stay integers; only float zeros are rewritten.
    assert clean["parts"][0]["transform"]["rotation"][0] == 0
    assert type(clean["parts"][0]["transform"]["rotation"][0]) is int
    patched = spec_module.apply_patch(
        clean,
        {
            "schema": spec_module.PATCH_SCHEMA,
            "title": None,
            "ops": [
                {
                    "op": "update",
                    "id": "hour_gear",
                    "set": {
                        "transform": {
                            "position": [-0.0, 0, 6],
                            "rotation": [0, 0, -0.0],
                            "scale": [1, 1, 1],
                        }
                    },
                }
            ],
        },
    )
    assert "-0" not in spec_module.canonical_json(patched)


def test_a_negative_zero_spec_hashes_the_same_after_the_database(owner, workspace, web_client):
    build = new_build(owner, workspace, _negative_zero_spec())
    stored = WorkshopVersion.objects.get(build=build, number=1)  # re-read from Postgres
    assert spec_module.spec_sha256(stored.spec) == stored.spec_sha256
    assert spec_module.spec_sha256(spec_module.validate_spec(_negative_zero_spec())) == (
        stored.spec_sha256
    )
    exported = web_client(owner).get(_url(build, 1, "export.json")).content.decode("utf-8")
    assert exported == spec_module.canonical_json(stored.spec)
    assert spec_module.spec_sha256(json.loads(exported)) == stored.spec_sha256


# --- the tessellator self-test preflight row (D13) ------------------------------


def _geometry_row():
    return {row.name: row for row in ops_preflight.run_registered_checks()}["workshop_geometry"]


def test_geometry_preflight_row(monkeypatch):
    row = _geometry_row()
    assert row.status == PASS
    assert f"golden {pack.GOLDEN_TRIANGLES} triangles" in row.detail
    assert f"STL {84 + 50 * pack.GOLDEN_TRIANGLES} bytes" in row.detail
    real = geometry.tessellate
    monkeypatch.setattr(geometry, "tessellate", lambda spec: real(spec)[1:])
    assert _geometry_row().status == FAIL

    def boom(spec):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(geometry, "tessellate", boom)
    row = _geometry_row()
    assert row.status == FAIL and "secret" not in row.detail


def test_a_150k_triangle_mesh_body_in_time(owner, workspace, web_client):
    from apps.modules.workshop.tests.test_geometry import max_triangle_spec

    build = new_build(owner, workspace, max_triangle_spec())
    started = time.perf_counter()
    response = web_client(owner).get(_url(build, 1, "mesh"))
    finished = time.perf_counter()
    assert response.status_code == 200
    body = json.loads(response.content)
    assert body["totals"]["triangles"] == 150_000
    print(  # recorded in ADR-026 "As landed" (decision 4); -s shows it
        f"\n150k-triangle mesh request (uncached): {finished - started:.2f}s, "
        f"{len(response.content) / 1e6:.1f} MB"
    )
    assert finished - started < 20
