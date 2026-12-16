# nd2wsi-viewer 2.6.18

## LUT autosave and recovery

- On supported macOS volumes, changes to file metadata no longer block LUT saves when the viewer can verify that the image data and file identity are unchanged. If the source was replaced or cannot be verified, the viewer keeps the pending settings for review.
- If a LUT save blocks a manual quit, the viewer lists the affected slides and gives a reason. Retry, export the pending adjustments, or keep editing. Discarding edits requires separate confirmation. Pending annotation conflicts and active exports still block closing.
- [Recover the exported settings](user-guide.md#recover-unsaved-luts) for a matching image and series. The export includes minimum, maximum, gamma and custom colors. Channel visibility stays local to the view.

## Shading correction

The revised fitter tests for repeating tile patterns along each axis and checks how much periodic signal the estimated correction removes. The existing BF-free method adjusts eligible FITC and Cy3 channels. DAPI and BF stay unchanged. A fitted model can leave visible bands, particularly in an unchanged channel. Compare single-channel views at a fixed display range. See the [validation notes](shading-correction-validation.md).
