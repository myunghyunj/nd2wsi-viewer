# Windows distribution

[Back to the README](../README.md) · [User guide](user-guide.md)

## Downloads

| Channel | Download | Verification |
| --- | --- | --- |
| SLACS-module 2.6.14 | [Installer](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14_SLACS-module/nd2wsi-viewer-2.6.14_SLACS-module-windows-x64-setup.exe) · [Portable ZIP](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.14_SLACS-module/nd2wsi-viewer-2.6.14_SLACS-module-windows-x64.zip) | [Release and checksums](https://github.com/myunghyunj/nd2wsi-viewer/releases/tag/v2.6.14_SLACS-module) |

Run the per-user Setup installer (`nd2wsi-viewer-2.6.14_SLACS-module-windows-x64-setup.exe`, no administrator prompt) or extract the entire portable ZIP and open `nd2wsi-viewer.exe`. Keep `_internal` beside it.
From 2.5.7 the extracted `nd2wsi-viewer` folder holds only `nd2wsi-viewer.exe`,
`_internal` and `READ-ME.txt`. Licences, build provenance, the bundled WebView2
runtime notice, and the SDPC decoder's LGPL notice and source information are in
`_internal\nd2wsi-viewer-about`.
The archive includes Python and the scientific libraries. Builds after 2.5.4
also include the Microsoft Edge WebView2 Runtime (see
[Bundled WebView2 runtime](#bundled-webview2-runtime)); with 2.5.4 and earlier,
install WebView2 separately if it is missing. The app also requires .NET
Framework 4.6.2 or later.

The x64 app is verified in CI on Windows 11 (Intel/AMD x64 and ARM64 through
x64 emulation; this is not a native ARM64 build) and Windows Server 2025 x64.
Release records identify the exact executable and execution targets checked.
Setup's preflight also permits 64-bit Windows 10 (build 10240+, including
Enterprise LTSC with cumulative OS UCRT updates) and Windows Server 2016+ with
Desktop Experience when `.NET Framework 4.6.2+` and WebView2 (`>= 109`) are
available, though Windows 10 is not tested in CI.

Unless built with Authenticode signing credentials, the executable and Setup
installer are unsigned (`"signing": "unsigned"` in `build-info.json`), so
Windows SmartScreen may show an unknown-publisher warning. Updates are
installed manually from Releases. Windows uses the standard title bar and does
not use the macOS Sparkle updater. Use **Ctrl** for Mac **⌘** shortcuts and
**Alt** for **Option**.

Supported Milestone 1 formats include Nikon ND2 (`.nd2`), Zeiss CZI (`.czi`),
Leica LIF (`.lif`), OME-TIFF and TIFF (`.ome.tif`, `.ome.tiff`, `.tif`,
`.tiff`), QPTIFF (`.qptiff`), Aperio SVS (`.svs`), SQRAY SDPC (`.sdpc`), and
single-file viewing caches (`.nd2svs`), with calibrated OME-TIFF / ND2 / PNG
ROI export and Astromap ROI import/export. SLACS-module 2.6.14 publishes both the
per-user NSIS Setup installer (`nd2wsi-viewer-2.6.14_SLACS-module-windows-x64-setup.exe`) and
the portable ZIP (`nd2wsi-viewer-2.6.14_SLACS-module-windows-x64.zip`) linked above.
Shading Correction assesses supported FITC and CY3 channels on stitched single-frame ND2 scans; BF and DAPI remain
unchanged. See the [current method and limits](shading-correction-validation.md).

It has the collapsible top tools and the translucent viewer, with ROI boxes,
navigation, locking and a 10–100% opacity slider. Windows applies opacity to
the whole floating window, including its controls and ROI outlines. See the
[2.6.14 notes](release-notes-2.6.14.md) for changes in the current source.

### If the viewer won't start

Explorer marks every file extracted from a downloaded ZIP. In 2.5.6 and earlier,
.NET Framework then refused the bundled pythonnet library and the app stopped
with "Failed to resolve Python.Runtime.Loader.Initialize". From 2.5.7 the app
clears that mark from its own .NET libraries at launch, which needs a writable
local folder. For an older build, or a read-only or network folder, right-click
the ZIP, choose **Properties**, tick **Unblock**, and extract the whole ZIP again
to a folder on this computer. For an already extracted folder, run
`Get-ChildItem -Recurse "<folder>" | Unblock-File` in PowerShell.

Older validation records below apply only to the versions named in them.

## Bundled WebView2 runtime

Builds after 2.5.4 ship Microsoft's WebView2 Runtime (Fixed Version, pinned in
`packaging/webview2-fixed-runtime.json`) unmodified in
`_internal\webview2-runtime`, so a PC without WebView2 can still open the viewer.
At startup the app uses an installed (registered) WebView2 Runtime when pywebview
can use it, because it updates itself, and otherwise the bundled copy. It does
not probe the installed runtime, so set `ND2WSI_WEBVIEW2_RUNTIME` to `bundled`
(or `system`) to force one of them.

- The bundled copy is not updated automatically; its security updates arrive
  with new app releases.
- On Windows 10, Microsoft requires the Fixed Version folder to be readable by
  the app-sandbox groups ALL APPLICATION PACKAGES and ALL RESTRICTED APPLICATION
  PACKAGES (where supported by the OS build). Setup and first launch grant this
  in-process via Win32 `advapi32` security APIs without spawning `icacls.exe`;
  no administrator rights are needed for a per-user Setup installation or a
  folder the user extracted. For a shared read-only folder an administrator
  prepared, grant read and execute access once to `*S-1-15-2-1` (and
  `*S-1-15-2-2` on Windows 10 build 14393+).
- The Fixed Version cannot run from a network location, so the app refuses to
  start its bundled copy from a UNC path or a mapped network drive.
- `_internal\nd2wsi-viewer-about\WEBVIEW2-RUNTIME-NOTICE.txt` describes the included
  runtime; Microsoft's license files stay inside `_internal\webview2-runtime`.
- A build made without `--webview2-fixed-runtime` contains no runtime, and its
  READ-ME keeps the earlier instruction to install WebView2.

Windows CI proves the bundled copy rendered the main window, the translucent
viewer and an independent window by checking each WebView2 browser process's
executable path, runs the same GUI check on the system runtime as a negative
control, and performs the Windows 10 folder-permission step on the extracted
runtime. The CI hosts are Windows Server 2025 and Windows 11, so behaviour on
a real Windows 10 PC is not yet verified.

## Historical v2.1.4 download

Use the [v2.1.4 portable ZIP](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.1.4/nd2wsi-viewer-2.1.4-windows-x64.zip)
and its [SHA-256 checksum](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.1.4/nd2wsi-viewer-2.1.4-windows-x64.zip.sha256).

- ZIP SHA-256: `fc412b86e792d081254712942e4d0b10342490a15b489d47ca12d301ec528c4b`.
- Built from clean source `dab37448f583b7d91cd987fae6ca3354e1ad64f0`.
  Application and build code match the original `v2.1.4` tag; the follow-up
  commit only fixes UTF-8 decoding in a Windows test.
- The exact same archive passed scientific and native WebView2 GUI checks on
  x64 Windows and Windows 11 ARM64 through x64 emulation, including Korean and
  space-containing installation and source paths, in
  [Windows CI](https://github.com/myunghyunj/nd2wsi-viewer/actions/runs/35117273821).
  The build passed 1,237 unit/integration tests and 5 real-ND2 tests.

This update includes physical scale linking, simplified interactive LUT controls,
and calibrated SVG/JPEG scale-bar exports. Subsequent source refactoring on main
is separate from this immutable 2.1.4 archive.

Extract the complete ZIP; retain `_internal` beside the executable. Install
WebView2 separately if absent. The archive's historical READ-ME local/unpublished
delivery statements are superseded by these release notes; the verified archive
was not repacked.

No v2.1.4 Setup installer is published or verified. The installer information
below describes build tooling and historical v1.2.8 evidence. Windows 10
Education and local Parallels remain untested for v2.1.4. ARM64 execution is x64
emulation, not an ARM64-native binary.

## Installer build tooling

The Windows app uses a native frame and Microsoft Edge WebView2.
`packaging/build_windows_installer.py` and `packaging/windows-installer.nsi`
wrap the checksum-verified portable ZIP into a per-user NSIS Setup executable
(`nd2wsi-viewer-<version>-windows-x64-setup.exe`) while keeping the portable ZIP
(`nd2wsi-viewer-<version>-windows-x64.zip`) intact alongside it. SLACS-module 2.6.14
publishes both the per-user Setup installer and the portable ZIP above; check
each GitHub Release's attached assets, `.sha256` sidecars, and `build-info.json`
for the exact artifacts published for that tag.

Setup installs the app for the current Windows account (`RequestExecutionLevel user`,
no administrator UAC prompt) in `%LOCALAPPDATA%\Programs\nd2wsi-viewer`. It
creates Start Menu shortcuts, an optional Desktop shortcut, a Windows
Settings > Apps entry under `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\nd2wsi-viewer`,
and per-user `Open with` / Default Apps capabilities under `HKCU\Software\Classes`
(`nd2wsi-viewer.Slide`, `Capabilities\FileAssociations`, and `OpenWithProgids`)
for `.nd2`, `.czi`, `.lif`, `.tif`, `.tiff`, `.qptiff`, `.svs`, `.sdpc`, and
`.nd2svs` without overwriting existing default image handlers or modifying
system `PATH`. The executable and `_internal` directory are installed together;
no separate Python installation is needed.

A portable ZIP can also be built locally. It includes x64 CPython, the viewer,
ND2 reading and writing, TIFF/SVS codecs, and the application assets. Keep the
whole extracted folder together; the EXE depends on its `_internal` directory.
Download an available Setup and its adjacent SHA-256 checksum from the
[release page](https://github.com/myunghyunj/nd2wsi-viewer/releases).
Check that release's artifact version and Windows test evidence: the historical
v1.2.8 results below do not establish verification of later releases.
The current 2.6.12 release provides both the per-user Setup installer and the portable ZIP described above.

CI-verified execution modes (the verified CI environments are listed above):

| Computer | Execution |
| --- | --- |
| Windows 11 on Intel/AMD x64 | Native x64 |
| Windows 11 on ARM64 | Same x64 EXE through Windows x64 emulation |
| Windows Server 2025 x64 (Desktop Experience CI) | Native x64 |

Setup's `.onInit` preflight gate also permits 64-bit Windows build 10240+
(Windows 10, including Enterprise LTSC with cumulative OS UCRT updates, and
Windows Server 2016+ with Desktop Experience) when `.NET Framework 4.6.2+` and
WebView2 (`>= 109`) are available, though Windows 10 is not tested in CI.
Windows 8.1 and earlier, Windows 10 ARM64, headless Server Core / Nano Server,
and 32-bit Windows are refused outright.

There is no GPU compute requirement. ARM64-native packaging is not claimed:
the locked Python/.NET bridge and some scientific dependencies do not provide
a complete native Windows ARM64 stack. Microsoft's
[x64 emulation documentation](https://learn.microsoft.com/en-us/windows/arm/apps-on-arm-x86-emulation)
describes the Windows 11 execution path.

## Historical v1.2.8 installer verification

The [v1.2.8 Setup](https://github.com/myunghyunj/nd2wsi-viewer/releases/tag/v1.2.8) had SHA-256
`d080538b51b6786a6c04d28a0b0c1fae1d26736aa8f859cf741b262403f265d1`.
It passed all 23 installation, execution, reinstallation, and removal steps on
Windows 11 ARM64 build 26200.9168 using x64 emulation. This includes all 2,559
payload hashes, Korean installation/source paths, Unicode shortcuts, scientific
and GUI smoke checks, directory-junction refusal, and five locked-file or
interrupted-removal recovery cases. Scientific-data and app-data sentinels
survived removal; the temporary test installations were cleaned up.
Windows 10 Education and separate native x64 hardware were not tested in that run.
This record applies only to that v1.2.8 artifact, not to the v2.1.4 source,
single-file cache changes, or a newly built installer.

The Windows source was added after the original macOS v1.2.8 tag. The release
notes link the Windows source revision; the automatic source archives attached
to the original v1.2.8 tag continue to describe that original macOS revision.

## Local build and verification

The installer wraps an existing checksum-verified portable ZIP without
rebuilding its executable. The installed `READ-ME.txt` is updated for Setup,
with both portable and installed hashes recorded explicitly.
`packaging/build_windows_installer.py` uses the
NSIS compiler, which can run on macOS, and records the exact portable payload,
installer source, compiler, and Microsoft WebView2 bootstrapper hashes.
See [the installer build contract](../packaging/windows-installer.md).

`packaging/verify_windows_installer.ps1` verifies silent installation in an
isolated Unicode/space-containing path (`/S /D=...`), `nd2wsi-viewer.exe` and
`_internal` presence, all installed file SHA-256 hashes, shortcuts, `HKCU`
uninstall registration, per-user `HKCU` file-association capabilities across all
Milestone 1 extensions (`.nd2`, `.czi`, `.lif`, `.tif`, `.tiff`, `.qptiff`,
`.svs`, `.sdpc`, `.nd2svs`), frozen `nd2wsi.ometiff` + CLI `--help` checks, both
packaged app smoke modes (`--smoke` and `--gui-smoke`), same-version
reinstallation, directory-junction rejection, locked-file recovery, and clean
silent uninstallation (`Uninstall.exe /S`). Scientific-data sentinels must
survive removal when present, and an installation folder with no user files must
be completely removed on `Uninstall.exe /S`. `-KeepInstalled` finishes with a
tested installation in the default user directory. Verification results describe
only the Windows machines on which that script was actually run.

The installer checks the .NET Framework 4.6.2 minimum and checks for WebView2
(`>= 109`). SLACS builds include the Fixed Version WebView2 runtime inside
`_internal\webview2-runtime` for offline installation and ship a SLACS-specific
installed `READ-ME.txt`; public builds without a bundled runtime run Microsoft's
signed Evergreen bootstrapper over an Internet connection if WebView2 is missing
or older than 109. Existing system WebView2 installations are reused and are not
uninstalled with the viewer. App removal preserves added images, annotations, caches, and other
user files. Starting with Setup 2.6.17, close the viewer and run Setup.
Choose **Install** on a new computer, **Upgrade** to replace an older installed
version, or **Reinstall** to refresh the same version. **Remove** opens a
confirmation screen. Setup detects the registered folder and blocks downgrades.
Portable ZIP copies are separate and do not appear in Setup.
If retained user files leave the old install folder nonempty,
choose a new empty installation folder; do not delete research data to make room.

The local build uses `uv.lock` and the hash-pinned
`packaging/windows-build-requirements.txt`. PyInstaller runs with x64 CPython
inside Windows, including a Windows 11 ARM virtual machine running x64 CPython
through emulation. It does not cross-compile the EXE on macOS. The build
manifest records source provenance, Python and package versions, lock hashes,
and the EXE hash.

Run the synthetic suite and the checksum-verified real ND2 suite before
packaging. The packaging script requires the frozen executable to pass:

- Opening a real ND2 acquisition, building/opening its overview and serving a tile.
- ND2 ROI export with exact source pixels, calibration, and channel names.
- JPEG and lossless JPEG 2000 SVS pyramid reads, tile serving, and exact TIFF ROI export.
- A native window using WebView2, a JavaScript/Python bridge roundtrip, and a loaded viewer canvas.
- A wired LUT toolbar, its transfer module, and the five packaged Fluent SVG icons, including Shading Correction.

To reproduce in Windows with x64 Python 3.13.14, uv 0.12.10, Node.js 22, and
Microsoft Edge WebView2 Runtime (plus an x64 MSVC developer environment and MSYS2 `make`/`diffutils` to build the LGPL SDPC codec from source, or a prebuilt x64 manifest in `ND2WSI_SDPC_CODEC_MANIFEST`):

```powershell
uv sync --frozen --all-extras --python 3.13.14
uv pip install --python .venv/Scripts/python.exe --require-hashes --no-config --default-index https://pypi.org/simple -r packaging/windows-build-requirements.txt
.venv/Scripts/python.exe scripts/fetch_testdata.py
.venv/Scripts/python.exe -m pytest tests -q
.venv/Scripts/python.exe packaging/build_sdpc_codec.py --output dist/sdpc-codec --msys-bash C:\msys64\usr\bin\bash.exe
$env:ND2WSI_SDPC_CODEC_MANIFEST = (Resolve-Path dist/sdpc-codec/sdpc-codec-manifest.json).Path
.venv/Scripts/python.exe packaging/verify_sdpc_codec.py --manifest $env:ND2WSI_SDPC_CODEC_MANIFEST --wheel-only
$codecWheel = (Get-Content $env:ND2WSI_SDPC_CODEC_MANIFEST | ConvertFrom-Json).wheel_file
uv pip install --python .venv/Scripts/python.exe --no-deps --reinstall (Join-Path dist/sdpc-codec $codecWheel)
.venv/Scripts/python.exe packaging/verify_sdpc_codec.py --manifest $env:ND2WSI_SDPC_CODEC_MANIFEST
.venv/Scripts/python.exe packaging/build_windows.py --smoke-file docs/example_cell.nd2
```

To bundle the WebView2 runtime as CI does, download the cab pinned in
`packaging/webview2-fixed-runtime.json`, check its SHA-256, expand it with
`expand.exe <cab> -F:* <folder>`, and add
`--webview2-fixed-runtime <folder>\Microsoft.WebView2.FixedVersionRuntime.<version>.x64`
to the build command.

For the current source, the expected output is
`dist/windows/nd2wsi-viewer-2.6.14_SLACS-module-windows-x64.zip` and its `.sha256` (plus
`dist/windows/nd2wsi-viewer-2.6.14_SLACS-module-windows-x64-setup.exe` when building the NSIS
installer).
The actual version comes from the built package and its build manifest.
There is no packaging switch to skip the mandatory executable smoke checks.

Verify the extracted delivery archive on a Windows target with Windows PowerShell 5.0 or later:

```powershell
./packaging/verify_windows.ps1 -Archive dist/windows/nd2wsi-viewer-2.6.14_SLACS-module-windows-x64.zip -SmokeFile docs/example_cell.nd2
```

This verification uses the shipped EXE without installing Python, checks
archive and EXE hashes, and tests Korean names and spaces in both installation
and source paths. Reports record the tested Windows version and OS architecture.
The build and verification reports describe the machines actually tested;
a passing ARM virtual-machine run does not establish a separate x64-hardware
test result.

The local snapshot runner (`packaging/build_windows_local.ps1`) performs this
extracted-archive check automatically before reporting completion. When
`ND2WSI_SDPC_CODEC_MANIFEST` / `-SdpcCodecManifest` is unset, it runs an early
preflight check and builds the LGPL SDPC codec from source (requiring an x64
MSVC developer shell and MSYS2 `make`/`diffutils` on native x64 Windows; on a
Windows 11 ARM virtual machine, pass a prebuilt x64 codec manifest via
`-SdpcCodecManifest` or `ND2WSI_SDPC_CODEC_MANIFEST`). Its `output/verification`
evidence includes both native GUI and scientific smoke results from the
extracted EXE, including Korean and space-containing paths.

## CI workflow

`.github/workflows/windows.yml` is configured for main-branch pushes, version
tags, pull requests, and manual runs pinned to a full commit SHA. On `windows-2025`
(x64), the `build` job runs the test suites, builds the source-verified LGPL SDPC
decoder, packages and smoke-tests the portable archive
(`nd2wsi-viewer-<version>-windows-x64.zip`), builds the per-user NSIS installer
(`nd2wsi-viewer-<version>-windows-x64-setup.exe`) with
`packaging/build_windows_installer.py`, runs a silent install/smoke/uninstall
check (`packaging/verify_windows_installer.ps1 -Quick`), records artifact hashes
and signing/installer provenance in `dist/windows/build-info.json`, and uploads
`windows-x64-portable`, `windows-x64-installer`, and `windows-x64-release`
workflow artifacts. The downstream `verify` job then validates the portable ZIP
with `packaging/verify_windows.ps1` on clean `windows-2025` (x64) and
`windows-11-arm` (ARM64 x64 emulation) runners, and runs the full
`packaging/verify_windows_installer.ps1` suite on clean `windows-2025` (x64)
without Python installed. A workflow file alone does not establish a successful
run for a particular release; report the exact tested commit and artifact hashes
from completed jobs.

The Windows CI desktops explicitly enable a real LUT clipboard copy/paste round
trip through the packaged toolbar. It checks the success feedback, matched-channel
count and unchanged effective LUT values. This opt-in check replaces clipboard
text, so it is limited to disposable Windows CI sessions; ordinary local smoke
checks do not access the system clipboard. The Windows desktop app uses its
native Unicode clipboard on the owning window's UI thread, not browser clipboard
permission prompts. Only compatible LUT text is returned to the viewer. Each
LUT smoke step has a bounded wait and reports its phase if it fails.

## Local behavior

The source scan remains read-only. Annotations and caches use the same layout
as macOS, beside the source: `nd2wsi/annotations` and `nd2wsi/caches`.
New v2 image caches use one `.nd2svs` file containing the same Zarr v2 encoded
chunks and metadata in SQLite. This is an application cache container, not an
Aperio `.svs` file or a replacement for an original scan. Source-backed overview
caches still require the acquisition; annotations remain separate JSON files.
Opening a matching legacy managed cache can make a verified single-file copy;
automatic opening preserves the legacy directory. Version 1.x cannot read the
new container, so keep original data and required legacy caches when testing a
rollback.

Close all viewers and migration writers before moving or deleting a cache,
especially on Windows where open handles can prevent those operations. A write
can temporarily create a SQLite journal beside the container; do not remove
journal/companion files to force a one-file appearance. The Windows regression suite covers read-only reopen, legacy import, Unicode and long paths, and
cache-handle closure before rename/removal. The current portable archive and historical installer have separate verification
evidence; installer results do not validate a newer portable build.

Windows locks use kernel byte-range locking and safe process-liveness checks.
Cache removal captures file identities and deletes through Windows handles;
directory junctions and symlinks are never traversed during deletion.

Closing the window with the title-bar X, Alt+F4 or the taskbar now waits, as on
macOS, until pending annotation and LUT changes are confirmed saved and active
exports finish. If saving fails (for example an annotation conflict that keeps a
recovery draft), the window stays open with the reason, and editing resumes.
If the viewer itself stops responding, the close gives up within about 40
seconds. Closing again retries the save and, if that fails too, asks whether to
close without confirmed saves. A window whose WebView2 page never loaded and
has no slide open closes at once.

Logs are stored in `%LOCALAPPDATA%\nd2wsi-viewer\logs` (see also
[Session logs](#session-logs)). WebView2 runs in
private mode with temporary browser data. Windows uses Ctrl/Alt shortcuts
and Explorer's reveal command. For a portable copy, install updates by
extracting a newer supplied ZIP into a fresh folder. The Windows update button
opens the GitHub Releases page for manual downloads. Sparkle remains specific
to macOS. For a newer installed version, follow that release's upgrade instructions.

## Session logs

Every viewer window (each is its own process) writes a session log, so a run
such as a demo on the instrument PC can be examined afterwards. A portable copy
writes to the `logs` folder beside `nd2wsi-viewer.exe` when it can create it
there; otherwise, and always for a copy installed with Setup, the log goes to
`%LOCALAPPDATA%\nd2wsi-viewer\Logs\sessions` (on macOS,
`~/Library/Logs/nd2wsi-viewer/sessions`, never inside the app).
`ND2WSI_SESSION_LOG_DIR` selects another folder, and the app log above names
the current file at startup.

Each process writes `session-YYYYMMDD-HHMMSS-<pid>.jsonl`, named by its start
time: one JSON record per line, written immediately so a crash keeps everything
before it. A native crash is written to the matching `-fatal.txt`, which a
normal exit deletes when it is empty. Records include the app version and build
commit, Windows version and build, CPU architecture, the WebView2 runtime used
and whether it started, window open and close (including save-before-close
outcomes), the full paths of files opened and whether they opened, translucent
viewer and Follow events, update checks, script errors from the viewer pages,
caught errors, uncaught exceptions with tracebacks, and a memory and thread
sample every 30 seconds. Each change in SLACS detection is recorded with its
status, whether SLACS was found and its session id, from the main window and
from each translucent window, so a detection that fails on the instrument PC
can be diagnosed afterwards. While Follow observes the stage keys, each accepted
W/A/S/D jog is recorded with its letter, sequence number and step; W/A/S/D
pressed while another program is in front are only counted. No other keys
and no typed text are recorded.

A session keeps only failures and its final record after 50 MB. Each start keeps
the newest 50 sessions and at most 500 MB, deleting older files with these
names in that folder only. The logs stay on the PC; nothing is uploaded.

To send them after a demo, close every viewer window, open the log folder (paste
`%LOCALAPPDATA%\nd2wsi-viewer\Logs\sessions` into the Explorer address bar, or
use the `logs` folder beside the executable), select the `session-*` files from
the demo's date and time, and choose **Send to > Compressed (zipped) folder**.
File paths appear in full, so check them before sending the ZIP outside the lab.

## Optional Authenticode signing

By default, when signing credentials are not configured, `nd2wsi-viewer.exe` and
`nd2wsi-viewer-<version>-windows-x64-setup.exe` are unsigned (`"signing": "unsigned"`
in `dist/windows/build-info.json` and `.build.json`), and Windows SmartScreen
may display an unknown-publisher prompt. Both artifacts include project and
third-party dependency licenses plus `.sha256` checksum sidecars.

Optional SHA-256 Authenticode signing is supported in
`packaging/build_windows_installer.py` (`sign_windows_binary`) and wired into
`.github/workflows/windows.yml`:

- **Local / CLI environment variables**: configure `WINDOWS_SIGN_PFX_PATH` (plus
  optional `WINDOWS_SIGN_PFX_PASSWORD`) or `WINDOWS_SIGN_THUMBPRINT`, optional
  `WINDOWS_SIGNTOOL` (otherwise discovered from `PATH` or Windows Kits SDK), and
  optional `WINDOWS_TIMESTAMP_URL` (defaults to `http://timestamp.digicert.com`).
  `build_windows_installer.py` signs the staged `nd2wsi-viewer.exe` before
  invoking `makensis` and signs `*-windows-x64-setup.exe` after `makensis` using
  `/fd sha256 /tr <url> /td sha256`. Setting `WINDOWS_REQUIRE_SIGNING=1` fails
  closed if credentials or `signtool` are missing.
- **GitHub Actions secrets / variables**: when `WINDOWS_CERT_PFX_BASE64` (with
  optional `WINDOWS_CERT_PASSWORD`) or `WINDOWS_SIGN_THUMBPRINT` is configured,
  `windows.yml` signs the NSIS installer payload executable and Setup binary,
  records `"signing": "authenticode"` in `dist/windows/build-info.json`, and
  deletes temporary PFX material in an `always()` cleanup step. When secrets are
  absent, CI builds succeed cleanly in unsigned mode unless repository variable
  `WINDOWS_REQUIRE_SIGNING=1` is set.
