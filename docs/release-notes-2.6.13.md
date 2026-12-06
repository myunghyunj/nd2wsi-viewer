# nd2wsi-viewer 2.6.13

- **Quantitative TIFF reads and exports.** Multi-image OME-TIFFs retain each specimen’s channel labels and pixel calibration when overview or label images appear between specimens. The reader resolves X, Y and Z units independently, preserves independent grayscale sample channels and retains native TIFF precision through supported OME-TIFF ROI exports. For 64-bit integer TIFFs, rendered exports remain available.
- **Astromap measurements.** Export a CSV with one row per checked ROI and channel on the current frame, including hidden channels. Each row includes the pixel bounds, area, finite-pixel count and mean intensity before LUT or shading correction. Calibrated scans also include area in µm². [Measurement details](user-guide.md#numbered-regions-with-astromapper)
- **Share a field of view or alignment.** Save a named view and restore its scene, T/P/Z plane, center, magnification and orientation. LUT recall is optional. In Compare, save four-point landmark sets and reload the alignment on the matching sources and planes. [Named views](user-guide.md#return-to-a-named-field-of-view) · [Comparison landmarks](user-guide.md#comparing-scans-and-serial-sections)
- **Annotation recovery.** Annotations track the source, scene and plane. If two windows edit the same annotations, the first save stays on disk and the conflicting edits go into a recovery draft. Large GeoJSON paths use compact output that can be reopened within the viewer’s file-size limit. [Annotation workflow](user-guide.md#measuring-and-marking)
- **Caching and navigation.** Cache builds recheck the acquisition before publishing, and cleanup respects active writers. Invalid pyramid tile sizes fail early, and valid custom tile sizes work with TIFF ROI export. Focused scene menus and buttons respond to their keyboard controls. ND2 time series with missing timing data no longer display a fabricated 1 ms frame interval.

### Downloads

[Available releases and checksums](https://github.com/myunghyunj/nd2wsi-viewer/releases)
