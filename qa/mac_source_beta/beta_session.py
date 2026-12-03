"""Launch the source beta from an isolated sample, cache and session directory."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote, urlsplit
from urllib.request import ProxyHandler, build_opener

KIT = Path(__file__).resolve().parent
SAMPLE_SHA = "51d603317947b04c3b43c8e694f3ba97a16478ce30e795857ec6ae0321d41c33"


def prepare(work):
    from nd2wsi import __version__
    from nd2wsi.convert import ensure_cache, existing_cache_store

    root = work / "Fixtures"
    root.mkdir()
    for name in ("example_cell.nd2", "two-scenes.ome.tif", "x-only.ome.tif"):
        shutil.copy2(KIT / "Fixtures" / name, root / name)
    example = root / "example_cell.nd2"
    with example.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SAMPLE_SHA:
            raise SystemExit("The supplied ND2 differs from the published test acquisition.")
    if __version__ != "2.6.13":
        raise SystemExit(f"Unexpected viewer version {__version__}")
    subprocess.run([sys.executable, "-m", "qa.prepare_beta_fixtures", str(root)],
                   cwd=KIT / "source", check=True)
    path = ensure_cache(example)
    if not path.is_relative_to(root) or existing_cache_store(example, read_only=True) != path:
        raise SystemExit("The read-only Agent session could not reuse its private ND2 cache.")
    print("v2.6.13 sample, cache, reference intensities and physical areas passed.", flush=True)
    return example


def wait_for_session(child, work):
    # The running server provides the same window ID the native bridge shows.
    # Query only the loopback URL recorded by this child in its fresh session.
    request = build_opener(ProxyHandler({})).open
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and child.poll() is None:
        records = list((work / "sessions").glob("*/session.json"))
        if len(records) > 1:
            raise RuntimeError("Multiple sessions appeared under the private launch directory.")
        if records:
            file = records[0]
            record = json.loads(file.read_text(encoding="utf-8"))
            if (record["role"] != "agent" or record["pid"] != child.pid
                    or record["id"] != file.parent.name):
                raise RuntimeError("The window identity differs from the launched Agent session.")
            endpoint = record.get("endpoint")
            if endpoint:
                u = urlsplit(endpoint)
                if u.scheme != "http" or u.hostname != "127.0.0.1":
                    raise RuntimeError("The Agent endpoint is outside loopback.")
                try:
                    with request(endpoint + "api/slides", timeout=2) as response:
                        slides = json.load(response)["slides"]
                    if slides:
                        sid = quote(slides[0]["sid"], safe="")
                        with request(endpoint + f"s/{sid}/api/info", timeout=2) as response:
                            info = json.load(response)
                        window = info.get("window", {})
                        if window.get("role") != "agent" or window.get("id") != record["id"]:
                            raise RuntimeError("The sample opened in an unexpected session.")
                        return record
                except (URLError, TimeoutError):
                    pass
        time.sleep(.25)
    raise RuntimeError(f"Could not verify the sample in a new Agent window. See {work / 'launch.log'}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    work = args.work.resolve()
    dirs = {"ND2WSI_WINDOW_SESSION_ROOT": "sessions", "ND2WSI_UI_SETTINGS_ROOT": "settings",
            "ND2WSI_LUT_SETTINGS_ROOT": "luts", "ND2WSI_RENDERER_STATE_ROOT": "renderer",
            "ND2WSI_APP_SUPPORT_DIR": "support", "CFFIXED_USER_HOME": "preferences", "TMPDIR": "temp"}
    for name, subdir in dirs.items():
        path = work / subdir
        path.mkdir()
        os.environ[name] = str(path)
    os.environ.update(ND2WSI_DISABLE_UPDATES="1", ND2WSI_LOG_FILE=str(work / "viewer.log"))
    example = prepare(work)
    if args.check_only:
        return 0

    from AppKit import NSScreen

    if not NSScreen.screens():
        raise SystemExit("A logged-in Mac desktop is required for the window checks.")
    with (work / "launch.log").open("w", encoding="utf-8") as log:
        child = subprocess.Popen([sys.executable, "-m", "nd2wsi.desktop", "--renderer", "browser",
                                  "--agent-window", str(example)], cwd=KIT / "source",
                                 stdout=log, stderr=subprocess.STDOUT)
        try:
            record = wait_for_session(child, work)
        except (KeyboardInterrupt, Exception):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            raise
        print(f"Use window Agent · {record['id'][:6]} for all checks.\n"
              f"Open either reference TIFF from {example.parent}\n"
              f"Save output in {record['exports_root']}\nClose the beta window when finished.", flush=True)
        while True:
            try:
                return child.wait()
            except KeyboardInterrupt:
                print("Close the beta window to finish the run.", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
