"""HTTP-level window isolation, exact snapshots, and optimistic save conflicts."""
import json
import multiprocessing
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from http_fixture import serving

from nd2wsi.annotation_workspace import AnnotationConflict, AnnotationWorkspace
from nd2wsi.server import ViewerState, annotations_sidecar, create_server, plate_annotations_sidecar
from nd2wsi.window_sessions import create_window_session


def _attrs(source, *, plate=False):
    meta = {"source": source.name, "levels": [{"path": "0", "width": 2048, "height": 2044}],
            "selection": {"t": 0, "p": 0, "z": "mid"}, "pixel_size_um": [0.4, 0.4]}
    if plate:
        meta["plate"] = {"sites": [{"name": "A01"}, {"name": "A02"}]}
    return {"nd2wsi": meta}


@contextmanager
def _server(source, session=None, *, plate=False):
    httpd = create_server([], port=0, window_session=session)
    attrs = _attrs(source, plate=plate)
    path = httpd.registry.annotation_path(source, attrs, site=0 if plate else None)
    sid = httpd.registry.sid_for(source)
    st = ViewerState({}, attrs, annotations_path=path, source_path=source,
                     plate=SimpleNamespace(P=2) if plate else None)
    httpd.registry.slides[sid] = st
    base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
    with serving(httpd):
        yield httpd, base, f"{base}/s/{sid}/api/annotations"


def _request(url, payload=None):
    request = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "research" / "sample.nd2"
    path.parent.mkdir()
    path.write_bytes(b"not opened by annotation-only tests")
    return path


def test_two_agent_snapshots_preserve_full_json_and_never_modify_user(source, tmp_path):
    canonical = annotations_sidecar(source, _attrs(source))
    original = b'{ "items": [{"id":"manual-1","type":"polygon","points":[[1.25,2],[8,9]],"text":"Exact ROI"}], "custom_metadata":{"owner":"user"} }\n'
    canonical.write_bytes(original)
    a = create_window_session("agent", tmp_path / "sessions")
    b = create_window_session("agent", tmp_path / "sessions")
    with _server(source, a) as (_, _, au), _server(source, b) as (_, _, bu):
        _, first = _request(au)
        _, second = _request(bu)
        assert first["path"] != second["path"] != str(canonical)
        assert Path(first["path"]).read_bytes() == original
        assert Path(second["path"]).read_bytes() == original
        items = first["items"] + [{"id": "agent-only", "type": "pin", "x": 3, "y": 4}]
        status, saved = _request(au, {"items": items, "expected_revision": first["revision"]})
        assert status == 200 and saved["revision"] != first["revision"]
        assert json.loads(Path(first["path"]).read_bytes())["custom_metadata"] == {"owner": "user"}
        assert _request(bu)[1]["items"] == second["items"]
        assert canonical.read_bytes() == original
        # Re-resolving does not overwrite the first agent's private edits.
        assert _request(au)[1]["items"] == items
    assert canonical.read_bytes() == original


def test_agent_reads_matching_legacy_without_migration_or_canonical_directory(source, tmp_path):
    legacy = source.parent / "annotations_sample.json"
    original = json.dumps({"source": {"name": source.name}, "items": [{"id": "legacy-roi"}],
                           "extension": ["keep", 1]}).encode()
    legacy.write_bytes(original)
    names = set(source.parent.iterdir())
    session = create_window_session("agent", tmp_path / "sessions")
    with _server(source, session) as (_, _, url):
        status, result = _request(url)
        assert status == 200 and result["items"] == [{"id": "legacy-roi"}]
        assert Path(result["path"]).read_bytes() == original
        assert _request(url, {"items": [], "expected_revision": result["revision"]})[0] == 200
    assert set(source.parent.iterdir()) == names
    assert legacy.read_bytes() == original


def test_user_stale_save_conflicts_and_durable_draft_keeps_attempt(source, tmp_path):
    a = create_window_session("user", tmp_path / "sessions")
    b = create_window_session("user", tmp_path / "sessions")
    with _server(source, a) as (_, _, au), _server(source, b) as (_, _, bu):
        first, second = _request(au)[1], _request(bu)[1]
        assert first["revision"] == second["revision"] == "missing"
        assert _request(au, {"items": [{"id": "user-a"}], "expected_revision": first["revision"]})[0] == 200
        canonical = Path(first["path"])
        saved_bytes = canonical.read_bytes()
        attempted = [{"id": "user-b-unsaved", "points": [[1.1, 2.2], [3.3, 4.4]]}]
        status, conflict = _request(bu, {"items": attempted, "expected_revision": second["revision"]})
        assert status == 409 and conflict["conflict"] is True
        draft = Path(conflict["draft_path"])
        record = json.loads(draft.read_bytes())
        assert record["payload"]["items"] == attempted
        assert record["expected_revision"] == "missing"
        assert record["current_revision"] == conflict["current_revision"]
        assert record["canonical_path"] == str(canonical)
        assert record["source_path"] == str(source)
        assert record["window"]["id"] == b.id and record["auto_merge"] is False
        assert canonical.read_bytes() == saved_bytes
        # Omitting the revision must not become an overwrite escape hatch.
        assert _request(bu, {"items": attempted})[0] == 409
        assert canonical.read_bytes() == saved_bytes
    assert draft.is_file() and canonical.read_bytes() == saved_bytes


def test_plate_agent_site_scope_shared_across_time_and_z_only(source, tmp_path):
    attrs = _attrs(source, plate=True)
    for p in range(2):
        plate_annotations_sidecar(source, attrs, p).write_text(json.dumps({"items": [{"id": f"site-{p}"}]}))
    session = create_window_session("agent", tmp_path / "sessions")
    with _server(source, session, plate=True) as (_, _, url):
        assert _request(url)[0] == 400
        site0 = _request(url + "?p=0&t=0&z=0")[1]
        site1 = _request(url + "?p=1&t=48&z=12")[1]
        same1 = _request(url + "?p=1&t=0&z=0")[1]
        assert site1["path"] == same1["path"] and site0["path"] != site1["path"]
        assert site1["items"] == [{"id": "site-1"}]
        assert _request(url + "?p=1&t=48&z=12", {"items": [{"id": "agent-site-1"}], "expected_revision": site1["revision"]})[0] == 200
        doc = json.loads(Path(site1["path"]).read_bytes())
        assert doc["selection"] == {"p": 1} and doc["site"] == "A02"
        assert _request(url + "?p=0")[1]["items"] == [{"id": "site-0"}]
        assert json.loads(plate_annotations_sidecar(source, attrs, 1).read_bytes())["items"] == [{"id": "site-1"}]


@pytest.mark.parametrize("role", ["agent", "user"])
def test_agent_trash_blocked_and_window_close_rejects_active_export(source, tmp_path, role):
    session = create_window_session(role, tmp_path / "sessions")
    with _server(source, session) as (httpd, base, _):
        sid = httpd.registry.sid_for(source)
        assert _request(base + "/api/trash", {"sid": sid})[0] == 403
        with pytest.raises(PermissionError):
            httpd.registry.trash_cache(sid)
        st = httpd.registry.get(sid)
        with st.busy, st.exports:  # a real export holds both leases
            assert _request(base + "/api/close", {"sid": sid})[0] == 409
            assert httpd.registry.get(sid) is st and not st.busy.closed and not st.exports.closed
        assert _request(base + "/api/close", {"sid": sid})[0] == 200
        assert st.busy.closed


@pytest.mark.parametrize("modes", [("browser", "browser"), ("native", "browser"), ("browser", "native")])
def test_browser_and_native_use_one_revision_and_preserve_conflicts(source, tmp_path, monkeypatch, modes):
    monkeypatch.setenv("ND2WSI_APP_SUPPORT_DIR", str(tmp_path / "app-data"))
    sessions = [create_window_session("user", tmp_path / "sessions") if mode == "native" else None
                for mode in modes]
    try:
        with _server(source, sessions[0]) as (_, _, a), _server(source, sessions[1]) as (_, _, b):
            first, second = _request(a)[1], _request(b)[1]
            assert first["revision"] == second["revision"]
            # Legacy browser clients can create once without a previous revision.
            precondition = {"expected_revision": first["revision"]} if sessions[0] is not None else {}
            assert _request(a, {"items": [{"id": "first"}], **precondition})[0] == 200
            for expected in ({"expected_revision": second["revision"]}, {}):
                code, conflict = _request(b, {"items": [{"id": "second"}], **expected})
                assert code == 409
                draft = json.loads(Path(conflict["draft_path"]).read_bytes())
                assert draft["payload"]["items"] == [{"id": "second"}]
            assert _request(b)[1]["items"] == [{"id": "first"}]
    finally:
        for session in sessions:
            if session is not None:
                session.mark_closed()


def test_replaced_source_has_independent_sidecar_and_rejects_queued_old_edits(tmp_path):
    from PIL import Image

    from nd2wsi.annotation_workspace import annotation_source
    from nd2wsi.server import SlideRegistry

    source = tmp_path / "specimen.png"
    session = create_window_session("user", tmp_path / "sessions")
    registry = SlideRegistry(window_session=session)
    workspace = registry.annotation_workspace

    def open_image(value, size):
        if source.exists():
            registry.close_all(immediate=True)
        replacement = tmp_path / "next.png"
        Image.new("RGB", size, (value, value, value)).save(replacement)
        replacement.replace(source)
        state = registry.get(registry.add_direct(source))
        owner = annotation_source(state)
        return owner, workspace.read_for_source(state.annotations_path, owner)

    try:
        a, (primary, _, rev_a, _) = open_image(0, (32, 32))
        b, (unsaved, _, rev_b, _) = open_image(240, (64, 64))
        assert unsaved == primary and rev_b != rev_a
        with pytest.raises(AnnotationConflict) as stale:
            workspace.write(unsaved, {"source": b, "items": [{"id": "stale"}]}, rev_a)
        attempt = json.loads(stale.value.draft_path.read_bytes())["payload"]
        assert attempt["source"]["identity"] == a["identity"] and "fingerprint" not in attempt["source"]
        assert (attempt["source"]["width"], attempt["source"]["height"]) == (32, 32)
        assert attempt["calibration"] == {"status": "unknown"}
        assert b"\n" not in stale.value.draft_path.read_bytes()
        workspace.write(primary, {"source": a, "items": [{"id": "first"}]}, rev_a)
        old_bytes = primary.read_bytes()
        independent, doc, rev_b, previous = workspace.read_for_source(primary, b)
        assert previous == primary and independent != primary and doc == {}
        workspace.write(independent, {"source": b, "items": [{"id": "second"}]}, rev_b)
        assert primary.read_bytes() == old_bytes
        assert workspace.read_for_source(primary, b)[1]["items"] == [{"id": "second"}]
        assert workspace.read_for_source(primary, a)[1]["items"] == [{"id": "first"}]
    finally:
        registry.close_all(immediate=True)
        session.mark_closed()


def test_portable_source_identity_handles_exfat_while_queued_saves_keep_exact_revision(tmp_path):
    from nd2wsi.annotation_workspace import annotation_source, source_identity
    from nd2wsi.cache import quick_fingerprint

    path = tmp_path / "sample.nd2"
    path.write_bytes(b"sample")
    attrs = _attrs(path)
    fp = quick_fingerprint(path)
    source = annotation_source(ViewerState({}, attrs, manifest={"source": fp}))
    moved_fp = {**fp, "mtime_ns": fp["mtime_ns"] // 10_000_000 * 10_000_000 + 9 * 3600 * 10**9}
    moved = annotation_source(ViewerState({}, attrs, manifest={"source": moved_fp}))
    assert source_identity(source) == source_identity(moved)
    workspace = AnnotationWorkspace(None)
    sidecar = tmp_path / "annotations.json"
    _, _, initial, _ = workspace.read_for_source(sidecar, source)
    saved = workspace.write(sidecar, {"source": source, "items": [{"id": "keep"}]}, initial)
    current_path, doc, rev, recovery = workspace.read_for_source(sidecar, moved)
    assert current_path == sidecar and recovery is None and doc["items"] == [{"id": "keep"}]
    assert saved != rev


@pytest.mark.parametrize("window", [None, "user"], ids=["browser", "window"])
def test_a_sidecar_without_an_items_list_is_refused_not_read_as_empty(source, tmp_path, window):
    # Read as empty, the pane's next save would replace the file.
    canonical = annotations_sidecar(source, _attrs(source))
    canonical.parent.mkdir(parents=True, exist_ok=True)
    replies = []
    for body in ('[{"id": "a", "type": "pin", "x": 1, "y": 2}]', '"text"', '{"items": {"a": 1}}',
                 '{"items": null}', '{"note": "no items yet"}'):
        canonical.write_text(body, encoding="utf-8")
        session = window and create_window_session(window, tmp_path / "sessions")
        with _server(source, session) as (_, _, url):
            status, reply = _request(url)
        replies.append((status, reply.get("items", reply.get("error", "").split(": ")[-1])))
        assert canonical.read_text(encoding="utf-8") == body
    # a window snapshot without items is empty (the window writer keeps other
    # keys); the browser server rewrites the whole file, so it refuses one
    no_items = (200, []) if window else (500, "annotation document has no items list")
    assert replies == [(500, "annotation document must be a JSON object")] * 2 + \
        [(500, "annotation items must be a list")] * 2 + [no_items]


def test_conflict_draft_failure_still_never_overwrites_canonical(source, tmp_path, monkeypatch):
    import nd2wsi.annotation_workspace as module
    session = create_window_session("user", tmp_path / "sessions")
    with _server(source, session) as (_, _, url):
        first = _request(url)[1]
        assert _request(url, {"items": [{"id": "preserved"}], "expected_revision": first["revision"]})[0] == 200
        canonical = Path(first["path"])
        original = canonical.read_bytes()

        def full_disk(*args):
            raise OSError("synthetic disk full while saving draft")

        monkeypatch.setattr(module, "_atomic_write", full_disk)
        code, body = _request(url, {"items": [{"id": "stale"}], "expected_revision": first["revision"]})
        assert code == 409 and body["draft_path"] is None
        assert "synthetic disk full" in body["draft_error"]
        assert canonical.read_bytes() == original


def test_agent_uncached_source_never_enters_shared_builder(source, tmp_path, monkeypatch):
    import nd2wsi.convert as convert
    import nd2wsi.plate as plate
    from nd2wsi.server import SlideRegistry
    session = create_window_session("agent", tmp_path / "sessions")
    registry = SlideRegistry(window_session=session)
    monkeypatch.setattr(plate, "is_plate_file", lambda _: False)
    monkeypatch.setattr(convert, "existing_cache_store", lambda _, **kwargs: None)

    def forbidden(*args, **kwargs):
        pytest.fail("agent entered shared cache build/repair")

    monkeypatch.setattr(convert, "ensure_cache", forbidden)
    with pytest.raises(PermissionError, match="cannot build or repair"):
        registry.open_path(source)


def test_agent_svs_conversion_fallback_is_blocked(source, tmp_path, monkeypatch):
    import nd2wsi.convert as convert
    import nd2wsi.svs as svs
    from nd2wsi.server import SlideRegistry
    session = create_window_session("agent", tmp_path / "sessions")
    registry = SlideRegistry(window_session=session)
    path = source.with_suffix(".svs")
    path.write_bytes(b"not opened by mocked conversion test")
    monkeypatch.setattr(svs, "is_svs", lambda _: True)

    def unsupported(*args):
        raise NotImplementedError("needs cache")

    def forbidden(*args, **kwargs):
        pytest.fail("agent entered SVS conversion")

    monkeypatch.setattr(registry, "add_direct", unsupported)
    monkeypatch.setattr(convert, "convert", forbidden)
    with pytest.raises(PermissionError, match="cannot build a shared cache"):
        registry.add_store(path)


def _process_save(path, sessions, barrier, queue, value):
    session = create_window_session("user", sessions)
    workspace = AnnotationWorkspace(session)
    _, expected = workspace.read(Path(path))
    barrier.wait(timeout=10)
    try:
        workspace.write(Path(path), {"items": [{"id": value}]}, expected)
        queue.put("saved")
    except AnnotationConflict:
        queue.put("conflict")


def test_compare_and_swap_lock_serializes_separate_processes(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    path = tmp_path / "shared" / "annotations.json"
    barrier, queue = ctx.Barrier(2), ctx.Queue()
    children = [ctx.Process(target=_process_save, args=(str(path), str(tmp_path / "sessions"), barrier, queue, str(n))) for n in range(2)]
    try:
        for child in children:
            child.start()
        assert sorted(queue.get(timeout=20) for _ in children) == ["conflict", "saved"]
        for child in children:
            child.join(timeout=10)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
            child.join(timeout=5)
        queue.close()


def test_frontend_queued_edits_advance_only_own_committed_revision():
    from test_annotation_site_transitions_js import _run
    result = _run(r'''
(async () => {
  state.plate.focus = 0;
  const posted = [];
  context.fetch = async (url, options = {}) => {
    if (!options.method) return {ok: true, json: async () => ({items: [], revision: "r0", path: "a.json"})};
    const payload = JSON.parse(options.body);
    posted.push(payload);
    return {ok: true, json: async () => ({revision: "r" + posted.length, path: "a.json"})};
  };
  await api.loadAnnotations(0);
  state.annotations = [{id: "edit-one"}]; state.annRevision = 1; state.annDirty = true;
  const first = api.saveAnnotations();
  state.annotations = [{id: "edit-two"}]; state.annRevision = 2;
  const second = api.saveAnnotations();
  await Promise.all([first, second]);
  emit({posted, revision: state.annServerRevision, dirty: state.annDirty});
})().catch(e => { console.error(e); process.exit(1); });
''')
    assert [item["expected_revision"] for item in result["posted"]] == ["r0", "r1"]
    assert result["posted"][1]["items"] == [{"id": "edit-two"}]
    assert result["revision"] == "r2" and result["dirty"] is False


def test_frontend_conflict_keeps_dirty_site_draft_and_never_adopts_other_revision():
    from test_annotation_site_transitions_js import _run
    result = _run(r'''
(async () => {
  state.plate.focus = 0;
  const posted = [], gets = [];
  context.fetch = async (url, options = {}) => {
    if (!options.method) {
      gets.push(url);
      return {ok: true, json: async () => ({items: [{id: "disk", type: "pin", x: 1, y: 2}], revision: url.endsWith("p=0") ? "r0" : "b0", path: "a.json"})};
    }
    posted.push(JSON.parse(options.body));
    return {ok: false, status: 409, json: async () => ({current_revision: "OTHER-WINDOW-r99", draft_path: "/session/drafts/preserved.json"})};
  };
  await api.loadAnnotations(0);
  state.annotations = [{id: "my-unsaved-roi", type: "pin", x: 1, y: 2}]; state.annRevision = 1; state.annDirty = true;
  await api.saveAnnotations();
  const dirtyAfterConflict = state.annDirty;
  state.plate.focus = 1; state.annContext += 1; state.annDirty = false;
  await api.loadAnnotations(1);
  state.plate.focus = 0; state.annContext += 1;
  await api.loadAnnotations(0);
  await api.saveAnnotations();
  emit({posted, gets, dirtyAfterConflict, dirty: state.annDirty, revision: state.annServerRevision,
        items: state.annotations, failed: state.annFailedSaves.size, statuses});
})().catch(e => { console.error(e); process.exit(1); });
''')
    assert result["dirtyAfterConflict"] and result["dirty"]
    assert result["revision"] == "r0" and result["items"] == [{"id": "my-unsaved-roi", "type": "pin", "x": 1, "y": 2}]
    assert result["gets"].count("api/annotations?p=0") == 1
    assert [item["expected_revision"] for item in result["posted"]] == ["r0", "r0"]
    assert result["failed"] == 1 and any("Recovery draft:" in text for text in result["statuses"])


def test_legacy_sidecar_migration_skips_symlinks(tmp_path, symlink_support):
    from nd2wsi.annotation_sidecars import annotations_sidecar

    store = tmp_path / "nd2wsi" / "slide.ome.zarr"
    store.mkdir(parents=True)
    secret = tmp_path / "outside.json"
    secret.write_text('{"source":"slide.nd2","items":[{"id":"secret"}]}', encoding="utf-8")
    legacy_link = tmp_path / "annotations_slide.json"
    legacy_link.symlink_to(secret)

    sidecar = annotations_sidecar(store, {"nd2wsi": {"source": "slide.nd2"}})
    assert not sidecar.exists()
    assert legacy_link.is_symlink()
    assert secret.exists()


def test_annotation_lock_path_reuses_existing_nfd_sibling_and_defaults_to_nfc(tmp_path, monkeypatch):
    import os
    import unicodedata

    from nd2wsi.annotation_workspace import annotation_lock_path
    from nd2wsi.session_lock import SessionFileLock

    nfc_name = unicodedata.normalize("NFC", "annotations_샘플.nd2--t0-p0-z0.json")
    nfd_name = unicodedata.normalize("NFD", "annotations_샘플.nd2--t0-p0-z0.json")
    assert nfc_name != nfd_name

    # Without an existing sibling lockfile, NFD input resolves to canonical NFC lockfile name.
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh_lock = annotation_lock_path(fresh_dir / nfd_name)
    assert unicodedata.is_normalized("NFC", fresh_lock.name)
    assert fresh_lock.name == f".{nfc_name}.window-lock"

    # Simulate normalization-sensitive filesystem (Windows/Linux exFAT) with an existing 2.6.10 NFD lockfile.
    shared_dir = tmp_path / "shared"
    shared_dir.mkdir()
    nfd_lock = shared_dir / f".{nfd_name}.window-lock"
    nfd_lock.write_text("{}", encoding="utf-8")

    real_exists = Path.exists
    real_is_symlink = Path.is_symlink
    shared_resolved = shared_dir.resolve()

    def _missing_exact(p: Path) -> bool:
        if not p.name or p.name.isascii():
            return False
        try:
            p.parent.resolve().relative_to(shared_resolved)
        except Exception:
            return False
        try:
            return p.name not in os.listdir(p.parent)
        except OSError:
            return True

    monkeypatch.setattr(Path, "exists", lambda self, *a, **kw: False if _missing_exact(self) else real_exists(self, *a, **kw))
    monkeypatch.setattr(Path, "is_symlink", lambda self: False if _missing_exact(self) else real_is_symlink(self))

    # Asking for the NFC sidecar reuses the existing NFD sibling lockfile on disk.
    resolved_lock = annotation_lock_path(shared_dir / nfc_name)
    assert resolved_lock == nfd_lock

    # Browser-mode server POST detects contention on that existing NFD lockfile instead of splitting.
    sidecar_nfc = shared_dir / nfc_name
    import nd2wsi.annotation_workspace as aw

    monkeypatch.setattr(aw, "_LOCK_TIMEOUT", 0.05)
    lock = SessionFileLock(nfd_lock)
    lock.acquire(timeout=1.0)
    try:
        httpd = create_server([], port=0)
        attrs = _attrs(tmp_path / "sample.nd2")
        sid = httpd.registry.sid_for(sidecar_nfc)
        st = ViewerState({}, attrs, annotations_path=sidecar_nfc, source_path=tmp_path / "sample.nd2")
        httpd.registry.slides[sid] = st
        base = f"http://127.0.0.1:{httpd.server_address[1]}/{httpd.token}"
        with serving(httpd):
            status, body = _request(f"{base}/s/{sid}/api/annotations", {"items": [{"id": "contended"}]})
            assert status == 409
            assert "another window" in body["error"]
    finally:
        lock.release()


def test_annotation_workspace_snapshot_normalizes_nfc_nfd_and_preserves_surrogates(tmp_path, monkeypatch):
    import unicodedata

    session = create_window_session("agent", tmp_path / "sessions")
    workspace = AnnotationWorkspace(session)

    nfc_dir = tmp_path / unicodedata.normalize("NFC", "폴더")
    nfd_dir = tmp_path / unicodedata.normalize("NFD", "폴더")
    nfc_file = nfc_dir / unicodedata.normalize("NFC", "주석.json")
    nfd_file = nfd_dir / unicodedata.normalize("NFD", "주석.json")
    nfc_dir.mkdir()
    nfc_file.write_text('{"items": [{"id": "k1"}]}', encoding="utf-8")

    # Preserve exact NFD spelling in Path.resolve() to mimic Linux/Windows norm-sensitive FS.
    real_resolve = Path.resolve

    def _keep_nfd_resolve(self: Path, strict: bool = False) -> Path:
        if self == nfd_file:
            return real_resolve(tmp_path) / nfd_dir.name / nfd_file.name
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _keep_nfd_resolve)

    snap_nfc = workspace.snapshot(nfc_file)
    snap_nfd = workspace.snapshot(nfd_file, source=nfc_file)
    assert snap_nfc == snap_nfd

    # Surrogate-escaped bytes in a path part must never raise UnicodeEncodeError.
    surrogate_canonical = tmp_path / unicodedata.normalize("NFD", "폴더") / "bad\udcffname.json"
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self, strict=False: (
            real_resolve(tmp_path) / unicodedata.normalize("NFD", "폴더") / "bad\udcffname.json"
            if self == surrogate_canonical
            else real_resolve(self, strict=strict)
        ),
    )
    snap_surrogate = workspace.snapshot(surrogate_canonical, source=nfc_file)
    assert snap_surrogate.is_file()
    assert json.loads(snap_surrogate.read_text(encoding="utf-8")) == {"items": [{"id": "k1"}]}


def test_annotation_workspace_routes_os_calls_through_filesystem_path(tmp_path, monkeypatch):
    import nd2wsi.annotation_workspace as aw
    from nd2wsi.platform_io import filesystem_path as real_fs_path

    seen: list[Path] = []

    def tracking_fs_path(p):
        seen.append(Path(p))
        return real_fs_path(p)

    monkeypatch.setattr(aw, "filesystem_path", tracking_fs_path)
    session = create_window_session("user", tmp_path / "sessions")
    workspace = AnnotationWorkspace(session)
    sidecar = tmp_path / "deep" / "annotations.json"

    doc, rev0 = workspace.read(sidecar)
    assert doc == {} and rev0 == "missing"
    rev1 = workspace.write(sidecar, {"items": [{"id": "r1"}]}, rev0)
    doc1, rev1_check = workspace.read(sidecar)
    assert doc1["items"] == [{"id": "r1"}] and rev1_check == rev1
    snap = workspace.snapshot(sidecar)
    assert snap.is_file()
    assert sidecar in seen
    assert sidecar.parent in seen
    assert snap in seen
