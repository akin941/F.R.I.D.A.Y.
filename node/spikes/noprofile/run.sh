#!/usr/bin/env bash
# run.sh: the no-profile signing matrix (ADR-013, D12), then clean up. Not
# covered: the expired-profile and xcodebuild results, which were made by hand.
#
#   FRIDAY_NODE_TEAM_ID=<Personal Team ID> ./run.sh
#   ... FRIDAY_NODE_SPIKE_BUNDLE_ID=<PTSpike's bundle id> ./run.sh   # adds the TCC part
#
# Shows no dialog (Keychain interaction is off, codesign has a timeout), touches
# only Keychain items of service "p23-signing-spike", never /Applications, and
# redacts the Team ID and the certificate name from its output.
set -uo pipefail
: "${FRIDAY_NODE_TEAM_ID:?set FRIDAY_NODE_TEAM_ID (never commit it)}"
export FRIDAY_NODE_TEAM_ID
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/p23-signing.XXXXXX") || exit 1
ID=dev.friday.noprofile-spike
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

redact() { sed -E "s/$FRIDAY_NODE_TEAM_ID/<TEAM>/g; s/Apple Development: [^\"]*/Apple Development: <owner>/g"; }
app() { PROBE=$WORK/$1 "$HERE/make-app.sh" "$WORK/$2.app" "$3" "$4" "$5" "${6:-}" || exit 1; }
p() { local a=$1; shift; "$HERE/watchdog.sh" 25 "$WORK/$a.app/Contents/MacOS/Probe" "$@" 2>/dev/null | redact; }
launches() { [[ $(p "$1" launch) == launched ]] && echo "launches" || echo "KILLED at launch"; }
show() { printf '%-58s %s\n' "$1" "$2"; }

cleanup() {
  local i a
  for i in own strict planted planted-tool planted-signer leak adhoc-own moved tool forged-only team; do
    security delete-generic-password -s p23-signing-spike -a "$i" >/dev/null 2>&1
  done
  for a in "$WORK"/*.app; do "$LSREGISTER" -u "$a" 2>/dev/null; done
  security find-generic-password -s p23-signing-spike >/dev/null 2>&1 \
    && echo "CLEANUP: test Keychain items are LEFT" || echo "cleanup: no test Keychain item left"
  rm -rf "${WORK:?}"
}
trap cleanup EXIT

cp "$HERE/Probe.swift" "$WORK/Probe.swift"
sed 's/finish("launched")/finish("launched build 2")/' "$WORK/Probe.swift" > "$WORK/Probe2.swift"
for n in "" 2; do
  (cd "$WORK" && "$HERE/watchdog.sh" 300 swiftc -O -suppress-warnings "Probe$n.swift" -o "probe$n") || exit 1
done
OU="designated => identifier \"$ID\" and anchor apple generic and certificate leaf[subject.OU] = \"$FRIDAY_NODE_TEAM_ID\""
for v in plain kag appid teamid appgroup adhoc; do app probe "$v" "$v" "$ID" 1; done
app probe2 rebuild plain "$ID" 2
app probe2 ou plain "$ID" 3 "$OU"
NODEBUG="$OU and ! entitlement[\"com.apple.security.get-task-allow\"] exists"
app probe ou-nodebug plain "$ID" 4 "$NODEBUG"
app probe2 ou-nodebug2 plain "$ID" 5 "$NODEBUG"
app probe debug debug "$ID" 6
app probe signer plain "$ID-other" 1
app probe2 adhoc2 adhoc "$ID" 2

echo "== 1. entitlements, no embedded profile"
for v in plain kag appid teamid appgroup; do show "$v" "$(launches "$v"); $(p "$v" dp-add dp v)"; done

echo "== 2. file-based item: who can read"
p plain file-add own v1 >/dev/null; p plain file-add strict v1 strict >/dev/null
p plain file-acl own
for a in plain rebuild ou signer adhoc; do show "$a reads own / strict" "$(p $a file-read own) / $(p $a file-read strict)"; done
echo "== 2b. who can delete, overwrite, plant"
for a in signer adhoc; do show "$a deletes strict" "$(p $a file-delete strict)"; done
# Sorted: macOS does not promise the order of the entries.
p plain file-acl strict | grep "^ " | sort > "$WORK/acl-genuine"
show "signer overwrites strict; app then" "$(p signer file-update strict FORGED); $(p plain file-read strict)"
p plain file-acl strict | grep "^ " | sort > "$WORK/acl-overwritten"
p signer file-add forged-only FORGED "only:$WORK/plain.app" >/dev/null
show "signer plants an item trusting only the app; app reads" "$(p plain file-read forged-only)"
p plain file-acl forged-only | grep "^ " | sort > "$WORK/acl-planted"
cat "$WORK/acl-genuine"
for f in overwritten planted; do
  cmp -s "$WORK/acl-genuine" "$WORK/acl-$f" && show "  access list, genuine vs $f" "IDENTICAL" || { show "  access list, genuine vs $f" "differs"; diff "$WORK/acl-genuine" "$WORK/acl-$f"; }
done
show "adhoc overwrites strict; app then" "$(p adhoc file-update strict FORGED); $(p plain file-read strict)"
show "app repairs (delete, add); app then" "$(p plain file-delete strict); $(p plain file-add strict v2 strict); $(p plain file-read strict)"
p adhoc file-add planted FORGED any >/dev/null; show "app reads item planted by adhoc (any app)" "$(p plain file-read planted)"
security add-generic-password -A -s p23-signing-spike -a planted-tool -w FORGED
show "app reads item planted by /usr/bin/security -A" "$(p plain file-read planted-tool)"
p signer file-add planted-signer FORGED "trust:$WORK/plain.app" >/dev/null
show "app reads item planted by signer" "$(p plain file-read planted-signer)"
p signer file-add leak x any >/dev/null; p plain file-update leak REAL >/dev/null
show "app UPDATES a planted item; signer reads" "$(p signer file-read leak)"

p plain file-add tool x >/dev/null
security delete-generic-password -s p23-signing-spike -a tool >/dev/null 2>&1
show "/usr/bin/security deletes the app's item; app then" "$(p plain file-read tool)"
# The delete check looks at the app's path: a rebuild deletes only from the same path.
p plain file-add moved x >/dev/null; show "rebuild at another path deletes" "$(p rebuild file-delete moved)"
mv "$WORK/plain.app" "$WORK/plain-old.app"; ditto "$WORK/rebuild.app" "$WORK/plain.app"
show "rebuild at the same path deletes" "$(p plain file-delete moved)"

echo "== 2c. Secure Enclave"
show "permanent key in the Keychain" "$(p plain se-permanent)"
p plain se-create "$WORK/key" >/dev/null; p plain se-create "$WORK/key-touch" touchid >/dev/null
for a in plain rebuild adhoc; do show "$a uses the key blob / the Touch ID blob" "$(p $a se-use "$WORK/key") / $(p $a se-use "$WORK/key-touch")"; done
show "LocalAuthentication" "$(p plain la)"

echo "== 3. designated requirement"
for a in plain rebuild ou adhoc; do show "$a" "$(codesign -d -r- "$WORK/$a.app" 2>&1 | sed -n 's/^#* *designated => //p' | redact)"; done
p ou-nodebug file-add team v strict >/dev/null
show "item made under team + no-debug requirement: its rebuild" "$(p ou-nodebug2 file-read team)"
show "  a debug build (default requirement) reads it" "$(p debug file-read team)"
p plain file-add strict v strict >/dev/null 2>&1
show "item made under the default requirement: a debug build" "$(p debug file-read strict)"
p adhoc file-add adhoc-own v >/dev/null; show "ad-hoc rebuild reads its item" "$(p adhoc2 file-read adhoc-own)"

if [[ -n ${FRIDAY_NODE_SPIKE_BUNDLE_ID:-} ]]; then
  echo "== 3b. TCC grants given to PTSpike, read by builds without a profile"
  [[ $FRIDAY_NODE_SPIKE_BUNDLE_ID == *friday-node-spike* ]] || { echo "refusing: not a spike bundle id" >&2; exit 1; }
  app probe tcc plain "$FRIDAY_NODE_SPIKE_BUNDLE_ID" 90
  app probe tcc-ou plain "$FRIDAY_NODE_SPIKE_BUNDLE_ID" 91 "${OU/$ID/$FRIDAY_NODE_SPIKE_BUNDLE_ID}"
  app probe tcc-adhoc adhoc "$FRIDAY_NODE_SPIKE_BUNDLE_ID" 92
  open -g -a "System Events"; sleep 2
  for a in tcc tcc-ou tcc-adhoc plain; do   # plain: control, never granted
    open -n -g "$WORK/$a.app" --args --out "$WORK/$a.out" tcc; sleep 4
    show "$a" "$(cat "$WORK/$a.out" 2>/dev/null)"
  done
  for a in tcc plain; do   # the child is "signer", which holds no grant itself
    open -n -g "$WORK/$a.app" --args --out "$WORK/$a.child" spawn-tcc "$WORK/signer.app/Contents/MacOS/Probe"; sleep 4
    show "ungranted program as a child of $a" "$(cat "$WORK/$a.child" 2>/dev/null)"
  done
fi
