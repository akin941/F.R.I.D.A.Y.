"""`scripts/pytest_shards.py`: CI's test matrix runs every test exactly once.

The comparison with pytest's real collection is the CI step
`pytest_shards.py --check` (two collections, too slow for a unit test);
these cover the partition and what that step refuses."""

import importlib.util
import re
import tomllib
from pathlib import Path

import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[2]
SCRIPT = BACKEND / "scripts" / "pytest_shards.py"
WORKFLOW = BACKEND.parent / ".github" / "workflows" / "ci.yml"

_spec = importlib.util.spec_from_file_location("pytest_shards", SCRIPT)
pytest_shards = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pytest_shards)


@pytest.mark.parametrize("total", [1, 2, 6, 7])
def test_every_file_is_in_exactly_one_shard(total):
    files = pytest_shards.discover()
    shards = [pytest_shards.shard(files, index, total) for index in range(1, total + 1)]
    assert sorted(name for shard in shards for name in shard) == files
    assert max(map(len, shards)) - min(map(len, shards)) <= 1
    assert "config/tests/test_pytest_shards.py" in files


def test_discovery_skips_the_environment_and_finds_unlisted_apps(tmp_path):
    for name in (
        "b/tests/test_two.py",
        "a/tests/test_one.py",
        "a/tests/helpers.py",
        ".venv/lib/test_vendor.py",
        "node_modules/x/test_js.py",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    assert pytest_shards.discover(tmp_path) == ["a/tests/test_one.py", "b/tests/test_two.py"]


def test_testpaths_cover_every_directory_with_tests():
    """`channels` and `hud` were once missing from `testpaths`: a plain
    `pytest` and CI passed without running their tests. A new app with tests
    must be listed in backend/pyproject.toml."""
    config = tomllib.loads((BACKEND / "pyproject.toml").read_text())
    testpaths = [Path(entry) for entry in config["tool"]["pytest"]["ini_options"]["testpaths"]]
    missed = {
        Path(name).parent.as_posix()
        for name in pytest_shards.discover()
        if not any(Path(name).is_relative_to(entry) for entry in testpaths)
    }
    assert missed == set()


def test_the_check_names_dropped_doubled_and_shrunk_files():
    default = {"a.py": 3, "b.py": 2, "c.py": 1}
    assert pytest_shards.problems(default, default, [["a.py", "c.py"], ["b.py"]]) == []
    found = pytest_shards.problems(
        default, {"a.py": 3, "b.py": 1}, [["a.py", "b.py"], ["a.py"], []]
    )
    assert found == [
        "shard 3 is empty (pytest without arguments runs everything)",
        "a.py: in shards [1, 2]",
        "b.py: 2 test(s) collected, 1 in its shard",
        "c.py: 1 test(s) in no shard",
    ]
    assert pytest_shards.problems({"a.py": 3}, {"a.py": 3, "b.py": 4}, [["a.py", "b.py"]]) == [
        "b.py: 4 test(s) a plain pytest run misses (testpaths)"
    ]
    assert pytest_shards.problems({}, {}, [["a.py"]]) == ["a plain pytest run collected nothing"]


@pytest.mark.parametrize("value", ["0/6", "7/6", "6", "a/b", "1/0"])
def test_a_shard_outside_the_matrix_is_refused(value):
    with pytest.raises(SystemExit) as exc:
        pytest_shards.main(["--shard", value])
    assert exc.value.code == 2


def test_an_empty_shard_is_refused(monkeypatch):
    monkeypatch.setattr(pytest_shards, "discover", lambda: ["a/test_one.py"])
    with pytest.raises(SystemExit) as exc:
        pytest_shards.main(["--shard", "2/2"])
    assert exc.value.code == 2


@pytest.mark.parametrize("job", ["backend", "backend-kernel-only"])
def test_the_workflow_runs_all_the_shards_it_checks(job):
    """`--check N` in the job and the matrix of its `-tests` job agree, and
    the test jobs have the Postgres and Redis the suite needs."""
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    commands = "\n".join(step.get("run", "") for step in jobs[job]["steps"])
    (checked,) = re.findall(r"pytest_shards\.py --check (\d+)", commands)
    tests = jobs[f"{job}-tests"]
    assert tests["strategy"]["matrix"] == {"shard": list(range(1, int(checked) + 1))}
    assert set(tests["services"]) == {"postgres", "redis"}
    assert tests["env"]["REDIS_URL"] == "redis://localhost:6379/0"
