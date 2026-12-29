#!/usr/bin/env python3
"""Verify the latest standard Mac release and optionally publish its Sparkle update.

Run on the release Mac with Python 3.9+, authenticated gh, and the existing
Sparkle Keychain account. No checkout, key export, or app installation required.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime
from email.utils import format_datetime
from pathlib import Path

REPO = "myunghyunj/nd2wsi-viewer"
GITHUB = f"https://github.com/{REPO}"
FEED_PATH = "updates/appcast.xml"
FEED_URL = f"https://raw.githubusercontent.com/{REPO}/main/{FEED_PATH}"
CONTENTS = f"contents/{FEED_PATH}"
ACCOUNT = "com.nd2wsi.viewer"
PUBLIC_KEY = "RSPZ8oXqjqXqByfHTCoiskGziFs+zAHNJ/fGa3N/hvk="
TOOLS_VERSION = "2.9.6"
TOOLS_URL = f"https://github.com/sparkle-project/Sparkle/releases/download/{TOOLS_VERSION}/Sparkle-{TOOLS_VERSION}.tar.xz"
TOOLS_SHA256 = "52bf9e88cdd972fc0c81501377a880e90d47031bd8ca5462488f843e2609e192"
SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
TRAILER = b"<!-- sparkle-signatures:"
CURL = ["/usr/bin/curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https"]
GH = ["gh", "api", "--hostname", "github.com"]


def api(path, payload=None):
    cmd = [*GH, f"repos/{REPO}/{path}"]
    if payload is None:
        return json.loads(subprocess.check_output(cmd))
    return json.loads(
        subprocess.check_output(
            [*cmd, "--method", "PUT", "--input", "-"], input=json.dumps(payload).encode()
        )
    )


def sha256(source):
    sha = hashlib.sha256()
    for block in iter(lambda: source.read(1024 * 1024), b""):
        sha.update(block)
    return sha.hexdigest()


def check_file(path, digest, size=None):
    if size is not None and path.stat().st_size != size:
        raise ValueError(f"Unexpected size for {path.name}")
    with path.open("rb") as source:
        if sha256(source) != digest:
            raise ValueError(f"SHA-256 mismatch for {path.name}")


def download(url, path, digest, size=None):
    print(f"Checking {path.name}…", flush=True)
    subprocess.run([*CURL, "--retry", "2", "--max-time", "600", "-o", path, url], check=True)
    check_file(path, digest, size)


def version_key(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value):
        raise ValueError("Expected a standard stable version such as 2.6.19")
    return tuple(map(int, value.split(".")))


@dataclass(frozen=True)
class Asset:
    url: str
    size: int
    sha256: str

    def fetch(self, path):
        download(self.url, path, self.sha256, self.size)


@dataclass(frozen=True)
class Release:
    version: str
    source: str
    date: str
    dmg: Asset
    checksum: Asset
    manifest: Asset
    notes: str


def release_notes(text):
    # Only plain text from the Changes bullets goes into the signed HTML.
    changes = re.search(r"^#{2,3} Changes\s*$([\s\S]*?)(?=^#|\Z)", text, re.M)
    if not changes:
        return ""
    bullets = re.findall(r"^[-*] (.+)$", changes[1], re.M)[:5]
    lines = [re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line).strip() for line in bullets]
    return "".join(f"<li>{html.escape(line[:400])}</li>" for line in lines)


def latest(expected=None):
    release = api("releases/latest")
    tag = release["tag_name"]
    version = tag.removeprefix("v")
    version_key(version)
    if (
        tag != f"v{version}"
        or release["draft"] is not False
        or release["prerelease"] is not False
        or not release["published_at"]
    ):
        raise ValueError("Expected a public standard release marked Latest")
    if expected is not None and version != expected.removeprefix("v"):
        raise ValueError(f"Expected {expected}, but GitHub Latest is {tag}")
    ref = api(f"git/ref/tags/{tag}")["object"]
    source = ref["sha"]
    if (
        ref["type"] != "commit"
        or not re.fullmatch("[0-9a-f]{40}", source)
        or release["target_commitish"] not in (source, "main")
    ):
        raise ValueError("Release target and standard release tag disagree")

    def asset(name):
        matches = [a for a in release["assets"] if a["name"] == name]
        url = f"{GITHUB}/releases/download/{tag}/{name}"
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one release asset named {name}")
        entry = matches[0]
        if (
            entry["browser_download_url"] != url
            or entry["state"] != "uploaded"
            or type(entry["size"]) is not int
            or entry["size"] <= 0
            or not re.fullmatch("sha256:[a-f0-9]{64}", entry.get("digest") or "")
        ):
            raise ValueError(f"Invalid or incomplete release asset {name}")
        return Asset(url, entry["size"], entry["digest"][7:])

    filename = f"nd2wsi-viewer-{version}-macos-arm64.dmg"
    published = datetime.fromisoformat(release["published_at"].replace("Z", "+00:00"))
    return Release(
        version,
        source,
        format_datetime(published, usegmt=True),
        asset(filename),
        asset(filename + ".sha256"),
        asset("macos-build-info.json"),
        release_notes(release.get("body") or ""),
    )


def verify_ci(work, release, manifest):
    """Bind the public manifest to GitHub Actions independently of the release uploads."""
    info = json.loads(manifest)
    policy = info["packaged_update_policy"]
    if (
        info["edition"] != "official"
        or info["bundle_id"] != ACCOUNT
        or info["bundle_name"] != "nd2wsi-viewer"
        or info["executable"] != "nd2wsi-viewer"
        or info["architecture"] != "arm64"
        or info["source_sha"] != release.source
        or info["version"] != release.version
        or info["package_version"] != release.version
        or info["updates_disabled"] is not False
        or info["packaged_headless_smoke"] != "passed"
        or policy["ok"] is not True
        or policy["updates_disabled"] is not False
        or policy["package_version"] != release.version
        or info["sparkle_version"] != TOOLS_VERSION
        or info["sparkle_archive_sha256"] != TOOLS_SHA256
    ):
        raise ValueError("Expected the verified standard Apple silicon build with updates enabled")
    artifact = info["artifacts"]["nd2wsi-viewer.dmg"]
    if artifact["sha256"] != release.dmg.sha256 or artifact["bytes"] != release.dmg.size:
        raise ValueError("Release DMG differs from the macOS build manifest")

    run = re.fullmatch(re.escape(GITHUB) + r"/actions/runs/([0-9]+)", info["run_url"])
    attempt = info["run_attempt"]
    if not run or not re.fullmatch("[1-9][0-9]*", attempt):
        raise ValueError("Invalid GitHub Actions run or attempt")
    endpoint = f"actions/runs/{run[1]}"
    attempt_path = f"{endpoint}/attempts/{attempt}"
    build = api(attempt_path)
    workflow = build["path"], build["event"]
    required_jobs = {
        (f".github/workflows/verify-{release.version}.yml", "push"): {
            "mac / build",
            "mac / native-gui",
        },
        (".github/workflows/macos-release.yml", "workflow_dispatch"): {"build", "native-gui"},
    }
    if (
        build["head_sha"] != release.source
        or build["head_branch"] != "main"
        or build["head_repository"]["full_name"] != REPO
        or build["conclusion"] != "success"
        or workflow not in required_jobs
    ):
        raise ValueError(
            "Expected a successful macOS release workflow on main at the tagged commit"
        )
    jobs = api(f"{attempt_path}/jobs?per_page=100")["jobs"]
    passed = {j["name"] for j in jobs if j["conclusion"] == "success"}
    if not required_jobs[workflow] <= passed:
        raise ValueError("The macOS build and native GUI checks must both have passed")
    artifacts = api(f"{endpoint}/artifacts?name=macos-arm64-release")["artifacts"]
    matches = [a for a in artifacts if a["name"] == "macos-arm64-release" and a["expired"] is False]
    if len(matches) != 1:
        raise ValueError("Expected one unexpired macos-arm64-release artifact (30-day retention)")
    archive = work / "ci.zip"
    item = matches[0]
    print("Comparing the release with the tested GitHub Actions artifact…", flush=True)
    with archive.open("wb") as output:
        subprocess.run(
            [*GH, f"repos/{REPO}/actions/artifacts/{int(item['id'])}/zip"],
            check=True,
            stdout=output,
        )
    check_file(archive, item["digest"].removeprefix("sha256:"), item["size_in_bytes"])
    with zipfile.ZipFile(archive) as bundle:
        if (
            bundle.getinfo("build-info.json").file_size != len(manifest)
            or bundle.read("build-info.json") != manifest
        ):
            raise ValueError("Published manifest differs from the tested CI artifact")
        dmg = bundle.getinfo("nd2wsi-viewer.dmg")
        with bundle.open(dmg) as source:
            if dmg.file_size != release.dmg.size or sha256(source) != release.dmg.sha256:
                raise ValueError("Release DMG differs from the tested CI artifact")


def checked_dmg(work, release, *, new):
    if new:
        manifest = work / "macos-build-info.json"
        release.manifest.fetch(manifest)
        verify_ci(work, release, manifest.read_bytes())
    dmg = work / release.dmg.url.rsplit("/", 1)[-1]
    checksum = work / (dmg.name + ".sha256")
    release.checksum.fetch(checksum)
    if checksum.read_text("ascii").split() != [release.dmg.sha256, dmg.name]:
        raise ValueError("Invalid published DMG checksum or filename")
    release.dmg.fetch(dmg)
    return dmg


def keychain_output(command):
    try:
        return subprocess.check_output(command, text=True).strip()
    except subprocess.CalledProcessError as error:
        raise ValueError(
            "Sparkle could not use the existing key. Unlock your login Keychain, allow access "
            "and check SPARKLE_KEY_ACCOUNT. Keep the original key."
        ) from error


def keychain_signer(work):
    archive = work / "Sparkle.tar.xz"
    download(TOOLS_URL, archive, TOOLS_SHA256)
    subprocess.run(["/usr/bin/tar", "-xJf", archive, "-C", work], check=True)
    account = os.environ.get("SPARKLE_KEY_ACCOUNT", ACCOUNT)
    # Sparkle's -p is lookup-only. Never generate, replace or export a private key.
    lookup = [work / "bin/generate_keys", "--account", account, "-p"]
    if keychain_output(lookup) != PUBLIC_KEY:
        raise ValueError("Keychain public key differs from the key built into the viewer")
    return [work / "bin/sign_update", "--account", account]


def read_main():
    result = api(f"{CONTENTS}?ref=main")
    if result["encoding"] != "base64" or not re.fullmatch("[0-9a-f]{40}", result["sha"]):
        raise ValueError("Invalid GitHub response for the main appcast")
    return result["sha"], base64.b64decode(result["content"])


def feed_body(data):
    body, _, suffix = data.partition(TRAILER)
    trailer = re.fullmatch(
        rb"\nedSignature: ([A-Za-z0-9+/]{86}==)\nlength: ([0-9]+)\n-->\n?", suffix
    )
    if not trailer or int(trailer[2]) != len(body):
        raise ValueError("Missing or malformed Sparkle signature or incorrect appcast length")
    return body


def current_item(body):
    items = ET.fromstring(body).findall("channel/item")
    versions = [version_key(item.findtext(SPARKLE + "version", "")) for item in items]
    if not versions or versions != sorted(set(versions), reverse=True):
        raise ValueError("Expected distinct appcast versions in newest-first order")
    return items[0]


def insert_item(body, release, signature):
    if len(base64.b64decode(signature, validate=True)) != 64:
        raise ValueError("Invalid DMG signature")
    version = release.version
    notes = f"<ul>{release.notes}</ul>" if release.notes else ""
    item = f"""        <item>
            <title>{version}</title>
            <pubDate>{release.date}</pubDate>
            <sparkle:version>{version}</sparkle:version>
            <sparkle:shortVersionString>{version}</sparkle:shortVersionString>
            <sparkle:minimumSystemVersion>14.0</sparkle:minimumSystemVersion>
            <sparkle:hardwareRequirements>arm64</sparkle:hardwareRequirements>
            <description><![CDATA[<h2>nd2wsi-viewer {version}</h2>{notes}
<p><a href="{GITHUB}/releases/tag/v{version}">Full release notes</a></p>]]></description>
            <enclosure url="{release.dmg.url}" length="{release.dmg.size}" type="application/octet-stream" sparkle:edSignature="{signature}"></enclosure>
        </item>
""".encode()
    start = body.index(b"        <item>")
    updated = body[:start] + item + body[start:]
    if current_item(updated).findtext(SPARKLE + "version") != version:
        raise ValueError("Could not prepend the release to the signed feed")
    return updated


def publish(release, blob, signed):
    if latest(release.version) != release:
        raise ValueError("The release changed during verification. Review it before retrying.")
    # Contents API compare-and-swap. Do not retry a write against a changed feed.
    print("Updating main. If interrupted, rerun without --publish to check the result.", flush=True)
    result = api(
        CONTENTS,
        {
            "branch": "main",
            "message": f"Publish signed Sparkle feed for the standard macOS {release.version} release",
            "sha": blob,
            "content": base64.b64encode(signed).decode("ascii"),
        },
    )
    print(f"Published {GITHUB}/commit/{result['commit']['sha']}", flush=True)
    if read_main()[1] != signed:
        raise ValueError(
            "GitHub accepted the commit but main differs from the signed file. Check main."
        )
    print("Confirmed signed appcast on main.", flush=True)


def check_public(signed, wait):
    # Poll the URL Sparkle actually uses. A timestamp can still return a cached copy.
    for attempt in range(12 if wait else 1):
        if attempt:
            time.sleep(30)
        result = subprocess.run([*CURL, "--max-time", "15", FEED_URL], stdout=subprocess.PIPE)
        if result.returncode == 0 and result.stdout == signed:
            print("Public Sparkle feed matches the signed copy.")
            return True
        if attempt == 0 and wait:
            print("GitHub is current. Waiting for the public feed to refresh…", flush=True)
    print("Signed feed confirmed on main. Public copy still unconfirmed. Rerun without --publish.")
    return False


def run(work, expected, do_publish):
    release = latest(expected)
    print(f"Standard macOS {release.version} at {release.source}", flush=True)
    blob, previous = read_main()
    feed = work / "appcast.xml"
    feed.write_bytes(previous)
    signer = keychain_signer(work)
    subprocess.run([*signer, "--verify", feed], check=True)
    body = feed_body(previous)
    item = current_item(body)
    current = item.findtext(SPARKLE + "version")
    if version_key(current) > version_key(release.version):
        raise ValueError(f"Refusing to downgrade the feed from {current}")
    if current == release.version:
        enclosure = item.find("enclosure")
        if (
            enclosure is None
            or enclosure.get("url") != release.dmg.url
            or enclosure.get("length") != str(release.dmg.size)
        ):
            raise ValueError("Published feed and same-version DMG disagree. Review the release.")
        dmg = checked_dmg(work, release, new=False)
        subprocess.run(
            [*signer, "--verify", dmg, enclosure.attrib[SPARKLE + "edSignature"]], check=True
        )
        print(f"{current} already published. Verified feed and DMG. No changes made.")
        return check_public(previous, wait=False)

    dmg = checked_dmg(work, release, new=True)
    if not do_publish:
        print(
            f"Checks passed. Run again with --version {release.version} --publish to sign this release."
        )
        return True
    signature = keychain_output([*signer, "-p", dmg])
    subprocess.run([*signer, "--verify", dmg, signature], check=True)
    updated = insert_item(body, release, signature)
    feed.write_bytes(updated)
    subprocess.run([*signer, "--disable-signing-warning", feed], check=True)
    subprocess.run([*signer, "--verify", feed], check=True)
    signed = feed.read_bytes()
    if feed_body(signed) != updated:
        raise ValueError("Signed content changed unexpectedly")
    publish(release, blob, signed)
    return check_public(signed, wait=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--version", help="require GitHub Latest to match this exact version")
    parser.add_argument(
        "--publish",
        action="store_true",
        help="sign the verified DMG and commit the signed appcast on main",
    )
    args = parser.parse_args()
    if sys.version_info < (3, 9):  # noqa: UP036 - standalone on the release Mac
        parser.error("Python 3.9 or later is required")
    if sys.platform != "darwin":
        parser.error("Run on the Mac with the existing Sparkle Keychain key")
    if not shutil.which("gh"):
        parser.error("Install GitHub CLI and sign in with gh auth login")
    try:
        with tempfile.TemporaryDirectory(prefix="nd2wsi-sparkle-") as folder:
            return 0 if run(Path(folder), args.version, args.publish) else 2
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ET.ParseError,
        zipfile.BadZipFile,
        subprocess.CalledProcessError,
    ) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
