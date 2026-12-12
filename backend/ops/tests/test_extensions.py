"""Phase 7 D13 (ADR-026 decision 1): the kernel's registration point for
module-pack preflight checks. A registered fake check runs after the kernel
checks in `manage.py preflight` and prints in the same format; a crashing
check is one `fail` row; an empty registry (the kernel-only job) is fine.
No module pack is imported here."""

from io import StringIO

import pytest
from django.core.management import call_command

from ops import extensions, preflight
from ops.preflight import FAIL, PASS, CheckResult


@pytest.fixture
def empty_registry(monkeypatch):
    monkeypatch.setattr(extensions, "_REGISTRY", {})
    return extensions._REGISTRY


def test_register_and_list(empty_registry):
    def fake():
        return [CheckResult("fake_pack", PASS, "ok")]

    extensions.register_preflight("fake_pack", fake)
    extensions.register_preflight("fake_pack", fake)  # replace by name, no duplicate
    assert extensions.registered_preflight() == [("fake_pack", fake)]
    assert preflight.run_registered_checks() == [CheckResult("fake_pack", PASS, "ok")]
    extensions.unregister_preflight("fake_pack")
    assert extensions.registered_preflight() == []


def test_bad_registrations_are_refused(empty_registry):
    with pytest.raises(ValueError):
        extensions.register_preflight("", lambda: [])
    with pytest.raises(TypeError):
        extensions.register_preflight("x", "not callable")


def test_an_empty_registry_gives_no_rows(empty_registry):
    assert preflight.run_registered_checks() == []


def test_a_crashing_check_is_one_fail_row(empty_registry):
    def boom():
        raise RuntimeError("secret detail")

    extensions.register_preflight("boom_pack", boom)
    [row] = preflight.run_registered_checks()
    assert (row.name, row.status) == ("boom_pack", FAIL)
    assert "secret" not in row.detail


@pytest.mark.django_db
def test_the_command_prints_registered_rows_after_the_kernel_checks(empty_registry, monkeypatch):
    monkeypatch.setattr(
        preflight,
        "run_preflight",
        lambda **kwargs: [CheckResult("kernel_row", PASS, "kernel")],
    )
    extensions.register_preflight("fake_pack", lambda: [CheckResult("fake_pack", PASS, "fake")])
    out = StringIO()
    call_command("preflight", "--no-model-calls", stdout=out)
    lines = out.getvalue().strip().splitlines()
    assert lines.index("PASS  kernel_row  kernel") < lines.index("PASS  fake_pack  fake")
    assert lines[-1] == "2 pass / 0 fail / 0 warn"
