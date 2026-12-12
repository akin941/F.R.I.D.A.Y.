"""Phase 7 D2, D4, D10: immutable versions, the in-flight constraint,
builds and changes through the services, revert, the shelf, trash/restore
and retention. No gateway call anywhere (ModelUsage stays empty)."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from ai_core.models import ModelUsage
from apps.modules.workshop import services
from apps.modules.workshop import spec as S
from apps.modules.workshop.models import (
    DEFAULT_TITLE,
    ImmutableVersion,
    WorkshopBuild,
    WorkshopCall,
    WorkshopVersion,
)
from apps.modules.workshop.tasks import retention
from apps.modules.workshop.tests.conftest import (
    age,
    clock_spec,
    in_flight_call,
    new_build,
    part,
)
from audit.models import AuditLog
from core.channels import CHANNEL_CLI, CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run

pytestmark = pytest.mark.django_db


def patch(*ops, title=None):
    return {"schema": S.PATCH_SCHEMA, "title": title, "ops": list(ops)}


# --- immutability -----------------------------------------------------------


def test_versions_refuse_save_and_queryset_update(owner, workspace):
    build = new_build(owner, workspace)
    version = build.current_version
    version.instruction = "rewritten"
    with pytest.raises(ImmutableVersion):
        version.save()
    with pytest.raises(ImmutableVersion):
        WorkshopVersion.objects.filter(pk=version.pk).update(instruction="x")
    with pytest.raises(ImmutableVersion):
        WorkshopVersion.objects.bulk_update([version], ["instruction"])
    assert WorkshopVersion.objects.get(pk=version.pk).instruction == ""


def test_version_numbers_are_unique_per_build(owner, workspace):
    build = new_build(owner, workspace)
    with pytest.raises(IntegrityError), transaction.atomic():
        WorkshopVersion.objects.create(
            workspace=workspace,
            build=build,
            number=1,
            spec=clock_spec(),
            spec_sha256="x",
            origin="build",
            part_count=2,
            triangle_count=1,
        )


def test_one_call_in_flight_per_workspace_is_a_database_rule(
    owner, workspace, member, member_workspace
):
    first = new_build(owner, workspace)
    second = new_build(owner, workspace)
    in_flight_call(first, owner)
    with pytest.raises(IntegrityError) as exc, transaction.atomic():
        in_flight_call(second, owner, status=WorkshopCall.Status.RUNNING)
    assert services.is_in_flight_violation(exc.value)
    # Finished calls never block; another workspace is independent.
    WorkshopCall.objects.create(
        workspace=workspace, build=second, kind="build", status="succeeded", requested_by=owner
    )
    theirs = WorkshopBuild.objects.create(workspace=member_workspace, created_by=member)
    in_flight_call(theirs, member)
    assert not services.is_in_flight_violation(IntegrityError("other constraint"))


# --- builds, versions, changes ------------------------------------------------


def test_a_build_takes_its_title_from_the_first_spec_and_is_audited(owner, workspace):
    build = services.create_build(actor=owner, workspace=workspace, channel=CHANNEL_WEB)
    assert build.title == DEFAULT_TITLE and build.current_version is None
    version = services.create_build_version(build=build, spec=clock_spec(), actor=owner)
    build.refresh_from_db()
    assert build.title == "Saat mekanizması"
    assert (version.number, version.origin, version.part_count) == (1, "build", 2)
    assert version.triangle_count == S.spec_triangles(clock_spec())
    assert version.spec_sha256 == S.spec_sha256(clock_spec())
    actions = list(
        AuditLog.objects.filter(action__startswith="workshop.")
        .order_by("created_at")
        .values_list("action", "metadata")
    )
    assert [a for a, _ in actions] == ["workshop.build_created", "workshop.version_created"]
    assert actions[1][1]["origin"] == "build" and actions[1][1]["number"] == 1
    assert "Saat" not in str(actions)  # no title or label text in audit rows


def test_an_invalid_spec_stores_nothing(owner, workspace):
    build = services.create_build(actor=owner, workspace=workspace, channel=CHANNEL_WEB)
    spec = clock_spec()
    spec["parts"][0]["params"]["x"] = 0
    with pytest.raises(services.WorkshopInvalidOutput) as exc:
        services.create_build_version(build=build, spec=spec)
    assert (exc.value.code, exc.value.reason) == ("workshop_invalid_output", "range")
    assert exc.value.path == "$.parts[0].params.x"
    assert not WorkshopVersion.objects.exists()


def test_a_change_is_a_new_version_and_stale_bases_are_refused(owner, workspace):
    build = new_build(owner, workspace)
    v1 = build.current_version
    v2 = services.create_change_version(
        build=build,
        base_version=v1,
        patch=patch({"op": "add", "part": part("spacer", parent="base_plate")}),
        instruction="Bir ara parça ekle",
    )
    assert (v2.number, v2.origin, v2.parent_id) == (2, "change", v1.pk)
    assert WorkshopVersion.objects.get(pk=v1.pk).spec == clock_spec()  # untouched
    with pytest.raises(services.WorkshopStaleBase) as exc:
        services.create_change_version(build=build, base_version=v1, patch=patch(title="x"))
    assert exc.value.code == "workshop_stale_base"
    with pytest.raises(services.WorkshopNoChange):
        services.create_change_version(build=build, base_version=v2, patch=patch())
    with pytest.raises(services.WorkshopInvalidOutput) as exc:
        services.create_change_version(
            build=build,
            base_version=v2,
            patch=patch({"op": "remove", "id": "nope", "cascade": True}),
        )
    assert exc.value.reason == "patch"
    assert build.versions.count() == 2


def test_revert_copies_a_version_with_zero_model_calls(owner, workspace):
    build = new_build(owner, workspace, versions=2)
    v1 = build.versions.get(number=1)
    v3 = services.revert(build=build, number=1, actor=owner, channel=CHANNEL_WEB)
    assert (v3.number, v3.origin, v3.parent_id, v3.instruction) == (3, "revert", v1.pk, "")
    assert v3.spec == v1.spec and v3.spec_sha256 == v1.spec_sha256
    build.refresh_from_db()
    assert build.current_version_id == v3.pk
    with pytest.raises(services.WorkshopNoChange) as exc:
        services.revert(build=build, number=3, actor=owner, channel=CHANNEL_WEB)
    assert exc.value.code == "workshop_no_change"
    with pytest.raises(services.WorkshopNoChange):  # v1's spec is already current
        services.revert(build=build, number=1, actor=owner, channel=CHANNEL_WEB)
    assert AuditLog.objects.filter(action="workshop.reverted").count() == 1
    assert not ModelUsage.objects.exists()


def test_the_version_limit(owner, workspace, settings):
    settings.WORKSHOP_MAX_VERSIONS_PER_BUILD = 2
    build = new_build(owner, workspace, versions=2)
    with pytest.raises(services.WorkshopVersionLimit) as exc:
        services.revert(build=build, number=1, actor=owner, channel=CHANNEL_WEB)
    assert exc.value.code == "workshop_version_limit"
    assert build.versions.count() == 2


def test_owner_checks(owner, workspace, member, firm):
    build = new_build(owner, workspace)
    with pytest.raises(services.WorkshopPermissionDenied) as exc:
        services.revert(build=build, number=1, actor=owner, channel=CHANNEL_CLI)
    assert exc.value.code == "channel_forbidden"
    with pytest.raises(services.WorkshopPermissionDenied) as exc:
        services.trash_build(build=build, actor=member, channel=CHANNEL_WEB)
    assert exc.value.code == "owner_required"
    with pytest.raises(services.WorkshopPermissionDenied) as exc:
        services.create_build(actor=owner, workspace=firm, channel=CHANNEL_WEB)
    assert (exc.value.code, exc.value.reason) == ("permission_denied", "personal_only")
    with unattended_run(
        "r1", allowed_purposes=frozenset({"workshop.build"}), on_denied=lambda denial: None
    ):
        with pytest.raises(UnattendedDenied):
            services.create_build(actor=owner, workspace=workspace, channel=CHANNEL_WEB)


def test_update_build_rules(owner, workspace):
    build = new_build(owner, workspace)
    row = services.update_build(
        build=build,
        actor=owner,
        channel=CHANNEL_WEB,
        title="Masa saati",
        on_shelf=True,
        provider_class="local",
    )
    assert (row.title, row.on_shelf, row.provider_class) == ("Masa saati", True, "local")
    for title in ("", " x", "x" * 81, "a\nb"):
        with pytest.raises(services.WorkshopError) as exc:
            services.update_build(build=build, actor=owner, channel=CHANNEL_WEB, title=title)
        assert exc.value.code == "invalid"
    with pytest.raises(services.WorkshopError):
        services.update_build(build=build, actor=owner, channel=CHANNEL_WEB, provider_class="gpu")


# --- trash, restore, retention ---------------------------------------------------


def test_trash_and_restore_are_reversible_and_refused_while_busy(owner, workspace):
    build = new_build(owner, workspace)
    call = in_flight_call(build, owner)
    with pytest.raises(services.WorkshopBusy) as exc:
        services.trash_build(build=build, actor=owner, channel=CHANNEL_WEB)
    assert (exc.value.code, exc.value.status) == ("workshop_busy", 409)
    call.status = WorkshopCall.Status.SUCCEEDED
    call.save()
    services.trash_build(build=build, actor=owner, channel=CHANNEL_WEB)
    assert not WorkshopBuild.objects.filter(pk=build.pk).exists()
    with pytest.raises(services.WorkshopInvalidTransition):
        services.trash_build(build=build, actor=owner, channel=CHANNEL_WEB)
    restored = services.restore_build(build=build, actor=owner, channel=CHANNEL_WEB)
    assert restored.deleted_at is None and restored.on_shelf is False
    assert sorted(
        AuditLog.objects.filter(action__in=["workshop.trashed", "workshop.restored"]).values_list(
            "action", flat=True
        )
    ) == ["workshop.restored", "workshop.trashed"]


def test_retention_moves_unsaved_builds_to_the_trash(owner, workspace, settings):
    old = new_build(owner, workspace)
    age(old, 15)
    old_unfinished = new_build(owner, workspace, versions=0)
    age(old_unfinished, 15)
    shelved = new_build(owner, workspace, on_shelf=True)
    age(shelved, 100)
    young = new_build(owner, workspace)
    busy = new_build(owner, workspace)
    age(busy, 15)
    in_flight_call(busy, owner)
    # An old build with a recent call is still active.
    active = new_build(owner, workspace)
    age(active, 15)
    WorkshopCall.objects.create(
        workspace=workspace, build=active, kind="change", status="failed", requested_by=owner
    )
    assert retention() == {
        "expired": 2,
        "purged": 0,
        "references_expired": 0,
        "references_purged": 0,
    }
    live = set(WorkshopBuild.objects.values_list("pk", flat=True))
    assert live == {shelved.pk, young.pk, busy.pk, active.pk}
    trashed = AuditLog.objects.filter(action="workshop.trashed")
    assert {row.metadata["reason"] for row in trashed} == {"retention"}
    # A restored expired build goes to the shelf so the sweep leaves it.
    services.restore_build(build=old, actor=owner, channel=CHANNEL_WEB)
    assert WorkshopBuild.objects.get(pk=old.pk).on_shelf
    assert retention() == {
        "expired": 0,
        "purged": 0,
        "references_expired": 0,
        "references_purged": 0,
    }


def test_the_trash_is_purged_after_its_window_and_usage_rows_stay(owner, workspace):
    stale = new_build(owner, workspace, versions=2)
    call = WorkshopCall.objects.create(
        workspace=workspace, build=stale, kind="build", status="succeeded", requested_by=owner
    )
    usage = ModelUsage.objects.create(workspace=workspace, purpose="workshop.build")
    services.trash_build(build=stale, actor=owner, channel=CHANNEL_WEB)
    WorkshopBuild.all_objects.filter(pk=stale.pk).update(
        deleted_at=timezone.now() - timedelta(days=31)
    )
    fresh = new_build(owner, workspace)
    services.trash_build(build=fresh, actor=owner, channel=CHANNEL_WEB)
    assert retention() == {
        "expired": 0,
        "purged": 1,
        "references_expired": 0,
        "references_purged": 0,
    }
    assert list(WorkshopBuild.all_objects.values_list("pk", flat=True)) == [fresh.pk]
    assert not WorkshopVersion.objects.filter(build_id=stale.pk).exists()
    assert not WorkshopCall.objects.filter(pk=call.pk).exists()
    assert ModelUsage.objects.filter(pk=usage.pk).exists()
    purged = AuditLog.objects.get(action="workshop.purged")
    assert purged.metadata["versions"] == 2 and purged.metadata["calls"] == 1


def test_status_sums_only_this_workspaces_workshop_usage(owner, workspace, member_workspace):
    from decimal import Decimal

    ModelUsage.objects.create(
        workspace=workspace, purpose="workshop.build", estimated_cost=Decimal("0.10")
    )
    ModelUsage.objects.create(
        workspace=workspace, purpose="workshop.change", estimated_cost=Decimal("0.05")
    )
    ModelUsage.objects.create(workspace=workspace, purpose="chat", estimated_cost=Decimal("1"))
    ModelUsage.objects.create(
        workspace=member_workspace, purpose="workshop.build", estimated_cost=Decimal("2")
    )
    old = ModelUsage.objects.create(
        workspace=workspace, purpose="workshop.build", estimated_cost=Decimal("3")
    )
    ModelUsage.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2))
    assert services.today_spent(workspace) == Decimal("0.15")
