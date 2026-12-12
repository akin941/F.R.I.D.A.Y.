"""The FakeAdapter's Workshop fixtures (Phase 7 closeout) are what the
pack's own validator accepts: `ai_core` may not import the pack, so its
literals are hand-written, and this test is the drift guard. They are what
`/workshop` answers with under AI_FAKE_PROVIDER (the Playwright e2e)."""

import pytest

from ai_core.adapters.fake import FakeAdapter
from apps.modules.workshop import builder
from apps.modules.workshop import spec as spec_module
from apps.modules.workshop.geometry.stl import write_stl
from apps.modules.workshop.models import WorkshopCall


def _text(purpose):
    return FakeAdapter._text_for(None, purpose, [{"role": "user", "content": "x"}])


def test_the_fake_build_is_a_valid_spec_that_tessellates():
    spec = spec_module.parse_output(_text(builder.PURPOSE_BUILD))
    clean = spec_module.validate_spec(spec)
    assert len(write_stl(clean)) > 84


def test_the_fake_change_is_a_valid_patch_once_and_no_change_twice():
    spec = spec_module.validate_spec(spec_module.parse_output(_text(builder.PURPOSE_BUILD)))
    patch = spec_module.parse_output(_text(builder.PURPOSE_CHANGE))
    changed = spec_module.apply_patch(spec, patch)
    assert changed != spec
    with pytest.raises(spec_module.NoChange):
        spec_module.apply_patch(changed, patch)


def test_the_fake_classify_is_a_known_intent():
    assert builder._parse_intent(_text(builder.PURPOSE[WorkshopCall.Kind.CLASSIFY])) == "change"


def test_the_fake_picture_build_is_a_valid_spec_that_tessellates():
    """Phase 7b D9: `workshop.build_from_image` answers its own valid spec."""
    spec = spec_module.parse_output(_text(builder.PURPOSE_BUILD_FROM_IMAGE))
    clean = spec_module.validate_spec(spec)
    assert clean["title"] == "Sahte görselden yapı"
    assert len(write_stl(clean)) > 84
