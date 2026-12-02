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
  spatialImageReady:()=>true,normalizedRotation:x=>x,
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
