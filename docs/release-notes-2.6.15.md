# nd2wsi-viewer 2.6.15

This release addresses GitHub Issue #18 by allowing users to apply Shading Correction during initial pyramidal cache generation rather than waiting for a separate post-open pass.

- **Initial pyramidal cache Shading Correction prompt.** When opening an uncached slide eligible for Shading Correction (single-frame uncompressed scalar ND2 with eligible channels such as `FITC` or `CY3`) from the startup/welcome screen or when adding tabs, the viewer prompts Yes/No to generate the initial pyramidal cache with Shading Correction applied in a single pass. Cached slides and ineligible formats open directly without prompting, and opening multiple files simultaneously prompts individually for each eligible uncached file.
- **Automatic regular pyramid fallback.** Choosing **Yes** builds the corrected `nd2wsi-cache/5` pyramid directly and automatically falls back to generating a regular `nd2wsi-cache/4` pyramidal cache if no valid shading pattern is detected (`unchanged`). Choosing **No** or dismissing/closing the prompt (`Esc`, `×`, or clicking outside the dialog) generates a regular pyramidal cache directly without interrupting opening.

### Downloads

| Platform | Artifact | Requirements |
| --- | --- | --- |
| macOS (Apple silicon) | [`nd2wsi-viewer-2.6.15-macos-arm64.dmg`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.15/nd2wsi-viewer-2.6.15-macos-arm64.dmg) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.15/nd2wsi-viewer-2.6.15-macos-arm64.dmg.sha256)) | Apple silicon, macOS 14 or later |
| LGPL SDPC sources (macOS) | [`sdpc-codec-sources-macos-arm64.zip`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.15/sdpc-codec-sources-macos-arm64.zip) ([`.sha256`](https://github.com/myunghyunj/nd2wsi-viewer/releases/download/v2.6.15/sdpc-codec-sources-macos-arm64.zip.sha256)) | Corresponding LGPL decoder sources with `.sha256` checksums |

- macOS: Apple silicon, macOS 14 or later. The app is ad-hoc signed; Sparkle update metadata is signed. It is not Developer ID signed or notarized.
- Windows: Windows builds remain on `2.6.14`; see [2.6.14 release notes](release-notes-2.6.14.md) for the current Windows installer and portable ZIP downloads.
- Corresponding LGPL SDPC decoder sources and checksums accompany the macOS release.
