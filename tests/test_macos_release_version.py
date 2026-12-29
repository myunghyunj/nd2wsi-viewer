"""Exercise the actual plist writers without building or installing an app."""

import plistlib
import runpy
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def write_release_plist(tmp_path, builder, version, *, slacs_revision=None):
    text = (ROOT / "packaging" / builder).read_text()
    if builder == "build_mac_app.sh":
        script = text.split("<< 'PLISTEOF'\n", 1)[1].split("\nPLISTEOF", 1)[0]
    else:
        script = text.split("<<'PY'\n", 1)[1].split("\nPY", 1)[0]
        # The Metal builder reads installed metadata; isolate that input from
        # whichever package happens to be installed in the test environment.
        script = ("import importlib.metadata\n"
                  f"importlib.metadata.version = lambda name: {version!r}\n" + script)
    target = tmp_path / "Info.plist"
    original = plistlib.dumps({"CFBundleIdentifier": "com.nd2wsi.viewer"})
    target.write_bytes(original)
    project = tmp_path / "pyproject.toml"
    project.write_text(f'[project]\nversion = "{version}"\n')
    if slacs_revision is not None:
        edition = tmp_path / "nd2wsi/edition.py"
        edition.parent.mkdir()
        # main intentionally has no lab module. Exercise the same metadata contract
        # on both branches without depending on the current lab revision.
        edition.write_text(
            'NAME = "SLACS-module"\n'
            'UPDATES_OFF = True\n'
            f'REVISION = {slacs_revision}\n'
            'def release_version(version):\n'
            '    return f"{version}_{NAME}" + ("" if REVISION == 1 else f".{REVISION}")\n',
            encoding="utf-8",
        )
    completed = subprocess.run([sys.executable, "-", str(target), str(project),
                                str(ROOT / "packaging/macos_bundle_identity.py")],
                               input=script, text=True, capture_output=True, timeout=30)
    return completed, target, original


@pytest.mark.parametrize("builder", ["build_mac_app.sh", "build_metal_rc.sh"])
@pytest.mark.parametrize("version,bundle_version", [
    ("2.5.0", "2.5.0"), ("2.5.0b1", "2.5.0b1"),
    ("2.5.0b255", "2.5.0b255"), ("2.5.0rc2", "2.5.0fc2"),
])
def test_mac_release_versions_preserve_package_and_stage(tmp_path, builder, version, bundle_version):
    completed, target, _ = write_release_plist(tmp_path, builder, version)
    assert completed.returncode == 0, completed.stderr
    info = plistlib.loads(target.read_bytes())
    assert info["CFBundleShortVersionString"] == "2.5.0"
    assert info["CFBundleVersion"] == bundle_version
    assert info["ND2WSIPackageVersion"] == version
    assert info["CFBundleIdentifier"] == "com.nd2wsi.viewer"
    assert info["ND2WSIDevelopmentOnly"] is False


def test_mac_app_declares_macos_14_minimum(tmp_path):
    completed, target, _ = write_release_plist(tmp_path, "build_mac_app.sh", "2.5.7")
    assert completed.returncode == 0, completed.stderr
    info = plistlib.loads(target.read_bytes())
    assert info["LSMinimumSystemVersion"] == "14.0"


@pytest.mark.parametrize("builder", ["build_mac_app.sh", "build_metal_rc.sh"])
@pytest.mark.parametrize("version", ["2.5.0b0", "2.5.0b256", "2.5.0b"])
def test_invalid_prerelease_version_leaves_plist_unchanged(tmp_path, builder, version):
    completed, target, original = write_release_plist(tmp_path, builder, version)
    assert completed.returncode != 0
    assert target.read_bytes() == original


def test_project_and_locked_package_version_match():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = next(item for item in packages if item["name"] == project["name"])
    assert project["version"] == locked["version"]


@pytest.mark.parametrize("revision,suffix", [(1, ""), (2, ".2")])
def test_slacs_mac_bundle_has_a_distinct_install_identity_and_disabled_update_policy(tmp_path, revision, suffix):
    completed, target, _ = write_release_plist(tmp_path, "build_mac_app.sh", "2.6.4", slacs_revision=revision)
    assert completed.returncode == 0, completed.stderr
    info = plistlib.loads(target.read_bytes())
    assert info["CFBundleIdentifier"] == "com.nd2wsi.viewer.slacs"
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "nd2wsi-viewer SLACS"
    assert info["ND2WSIPackageVersion"] == info["CFBundleVersion"] == "2.6.4"
    assert info["ND2WSIReleaseVersion"] == f"2.6.4_SLACS-module{suffix}"
    assert info["ND2WSIEdition"] == "SLACS-module" and info["ND2WSIUpdatesOff"] is True
    assert info["ND2WSIDevelopmentOnly"] is False
    # The shell uses this exact name for the .app and executable, so the lab
    # DMG installs beside the public app instead of replacing its bundle.
    name = subprocess.check_output([sys.executable, str(ROOT / "packaging/macos_bundle_identity.py"),
                                    "--root", str(tmp_path), "--field", "bundle_name"], text=True).strip()
    assert name == info["CFBundleName"]


def test_official_mac_bundle_retains_its_existing_identity_and_update_policy(tmp_path):
    completed, target, _ = write_release_plist(tmp_path, "build_mac_app.sh", "2.6.4")
    assert completed.returncode == 0, completed.stderr
    info = plistlib.loads(target.read_bytes())
    assert info["CFBundleIdentifier"] == "com.nd2wsi.viewer"
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "nd2wsi-viewer"
    assert info["ND2WSIReleaseVersion"] == "2.6.4"
    assert info["ND2WSIEdition"] == "official" and info["ND2WSIUpdatesOff"] is False


def test_invalid_slacs_revision_leaves_bundle_metadata_unchanged(tmp_path):
    completed, target, original = write_release_plist(tmp_path, "build_mac_app.sh", "2.6.4", slacs_revision=0)
    assert completed.returncode != 0 and "revision must be a positive integer" in completed.stderr
    assert target.read_bytes() == original


@pytest.mark.parametrize("revision,release", [
    (None, "2.6.4"), (1, "2.6.4_SLACS-module"), (2, "2.6.4_SLACS-module.2"),
])
def test_mac_beta_matches_the_release_to_the_bundle_and_the_gui_to_the_package(
    tmp_path, revision, release
):
    verified_release_version = runpy.run_path(str(ROOT / "qa/package_mac_beta.py"))["verified_release_version"]
    completed, target, _ = write_release_plist(
        tmp_path, "build_mac_app.sh", "2.6.4", slacs_revision=revision
    )
    assert completed.returncode == 0, completed.stderr
    info = plistlib.loads(target.read_bytes())
    proof = {
        "version": info["ND2WSIReleaseVersion"],
        "package_version": info["ND2WSIPackageVersion"],
        "edition": info["ND2WSIEdition"],
        "bundle_name": info["CFBundleName"],
        "bundle_id": info["CFBundleIdentifier"],
        # PyInstaller sets CFBundleExecutable from the app name before the plist writer runs.
        "executable": info["CFBundleName"],
    }
    gui = {"version": "2.6.4"}
    assert verified_release_version(proof, gui, root=tmp_path) == release
    with pytest.raises(ValueError, match="GUI package version"):
        verified_release_version(proof, {"version": "2.6.3"}, root=tmp_path)
    for key, wrong in (
        ("version", "2.6.4_SLACS-module.3"),
        ("package_version", "2.6.3"),
        ("edition", "official" if revision else "SLACS-module"),
        ("bundle_id", "com.nd2wsi.viewer" if revision else "com.nd2wsi.viewer.slacs"),
        ("bundle_name", "wrong-app"),
        ("executable", "wrong-app"),
    ):
        with pytest.raises(ValueError, match="Candidate"):
            verified_release_version({**proof, key: wrong}, gui, root=tmp_path)


def run_beta_launcher(tmp_path, manifest):
    launcher = tmp_path / "Launch.command"
    launcher.write_bytes((ROOT / "qa/launch_mac_beta.command").read_bytes())
    (tmp_path / "candidate.txt").write_bytes(manifest.encode("ascii"))
    return subprocess.run(
        ["/bin/bash", str(launcher), "--verify-only"],
        capture_output=True, text=True, timeout=10,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Finder launcher needs Bash")
@pytest.mark.parametrize("version", [
    "2.6.18", "2.6.18_SLACS-module", "2.6.18_SLACS-module.2", "2.6.18_SLACS-module.10",
])
def test_beta_launcher_accepts_canonical_manifest_before_checking_media(tmp_path, version):
    # A deliberately wrong digest exercises the real parser without mounting a DMG.
    fixtures = tmp_path / "Fixtures"
    fixtures.mkdir()
    for name in ("example_cell.nd2", "two-scenes.ome.tif", "x-only.ome.tif"):
        (fixtures / name).touch()
    (tmp_path / "fixtures.sha256").write_bytes(b"unused\n")
    (tmp_path / "nd2wsi-viewer.dmg").write_bytes(b"test")
    result = run_beta_launcher(tmp_path, f"{version} {'a' * 40} 123 {'b' * 64} 4\n")
    assert result.returncode == 1
    assert "Disk image digest differs" in result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Finder launcher needs Bash")
@pytest.mark.parametrize("field,bad", [
    (0, "2..18"), (0, "2.6.18_other"), (0, "2.6.18_SLACS-module.0"),
    (0, "2.6.18_SLACS-module.1"), (0, "2.6.18_SLACS-module.02"),
    (1, "a" * 39), (2, "abc"), (3, "g" * 64), (4, "0"), (4, "1 extra"), (4, "1\nextra"),
])
def test_beta_launcher_rejects_invalid_manifest_before_checking_media(tmp_path, field, bad):
    parts = ["2.6.18", "a" * 40, "123", "b" * 64, "1"]
    parts[field] = bad
    result = run_beta_launcher(tmp_path, " ".join(parts) + "\n")
    assert result.returncode == 1
    assert "Invalid candidate manifest" in result.stderr
