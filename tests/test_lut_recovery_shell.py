"""Manual window close can retry or export without weakening Sparkle or tab close."""

import json

import pytest
from node_host import run_node
from test_update_cancel_js import SCRIPT as PREPARE_SCRIPT
from test_update_cancel_js import STATIC

# Drive the production shell and its real message listener. Avoid opening a
# native window or saving a real slide. The failed pane reply is supplied here
# so we can also cover mixed annotation failures and stale acknowledgements.
DIALOG = r"""
const surface = new Map();
function element(id) {
  return {
    id, open: false, hidden: false, children: [],
    showModal(){ this.open = true; }, close(){ this.open = false; },
    focus(){ shell.document.activeElement = this; },
    append(...items){ this.children.push(...items); },
    replaceChildren(){ this.children = []; },
    querySelectorAll(){ return [...surface.values()].filter(item=>item.id.endsWith('button')); },
  };
}
shell.$ = id => {
  if (!surface.has(id)) {
    const isButton = /-(discard|keep|retry|confirm|export)$/.test(id);
    surface.set(id, element(id + (isButton ? '-button' : '')));
  }
  return surface.get(id);
};
shell.document.createElement = element;
shell.Blob = require('buffer').Blob;
shell.crypto = require('crypto');
shell.downloads = [];
shell.downloadError = false;
for (const frame of frames.values()) {
  frame.contentWindow.downloadJsonFile = (data, filename, type, blob) => {
    if (shell.downloadError) throw Error('aborted');
    shell.downloads.push({data, filename, type, size:blob.size});
  };
}
shell.nonces = [];
shell.nativeAccepts = true;
shell.window.pywebview = {api:{async retry_window_close(nonce) {
  shell.nonces.push(nonce);
  return shell.nativeAccepts;
}}};
shell.manual = 'manual-close-' + '1'.repeat(32) + '-' + '2'.repeat(32);
shell.failure = sid=>({
  ok:false, failureKind:'lut', error:'Source changed (HTTP 409)', revision:5, paneInstanceId:'pane-'+sid,
  snapshot:{format:'nd2wsi-lut-settings/1', dtype:'uint16', labels:['FITC'], dimensions:[200,100],
    selection:{t:0,p:0,z:0}, seriesIndex:0, source:sid.repeat(64),
    luts:[{lo:4831,hi:9892,gamma:1.25,color:'00FF00'}]},
});
shell.dialog = shell.$('lut-recovery');
shell.action = name => shell.$('lut-recovery-' + name).onclick();
shell.refuse = async (id=shell.manual, b={}, a=shell.failure('a')) => {
  const pending = shell.window.nd2wsiPrepareForUpdate(id);
  sendReady('a', id, a);
  sendReady('b', id, b);
  const result = await pending;
  if (shell.dialog.open) throw Error('Modal appeared before native cancellation');
  shell.window.nd2wsiCancelUpdate(id);
  return result;
};
shell.retried = ()=>'manual-close-'+shell.nonces.at(-1)+'-'+'3'.repeat(32)+'-'+'4'.repeat(32);
"""

SCRIPT = PREPARE_SCRIPT.replace("Promise.resolve(vm.runInContext", DIALOG + "\nPromise.resolve(vm.runInContext", 1)


def run(body):
    result = run_node(SCRIPT, STATIC, body)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_export_is_a_single_file_with_the_latest_settings_and_no_native_payload():
    out = run("""
      const result=await refuse(manual, failure('b'));
      const opened=dialog.open, focused=document.activeElement===$('lut-recovery-keep');
      action('export');
      const text=$('lut-recovery-status').textContent;
      action('keep');
      return {result, opened,focused,text,downloads,nonces,closed:!dialog.open,
              released:!lutRecovery && !$('lut-recovery-export').onclick};
    """)
    assert out["result"] == {
        "ok": False,
        "error": "a: Source changed (HTTP 409); b: Source changed (HTTP 409)",
        "lutRecovery": True,
    }
    assert out["opened"] and out["focused"] and out["closed"] and out["released"]
    assert out["nonces"] == [] and "Recover LUTs" in out["text"]
    download, = out["downloads"]
    assert download["filename"] == "unsaved-luts.json" and download["type"] == "application/json"
    assert download["data"]["format"] == "nd2wsi-lut-recovery/1"
    a, b = download["data"]["slides"]
    assert a["name"] == "a" and b["name"] == "b"
    assert a["source"] == "a" * 64 and a["selection"]["z"] == 0 and a["seriesIndex"] == 0
    assert a["luts"] == [{"lo": 4831, "hi": 9892, "gamma": 1.25, "color": "00FF00"}]


def test_retry_requests_new_native_checks_for_all_panes_without_discard():
    out = run("""
      await refuse();
      await action('retry');
      const id=retried(), pending=window.nd2wsiPrepareForUpdate(id);
      const sent=messages.filter(m=>m.nd2wsi==='prepare-quit' && m.requestId===id);
      sendReady('a',id); sendReady('b',id);
      return {sent,nonces,result:await pending,closed:!dialog.open};
    """)
    assert out["closed"] and len(out["nonces"]) == 1 and len(out["nonces"][0]) == 32
    assert [m["to"] for m in out["sent"]] == ["a", "b"]
    assert all(m["manualClose"] and "discardLut" not in m for m in out["sent"])
    assert out["result"] == {"ok": True, "panes": 2}


@pytest.mark.parametrize("next_request", ["retried()", "manual", "'sparkle'", "'tab-close-x'"])
def test_discard_requires_second_confirmation_and_binds_one_request_to_one_failed_revision(next_request):
    out = run("""
      await refuse();
      action('discard');
      const before=nonces.length, safeFocus=document.activeElement===$('lut-recovery-keep');
      await action('confirm');
      const id=NEXT, pending=window.nd2wsiPrepareForUpdate(id);
      const sent=messages.filter(m=>m.nd2wsi==='prepare-quit').slice(-2);
      sendReady('a',id); sendReady('b',id,{ok:false,error:'annotation conflict'});
      const result=await pending; window.nd2wsiCancelUpdate(id);
      window.nd2wsiPrepareForUpdate(retried());
      return {before,safeFocus,sent,result,repeat:messages.slice(-2)};
    """.replace("NEXT", next_request))
    assert out["before"] == 0 and out["safeFocus"]
    a, b = out["sent"]
    if next_request == "retried()":
        assert a["discardLut"] == {"revision": 5, "paneInstanceId": "pane-a"}
    else:
        assert "discardLut" not in a
    assert "discardLut" not in b and all("discardLut" not in m for m in out["repeat"])
    assert out["result"] == {"ok": False, "error": "b: annotation conflict"}


def test_mixed_failures_block_discard_and_preserve_an_export_on_download_failure():
    out = run("""
      await refuse(manual,{ok:false,error:'resolve annotation conflict'});
      const hidden=$('lut-recovery-discard').hidden;
      downloadError=true; action('export');
      const err=$('lut-recovery-status').textContent;
      downloadError=false; action('export');
      return {hidden,err,open:dialog.open,total:downloads[0].data.slides.length,nonces};
    """)
    assert out["hidden"] and out["open"] and out["total"] == 1
    assert "Could not start" in out["err"] and out["nonces"] == []


def test_busy_or_expired_retry_never_leaves_a_discard_authorization():
    out = run("""
      await refuse(); nativeAccepts=false; action('discard'); await action('confirm');
      const afterBusy=dialog.open && !lutRecovery.discard;
      nativeAccepts=true; action('discard'); await action('confirm'); runTimers(8000);
      const expired=dialog.open && !lutRecovery.discard;
      window.nd2wsiPrepareForUpdate(retried());
      return {afterBusy,expired,sent:messages.slice(-2)};
    """)
    assert out["afterBusy"] and out["expired"]
    assert all("discardLut" not in m for m in out["sent"])


@pytest.mark.parametrize("request_id", ["sparkle", "tab-close-x"])
def test_non_manual_preparation_never_opens_discard_ui(request_id):
    out = run("""
      const result=await refuse('REQUEST_ID');
      return {result,open:dialog.open,nonces};
    """.replace("REQUEST_ID", request_id))
    assert not out["result"]["ok"] and "lutRecovery" not in out["result"]
    assert not out["open"] and out["nonces"] == []


def test_timeout_cannot_mask_a_known_failure_or_offer_discard():
    out = run("""
      const pending=window.nd2wsiPrepareForUpdate(manual);
      sendReady('a',manual,failure('a'));
      runTimers(8000);
      const result=await pending;
      window.nd2wsiCancelUpdate(manual);
      sendReady('b',manual);
      const hidden=$('lut-recovery-discard').hidden;
      action('export');
      return {result,hidden,total:downloads[0].data.slides.length};
    """)
    assert out["result"] == {
        "ok": False,
        "error": "a: Source changed (HTTP 409); b: Save confirmation timed out.",
        "lutRecovery": True,
    }
    assert out["hidden"] and out["total"] == 1


def test_changed_revision_during_discard_requires_a_full_retry_before_export_or_discard():
    out = run("""
      await refuse(manual, failure('b'));
      action('discard'); await action('confirm');
      const stale={...failure('b'),revision:6};
      await refuse(retried(),stale,{ok:true});
      const blocked=$('lut-recovery-export').hidden && $('lut-recovery-discard').hidden;
      const notice=$('lut-recovery-status').textContent;
      await action('retry');
      await refuse(retried(),stale);
      const sent=messages.filter(m=>m.nd2wsi==='prepare-quit').slice(-2);
      action('export');
      return {blocked,notice,sent,total:downloads[0].data.slides.length,
              refreshed:!$('lut-recovery-discard').hidden};
    """)
    assert out["blocked"] and "Retry saves" in out["notice"]
    assert all("discardLut" not in m for m in out["sent"])
    assert out["refreshed"] and out["total"] == 2
