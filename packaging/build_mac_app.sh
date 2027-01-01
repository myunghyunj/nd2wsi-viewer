#!/bin/bash
# Build nd2wsi-viewer.app and a distributable .dmg (macOS, no Xcode needed).
#
#   packaging/build_mac_app.sh [output-dir]
#
# Produces:  <output-dir>/nd2wsi-viewer.app  and  <output-dir>/nd2wsi-viewer.dmg
#
# Signing is done in /private/tmp.  Finder/iCloud file-provider locations can
# attach com.apple.FinderInfo while codesign is walking a bundle, which makes
# the resource seal fail even after xattr -cr.  A signed app is copied back
# only when the destination preserves that signature; the DMG is always made
# from the clean staged copy.
# The app bundles Python, the viewer, and limnd2 (ND2 export) — nothing to
# install on the target machine. Ad-hoc signed: fine for direct distribution;
# Gatekeeper-clean distribution additionally needs a Developer ID + notarization.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"
OUT="${1:-$REPO/dist}"
BUILD="$REPO/build/macapp"
APPNAME="nd2wsi-viewer"
: "${ND2WSI_SDPC_CODEC_MANIFEST:?Set ND2WSI_SDPC_CODEC_MANIFEST to the source-built LGPL codec manifest}"
SPARKLE_FEED_URL="${SPARKLE_FEED_URL:-https://raw.githubusercontent.com/myunghyunj/nd2wsi-viewer/main/updates/appcast.xml}"
SPARKLE_PUBLIC_ED_KEY="${SPARKLE_PUBLIC_ED_KEY:-RSPZ8oXqjqXqByfHTCoiskGziFs+zAHNJ/fGa3N/hvk=}"
RELEASE_STAGE="$(mktemp -d /private/tmp/nd2wsi-release.XXXXXX)"
cleanup_release_stage() { rm -rf "$RELEASE_STAGE"; }
trap cleanup_release_stage EXIT

# Pick the requested build interpreter first (ND2WSI_BUILD_PYTHON), then a
# uv-managed CPython, then python3. Tk/_tkinter is explicitly excluded from
# the bundle so Homebrew/uv builds without Tcl/Tk work out of the box.
pick_python() {
  for cand in "${ND2WSI_BUILD_PYTHON:-}" "$(uv python find 2>/dev/null || true)" python3; do
    [ -n "$cand" ] || continue
    if "$cand" -c "import sys" >/dev/null 2>&1; then
      echo "$cand"; return
    fi
  done
  echo python3
}
BASEPY="$(pick_python)"
echo "==> build venv ($BASEPY)"
rm -rf "$BUILD/venv"
"$BASEPY" -m venv "$BUILD/venv"
PY="$BUILD/venv/bin/python"
# The bundle gets exactly the packages the test suite ran against: runtime
# packages from uv.lock (limnd2 included, through the nd2export extra) and
# PyInstaller from its own hash-pinned lock, as the Windows build does.
# Nothing is resolved from the indexes at release time.
command -v uv >/dev/null || { echo "error: uv is required to install the locked dependencies" >&2; exit 1; }
RUNTIME_LOCK="$BUILD/runtime-requirements.txt"
uv export --project "$REPO" --frozen --no-dev --no-emit-project --emit-index-url \
  --extra app --extra svs --extra nd2export --format requirements-txt \
  --output-file "$RUNTIME_LOCK" >/dev/null
PIP_CONFIG_FILE=/dev/null PIP_EXTRA_INDEX_URL="" "$PY" -m pip -q install --require-hashes -r "$RUNTIME_LOCK" -r "$HERE/macos-build-requirements.txt"
# Build the project with the pinned setuptools above, not one fetched for an
# isolated build environment.
PIP_CONFIG_FILE=/dev/null PIP_EXTRA_INDEX_URL="" "$PY" -m pip -q install --no-build-isolation --no-deps "$REPO"
SDPC_WHEEL="$("$PY" "$HERE/bundle_sdpc_codec.py" wheel --manifest "$ND2WSI_SDPC_CODEC_MANIFEST")"
PIP_CONFIG_FILE=/dev/null PIP_EXTRA_INDEX_URL="" "$PY" -m pip -q install --no-deps --force-reinstall "$SDPC_WHEEL"
"$PY" "$HERE/verify_sdpc_codec.py" --manifest "$ND2WSI_SDPC_CODEC_MANIFEST"
"$PY" -c "import limnd2; print('   limnd2', limnd2.__version__, 'in build venv')"
APPNAME="$("$PY" "$HERE/macos_bundle_identity.py" --root "$REPO" --field bundle_name)"
BUNDLE_ID="$("$PY" "$HERE/macos_bundle_identity.py" --root "$REPO" --field bundle_id)"
STAGED_APP="$RELEASE_STAGE/$APPNAME.app"

echo "==> pyinstaller"
"$BUILD/venv/bin/pyinstaller" \
  --noconfirm --windowed --name "$APPNAME" \
  --icon "$HERE/AppIcon.icns" \
  --osx-bundle-identifier "$BUNDLE_ID" \
  --collect-all nd2wsi \
  --collect-all nd2 \
  --collect-all scipy \
  --collect-all zarr \
  --collect-all numcodecs \
  --collect-all dask \
  --collect-all tifffile \
  --collect-all reportlab \
  --collect-all pypdf \
  --collect-all charset_normalizer \
  --collect-all imagecodecs \
  --collect-all limnd2 \
  --collect-all ome_types \
  --collect-all xsdata \
  --collect-all xsdata_pydantic_basemodel \
  --collect-all webview \
  --collect-all av \
  --exclude-module tkinter \
  --exclude-module _tkinter \
  --exclude-module pytest \
  --exclude-module _pytest \
  --exclude-module PIL.ImageMath \
  --exclude-module scipy.io \
  --exclude-module scipy.cluster \
  --exclude-module scipy.odr \
  --exclude-module scipy.datasets \
  --exclude-module dask.dataframe \
  --exclude-module dask.bag \
  --exclude-module dask.diagnostics \
  --exclude-module xsdata.cli \
  --exclude-module xsdata.codegen \
  --distpath "$OUT" --workpath "$BUILD/pyi" --specpath "$BUILD" \
  "$HERE/launch.py"
"$PY" "$HERE/prune_macos_bundle.py" "$OUT/$APPNAME.app"

echo "==> document types (Finder Open With)"
"$PY" - "$OUT/$APPNAME.app/Contents/Info.plist" "$REPO/pyproject.toml" "$HERE/macos_bundle_identity.py" << 'PLISTEOF'
import os
import plistlib
import re
import runpy
import sys
import tomllib
from pathlib import Path

path = sys.argv[1]
with open(path, "rb") as fh:
    info = plistlib.load(fh)

# Finder's Get Info reads these; PyInstaller leaves them at 0.0.0
with open(sys.argv[2], "rb") as fh:
    version = tomllib.load(fh)["project"]["version"]
match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:(b|rc)(\d+))?", version)
if not match:
    raise ValueError(f"unsupported package version for Info.plist: {version}")
base = ".".join(match.group(1, 2, 3))
stage, number = match.group(4, 5)
if number is not None and not 1 <= int(number) <= 255:
    raise ValueError(f"Info.plist prerelease build number must be 1–255: {version}")
bundle = base + (f"{'fc' if stage == 'rc' else 'b'}{int(number)}" if stage else "")
info["CFBundleShortVersionString"] = base
info["CFBundleVersion"] = bundle
info["ND2WSIPackageVersion"] = version
info["ND2WSISdpcBundled"] = True
info["ND2WSIDevelopmentOnly"] = (
    os.environ.get("ND2WSI_SKIP_UPDATER") == "1"
    or os.environ.get("ND2WSI_SKIP_SMOKE") == "1"
)
identity_helper = sys.argv[3] if len(sys.argv) > 3 else Path(sys.argv[2]).parent / "packaging/macos_bundle_identity.py"
identity = runpy.run_path(str(identity_helper))["bundle_identity"](Path(sys.argv[2]).parent)
info["CFBundleName"] = identity["bundle_name"]
info["CFBundleDisplayName"] = identity["bundle_name"]
info["CFBundleIdentifier"] = identity["bundle_id"]
info["ND2WSIEdition"] = identity["edition"]
info["ND2WSIReleaseVersion"] = identity["release_version"]
info["ND2WSIUpdatesOff"] = identity["updates_off"]
# The README promises macOS 14 or later; older systems refuse to launch it
# with a clear message instead of failing inside the frozen runtime.
info["LSMinimumSystemVersion"] = "14.0"

info["UTImportedTypeDeclarations"] = [
    {
        "UTTypeIdentifier": "com.nikon.nis-elements.nd2",
        "UTTypeDescription": "Nikon NIS-Elements ND2 image",
        "UTTypeConformsTo": ["public.data"],
        "UTTypeTagSpecification": {"public.filename-extension": ["nd2"]},
    },
    {
        "UTTypeIdentifier": "com.zeiss.czi",
        "UTTypeDescription": "Zeiss CZI microscopy image",
        "UTTypeConformsTo": ["public.data"],
        "UTTypeTagSpecification": {"public.filename-extension": ["czi"]},
    },
    {
        "UTTypeIdentifier": "com.leica.lif",
        "UTTypeDescription": "Leica LIF microscopy image",
        "UTTypeConformsTo": ["public.data"],
        "UTTypeTagSpecification": {"public.filename-extension": ["lif"]},
    },
    {
        "UTTypeIdentifier": "com.aperio.svs",
        "UTTypeDescription": "Aperio SVS whole-slide image",
        "UTTypeConformsTo": ["public.data"],
        "UTTypeTagSpecification": {"public.filename-extension": ["svs"]},
    },
    {
        "UTTypeIdentifier": "com.sqray.sdpc",
        "UTTypeDescription": "SQRAY SDPC whole-slide image",
        "UTTypeConformsTo": ["public.data"],
        "UTTypeTagSpecification": {"public.filename-extension": ["sdpc"]},
    },
    {
        "UTTypeIdentifier": "org.openmicroscopy.ome-tiff",
        "UTTypeDescription": "OME-TIFF microscopy image",
        "UTTypeConformsTo": ["public.tiff"],
        "UTTypeTagSpecification": {"public.filename-extension": ["tif", "tiff"]},
    },
    {
        "UTTypeIdentifier": "com.perkinelmer.qptiff",
        "UTTypeDescription": "QPTIFF multiplex whole-slide image",
        "UTTypeConformsTo": ["public.tiff"],
        "UTTypeTagSpecification": {"public.filename-extension": ["qptiff"]},
    },
]
info["CFBundleDocumentTypes"] = [
    {
        "CFBundleTypeName": "nd2svs single-file viewing cache",
        "LSItemContentTypes": ["com.nd2wsi.nd2svs"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Owner",
    },
    {
        "CFBundleTypeName": "Nikon ND2 slide scan",
        "LSItemContentTypes": ["com.nikon.nis-elements.nd2"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Default",
    },
    {
        "CFBundleTypeName": "Zeiss CZI microscopy image",
        "LSItemContentTypes": ["com.zeiss.czi"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Default",
    },
    {
        "CFBundleTypeName": "Leica LIF microscopy image",
        "LSItemContentTypes": ["com.leica.lif"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Default",
    },
    {
        "CFBundleTypeName": "Aperio SVS slide",
        "LSItemContentTypes": ["com.aperio.svs"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Default",
    },
    {
        "CFBundleTypeName": "SQRAY SDPC slide",
        "LSItemContentTypes": ["com.sqray.sdpc"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Default",
    },
    {
        "CFBundleTypeName": "OME-TIFF and QPTIFF microscopy image",
        "LSItemContentTypes": ["org.openmicroscopy.ome-tiff", "com.perkinelmer.qptiff"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Default",
    },
    {
        "CFBundleTypeName": "TIFF image",
        "LSItemContentTypes": ["public.tiff"],
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Alternate",
    },
]

info["UTExportedTypeDeclarations"] = [{
    "UTTypeIdentifier": "com.nd2wsi.nd2svs",
    "UTTypeDescription": "nd2svs single-file viewing cache",
    "UTTypeConformsTo": ["public.data"],
    "UTTypeTagSpecification": {"public.filename-extension": ["nd2svs"]},
}]

with open(path, "wb") as fh:
    plistlib.dump(info, fh)
print("   document types declared")
PLISTEOF
VERSION="$("$PY" "$HERE/macos_bundle_identity.py" --root "$REPO" --field release_version)"
"$PY" "$HERE/bundle_sdpc_codec.py" stage --manifest "$ND2WSI_SDPC_CODEC_MANIFEST" \
  --resources "$OUT/$APPNAME.app/Contents/Resources" --output "$OUT" --version "$VERSION"

if [ "${ND2WSI_SKIP_UPDATER:-}" = "1" ]; then
  echo "==> Sparkle SKIPPED by explicit request — do not ship this build"
else
  if [ -z "${SPARKLE_FRAMEWORK:-}" ] || [ ! -d "$SPARKLE_FRAMEWORK" ]; then
    echo "ERROR: set SPARKLE_FRAMEWORK to the pinned Sparkle.framework directory." >&2
    echo "       Use ND2WSI_SKIP_UPDATER=1 only for a development build." >&2
    exit 5
  fi
  echo "==> Sparkle updater"
  "$PY" "$HERE/inject_sparkle.py" \
    --app "$OUT/$APPNAME.app" \
    --framework "$SPARKLE_FRAMEWORK" \
    --feed-url "$SPARKLE_FEED_URL" \
    --public-ed-key "$SPARKLE_PUBLIC_ED_KEY"
fi

echo "==> codesign (${CODESIGN_IDENTITY:-ad-hoc})"
ditto --norsrc --noextattr --noqtn "$OUT/$APPNAME.app" "$STAGED_APP"
xattr -cr "$STAGED_APP"
"$HERE/sign_release.sh" "$STAGED_APP"

echo "==> smoke test"
# A release artifact must prove itself: convert, serve, tile, ND2 round-trip.
# Only an explicit --skip-smoke (development convenience) may skip it.
if [ -n "${ND2WSI_SMOKE_FILE:-}" ]; then
  "$STAGED_APP/Contents/MacOS/$APPNAME" --smoke "$ND2WSI_SMOKE_FILE" | tee "$RELEASE_STAGE/packaged-smoke.log"
  grep -Fq 'smoke ok: SDPC' "$RELEASE_STAGE/packaged-smoke.log" || { echo "ERROR: packaged SDPC checks did not complete" >&2; exit 4; }
  grep -Fq 'smoke ok: Astromap JPEG, TXT and PDF' "$RELEASE_STAGE/packaged-smoke.log" || { echo "ERROR: packaged Astromap checks did not complete" >&2; exit 4; }
elif [ "${ND2WSI_SKIP_SMOKE:-}" = "1" ]; then
  echo "   SKIPPED by explicit request — do not ship this build"
else
  echo "   ERROR: no ND2WSI_SMOKE_FILE set." >&2
  echo "   Fetch the examples (scripts/fetch_testdata.py) and set" >&2
  echo "   ND2WSI_SMOKE_FILE=docs/example_cell.nd2, or set" >&2
  echo "   ND2WSI_SKIP_SMOKE=1 for a development build that must not ship." >&2
  exit 4
fi

echo "==> dmg"
DMGDIR="$RELEASE_STAGE/dmgroot"
mkdir -p "$DMGDIR"
ditto --norsrc --noextattr --noqtn "$STAGED_APP" "$DMGDIR/$APPNAME.app"
ln -s /Applications "$DMGDIR/Applications"
hdiutil_ok=0
for attempt in 1 2 3; do
  rm -f "$RELEASE_STAGE/$APPNAME.dmg"
  if hdiutil create -volname "$APPNAME" -srcfolder "$DMGDIR" -ov -format UDZO \
    "$RELEASE_STAGE/$APPNAME.dmg" >/dev/null; then
    hdiutil_ok=1
    break
  fi
  echo "warn: hdiutil create failed on attempt $attempt/3; retrying after sync..." >&2
  sync
  sleep $((attempt * 3))
done
[ "$hdiutil_ok" -eq 1 ] || { echo "ERROR: hdiutil create failed after 3 attempts" >&2; exit 6; }
ditto --norsrc --noextattr --noqtn "$RELEASE_STAGE/$APPNAME.dmg" "$OUT/nd2wsi-viewer.dmg"

# Keep the loose app when the requested output directory permits a valid
# bundle.  File-provider directories may immediately reattach FinderInfo; in
# that case, remove the misleading loose copy and ship/install from the DMG.
rm -rf "$OUT/$APPNAME.app"
ditto --norsrc --noextattr --noqtn "$STAGED_APP" "$OUT/$APPNAME.app"
xattr -cr "$OUT/$APPNAME.app" || true
if ! codesign --verify --deep --strict "$OUT/$APPNAME.app" 2>/dev/null; then
  rm -rf "$OUT/$APPNAME.app"
  echo "warn: output directory changes app metadata; use the signed app inside the DMG"
fi

echo "done:"
if [ -d "$OUT/$APPNAME.app" ]; then du -sh "$OUT/$APPNAME.app"; fi
du -sh "$OUT/nd2wsi-viewer.dmg"
