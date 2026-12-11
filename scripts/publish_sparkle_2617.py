#!/usr/bin/env python3
"""Publish the existing standard 2.6.17 DMG from the Mac with the original Sparkle key.

Run with python3 on the release Mac. Only updates/appcast.xml on main can change.
Without authenticated GitHub CLI access, the signed XML is saved for manual upload.
No checkout, app installation, key export, or release rebuild is needed.
"""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = "myunghyunj/nd2wsi-viewer"
PATH = "updates/appcast.xml"
ENDPOINT = f"repos/{REPO}/contents/{PATH}"
FEED = f"https://raw.githubusercontent.com/{REPO}/main/{PATH}"
BASE_SHA256 = "ee05e6e9033ecc453bc69556ce185a62e76981ab40db1aabff58687205ec7783"
BASE_BLOB = "0a64529611374ce49a7d617b0dc412770c5d9a44"
DMG = f"https://github.com/{REPO}/releases/download/v2.6.17/nd2wsi-viewer-2.6.17-macos-arm64.dmg"
DMG_SHA256 = "e4c704f5d849f32cf3155fdc8ce83ef239832368dbb23ab7b9b40fe462b2387e"
TOOLS = "https://github.com/sparkle-project/Sparkle/releases/download/2.9.6/Sparkle-2.9.6.tar.xz"
TOOLS_SHA256 = "52bf9e88cdd972fc0c81501377a880e90d47031bd8ca5462488f843e2609e192"
SIGN_BLOCK = b"<!-- sparkle-signatures:"


def download(url, path, expected):
    print("Checking", url, flush=True)
    subprocess.run(
        [
            "/usr/bin/curl",
            "-q",
            "-fsSL",
            "--proto",
            "=https",
            "--retry",
            "2",
            "--max-time",
            "600",
            "-o",
            str(path),
            url,
        ],
        check=True,
    )
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise SystemExit(f"Unexpected or already updated {path.name}. Stopping without publishing.")


def insert_item(previous, signature, size):
    if hashlib.sha256(previous).hexdigest() != BASE_SHA256:
        raise ValueError("The live feed changed. Review it before publishing.")
    if len(base64.b64decode(signature, validate=True)) != 64 or size <= 0:
        raise ValueError("Invalid DMG signature or size")
    body, _, _ = previous.partition(SIGN_BLOCK)
    start = body.index(b"        <item>")
    item = f"""        <item>
            <title>2.6.17</title>
            <pubDate>Fri, 11 Dec 2026 22:15:47 GMT</pubDate>
            <sparkle:version>2.6.17</sparkle:version>
            <sparkle:shortVersionString>2.6.17</sparkle:shortVersionString>
            <sparkle:minimumSystemVersion>14.0</sparkle:minimumSystemVersion>
            <sparkle:hardwareRequirements>arm64</sparkle:hardwareRequirements>
            <description><![CDATA[<h2>Export fixes</h2>
<ul>
<li>Crops at slide edges include only overlapping pixels. Empty and off-slide selections report an error.</li>
<li>OME-Zarr exports preserve dotted sample names such as case.01 and case.02.</li>
<li>OME-TIFF and measurement CSV exports omit local source folders.</li>
</ul>
<p><a href="https://github.com/{REPO}/blob/v2.6.17/docs/release-notes-2.6.17.md">Full release notes</a></p>]]></description>
            <enclosure url="{DMG}" length="{size}" type="application/octet-stream" sparkle:edSignature="{signature}"></enclosure>
        </item>
""".encode()
    updated = body[:start] + item + body[start:]
    ET.fromstring(updated)
    return updated


def sign_feed(work):
    feed = work / "appcast.xml"
    archive = work / "Sparkle.tar.xz"
    dmg = work / "viewer.dmg"
    download(FEED, feed, BASE_SHA256)
    download(TOOLS, archive, TOOLS_SHA256)
    subprocess.run(["/usr/bin/tar", "-xJf", str(archive), "-C", str(work)], check=True)
    account = os.environ.get("SPARKLE_KEY_ACCOUNT", "com.nd2wsi.viewer")
    signer = [str(work / "bin/sign_update"), "--account", account]
    print("Checking the Keychain identity against the signed 2.6.16 feed.", flush=True)
    # A different account or a newly generated key cannot pass this check.
    subprocess.run([*signer, "--verify", str(feed)], check=True)
    download(DMG, dmg, DMG_SHA256)
    signature = subprocess.check_output([*signer, "-p", str(dmg)], text=True).strip()
    subprocess.run([*signer, "--verify", str(dmg), signature], check=True)
    body = insert_item(feed.read_bytes(), signature, dmg.stat().st_size)
    feed.write_bytes(body)
    subprocess.run([*signer, "--disable-signing-warning", str(feed)], check=True)
    subprocess.run([*signer, "--verify", str(feed)], check=True)
    signed = feed.read_bytes()
    if not signed.startswith(body + SIGN_BLOCK):
        raise ValueError("Unexpected change to signed content")
    return signed


def publish(signed):
    gh = shutil.which("gh")
    if not gh:
        return False
    api = [gh, "api", "--hostname", "github.com"]
    data = json.dumps(
        {
            "message": "Publish signed Sparkle feed for the standard macOS 2.6.17 release",
            "branch": "main",
            "sha": BASE_BLOB,
            "content": base64.b64encode(signed).decode(),
        }
    ).encode()
    # GitHub rejects this PUT if anyone has changed the previous feed.
    response = subprocess.run(
        [*api, "--method", "PUT", ENDPOINT, "--input", "-"],
        input=data,
        stdout=subprocess.PIPE,
    )
    if response.returncode:
        return False
    commit = json.loads(response.stdout)["commit"]["sha"]
    print(f"Published https://github.com/{REPO}/commit/{commit}", flush=True)
    live = subprocess.check_output([*api, f"{ENDPOINT}?ref=main"])
    if base64.b64decode(json.loads(live)["content"]) != signed:
        raise ValueError("The published feed differs from the signed copy. Check main.")
    print("Verified the signed 2.6.17 feed on main.")
    return True


def main():
    if sys.platform != "darwin":
        raise SystemExit("Run on the original Mac with its Sparkle signing key.")
    with tempfile.TemporaryDirectory(prefix="nd2wsi-sign-") as folder:
        signed = sign_feed(Path(folder))
    if not publish(signed):
        dest = Path(tempfile.mkdtemp(prefix="nd2wsi-2617-", dir=Path.home())) / "appcast.xml"
        dest.write_bytes(signed)
        raise SystemExit(f"Automatic publication unavailable. Signed public feed saved at {dest}")


if __name__ == "__main__":
    main()
