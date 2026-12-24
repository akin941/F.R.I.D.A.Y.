#!/usr/bin/env bash
# make-app.sh <new .app path> <variant> <bundle id> <build number> [designated requirement]
#
# Wrap the compiled probe ($PROBE) in a bundle and sign it by hand with hardened
# runtime and NO provisioning profile. Never overwrites: the path must be new.
# Needs FRIDAY_NODE_TEAM_ID (never printed). Variants:
#   plain     microphone + Apple Events (hardened-runtime keys, not restricted)
#   kag       plain + keychain-access-groups
#   appid     plain + com.apple.application-identifier
#   teamid    plain + com.apple.developer.team-identifier
#   appgroup  plain + com.apple.security.application-groups (<team>.p23spike)
#   debug     plain + com.apple.security.get-task-allow (a debugger may attach)
#   adhoc     plain, ad-hoc signature (no certificate)
set -euo pipefail
APP=$1 VARIANT=$2 BUNDLE_ID=$3 BUILD=$4 REQUIREMENT=${5:-}
: "${PROBE:?path of the compiled probe}" "${FRIDAY_NODE_TEAM_ID:?}"
HERE=$(cd "$(dirname "$0")" && pwd)
[[ $APP == /*.app && ! -e $APP ]] || { echo "refusing: $APP must be a new absolute .app path" >&2; exit 1; }

mkdir -p "$APP/Contents/MacOS"
cp "$PROBE" "$APP/Contents/MacOS/Probe"
ENTITLEMENTS="${APP%.app}.entitlements"
python3 -I - "$APP/Contents/Info.plist" "$ENTITLEMENTS" "$VARIANT" "$BUNDLE_ID" "$BUILD" <<'PY'
import os, plistlib, sys
info, entitlements, variant, bundle, build = sys.argv[1:]
team = os.environ["FRIDAY_NODE_TEAM_ID"]
plistlib.dump({
    "CFBundleIdentifier": bundle, "CFBundleExecutable": "Probe", "CFBundleName": "NoProfileSpike",
    "CFBundlePackageType": "APPL", "CFBundleVersion": build, "LSUIElement": True,
}, open(info, "wb"))
keys = {"com.apple.security.device.audio-input": True, "com.apple.security.automation.apple-events": True}
extra = {
    "plain": {}, "adhoc": {}, "debug": {"com.apple.security.get-task-allow": True},
    "kag": {"keychain-access-groups": [f"{team}.{bundle}"]},
    "appid": {"com.apple.application-identifier": f"{team}.{bundle}"},
    "teamid": {"com.apple.developer.team-identifier": team},
    "appgroup": {"com.apple.security.application-groups": [f"{team}.p23spike"]},
}
plistlib.dump(keys | extra[variant], open(entitlements, "wb"))
PY

IDENTITY="Apple Development"
[[ $VARIANT == adhoc ]] && IDENTITY="-"
SIGN=(codesign --force --options runtime --timestamp=none --entitlements "$ENTITLEMENTS" -s "$IDENTITY")
[[ -n $REQUIREMENT ]] && SIGN+=("-r=$REQUIREMENT")
# A Keychain dialog for the signing key would block codesign: give up after 25 s.
"$HERE/watchdog.sh" 25 "${SIGN[@]}" "$APP" 2>/dev/null || { echo "codesign failed or would have prompted" >&2; exit 1; }
codesign --verify --strict "$APP"
