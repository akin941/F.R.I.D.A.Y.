"""Split the backend test suite into shards that CI runs in parallel.

    python scripts/pytest_shards.py --shard 2/6   # the files of shard 2 of 6
    python scripts/pytest_shards.py --check 6     # no test is dropped (needs pytest)

The partition is a pure function of the checkout: every `test_*.py` under
`backend/`, sorted by path, dealt out round robin. Neighbouring files (one
app's slow suites) land in different shards, so the shards take about the
same time with no timing data to maintain, and a new test file is always in
exactly one shard without anybody listing it.

`--check` proves that against pytest itself: every file a plain `pytest`
(the `testpaths` of pyproject.toml) collects must be in exactly one shard,
with the same number of tests when the shards' files are named explicitly,
and the shards may have no test a plain `pytest` misses (a directory that
`testpaths` forgot).

Standard library only; `--shard` needs neither Django nor a database.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
# What pytest's own `norecursedirs` skips, as far as it matters here.
SKIPPED_DIRS = {"build", "dist", "node_modules", "venv"}
_COUNT_LINE = re.compile(r"^(?P<file>\S+\.py): (?P<count>\d+)$")


def discover(root=BACKEND):
    """Every test file under `root` as a sorted list of POSIX paths."""
    files = []
    for path in Path(root).rglob("test_*.py"):
        relative = path.relative_to(root)
        if any(part in SKIPPED_DIRS or part.startswith(".") for part in relative.parts[:-1]):
            continue
        files.append(relative.as_posix())
    return sorted(files)


def shard(files, index, total):
    """The files of shard `index` (1-based) of `total`."""
    if not 1 <= index <= total:
        raise ValueError(f"shard {index}/{total} is out of range")
    return files[index - 1 :: total]


def problems(default, named, shards):
    """Why the shards are not the whole suite (empty when they are).
    `default` and `named` map file -> number of tests: what a plain `pytest`
    collects, and what it collects when given the shards' files."""
    found = []
    placed = {}
    for index, files in enumerate(shards, start=1):
        if not files:
            found.append(f"shard {index} is empty (pytest without arguments runs everything)")
        for name in files:
            placed.setdefault(name, []).append(index)
    found += [
        f"{name}: in shards {where}" for name, where in sorted(placed.items()) if len(where) > 1
    ]
    if not default:
        found.append("a plain pytest run collected nothing")
    for name, count in sorted(default.items()):
        if name not in placed:
            found.append(f"{name}: {count} test(s) in no shard")
        elif named.get(name) != count:
            found.append(f"{name}: {count} test(s) collected, {named.get(name, 0)} in its shard")
    for name in sorted(set(named) - set(default)):
        found.append(f"{name}: {named[name]} test(s) a plain pytest run misses (testpaths)")
    return found


def collect(*args):
    """`{file: number of tests}` from `pytest --collect-only`."""
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-qq", *args],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        sys.exit(f"pytest --collect-only failed:\n{completed.stdout[-4000:]}{completed.stderr}")
    matches = (_COUNT_LINE.match(line) for line in completed.stdout.splitlines())
    return {match["file"]: int(match["count"]) for match in matches if match}


def check(total):
    files = discover()
    shards = [shard(files, index, total) for index in range(1, total + 1)]
    default = collect()
    named = collect(*files)
    found = problems(default, named, shards)
    for line in found:
        print(line, file=sys.stderr)
    if found:
        return 1
    print(
        f"{total} shards: {sum(named.values())} tests in {len(named)} files, "
        "the same as a plain pytest run."
    )
    return 0


def _shard_argument(value):
    index, _, total = value.partition("/")
    try:
        pair = (int(index), int(total))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected INDEX/TOTAL, got {value!r}") from None
    if not 1 <= pair[0] <= pair[1]:
        raise argparse.ArgumentTypeError(f"{value} is out of range")
    return pair


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--shard", type=_shard_argument, metavar="INDEX/TOTAL")
    mode.add_argument("--check", type=int, metavar="TOTAL")
    options = parser.parse_args(argv)
    if options.check is not None:
        if options.check < 1:
            parser.error("--check needs at least one shard")
        return check(options.check)
    files = shard(discover(), *options.shard)
    if not files:
        parser.error("this shard is empty: pytest without arguments would run everything")
    print("\n".join(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
