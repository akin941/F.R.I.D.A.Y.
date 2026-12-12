"""Phase 19 branch 1b (ADR-023 D4): the stale-reservation sweep is on the
default (compose worker) beat, every 5 minutes (lives in config/tests:
kernel-app tests may not import the project config)."""

from config.celery import build_beat_schedule


def test_close_stale_attempts_runs_every_five_minutes_on_the_worker_beat():
    default = build_beat_schedule(runner_mode=False)
    runner = build_beat_schedule(runner_mode=True)
    entry = default["ai-close-stale-attempts"]
    assert entry["task"] == "ai_core.tasks.close_stale_attempts"
    assert entry["schedule"] == 300.0
    assert "ai-close-stale-attempts" not in runner
