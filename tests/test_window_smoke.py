"""Owned-child and evidence contracts for the packaged Windows launch check."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from nd2wsi import app, window_launch, window_smoke
from nd2wsi.window_sessions import create_window_session

RUNTIME_CASES = ("bundled-runtime", "system-runtime", "missing-runtime")

def test_isolated_session_writes_its_requested_diagnostic_log(tmp_path, monkeypatch):
    target = tmp_path / "session" / "viewer.log"
    monkeypatch.setenv("ND2WSI_LOG_FILE", str(target))
    app._dlog("isolated session")
    assert app.log_path() == target
    assert "isolated session" in target.read_text(encoding="utf-8")


@pytest.mark.parametrize("failure", [None, "unclosed", "reused-identity", "wrong-pid", "timeout", *RUNTIME_CASES])
def test_independent_smoke_uses_real_bridge_launch_and_only_owns_its_child(monkeypatch, tmp_path, failure):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("ND2WSI_WEBVIEW2_RUNTIME", raising=False)
    if failure in RUNTIME_CASES:
        # The child inherits this mode and must prove it in its own report.
        monkeypatch.setenv("ND2WSI_WEBVIEW2_RUNTIME", "bundled")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", 8, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    parent = create_window_session("agent", tmp_path / "parent-sessions")
    api = app.Api(None, window_session=parent)
    child = Mock(pid=os.getpid() + 1000)
    child.poll.return_value = None if failure == "timeout" else 0

    def spawn(command, **kwargs):
        assert command[:2] == [sys.executable, "--agent-window"]
        assert command[2:4] == ["--gui-smoke", "--smoke-report"]
        environment = kwargs["env"]
        child_root = Path(environment["ND2WSI_WINDOW_SESSION_ROOT"]) / ("1" * 32)
        child_root.mkdir(parents=True)
        context = {"enabled": True, "role": "agent", "id": child_root.name,
                   "pid": child.pid, "root": str(child_root)}
        if failure == "reused-identity":
            context["id"] = parent.id
        if failure == "wrong-pid":
            context["pid"] += 1
        record = {**context, "state": "ready" if failure == "unclosed" else "closed"}
        (child_root / "session.json").write_text(json.dumps(record), encoding="utf-8")
        evidence = {"ok": True, "boot": True, "slide": False, "window_context": context}
        if failure in ("bundled-runtime", "system-runtime"):
            evidence["webview2_runtime"] = {"selection": {"kind": "bundled"}, "required": True,
                                            "main": {"bundled": failure == "bundled-runtime"}}
        Path(command[4]).write_text(json.dumps(evidence), encoding="utf-8")
        child.wait.side_effect = [subprocess.TimeoutExpired(command, 1), -15] if failure == "timeout" else None
        child.wait.return_value = 0
        return child

    real_popen = Mock(side_effect=spawn)
    monkeypatch.setattr(subprocess, "Popen", real_popen)
    try:
        result = window_smoke.exercise_independent_window(api, timeout=1)
        assert result["ok"] is (failure in (None, "bundled-runtime"))
        assert window_launch.subprocess.Popen is real_popen
        real_popen.assert_called_once()
        assert result["launch"]["command"] == [sys.executable, "--agent-window"]
        assert result["launch"]["creationflags"] == 520
        assert result["launch"]["independent_runtime"] is True
        if failure in (None, "bundled-runtime"):
            assert result["child_closed"] and result["distinct_process_and_session"]
            assert result["child_session"]["state"] == "closed"
        if failure in ("system-runtime", "missing-runtime"):
            assert result["error"] == "Child did not render with the bundled WebView2 runtime"
            assert "child_gui" not in result
        if failure == "timeout":
            child.terminate.assert_called_once()
            assert result["owned_child_cleanup"] is True
        else:
            child.terminate.assert_not_called()
        child.kill.assert_not_called()
    finally:
        parent.mark_closed()
