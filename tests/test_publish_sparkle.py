"""Exercise the release Mac command without a live Keychain, gh session or network."""

import base64
import hashlib
import json
import subprocess
import zipfile
from dataclasses import replace
from unittest.mock import Mock

import pytest

from scripts import publish_sparkle as publisher

SOURCE = "a" * 40
BLOB = "b" * 40
SIGNATURE = base64.b64encode(bytes(range(64))).decode()
VERSION = "2.7.0"
DMG = f"nd2wsi-viewer-{VERSION}-macos-arm64.dmg"
URL = f"{publisher.GITHUB}/releases/download/v{VERSION}/"
DATA = b"synthetic dmg"
HASH = hashlib.sha256(DATA).hexdigest()


def signed(body):
    return (
        body
        + f"""<!-- sparkle-signatures:
edSignature: {SIGNATURE}
length: {len(body)}
-->
""".encode()
    )


def feed(version="2.6.19"):
    return signed(
        f"""<rss xmlns:sparkle="{publisher.SPARKLE[1:-1]}">
    <channel>
        <item>
            <sparkle:version>{version}</sparkle:version>
            <enclosure url="{URL}{DMG}" length="{len(DATA)}" sparkle:edSignature="{SIGNATURE}"/>
        </item>
    </channel>
</rss>""".encode()
    )


def asset(name, data):
    return {
        "name": name,
        "state": "uploaded",
        "size": len(data),
        "browser_download_url": URL + name,
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }


@pytest.fixture
def metadata():
    return {
        "tag_name": f"v{VERSION}",
        "published_at": "2026-12-29T14:14:44Z",
        "draft": False,
        "prerelease": False,
        "target_commitish": SOURCE,
        "body": "### Changes\r\n\r\n- [Fixed](https://example.org/) <script> & ]]>\r\n## Installation\r\n- omit",
        "assets": [
            asset(DMG, DATA),
            asset(DMG + ".sha256", b"checksum"),
            asset("macos-build-info.json", b"info"),
        ],
    }


@pytest.fixture
def release(metadata, monkeypatch):
    def get(path):
        if path == "releases/latest":
            return metadata
        assert path == f"git/ref/tags/v{VERSION}"
        return {"object": {"type": "commit", "sha": SOURCE}}

    monkeypatch.setattr(publisher, "api", get)
    return publisher.latest()


@pytest.mark.parametrize(
    "patch",
    [
        {"draft": True},
        {"prerelease": True},
        {"tag_name": "v2.7.0_SLACS-module"},
        {"tag_name": "v2.7.0rc1"},
        {"tag_name": "v2.7.00"},
        {"target_commitish": "0" * 40},
        {"published_at": None},
        {"assets": []},
    ],
)
def test_rejects_wrong_release(release, metadata, patch):
    metadata.update(patch)
    with pytest.raises(ValueError):
        publisher.latest()


def test_release_guard_and_asset_substitution(release, metadata):
    assert release.version == VERSION
    assert release.date == "Tue, 29 Dec 2026 14:14:44 GMT"
    assert release.notes == "<li>Fixed &lt;script&gt; &amp; ]]&gt;</li>"
    with pytest.raises(ValueError, match="Latest"):
        publisher.latest("2.6.19")
    dmg = metadata["assets"][0]
    for patch in (
        {"state": "pending"},
        {"size": 0},
        {"digest": None},
        {"browser_download_url": "https://example.com/file"},
    ):
        metadata["assets"][0] = {**dmg, **patch}
        with pytest.raises(ValueError):
            publisher.latest()
    metadata["assets"][0] = dmg
    metadata["assets"].append(dmg)
    with pytest.raises(ValueError, match="exactly one"):
        publisher.latest()


def test_insert_preserves_history_and_rejects_invalid_data(release):
    body = publisher.feed_body(feed())
    updated = publisher.insert_item(body, release, SIGNATURE)
    first = publisher.current_item(updated)
    assert first.findtext(publisher.SPARKLE + "version") == VERSION
    assert first.find("enclosure").get("url") == URL + DMG
    assert first.find("enclosure").get(publisher.SPARKLE + "edSignature") == SIGNATURE
    assert updated.endswith(body[body.index(b"        <item>") :])
    for bad in (
        feed() + b"extra",
        feed() + feed(),
        feed().replace(b"length: ", b"length: 9"),
        body,
    ):
        with pytest.raises(ValueError):
            publisher.feed_body(bad)
    with pytest.raises(ValueError):
        publisher.insert_item(body, release, "ABC=")
    with pytest.raises(ValueError):
        publisher.insert_item(updated, release, SIGNATURE)


def test_download_integrity_and_key_pin(tmp_path, monkeypatch):
    path = tmp_path / "Sparkle.tar.xz"
    path.write_bytes(DATA)
    monkeypatch.setattr(subprocess, "run", Mock())
    monkeypatch.setattr(subprocess, "check_output", Mock(return_value="wrong"))
    with pytest.raises(ValueError, match="SHA-256"):
        publisher.keychain_signer(tmp_path)
    subprocess.check_output.assert_not_called()
    with pytest.raises(ValueError, match="size"):
        publisher.check_file(path, HASH, len(DATA) + 1)
    monkeypatch.setattr(publisher, "TOOLS_SHA256", HASH)
    monkeypatch.setenv("SPARKLE_KEY_ACCOUNT", "existing")
    with pytest.raises(ValueError, match="public key"):
        publisher.keychain_signer(tmp_path)
    subprocess.check_output.assert_called_once_with(
        [tmp_path / "bin/generate_keys", "--account", "existing", "-p"], text=True
    )
    subprocess.check_output.side_effect = subprocess.CalledProcessError(1, ["generate_keys"])
    with pytest.raises(ValueError, match="Unlock your login Keychain"):
        publisher.keychain_signer(tmp_path)


def test_build_provenance(tmp_path, release, monkeypatch):
    info = {
        "edition": "official",
        "bundle_id": publisher.ACCOUNT,
        "bundle_name": "nd2wsi-viewer",
        "executable": "nd2wsi-viewer",
        "architecture": "arm64",
        "version": VERSION,
        "package_version": VERSION,
        "source_sha": SOURCE,
        "updates_disabled": False,
        "packaged_headless_smoke": "passed",
        "packaged_update_policy": {
            "ok": True,
            "updates_disabled": False,
            "package_version": VERSION,
        },
        "sparkle_version": publisher.TOOLS_VERSION,
        "sparkle_archive_sha256": publisher.TOOLS_SHA256,
        "artifacts": {"nd2wsi-viewer.dmg": {"sha256": HASH, "bytes": len(DATA)}},
        "run_url": publisher.GITHUB + "/actions/runs/42",
        "run_attempt": "1",
    }
    manifest = json.dumps(info).encode()
    archive = tmp_path / "build.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("build-info.json", manifest)
        bundle.writestr("nd2wsi-viewer.dmg", DATA)
    data = archive.read_bytes()
    artifact = {
        "id": 321,
        "name": "macos-arm64-release",
        "expired": False,
        "size_in_bytes": len(data),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }
    run = {
        "head_branch": "main",
        "head_repository": {"full_name": publisher.REPO},
        "head_sha": SOURCE,
        "path": f".github/workflows/verify-{VERSION}.yml",
        "event": "push",
        "conclusion": "success",
    }
    jobs = [{"name": "mac / " + name, "conclusion": "success"} for name in ("build", "native-gui")]
    responses = {
        "actions/runs/42/attempts/1": run,
        "actions/runs/42/attempts/1/jobs?per_page=100": {"jobs": jobs},
        "actions/runs/42/artifacts?name=macos-arm64-release": {"artifacts": [artifact]},
    }
    monkeypatch.setattr(publisher, "api", responses.__getitem__)

    def get_archive(command, check, stdout):
        assert check and command[-1].endswith("/actions/artifacts/321/zip")
        stdout.write(data)

    monkeypatch.setattr(subprocess, "run", get_archive)
    publisher.verify_ci(tmp_path, release, manifest)
    for patch in (
        {"edition": "SLACS-module"},
        {"updates_disabled": True},
        {"source_sha": "9" * 40},
        {"architecture": "x86_64"},
        {"run_url": "https://example.org/42"},
        {"artifacts": {"nd2wsi-viewer.dmg": {"sha256": "0" * 64}}},
    ):
        with pytest.raises(ValueError):
            publisher.verify_ci(tmp_path, release, json.dumps({**info, **patch}).encode())
    with pytest.raises(ValueError, match="differs from the tested"):
        publisher.verify_ci(tmp_path, release, manifest + b" ")
    for target, key, value in [
        (artifact, "expired", True),
        (artifact, "digest", "sha256:" + "1" * 64),
        (run, "head_sha", "3" * 40),
        (run, "conclusion", "failure"),
        (jobs[1], "conclusion", "skipped"),
        (jobs[1], "name", "other / native-gui"),
    ]:
        with monkeypatch.context() as m:
            m.setitem(target, key, value)
            with pytest.raises(ValueError):
                publisher.verify_ci(tmp_path, release, manifest)
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("build-info.json", manifest)
        bundle.writestr("nd2wsi-viewer.dmg", DATA[::-1])
    data = archive.read_bytes()
    artifact["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    with pytest.raises(ValueError, match="DMG differs from the tested"):
        publisher.verify_ci(tmp_path, release, manifest)


@pytest.fixture
def mac(tmp_path, release, monkeypatch):
    """Record calls at the boundaries where there could be a real signature or commit."""
    fake = Mock()
    fake.latest.return_value = release
    fake.read_main.return_value = (BLOB, feed())
    fake.checked_dmg.return_value = tmp_path / DMG
    fake.keychain_signer.return_value = ["sign_update", "--account", publisher.ACCOUNT]
    fake.check_public.return_value = True
    for attr in ("latest", "read_main", "keychain_signer", "checked_dmg", "api", "check_public"):
        monkeypatch.setattr(publisher, attr, getattr(fake, attr))

    def sign(command, check):
        assert check
        if "--disable-signing-warning" in command:
            xml = command[-1]
            xml.write_bytes(signed(xml.read_bytes()))
        else:
            assert "--verify" in command

    fake.run.side_effect = sign
    fake.sign.return_value = SIGNATURE
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(subprocess, "check_output", fake.sign)
    return fake


def test_publish_and_readback(tmp_path, mac, release):
    previous = publisher.feed_body(feed())
    payload = signed(publisher.insert_item(previous, release, SIGNATURE))
    mac.api.return_value = {"commit": {"sha": "c" * 40}}
    mac.read_main.side_effect = [(BLOB, feed()), ("d" * 40, payload)]
    assert publisher.run(tmp_path, None, True)
    mac.sign.assert_called_once_with(
        [*mac.keychain_signer.return_value, "-p", tmp_path / DMG], text=True
    )
    xml = tmp_path / "appcast.xml"
    assert [c.args[0][3:] for c in mac.run.call_args_list] == [
        ["--verify", xml],
        ["--verify", tmp_path / DMG, SIGNATURE],
        ["--disable-signing-warning", xml],
        ["--verify", xml],
    ]
    assert mac.api.call_count == 1
    path, put = mac.api.call_args.args
    assert path == "contents/updates/appcast.xml"
    assert put["sha"] == BLOB and put["branch"] == "main"
    assert base64.b64decode(put["content"]) == payload
    mac.check_public.assert_called_once_with(payload, wait=True)


def test_check_and_repeat_do_not_sign_or_publish(tmp_path, mac):
    assert publisher.run(tmp_path, None, False)
    mac.checked_dmg.assert_called_once_with(tmp_path, mac.latest.return_value, new=True)
    mac.read_main.return_value = (BLOB, feed(VERSION))
    assert publisher.run(tmp_path, None, True)
    mac.checked_dmg.assert_called_with(tmp_path, mac.latest.return_value, new=False)
    assert mac.run.call_args.args[0][3:] == ["--verify", tmp_path / DMG, SIGNATURE]
    mac.sign.assert_not_called()
    mac.api.assert_not_called()


def test_stops_before_signing_on_invalid_feed_or_downgrade(tmp_path, mac):
    for bad in (feed("2.10.0"), feed(VERSION).replace(b"macos", b"other"), feed()[:-6]):
        mac.read_main.return_value = (BLOB, bad)
        with pytest.raises(ValueError):
            publisher.run(tmp_path, None, True)
    mac.run.side_effect = subprocess.CalledProcessError(1, ["sign_update"])
    with pytest.raises(subprocess.CalledProcessError):
        publisher.run(tmp_path, None, True)
    mac.sign.assert_not_called()
    mac.api.assert_not_called()


def test_no_write_on_changed_release_or_failed_signature(tmp_path, mac, release):
    mac.latest.side_effect = [release, replace(release, source="e" * 40)]
    with pytest.raises(ValueError, match="release changed"):
        publisher.run(tmp_path, None, True)
    mac.latest.side_effect = None
    mac.run.side_effect = [None, None, None, subprocess.CalledProcessError(1, ["sign_update"])]
    with pytest.raises(subprocess.CalledProcessError):
        publisher.run(tmp_path, None, True)
    mac.api.assert_not_called()


def test_conflict_and_inconsistent_readback_never_retry_write(tmp_path, mac):
    mac.api.side_effect = subprocess.CalledProcessError(1, ["gh"])
    with pytest.raises(subprocess.CalledProcessError):
        publisher.run(tmp_path, None, True)
    assert mac.api.call_count == 1
    mac.api.side_effect = None
    mac.api.return_value = {"commit": {"sha": "d" * 40}}
    with pytest.raises(ValueError, match="main differs"):
        publisher.run(tmp_path, None, True)
    assert mac.api.call_count == 2
    mac.check_public.assert_not_called()


def test_cached_public_feed(monkeypatch):
    old = subprocess.CompletedProcess([], 0, b"old")
    new = subprocess.CompletedProcess([], 0, b"new")
    command = Mock(side_effect=[old, old, new])
    monkeypatch.setattr(subprocess, "run", command)
    sleep = Mock()
    monkeypatch.setattr(publisher.time, "sleep", sleep)
    assert not publisher.check_public(b"new", wait=False)
    assert publisher.check_public(b"new", wait=True)
    sleep.assert_called_once_with(30)
    assert all(c.args[0][-1] == publisher.FEED_URL for c in command.call_args_list)
