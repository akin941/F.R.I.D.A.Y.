"""Phase 7 D4: the patch applier (pure). Ops apply in order to a copy; the
whole result is validated by D3; any failure leaves the base untouched; an
empty patch (or one that changes nothing) is `NoChange`."""

import copy

import pytest

from apps.modules.workshop import spec as S
from apps.modules.workshop.tests.conftest import clock_spec, part


def patch(*ops, title=None):
    return {"schema": S.PATCH_SCHEMA, "title": title, "ops": list(ops)}


def bad(base, doc, reason="patch", path=None):
    before = copy.deepcopy(base)
    with pytest.raises(S.SpecError) as exc:
        S.apply_patch(base, doc)
    assert exc.value.reason == reason, (exc.value.reason, exc.value.path)
    if path is not None:
        assert exc.value.path == path
    assert base == before  # never mutated


def test_update_replaces_whole_fields():
    base = clock_spec()
    params = {"teeth": 60, "module": 1.0, "thickness": 3, "bore_radius": 2}
    result = S.apply_patch(
        base, patch({"op": "update", "id": "hour_gear", "set": {"params": params}})
    )
    assert result["parts"][1]["params"] == params
    assert base["parts"][1]["params"]["teeth"] == 48
    # Per field, not a deep merge: a partial params object is the whole value.
    bad(
        base,
        patch({"op": "update", "id": "hour_gear", "set": {"params": {"teeth": 60}}}),
        reason="schema",
        path="$.parts[1].params",
    )


def test_add_and_remove_in_order():
    base = clock_spec()
    shaft = part(
        "minute_shaft", kind="cylinder", params={"radius": 1, "height": 30}, parent="hour_gear"
    )
    result = S.apply_patch(
        base,
        patch(
            {"op": "add", "part": shaft},
            {"op": "remove", "id": "minute_shaft", "cascade": False},
            {"op": "add", "part": shaft},
        ),
    )
    assert [p["id"] for p in result["parts"]] == ["base_plate", "hour_gear", "minute_shaft"]


def test_remove_cascade_rules():
    base = clock_spec()
    bad(
        base, patch({"op": "remove", "id": "base_plate", "cascade": False}), path="$.ops[0].cascade"
    )
    leaf = S.apply_patch(base, patch({"op": "remove", "id": "hour_gear", "cascade": False}))
    assert [p["id"] for p in leaf["parts"]] == ["base_plate"]
    # Removing everything leaves no parts: the result fails D3.
    bad(base, patch({"op": "remove", "id": "base_plate", "cascade": True}), reason="schema")
    extra = S.apply_patch(base, patch({"op": "add", "part": part("other")}))
    cascaded = S.apply_patch(extra, patch({"op": "remove", "id": "base_plate", "cascade": True}))
    assert [p["id"] for p in cascaded["parts"]] == ["other"]


def test_op_rules():
    base = clock_spec()
    bad(base, patch({"op": "add", "part": part("base_plate")}), path="$.ops[0].part.id")
    bad(
        base,
        patch({"op": "update", "id": "ghost", "set": {"material": "gold"}}),
        path="$.ops[0].id",
    )
    bad(base, patch({"op": "remove", "id": "ghost", "cascade": True}), path="$.ops[0].id")
    bad(base, patch({"op": "update", "id": "hour_gear", "set": {"kind": "box"}}))
    bad(base, patch({"op": "update", "id": "hour_gear", "set": {"id": "x"}}))
    bad(base, patch({"op": "update", "id": "hour_gear", "set": {}}))
    bad(base, patch({"op": "remove", "id": "hour_gear"}))  # cascade is required
    bad(base, patch({"op": "rename", "id": "hour_gear"}))
    bad(base, {"schema": S.PATCH_SCHEMA, "ops": []})  # title is required (may be null)
    bad(base, {"schema": "friday.workshop/v1", "title": None, "ops": []})
    bad(base, {**patch(), "extra": 1})


def test_result_is_validated_whole():
    base = clock_spec()
    bad(
        base,
        patch({"op": "update", "id": "hour_gear", "set": {"parent": "hour_gear"}}),
        reason="cycle",
    )
    bad(
        base,
        patch({"op": "update", "id": "hour_gear", "set": {"material": "mithril"}}),
        reason="schema",
    )
    bad(base, patch(title="bad" + chr(0x202E) + "title"), reason="label", path="$.title")
    bad(base, patch({"op": "add", "part": part("Bad")}), reason="id")


def test_op_cap():
    base = clock_spec()
    ops = [{"op": "update", "id": "base_plate", "set": {"material": "gold"}}] * 51
    bad(base, patch(*ops), path="$.ops")
    S.apply_patch(base, patch(*ops[:50]))


def test_no_change():
    base = clock_spec()
    with pytest.raises(S.NoChange):
        S.apply_patch(base, patch())
    with pytest.raises(S.NoChange):
        S.apply_patch(base, patch(title=base["title"]))
    with pytest.raises(S.NoChange):
        S.apply_patch(
            base, patch({"op": "update", "id": "base_plate", "set": {"material": "brass"}})
        )
    assert S.apply_patch(base, patch(title="Yeni ad"))["title"] == "Yeni ad"


def test_patch_text_is_parsed_strictly():
    doc = S.parse_patch(
        '```json\n{"schema": "friday.workshop.patch/v1", "title": null, "ops": []}\n```'
    )
    assert doc["ops"] == []
    with pytest.raises(S.SpecError) as exc:
        S.parse_patch('{"schema": "friday.workshop.patch/v1", "title": null, "ops": [], "ops": []}')
    assert exc.value.reason == "parse"
