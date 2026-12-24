"""The Workshop mesh and exports, branch 2b (Phase 7 brief D7, D11;
ADR-026 decision 4):

- `GET builds/<id>/versions/<n>/mesh`: per part `id`, `positions` (base64
  little-endian `Float32`, local space, mm), `indices` (base64
  little-endian `Uint32`), `label_anchor` (a local vertex `[x, y, z]` or
  null), `bbox` (local `[[min], [max]]`), plus totals. Versions never
  change, so the body is `private, max-age=31536000, immutable`; it is
  built on demand and cached (Redis in the stack) by `spec_sha256` and the
  tessellator's `GEOMETRY_VERSION`.
- `GET builds/<id>/versions/<n>/export.stl`: the binary STL (world
  transforms baked, fixed header).
- `GET builds/<id>/versions/<n>/export.json`: the canonical stored spec.

Both downloads are `attachment; filename="workshop-<build id prefix>-v<n>.<ext>"`
-- never the title or any other spec text -- and write a
`workshop.exported` audit row (`format`, number; no text). Same principals
and scoping as branch 1's reads (owner web only; another workspace's or a
trashed build is a 404). No model call anywhere here.
"""

import base64
import logging
import struct

from django.core.cache import cache
from django.http import HttpResponse
from rest_framework.views import APIView

from apps.modules.workshop import geometry, services
from apps.modules.workshop import spec as spec_module
from apps.modules.workshop.geometry.stl import write_stl
from apps.modules.workshop.views import _PERMISSIONS, _build, _not_found

logger = logging.getLogger(__name__)

MESH_CACHE_TIMEOUT_S = 7 * 24 * 3600
IMMUTABLE = "private, max-age=31536000, immutable"


def mesh_cache_key(spec_sha256, geometry_version=None):
    version = geometry.GEOMETRY_VERSION if geometry_version is None else geometry_version
    return f"workshop:mesh:g{version}:{spec_sha256}"


def _b64(fmt, values):
    return base64.b64encode(struct.pack(f"<{len(values)}{fmt}", *values)).decode("ascii")


def _f32(values):
    """Floats rounded through Float32, as the client will decode them."""
    return [struct.unpack("<f", struct.pack("<f", value))[0] for value in values]


def mesh_body(spec):
    meshes = geometry.tessellate(spec)
    parts = []
    for mesh in meshes:
        low, high = mesh.bbox
        parts.append(
            {
                "id": mesh.id,
                "positions": _b64("f", mesh.positions),
                "indices": _b64("I", mesh.indices),
                "vertex_count": mesh.vertex_count,
                "triangle_count": mesh.triangle_count,
                "label_anchor": _f32(mesh.label_anchor) if mesh.label_anchor else None,
                "bbox": [_f32(low), _f32(high)],
            }
        )
    return {
        "geometry_version": geometry.GEOMETRY_VERSION,
        "parts": parts,
        "totals": {
            "parts": len(parts),
            "vertices": sum(mesh.vertex_count for mesh in meshes),
            "triangles": sum(mesh.triangle_count for mesh in meshes),
        },
    }


def mesh_json(version):
    """The mesh body as JSON text, from the cache or built now."""
    key = mesh_cache_key(version.spec_sha256)
    try:
        body = cache.get(key)
    except Exception:  # a cache outage only costs a rebuild
        logger.warning("workshop mesh cache read failed", exc_info=True)
        body = None
    if body is None:
        body = spec_module.canonical_json(mesh_body(version.spec))
        try:
            cache.set(key, body, MESH_CACHE_TIMEOUT_S)
        except Exception:
            logger.warning("workshop mesh cache write failed", exc_info=True)
    return body


def _version(request, build_id, number):
    """`(build, version)` of a live build of the owner's, or `(None, None)`."""
    build = _build(request, build_id)
    if build is None:
        return None, None
    version = build.versions.filter(number=number).first()
    return (build, version) if version is not None else (None, None)


def export_filename(build, number, extension):
    return f"workshop-{build.pk.hex[:8]}-v{int(number)}.{extension}"


def _download(build, version, request, *, data, content_type, extension, fmt):
    services._audit(build, "workshop.exported", request.user, format=fmt, number=version.number)
    response = HttpResponse(data, content_type=content_type)
    response["Content-Length"] = str(len(data))
    response["Content-Disposition"] = (
        f'attachment; filename="{export_filename(build, version.number, extension)}"'
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class VersionMeshView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, build_id, number):
        _, version = _version(request, build_id, number)
        if version is None:
            return _not_found()
        response = HttpResponse(mesh_json(version), content_type="application/json")
        response["Cache-Control"] = IMMUTABLE
        response["X-Content-Type-Options"] = "nosniff"
        return response


class VersionStlView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, build_id, number):
        build, version = _version(request, build_id, number)
        if version is None:
            return _not_found()
        return _download(
            build,
            version,
            request,
            data=write_stl(version.spec),
            content_type="model/stl",
            extension="stl",
            fmt="stl",
        )


class VersionJsonView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, build_id, number):
        build, version = _version(request, build_id, number)
        if version is None:
            return _not_found()
        return _download(
            build,
            version,
            request,
            data=spec_module.canonical_json(version.spec).encode("utf-8"),
            content_type="application/json; charset=utf-8",
            extension="json",
            fmt="json",
        )
