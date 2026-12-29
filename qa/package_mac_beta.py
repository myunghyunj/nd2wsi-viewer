#!/usr/bin/env python3
"""Package a Finder-launchable smoke kit for the DMG exercised in the macOS GUI job."""
import argparse
import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from nd2wsi.convert import existing_cache_store

QA = Path(__file__).resolve().parent
REPO = QA.parent
SAMPLE_SHA = "51d603317947b04c3b43c8e694f3ba97a16478ce30e795857ec6ae0321d41c33"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def verified_release_version(proof, gui, *, root=REPO):
    # The GUI reports the package version. The release label also identifies the
    # edition and, for subsequent SLACS builds, the revision.
    identify = runpy.run_path(str(REPO / "packaging/macos_bundle_identity.py"))["bundle_identity"]
    expected = identify(root)
    package_version = expected["package_version"]
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", package_version), "Expected a numeric package version")
    for key in ("package_version", "edition", "bundle_name", "bundle_id", "executable"):
        require(proof.get(key) == expected[key], f"Candidate {key} differs from the checked-out source")
    require(proof.get("version") == expected["release_version"], "Candidate release version differs")
    require(gui.get("version") == package_version, "GUI package version differs")
    return expected["release_version"]


def instructions(version, run_id):
    return f"""nd2wsi-viewer {version} · macOS beta

Download macos-arm64-release from the same Actions run:
https://github.com/myunghyunj/nd2wsi-viewer/actions/runs/{run_id}
Extract both artifacts and the kit's inner ZIP in Finder. Double-click Launch.command.
Select nd2wsi-viewer.dmg from macos-arm64-release if the launcher asks.
Keep this Terminal open while using the beta. The viewer opens the example cells
in a fresh Agent window. Use this window's Open dialog for the other fixtures.
Use the exports folder printed in Terminal for saved views and CSV files.

1. Restore a field of view. In the example ND2, center a recognizable group of
cells and zoom in. Name it in Annotations → View bookmarks and click Save view.
Pan away. Click Restore view and choose the saved file. The same group of cells
should return to the center at the saved magnification.

2. Check cross-scene restore. Open Fixtures/two-scenes.ome.tif. In Specimen A,
zoom into a corner ring and save the view. Switch to Specimen B. Restore the
saved view from B. The viewer should return to Specimen A, centered on that ring.

3. Measure the reference images. Inside the broad central rectangle in Specimen
A, draw and check an Astromap ROI, then click Export
measurements CSV. Specimen A means are Green 1000 and Red 2000. Switch to
Specimen B and repeat. The means are 3000 and 6000. For a 64 × 64 pixel ROI,
areas are 1024 µm² and 256 µm² respectively. Open Fixtures/x-only.ome.tif.
It records X spacing only. A central ROI gives means 700 and 1400. The
area_um2 cell should be empty for both channels while area_px is populated.

Choose the printed exports path in a Save dialog with Shift-Command-G.
Each launch has its own folder under Runs/. Close the beta to unmount its DMG.
To remove the trial, copy any exports you wish to keep and delete this kit.
"""


def package(fixtures, artifacts, output):
    proof = read_json(artifacts / "build-info.json")
    gui = read_json(artifacts / "gui-smoke.json")
    version = verified_release_version(proof, gui)
    commit = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    run_id = os.environ["GITHUB_RUN_ID"]
    require(re.fullmatch(r"[0-9a-f]{40}", commit) and re.fullmatch(r"[0-9]+", run_id), "Invalid CI identity")
    require(proof["source_sha"] == commit and proof["run_url"] == (
        f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}"
    ), "Candidate provenance differs from the GUI job")
    require(gui["ok"] and gui["slide"] and gui["bridge"]
            and gui["window_context"]["role"] == "agent" and gui["window_context"]["id"]
            and gui["native_keyboard"]["status"] == "passed", "Missing successful native Agent GUI report")
    dmg = artifacts / "nd2wsi-viewer.dmg"
    record = proof["artifacts"][dmg.name]
    digest = sha256(dmg)
    require(record["sha256"] == digest and record["bytes"] == dmg.stat().st_size
            and (artifacts / (dmg.name + ".sha256")).read_text().split() == [digest, dmg.name],
            "The official DMG differs from its CI manifest")
    source = fixtures / "example_cell.nd2"
    require(sha256(source) == SAMPLE_SHA == proof["smoke_fixture_sha256"], "The disposable fixture differs")
    cache = existing_cache_store(source, read_only=True)
    require(cache is not None and cache.is_file(), "The GUI fixture has no verified single-file viewing cache")
    cache_rel = cache.relative_to(fixtures)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        work = Path(temporary)
        kit = work / f"nd2wsi-beta-{version}"
        data = kit / "Fixtures"
        data.mkdir(parents=True)
        shutil.copy2(source, data / source.name)
        (data / cache_rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cache, data / cache_rel)
        shutil.copyfile(REPO / "TESTDATA_LICENSE.md", data / "TESTDATA_LICENSE.md")
        subprocess.run([os.sys.executable, str(QA / "prepare_beta_fixtures.py"), str(data)], check=True)
        media = [data / source.name, data / cache_rel, data / "two-scenes.ome.tif", data / "x-only.ome.tif"]
        (kit / "fixtures.sha256").write_text(
            "".join(f"{sha256(path)}  {path.relative_to(kit).as_posix()}\n" for path in media),
            encoding="utf-8",
        )
        launch = kit / "Launch.command"
        shutil.copyfile(QA / "launch_mac_beta.command", launch)
        launch.chmod(0o755)
        (kit / "candidate.txt").write_text(f"{version} {commit} {run_id} {digest} {record['bytes']}\n")
        (kit / "README.txt").write_text(instructions(version, run_id), encoding="utf-8")
        staged = work / "beta.zip"
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--norsrc", "--keepParent", str(kit), str(staged)], check=True)
        # Artifact upload does not preserve executable permissions on individual files.
        # Verify the finished Finder archive, including reopening the relocated ND2 cache.
        restored = work / "extract"
        subprocess.run(["/usr/bin/ditto", "-x", "-k", str(staged), str(restored)], check=True)
        extracted = restored / kit.name
        require(existing_cache_store(extracted / "Fixtures" / source.name, read_only=True)
                == extracted / "Fixtures" / cache_rel, "The archived ND2 cache cannot reopen after relocation")
        require(os.access(extracted / "Launch.command", os.X_OK), "Lost the Finder launcher executable bit")
        subprocess.run(["/bin/bash", "-n", str(extracted / "Launch.command")], check=True)
        subprocess.run([str(extracted / "Launch.command"), "--verify-only", str(dmg)], check=True)
        staged.replace(output)
    print(f"{output}  sha256={sha256(output)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path, help="private GUI fixture directory with the existing ND2 cache")
    parser.add_argument("artifacts", type=Path, help="macOS CI artifact directory with DMG, build-info and gui-smoke.json")
    parser.add_argument("output", type=Path, help="destination Finder ZIP")
    args = parser.parse_args()
    package(args.fixtures.resolve(), args.artifacts.resolve(), args.output.resolve())
