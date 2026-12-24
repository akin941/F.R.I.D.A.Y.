#!/bin/bash
# The measurement of 2026-12-24 (ADR-023, "Phase 23: the Mac's own model,
# measured"). Needs macOS 27 and the parked branch feat/p23-apple-local with its
# helper built (`swift build -c release` in node/friday-model). Run it in backend/
# of that branch: bash <this file> 2. Invented Turkish text, no database, no cloud.
#
# The recorded results next to it are from this script with 2 rounds; since then
# only its paths were changed and the memory watchdog around python was left out:
#   answers.txt         every case, its verdict and the start of the answer
#   helper.txt          the helper's log: status, tokens, milliseconds
#   memory.txt          every 2 s: MB free, wired, file-backed, compressed; swap; helper bytes
#   digest-by-hand.txt  the digest texts, read one by one against their facts
# An earlier round was overwritten and is not counted.
here=$(cd "$(dirname "$0")" && pwd)
out=${OUT:-$(mktemp -d)}
export FRIDAY_MODEL_PORT=8007
FRIDAY_MODEL_TOKEN=$(python3 -c "import secrets;print(secrets.token_hex(32))")
export FRIDAY_MODEL_TOKEN
../node/friday-model/.build/release/friday-model serve > "$out/helper.txt" 2>&1 & HP=$!
sleep 1
( while kill -0 $HP 2>/dev/null; do echo "$(date +%s) free/wired/filebacked/compr: $(vm_stat | awk '/Pages free|wired|occupied by comp|File-backed/{gsub("\\.","");printf "%d ", $NF*16384/1048576}') swap $(sysctl -n vm.swapusage | awk '{print $6}') helper $(footprint -f bytes -p $HP 2>/dev/null | sed -nE 's/.*Footprint: ([0-9]+) B.*/\1/p')"; sleep 2; done ) > "$out/memory.txt" &
PYTHONPATH=. DJANGO_SETTINGS_MODULE=config.settings.test uv run --frozen python "$here/measure.py" "${1:-2}" > "$out/answers.txt" 2>&1
kill $HP; wait $HP 2>/dev/null
echo "$out"
