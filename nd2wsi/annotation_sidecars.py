"""Source- and plane-scoped annotation sidecar discovery and migration.

Filesystem naming and legacy migration are shared by the viewer backends;
window isolation and optimistic write conflicts remain in AnnotationWorkspace.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

SLIDE_SUFFIXES = {".nd2", ".czi", ".lif", ".tif", ".tiff", ".qptiff", ".svs", ".sdpc"}

_OME_ZARR_SUFFIX_RE = re.compile(r"\.ome\.zarr$", re.IGNORECASE)
_COMPOUND_SLIDE_SUFFIX_RE = re.compile(r"\.ome\.tiff?$", re.IGNORECASE)


def source_basename(source: str | Path) -> str:
    """Keep local directories out of exports, including cross-platform stores."""
    return Path(str(source).replace("\\", "/")).name


def slide_stem(source: str | Path) -> str:
    """Strip the store suffix and only recognized nested slide extensions."""
    name = source_basename(source)
    zarr_stripped = _OME_ZARR_SUFFIX_RE.sub("", name)
    if zarr_stripped and zarr_stripped != name:
        from .raster import RASTER_SUFFIXES

        name = zarr_stripped
        if Path(name).suffix.lower() not in SLIDE_SUFFIXES | RASTER_SUFFIXES:
            return name
    ome_stripped = _COMPOUND_SLIDE_SUFFIX_RE.sub("", name)
    if ome_stripped and ome_stripped != name:
        return ome_stripped
    stem = Path(name).stem
    return stem or name


def _slide_folder(container: Path) -> Path:
    """The slide's folder, for a cache or store in any layout the app writes."""
    from .cache import MANAGED_DIR
    from .convert import CACHE_DIR_NAME

    home = container.parent
    if home.name in (CACHE_DIR_NAME, "caches"):
        home = home.parent
    if home.name == MANAGED_DIR:
        home = home.parent
    return home


def _manifest_source_path(container: Path, manifest: dict[str, Any]) -> Path | None:
    """The source file a cache records, if it is where the app would put it.

    The manifest comes from inside the cache file, which may come from
    someone else, so its relative path is not trusted to point anywhere.
    Every layout the app writes keeps the source in the slide's folder,
    beside the managed folder that holds the cache; a recorded path that
    leaves that folder, or names a directory, names no source here. A source
    that was since deleted keeps its path, as provenance. Callers use the
    answer as the slide's source (LUT settings, inspection, reveal and
    source-backed reads, each of which checks the file itself).
    """
    from .cache import names_match, resolve_existing_path, source_base

    src = manifest.get("source") or {}
    rel = src.get("relative_path") if isinstance(src, dict) else None
    if not isinstance(rel, str) or not rel:
        return None
    container = Path(container).resolve()
    slide_folder = _slide_folder(container)
    candidate = (source_base(container) / rel).resolve()
    recorded_name = src.get("name")
    if recorded_name and not names_match(candidate.name, Path(str(recorded_name)).name):
        return None
    if candidate.parent != slide_folder:
        return None
    if not candidate.exists() and not candidate.is_symlink():
        matched = resolve_existing_path(candidate, kind="file")
        if matched != candidate:
            if matched.parent != slide_folder:
                return None
            candidate = matched.resolve()
            if recorded_name and not names_match(
                candidate.name, Path(str(recorded_name)).name
            ):
                return None
            if candidate.parent != slide_folder:
                return None
        elif resolve_existing_path(candidate, kind="dir").is_dir():
            return None
    if candidate.is_dir():
        return None
    return candidate.resolve() if candidate.exists() else candidate


def _annotation_source_name(path: Path) -> str | None:
    """Return a legacy sidecar's declared source name, when present."""
    from .annotation_workspace import _read

    try:
        raw = _read(path)
        if raw is None:
            return None
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    source = payload.get("source")
    if isinstance(source, dict):
        name = source.get("name")
        return Path(str(name)).name if name else None
    if isinstance(source, str):
        return Path(source).name
    return None


def _legacy_sidecar_matches(path: Path, source_name: str, home: Path) -> bool:
    """Whether an unscoped sidecar can be migrated without guessing."""
    from .cache import names_match, normalize_name

    declared = _annotation_source_name(path)
    if declared is not None:
        return names_match(declared, source_name)
    from .raster import RASTER_SUFFIXES
    # An unscoped same-stem sidecar may describe the full ND2 pixel grid.
    # A downscaled JPG must never inherit those coordinates implicitly.
    if Path(source_name).suffix.lower() in RASTER_SUFFIXES:
        return False
    stems = {
        normalize_name(Path(source_name).stem),
        normalize_name(slide_stem(source_name)),
    }
    try:
        siblings = [
            item
            for item in home.iterdir()
            if item.is_file()
            and (
                normalize_name(item.stem) in stems
                or normalize_name(slide_stem(item.name)) in stems
            )
            and item.suffix.lower() in SLIDE_SUFFIXES | RASTER_SUFFIXES
        ]
    except OSError:
        siblings = []
    return len(siblings) <= 1


def annotations_sidecar(
    store_path: str | Path, attrs: dict[str, Any], *,
    migrate: bool = True, legacy_paths: list[Path] | None = None,
) -> Path:
    """Return a sidecar path scoped to the source file and selected plane.

    An annotation belongs to one level-0 coordinate space. T, P, and Z are
    therefore part of its identity, just as they are part of cache identity.
    An older unscoped sidecar is claimed by the default plane and copied
    for any other, so every selection keeps seeing its 0.9 work.
    """
    from .cache import (
        ANNOTATIONS_DIR,
        MANAGED_DIR,
        manifest_container,
        normalize_name,
        read_manifest,
        resolve_existing_path,
        selection_tag,
    )
    from .convert import CACHE_DIR_NAME

    store_path = Path(store_path).resolve()
    meta = attrs["nd2wsi"]
    source_name = Path(meta["source"]).name
    candidate_stems = tuple(
        dict.fromkeys(
            (normalize_name(slide_stem(source_name)), normalize_name(Path(source_name).stem))
        )
    )

    container = manifest_container(store_path)
    # Always the slide's folder by the cache's own location: a recorded
    # source (_manifest_source_path) is only ever accepted inside it, so the
    # manifest of a cache from elsewhere cannot move the annotations.
    home = _slide_folder(container if container is not None else store_path)

    manifest = read_manifest(container) if container is not None else None
    raw_selection = (manifest or {}).get("selection") or meta.get("selection") or {}
    if not isinstance(raw_selection, dict):
        raise ValueError("the cache names its image plane in an unreadable form")
    selection = {
        key: raw_selection[key]
        for key in ("t", "p")
        if key in raw_selection
    }
    if "z_resolved" in raw_selection:
        selection["z"] = raw_selection["z_resolved"]
    elif "z" in raw_selection:
        selection["z"] = raw_selection["z"]

    safe_source = re.sub(r'[\/:*?"<>|\x00-\x1f]+', "_", normalize_name(source_name))
    filename = f"annotations_{safe_source}"
    if selection:
        filename += f"--{selection_tag(selection)}"
    filename += ".json"

    target_dir = home / MANAGED_DIR / ANNOTATIONS_DIR
    candidate_new = target_dir / filename
    if candidate_new.parent != target_dir:
        raise ValueError(f"annotation sidecar name {filename!r} leaves its folder")
    new = resolve_existing_path(candidate_new, kind="file")
    if new.parent != target_dir:
        raise ValueError(f"annotation sidecar name {filename!r} leaves its folder")
    if migrate:
        target_dir.mkdir(parents=True, exist_ok=True)

    if not new.exists():
        old_paths = tuple(
            dict.fromkeys(
                resolve_existing_path(candidate, kind="file")
                for stem in candidate_stems
                for candidate in (
                    target_dir / f"annotations_{stem}.json",
                    home / f"annotations_{stem}.json",
                    home / CACHE_DIR_NAME / f"annotations_{stem}.json",
                    home / f"{stem}.annotations.json",
                    store_path.parent / f"annotations_{stem}.json",
                )
            )
        )
        for old in old_paths:
            if old == new or old.is_symlink() or not old.exists():
                continue
            if not _legacy_sidecar_matches(old, source_name, home):
                note = (
                    f"legacy annotation sidecar {old.name} was not imported "
                    f"because its source is ambiguous. To attach its marks, use Import with {old}."
                )
                if note not in meta.setdefault("notes", []):
                    meta["notes"].append(note)
                continue
            if not migrate:
                if legacy_paths is not None:
                    legacy_paths.append(old)
                break
            # the default plane inherits the unscoped file outright; any
            # other selection takes a copy, because one unscoped sidecar
            # used to serve every plane and the rest must keep finding it
            claim = not selection or (
                int(raw_selection.get("t", 0) or 0) == 0
                and int(raw_selection.get("p", 0) or 0) == 0
                and str(raw_selection.get("z", "mid")) in ("mid", "0")
            )
            try:
                if new.exists():
                    break
                if claim:
                    try:
                        os.link(old, new)
                        old.unlink()
                    except OSError:
                        if new.exists():
                            break
                        old.rename(new)
                else:
                    import uuid

                    from .annotation_workspace import _read

                    raw_bytes = _read(old)
                    if raw_bytes is None:
                        continue
                    tmp = new.with_name(f".{new.name}.{uuid.uuid4().hex}.tmp")
                    try:
                        with tmp.open("xb") as fh:
                            fh.write(raw_bytes)
                            fh.flush()
                            os.fsync(fh.fileno())
                        os.replace(tmp, new)
                    finally:
                        tmp.unlink(missing_ok=True)
                break
            except OSError:
                continue
    return new


def plate_annotations_sidecar(
    path: str | Path, attrs: dict[str, Any], p: int, *, create_directory: bool = True,
) -> Path:
    """The sidecar for one site of a plate file, beside the slide.

    Annotations on a plate are per site and shared across time and z, so
    the site index is the only scope in the name.
    """
    from .cache import ANNOTATIONS_DIR, MANAGED_DIR, normalize_name, resolve_existing_path

    path = Path(path).resolve()
    source_name = Path(attrs["nd2wsi"]["source"]).name or path.name
    safe_source = re.sub(r'[\/:*?"<>|\x00-\x1f]+', "_", normalize_name(source_name))
    target_dir = _slide_folder(path) / MANAGED_DIR / ANNOTATIONS_DIR
    if create_directory:
        target_dir.mkdir(parents=True, exist_ok=True)
    return resolve_existing_path(
        target_dir / f"annotations_{safe_source}--site{int(p)}.json",
        kind="file",
    )


def confocal_plane_selection(meta: dict[str, Any], frame: tuple[int, int, int]) -> dict[str, int]:
    """Map a stack's local site zero back to its position in the source container."""
    t, p, z = frame
    selection = meta.get("selection")
    sites = int((meta.get("plate") or {}).get("P", 1) or 1)
    if p == 0 and sites <= 1 and isinstance(selection, dict):
        series = selection.get("p")
        if type(series) is int:
            p = series
    return {"t": t, "p": p, "z": z}


def confocal_annotations_sidecar(
    path: str | Path, attrs: dict[str, Any], frame: tuple[int, int, int],
) -> tuple[Path, Path | None]:
    """Discover a confocal/stack plane and a non-destructive legacy fallback.

    Reuse the pre-plate T/P/Z identity, so converted selections and interactive
    planes see the same marks. When a single-scene stack source targets a
    container series (``selection.p`` with ``plate.P <= 1``), preserve that
    series index so distinct scenes never share ``p=0`` plane sidecars.
    A 2.6.1 site-wide document is a fallback only; callers copy it (never move
    or merge it) into a missing plane document. Discovery itself must remain
    read-only for Agent window snapshots.
    """
    meta = attrs["nd2wsi"]
    selection = confocal_plane_selection(meta, frame)
    selected = {**attrs, "nd2wsi": {**meta, "selection": selection}}
    legacy: list[Path] = []
    canonical = annotations_sidecar(path, selected, migrate=False, legacy_paths=legacy)
    if canonical.exists():
        return canonical, None
    shared = plate_annotations_sidecar(path, attrs, selection["p"], create_directory=False)
    if shared.is_file() and not shared.is_symlink():
        return canonical, shared
    return canonical, legacy[0] if legacy else None
