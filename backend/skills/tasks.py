"""Celery entry points of the `skills` app (Phase 12).

Both are fixed system tasks with static beat entries (`config/celery.py`),
never owner schedules; nothing creates or edits them at run time.

- `skills.tasks.curate` (D16): Sunday 04:15 `TIME_ZONE`, after the 8B weekly
  reflection at 03:30. The curator it runs can only propose
  (`skills.curator`).
- `distill_playbooks` (D17): the nightly playbook distiller. Each repo's call
  runs inside its own unattended context (`skills.playbooks.distill_repo`).
- `skills.tasks.scan_usable` (Phase 18 D2): daily 04:05, the static scanner
  over every usable current version without a scan under the current rules.
- `skills.tasks.review_experience` (Phase 18 D3): daily 04:55, the
  experience review (`skills.experience`); proposals only.
- `skills.tasks.prune` (Phase 18 D3): daily, experience sources past their
  retention.
"""

from celery import shared_task
from django.utils import timezone

from skills import curator, experience, playbooks, ports, services


@shared_task(name="skills.tasks.curate")
def curate():
    """One curator pass per workspace with usable skills, at most once per
    workspace per ISO week."""
    return curator.curate_all()


@shared_task
def distill_playbooks():
    return playbooks.distill_playbooks()


@shared_task(name="skills.tasks.scan_usable")
def scan_usable():
    """Phase 18 D2: a scan row under the current `SCANNER_VERSION` for every
    usable current version lacking one (static rules, no model call). The
    chat path only reads these rows; it never scans."""
    return services.scan_usable_versions()


@shared_task(name="skills.tasks.review_experience")
def review_experience():
    """Phase 18 D3: daily 04:55, one `skills.propose` review per personal
    workspace with enough unused experience sources. It can only propose
    (`skills.experience`)."""
    return experience.review_all()


@shared_task(name="skills.tasks.prune")
def prune():
    """Phase 18 D3: delete experience sources past
    `SKILLS_EXPERIENCE_RETENTION_DAYS`. Returns counts."""
    return {"experience_sources": ports.prune_experience(now=timezone.now())}
