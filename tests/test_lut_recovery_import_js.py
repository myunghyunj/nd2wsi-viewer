"""Import an exported LUT bundle only after verifying every channel and the active pane."""

from pathlib import Path

from node_host import run_node

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi" / "static"


def test_recovery_import_requires_explicit_action_and_compatible_slide():
    script = r"""
const fs = require("fs"), path = require("path"), root = process.argv[1];
const app = fs.readFileSync(path.join(root, "app.js"), "utf8");
const transfer = require(path.join(root, "lut-transfer-v1.js"));
async function checkRecovery(app, transfer) {
  const nodes = {};
  const el = id => nodes[id] ??= { click() {}, hidden: true };
  const source = "a".repeat(64);
  const info = {source_identity:source, width:2301, height:1805, dtype:"uint16", seriesIndex:2,
    selection:{t:1,p:0,z:"mid",z_resolved:4},
    channels:["A","B"].map((label,i)=>({label,metadataColor:i?"0000FF":"00FF00",
      window:{min:0,max:65535,start:1,end:5000}}))};
  const calls=[],status=[];
  const state={info, viewportRelay:{}, lutWidgets:[0,1].map(i=>({setLut(v){calls.push([i,v]);}}))};
  const a=app.indexOf("function recoveredLutPlan("), b=app.indexOf("function wireViewBookmarks()",a);
  let owner="pane-a";
  const wire = new Function("window", "$", "state", "frameImageReady", "activeFrameContext",
    "setChannelColor", "applyLuts", "bookmarkStatus", app.slice(a,b)+"\nreturn wireLutRecovery;");
  const bind=wire({Nd2LutTransfer:transfer},el,state,()=>true,()=>({key:owner}),
    (i,c)=>calls.push([i,c]),{flush:()=>calls.push("flush")},value=>status.push(value));
  bind();
  const sample={format:"nd2wsi-lut-settings/1",source,seriesIndex:2,dimensions:[2301,1805],
    selection:{t:1,p:0,z:4},labels:["A","B"],dtype:"uint16",
    luts:[{lo:107.125,hi:500,gamma:1.25,color:"ABCDEF"},{lo:50,hi:240,gamma:1}]};
  const file=el("lut-recovery-file"),apply=el("lut-recovery-apply");
  async function choose(slides, size=500) {
    file.files=[{size,text:async()=>JSON.stringify({format:"nd2wsi-lut-recovery/1",slides})}];
    await file.onchange();
  }
  const assert=(ok,msg)=>{if(!ok)throw Error(msg+" "+status.at(-1));};
  const other={...sample,source:"b".repeat(64)};
  await choose([other,sample]);
  assert(!calls.length&&!apply.hidden,"Loading a file must only preview");
  apply.onclick();
  assert(calls.length===5 && calls[0][1].lo===107.125 && calls[0][1].gamma===1.25 &&
    calls[1][1]==="ABCDEF" && calls[3][1]==="0000FF" && calls.at(-1)==="flush","Incomplete restore");
  calls.length=0;
  for(const change of [{source:null},{source:other.source},{seriesIndex:0},{selection:{t:2,p:0,z:4}},
    {dtype:"uint8"},{labels:["B","A"]},{dimensions:[999,1805]},{format:"x"},
    {luts:sample.luts.slice(1)},...[{gamma:6},{hi:50},{hi:50.1},{color:"#aa0011"},{foo:42}].map(p=>
      ({luts:[sample.luts[0],{...sample.luts[1],...p}]}))]) {
    await choose([{...sample,...change}]);
    assert(apply.hidden,"Accepted bad entry: "+JSON.stringify(change));
  }
  await choose([sample,sample]);assert(apply.hidden,"Ambiguous");
  await choose([sample],17*1024*1024);assert(apply.hidden,"Oversized");
  await choose([sample]);owner="another";apply.onclick();
  await choose([sample]);state.quitPreparing=true;apply.onclick();
  state.quitPreparing=false;
  await choose([sample]);state.info.source_identity=other.source;apply.onclick();
  assert(!calls.length,"An invalid, stale or mismatched import edited a channel");
}
checkRecovery(app, transfer).catch(err => { console.error(err); process.exitCode=1; });
"""
    run_node(script, STATIC, check=True)


def test_nine_slides_retry_and_round_trip_after_two_refusals():
    script = r"""
const fs=require('fs'),path=require('path'),root=process.argv[1];
const js=name=>fs.readFileSync(path.join(root,name),'utf8');
const mod=name=>require(path.join(root,name));
async function roundTrip(app, shell, transfer, persistence, Blob) {
  // Run the production pane, shell export and recovery matcher on distinct,
  // synthetic per-slide settings. No native window or filesystem is involved.
  const cut=(src,from,to)=> {
    const i=src.indexOf(from), j=src.indexOf(to,i);
    if(i<0||j<=i) throw Error(from);
    return src.slice(i,j);
  };
  const check=(ok,msg)=>{if(!ok)throw Error(msg)};
  const panes=[],frames=new Map(), failures=new Map();
  let bundle;
  for (let i=0;i<9;i++) {
    const sid="s"+i, info={dtype:"uint16",width:100+i,height:200,source_identity:String(i).repeat(64),
      selection:{t:0,p:0,z:"mid",z_resolved:0},channels:["green","red"].map(label=>({
        label, color:"FFFFFF",metadataColor:"FFFFFF",window:{start:1,end:200,min:0,max:65535}}))};
    const values=[{lo:7+i+.25,hi:222,gamma:1.25,color:"AA3322"},{lo:5,hi:99,gamma:1}];
    const pane={sid,info,values,writes:0,blocked:i<3};
    const controller=persistence.createController({info,readLuts:()=>values,setTimeout:()=>1,clearTimeout:()=>{},
      fetch:async(_,opts)=>{
        if(opts.method!=="POST")return {ok:true,json:async()=>({ok:true,available:true,settings:null})};
        pane.writes++;
        if(pane.blocked) return {ok:false,status:[409,507,503][i],
          json:async()=>({code:["source_changed","disk_full","lock_timeout"][i],error:"private metadata"})};
        pane.saved=JSON.parse(opts.body);return {ok:true,json:async()=>({ok:true})};
      }});
    await controller.load();
    controller.changed();
    values[0].lo+=.5;
    controller.changed();
    const state={lutPersistence:controller,viewportRelay:{commandGate:{paneInstanceId:"id-"+sid}}};
    const env={state,window:{parent:{postMessage:r=>{pane.reply=r}}},currentSlideSid:()=>sid,
      location:{origin:"http://test.invalid"},VIEWPORT_PROTOCOL_VERSION:2,$:()=>({hidden:true}),
      annotationStore:{flushForUpdate:async()=>{}},updateAnnotationRecoveryNotice:()=>{}};
    const fns=cut(app,"async function flushAnnotationsForUpdate(","function loadAnnotations(");
    pane.api=new Function(...Object.keys(env),fns+"\nreturn {acknowledgeUpdatePreparation,cancelUpdatePreparation};")(...Object.values(env));
    frames.set(sid,{contentWindow:{downloadJsonFile:data=>{bundle=JSON.parse(JSON.stringify(data))}}});
    panes.push(pane);
  }
  for (const id of ["manual-close-a","manual-close-b"]) {
    failures.clear();
    for(const pane of panes) {
      await pane.api.acknowledgeUpdatePreparation(id);
      check(pane.reply.ok===!pane.blocked,"Wrong pane failed");
      if(!pane.reply.ok)failures.set(pane.sid,{...pane.reply,name:pane.sid});
      pane.api.cancelUpdatePreparation(id);
    }
    check(failures.size===3,"Expected three failed tabs");
  }
  const rec={failures}, status={};
  const exportSrc=cut(shell,"function exportLutRecovery(","async function retryLutClose(");
  new Function("lutRecovery","frames","$","Blob",exportSrc+"\nexportLutRecovery(lutRecovery);")(rec,frames,()=>status,Blob);
  check(bundle?.slides.length===3&&!JSON.stringify(bundle).includes("private metadata"),"Export integrity");
  const plan=new Function("window",cut(app,"function recoveredLutPlan(","function wireLutRecovery(")+"\nreturn recoveredLutPlan;")({Nd2LutTransfer:transfer});
  for (const [i,pane] of panes.entries()) {
    if(pane.blocked) {
      const next=plan(bundle,pane.info);
      check(next[0].lo===pane.values[0].lo && next[0].color===pane.values[0].color &&
        next[0].gamma===pane.values[0].gamma && next[1].hi===99,"Recovery round trip");
      pane.blocked=false;
    }
    await pane.api.acknowledgeUpdatePreparation("manual-close-c");
    check(pane.reply.ok&&pane.saved.luts[0].lo===pane.values[0].lo,"Save retry");
    check(pane.writes===(i<3?3:1),"Rewrote an acknowledged pane");
  }
}
roundTrip(js("app.js"), js("shell-v1.js"), mod("lut-transfer-v1.js"),
  mod("lut-persistence-v1.js"), require("buffer").Blob).catch(err => {console.error(err); process.exitCode=1;});
"""
    run_node(script, STATIC, check=True)
