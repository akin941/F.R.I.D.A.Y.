"""Phase 18 D3: the experience collector (every 15 min), the daily review
at 04:55 (after the 04:45 playbook distiller) and the daily prune are static
entries on the compose worker beat, never the runner's, and registered."""

from config.celery import app as celery_app
from config.celery import build_beat_schedule


def _entry(schedule, task):
    return next(e for e in schedule.values() if e["task"] == task)


def test_the_experience_entries_are_on_the_worker_beat_and_registered():
    default = build_beat_schedule(runner_mode=False)
    collect = _entry(default, "assistant.tasks.collect_experience")
    assert collect["schedule"] == 15 * 60.0
    review = _entry(default, "skills.tasks.review_experience")["schedule"]
    assert review.hour == {4} and review.minute == {55}
    distill = _entry(default, "skills.tasks.distill_playbooks")["schedule"]
    assert (min(distill.hour), min(distill.minute)) < (4, 55)
    assert _entry(default, "skills.tasks.prune")
    runner = {e["task"] for e in build_beat_schedule(runner_mode=True).values()}
    celery_app.loader.import_default_modules()
    for task in (
        "assistant.tasks.collect_experience",
        "skills.tasks.review_experience",
        "skills.tasks.prune",
    ):
        assert task not in runner
        assert task in celery_app.tasks
