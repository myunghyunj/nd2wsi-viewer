"""Interprocess cache ownership on a shared directory with distinct host IDs."""

import json
import multiprocessing
import os
import time

import pytest

from nd2wsi import cache
from nd2wsi.storage.single_file import SQLiteStore


def _write_on_first_host(directory, pipe):
    final = directory / "shared.nd2svs"
    stage = directory / "shared.nd2svs.building-test"
    with cache.CacheLock(final), SQLiteStore(stage) as store:
        store.write_bytes("part", b"first")
        (directory / "shared.nd2svs.building-orphan-journal").touch()
        pipe.send("writing")
        if pipe.recv() == "finish":
            store.write_bytes("next", b"second")
    pipe.close()


@pytest.mark.parametrize("interrupted", [False, True], ids=["clean-exit", "process-exit"])
def test_remote_writer_outlives_json_grace_and_releases_on_exit(tmp_path, monkeypatch, interrupted):
    context = multiprocessing.get_context("spawn")
    controller, worker = context.Pipe()
    process = context.Process(target=_write_on_first_host, args=(tmp_path, worker))
    process.start()
    worker.close()
    try:
        assert controller.poll(20) and controller.recv() == "writing"
        monkeypatch.setattr(cache, "_MACHINE_ID", "second-workstation")
        later = time.time() + 4 * cache._FOREIGN_LOCK_STALE_S
        monkeypatch.setattr(cache.time, "time", lambda: later)
        container = tmp_path / "shared.nd2svs"
        assert cache.sweep_stale_builds(tmp_path) == 0
        assert (tmp_path / "shared.nd2svs.building-test").is_file()
        assert (tmp_path / "shared.nd2svs.building-orphan-journal").is_file()
        with pytest.raises(TimeoutError):
            cache.CacheLock(container).acquire(timeout=0)
        if interrupted:
            process.terminate()
        else:
            controller.send("finish")
        process.join(timeout=10)
        assert not process.is_alive()
        if not interrupted:
            assert process.exitcode == 0
            with SQLiteStore(tmp_path / "shared.nd2svs.building-test", read_only=True) as store:
                assert store.read_bytes("next") == b"second"
        assert cache.sweep_stale_builds(tmp_path) == 2
        recovered = cache.CacheLock(container)
        recovered.acquire(timeout=0)
        recovered.release()
    finally:
        controller.close()
        if process.is_alive():
            process.terminate()
        process.join(timeout=10)
        process.close()


def test_copied_foreign_claim_protects_both_staging_and_orphan_during_grace(tmp_path):
    final = tmp_path / "portable.nd2svs"
    lock = cache.CacheLock(final)
    with SQLiteStore(tmp_path / "portable.nd2svs.building-a") as store:
        store.write_bytes("part", b"first")
    (tmp_path / "portable.nd2svs.building-b-journal").touch()
    record = {"host": "elsewhere", "pid": 12345, "time": time.time()}
    lock.path.write_text(json.dumps(record))
    assert cache.sweep_stale_builds(tmp_path) == 0
    with pytest.raises(TimeoutError):
        lock.acquire(timeout=0)
    record["time"] -= 2 * cache._FOREIGN_LOCK_STALE_S
    lock.path.write_text(json.dumps(record))
    assert cache.sweep_stale_builds(tmp_path) == 2
    lock.acquire(timeout=0)
    lock.release()


def test_reclaim_compatibility_claim_from_previous_boot_on_same_host(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "_BOOT_ID", "this-boot")
    final = tmp_path / "rebooted.nd2svs"
    stage = tmp_path / "rebooted.nd2svs.building-old"
    with SQLiteStore(stage) as store:
        store.write_bytes("part", b"first")
    lock = cache.CacheLock(final)
    lock.path.write_text(json.dumps({
        "host": cache._MACHINE_ID, "boot": "prior-boot", "pid": os.getpid(),
        "time": time.time() - 2 * cache._FOREIGN_LOCK_STALE_S,
    }))
    assert cache.sweep_stale_builds(tmp_path) == 1
    lock.acquire(timeout=0)
    lock.release()
