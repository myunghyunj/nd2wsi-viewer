"""Exercise the source-mode shell with the Ubuntu runner's Chrome and ChromeDriver."""

import json
import os
import shutil
import socket
import subprocess
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

import pytest
from http_fixture import running_server
from PIL import Image

from nd2wsi.server import server_url


@pytest.mark.skipif(os.environ.get("ND2WSI_CHROMIUM_SMOKE") != "1", reason="requires ChromeDriver")
def test_chromium_opens_slide_and_selects_native_roi(tmp_path):
    # A non-square fixture also detects exchanged width/height fields.
    slide = tmp_path / "browser-smoke.png"
    Image.new("RGB", (113, 79), (73, 121, 202)).save(slide)
    chromedriver = shutil.which("chromedriver") or shutil.which(
        "chromedriver", path=os.environ.get("CHROMEWEBDRIVER", "")
    )
    assert chromedriver, "Install the ChromeDriver version matching Google Chrome"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    driver_url = f"http://127.0.0.1:{port}"

    def request(method, path, data=None):
        body = None if data is None else json.dumps(data).encode()
        req = Request(driver_url + path, body, {"Content-Type": "application/json"}, method=method)
        with urlopen(req, timeout=30) as response:
            return json.load(response)["value"]

    with running_server([]) as server:
        server.registry.open_path(slide)
        driver = subprocess.Popen([chromedriver, f"--port={port}"])
        session = None
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    if request("GET", "/status")["ready"]:
                        break
                except URLError:
                    pass
                assert driver.poll() is None and time.monotonic() < deadline, "ChromeDriver did not start"
                time.sleep(0.1)
            capabilities = {"browserName": "chrome", "goog:chromeOptions": {"args": [
                "--headless", "--window-size=1440,1000", f"--user-data-dir={tmp_path / 'profile'}",
            ]}}
            result = request("POST", "/session", {"capabilities": {"alwaysMatch": capabilities}})
            session = "/session/" + result["sessionId"]
            request("POST", session + "/url", {"url": server_url(server)})

            def element(selector):
                return request("POST", session + "/element", {"using": "css selector", "value": selector})

            def element_path(selector):
                return session + "/element/" + element(selector)["element-6066-11e4-a52e-4f735466cecf"]

            request("POST", session + "/timeouts", {"implicit": 15000})
            request("POST", session + "/frame", {"id": element("#frames iframe.active")})
            # The iframe exists before the pane's asynchronous initialization.
            ready = request("POST", session + "/execute/async", {"args": [], "script": """
                const done = arguments[arguments.length - 1];
                const deadline = Date.now() + 15000;
                function check() {
                    const canvas = document.querySelector('#stage canvas');
                    if (canvas?.width && canvas.height && typeof document.querySelector('#roi-full')?.onclick === 'function')
                        done(true);
                    else if (Date.now() > deadline) done(false);
                    else setTimeout(check, 50);
                }
                check();
            """})
            assert ready, "The slide canvas and ROI controls did not initialize"
            full = element_path("#roi-full")
            region_classes = request("GET", element_path("#win-region") + "/property/className")
            if "hidden" in region_classes.split():
                request("POST", element_path("#tb-region") + "/click", {})
            request("POST", full + "/click", {})
            for axis, expected in (("w", 113), ("h", 79)):
                assert request("GET", element_path("#roi-px-" + axis) + "/property/value") == str(expected)
        finally:
            try:
                if session:
                    request("DELETE", session)
            finally:
                driver.terminate()
                driver.wait(timeout=10)
