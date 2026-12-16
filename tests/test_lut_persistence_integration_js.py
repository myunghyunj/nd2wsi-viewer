"""Production startup precedence and effective LUT persistence wiring."""
import json
from pathlib import Path

import pytest
from node_host import run_node

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi/static"


@pytest.mark.parametrize("saved,handoff,expected,changed", [
    (None, None, [True, True], 0),
    ([{"lo": 0, "hi": 100, "gamma": 1}] * 2, None, [False, False], 0),
    ([{"lo": 1, "hi": 90, "gamma": .5}] * 2,
     [{"lo": 2, "hi": 80, "gamma": .75}] * 2, [False, False], 1),
    (None, [{"lo": 2, "hi": 80, "gamma": 8}] * 2, [False, False], 0),
])
def test_startup_restores_before_auto_and_explicit_handoff_wins(saved, handoff, expected, changed):
    script = r"""
const fs=require('fs'),vm=require('vm');
const source=fs.readFileSync(process.argv[1]+'/app.js','utf8');
const [saved,handoff]=JSON.parse(process.argv[2]);
const state={info:{name:'same.nd2',dtype:'uint16',channels:[{},{}]},luts:[null,null]};
let changed=0, disposed=0, pagehide;
const controller={load:async()=>saved,changed:()=>changed++,dispose:()=>disposed++};
const window={Nd2LutPersistence:{createController:()=>controller},
  Nd2LutTransfer:require(process.argv[1]+'/lut-transfer-v1.js'),
  Nd2ViewState:{applyDisplay:(target,display)=>target.luts=display},
  parent:{pywebview:{api:{initial_view_state:async()=>handoff}}},
  addEventListener:(kind,callback)=>{if(kind==='pagehide')pagehide=callback;}};
const context=vm.createContext({state,window,currentSlideSid:()=> 'slide',showToast(){}});
vm.runInContext(source.slice(source.indexOf('async function initializeDisplayLuts('),
 source.indexOf('function acceptLutHistograms(')),context);
context.initializeDisplayLuts().then(()=>{
 pagehide(); process.stdout.write(JSON.stringify({luts:state.luts,pending:state.lutAutoPending,changed,disposed}));
}).catch(error=>{console.error(error);process.exitCode=1;});
"""
    result = run_node(script, STATIC, json.dumps([saved, handoff]), check=True)
    out = json.loads(result.stdout)
    assert out == {"luts": handoff or saved or [None, None], "pending": expected,
                   "changed": changed, "disposed": 1}


def test_persistence_dependency_is_loaded_before_the_viewer():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert html.index('lut-transfer-v1.js') < html.index('lut-persistence-v1.js') < html.index('static/app.js')


def test_manual_close_can_skip_only_the_confirmed_lut_revision_after_annotations():
    script = r"""
const fs=require('fs');
const source=fs.readFileSync(process.argv[1]+'/app.js','utf8');
const {createController}=require(process.argv[1]+'/lut-persistence-v1.js');
const run=async()=>{
  const replies=[], handlers={}, origin="http://qa.invalid";
  const parent={postMessage: data => replies.push(data)};
  const window={parent,addEventListener:(kind,handler)=>{handlers[kind]=handler}};
  const state={viewportRelay:{commandGate:{paneInstanceId:'pane-A'}}};
  let blocked=false, writes=0, lo=10;
  const controller=state.lutPersistence=createController({
    info:{width:103,height:207,source_identity:'a'.repeat(64),
          dtype:'uint16',channels:[{label:'A',window:{start:0,end:255}}]},
    readLuts:()=>[{lo,hi:100,gamma:1}],
    fetch:async(_,init)=>{
      if(init.method!=='POST')return {ok:true,json:async()=>({ok:true,available:true,settings:null})};
      writes++;
      return {status:507,ok:false,json:async()=>({code:'disk_full',error:'secret'})};
    },
    setTimeout:()=>1,clearTimeout:()=>{},
  });
  const env={state,window,location:{origin},currentSlideSid:()=>'slide',VIEWPORT_PROTOCOL_VERSION:2,
    $:()=>({hidden:true}),updateAnnotationRecoveryNotice(){},
    annotationStore:{async flushForUpdate(){if(blocked)throw Error('annotation conflict')}}};
  const pane=source.slice(source.indexOf('async function flushAnnotationsForUpdate('),
                         source.indexOf('function loadAnnotations('));
  const relay=source.slice(source.indexOf('function wireCompareRelay() {'),
                           source.indexOf('  for (const kind of ["pointerdown", "keydown", "beforeinput"])'));
  new Function(...Object.keys(env),pane+relay+'\n}\nwireCompareRelay();')(...Object.values(env));
  const send=data=>handlers.message({data:{version:2,...data},origin,source:parent});
  await controller.load();controller.changed();
  const attempt=async(requestId,manualClose,discardLut)=>{
    const before=replies.length;
    send({nd2wsi:'prepare-quit',requestId,manualClose,discardLut});
    for(let i=0;i<80 && replies.length===before;i++)await Promise.resolve();
    if(replies.length!==before+1)throw Error('missing reply');
    send({nd2wsi:'cancel-quit',requestId});
    return replies[before];
  };
  const first=await attempt('first',true);
  const token={paneInstanceId:first.paneInstanceId,revision:first.revision};
  const update=await attempt('update',false,token);
  const otherPane=await attempt('other',true,{...token,paneInstanceId:'pane-B'});
  lo=11;controller.changed();
  const stale=await attempt('stale',true,token);
  const current={...token,revision:stale.revision};
  blocked=true;
  const annotation=await attempt('annotation',true,current);
  blocked=false;
  const refreshed=await attempt('retry',true);
  const before=writes, confirmed=await attempt('confirmed',true,current);
  const after=writes, pending=controller.isDirty();
  const replay=await attempt('replay',true,current);
  return {first,otherPane:otherPane.ok,update:update.ok,stale:stale.snapshot.luts[0].lo,
    annotation,refreshed:refreshed.ok,confirmed:confirmed.ok,before,after,pending,replay:replay.ok,
    unlocked:!state.quitPreparing};
};
run().then(out=>process.stdout.write(JSON.stringify(out))).catch(e=>{console.error(e);process.exitCode=1});
"""
    out = json.loads(run_node(script, STATIC, check=True).stdout)
    first = out["first"]
    assert first["failureKind"] == "lut" and first["status"] == 507 and first["code"] == "disk_full"
    assert first["revision"] == 1 and first["paneInstanceId"] == "pane-A"
    assert first["snapshot"]["luts"][0]["lo"] == 10 and "secret" not in json.dumps(out)
    assert not out["update"] and not out["otherPane"] and out["stale"] == 11
    assert out["annotation"]["error"] == "annotation conflict" and "failureKind" not in out["annotation"]
    assert not out["refreshed"] and out["confirmed"] and out["before"] == out["after"] == 5
    assert out["pending"] and out["unlocked"] and not out["replay"]
