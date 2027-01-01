#!/usr/bin/env python3
"""Prune test suites, bytecode caches, and unused subpackages from a macOS .app bundle.

PyInstaller 6 splits ``.app`` bundles across ``Contents/Frameworks`` and
``Contents/Resources`` using bidirectional relative symlinks so ``codesign --strict``
sees only code in ``Frameworks`` and data in ``Resources``.  Removing directories on
both sides and sweeping any resulting broken internal symlinks preserves strict
code-signing layout integrity while refusing external symlinks.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

PRUNED_DIRS = {"tests", "__pycache__", "_tcl_data", "_tk_data", "tkinter"}
PRUNED_SUBTREES = (
    "scipy/io",
    "scipy/cluster",
    "scipy/odr",
    "scipy/datasets",
    "dask/dataframe",
    "dask/bag",
    "dask/diagnostics",
    "xsdata/cli",
    "xsdata/codegen",
)


def _assert_safe_target(path: Path, contents_root: Path) -> None:
    """Refuse symlinks or paths whose lexical/resolved target escapes Contents/."""
    if path.is_symlink():
        raw_target = os.readlink(path)
        if os.path.isabs(raw_target):
            candidate = Path(os.path.normpath(raw_target))
        else:
            candidate = Path(os.path.normpath(str(path.parent / raw_target)))
        if not candidate.is_relative_to(contents_root):
            raise RuntimeError(f"Refusing to prune external symlink: {path} -> {raw_target}")
        return
    if not path.resolve().is_relative_to(contents_root):
        raise RuntimeError(f"Refusing to prune path outside bundle Contents: {path}")


def _remove_tree_or_link(path: Path, contents_root: Path) -> int:
    _assert_safe_target(path, contents_root)
    if path.is_symlink():
        path.unlink()
        return 1
    count = sum(1 for item in path.rglob("*") if item.is_file() or item.is_symlink())
    shutil.rmtree(path)
    return count


def prune_macos_app(app_bundle: Path) -> int:
    contents = (app_bundle / "Contents").resolve(strict=True)
    roots = [contents / name for name in ("Frameworks", "Resources") if (contents / name).is_dir()]
    removed = 0

    for sub_root in roots:
        for rel in PRUNED_SUBTREES:
            candidate = sub_root / rel
            if candidate.is_symlink() or candidate.exists():
                removed += _remove_tree_or_link(candidate, contents)

    for sub_root in roots:
        for current, dirs, _files in os.walk(sub_root, topdown=True, followlinks=False):
            for name in [d for d in dirs if d in PRUNED_DIRS]:
                target = Path(current, name)
                dirs.remove(name)
                removed += _remove_tree_or_link(target, contents)

    # Sweep any dangling internal symlinks whose cross-tree target was pruned above,
    # and clean up any empty directories left behind under Frameworks/Resources.
    for sub_root in roots:
        for current, dirs, files in os.walk(sub_root, topdown=False, followlinks=False):
            cur_path = Path(current)
            for name in [*files, *dirs]:
                entry = cur_path / name
                if entry.is_symlink() and not entry.exists():
                    _assert_safe_target(entry, contents)
                    entry.unlink()
                    removed += 1
            if cur_path != sub_root and not cur_path.is_symlink():
                try:
                    if not any(cur_path.iterdir()):
                        cur_path.rmdir()
                except OSError:
                    pass

    return removed


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: prune_macos_bundle.py <path-to-App.app>", file=sys.stderr)
        return 2
    app = Path(sys.argv[1])
    removed = prune_macos_app(app)
    print(f"   pruned {removed} unused test/cache/subpackage entries from {app.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
