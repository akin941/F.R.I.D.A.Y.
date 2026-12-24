"""frontend/e2e/reset-backend.sh ERASES a database, so it may run only in
GitHub Actions on the e2e job's throwaway one. Here `uv` is a stub and
`psycopg` a fake: no case can reach a real database."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "frontend" / "e2e" / "reset-backend.sh"
ALLOWED = {
    "E2E_DISPOSABLE_DATABASE": "1",
    "GITHUB_ACTIONS": "true",
    "DATABASE_URL": "postgres://u:p@localhost:5432/friday_e2e_disposable",
}

FAKE_UV = """#!/bin/sh
echo "uv $*" >> "$CALLS"
if [ "$3" = "-" ]; then exec "$REAL_PYTHON" -; fi
"""

FAKE_PSYCOPG = """
import os


class Connection:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        with open(os.environ["CALLS"], "a") as calls:
            calls.write(f"sql {sql}\\n")
        return self

    def fetchone(self):
        return (os.environ["FAKE_DATABASE"],)


def connect(*args, **kwargs):
    return Connection()
"""


@pytest.fixture
def reset(tmp_path):
    (tmp_path / "uv").write_text(FAKE_UV)
    (tmp_path / "uv").chmod(0o755)
    (tmp_path / "psycopg.py").write_text(FAKE_PSYCOPG)
    calls = tmp_path / "calls"

    def run(env, connected_to="friday_e2e_disposable"):
        calls.write_text("")
        result = subprocess.run(
            ["bash", str(SCRIPT)],
            env={
                "PATH": f"{tmp_path}{os.pathsep}/usr/bin{os.pathsep}/bin",
                "PYTHONPATH": str(tmp_path),
                "REAL_PYTHON": sys.executable,
                "CALLS": str(calls),
                "FAKE_DATABASE": connected_to,
                **env,
            },
            capture_output=True,
            text=True,
        )
        return result, calls.read_text()

    return run


@pytest.mark.parametrize("name", sorted(ALLOWED))
def test_refuses_when_a_condition_is_missing(reset, name):
    result, calls = reset({key: value for key, value in ALLOWED.items() if key != name})
    assert result.returncode == 1
    assert name in result.stderr and "nothing was erased" in result.stderr
    assert calls == ""


@pytest.mark.parametrize(
    "override",
    [
        {"E2E_DISPOSABLE_DATABASE": "true"},
        {"GITHUB_ACTIONS": "1"},
        {"DATABASE_URL": "postgres://u:p@localhost:5433/jarvis"},
        {"DATABASE_URL": "postgres://u:p@localhost:5432/friday"},
        {"DATABASE_URL": "postgres://u:p@localhost:5432/friday_e2e_disposable2"},
        {"DATABASE_URL": "postgres://u:p@localhost:5432/jarvis?x=/friday_e2e_disposable"},
        {"DATABASE_URL": "postgres://u:p@localhost:5432/friday_e2e_disposable?dbname=jarvis"},
        {"DATABASE_URL": "postgres://u:p@db.example:5432/friday_e2e_disposable"},
    ],
    ids=str,
)
def test_refuses_a_wrong_value(reset, override):
    result, calls = reset(ALLOWED | override)
    assert result.returncode == 1
    assert "nothing was erased" in result.stderr
    assert calls == ""


def test_refuses_when_the_server_reports_another_database(reset):
    result, calls = reset(ALLOWED, connected_to="jarvis")
    assert result.returncode == 1
    assert "connected to jarvis; nothing was erased" in result.stderr
    assert "DROP" not in calls and "manage.py" not in calls


# A line of shell that starts something in the background: a single `&`
# anywhere (not `&&`, `2>&1`, `&>log`, `|&`), or a command made for it.
BACKGROUND = re.compile(r"(?<![&<>|\\])&(?![&>])|\b(?:nohup|setsid|disown|coproc)\b")


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("uv run server &", True),
        ("uv run server & # the API", True),
        ("(uv run server &)", True),
        ("uv run server > log 2>&1 & echo started", True),
        ("uv run server &> log &", True),
        ("nohup uv run server", True),
        ("uv sync && uv run pytest", False),
        ("uv run pytest > log 2>&1", False),
        ("uv run pytest &> log", False),
        ("uv run pytest |& tee log", False),
    ],
)
def test_the_background_pattern(line, found):
    assert bool(BACKGROUND.search(line)) is found


def test_no_ci_job_leaves_uv_running_in_the_background():
    """`uv run` holds uv's cache lock until its command exits, so one left in
    the background makes setup-uv's post step (`uv cache prune`) wait five
    minutes and fail the job. Start servers with `.venv/bin/python`."""
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]
    background = [
        line.strip()
        for job in jobs.values()
        for step in job.get("steps", [])
        for line in step.get("run", "").splitlines()
        if BACKGROUND.search(line)
    ]
    assert background == [".venv/bin/python manage.py runserver 0.0.0.0:8001 &"]


def test_runs_with_the_e2e_jobs_own_environment(reset):
    job = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]["e2e"]
    env = {key: str(job["env"][key]) for key in ("E2E_DISPOSABLE_DATABASE", "DATABASE_URL")}
    result, calls = reset(env | {"GITHUB_ACTIONS": "true"})
    assert result.returncode == 0, result.stderr
    assert job["services"]["postgres"]["env"]["POSTGRES_DB"] == "friday_e2e_disposable"
    assert "sql DROP SCHEMA public CASCADE" in calls
    assert calls.count("manage.py") == 3
