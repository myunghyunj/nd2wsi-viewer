"""Save and restore named views using the pane's actual handlers and bookmark schema."""

import json
from pathlib import Path

from node_host import run_node

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi" / "static"


def test_view_bookmark_save_restore_and_identity_guards():
    script = r"""
const fs=require('fs'),vm=require('vm'),path=require('path'),root=process.argv[1];
const api=require(path.join(root,'view-bookmarks-v1.js'));
const src=fs.readFileSync(path.join(root,'app.js'),'utf8');
const section=(a,b)=>src.slice(src.indexOf(a),src.indexOf(b,src.indexOf(a)));
const info={width:640,height:400,source_identity:'acquisition-a',generation:'scene-1v1',
  levels:[{path:'0',downsample:1,width:640,height:400}],pixelSizeUm:[.5,.4],
  seriesCount:2,seriesIndex:1,plate:{P:2,T:4,Z:5}};
const frame={p:1,t:2,z:3}, calls=[], downloads=[], nodes=new Map();
const el=id=>{if(!nodes.has(id))nodes.set(id,{value:'',click(){},focus(){}});return nodes.get(id);};
el('bookmark-name').value='Site 2 margin';
const viewport={getCenter:()=>({x:0.2,y:.3}),viewportToImageCoordinates:()=>({x:200,y:30}),
  getRotation:()=>90,getFlip:()=>true,getZoom:()=>1,viewportToImageZoom:()=>2.5,
  imageToViewportZoom:v=>v*2,imageToViewportCoordinates:p=>p,
  zoomTo:(value,now,immediate)=>calls.push(['zoom',value,immediate]),
  panTo:(p,immediate)=>calls.push(['center',p.x,p.y,immediate])};
const state={info,viewer:{viewport},plate:frame,viewportRelay:{}};
const win={Nd2ViewBookmarks:api,Nd2LutTransfer:require(path.join(root,'lut-transfer-v1.js'))};win.parent={};
const lutCalls=[];const c=vm.createContext({window:win,state,Date,JSON,setTimeout,$:el,showToast(){},applyLuts:{flush(){lutCalls.push('flush');}},
  safeFilenamePart:x=>x,activeFrameParams:()=>({...frame}),activeFrameContext:()=>({key:'frame-'+frame.p+frame.t+frame.z}),
  frameImageReady:()=>true,normalizedRotation:x=>x,
  OpenSeadragon:{Point:function(x,y){this.x=x;this.y=y;}},
  downloadJsonFile:(data,name)=>downloads.push({data:JSON.parse(JSON.stringify(data)),name}),
  pausePlatePlayback:()=>calls.push(['pause']),
  setPlateFocus:p=>{frame.p=p;state.plate.focus=p;},setPlateT:t=>{frame.t=t;},setPlateZ:z=>{frame.z=z;},
  applyDesiredDisplayTransform:()=>calls.push(['orientation',state.viewportRelay.displayRotation,state.viewportRelay.displayFlipped]),
  selectScene:async(s,b)=>{calls.push(['switch',s,b.name]);return true;}});
vm.runInContext(section('let bookmarkRequest =','function annotationFeature(')+'\nwireViewBookmarks();',c);
(async()=>{
 el('bookmark-save').onclick();const {data,name}=downloads[0];
 const restore=async(doc)=>{el('bookmark-file').files=[{size:300,text:async()=>JSON.stringify(doc)}];
   await el('bookmark-file').onchange();return el('bookmark-status').textContent;};
 frame.p=0;frame.t=0;frame.z=0;
 const success=await restore(data), restored={...frame};
 const before=calls.length;
 const stale=await restore({...data,width:320});
 const recalibrated=await restore({...data,pixelSizeUm:[.4,.5]});
 info.storage='overview-degraded';const degraded=await restore(data);delete info.storage;
 const originalLevel=info.levels[0];info.levels[0]={...originalLevel,downsample:2};
 const reduced=await restore(data);info.levels[0]=originalLevel;
 const wrong=await restore({...data,sourceIdentity:'acquisition-b'});
 const invalid=await restore({...data,plane:{p:1,t:2,z:15}});
 state.viewportRelay.compare={enabled:true};const compare=await restore(data);
 const noChange=before===calls.length;state.viewportRelay.compare.enabled=false;
 info.generation='replacement-equivalent-cache';const equivalent=await restore(data);
 state.info={...info,seriesIndex:0,generation:'scene-0v1'};await restore(data);
 const delivered=[];api.queue('target',data);const post=(sid,msg)=>{delivered.push([sid,msg.bookmark.name]);return true;};
 api.deliver('other',true,post,2);api.deliver('target',false,post,2);
 api.deliver('target',true,post,2);api.deliver('target',true,post,2);
 const slide={source_identity:'single',generation:'abc',width:640,height:400,levels:info.levels,selection:{t:2,p:0,z:'mid',z_resolved:4}};
 const fixed=api.capture('fixed',slide,null,viewport);
 state.info=info;info.dtype='uint16';info.channels=[{label:'FITC',window:{start:0,end:1000}}];
 state.luts=[{lo:2,hi:132,gamma:.7}];state.lutWidgets=[{setLut:lut=>lutCalls.push(lut)}];
 el('bookmark-include-luts').checked=true;el('bookmark-save').onclick();
 const withLuts=downloads.at(-1).data, namedLut=withLuts.luts.channels[0];
 await restore(withLuts);const appliedOnRestore=lutCalls.length;
 el('bookmark-apply-luts').onclick();const applied=lutCalls.slice();
 await restore({...withLuts,luts:{...withLuts.luts,channels:[{...namedLut,label:'other'}]}});
 el('bookmark-apply-luts').onclick();const rejectedLut=el('bookmark-status').textContent;
 console.log(JSON.stringify({data,name,calls:calls.slice(0,9),appliedOnRestore,applied,rejectedLut,allLutCalls:lutCalls,namedLut,restored,success,wrong,stale,invalid,compare,recalibrated,degraded,reduced,equivalent,noChange,delivered,fixedPlane:fixed.plane}));
})().catch(e=>{console.error(e);process.exit(1);});
"""
    result = run_node(script, STATIC, check=True)
    out = json.loads(result.stdout)
    assert out["name"] == "Site 2 margin.view.json" and "luts" not in out["data"]
    assert out["appliedOnRestore"] == 0
    assert out["applied"] == out["allLutCalls"] == [{"lo": 2, "hi": 132, "gamma": .7}, "flush"]
    assert "unique name" in out["rejectedLut"] and out["namedLut"]["label"] == "FITC"
    assert out["data"]["seriesIndex"] == 1 and out["data"]["plane"] == {"t": 2, "p": 1, "z": 3}
    assert out["restored"] == {"t": 2, "p": 1, "z": 3, "focus": 1}
    camera = [["pause"], ["orientation", 90, True], ["zoom", 5, True], ["center", 200, 30, True]]
    assert out["calls"] == camera * 2 + [["switch", 1, "Site 2 margin"]]
    assert "calibration" in out["recalibrated"] and "native-resolution" in out["degraded"]
    assert "native-resolution" in out["reduced"] and out["equivalent"] == out["success"]
    assert out["success"] == "Restored view: Site 2 margin"
    assert out["noChange"] and "changed" in out["stale"] and "matching acquisition" in out["wrong"]
    assert "plane is unavailable" in out["invalid"] and "independent" in out["compare"]
    assert out["delivered"] == [["target", "Site 2 margin"]]
    assert out["fixedPlane"] == {"t": 2, "p": 0, "z": 4}


def test_cross_scene_restore_checks_destination_before_forwarding_and_waits_for_ready_pane():
    script = r"""
const fs=require('fs'),vm=require('vm'),path=require('path'),root=process.argv[1];
const bookmarks=require(path.join(root,'view-bookmarks-v1.js'));
const fn=(src,start,end)=>src.slice(src.indexOf(start),src.indexOf(end,src.indexOf(start)));
const app=fs.readFileSync(path.join(root,'app.js'),'utf8'),shell=fs.readFileSync(path.join(root,'shell-v1.js'),'utf8');
const dest={source_identity:'correct',generation:'rebuilt',width:30,height:40,levels:[{path:'0',width:30,height:40,downsample:1}],
  seriesIndex:1,seriesCount:2,plate:{P:1,T:1,Z:2}};
const b={format:'nd2wsi-view-bookmark/1',name:'second scene',sourceIdentity:'correct',generation:'old original',
  coordinateSpace:'level-0-pixels',pixelSizeUm:null,width:30,height:40,seriesIndex:1,plane:{p:0,t:0,z:1},
  center:[3,8],rotation:0,flipped:true,zoom:1};
const paneMessages=[], delivered=[], requests=[];
const state={info:{...dest,seriesIndex:0},sceneSwitching:false}, dummy={hidden:true};
const window={Nd2ViewBookmarks:bookmarks,parent:{postMessage:m=>paneMessages.push(m)}};
const context=vm.createContext({window,state,$:()=>dummy,location:{origin:'http://example.test'},
 renderScenePicker(){},setScenePickerOpen(){},currentSlideSid:()=> 'old',resolveSceneUrl:r=>r.url,
 VIEWPORT_PROTOCOL_VERSION:2,showToast(){},
 fetch:async url=>{requests.push(url);return {ok:true,json:async()=>url==='api/select-scene'?
 {sid:'new',url:'/s/new/'}:dest};}});
vm.runInContext(fn(app,'async function selectScene(', 'function renderScenePicker('),context);
(async()=>{
 const rejected=await context.selectScene(1,{...b,sourceIdentity:'other'});
 const clean=paneMessages.length===0;
 const ok=await context.selectScene(1,b);
 const readyFrames=new Set(), slides=[{sid:'old'},{sid:'new'}], post=(sid,message)=>{delivered.push(message);return true;};
 const c=vm.createContext({window:{Nd2ViewBookmarks:bookmarks},quitPreparation:false,slides,readyFrames,
    frames:new Map(),fetch:async()=>({ok:true,json:async()=>({slides})}),
    refresh:async(sid,prepare)=>{prepare();bookmarks.deliver(sid,readyFrames.has(sid),post,2);}});
 vm.runInContext(fn(shell,'function receiveSceneSelected(', 'function orientationShortcut('),c);
 c.receiveSceneSelected('old',paneMessages[0]);
 await new Promise(resolve=>setImmediate(resolve));
 const early=delivered.length;readyFrames.add('new');bookmarks.deliver('new',true,post,2);bookmarks.deliver('new',true,post,2);
 console.log(JSON.stringify({rejected,clean,ok,early,requests,forwarded:paneMessages[0].bookmark.name,
   delivered:delivered.map(m=>[m.nd2wsi,m.sid,m.bookmark.name,m.version])}));
})().catch(e=>{console.error(e);process.exit(1);});
"""
    out = json.loads(run_node(script, STATIC, check=True).stdout)
    assert out["rejected"] is False and out["clean"] and out["ok"] and out["early"] == 0
    assert out["requests"] == ["api/select-scene", "/s/new/api/info"] * 2
    assert out["forwarded"] == "second scene"
    assert out["delivered"] == [["restore-bookmark", "new", "second scene", 2]]


def test_scene_restore_survives_overlapping_refresh_and_respects_later_tab_selection():
    script = r"""
const fs = require("fs"), path = require("path"), root = process.argv[1];
const shell = fs.readFileSync(path.join(root,"shell-v1.js"),"utf8");
const bookmarks = require(path.join(root,"view-bookmarks-v1.js"));
(async () => {
const cut = (source, start, end) => source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
const refresh = cut(shell, "function refresh(", "function openMany(");
const receive = cut(shell, "function receiveSceneSelected(", "function orientationShortcut(");
const saved = {format:"nd2wsi-view-bookmark/1", name:"saved", sourceIdentity:"a", generation:"g", seriesIndex:1,
  coordinateSpace:"level-0-pixels", pixelSizeUm:null, width:8, height:8, plane:{t:0,p:0,z:0},
  center:[2,2], zoom:3, rotation:90, flipped:true};

async function scenario(action) {
  const pending = [], selected = [], delivered = [], errors = [], rejections = [];
  const fetch = async (url, options) => {
    if (url === "api/close") return {ok:action !== "refused", status:400, json:async()=>({error:"Export in progress"})};
    return new Promise(resolve => pending.push(resolve));
  };
  const waitForFetch = async () => {
    for (let n=0; !pending.length && n<30; n++) await Promise.resolve();
    if (!pending.length) throw new Error("Expected a pending slide list request");
    return pending.shift();
  };
  const response = (...sids) => ({ok:true,json:async()=>({slides:sids.map(sid=>({sid}))})});
  const shellApi = Function("fetch","window","record","postToSlide","showError", `
    let active="old", slides=[{sid:"old"},{sid:"other"}];
    const frames=new Map(), quitPreparation=false, compare={mru:[]}, pairPicker={open:false}, VIEWPORT_PROTOCOL_VERSION=2;
    const activate=sid=>{active=sid;record(sid)};
    const broadcastTabShortcutState=()=>{}, applyFrameLayout=()=>{}, updateCompareControls=()=>{}, render=()=>{};
    ${refresh}
    ${receive}
    return {receiveSceneSelected,refresh,activate};
  `)(fetch,{Nd2ViewBookmarks:bookmarks},sid=>{
    selected.push(sid);
    bookmarks.deliver(sid,true,(target,message)=>{delivered.push(message.bookmark.name);return true},2);
  },(sid,message)=>rejections.push([sid,message.nd2wsi]),message=>errors.push(message));
  bookmarks.discard("dest");
  shellApi.receiveSceneSelected("old",{sid:"dest",bookmark:saved});
  (await waitForFetch())(response("old","dest","other"));
  if (action !== "refused") {
    const first = await waitForFetch();
    if (action === "superseded") {
      const other = shellApi.refresh("other");
      (await waitForFetch())(response("dest","other"));
      await other;
    } else {
      shellApi.activate("other");
    }
    first(response("dest","other"));
  }
  for (let n=0;n<30;n++) await Promise.resolve();
  const before = [...selected];
  shellApi.activate("dest"); shellApi.activate("dest");
  return {before, delivered, rejections, errors};
}
const results={}; for (const name of ["superseded","changed_tab","refused"]) results[name]=await scenario(name); return results;
})().then(out => console.log(JSON.stringify(out))).catch(err => {console.error(err);process.exit(1);});
"""
    results = json.loads(run_node(script, STATIC, check=True).stdout)
    for action in ("superseded", "changed_tab"):
        assert results[action] == {"before": ["other"], "delivered": ["saved"], "rejections": [], "errors": []}
    assert results["refused"] == {
        "before": [], "delivered": [], "rejections": [["old", "scene-select-rejected"]],
        "errors": ["Could not switch series: Export in progress"],
    }


def test_download_json_file_stages_http_attachment_for_native_webview_instead_of_blob_url():
    script = r"""
const fs = require("fs"), vm = require("vm"), path = require("path"), root = process.argv[1];
const src = fs.readFileSync(path.join(root, "app.js"), "utf8");
const fn = src.slice(src.indexOf("function downloadJsonFile("), src.indexOf("let bookmarkRequest ="));
const posts = [], clicks = [], toasts = [];
const statusNode = { textContent: "" };
let shouldFail = false;
const ctx = vm.createContext({
  Blob,
  URL,
  JSON,
  Promise,
  state: { info: { window: { role: "agent", id: "cb9169abcdef0123456789" } } },
  location: {
    protocol: "http:",
    origin: "http://127.0.0.1:51234",
    pathname: "/tok123/s/slide1/",
    href: "http://127.0.0.1:51234/tok123/s/slide1/",
  },
  fetch: async (url, init) => {
    posts.push({ url, body: JSON.parse(init.body) });
    if (shouldFail) {
      return { ok: false, status: 400, json: async () => ({ error: "disk full" }) };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        filename: JSON.parse(init.body).filename,
        download_url: "api/json-export/download?token=abc_token_1234567890",
      }),
    };
  },
  document: {
    createElement: () => ({
      href: "",
      download: "",
      click() { clicks.push({ href: this.href, download: this.download }); },
      remove() {},
    }),
    body: { append() {} },
  },
  $: (id) => (id === "bookmark-status" ? statusNode : null),
  showToast: (m) => toasts.push(m),
  setTimeout: () => { throw new Error("blob URL fallback should not run over http:"); },
});
vm.runInContext(fn, ctx);
(async () => {
  ctx.downloadJsonFile({ format: "nd2wsi-view-bookmark/1", name: "QA view" }, "QA_view.view.json", "application/json");
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  shouldFail = true;
  ctx.downloadJsonFile({ format: "nd2wsi-view-bookmark/1", name: "Bad" }, "Bad.view.json", "application/json");
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  console.log(JSON.stringify({ posts, clicks, toasts, status: statusNode.textContent }));
})().catch((e) => { console.error(e); process.exit(1); });
"""
    out = json.loads(run_node(script, STATIC, check=True).stdout)
    assert out["posts"][0]["url"] == "api/json-export"
    assert out["posts"][0]["body"]["filename"] == "agent-cb9169abcdef_QA_view.view.json"
    assert out["clicks"] == [
        {
            "href": "http://127.0.0.1:51234/tok123/s/slide1/api/json-export/download?token=abc_token_1234567890",
            "download": "agent-cb9169abcdef_QA_view.view.json",
        }
    ]
    assert "disk full" in out["status"]
    assert any("disk full" in t for t in out["toasts"])
