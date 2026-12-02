"""Command-line tools for local whole-slide and confocal viewing, pyramid caching, and ROI export.

``view`` serves slides directly or builds/reuses a managed ``.nd2svs`` viewing
cache. ``convert`` writes a self-contained ``.nd2svs`` or OME-Zarr pyramid.
``crop`` reads native ND2 pixels directly.
"""

from __future__ import annotations

import argparse
import errno
import os
import stat
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from .reader import PlaneSelection, parse_z
from .windows_fs import is_windows_name_surrogate_reparse


def _add_selection_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--t", type=int, default=0, help="timepoint index (default 0)")
    p.add_argument(
        "--z",
        type=str,
        default="mid",
        help="Z plane: index, 'mid' (default) or 'max' (max-intensity projection)",
    )
    p.add_argument(
        "--position",
        type=int,
        default=0,
        help="position, scene, or series index for multipoint/multi-series files",
    )


def confirm_pyramid(slide: str | Path, assume_yes: bool = False) -> bool:
    """Report what an SVS pyramid will cost and ask whether to build it.

    ND2 pyramids land near the size of the file itself, so only SVS gets the
    question. Non-interactive runs go ahead, which keeps scripts working.
    """
    from .convert import estimate_store_bytes
    from .reader import nice_bytes
    from .svs import is_svs

    if assume_yes or not is_svs(slide):
        return True
    est = estimate_store_bytes(slide)
    times = est["bytes"] / max(1, est["source_bytes"])
    print(
        f"{Path(slide).name} is {nice_bytes(est['source_bytes'])} of compressed "
        f"tiles. Its pyramid needs about {est['human']}, roughly {times:.0f} "
        f"times that, next to the slide."
    )
    print(f"  {nice_bytes(est['free_bytes'])} free on this volume.")
    if not sys.stdin.isatty():
        return True
    return input("build it? [Y/n] ").strip().lower() in ("", "y", "yes")


def _add_convert_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--tile",
        type=int,
        default=None,
        help="pyramid tile size (default picks for the volume, 1024 on "
        "big-block disks such as exFAT, else 512)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        help="dask worker threads (default: auto from this machine's CPU count)",
    )
    p.add_argument("--overwrite", action="store_true", help="replace existing store")
    p.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="skip the disk-space question asked before converting an SVS",
    )
    _add_selection_args(p)


def _add_serve_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument(
        "--max-render-mpx",
        type=float,
        default=400.0,
        help="cap for rendered (png/jpg) ROI exports in megapixels; "
        "tiff export streams and has no cap",
    )


def _selection(args: argparse.Namespace) -> PlaneSelection:
    return PlaneSelection(t=args.t, p=args.position, z=parse_z(args.z))


def _collect_store_info(path: Path) -> dict[str, Any]:
    from .cache import read_manifest
    from .convert import open_store

    manifest = (
        read_manifest(path)
        if path.is_file() or (path / "manifest.json").is_file()
        else None
    )
    size_bytes = (
        path.stat().st_size
        if path.is_file()
        else sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    )
    if isinstance(manifest, dict) and manifest.get("kind") == "plate":
        thumbs = manifest.get("thumbs") or {}
        shape = list(thumbs.get("shape") or [])
        return {
            "file": str(path),
            "size_bytes": size_bytes,
            "format": manifest.get("format") or "nd2wsi-plate/2",
            "kind": "plate",
            "source": (manifest.get("source") or {}).get("name"),
            "selection": {},
            "shape": shape,
            "levels": [],
            "tile": None,
            "dtype": thumbs.get("dtype"),
            "rgb": False,
            "channels": [],
            "pixel_size_um": None,
            "objective_magnification": None,
        }
    store_target = (
        path / "store.ome.zarr"
        if path.is_dir()
        and (path / "store.ome.zarr").is_dir()
        and not (path / ".zattrs").is_file()
        else path
    )
    root, attrs = open_store(store_target)
    try:
        meta = attrs.get("nd2wsi") or {}
        omero_channels = list((attrs.get("omero") or {}).get("channels") or [])
        levels = list(meta.get("levels") or [])
        ov = meta.get("overview_of")
        if isinstance(ov, dict):
            width = int(ov.get("width") or 0)
            height = int(ov.get("height") or 0)
        elif levels:
            width = int(levels[0].get("width") or 0)
            height = int(levels[0].get("height") or 0)
        else:
            width = height = 0
        fmt = (
            manifest.get("format")
            if isinstance(manifest, dict) and manifest.get("format")
            else (
                "nd2svs"
                if path.suffix.lower() == ".nd2svs"
                else "OME-Zarr (nd2wsi)"
            )
        )
        return {
            "file": str(path),
            "size_bytes": size_bytes,
            "format": fmt,
            "kind": meta.get("kind")
            or (manifest.get("kind") if isinstance(manifest, dict) else None)
            or "full",
            "source": meta.get("source"),
            "selection": meta.get("selection") or {},
            "width": width,
            "height": height,
            "levels": levels,
            "tile": meta.get("tile"),
            "dtype": meta.get("dtype"),
            "rgb": bool(meta.get("rgb")),
            "channels": [
                {
                    "label": c.get("label"),
                    "color": f"#{str(c.get('color') or '').lstrip('#')}",
                }
                for c in omero_channels
            ],
            "pixel_size_um": meta.get("pixel_size_um"),
            "objective_magnification": meta.get("objective_magnification"),
        }
    finally:
        close = getattr(root, "close", None)
        if close is not None:
            close()


def _format_store_info(info: dict[str, Any]) -> str:
    from .reader import nice_bytes

    lines = [
        f"File          : {info['file']} ({nice_bytes(int(info.get('size_bytes') or 0))})",
        f"Format        : {info['format']} ({info.get('kind', 'full')})",
        f"Source        : {info.get('source') or 'unknown'}",
        f"Selection     : {info.get('selection')}",
    ]
    if info.get("kind") == "plate":
        lines.append(f"Thumb shape   : {info.get('shape')}, dtype={info.get('dtype')}")
        return "\n".join(lines)
    lvl_count = len(info.get("levels") or [])
    lines.append(
        f"Dimensions    : {info['width']} x {info['height']} px, "
        f"levels={lvl_count}, tile={info.get('tile')}"
    )
    lines.append(
        f"Pixel type    : {info.get('dtype')} ({'RGB' if info.get('rgb') else 'grayscale'})"
    )
    if info.get("pixel_size_um"):
        py, px = info["pixel_size_um"]
        lines.append(f"Pixel size    : {px:.4f} x {py:.4f} µm/px")
    else:
        lines.append("Pixel size    : uncalibrated")
    if info.get("objective_magnification"):
        lines.append(f"Objective     : {info['objective_magnification']:g}x")
    lines.append("Channels      :")
    for ch in info.get("channels") or []:
        lines.append(f"  - {ch['label']} ({ch['color']})")
    return "\n".join(lines)


def _format_ometiff_info(info: dict[str, Any]) -> str:
    from .reader import nice_bytes

    lines = [
        f"File          : {info['file']} ({nice_bytes(int(info.get('size_bytes') or 0))})",
        f"Format        : {info['format']} (series={info.get('series_count', 1)}, "
        f"tiled={info.get('tiled')}, levels={info.get('pyramid_levels', 1)})",
        f"Dimensions    : {info['width']} x {info['height']} px, "
        f"C={info['channels']}, Z={info['z_planes']}, T={info['timepoints']}",
        f"Pixel type    : {info['dtype']} ({'RGB' if info.get('rgb') else 'fluorescence/scalar'})",
    ]
    if info.get("pixel_size_um"):
        py, px = info["pixel_size_um"]
        lines.append(
            f"Pixel size    : {px:.4f} x {py:.4f} µm/px ({info.get('calibration_source')})"
        )
    else:
        lines.append("Pixel size    : uncalibrated")
    if info.get("z_step_um"):
        lines.append(f"Z step        : {info['z_step_um']:.4f} µm")
    if info.get("magnification"):
        lines.append(f"Objective     : {info['magnification']:g}x")
    lines.append("Channels      :")
    for ch in info.get("channel_info") or []:
        lines.append(f"  - {ch['name']} ({ch['color']})")
    return "\n".join(lines)


class _WindowsPipeStdout:
    """Normalize Windows CRT pipe errors only at stdout's write/flush boundary."""

    def __init__(self, stream):
        self._stream = stream

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def _call(self, operation, *args):
        try:
            return operation(*args)
        except OSError as exc:
            # The Windows CRT maps a closed pipe to EINVAL rather than EPIPE.
            # Regular-file errors and failures from the command are not pipes.
            if exc.errno == errno.EINVAL:
                try:
                    is_pipe = stat.S_ISFIFO(os.fstat(self._stream.fileno()).st_mode)
                except (AttributeError, OSError, ValueError):
                    is_pipe = False
                if is_pipe:
                    raise BrokenPipeError(errno.EPIPE, "stdout pipe closed") from exc
            raise

    def write(self, text):
        return self._call(self._stream.write, text)

    def flush(self):
        return self._call(self._stream.flush)


def main(argv: list[str] | None = None) -> int:
    stdout = _WindowsPipeStdout(sys.stdout) if sys.platform == "win32" else sys.stdout
    with redirect_stdout(stdout):
        try:
            try:
                result = _main(argv)
            except SystemExit:
                # argparse exits still need buffered output flushed here.
                sys.stdout.flush()
                raise
            # Do not mask an unrelated command error with a failed final flush.
            sys.stdout.flush()
            return result
        except BrokenPipeError:
            # Keep Python's SIGPIPE handling: SIG_DFL also kills the viewer on
            # disconnected HTTP clients. Avoid another flush error at exit.
            devnull = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull, sys.stdout.fileno())
            finally:
                os.close(devnull)
            return 1


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nd2wsi",
        description="Local whole-slide and confocal viewing for Nikon ND2, Zeiss CZI, "
        "Leica LIF, OME-TIFF/TIFF, Aperio SVS, and SDPC, with native-value ROI export.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser(
        "info",
        help="inspect an ND2/CZI/LIF/OME-TIFF/SVS/SDPC/.nd2svs/.ome.zarr file's internal layout",
    )
    p_info.add_argument("nd2")
    p_info.add_argument("--json", action="store_true", help="machine-readable output")

    p_conv = sub.add_parser(
        "convert",
        help="ND2/CZI/LIF/SVS -> single-file .nd2svs or OME-Zarr multiscale pyramid",
    )
    p_conv.add_argument("nd2")
    p_conv.add_argument(
        "out",
        nargs="?",
        help="output .nd2svs file or .ome.zarr directory (default: pyramids/<source>.ome.zarr)",
    )
    _add_convert_args(p_conv)

    p_crop = sub.add_parser(
        "crop",
        help="crop a native-resolution ROI straight out of an ND2, as a new .nd2",
    )
    p_crop.add_argument("nd2")
    p_crop.add_argument("out", help="output .nd2 file")
    p_crop.add_argument(
        "--overwrite", action="store_true", help="replace an existing output file"
    )
    p_crop.add_argument("--x", type=int, required=True, help="left edge (px)")
    p_crop.add_argument("--y", type=int, required=True, help="top edge (px)")
    p_crop.add_argument("--w", type=int, required=True, help="width (px)")
    p_crop.add_argument("--h", type=int, required=True, help="height (px)")
    p_crop.add_argument(
        "--c", type=str, default=None, help="channel subset, e.g. 0 or 0,2 (default all)"
    )
    _add_selection_args(p_crop)

    p_tidy = sub.add_parser(
        "tidy", help="collect caches and annotations into the managed nd2wsi folder"
    )
    p_tidy.add_argument("folder", nargs="+", help="folder(s) holding slides")
    p_tidy.add_argument(
        "--dry-run", action="store_true", help="list the moves without making them"
    )
    p_tidy.add_argument(
        "--move-annotations",
        action="store_true",
        help="move stray annotation sidecars into nd2wsi/annotations/",
    )
    p_tidy.add_argument(
        "--remove-stale-builds",
        action="store_true",
        help="delete leftover .building-* staging dirs with no live builder",
    )
    p_tidy.add_argument(
        "--remove-corrupt-caches",
        action="store_true",
        help="delete quarantined *.corrupt-* caches",
    )

    p_serve = sub.add_parser(
        "serve", help="serve the viewer for converted .nd2svs or OME-Zarr store(s)"
    )
    p_serve.add_argument("store", nargs="+", help="one tab per store")
    _add_serve_args(p_serve)

    p_view = sub.add_parser(
        "view",
        help="serve a slide or stack directly, or build/reuse a .nd2svs viewing cache",
    )
    p_view.add_argument("nd2", nargs="+", help="one tab per slide")
    p_view.add_argument(
        "--store", help="portable pyramid location for an explicit conversion"
    )
    _add_convert_args(p_view)
    _add_serve_args(p_view)

    command_args = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(command_args)
    if getattr(args, "tile", None) is not None and args.tile < 1:
        parser.error("--tile must be a positive integer")

    from .czi import collect_czi_info, format_czi_info, is_czi
    from .lif import collect_lif_info, format_lif_info, is_lif
    from .ometiff import collect_ometiff_info, is_ometiff
    from .raster import is_raster
    from .sdpc import is_sdpc
    from .svs import is_svs as _is_svs

    def _is_non_svs_ometiff(target: str | Path) -> bool:
        return not _is_svs(target) and is_ometiff(target)

    if args.cmd == "convert" and (is_sdpc(args.nd2) or _is_non_svs_ometiff(args.nd2)):
        fmt = "SDPC" if is_sdpc(args.nd2) else "OME-TIFF/TIFF"
        parser.error(f"{fmt} supports direct viewing and ROI export, not pyramid conversion; use 'view' to open it")
    if args.cmd == "crop" and (
        is_sdpc(args.nd2) or is_czi(args.nd2) or is_lif(args.nd2) or _is_non_svs_ometiff(args.nd2)
    ):
        fmt = (
            "SDPC"
            if is_sdpc(args.nd2)
            else ("CZI" if is_czi(args.nd2) else ("LIF" if is_lif(args.nd2) else "OME-TIFF/TIFF"))
        )
        parser.error(f"'crop' reads native ND2 files only; open the {fmt} with 'view' and use ROI export")
    if args.cmd == "view" and any(is_sdpc(path) or is_raster(path) or _is_non_svs_ometiff(path) for path in args.nd2):
        conversion_flags = {"--store", "--overwrite", "--t", "--position", "--z", "--tile", "--workers", "--yes", "-y"}
        if any(argument.split("=", 1)[0] in conversion_flags for argument in command_args):
            source_format = (
                "SDPC"
                if any(is_sdpc(path) for path in args.nd2)
                else ("OME-TIFF/TIFF" if any(_is_non_svs_ometiff(path) for path in args.nd2) else "JPEG/PNG")
            )
            parser.error(f"{source_format} supports direct viewing only; conversion and T/Z/position options are unavailable")

    if args.cmd == "info":
        import json

        from .sdpc import sdpc_info
        from .svs import collect_svs_info, format_svs_info, is_svs

        info_path = Path(args.nd2)
        is_store_target = (
            info_path.suffix.lower() == ".nd2svs"
            or info_path.name.lower().endswith(".ome.zarr")
            or (
                info_path.is_dir()
                and (
                    (info_path / ".zattrs").is_file()
                    or (info_path / "store.ome.zarr").is_dir()
                )
            )
        )
        if is_store_target:
            info = _collect_store_info(info_path)
            if args.json:
                print(json.dumps(info, indent=2, default=str))
            else:
                print(_format_store_info(info))
            return 0
        if is_sdpc(args.nd2):
            # SDPC carries nested header/pyramid metadata. Preserve that
            # structure in both human-readable and --json inspection output.
            print(json.dumps(sdpc_info(args.nd2), indent=2, ensure_ascii=False))
            return 0
        elif is_svs(args.nd2):
            collect_info, format_info = collect_svs_info, format_svs_info
        elif is_czi(args.nd2):
            collect_info, format_info = collect_czi_info, format_czi_info
        elif is_lif(args.nd2):
            collect_info, format_info = collect_lif_info, format_lif_info
        elif is_ometiff(args.nd2):
            collect_info, format_info = collect_ometiff_info, _format_ometiff_info
        else:
            from .inspect_nd2 import collect_info, format_info

        info = collect_info(args.nd2)
        if args.json:
            print(json.dumps(info, indent=2, default=str))
        else:
            print(format_info(info))
        return 0

    if args.cmd == "convert":
        from .convert import convert, default_store_path

        out = Path(args.out) if args.out else default_store_path(args.nd2)
        if not out.exists() and not confirm_pyramid(args.nd2, args.yes):
            print("nothing built")
            return 0
        convert(
            args.nd2,
            out,
            tile=args.tile,
            selection=_selection(args),
            overwrite=args.overwrite,
            workers=args.workers,
        )
        return 0

    if args.cmd == "tidy":
        from .cache import (
            ANNOTATIONS_DIR,
            MANAGED_DIR,
            resolve_existing_path,
            sweep_stale_builds,
        )
        from .cache_removal import _delete_verified_cache_tree, rescue_annotations
        from .convert import CACHE_DIR_NAME, tidy_caches
        from .reader import nice_bytes

        total = swept = freed = 0
        for folder in args.folder:
            folder = Path(folder)
            res = tidy_caches(folder, dry_run=args.dry_run)
            total += len(res["moved"])
            swept += res["swept"]
            freed += res["freed"]
            for src, dst in res["moved"]:
                verb = "would move" if args.dry_run else "moved"
                print(f"{verb} {src.name} -> {CACHE_DIR_NAME}/{dst.name}")

            if args.move_annotations:
                target = folder / MANAGED_DIR / ANNOTATIONS_DIR
                for stray in sorted(folder.glob("annotations_*.json")) + sorted(
                    (folder / CACHE_DIR_NAME).glob("annotations_*.json")
                ):
                    dest = target / stray.name
                    if resolve_existing_path(dest, kind="file").exists():
                        print(f"kept {stray} (a copy already lives in the managed folder)")
                        continue
                    if args.dry_run:
                        print(f"would move {stray.name} -> {MANAGED_DIR}/{ANNOTATIONS_DIR}/")
                        continue
                    target.mkdir(parents=True, exist_ok=True)
                    try:
                        os.link(stray, dest)
                    except FileExistsError:
                        print(f"kept {stray} (a copy already lives in the managed folder)")
                        continue
                    except OSError:
                        existing_dest = resolve_existing_path(dest, kind="file")
                        if existing_dest.exists() or existing_dest.is_symlink():
                            print(f"kept {stray} (a copy already lives in the managed folder)")
                            continue
                        stray.rename(dest)
                    else:
                        stray.unlink()
                    print(f"moved {stray.name} -> {MANAGED_DIR}/{ANNOTATIONS_DIR}/")

            caches = folder / MANAGED_DIR / "caches"
            if args.remove_stale_builds and not args.dry_run:
                n = sweep_stale_builds(caches)
                if n:
                    print(f"removed {n} stale build dir(s)")
            if args.remove_corrupt_caches:
                for corpse in sorted(caches.glob("*.corrupt-*")) + sorted(
                    (folder / CACHE_DIR_NAME).glob("*.corrupt-*")
                ):
                    try:
                        expected = corpse.stat(follow_symlinks=False)
                    except OSError as exc:
                        print(f"kept {corpse.name} ({exc})", file=sys.stderr)
                        continue
                    is_reparse = is_windows_name_surrogate_reparse(expected)
                    if not stat.S_ISDIR(expected.st_mode) or is_reparse:
                        print(f"kept {corpse.name} (quarantined single files or links may contain preserved work; review explicitly)")
                        continue
                    if args.dry_run:
                        print(f"would remove {corpse.name}")
                        continue
                    # Quarantine keeps old stores whole because an older build
                    # may have put annotations inside; lift them out first.
                    try:
                        rescued = rescue_annotations(corpse, folder / MANAGED_DIR / ANNOTATIONS_DIR)
                        _delete_verified_cache_tree(corpse, expected)
                    except (OSError, ValueError) as exc:
                        print(f"kept {corpse.name} ({exc})", file=sys.stderr)
                        continue
                    for saved in rescued:
                        print(f"rescued {saved.name} -> {MANAGED_DIR}/{ANNOTATIONS_DIR}/")
                    print(f"removed {corpse.name}")
        print(f"{total} store(s) {'to move' if args.dry_run else 'collected'}")
        if swept:
            print(f"swept {swept} AppleDouble files, {nice_bytes(freed)} recovered")
        return 0

    if args.cmd == "crop":
        from .export_nd2 import crop_nd2_to_nd2

        if Path(args.out).exists() and not args.overwrite:
            print(
                f"error: {args.out} exists (use --overwrite to replace it)",
                file=sys.stderr,
            )
            return 1

        channels = [int(t) for t in args.c.split(",") if t.strip()] if args.c else None
        try:
            res = crop_nd2_to_nd2(
                args.nd2,
                args.out,
                args.x,
                args.y,
                args.w,
                args.h,
                selection=_selection(args),
                channels=channels,
            )
        except (RuntimeError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        if res["um"] is not None:
            wum, hum = res["um"]
            physical = f"({wum:.0f} x {hum:.0f} um) "
            cal = f", {res['pixel_size_um']:.4f} um/px"
        else:
            physical = ""
            cal = ", uncalibrated"
        print(
            f"wrote {args.out}: {res['w']} x {res['h']} px "
            f"{physical}at x={res['x']} y={res['y']}, "
            f"channels {res['channels']}{cal}"
        )
        return 0

    if args.cmd == "serve":
        from .server import serve

        serve(
            [Path(s) for s in args.store],
            host=args.host,
            port=args.port,
            max_render_mpx=args.max_render_mpx,
        )
        return 0

    if args.cmd == "view":
        from .cache import SINGLE_FILE_SUFFIX
        from .convert import (
            _store_matches_selection,
            convert,
            default_store_path,
            ensure_cache,
            existing_cache_store,
            open_store,
        )
        from .plate import is_plate_file
        from .server import serve
        from .svs import is_svs

        explicit = bool(
            args.store or args.overwrite or args.t or args.position
            or args.z != "mid" or args.tile
        )
        stores = []
        for slide in args.nd2:
            if Path(slide).suffix.lower() == SINGLE_FILE_SUFFIX:
                if explicit:
                    parser.error("a .nd2svs cache cannot use conversion or plane-selection options")
                stores.append(Path(slide))
                continue
            if not explicit:
                # the default view goes through the managed cache: identity
                # checked, atomically built, straight from the file for SVS
                if (
                    is_raster(slide)
                    or is_sdpc(slide)
                    or (is_svs(slide) and existing_cache_store(slide) is None)
                    or _is_non_svs_ometiff(slide)
                ):
                    print(f"{Path(slide).name}: serving straight from the file")
                    stores.append(Path(slide))
                elif is_plate_file(slide):
                    # a time series of sites has no pyramid to build
                    print(f"{Path(slide).name}: time series of sites, served from the file")
                    stores.append(Path(slide))
                else:
                    stores.append(ensure_cache(slide, selection=_selection(args)))
                continue
            # explicit knobs mean a deliberate, portable store
            selection = _selection(args)
            store = default_store_path(slide)
            if args.store and len(args.nd2) == 1:
                store = Path(args.store)
            store_matches = False
            plane_matches = False
            if not args.overwrite and store.exists():
                try:
                    root, attrs = open_store(store)
                    close = getattr(root, "close", None)
                    if close is not None:
                        close()
                    slide_resolved = Path(slide).resolve()
                    from .cache import (
                        fingerprints_match,
                        manifest_container,
                        names_match,
                        quick_fingerprint,
                        read_manifest,
                    )

                    m_cont = manifest_container(store)
                    m_data = read_manifest(m_cont) if m_cont is not None else None
                    has_manifest_fp = False
                    manifest_fp_ok = True
                    if isinstance(m_data, dict) and isinstance(m_data.get("source"), dict):
                        has_manifest_fp = True
                        src_rec = m_data["source"]
                        if (
                            not names_match(src_rec.get("name"), slide_resolved.name)
                            or not fingerprints_match(src_rec, quick_fingerprint(slide_resolved))
                        ):
                            manifest_fp_ok = False
                    store_matches = manifest_fp_ok and _store_matches_selection(
                        slide_resolved,
                        attrs,
                        selection,
                        tile=args.tile,
                        require_provenance=bool(args.store) and not has_manifest_fp,
                    )
                    plane_matches = manifest_fp_ok and _store_matches_selection(
                        slide_resolved,
                        attrs,
                        selection,
                        tile=None,
                        require_provenance=bool(args.store) and not has_manifest_fp,
                    )
                except (ValueError, FileNotFoundError, OSError):
                    store_matches = False
                    plane_matches = False
            if store_matches:
                print(f"reusing existing pyramid {store} (use --overwrite to rebuild)")
            elif not args.overwrite and store.exists() and not args.store:
                existing_exact = existing_cache_store(slide, selection, tile=args.tile)
                if existing_exact is not None:
                    store = existing_exact
                elif args.tile is not None and (
                    plane_matches or existing_cache_store(slide, selection, tile=None) is not None
                ):
                    print(
                        f"error: {store} exists for a different source, plane selection, or tile size "
                        "(use --overwrite or --store PATH to replace or redirect it)",
                        file=sys.stderr,
                    )
                    return 1
                else:
                    if not confirm_pyramid(slide, args.yes):
                        print(f"skipped {Path(slide).name}")
                        continue
                    store = ensure_cache(slide, tile=args.tile, selection=selection)
            elif not args.overwrite and store.exists():
                print(
                    f"error: {store} exists for a different source, plane selection, or tile size "
                    "(use --overwrite to replace it)",
                    file=sys.stderr,
                )
                return 1
            else:
                if not confirm_pyramid(slide, args.yes):
                    print(f"skipped {Path(slide).name}")
                    continue
                convert(
                    slide,
                    store,
                    tile=args.tile,
                    selection=selection,
                    overwrite=args.overwrite,
                    workers=args.workers,
                )
            stores.append(store)
        if not stores:
            return 0
        serve(
            stores,
            host=args.host,
            port=args.port,
            max_render_mpx=args.max_render_mpx,
        )
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
