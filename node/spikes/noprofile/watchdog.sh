#!/usr/bin/env bash
# watchdog.sh <timeout seconds> <command...>: run a command; every 5 s sum the
# physical footprint of its process tree and kill the tree above 2.5 GB, on
# timeout, or when less than 12 GB of disk is free. Exit 137 when killed.
set -u
LIMIT_MB=2500
TIMEOUT=$1; shift
"$@" & ROOT=$!
tree() { local c; echo "$1"; for c in $(pgrep -P "$1"); do tree "$c"; done; }
START=$SECONDS; PEAK=0; NEXT=0
while kill -0 "$ROOT" 2>/dev/null; do
  if (( SECONDS >= NEXT )); then
    NEXT=$((SECONDS + 5)); TOTAL=0
    for pid in $(tree "$ROOT"); do
      MB=$(footprint -p "$pid" 2>/dev/null | awk '/phys_footprint:/ {v=$2; if ($3=="GB") v*=1024; if ($3=="KB") v/=1024; print int(v); exit}')
      TOTAL=$((TOTAL + ${MB:-0}))
    done
    (( TOTAL > PEAK )) && PEAK=$TOTAL
    FREE=$(df -g / | awk 'NR==2 {print $4}')
    if (( TOTAL > LIMIT_MB || FREE < 12 || SECONDS - START > TIMEOUT )); then
      echo "watchdog: killed (footprint ${TOTAL} MB, free ${FREE} GB, $((SECONDS - START)) s)" >&2
      kill -9 $(tree "$ROOT") 2>/dev/null; wait "$ROOT" 2>/dev/null; exit 137
    fi
  fi
  sleep 0.2
done
wait "$ROOT"; CODE=$?
[[ -n ${WATCHDOG_VERBOSE:-} ]] && echo "watchdog: peak ${PEAK} MB, exit $CODE" >&2
exit $CODE
