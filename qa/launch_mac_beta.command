#!/bin/bash
# Standalone launcher for a verified macOS CI beta. Run from Finder or Terminal.
set -eu
umask 077
base="$(cd "$(dirname "$0")" && pwd -P)"
fail() { printf '\n%s\n' "$*" >&2; exit 1; }
pin="$base/candidate.txt"
[[ -r "$pin" ]] || fail 'The beta kit is incomplete. Extract the full beta kit and try again.'
{
    IFS=' ' read -r version source_sha run_id digest byte_count || fail 'Invalid candidate manifest.'
    if IFS= read -r extra || [[ -n "$extra" ]]; then fail 'Invalid candidate manifest.'; fi
} < "$pin"
release_pattern='^[0-9]+(\.[0-9]+)+(_SLACS-module(\.([2-9]|[1-9][0-9]+))?)?$'
[[ "$version" =~ $release_pattern && "$source_sha" =~ ^[a-f0-9]{40}$ && "$run_id" =~ ^[0-9]+$ && "$digest" =~ ^[a-f0-9]{64}$ && "$byte_count" =~ ^[1-9][0-9]*$ ]] || fail 'Invalid candidate manifest.'
package_version="${version%%_*}"
if [[ "$version" == "$package_version" ]]; then
    edition=official
    bundle_name=nd2wsi-viewer
    bundle_id=com.nd2wsi.viewer
else
    edition=SLACS-module
    bundle_name='nd2wsi-viewer SLACS'
    bundle_id=com.nd2wsi.viewer.slacs
fi
real="$base/Fixtures/example_cell.nd2"
ome="$base/Fixtures/two-scenes.ome.tif"
xonly="$base/Fixtures/x-only.ome.tif"
[[ -r "$real" && -r "$ome" && -r "$xonly" ]] || fail 'The kit is missing a disposable test fixture.'
[[ -s "$base/fixtures.sha256" ]] || fail 'The kit is missing its fixture checksums.'
verify_only=0
if [[ "${1:-}" == --verify-only ]]; then verify_only=1; shift; fi
(( $# <= 1 )) || fail 'Usage: Launch.command [--verify-only] [path to candidate DMG]'
dmg="${1:-}"
if [[ -z "$dmg" ]]; then
    for candidate in "$base/nd2wsi-viewer.dmg" "$base/../macos-arm64-release/nd2wsi-viewer.dmg"; do
        if [[ -r "$candidate" ]]; then dmg="$candidate"; break; fi
    done
fi
if [[ -z "$dmg" && "$verify_only" == 0 ]]; then
    printf 'Select nd2wsi-viewer.dmg from the macos-arm64-release artifact of run %s.\n' "$run_id"
    dmg="$(/usr/bin/osascript -e 'POSIX path of (choose file with prompt "Choose the downloaded beta nd2wsi-viewer.dmg")')" || exit 1
fi
[[ -f "$dmg" ]] || fail "Extract the macos-arm64-release artifact from Actions run $run_id. Reopen this launcher and select its nd2wsi-viewer.dmg."
printf 'Verifying beta %s, commit %s, Actions run %s…\n' "$version" "$source_sha" "$run_id"
[[ "$(/usr/bin/wc -c < "$dmg")" -eq "$byte_count" ]] || fail 'Disk image length differs from the CI manifest.'
sha_line="$(/usr/bin/shasum -a 256 "$dmg")"
[[ "${sha_line%% *}" == "$digest" ]] || fail 'Disk image digest differs from the CI manifest. Choose the image from the same run.'
(cd "$base" && /usr/bin/shasum -a 256 -c fixtures.sha256) || fail 'A fixture or its viewing cache differs from this beta kit.'
[[ "$(uname -sm)" == 'Darwin arm64' ]] || fail 'This beta requires an Apple silicon Mac.'
volume="$(mktemp -d "${TMPDIR:-/tmp}/nd2wsi-beta.XXXXXXXX")"
mounted=0
cleanup() {
    if [[ "$mounted" == 1 ]]; then
        /usr/bin/hdiutil detach "$volume" >/dev/null || { printf 'Close the beta, then eject this volume: %s\n' "$volume"; return; }
    fi
    rmdir "$volume" 2>/dev/null || true
}
trap cleanup EXIT
/usr/bin/hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$volume" "$dmg" >/dev/null || fail 'The verified disk image could not be mounted. Run this launcher from a logged-in macOS desktop.'
mounted=1
app="$volume/$bundle_name.app"
exe="$app/Contents/MacOS/$bundle_name"
bundle_field() { /usr/bin/plutil -extract "$1" raw -o - "$app/Contents/Info.plist"; }
[[ -x "$exe" && "$(bundle_field CFBundleIdentifier)" == "$bundle_id" &&
   "$(bundle_field CFBundleExecutable)" == "$bundle_name" &&
   "$(bundle_field ND2WSIEdition)" == "$edition" &&
   "$(bundle_field ND2WSIPackageVersion)" == "$package_version" &&
   "$(bundle_field ND2WSIReleaseVersion)" == "$version" ]] || fail 'The mounted app does not match the expected beta bundle.'
if [[ "$verify_only" == 1 ]]; then printf 'Candidate and fixtures verified.\n'; exit 0; fi
mkdir -p "$base/Runs"
work="$(mktemp -d "$base/Runs/beta.XXXXXXXX")"
mkdir -p "$work"/{sessions,settings,luts,renderer,support,preferences,temporary}
export ND2WSI_WINDOW_SESSION_ROOT="$work/sessions" ND2WSI_UI_SETTINGS_ROOT="$work/settings"
export ND2WSI_LUT_SETTINGS_ROOT="$work/luts" ND2WSI_RENDERER_STATE_ROOT="$work/renderer"
export ND2WSI_APP_SUPPORT_DIR="$work/support" ND2WSI_DISABLE_UPDATES=1
export ND2WSI_LOG_FILE="$work/viewer.log" CFFIXED_USER_HOME="$work/preferences" TMPDIR="$work/temporary/"
unset PYTHONHOME PYTHONPATH
"$exe" --agent-window "$real" >"$work/launch.log" 2>&1 &
child=$!
trap 'printf "\nClose the beta window to finish this run.\n"' HUP TERM INT
shopt -s nullglob
session=""
for ((i=0; i<180; ++i)); do
    records=("$work"/sessions/*/session.json)
    if (( ${#records[@]} == 1 )); then
        role="$(/usr/bin/plutil -extract role raw -o - "${records[0]}" 2>/dev/null || true)"
        id="$(/usr/bin/plutil -extract id raw -o - "${records[0]}" 2>/dev/null || true)"
        directory="$(dirname "${records[0]}")"
        if [[ "$role" == agent && "$id" == "$(basename "$directory")" ]]; then session="$directory"; break; fi
    fi
    kill -0 "$child" 2>/dev/null || break
    sleep 0.5
done
if [[ -n "$session" ]]; then
    printf '\nAgent session %s\n' "$(basename "$session")"
    printf 'Open the second fixture inside this beta window with File → Open:\n  %s\n' "$ome"
    printf 'Check an image with only X calibration: %s\n' "$xonly"
    printf 'For any Save dialog, choose this private export folder (⇧⌘G):\n  %s/exports\n' "$session"
    printf 'Keep this Terminal open until the beta window closes.\n'
else
    printf 'Could not confirm a fresh Agent session. Close the beta if open. Diagnostics: %s/launch.log\n' "$work" >&2
fi
status=0
while true; do
    if wait "$child"; then status=0; break; else status=$?; fi
    kill -0 "$child" 2>/dev/null || break
done
[[ -n "$session" ]] || exit 1
exit "$status"
