"""Translucent tracing preserves source rendering and image scale during navigation."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
MODULE = Path(__file__).resolve().parents[1] / "nd2wsi/static/translucent-v1.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


SETUP = r"""
const api = require(process.argv[1]);
const importer = require(require("path").join(require("path").dirname(process.argv[1]),"astromap-import-v1.js"));
const info = {width:1000,height:500,tileSize:256,rgb:false,generation:'original',
  levels:[{width:1000,height:500,path:'0'},{width:501,height:251,path:'1'}]};
const context={version:1,slide_url:'http://localhost:9876/token/s/abc/',
  query:'c=0%2C2&win=10%3A300%3A0.25%2C%2C2%3A150&g=original&t=2&p=4&z=1',
  center:[400,250],zoom:2,rotation:90,flip:true,opacity:.55};
const Point=class {constructor(x,y){this.x=x;this.y=y;}};
function fakeViewer(){
  let width=800,height=500,zoom=2.5,center=new Point(.4,.25),rotation=0,flipped=false;
  const calls=[],handlers={};
  const viewport={
    getContainerSize(){return new Point(width,height);},
    getCenter(){return {...center};},getZoom(){return zoom;},
    viewportToImageZoom(z){return z*width/info.width;},
    imageToViewportZoom(z){return z*info.width/width;},
    imageToViewportCoordinates(x,y){return typeof x==='object'
      ? new Point(x.x/info.width,x.y/info.width):new Point(x/info.width,y/info.width);},
    viewportToImageCoordinates(point){return new Point(point.x*info.width,point.y*info.width);},
    viewerElementToImageCoordinates(point){
      const scale=zoom*width/info.width,angle=rotation*Math.PI/180;
      const dx=point.x-width/2,dy=point.y-height/2;
      return new Point(center.x*info.width+(dx*Math.cos(angle)+dy*Math.sin(angle))/scale,
        center.y*info.width+(-dx*Math.sin(angle)+dy*Math.cos(angle))/scale);},
    imageToViewerElementCoordinates(point){
      const scale=zoom*width/info.width,angle=rotation*Math.PI/180;
      const dx=(point.x-center.x*info.width)*scale,dy=(point.y-center.y*info.width)*scale;
      return new Point(width/2+dx*Math.cos(angle)-dy*Math.sin(angle),height/2+dx*Math.sin(angle)+dy*Math.cos(angle));},
    resize(size){width=size.x;height=size.y;zoom=99;center=new Point(99,99);},
    zoomTo(value){zoom=value;calls.push(['zoom',value]);},
    panTo(value){center={...value};calls.push(['pan',center]);},
    setRotation(value){rotation=value;calls.push(['rotate',value]);},getRotation(){return rotation;},
    setFlip(value){flipped=value;calls.push(['flip',value]);},getFlip(){return flipped;},
  };
  return {viewport,calls,handlers,nav:true,addHandler(name,cb){handlers[name]=cb;},
    forceRedraw(){},setMouseNavEnabled(value){this.nav=value;},destroy(){}};
}
function harness({failLock=false,failOpacity=false,opacityResult,initialContext={},bridgeOverrides={},
    infoOverrides={},stored={},blockStorage=false,withBackdrop=false,withWorld=false,
    winOverrides={},docOverrides={},autoOpen=true}={}){
  const elements=new Map();
  function newElement(id){return {id,style:{},dataset:{},attributes:{},children:[],
    listeners:{},clientWidth:800,clientHeight:500,disabled:false,hidden:false,
    addEventListener(name,cb){this.listeners[name]=cb;},
    setAttribute(name,value){this.attributes[name]=value;},
    getAttribute(name){return this.attributes[name]??null;},
    replaceChildren(...children){this.children=children;},
    appendChild(child){this.children=this.children.filter(item=>item!==child);this.children.push(child);return child;},
    get lastElementChild(){return this.children[this.children.length-1];}};}
  function element(id){if(!elements.has(id))elements.set(id,newElement(id));return elements.get(id);}
  const backdropLog={draws:[],clears:[]};
  if(withBackdrop){
    const bd=element('translucent-backdrop');
    bd.hidden=true;bd.width=0;bd.height=0;
    const ctx={
      clearRect(x,y,w,h){backdropLog.clears.push([x,y,w,h]);},
      drawImage(src,x,y){backdropLog.draws.push({width:src.width,height:src.height,x,y});},
    };
    bd.getContext=kind=>kind==='2d'?ctx:null;
  }
  const documentListeners={};
  const doc={getElementById:element,createElementNS(namespace,name){return newElement(name);},
    querySelectorAll(){return [];},addEventListener(name,cb){documentListeners[name]=cb;},...docOverrides};
  const windowListeners={},winListeners=windowListeners,timers=new Map(),intervals=new Map();let timerIndex=0;
  const storage=new Map(Object.entries(stored));
  const blocked=()=>{throw new Error('SecurityError: storage is blocked');};
  const win={innerWidth:800,innerHeight:500,addEventListener(name,fn){windowListeners[name]=fn;},
    localStorage:blockStorage?{getItem:blocked,setItem:blocked,removeItem:blocked}:
      {getItem(k){return storage.has(k)?storage.get(k):null;},
      setItem(k,v){storage.set(k,String(v));},removeItem(k){storage.delete(k);}},
    setTimeout(fn,delay){const id=++timerIndex;timers.set(id,{fn,delay});return id;},
    clearTimeout(id){timers.delete(id);},
    setInterval(fn,delay){const id=++timerIndex;intervals.set(id,{fn,delay});return id;},
    clearInterval(id){intervals.delete(id);},...winOverrides};
  const viewer=fakeViewer();
  let item=null;
  const loaderClears=[];
  if(withBackdrop){
    viewer.drawer={canvas:{width:800,height:500}};
  }
  if(withWorld){
    viewer.imageLoader={clear(){loaderClears.push(true);}};
    item={
      viewer,
      tilesMatrix:{},
      resets:0,
      fullyLoaded:true,
      drawArea:{x:0,y:0,width:800,height:500},
      clip:null,
      reset(){this.resets+=1;},
      getDrawArea(){return this.drawArea;},
      getFullyLoaded(){return this.fullyLoaded;},
      _setFullyLoaded(v){this.fullyLoaded=Boolean(v);},
      getClip(){return this.clip;},
      setClip(c){this.clip=c;},
    };
    viewer.world={getItemAt(i){return i===0?item:null;}};
  }
  let osdOptions;
  const OSD=options=>{osdOptions=options;return viewer;};OSD.Point=Point;
  const nativeCalls=[];
  const bridge={async slacs_discovery_state(){return {available:true,session_id:'test-process',status:'running'};},
    async set_translucent_locked(value){nativeCalls.push(['lock',value]);
      return failLock?{ok:false,error:'lock unavailable'}:{ok:true,locked:value};},
    async set_translucent_opacity(value){nativeCalls.push(['opacity',value]);
      return failOpacity?{ok:false,message:'opacity unavailable'}:{ok:true,opacity:opacityResult??value};},
    async close_translucent(){nativeCalls.push(['close']);return true;},
    async choose_roi_file(){nativeCalls.push(['choose']);return {ok:true,name:'test.txt',
      text:'INDEX\tX1\tY1\tX2\tY2\tNOTE\n1\t0\t0\t3\t3\t',coordinateSize:{width:1000,height:500}};}};
  Object.assign(bridge,bridgeOverrides);
  const mounted=api.mount({window:win,document:doc,api:bridge,OSD,context:{...context,...initialContext},
    info:{...info,...infoOverrides},importer});
  if(autoOpen)viewer.handlers.open();
  return {mounted,viewer,element,win,storage,nativeCalls,osdOptions,documentListeners,windowListeners,winListeners,
    timers,intervals,backdropLog,item,loaderClears};
}
function followHarness(options={}){
  const snapshot={enabled:true,session_id:'session-one',seq:0,displacement_um:[0,0],status:'waiting'};
  const calls=[];
  const h=harness({...options,infoOverrides:{pixelSizeUm:[2,.5],...options.infoOverrides},
    bridgeOverrides:{async start_stage_follow(){calls.push('start');return {ok:true,session_id:'session-one',
        token:'never-display-this',url:'http://127.0.0.1:1234/motion',protocol:'test'};},
      async stage_follow_state(){calls.push('poll');return {...snapshot};},
      async stop_stage_follow(){calls.push('stop');return {ok:true};},
      async save_stage_follow_connection(){calls.push('save');return {ok:true};},...options.bridgeOverrides}});
  return {...h,snapshot,followCalls:calls};
}
"""


def run(body):
    script = SETUP + "\n(async()=>{\n" + body + "\n})().then(value=>process.stdout.write(JSON.stringify(value))).catch(error=>{console.error(error);process.exit(1);});"
    result = subprocess.run([NODE, "-e", script, str(MODULE)], check=True, timeout=20,
                            capture_output=True, text=True, encoding="utf-8")
    return json.loads(result.stdout)


def test_tile_source_keeps_channels_lut_gamma_generation_and_selected_plate_frame():
    result = run("""
      const source=api.makeTileSource(info,context,{Point});
      return {url:source.getTileUrl(0,1,0),tiles:source.getNumTiles(0),scale:source.getLevelScale(0)};
    """)
    assert result["url"] == (
        "http://localhost:9876/token/s/abc/api/tile/1/1/0.jpg?"
        "c=0%2C2&win=10%3A300%3A0.25%2C%2C2%3A150&g=original&t=2&p=4&z=1"
    )
    assert result["tiles"] == {"x": 2, "y": 1}
    assert result["scale"] == .501


def test_stale_generation_and_external_source_are_rejected_before_tiles_load():
    result = run("""
      const errors=[];
      for(const operation of [()=>api.makeTileSource({...info,generation:'rebuilt'},context,{Point}),
        ()=>api.validateContext({...context,slide_url:'https://outside.example/s/abc/'},context.slide_url),
        ()=>api.validateContext({...context,query:'c=0&c=1'},context.slide_url)]){
        try{operation();errors.push(null);}catch(error){errors.push(error.message);}}
      return errors;
    """)
    assert "source changed" in result[0]
    assert "belong to this viewer" in result[1]
    assert "Invalid image display" in result[2]


@pytest.mark.parametrize("width,height", [(1200, 500), (800, 1000), (220, 160)])
def test_resize_changes_field_of_view_without_scale_or_center_change(width, height):
    result = run(f"""
      const viewer=fakeViewer(),before=api.camera(viewer);
      api.resizePreservingScale(viewer,{width},{height},{{Point}});
      const after=api.camera(viewer),size=viewer.viewport.getContainerSize();
      return {{before,after,field:{{width:size.x/after.zoom,height:size.y/after.zoom}}}};
    """)
    assert result["after"]["center"] == result["before"]["center"]
    assert result["after"]["zoom"] == pytest.approx(result["before"]["zoom"])
    assert result["field"] == pytest.approx({"width": width / 2, "height": height / 2})


def test_roi_jump_only_pans_even_for_tiny_asymmetric_astromapper_rectangles():
    result = run("""
      const viewer=fakeViewer(),before=api.camera(viewer);
      api.focusRoi(viewer,{x:800,y:100,w:2,h:8},info);
      const after=api.camera(viewer),count=viewer.calls.length;
      const blocked=api.focusRoi(viewer,{x:0,y:0,w:4,h:4},info,true);
      return {before,after,blocked,unchanged:count===viewer.calls.length};
    """)
    assert result["after"]["zoom"] == result["before"]["zoom"]
    assert result["after"]["center"] == {"x": .801, "y": .104}
    assert result["blocked"] is False
    assert result["unchanged"] is True


def test_roi_navigation_is_bounded_and_lock_freezes_input_but_leaves_exit_available():
    result = run("""
      const h=harness(),m=h.mounted;
      m.setRois({ok:true,name:'sample.txt',rois:[{x:100,y:100,w:4,h:4},{x:500,y:200,w:2,h:8}]});
      const first={label:h.element('roi-index').textContent,prev:h.element('roi-previous').disabled};
      m.selectRoi(1);
      const last={label:h.element('roi-index').textContent,next:h.element('roi-next').disabled};
      const before=api.camera(h.viewer);
      await m.toggleLock();
      const nav=m.selectRoi(0),replacement=m.setRois({ok:true,rois:[{x:0,y:0,w:10,h:10}]});
      const locked={nav,replacement,camera:api.camera(h.viewer),mouse:h.viewer.nav,
        prev:h.element('roi-previous').disabled,picker:h.element('roi-index').disabled,
        pressed:h.element('overlay-lock').attributes['aria-pressed']};
      await m.close();await m.toggleLock();
      return {first,last,before,locked,unlockedMouse:h.viewer.nav,native:h.nativeCalls};
    """)
    assert result["first"] == {"label": "1/2", "prev": True}
    assert result["last"] == {"label": "2/2", "next": True}
    assert result["locked"] == {
        "nav": False, "replacement": False, "camera": result["before"],
        "mouse": False, "prev": True, "picker": True, "pressed": "true",
    }
    assert result["unlockedMouse"] is True
    assert result["native"] == [["lock", True], ["close"], ["lock", False]]


def test_failed_lock_restores_interaction_and_invalid_roi_import_keeps_previous_list():
    result = run("""
      const h=harness({failLock:true}),m=h.mounted;
      m.setRois({ok:true,name:'valid.txt',rois:[{x:100,y:100,w:4,h:4}]});
      const accepted=m.setRois({ok:true,name:'wrong.txt',rois:[{x:1100,y:100,w:4,h:4}]});
      await m.toggleLock();
      return {accepted,name:m.state.roiName,label:h.element('roi-index').textContent,
        locked:m.state.locked,mouse:h.viewer.nav,error:h.element('overlay-status').textContent};
    """)
    assert result == {"accepted": False, "name": "valid.txt", "label": "1/1",
                      "locked": False, "mouse": True, "error": "lock unavailable"}


def test_invalid_200_roi_pair_reports_both_data_issues_and_preserves_loaded_list_and_camera():
    result = run(r"""
      const h=harness(),m=h.mounted;
      m.setRois({ok:true,name:'valid.txt',rois:[{x:100,y:100,w:4,h:4,index:7}]});
      const before={camera:api.camera(h.viewer),rois:m.state.rois};
      const text='INDEX\tX1\tY1\tX2\tY2\tNOTE\n'+Array.from({length:200},(_,i)=>{
        const index=i+1;
        if(index===199)return '199\t4877\t8248\t4876\t8247\t199';
        const y=index>=58&&index<=182?5900:100;
        return `${index}\t100\t${y}\t110\t${y+10}\t${index}`;
      }).join('\n');
      const accepted=m.setRois({ok:true,name:'200.txt',text,coordinateSize:{width:8000,height:5830}});
      return {accepted,name:m.state.roiName,label:h.element('roi-index').textContent,
        error:h.element('overlay-status').textContent,
        issues:h.element('roi-import-issues').textContent,review:m.state.importReview,
        unchanged:JSON.stringify(before)===JSON.stringify({camera:api.camera(h.viewer),rois:m.state.rois})};
    """)
    assert result["accepted"] is False and result["unchanged"]
    assert result["name"] == "valid.txt" and result["label"] == "1/1"
    assert "INDEX 199 has zero area (4877, 8248) → (4876, 8247)" in result["issues"]
    assert result["review"]["skippedCount"] == 126
    assert "first INDEX 58" in result["issues"] and "first INDEX 182" in result["issues"]
    assert "aspect ratios" in result["error"]


def test_native_resize_anchor_follows_minimum_dimensions():
    assert run("return api.resizeGeometry(800,500,'nw',1000,1000);") == {
        "width": 220, "height": 160, "left": 580, "top": 340,
    }


def test_navigation_is_hidden_until_a_valid_pair_is_loaded_and_failed_replace_is_atomic():
    result = run("""
      const h=harness(),m=h.mounted;
      const initial=h.element('roi-controls').hidden;
      m.setRois({ok:false,message:'Select both a JPG reference and TXT coordinate file'});
      const failed=h.element('roi-controls').hidden;
      const message=h.element('overlay-status').textContent;
      m.setRois({ok:true,name:'pair.txt',rois:[{x:10,y:20,w:4,h:4}]});
      const loaded=h.element('roi-controls').hidden;
      const before=api.camera(h.viewer);
      m.setRois({ok:true,name:'invalid.txt',rois:[{x:10,y:20,w:4,h:4},{x:2000,y:20,w:4,h:4}]});
      return {initial,failed,message,loaded,final:h.element('roi-controls').hidden,name:m.state.roiName,
        count:m.state.rois.length,unchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer))};
    """)
    assert result == {"initial": True, "failed": True,
                      "message": "Select both a JPG reference and TXT coordinate file",
                      "loaded": False, "final": False,
                      "name": "pair.txt", "count": 1, "unchanged": True}


def test_pair_picker_contextmenu_and_shortcuts_are_blocked_while_locked():
    result = run("""
      const h=harness();let prevented=0;
      const event=extra=>({key:'o',preventDefault(){prevented++;},...extra});
      h.element('translucent-stage').listeners.contextmenu(event());
      await Promise.resolve();await Promise.resolve();
      h.documentListeners.keydown(event({metaKey:true}));
      await Promise.resolve();await Promise.resolve();
      h.documentListeners.keydown(event({ctrlKey:true}));
      await Promise.resolve();await Promise.resolve();
      await h.mounted.toggleLock();
      h.element('translucent-stage').listeners.contextmenu(event());
      h.documentListeners.keydown(event({ctrlKey:true}));
      await Promise.resolve();
      return {choose:h.nativeCalls.filter(call=>call[0]==='choose').length,prevented,
        hidden:h.element('roi-controls').hidden};
    """)
    assert result == {"choose": 3, "prevented": 5, "hidden": False}


def test_canonical_mapper_retains_inclusive_single_pixels_and_small_reference_scaling():
    result = run(r"""
      const text='INDEX\tX1\tY1\tX2\tY2\tNOTE\n7\t1\t2\t1\t2\tTiny ROI';
      const mapped=api.importedRois({text,coordinateSize:{width:100,height:50}},info,importer);
      const identity=api.importedRois({text,coordinateSize:{width:1000,height:500}},info,importer);
      const h=harness(),before=api.camera(h.viewer);
      h.mounted.setRois({ok:true,name:'pair.txt',text,coordinateSize:{width:100,height:50}});
      return {mapped,identity,after:api.camera(h.viewer),zoom:before.zoom};
    """)
    assert result["mapped"] == [{"x": 10, "y": 20, "w": 10, "h": 10,
                                "index": 7, "label": "Tiny ROI"}]
    assert result["identity"] == [{"x": 1, "y": 2, "w": 1, "h": 1,
                                  "index": 7, "label": "Tiny ROI"}]
    assert result["after"]["center"] == {"x": .015, "y": .025}
    assert result["after"]["zoom"] == result["zoom"]


def test_canonical_pair_mapping_failure_keeps_imported_source_boxes_and_camera():
    result = run(r"""
      const h=harness({initialContext:{rois:[{x:10,y:10,w:1,h:1,text:'Saved',astromapImportIndex:42}],roiIndex:0}});
      const before=api.camera(h.viewer);
      const accepted=h.mounted.setRois({ok:true,name:'wrong.txt',
        text:'INDEX\tX1\tY1\tX2\tY2\tNOTE\n7\t1\t2\t1\t2\tTiny ROI',
        coordinateSize:{width:100,height:100}});
      return {accepted,rois:h.mounted.state.rois,label:h.element('roi-index').textContent,
        error:h.element('overlay-status').textContent,unchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer))};
    """)
    assert result["accepted"] is False
    assert result["rois"] == [{"x": 10, "y": 10, "w": 1, "h": 1,
                              "index": 42, "label": "Saved"}]
    assert result["label"] == "1/1"
    assert "aspect ratios" in result["error"]
    assert result["unchanged"] is True


def test_partial_txt_import_keeps_problem_rows_visible_after_navigation_without_mutating_input():
    result = run(r"""
      const h=harness(),m=h.mounted;
      const input={ok:true,name:'mixed.txt',coordinateSize:{width:1000,height:500},
        text:'INDEX\tX1\tY1\tX2\tY2\tNOTE\n7\t10\t20\t10\t20\t정상\n41\t50\t43\t50\t42\t<img src=x>\n93\t90\t80\t91\t82\tlast'};
      const before=JSON.stringify(input),accepted=m.setRois(input);
      const summary=h.element('roi-import-summary').textContent,issues=h.element('roi-import-issues').textContent;
      m.selectRoi(1);
      return {accepted,rois:m.state.rois,summary,issues,
        after:h.element('roi-import-summary').textContent,hidden:h.element('roi-import-review').hidden,
        repairHidden:h.element('roi-import-repair').hidden,unchanged:before===JSON.stringify(input)};
    """)
    assert result["accepted"] is True and result["unchanged"] is True
    assert [roi["index"] for roi in result["rois"]] == [7, 93]
    assert result["rois"][0]["label"] == "정상"
    assert result["summary"] == result["after"] == "Imported 2 ROIs · 1 skipped · 0 repaired"
    assert "Line 3" in result["issues"] and "INDEX 41" in result["issues"]
    assert "41\t50\t43\t50\t42\t<img src=x>" in result["issues"]
    assert result["hidden"] is False and result["repairHidden"] is False


def test_explicit_tracing_repair_preserves_original_txt_and_selected_roi_without_moving_camera():
    result = run(r"""
      const h=harness(),m=h.mounted;
      const text='INDEX\tX1\tY1\tX2\tY2\tNOTE\n41\t50\t43\t50\t42\tpoint\n93\t90\t80\t91\t82\tlast';
      m.setRois({ok:true,name:'mixed.txt',coordinateSize:{width:1000,height:500},text});
      const before=api.camera(h.viewer),selected=m.state.rois[m.state.roiIndex].index;
      const repaired=h.element('roi-import-repair').listeners.click();
      return {repaired,rois:m.state.rois,selected,after:m.state.rois[m.state.roiIndex].index,
        cameraUnchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer)),
        unchanged:m.state.importResult.text===text,summary:h.element('roi-import-summary').textContent,
        issues:h.element('roi-import-issues').textContent,hidden:h.element('roi-import-repair').hidden};
    """)
    assert result["repaired"] and result["cameraUnchanged"] and result["unchanged"]
    assert result["selected"] == result["after"] == 93
    assert result["rois"][0] == {"x": 50, "y": 43, "w": 1, "h": 1,
                                  "index": 41, "label": "point"}
    assert result["summary"] == "Imported 2 ROIs · 0 skipped · 1 repaired"
    assert "Repaired:" in result["issues"] and "41\t50\t43\t50\t42\tpoint" in result["issues"]
    assert result["hidden"] is True


def test_new_header_invalid_txt_clears_old_repair_action_but_preserves_current_rois():
    result = run(r"""
      const h=harness(),m=h.mounted;
      m.setRois({ok:true,name:'mixed.txt',coordinateSize:{width:1000,height:500},
        text:'INDEX\tX1\tY1\tX2\tY2\tNOTE\n41\t50\t43\t50\t42\tpoint\n93\t90\t80\t91\t82\tlast'});
      const before=JSON.stringify(m.state.rois),camera=JSON.stringify(api.camera(h.viewer));
      const accepted=m.setRois({ok:true,name:'bad-header.txt',coordinateSize:{width:1000,height:500},text:'not an ROI header'});
      return {accepted,unchanged:before===JSON.stringify(m.state.rois),
        cameraUnchanged:camera===JSON.stringify(api.camera(h.viewer)),
        result:m.state.importResult,review:m.state.importReview,
        hidden:h.element('roi-import-review').hidden,repairHidden:h.element('roi-import-repair').hidden,
        disabled:h.element('roi-import-repair').disabled,repair:m.repairRois(),
        error:h.element('overlay-status').textContent};
    """)
    assert result["accepted"] is False and result["unchanged"] and result["cameraUnchanged"]
    assert result["result"] is None and result["review"] is None
    assert result["hidden"] and result["repairHidden"] and result["disabled"]
    assert result["repair"] is False and "header" in result["error"]


def test_all_invalid_tracing_import_preserves_current_rois_and_repair_is_blocked_while_locked():
    result = run(r"""
      const h=harness({initialContext:{rois:[{x:10,y:10,w:1,h:1,index:99}],roiIndex:0}}),m=h.mounted;
      const before=api.camera(h.viewer),rois=JSON.stringify(m.state.rois);
      const accepted=m.setRois({ok:true,name:'empty.txt',coordinateSize:{width:1000,height:500},
        text:'INDEX\tX1\tY1\tX2\tY2\tNOTE\n41\t50\t43\t50\t42\tpoint'});
      const retained=rois===JSON.stringify(m.state.rois),cameraUnchanged=JSON.stringify(before)===JSON.stringify(api.camera(h.viewer));
      await m.toggleLock();
      const disabled=h.element('roi-import-repair').disabled,blocked=m.repairRois();
      await m.toggleLock();
      const repaired=m.repairRois();
      return {accepted,retained,cameraUnchanged,disabled,blocked,repaired,rois:m.state.rois,
        summary:h.element('roi-import-summary').textContent};
    """)
    assert result["accepted"] is False and result["retained"] and result["cameraUnchanged"]
    assert result["disabled"] is True and result["blocked"] is False and result["repaired"] is True
    assert result["rois"] == [{"x": 50, "y": 43, "w": 1, "h": 1, "index": 41, "label": "point"}]
    assert result["summary"] == "Imported 1 ROIs · 0 skipped · 1 repaired"


def test_repaired_tracing_coordinates_still_require_matching_aspect_ratio():
    result = run(r"""
      const h=harness({initialContext:{rois:[{x:10,y:10,w:1,h:1,index:99}],roiIndex:0}}),m=h.mounted;
      const before=JSON.stringify(m.state.rois),camera=JSON.stringify(api.camera(h.viewer));
      m.setRois({ok:true,name:'wrong.txt',coordinateSize:{width:1000,height:1000},
        text:'INDEX\tX1\tY1\tX2\tY2\tNOTE\n41\t50\t43\t50\t42\tpoint'});
      const repaired=m.repairRois();
      return {repaired,unchanged:before===JSON.stringify(m.state.rois),
        cameraUnchanged:camera===JSON.stringify(api.camera(h.viewer)),error:h.element('overlay-status').textContent};
    """)
    assert result["repaired"] is False and result["unchanged"] and result["cameraUnchanged"]
    assert "aspect ratios" in result["error"]


@pytest.mark.parametrize("selected", [-1, 1])
def test_initial_import_handoff_keeps_source_camera_until_explicit_navigation(selected):
    result = run(f"""
      const h=harness({{initialContext:{{rois:[{{x:0,y:0,w:1,h:1}},{{x:500,y:200,w:1,h:1}}],roiIndex:{selected}}}}});
      const initial={{camera:api.camera(h.viewer),label:h.element('roi-index').textContent,
        nextDisabled:h.element('roi-next').disabled,hidden:h.element('roi-controls').hidden}};
      h.mounted.selectRoi(0);
      return {{initial,after:api.camera(h.viewer)}};
    """)
    assert result["initial"]["camera"] == {"center": {"x": .4, "y": .25}, "zoom": 2}
    assert result["initial"]["label"] == ("—/2" if selected == -1 else "2/2")
    assert result["initial"]["nextDisabled"] is (selected == 1)
    assert result["initial"]["hidden"] is False
    assert result["after"] == {"center": {"x": .0005, "y": .0005}, "zoom": 2}


def test_rgb_slides_and_rasters_use_existing_tile_source():
    result = run("""
      const brightfield=api.makeTileSource({...info,rgb:true},context,{Point});
      const raster=api.makeTileSource({...info,rgb:true,raster:true},context,{Point});
      return {bfUrl:brightfield.getTileUrl(1,0,0),rasterUrl:raster.getTileUrl(1,0,0)};
    """)
    assert "/api/tile/0/0/0.jpg?" in result["bfUrl"]
    assert "/api/tile/0/0/0.jpg?" in result["rasterUrl"]


@pytest.mark.parametrize("mode,opacity", [("layer", .55), ("layer", .73), ("native", .73)])
def test_opacity_slider_honors_initial_selection_without_double_applying_native_alpha(mode, opacity):
    result = run(f"""
      const h=harness({{initialContext:{{opacity_mode:{json.dumps(mode)},opacity:{opacity}}}}});
      const slider=h.element('overlay-opacity');
      return {{value:slider.value,label:h.element('opacity-value').textContent,
        accessible:slider.attributes['aria-valuetext'],disabled:slider.disabled,
        layer:h.element('translucent-stage').style.opacity,native:h.nativeCalls,
        defaultOpacity:api.validateContext({{...context,opacity:undefined}},context.slide_url).opacity}};
    """)
    percent = str(round(opacity * 100))
    assert result == {"value": percent, "label": percent + "%", "accessible": percent + "%",
                      "disabled": False, "layer": "1" if mode == "native" else str(opacity),
                      "native": [], "defaultOpacity": .55}


@pytest.mark.parametrize("mode", ["layer", "native"])
def test_opacity_slider_updates_live_then_syncs_response_without_moving_image_or_roi(mode):
    result = run(f"""
      const h=harness({{initialContext:{{opacity_mode:{json.dumps(mode)}}},opacityResult:.63}}),m=h.mounted;
      m.setRois({{rois:[{{x:0,y:0,w:1,h:1}},{{x:100,y:100,w:1,h:1}}]}});
      const before=api.camera(h.viewer),slider=h.element('overlay-opacity');
      slider.value='70';const update=slider.listeners.input();
      const live=h.element('translucent-stage').style.opacity;
      await update;
      let prevented=0,stopped=0;
      const event={{key:'ArrowRight',altKey:false,target:{{closest:()=>h.element('opacity-control')}},
        preventDefault(){{prevented++;}},stopPropagation(){{stopped++;}}}};
      h.documentListeners.keydown(event);
      const arrowPrevented=prevented;
      h.element('opacity-control').listeners.pointerdown(event);
      h.element('opacity-control').listeners.wheel(event);
      h.element('overlay').listeners.pointerdown({{...event,altKey:true}});
      return {{live,layer:h.element('translucent-stage').style.opacity,value:slider.value,
        label:h.element('opacity-value').textContent,opacity:m.state.opacity,
        confirmed:m.state.confirmedOpacity,native:h.nativeCalls,
        cameraUnchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer)),
        roi:m.state.roiIndex,arrowPrevented,prevented,stopped,gesture:m.state.gesture}};
    """)
    assert result == {"live": "1" if mode == "native" else "0.7",
                      "layer": "1" if mode == "native" else "0.63",
                      "value": "63", "label": "63%", "opacity": .63, "confirmed": .63,
                      "native": [["opacity", .7]], "cameraUnchanged": True,
                      "roi": 0, "arrowPrevented": 0, "prevented": 1, "stopped": 2, "gesture": None}


def test_lock_drains_in_flight_and_latest_queued_opacity_before_freezing_slider():
    result = run("""
      let finish;const calls=[];
      const h=harness({bridgeOverrides:{set_translucent_opacity(value){
        calls.push(['opacity',value]);
        return value===.3?new Promise(resolve=>{finish=resolve;}):Promise.resolve({ok:true,opacity:value});},
        async set_translucent_locked(value){calls.push(['lock',value]);return {ok:true,locked:value};}}}),m=h.mounted;
      const update=m.setOpacity(.3);await Promise.resolve();
      m.setOpacity(.8);
      const locking=m.toggleLock(),disabled=h.element('overlay-opacity').disabled;
      const rejected=await m.setOpacity(.9),before=calls.slice();
      finish({ok:true,opacity:.3});await update;await locking;
      const locked={value:h.element('overlay-opacity').value,opacity:m.state.opacity,
        disabled:h.element('overlay-opacity').disabled};
      await m.toggleLock();
      return {disabled,rejected,before,locked,calls,unlocked:h.element('overlay-opacity').disabled};
    """)
    assert result == {"disabled": True, "rejected": False, "before": [["opacity", .3]],
                      "locked": {"value": "80", "opacity": .8, "disabled": True},
                      "calls": [["opacity", .3], ["opacity", .8], ["lock", True], ["lock", False]],
                      "unlocked": False}


def test_failed_opacity_change_rolls_back_selection_and_image_to_last_confirmed_value():
    result = run("""
      let failing=false;
      const h=harness({bridgeOverrides:{async set_translucent_opacity(value){
        return failing?{ok:false,message:'opacity unavailable'}:{ok:true,opacity:value};}}}),m=h.mounted;
      await m.setOpacity(.3);failing=true;
      const update=m.setOpacity(.8),live=h.element('translucent-stage').style.opacity;
      const success=await update;
      const failed={success,live,value:h.element('overlay-opacity').value,
        opacity:m.state.opacity,layer:h.element('translucent-stage').style.opacity,
        label:h.element('opacity-value').textContent,error:h.element('overlay-status').textContent};
      failing=false;await m.setOpacity(.7);
      return {failed,recovered:m.state.opacity,statusHidden:h.element('overlay-status').hidden};
    """)
    assert result == {"failed": {"success": False, "live": "0.8", "value": "30", "opacity": .3,
                                 "layer": "0.3", "label": "30%", "error": "opacity unavailable"},
                      "recovered": .7, "statusHidden": True}


def test_roi_boxes_draw_all_source_rectangles_and_selection_changes_without_geometry_edits():
    result = run("""
      const rois=[{x:390,y:240,w:20,h:20},{x:450,y:250,w:10,h:10}];
      const h=harness({initialContext:{rotation:0,flip:false,rois,roiIndex:0}}),m=h.mounted;
      const layer=h.element('roi-overlay'),snapshot=()=>layer.children.map(box=>({...box.attributes}));
      const initial=snapshot(),before=JSON.stringify(m.state.rois),zoom=api.camera(h.viewer).zoom;
      m.selectRoi(1);
      const selected=snapshot();
      await m.setOpacity(.1);await m.toggleLock();
      return {initial,selected,locked:snapshot(),sourceUnchanged:before===JSON.stringify(m.state.rois),
        inputUnchanged:rois,zoomUnchanged:zoom===api.camera(h.viewer).zoom,
        imageOpacity:h.element('translucent-stage').style.opacity,layerOpacity:layer.style.opacity??null};
    """)
    initial = {item["data-roi-index"]: item for item in result["initial"]}
    assert initial["0"]["points"] == "380,230 420,230 420,270 380,270"
    assert initial["1"]["points"] == "500,250 520,250 520,270 500,270"
    assert initial["0"]["data-selected"] == "true"
    assert initial["1"]["data-selected"] == "false"
    assert result["selected"][-1]["data-roi-index"] == "1"
    assert result["selected"][-1]["data-selected"] == "true"
    assert result["selected"][-1]["points"] == "390,240 410,240 410,260 390,260"
    assert result["locked"] == result["selected"]
    assert result["sourceUnchanged"] is True
    assert result["inputUnchanged"] == [{"x": 390, "y": 240, "w": 20, "h": 20},
                                         {"x": 450, "y": 250, "w": 10, "h": 10}]
    assert result["zoomUnchanged"] is True
    assert result["imageOpacity"] == "0.1"
    assert result["layerOpacity"] is None  # Image opacity never writes the sibling ROI layer.


def test_roi_box_points_follow_pan_zoom_and_resize_at_constant_image_scale():
    result = run("""
      const h=harness({initialContext:{rotation:0,flip:false,rois:[{x:400,y:250,w:20,h:10}],roiIndex:0}}),m=h.mounted;
      const layer=h.element('roi-overlay'),points=()=>layer.children[0].attributes.points;
      const initial=points();
      h.viewer.viewport.panTo(new Point(.41,.255));
      h.viewer.viewport.zoomTo(h.viewer.viewport.imageToViewportZoom(3));
      h.viewer.handlers['update-viewport']();
      const moved=points(),camera=api.camera(h.viewer);
      h.element('translucent-stage').clientWidth=220;h.element('translucent-stage').clientHeight=160;
      m.resize();
      return {initial,moved,resized:points(),viewBox:layer.attributes.viewBox,
        cameraUnchanged:JSON.stringify(camera)===JSON.stringify(api.camera(h.viewer)),roi:m.state.rois[0]};
    """)
    assert result == {"initial": "400,250 440,250 440,270 400,270",
                      "moved": "370,235 430,235 430,265 370,265",
                      "resized": "80,65 140,65 140,95 80,95", "viewBox": "0 0 220 160",
                      "cameraUnchanged": True,
                      "roi": {"x": 400, "y": 250, "w": 20, "h": 10, "label": ""}}


@pytest.mark.parametrize("rotation,flip,expected", [
    (90, False, [[420, 230], [420, 270], [400, 270], [400, 230]]),
    (90, True, [[380, 230], [380, 270], [400, 270], [400, 230]]),
    (30, True, [[407.3205080756888, 222.67949192431124],
                [372.6794919243112, 242.67949192431124],
                [382.6794919243112, 260], [417.3205080756888, 240]]),
])
def test_roi_box_uses_four_rotated_and_flipped_corners(rotation, flip, expected):
    result = run(f"""
      const h=harness({{initialContext:{{rotation:0,flip:false,rois:[{{x:390,y:240,w:20,h:10}}],roiIndex:0}}}});
      h.viewer.viewport.setRotation({rotation});h.viewer.viewport.setFlip({str(flip).lower()});
      h.viewer.handlers['update-viewport']();
      return h.element('roi-overlay').children[0].attributes.points.split(' ').map(point=>point.split(',').map(Number));
    """)
    for actual, coordinates in zip(result, expected, strict=True):
        assert actual == pytest.approx(coordinates)


def test_invalid_roi_replacement_keeps_existing_boxes_and_nonfinite_projection_is_hidden():
    result = run("""
      const h=harness({initialContext:{rotation:0,flip:false,rois:[{x:390,y:240,w:20,h:10}],roiIndex:0}}),m=h.mounted;
      const layer=h.element('roi-overlay'),before=JSON.stringify(layer.children[0].attributes);
      const rejected=m.setRois({rois:[{x:1001,y:0,w:1,h:1}]});
      const unchanged=before===JSON.stringify(layer.children[0].attributes);
      h.viewer.viewport.imageToViewerElementCoordinates=()=>({x:NaN,y:0});
      h.viewer.handlers['update-viewport']();
      return {rejected,unchanged,display:layer.children[0].style.display,
        source:m.state.rois[0],count:layer.children.length};
    """)
    assert result == {"rejected": False, "unchanged": True, "display": "none",
                      "source": {"x": 390, "y": 240, "w": 20, "h": 10, "label": ""}, "count": 1}


def test_stage_follow_is_opt_in_and_locked_commands_pan_image_and_existing_roi_together():
    result = run("""
      const rois=[{x:390,y:240,w:20,h:20}],h=followHarness({initialContext:{rois,roiIndex:0}}),m=h.mounted;
      const initial={enabled:m.state.follow.enabled,calls:h.followCalls.slice(),timers:[...h.timers.values()].filter(t=>t.delay===50).length};
      await m.startStageFollow();await m.toggleLock();
      const before={camera:api.camera(h.viewer),source:JSON.stringify(m.state.rois),
        points:h.element('roi-overlay').children[0].attributes.points,opacity:m.state.opacity};
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[10,20]});
      await m.pollStageFollow();
      return {initial,before,after:api.camera(h.viewer),
        roiMoved:before.points!==h.element('roi-overlay').children[0].attributes.points,
        sourceUnchanged:before.source===JSON.stringify(m.state.rois),
        rotation:h.viewer.viewport.getRotation(),flip:h.viewer.viewport.getFlip(),opacity:m.state.opacity,
        mouse:h.viewer.nav,manualRoi:m.selectRoi(0),lockTitle:h.element('overlay-lock').title,
        status:h.element('stage-follow-status').textContent,
        delta:h.element('stage-follow-delta').textContent,scale:h.element('stage-follow-scale').textContent};
    """)
    assert result["initial"] == {"enabled": False, "calls": [], "timers": 0}
    # At the handed-over 90 degree flipped view, 10 um right is +5 image Y px
    # (at 2 um/px) and 20 um down is +40 image X px (at .5 um/px).
    assert result["after"]["center"] == pytest.approx({"x": .44, "y": .255})
    assert result["after"]["zoom"] == result["before"]["camera"]["zoom"]
    assert result["roiMoved"] and result["sourceUnchanged"]
    assert result["rotation"] == 90 and result["flip"] is True
    assert result["opacity"] == result["before"]["opacity"] == .55
    assert result["mouse"] is False and result["manualRoi"] is False
    assert result["lockTitle"] == "Unlock to align by hand (L) · Key presses move the image only while locked"
    assert result["status"] == "Following SLACS keys"
    assert result["delta"] == "Last image move: 40.000, 5.000 px"
    assert result["scale"] == "Pixel size: X 0.500 · Y 2.000 µm/px"


def test_unlocked_manual_alignment_is_kept_as_the_base_once_locked_again():
    result = run("""
      const h=followHarness(),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[10,20]});await m.pollStageFollow();
      await m.toggleLock();const manualEnabled=h.viewer.nav;
      h.viewer.viewport.panTo(new Point(.6,.3));
      Object.assign(h.snapshot,{seq:2,displacement_um:[15,30]});await m.pollStageFollow();
      const unlocked={camera:api.camera(h.viewer),status:h.element('stage-follow-status').textContent,
        data:h.element('stage-follow-status').dataset.status,enabled:m.state.follow.enabled,
        lockLabel:h.element('overlay-lock').attributes['aria-label']};
      await m.toggleLock();
      Object.assign(h.snapshot,{seq:3,displacement_um:[20,40]});await m.pollStageFollow();
      return {manualEnabled,unlocked,camera:api.camera(h.viewer),locked:m.state.locked,
        status:h.element('stage-follow-status').textContent};
    """)
    assert result["manualEnabled"] is True
    # While unlocked the press is consumed without moving the hand-aligned view.
    assert result["unlocked"] == {"camera": {"center": {"x": .6, "y": .3}, "zoom": 2},
                                  "status": "Unlocked: align by hand, lock to follow", "data": "unlocked",
                                  "enabled": True, "lockLabel": "Lock to follow SLACS keys"}
    # Locked again, only the newest press moves, from the manual position.
    assert result["camera"] == {"center": pytest.approx({"x": .62, "y": .3025}), "zoom": 2}
    assert result["locked"] is True and result["status"] == "Following SLACS keys"


def test_presses_while_unlocked_never_move_and_are_not_replayed_after_locking():
    result = run("""
      const h=followHarness(),m=h.mounted;await m.startStageFollow();
      const before=api.camera(h.viewer),pans=()=>h.viewer.calls.filter(c=>c[0]==='pan').length,start=pans();
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[10,20]});await m.pollStageFollow();
      Object.assign(h.snapshot,{seq:2,displacement_um:[30,60]});await m.pollStageFollow();
      const unlocked={camera:api.camera(h.viewer),pans:pans()-start,seq:m.state.follow.seq,
        displacement:m.state.follow.displacement,delta:h.element('stage-follow-delta').textContent};
      await m.toggleLock();const locked=pans();await m.pollStageFollow();  // locking itself settles the camera
      const relocked={camera:api.camera(h.viewer),pans:pans()-locked};
      Object.assign(h.snapshot,{seq:3,displacement_um:[35,70]});await m.pollStageFollow();
      return {before,unlocked,relocked,after:api.camera(h.viewer),status:m.state.follow.status};
    """)
    assert result["unlocked"] == {"camera": result["before"], "pans": 0, "seq": 2, "displacement": [30, 60],
                                  "delta": "Last image move: 0.000, 0.000 px"}
    assert result["relocked"] == {"camera": result["before"], "pans": 0}
    # Only seq 3's (5, 10) um moves the view: 20 image X px and 2.5 image Y px
    # at the 90 degree flipped view and [Y, X] = [2, .5] um/px.
    assert result["after"]["center"] == pytest.approx({"x": .42, "y": .2525})
    assert result["status"] == "following"


def test_a_reply_requested_while_unlocked_never_moves_even_when_it_lands_after_locking():
    """Reviewer's interleaving: the request left unlocked, the user locked before the reply."""
    result = run("""
      const replies=[];
      const h=followHarness({bridgeOverrides:{stage_follow_state(){return new Promise(resolve=>replies.push(resolve));}}}),m=h.mounted;
      await m.startStageFollow();const before=api.camera(h.viewer);
      const polling=m.pollStageFollow();          // leaves while unlocked
      const locking=m.toggleLock();               // locked before the reply lands
      replies[0]({enabled:true,session_id:'session-one',seq:1,status:'following',displacement_um:[10,20]});
      await polling;await locking;
      const landed={camera:api.camera(h.viewer),locked:m.state.locked,seq:m.state.follow.seq,
        displacement:m.state.follow.displacement,lastDelta:m.state.follow.lastDelta};
      // A request sent after the lock settled follows only presses made since.
      const next=m.pollStageFollow();
      replies[1]({enabled:true,session_id:'session-one',seq:2,status:'following',displacement_um:[15,30]});
      await next;
      return {before,landed,after:api.camera(h.viewer),polls:replies.length};
    """)
    assert result["landed"] == {"camera": result["before"], "locked": True, "seq": 1, "displacement": [10, 20],
                                "lastDelta": {"x": 0, "y": 0}}
    # Only seq 2's (5, 10) um: 20 image X px and 2.5 image Y px at the 90 degree flipped view.
    assert result["after"]["center"] == pytest.approx({"x": .42, "y": .2525})
    assert result["polls"] == 2


def test_a_reply_answered_across_a_lock_change_never_moves():
    result = run("""
      const replies=[];
      const h=followHarness({bridgeOverrides:{stage_follow_state(){return new Promise(resolve=>replies.push(resolve));}}}),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();const before=api.camera(h.viewer);
      const polling=m.pollStageFollow();          // leaves locked
      await m.toggleLock();await m.toggleLock();  // unlocked and locked again meanwhile
      replies[0]({enabled:true,session_id:'session-one',seq:1,status:'following',displacement_um:[10,20]});
      await polling;
      return {before,after:api.camera(h.viewer),locked:m.state.locked,seq:m.state.follow.seq};
    """)
    assert result["after"] == result["before"]
    assert result["locked"] is True and result["seq"] == 1


def test_presses_reported_while_a_lock_is_pending_never_move_even_when_the_lock_fails():
    result = run("""
      let finishLock;
      const h=followHarness({bridgeOverrides:{set_translucent_locked(value){
        return new Promise(resolve=>finishLock=()=>resolve({ok:false,error:'lock unavailable'}));}}}),m=h.mounted;
      await m.startStageFollow();const before=api.camera(h.viewer);
      const locking=m.toggleLock();await Promise.resolve();
      const pending={locked:m.state.locked,pending:m.state.pending};
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[10,20]});await m.pollStageFollow();
      const during=api.camera(h.viewer);
      finishLock();await locking;
      Object.assign(h.snapshot,{seq:2,displacement_um:[15,30]});await m.pollStageFollow();
      return {before,pending,during,after:api.camera(h.viewer),locked:m.state.locked,seq:m.state.follow.seq,
        status:h.element('stage-follow-status').textContent,error:h.element('overlay-status').textContent};
    """)
    assert result["pending"] == {"locked": True, "pending": True}
    assert result["during"] == result["before"] and result["after"] == result["before"]
    assert result["locked"] is False and result["seq"] == 2
    assert result["status"] == "Unlocked: align by hand, lock to follow"
    assert result["error"] == "lock unavailable"


def test_presses_reported_while_a_lock_is_pending_are_dropped_once_it_succeeds():
    result = run("""
      let finishLock;
      const h=followHarness({bridgeOverrides:{set_translucent_locked(value){
        return new Promise(resolve=>finishLock=()=>resolve({ok:true,locked:value}));}}}),m=h.mounted;
      await m.startStageFollow();const before=api.camera(h.viewer);
      const locking=m.toggleLock();await Promise.resolve();
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[10,20]});await m.pollStageFollow();
      const during=api.camera(h.viewer);
      finishLock();await locking;
      Object.assign(h.snapshot,{seq:2,displacement_um:[15,30]});await m.pollStageFollow();
      return {before,during,after:api.camera(h.viewer),locked:m.state.locked};
    """)
    assert result["during"] == result["before"] and result["locked"] is True
    assert result["after"]["center"] == pytest.approx({"x": .42, "y": .2525})


def test_stage_poll_can_skip_events_without_losing_displacement_or_reapplying_duplicates():
    result = run("""
      const h=followHarness(),m=h.mounted;await m.startStageFollow();await m.toggleLock();
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[1.25,2.5]});await m.pollStageFollow();
      Object.assign(h.snapshot,{seq:10,displacement_um:[4.75,8.5]});await m.pollStageFollow();
      const before=h.viewer.calls.filter(c=>c[0]==='pan').length;
      await m.pollStageFollow();
      return {camera:api.camera(h.viewer),delta:m.state.follow.lastDelta,
        duplicateDidNotPan:before===h.viewer.calls.filter(c=>c[0]==='pan').length,
        timerDelays:[...h.timers.values()].map(timer=>timer.delay)};
    """)
    assert result["camera"]["center"] == pytest.approx({"x": .417, "y": .252375})
    assert result["delta"] == pytest.approx({"x": 12, "y": 1.75})
    assert result["duplicateDidNotPan"] and result["timerDelays"] == [50]


def test_stage_next_roi_sized_delta_moves_outlines_without_selecting_or_editing_rois():
    result = run("""
      const rois=[{x:390,y:240,w:20,h:20},{x:450,y:250,w:20,h:20}];
      const h=followHarness({initialContext:{rotation:0,flip:false,rois,roiIndex:0}}),m=h.mounted;
      const source=JSON.stringify(m.state.rois),original=JSON.stringify(rois);
      const boxes=()=>h.element('roi-overlay').children.map(b=>({...b.attributes}));
      const before=boxes();await m.startStageFollow();await m.toggleLock();
      Object.assign(h.snapshot,{seq:2,status:'following',displacement_um:[30,20]});await m.pollStageFollow();
      return {before,after:boxes(),sourceUnchanged:source===JSON.stringify(m.state.rois),
        inputUnchanged:original===JSON.stringify(rois),selected:m.state.roiIndex};
    """)
    boxes = {box["data-roi-index"]: box for box in result["after"]}
    assert boxes["1"]["points"] == "380,230 420,230 420,270 380,270"
    assert boxes["0"]["points"] == "260,210 300,210 300,250 260,250"
    assert result["sourceUnchanged"] and result["inputUnchanged"]
    assert result["selected"] == 0


# The forward projection OSD draws with, and the smoke's check_roi_boxes checks:
# rotate the image-pixel move, then mirror x when the view is flipped.
PROJECT = """
  const project=(d,rotation,flipped)=>{const a=rotation*Math.PI/180;
    const x=d.x*Math.cos(a)-d.y*Math.sin(a),y=d.x*Math.sin(a)+d.y*Math.cos(a);return {x:flipped?-x:x,y};};
"""


@pytest.mark.parametrize("rotation", [0, 90, 180, 270, 37, -90, 450])
@pytest.mark.parametrize("flipped", [False, True])
def test_screen_image_delta_moves_the_view_in_the_screen_direction_at_any_orientation(rotation, flipped):
    result = run(PROJECT + f"""
      const rotation={rotation},flipped={str(flipped).lower()},out={{}};
      for(const [key,um] of Object.entries({{W:[0,-10],A:[-10,0],S:[0,10],D:[10,0]}})){{
        const square=api.screenImageDelta(um,{{x:.5,y:.5}},rotation,flipped);
        const cells=api.screenImageDelta(um,{{x:.8,y:.5}},rotation,flipped);
        out[key]={{square:project(square,rotation,flipped),cells:project(cells,rotation,flipped),
          physical:Math.hypot(cells.x*.8,cells.y*.5)}};
      }}
      return out;
    """)
    for key, (x, y) in {"W": (0, -1), "A": (-1, 0), "S": (0, 1), "D": (1, 0)}.items():
        # Square pixels: 10 um is 20 image px straight along the key's screen direction.
        assert result[key]["square"] == pytest.approx({"x": 20 * x, "y": 20 * y}, abs=1e-9)
        # Non-square pixels keep the screen direction and span exactly 10 um.
        cells = result[key]["cells"]
        assert abs(cells["x" if y else "y"]) < 1e-9 and (cells["x"] * x + cells["y"] * y) > 0
        assert result[key]["physical"] == pytest.approx(10)


@pytest.mark.parametrize("rotation, flipped, expected", [
    (0, False, (5, 3)), (0, True, (-5, 3)), (90, False, (1.875, -8)), (90, True, (1.875, 8)),
    (180, False, (-5, -3)), (180, True, (5, -3)), (270, False, (-1.875, 8)), (270, True, (-1.875, -8)),
])
def test_screen_image_delta_is_exact_at_quarter_turns_with_anisotropic_pixels(rotation, flipped, expected):
    result = run(f"return api.screenImageDelta([4,1.5],{{x:.8,y:.5}},{rotation},{str(flipped).lower()});")
    assert result == {"x": expected[0], "y": expected[1]}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270, 37])
@pytest.mark.parametrize("flip", [False, True])
def test_each_key_step_moves_the_image_the_same_way_on_screen_at_any_main_viewer_orientation(rotation, flip):
    from nd2wsi.stage_keys import KEY_BINDINGS, KEY_VIEW_SIGN

    steps = [[letter, [KEY_VIEW_SIGN * x * 10, KEY_VIEW_SIGN * y * 10]]
             for letter, (x, y) in sorted(KEY_BINDINGS.values())]
    result = run(f"""
      const h=followHarness({{initialContext:{{rotation:{rotation},flip:{str(flip).lower()},
        rois:[{{x:390,y:240,w:20,h:20}}],roiIndex:0}},infoOverrides:{{pixelSizeUm:[.5,.5]}}}}),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();
      const corner=()=>h.element('roi-overlay').children[0].attributes.points.split(' ')[0].split(',').map(Number);
      const moves={{}};let seq=0,total=[0,0];
      for(const [key,step] of {json.dumps(steps)}){{
        const before=corner();total=[total[0]+step[0],total[1]+step[1]];
        Object.assign(h.snapshot,{{seq:++seq,status:'following',displacement_um:total.slice()}});await m.pollStageFollow();
        const after=corner();moves[key]=[after[0]-before[0],after[1]-before[1]];
      }}
      return {{moves,rotation:h.viewer.viewport.getRotation(),flip:h.viewer.viewport.getFlip()}};
    """)
    assert result["rotation"] == rotation and result["flip"] is flip
    # 10 um at .5 um/px and image zoom 2 is 40 CSS px; the view moves with the
    # key, so the image content moves the opposite way on screen.
    for key, expected in {"W": (0, 40), "A": (40, 0), "S": (0, -40), "D": (-40, 0)}.items():
        assert result["moves"][key] == pytest.approx(list(expected), abs=1e-9)


def test_stage_pause_latches_and_stop_leaves_unlocked_manual_navigation_available():
    result = run("""
      const h=followHarness(),m=h.mounted;await m.startStageFollow();const before=api.camera(h.viewer);
      Object.assign(h.snapshot,{seq:4,status:'paused',displacement_um:[50,50],message:'Missing stage update.'});
      await m.pollStageFollow();
      const paused={status:h.element('stage-follow-status').textContent,message:h.element('stage-follow-message').textContent,
        timers:h.timers.size};
      Object.assign(h.snapshot,{seq:5,status:'following',displacement_um:[70,70]});await m.pollStageFollow();
      const calls=h.followCalls.slice();await m.stopStageFollow();await m.pollStageFollow();
      return {paused,calls,finalCalls:h.followCalls,enabled:m.state.follow.enabled,mouse:h.viewer.nav,
        unchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer)),timers:h.timers.size};
    """)
    assert result["paused"]["status"] == "Paused" and result["paused"]["timers"] == 0
    assert "off and on" in result["paused"]["message"]
    assert result["calls"] == ["start", "poll"]
    assert result["finalCalls"] == ["start", "poll", "stop"]
    assert result["unchanged"] and result["mouse"] and not result["enabled"] and result["timers"] == 0


def test_stage_poll_serializes_requests_and_ignores_late_response_after_stop():
    result = run("""
      let finish,polls=0;
      const h=followHarness({bridgeOverrides:{stage_follow_state(){polls++;return new Promise(resolve=>finish=resolve);}}}),m=h.mounted;
      await m.startStageFollow();const before=api.camera(h.viewer),poll=m.pollStageFollow();
      await m.pollStageFollow();await m.stopStageFollow();
      finish({enabled:true,session_id:'session-one',seq:1,status:'following',displacement_um:[10,20]});await poll;
      return {polls,unchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer)),
        timers:h.timers.size,enabled:m.state.follow.enabled};
    """)
    assert result == {"polls": 1, "unchanged": True, "timers": 0, "enabled": False}


def test_stage_close_during_start_orders_native_stop_and_discards_late_session():
    result = run("""
      let finish;const calls=[];
      const h=followHarness({bridgeOverrides:{start_stage_follow(){calls.push('start');return new Promise(resolve=>finish=resolve);},
        async stop_stage_follow(){calls.push('stop');return {ok:true};}}}),m=h.mounted;
      await m.pollSlacsDiscovery();
      const starting=m.startStageFollow();await Promise.resolve();await Promise.resolve();
      h.windowListeners.pagehide();finish({ok:true,session_id:'late-session'});await starting;
      for(let i=0;i<10;i++)await Promise.resolve();
      return {calls,enabled:m.state.follow.enabled,timers:h.timers.size};
    """)
    assert result == {"calls": ["start", "stop"], "enabled": False, "timers": 0}


def test_follow_appears_only_while_slacs_is_detected_and_a_loss_stops_it_without_auto_restart():
    result = run("""
      let process={available:false,session_id:null,status:'not_running'};
      const h=followHarness({bridgeOverrides:{async slacs_discovery_state(){return {...process};}}}),m=h.mounted;
      const initial=h.element('stage-follow-control').hidden;
      await m.pollSlacsDiscovery();
      const absent={hidden:h.element('stage-follow-control').hidden,disabled:h.element('stage-follow').disabled,
        started:await m.startStageFollow(),calls:h.followCalls.slice()};
      process={available:true,session_id:'one',status:'running'};await m.pollSlacsDiscovery();
      const found={hidden:h.element('stage-follow-control').hidden,disabled:h.element('stage-follow').disabled,
        enabled:m.state.follow.enabled};
      await m.startStageFollow();const bound=m.state.follow.slacsSession;
      process={available:false,session_id:null,status:'error'};await m.pollSlacsDiscovery();
      for(let i=0;i<8;i++)await Promise.resolve();
      const lost={hidden:h.element('stage-follow-control').hidden,notice:h.element('stage-follow-disconnected').textContent,
        noticeHidden:h.element('stage-follow-disconnected').hidden,enabled:m.state.follow.enabled,calls:h.followCalls.slice()};
      process={available:true,session_id:'two',status:'running'};await m.pollSlacsDiscovery();
      return {initial,absent,found,bound,lost,again:{hidden:h.element('stage-follow-control').hidden,
        enabled:m.state.follow.enabled,calls:h.followCalls.slice()}};
    """)
    assert result['initial'] is True  # hidden until a discovery reply says SLACS is running
    assert result['absent'] == {'hidden': True, 'disabled': True, 'started': False, 'calls': []}
    assert result['found'] == {'hidden': False, 'disabled': False, 'enabled': False}
    assert result['bound'] == 'one'
    # The control hides, but the loss notice stays visible on its own.
    assert result['lost']['hidden'] is True and not result['lost']['enabled']
    assert not result['lost']['noticeHidden'] and 'Follow stopped' in result['lost']['notice']
    assert result['lost']['calls'].count('stop') == 1
    assert result['again']['hidden'] is False and result['again']['enabled'] is False
    assert result['again']['calls'].count('start') == 1  # no automatic restart


def test_start_waits_for_a_pending_discovery_reply_and_needs_detection():
    result = run("""
      let replies=[];
      const h=followHarness({bridgeOverrides:{slacs_discovery_state(){return new Promise(resolve=>replies.push(resolve));}}}),m=h.mounted;
      const starting=m.startStageFollow();for(let i=0;i<4;i++)await Promise.resolve();
      const waiting={calls:h.followCalls.slice(),enabled:m.state.follow.enabled};
      replies[0]({available:true,session_id:'one',status:'running'});
      const started=await starting;
      await m.stopStageFollow();
      const refusing=m.pollSlacsDiscovery();replies[1]({available:false,session_id:null,status:'not_running'});
      await refusing;
      return {waiting,started,bound:h.followCalls.slice(),refused:await m.startStageFollow(),calls:h.followCalls};
    """)
    assert result["waiting"] == {"calls": [], "enabled": False}
    assert result["started"] is True and result["bound"] == ["start", "stop"]
    assert result["refused"] is False and result["calls"] == ["start", "stop"]


def test_losing_detection_closes_an_open_follow_settings_panel():
    result = run("""
      let process={available:true,session_id:'one',status:'running'};
      const h=followHarness({bridgeOverrides:{async slacs_discovery_state(){return {...process};}}}),m=h.mounted;
      await m.pollSlacsDiscovery();
      const options=h.element('stage-follow-options'),settings=h.element('stage-follow-settings');
      settings.hidden=true;options.listeners.click();
      const open={hidden:settings.hidden,expanded:options.attributes['aria-expanded']};
      process={available:false,session_id:null,status:'not_running'};await m.pollSlacsDiscovery();
      return {open,closed:{hidden:settings.hidden,expanded:options.attributes['aria-expanded'],
        control:h.element('stage-follow-control').hidden}};
    """)
    assert result == {"open": {"hidden": False, "expanded": "true"},
                      "closed": {"hidden": True, "expanded": "false", "control": True}}


def test_slacs_loss_during_pending_start_cancels_late_session():
    result = run("""
      let process={available:true,session_id:'one',status:'running'},finish;const calls=[];
      const h=followHarness({bridgeOverrides:{async slacs_discovery_state(){return {...process};},
        start_stage_follow(){calls.push('start');return new Promise(resolve=>finish=resolve);},
        async stop_stage_follow(){calls.push('stop');return {ok:true};}}}),m=h.mounted;
      await m.pollSlacsDiscovery();const starting=m.startStageFollow();
      for(let i=0;i<4;i++)await Promise.resolve();
      process={available:false,session_id:null,status:'not_running'};await m.pollSlacsDiscovery();
      finish({ok:true,session_id:'late'});await starting;
      for(let i=0;i<8;i++)await Promise.resolve();
      return {calls,enabled:m.state.follow.enabled,hidden:h.element('stage-follow-control').hidden};
    """)
    assert result == {'calls': ['start', 'stop'], 'enabled': False, 'hidden': True}


def test_slacs_invalid_or_failed_discovery_is_not_detection_and_hides_follow():
    result = run("""
      let reply={available:true,session_id:'one',status:'error'};
      const h=followHarness({bridgeOverrides:{async slacs_discovery_state(){return reply;}}}),m=h.mounted;
      await m.pollSlacsDiscovery();
      const malformed={hidden:h.element('stage-follow-control').hidden,detected:m.state.slacs.available};
      reply={available:true,session_id:'',status:'running'};await m.pollSlacsDiscovery();
      const missingId={hidden:h.element('stage-follow-control').hidden,detected:m.state.slacs.available};
      h.windowListeners.pagehide();
      return {malformed,missingId,intervals:h.intervals.size};
    """)
    assert result == {'malformed': {'hidden': True, 'detected': False},
                      'missingId': {'hidden': True, 'detected': False}, 'intervals': 0}


def test_slacs_discovery_timeout_hides_follow_and_ignores_late_reply():
    result = run("""
      let reply,calls=0;
      const h=followHarness({bridgeOverrides:{slacs_discovery_state(){
        calls++;return calls===1?new Promise(resolve=>reply=resolve):
          Promise.resolve({available:true,session_id:'new',status:'running'});}}}),m=h.mounted;
      const first=m.pollSlacsDiscovery();
      [...h.timers.values()].find(timer=>timer.delay===3000).fn();await first;
      const hiddenAfterTimeout=h.element('stage-follow-control').hidden;
      await m.pollSlacsDiscovery();
      reply({available:true,session_id:'old',status:'running'});
      for(let i=0;i<5;i++)await Promise.resolve();
      return {hiddenAfterTimeout,session:m.state.slacs.session_id,hidden:h.element('stage-follow-control').hidden,calls};
    """)
    assert result == {'hiddenAfterTimeout': True, 'session': 'new', 'hidden': False, 'calls': 2}


LATE_FOLLOW = """
  let process={available:true,session_id:'one',status:'running'};const replies=[];
  const h=followHarness({bridgeOverrides:{async slacs_discovery_state(){return {...process};},
    stage_follow_state(){return new Promise(resolve=>replies.push(resolve));}}}),m=h.mounted;
  await m.pollSlacsDiscovery();await m.startStageFollow();await m.toggleLock();
  const lost='SLACS program stopped or changed. Follow stopped; reconnect manually.';
  const reply=(seq,dx,dy)=>({enabled:true,session_id:'session-one',seq,status:'following',displacement_um:[dx,dy]});
  const settle=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
  const camera=()=>JSON.stringify(api.camera(h.viewer));
  const pollTimers=()=>[...h.timers.values()].filter(timer=>timer.delay===50).length;
"""


def test_follow_reply_computed_before_loss_is_dropped_once_the_revocation_arrives():
    """Reviewer's interleaving: the reply was computed before the backend saw the loss."""
    result = run(LATE_FOLLOW + """
      const before=camera(),pending=m.pollStageFollow();
      process={available:false,session_id:null,status:'not_running'};
      const revoked=h.win.nd2TranslucentRevokeFollow({session_id:'session-one',message:lost});
      replies[0](reply(1,10,20));await pending;await settle();
      const afterReply=camera();
      await m.pollSlacsDiscovery();await settle();
      return {revoked,movedByLateReply:afterReply!==before,movedLater:camera()!==before,
        enabled:m.state.follow.enabled,status:m.state.follow.status,pollTimers:pollTimers(),
        notice:h.element('stage-follow-disconnected').textContent,
        noticeHidden:h.element('stage-follow-disconnected').hidden,calls:h.followCalls};
    """)
    assert result == {"revoked": True, "movedByLateReply": False, "movedLater": False,
                      "enabled": False, "status": "paused", "pollTimers": 0,
                      "notice": "SLACS program stopped or changed. Follow stopped; reconnect manually.",
                      "noticeHidden": False, "calls": ["start", "stop"]}


def test_reply_delivered_before_the_revocation_moves_once_and_nothing_after_it_does():
    """The boundary: a reply that reaches the page first carries motion from before the loss."""
    result = run(LATE_FOLLOW + """
      const before=camera(),first=m.pollStageFollow();
      replies[0](reply(1,10,20));await first;await settle();
      const afterFirst=camera();
      const second=[...h.timers.values()].find(timer=>timer.delay===50).fn();
      await settle();
      h.win.nd2TranslucentRevokeFollow({session_id:'session-one',message:lost});
      replies[1](reply(2,30,40));await second;await settle();
      return {firstMoved:afterFirst!==before,movedAfterRevocation:camera()!==afterFirst,
        polls:replies.length,enabled:m.state.follow.enabled,pollTimers:pollTimers()};
    """)
    assert result == {"firstMoved": True, "movedAfterRevocation": False, "polls": 2,
                      "enabled": False, "pollTimers": 0}


def test_revocation_for_an_older_receiver_leaves_the_current_follow_running():
    result = run(LATE_FOLLOW + """
      const ignored=h.win.nd2TranslucentRevokeFollow({session_id:'session-zero',message:lost});
      const before=camera(),pending=m.pollStageFollow();
      replies[0](reply(1,10,20));await pending;await settle();
      return {ignored,moved:camera()!==before,enabled:m.state.follow.enabled,
        status:m.state.follow.status,noticeHidden:h.element('stage-follow-disconnected').hidden,calls:h.followCalls};
    """)
    assert result == {"ignored": False, "moved": True, "enabled": True, "status": "following",
                      "noticeHidden": True, "calls": ["start"]}


def test_revocation_during_a_pending_start_discards_the_late_session():
    result = run("""
      let finish;const calls=[];
      const h=followHarness({bridgeOverrides:{start_stage_follow(){calls.push('start');return new Promise(resolve=>finish=resolve);},
        async stop_stage_follow(){calls.push('stop');return {ok:true};}}}),m=h.mounted;
      await m.pollSlacsDiscovery();
      const starting=m.startStageFollow();for(let i=0;i<4;i++)await Promise.resolve();
      const revoked=h.win.nd2TranslucentRevokeFollow({session_id:'session-one',message:'lost'});
      finish({ok:true,session_id:'session-one'});await starting;
      for(let i=0;i<10;i++)await Promise.resolve();
      return {revoked,calls,enabled:m.state.follow.enabled,status:m.state.follow.status,
        pollTimers:[...h.timers.values()].filter(timer=>timer.delay===50).length};
    """)
    assert result == {"revoked": True, "calls": ["start", "stop"], "enabled": False,
                      "status": "paused", "pollTimers": 0}


def test_revocation_forgets_detection_until_a_fresh_discovery_reply():
    result = run("""
      let process={available:true,session_id:'one',status:'running'},stale;let discoveryCalls=0;
      const h=followHarness({bridgeOverrides:{slacs_discovery_state(){discoveryCalls++;
        if(discoveryCalls===2)return new Promise(resolve=>stale=resolve);return Promise.resolve({...process});}}}),m=h.mounted;
      await m.pollSlacsDiscovery();await m.startStageFollow();
      const inFlight=m.pollSlacsDiscovery();  // discovery reply computed before the loss, still on its way
      process={available:true,session_id:'two',status:'running'};
      h.win.nd2TranslucentRevokeFollow({session_id:'session-one',message:'lost'});
      const right={hidden:h.element('stage-follow-control').hidden,button:h.element('stage-follow').disabled};
      for(let i=0;i<10;i++)await Promise.resolve();
      stale({available:true,session_id:'one',status:'running'});await inFlight;
      for(let i=0;i<10;i++)await Promise.resolve();
      return {right,session:m.state.slacs.session_id,hidden:h.element('stage-follow-control').hidden,
        enabled:m.state.follow.enabled,stops:h.followCalls.filter(call=>call==='stop').length,discoveryCalls};
    """)
    assert result == {"right": {"hidden": True, "button": True}, "session": "two", "hidden": False,
                      "enabled": False, "stops": 1, "discoveryCalls": 3}


def test_revocation_without_an_active_follow_or_after_close_changes_nothing():
    result = run("""
      const h=followHarness(),m=h.mounted;await m.pollSlacsDiscovery();
      const idle=h.win.nd2TranslucentRevokeFollow({session_id:'session-one',message:'lost'});
      const idleState={status:m.state.follow.status,noticeHidden:h.element('stage-follow-disconnected').hidden};
      await m.startStageFollow();h.windowListeners.pagehide();
      for(let i=0;i<10;i++)await Promise.resolve();
      const calls=h.followCalls.slice();
      const closed=h.win.nd2TranslucentRevokeFollow({session_id:'session-one',message:'lost'});
      return {idle,idleState,closed,callsAfterClose:h.followCalls.length===calls.length};
    """)
    assert result == {"idle": False, "idleState": {"status": "off", "noticeHidden": True},
                      "closed": False, "callsAfterClose": True}


@pytest.mark.parametrize("failure", ["session", "rejection", "watchdog"])
def test_stage_connection_failures_pause_without_any_pan(failure):
    result = run(f"""
      let finish;const failure={json.dumps(failure)};
      const h=followHarness({{bridgeOverrides:{{stage_follow_state(){{
        if(failure==='rejection')return Promise.reject(new Error('connection lost'));
        if(failure==='watchdog')return new Promise(resolve=>finish=resolve);
        return Promise.resolve({{enabled:true,session_id:'different',seq:1,status:'following',displacement_um:[10,20]}});
      }}}}}}),m=h.mounted;
      await m.startStageFollow();const before=api.camera(h.viewer),poll=m.pollStageFollow();
      if(failure==='watchdog'){{
        [...h.timers.values()].find(timer=>timer.delay===3000).fn();
        finish({{enabled:true,session_id:'session-one',seq:1,status:'following',displacement_um:[10,20]}});
      }}
      await poll;
      return {{status:m.state.follow.status,unchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer)),timers:h.timers.size}};
    """)
    assert result == {"status": "paused", "unchanged": True, "timers": 0}


@pytest.mark.parametrize("pixel_size", [None, [], [1], [0, 1], [1, -1], ["1", 1]])
def test_stage_follow_requires_positive_numeric_y_x_pixel_size(pixel_size):
    result = run(f"""
      const h=followHarness({{infoOverrides:{{pixelSizeUm:{json.dumps(pixel_size)}}}}});
      return {{accepted:await h.mounted.startStageFollow(),disabled:h.element('stage-follow').disabled,
        calls:h.followCalls,message:h.element('stage-follow-message').textContent}};
    """)
    assert result == {"accepted": False, "disabled": True, "calls": [],
                      "message": "A calibrated pixel size is needed."}


def test_stage_settings_editors_keep_keyboard_input_without_roi_or_window_shortcuts():
    result = run("""
      const h=followHarness({initialContext:{rois:[{x:100,y:100,w:4,h:4},
        {x:200,y:100,w:4,h:4},{x:300,y:100,w:4,h:4}],roiIndex:1}}),m=h.mounted;
      const before=api.camera(h.viewer);let prevented=0,editor;
      for(const tagName of ['INPUT','SELECT','TEXTAREA','DIV']){
        editor={tagName,isContentEditable:tagName==='DIV',closest(selector){
          return selector.includes('#stage-follow-settings')?h.element('stage-follow-settings'):null;}};
        for(const key of ['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End','l','o',' ',',','.']){
          h.documentListeners.keydown({key,target:editor,ctrlKey:key==='o',preventDefault(){prevented++;}});
        }
      }
      const editing={prevented,native:h.nativeCalls.slice(),roi:m.state.roiIndex,locked:m.state.locked,
        cameraUnchanged:JSON.stringify(before)===JSON.stringify(api.camera(h.viewer))};
      h.documentListeners.keydown({key:'Escape',target:editor,preventDefault(){prevented++;}});
      await Promise.resolve();
      return {editing,prevented,native:h.nativeCalls};
    """)
    assert result == {"editing": {"prevented": 0, "native": [], "roi": 1,
                                  "locked": False, "cameraUnchanged": True},
                      "prevented": 1, "native": [["close"]]}


@pytest.mark.parametrize("source_flip", [False, True])
@pytest.mark.parametrize("mirror", ["undefined", "true", "false", "'yes'"])
def test_overlay_shows_exactly_the_main_viewer_orientation_and_ignores_an_old_mirror_setting(source_flip, mirror):
    result = run(f"""
      const original={{...context,flip:{str(source_flip).lower()},mirror_scan:{mirror}}};
      const before=JSON.stringify(original),h=harness({{initialContext:original}});
      return {{effective:h.viewer.viewport.getFlip(),sourceUnchanged:before===JSON.stringify(original),
        camera:api.camera(h.viewer),rotation:h.viewer.viewport.getRotation()}};
    """)
    assert result["effective"] is source_flip
    assert result["sourceUnchanged"] is True
    assert result["camera"] == {"center": {"x": .4, "y": .25}, "zoom": 2}
    assert result["rotation"] == 90


def test_the_overlay_has_no_orientation_settings_and_two_follow_flips():
    page = (MODULE.parent / "translucent.html").read_text(encoding="utf-8")
    for removed in ("overlay-mirror", "Mirror image", "stage-follow-angle", "stage-follow-flip-x",
                    "stage-follow-flip-y", "Flip stage", "Stage → image alignment"):
        assert removed not in page
    # The fake DOM makes any element on demand, so the page's own ids are pinned here.
    for control in ("stage-follow-step", "stage-follow-step-auto", "stage-follow-step-label",
                    "stage-follow-step-hint", "stage-follow-roughness", "stage-follow-flip-ud",
                    "stage-follow-flip-lr", "stage-follow-flip-hint"):
        assert f'id="{control}"' in page
    # The flips name their keys: SLACS's own Mirror labels are crossed (Horizontal reverses W/S).
    assert 'id="stage-follow-flip-ud" type="checkbox" /> Flip W/S' in page
    assert 'id="stage-follow-flip-lr" type="checkbox" /> Flip A/D' in page
    assert "never the image" in page
    assert page.index("directions shown on screen") < page.index("stage-follow-flip-ud")
    assert 'id="stage-follow-step-auto" type="checkbox" checked' in page
    assert "Read Roughness from SLACS" in page and "Fallback step if Roughness can't be read" in page
    assert "directions shown on screen" in page and "main viewer" in page
    result = run("""
      const m=followHarness().mounted;
      return {mirror:'mirrorScan' in m.state,alignment:'alignment' in m.state.follow,
        setters:['setMirrorScan','setStageAlignment'].filter(name=>name in m),pure:typeof api.screenImageDelta,
        old:typeof api.stageImageDelta};
    """)
    assert result == {"mirror": False, "alignment": False, "setters": [], "pure": "function", "old": "undefined"}


def test_rotating_the_view_after_handoff_changes_follow_to_match_what_is_shown():
    result = run("""
      const h=followHarness({initialContext:{rotation:0,flip:false}}),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[10,20]});await m.pollStageFollow();
      const upright={...m.state.follow.lastDelta};
      h.viewer.viewport.setRotation(90);h.viewer.viewport.setFlip(true);
      Object.assign(h.snapshot,{seq:2,displacement_um:[20,40]});await m.pollStageFollow();
      return {upright,turned:m.state.follow.lastDelta};
    """)
    # [Y, X] = [2, .5] um/px: unrotated, 10 um right is 20 X px and 20 um down is 10 Y px.
    assert result["upright"] == {"x": 20, "y": 10}
    # Turned 90 degrees and flipped, the same screen move runs along the other image axes.
    assert result["turned"] == {"x": 40, "y": 5}


def test_step_input_defaults_to_ten_and_is_shown_in_the_settings():
    result = run("""
      const h=followHarness(),m=h.mounted;
      return {step:m.state.stepUm,value:h.element('stage-follow-step').value,
        count:h.element('stage-follow-count').textContent};
    """)
    assert result == {"step": 10, "value": "10", "count": "Key presses: 0"}


def test_step_change_is_clamped_and_remembered_in_local_storage():
    result = run("""
      const h=followHarness(),m=h.mounted,input=h.element('stage-follow-step');
      input.value='25';const accepted=input.listeners.change();
      const stored=h.storage.get('nd2wsi.stageFollow.stepUm');
      input.value='0';const rejectedLow=input.listeners.change();
      input.value='99999';const rejectedHigh=input.listeners.change();
      return {accepted,stored,step:m.state.stepUm,value:input.value,rejectedLow,rejectedHigh};
    """)
    assert result == {"accepted": True, "stored": "25", "step": 25, "value": "25",
                      "rejectedLow": False, "rejectedHigh": False}


def test_step_input_is_disabled_while_following_and_passed_to_start():
    result = run("""
      let startArgs=null;
      const h=followHarness({bridgeOverrides:{async start_stage_follow(opts){startArgs=opts;
        return {ok:true,session_id:'session-one',token:'never',url:'http://127.0.0.1:1/motion',protocol:'test'};}}});
      const m=h.mounted,input=h.element('stage-follow-step');
      m.setStepUm(2.5);
      const beforeDisabled=input.disabled;
      await m.startStageFollow();
      const afterDisabled=input.disabled;
      const rejectedWhileFollowing=m.setStepUm(7);
      return {startArgs,beforeDisabled,afterDisabled,rejectedWhileFollowing,step:m.state.stepUm};
    """)
    # Roughness is read from SLACS by default; the step is then the fallback.
    assert result["startArgs"] == {"source": "keys", "step_um": 2.5, "step_source": "slacs"}
    assert result["beforeDisabled"] is False and result["afterDisabled"] is True
    assert result["rejectedWhileFollowing"] is False and result["step"] == 2.5


def test_reading_roughness_is_on_by_default_and_labels_the_step_as_its_fallback():
    result = run("""
      const h=followHarness(),m=h.mounted,box=h.element('stage-follow-step-auto'),out=h.element('stage-follow-roughness');
      return {auto:m.state.stepAuto,checked:box.checked,disabled:box.disabled,
        label:h.element('stage-follow-step-label').textContent,hint:h.element('stage-follow-step-hint').textContent,
        roughness:out.textContent,hidden:out.hidden};
    """)
    hint = result.pop("hint")
    assert result == {"auto": True, "checked": True, "disabled": False,
                      "label": "Fallback",
                      "roughness": "SLACS Roughness is read while Follow runs", "hidden": False}
    assert "Mirror Horizontal and Mirror Vertical reverse W/S and A/D" in hint


def test_turning_roughness_reading_off_is_remembered_fixed_while_following_and_sends_a_manual_step():
    result = run("""
      let startArgs=null;
      const h=followHarness({bridgeOverrides:{async start_stage_follow(opts){startArgs=opts;
        return {ok:true,session_id:'session-one',token:'never',url:'http://127.0.0.1:1/motion',protocol:'test'};}}});
      const m=h.mounted,box=h.element('stage-follow-step-auto'),out=h.element('stage-follow-roughness');
      box.checked=false;const accepted=box.listeners.change();
      const off={stored:h.storage.get('nd2wsi.stageFollow.stepAuto'),label:h.element('stage-follow-step-label').textContent,
        hint:h.element('stage-follow-step-hint').textContent,hidden:out.hidden,text:out.textContent};
      const notBoolean=m.setStepAuto('yes');
      await m.startStageFollow();
      Object.assign(h.snapshot,{keys:{step_source:'manual',step_um:10,roughness_um:null,controls_ok:false}});
      await m.pollStageFollow();
      const running={disabled:box.disabled,hidden:out.hidden,rejected:m.setStepAuto(true),
        auto:m.state.stepAuto,checked:box.checked,stored:h.storage.get('nd2wsi.stageFollow.stepAuto')};
      await m.stopStageFollow();
      const reenabled=m.setStepAuto(true);
      return {accepted,off,notBoolean,startArgs,running,reenabled,afterDisabled:box.disabled,
        stored:h.storage.get('nd2wsi.stageFollow.stepAuto'),hidden:out.hidden};
    """)
    assert result["accepted"] is True and result["notBoolean"] is False
    assert result["off"] == {"stored": "false", "label": "Step", "hidden": True, "text": "",
                             "hint": "Set this to SLACS's Roughness (1 Roughness = 1 µm per press). "
                                     "Counts W/A/S/D only while SLACS is in front."}
    assert result["startArgs"] == {"source": "keys", "step_um": 10, "step_source": "manual"}
    # Fixed for a run, like the step: a change while following is refused and repainted.
    assert result["running"] == {"disabled": True, "hidden": True, "rejected": False, "auto": False,
                                 "checked": False, "stored": "false"}
    assert result["reenabled"] is True and result["afterDisabled"] is False
    assert result["stored"] == "true" and result["hidden"] is False


def test_a_remembered_off_choice_is_restored_and_blocked_storage_still_reads_roughness():
    result = run("""
      const off=followHarness({stored:{'nd2wsi.stageFollow.stepAuto':'false'}});
      const garbage=followHarness({stored:{'nd2wsi.stageFollow.stepAuto':'maybe'}});
      const blocked=followHarness({blockStorage:true});
      const blockedDefault=blocked.mounted.state.stepAuto;
      const blockedChecked=blocked.element('stage-follow-step-auto').checked;
      const changed=blocked.mounted.setStepAuto(false);
      return {off:off.mounted.state.stepAuto,offChecked:off.element('stage-follow-step-auto').checked,
        offHidden:off.element('stage-follow-roughness').hidden,garbage:garbage.mounted.state.stepAuto,
        blockedDefault,blockedChecked,changed,blocked:blocked.mounted.state.stepAuto,
        blockedStep:blocked.mounted.state.stepUm};
    """)
    # Storage that throws still starts with Roughness reading on.
    assert result == {"off": False, "offChecked": False, "offHidden": True, "garbage": True,
                      "blockedDefault": True, "blockedChecked": True,
                      "changed": True, "blocked": False, "blockedStep": 10}


def test_roughness_output_shows_the_slacs_reading_busy_and_unreadable_states_from_the_follow_snapshot():
    result = run("""
      const h=followHarness({infoOverrides:{pixelSizeUm:[.5,.5]}}),m=h.mounted,out=h.element('stage-follow-roughness');
      await m.startStageFollow();await m.toggleLock();
      const texts=[];
      const show=async keys=>{Object.assign(h.snapshot,{keys});await m.pollStageFollow();texts.push(out.textContent);};
      const base={source:'keys',running:true,step_um:2.5,step_source:'slacs',counted:0,slacs_in_front:true};
      await show({...base,roughness_um:10,controls_ok:true,slacs_busy:false,mirror_h:false,mirror_v:false});
      await show({...base,roughness_um:1,controls_ok:true,slacs_busy:false,mirror_h:true,mirror_v:null});
      await show({...base,roughness_um:10,controls_ok:false,slacs_busy:true,mirror_h:false,mirror_v:false});
      await show({...base,roughness_um:null,controls_ok:false,slacs_busy:true,mirror_h:null,mirror_v:null});
      await show({...base,roughness_um:null,controls_ok:false,slacs_busy:false,mirror_h:null,mirror_v:null});
      await show({...base,roughness_um:10,controls_ok:false,slacs_busy:false,mirror_h:false,mirror_v:false});
      const paused=m.state.follow.status;
      await m.stopStageFollow();texts.push(out.textContent);
      return {texts,paused};
    """)
    assert result["paused"] == "waiting"  # an unreadable Roughness never pauses Follow
    assert result["texts"] == [
        "10 µm · 20.0 px · Mirror off/off",
        "1 µm · 2.0 px · Mirror on/unknown",
        "SLACS busy — last Roughness 10 µm",
        "SLACS busy — using 2.5 µm",
        "SLACS Roughness unreadable — using 2.5 µm",
        # The last good Roughness is still what each press moves by.
        "SLACS Roughness unreadable — using 10 µm",
        "SLACS Roughness is read while Follow runs",
    ]


def test_roughness_text_converts_at_each_pixel_axis_and_rejects_unusable_readings():
    result = run("""
      const keys={step_um:10,controls_ok:true,slacs_busy:false,mirror_h:false,mirror_v:true};
      const square={x:1,y:1};
      return {anisotropic:api.slacsRoughnessText({...keys,roughness_um:10},10,{x:.5,y:2}),
        uncalibrated:api.slacsRoughnessText({...keys,roughness_um:10},10,null),
        invalid:[0,-5,20000,'10',NaN,Infinity,true,null,undefined].map(roughness_um=>
          api.slacsRoughnessText({...keys,roughness_um},10,square)),
        pageFallback:api.slacsRoughnessText({controls_ok:false,roughness_um:null,step_um:0},7,square),
        idle:[null,undefined,'keys'].map(value=>api.slacsRoughnessText(value,10,square)),
        largest:api.slacsRoughnessText({...keys,roughness_um:1000},10,{x:.660165814209375,y:.660165814209375})};
    """)
    assert result["anisotropic"] == "SLACS Roughness: 10 µm = X 20.0 · Y 5.0 px · Mirror H off, V on"
    assert result["uncalibrated"] == "SLACS Roughness: 10 µm · Mirror H off, V on"
    assert result["invalid"] == ["SLACS Roughness unreadable — using 10 µm"] * 9
    assert result["pageFallback"] == "SLACS Roughness unreadable — using 7 µm"
    assert result["idle"] == ["SLACS Roughness is read while Follow runs"] * 3
    assert result["largest"] == "SLACS Roughness: 1000 µm = 1514.8 px · Mirror H off, V on"


def test_waiting_and_following_status_texts_mention_slacs_keys():
    result = run("""
      const h=followHarness(),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();
      const waiting=h.element('stage-follow-status').textContent;
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[1,2],keys:{counted:4,slacs_in_front:true}});
      await m.pollStageFollow();
      return {waiting,following:h.element('stage-follow-status').textContent,
        count:h.element('stage-follow-count').textContent};
    """)
    assert result == {"waiting": "Waiting for W/A/S/D in SLACS",
                      "following": "Following SLACS keys", "count": "Key presses: 4"}


def test_status_shows_slacs_not_in_front_without_pausing():
    result = run("""
      const h=followHarness(),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();
      Object.assign(h.snapshot,{seq:0,status:'waiting',displacement_um:[0,0],keys:{counted:0,slacs_in_front:false}});
      await m.pollStageFollow();
      return {status:h.element('stage-follow-status').textContent,
        data:h.element('stage-follow-status').dataset.status,
        followStatus:m.state.follow.status,timers:h.timers.size};
    """)
    # "Not in front" is a status hint only; following is not paused and keeps polling.
    assert result["status"] == "SLACS not in front"
    assert result["data"] == "not-in-front" and result["followStatus"] == "waiting"
    assert result["timers"] == 1


def test_pause_after_slacs_not_in_front_shows_paused():
    result = run("""
      const h=followHarness(),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();
      Object.assign(h.snapshot,{seq:0,status:'waiting',displacement_um:[0,0],keys:{counted:0,slacs_in_front:false}});
      await m.pollStageFollow();
      const before=h.element('stage-follow-status').textContent;
      Object.assign(h.snapshot,{status:'paused',message:'Stage observations stopped.'});
      await m.pollStageFollow();
      return {before,status:h.element('stage-follow-status').textContent,
        data:h.element('stage-follow-status').dataset.status,
        followStatus:m.state.follow.status,timers:h.timers.size};
    """)
    # Polling stops on a pause, so a stale "not in front" hint must not mask it.
    assert result =={"before": "SLACS not in front", "status": "Paused", "data": "paused",
                      "followStatus": "paused", "timers": 0}


def test_client_errors_are_forwarded_rate_limited_and_never_throw():
    result = run("""
      const logged=[];
      const h=followHarness({bridgeOverrides:{log_client_event(payload){logged.push(payload);return {ok:true};}}}),m=h.mounted;
      h.windowListeners.error({message:'boom',filename:'a.js',lineno:1,colno:2,error:{stack:'trace'}});
      h.windowListeners.unhandledrejection({reason:{message:'rejected',stack:'rstack'}});
      for(let i=0;i<40;i++)h.windowListeners.error({message:'flood'});
      return {first:logged[0],second:logged[1],total:logged.length};
    """)
    assert result["first"] == {"source": "translucent", "kind": "error", "message": "boom",
                               "where": "a.js:1:2", "stack": "trace"}
    assert result["second"]["kind"] == "unhandledrejection" and result["second"]["message"] == "rejected"
    assert result["total"] == 20  # rate limited to 20 per window


def test_missing_client_logger_is_tolerated():
    result = run("""
      const h=followHarness(),m=h.mounted;
      let threw=false;
      try{h.windowListeners.error({message:'boom'});}catch(_){threw=true;}
      return {threw};
    """)
    assert result == {"threw": False}


# Every entry of the bundled OpenSeadragon key table: (keyCode, Shift).
OSD_KEYS = [(38, False), (38, True), (40, False), (40, True), (37, False), (39, False),
            (187, False), (189, False), (48, False), (87, False), (87, True), (83, False),
            (83, True), (65, False), (68, False), (82, False), (82, True), (70, False),
            (74, False), (75, False)]


@pytest.mark.parametrize(("key_code", "shift"), OSD_KEYS,
                         ids=[f"{code}{'-shift' if shift else ''}" for code, shift in OSD_KEYS])
def test_openseadragon_keys_cannot_rotate_flip_pan_or_zoom_the_overlay(key_code, shift):
    # Drive the bundled OSD keyboard action itself: without the tracing
    # window's handler the key moves the view, with it the key does nothing.
    result = run(r"""
      const fs=require('fs'),vm=require('vm'),path=require('path');
      const vendor=fs.readFileSync(path.join(path.dirname(process.argv[1]),
        'vendor/openseadragon/openseadragon.min.js'),'utf8');
      const at=vendor.indexOf('this.raiseEvent("canvas-key",');
      if(at<0)throw Error('Bundled OSD keyboard structure changed; inspect the real handler');
      const action=vm.runInNewContext('('+vendor.slice(vendor.lastIndexOf('function ',at),
        vendor.indexOf('function ',at))+')',{m:{Point:function(x,y){this.x=x;this.y=y;}}});
      const h=harness(),v=h.viewer,acted=[];
      Object.assign(v,{panHorizontal:true,panVertical:true,pixelsPerArrowPress:40,rotationIncrement:90,
        raiseEvent(name,args){if(v.handlers[name])v.handlers[name](args);},
        goToPreviousPage(){acted.push('page');},goToNextPage(){acted.push('page');}});
      Object.assign(v.viewport,{flipped:false,applyConstraints(){},deltaPointsFromPixels:point=>point,
        panBy(){acted.push('pan');},zoomBy(){acted.push('zoom');},goHome(){acted.push('home');},
        toggleFlip(){acted.push('flip');}});
      const press=()=>{
        const calls=v.calls.length,count=acted.length;
        action.call(v,{keyCode:KEY_CODE,shift:SHIFT,ctrl:false,alt:false,meta:false,originalEvent:{}});
        return acted.slice(count).concat(v.calls.slice(calls).map(call=>call[0]));
      };
      const blocked=press(),handler=v.handlers['canvas-key'];
      delete v.handlers['canvas-key'];
      return {registered:typeof handler,blocked,unblocked:press()};
    """.replace("KEY_CODE", str(key_code)).replace("SHIFT", json.dumps(shift)))
    assert result["registered"] == "function"
    assert result["blocked"] == []
    assert result["unblocked"], "the key should act in OpenSeadragon without the handler"


def test_follow_flips_show_the_context_and_name_the_format():
    result = run("""
      const bridge={async set_stage_follow_flips(){return {ok:true};}};
      const nd2=followHarness({initialContext:{source_format:'nd2',follow_flips:{flip_x:false,flip_y:true}},
        bridgeOverrides:bridge});
      const odd=followHarness({initialContext:{source_format:'bmp',follow_flips:{flip_x:'yes',flip_y:1}},
        bridgeOverrides:bridge});
      const czi=followHarness({initialContext:{source_format:'czi'},bridgeOverrides:bridge});
      const lif=followHarness({initialContext:{source_format:'lif'},bridgeOverrides:bridge});
      const ometiff=followHarness({initialContext:{source_format:'ometiff'},bridgeOverrides:bridge});
      const tiff=followHarness({initialContext:{source_format:'tiff'},bridgeOverrides:bridge});
      const qptiff=followHarness({initialContext:{source_format:'qptiff'},bridgeOverrides:bridge});
      const sdpc=followHarness({initialContext:{source_format:'sdpc'},bridgeOverrides:bridge});
      const plain=followHarness();  // an older context and a bridge without the method
      const show=h=>({ud:h.element('stage-follow-flip-ud').checked,lr:h.element('stage-follow-flip-lr').checked,
        disabled:[h.element('stage-follow-flip-ud').disabled,h.element('stage-follow-flip-lr').disabled],
        hint:h.element('stage-follow-flip-hint').textContent});
      const check=value=>{const v=api.validateContext({...context,...value},context.slide_url);
        return [v.source_format,v.follow_flips];};
      const colOk=api.validateContext({...context,query:'?c=0,1&col=FF00FF,,00FFFF&g=gen1'},context.slide_url).query;
      let colBad=false;
      try{api.validateContext({...context,query:'?c=0&col=ZZZZZZ&g=gen1'},context.slide_url);}catch(_){colBad=true;}
      return {nd2:show(nd2),odd:show(odd),czi:show(czi).hint,lif:show(lif).hint,
        ometiff:show(ometiff).hint,tiff:show(tiff).hint,qptiff:show(qptiff).hint,
        sdpc:show(sdpc).hint,plain:show(plain),
        validated:check({source_format:'constructor',follow_flips:{flip_x:true,flip_y:'true'}}),
        older:check({}),
        colOk,colBad,
        formats:['nd2','czi','lif','ometiff','tiff','qptiff','svs','sdpc','jpeg','png','other','PNG',7].map(f=>check({source_format:f})[0])};
    """)
    assert result["nd2"] == {"ud": True, "lr": False, "disabled": [False, False],
                             "hint": "Reverses Follow's movement only, never the image. "
                                     "Remembered for ND2 files on this PC."}
    assert result["odd"]["ud"] is False and result["odd"]["lr"] is False
    assert result["odd"]["hint"].endswith("Remembered for other image types on this PC.")
    assert result["czi"].endswith("Remembered for CZI files on this PC.")
    assert result["lif"].endswith("Remembered for LIF files on this PC.")
    assert result["ometiff"].endswith("Remembered for OME-TIFF files on this PC.")
    assert result["tiff"].endswith("Remembered for TIFF files on this PC.")
    assert result["qptiff"].endswith("Remembered for QPTIFF files on this PC.")
    assert result["sdpc"].endswith("Remembered for SDPC files on this PC.")
    assert result["plain"]["disabled"] == [True, True] and result["plain"]["ud"] is False
    assert result["validated"] == ["other", {"flip_x": True, "flip_y": False}]
    assert result["older"] == ["other", {"flip_x": False, "flip_y": False}]
    assert "col=FF00FF%2C%2C00FFFF" in result["colOk"] and result["colBad"] is True
    assert result["formats"] == [
        "nd2", "czi", "lif", "ometiff", "tiff", "qptiff", "svs", "sdpc", "jpeg", "png", "other", "other", "other"
    ]


def test_a_flip_toggle_calls_the_bridge_stays_live_while_following_and_never_turns_the_image():
    result = run("""
      const args=[];
      const h=followHarness({initialContext:{source_format:'nd2'},bridgeOverrides:{async set_stage_follow_flips(value){
        args.push(value);return {ok:true,changed:true,flip_x:value.flip_x,flip_y:value.flip_y,source_format:'nd2',saved:true};}}});
      const m=h.mounted,ud=h.element('stage-follow-flip-ud'),lr=h.element('stage-follow-flip-lr');
      await m.startStageFollow();await m.toggleLock();
      const camera=JSON.stringify(api.camera(h.viewer)),calls=h.viewer.calls.length,keys=[...h.storage.keys()];
      const live={ud:ud.disabled,lr:lr.disabled,step:h.element('stage-follow-step').disabled};
      ud.checked=true;const accepted=await ud.listeners.change();
      lr.checked=true;await lr.listeners.change();
      lr.checked=false;await lr.listeners.change();
      const unchanged=await m.setFollowFlips({x:false,y:true});
      const toggled={camera:JSON.stringify(api.camera(h.viewer)),calls:h.viewer.calls.slice(calls).map(c=>c[0])};
      // Follow keeps applying differences of the cumulative displacement, flipped or not:
      // the app flips the key's move, so the page must not flip it again.
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[0,10]});await m.pollStageFollow();
      const plain=followHarness({initialContext:{source_format:'nd2'}});
      await plain.mounted.startStageFollow();await plain.mounted.toggleLock();
      Object.assign(plain.snapshot,{seq:1,status:'following',displacement_um:[0,10]});await plain.mounted.pollStageFollow();
      return {accepted,unchanged,args,live,state:m.state.followFlips,checked:[ud.checked,lr.checked],
        disabled:[ud.disabled,lr.disabled],orientation:h.viewer.calls.slice(calls).map(c=>c[0]).filter(c=>c==='flip'||c==='rotate'),
        cameraUnchangedByFlips:camera===toggled.camera,callsByFlips:toggled.calls,
        moved:JSON.stringify(api.camera(h.viewer))!==camera,
        delta:m.state.follow.lastDelta,plainDelta:plain.mounted.state.follow.lastDelta,
        sameCamera:JSON.stringify(api.camera(h.viewer))===JSON.stringify(api.camera(plain.viewer)),
        storage:[...h.storage.keys()].filter(k=>!keys.includes(k)),
        rotation:h.viewer.viewport.getRotation(),flip:h.viewer.viewport.getFlip(),hint:h.element('stage-follow-flip-hint').textContent,
        enabled:m.state.follow.enabled,locked:m.state.locked,seq:m.state.follow.seq};
    """)
    assert result["accepted"] is True and result["unchanged"] is True
    assert result["args"] == [{"flip_x": False, "flip_y": True}, {"flip_x": True, "flip_y": True},
                              {"flip_x": False, "flip_y": True}]
    # Unlike the step, the flips stay live while following and locked.
    assert result["live"] == {"ud": False, "lr": False, "step": True}
    assert result["state"] == {"x": False, "y": True} and result["checked"] == [True, False]
    assert result["disabled"] == [False, False]
    assert result["orientation"] == [] and result["rotation"] == 90 and result["flip"] is True
    assert result["cameraUnchangedByFlips"] is True and result["callsByFlips"] == []
    # The poll then moved it exactly as an overlay that was never flipped.
    assert result["moved"] is True and result["sameCamera"] is True
    assert result["delta"] == result["plainDelta"] and any(result["delta"].values())
    assert result["storage"] == []  # never remembered in the page
    assert result["hint"].endswith("Remembered for ND2 files on this PC.")
    assert result["enabled"] is True and result["locked"] is True and result["seq"] == 1


def test_a_failed_or_missing_flip_bridge_rolls_back_and_pending_blocks_a_second_toggle():
    result = run("""
      const replies=[],args=[];
      const h=followHarness({initialContext:{source_format:'png'},bridgeOverrides:{set_stage_follow_flips(value){
        args.push(value);return new Promise(resolve=>replies.push(resolve));}}});
      const m=h.mounted,ud=h.element('stage-follow-flip-ud'),lr=h.element('stage-follow-flip-lr'),
        hint=()=>h.element('stage-follow-flip-hint').textContent;
      ud.checked=true;const first=ud.listeners.change();
      const pending={ud:ud.disabled,lr:lr.disabled,state:{...m.state.followFlips}};
      lr.checked=true;const blocked=await lr.listeners.change();
      const afterBlocked={lr:lr.checked,calls:args.length};
      replies[0]({ok:false,flip_x:false,flip_y:false,message:'This translucent viewer is closed.'});
      const failed=await first;
      const rolledBack={state:{...m.state.followFlips},ud:ud.checked,disabled:ud.disabled,hint:hint()};
      ud.checked=true;const second=ud.listeners.change();
      replies[1]({ok:true,changed:true,flip_x:false,flip_y:true,source_format:'png',saved:true});
      const recovered={ok:await second,state:{...m.state.followFlips},hint:hint()};
      lr.checked=true;const third=lr.listeners.change();
      replies[2](Promise.reject(new Error('bridge lost')));
      const thrown={ok:await third,state:{...m.state.followFlips},lr:lr.checked,hint:hint()};
      const notBoolean=await m.setFollowFlips({x:'yes',y:false});
      const saving=followHarness({bridgeOverrides:{async set_stage_follow_flips(v){return {ok:true,changed:true,...v,
        saved:false,message:'Applied for this window, but could not be remembered: disk full'};}}});
      const box=saving.element('stage-follow-flip-lr');box.checked=true;
      const kept={ok:await box.listeners.change(),state:saving.mounted.state.followFlips,
        hint:saving.element('stage-follow-flip-hint').textContent};
      const missing=followHarness(),missingBox=missing.element('stage-follow-flip-ud');
      missingBox.checked=true;
      const refused={ok:await missingBox.listeners.change(),checked:missingBox.checked,state:missing.mounted.state.followFlips};
      return {pending,blocked,afterBlocked,failed,rolledBack,recovered,thrown,notBoolean,kept,refused,calls:args.length};
    """)
    assert result["pending"] == {"ud": True, "lr": True, "state": {"x": False, "y": True}}
    assert result["blocked"] is False and result["afterBlocked"] == {"lr": False, "calls": 1}
    assert result["failed"] is False
    assert result["rolledBack"] == {"state": {"x": False, "y": False}, "ud": False, "disabled": False,
                                    "hint": "This translucent viewer is closed."}
    assert result["recovered"] == {"ok": True, "state": {"x": False, "y": True},
                                   "hint": "Reverses Follow's movement only, never the image. "
                                           "Remembered for PNG files on this PC."}
    assert result["thrown"] == {"ok": False, "state": {"x": False, "y": True}, "lr": False, "hint": "bridge lost"}
    assert result["notBoolean"] is False and result["calls"] == 3
    assert result["kept"] == {"ok": True, "state": {"x": True, "y": False},
                              "hint": "Applied for this window, but could not be remembered: disk full"}
    assert result["refused"] == {"ok": False, "checked": False, "state": {"x": False, "y": False}}


def test_slacs_mark_keys_typed_in_the_overlay_do_nothing():
    result = run("""
      const h=followHarness({initialContext:{rois:[{x:100,y:100,w:4,h:4},{x:200,y:100,w:4,h:4}],roiIndex:0}}),m=h.mounted;
      await m.startStageFollow();await m.toggleLock();
      const before=JSON.stringify(api.camera(h.viewer)),native=h.nativeCalls.length,calls=h.followCalls.length;
      let prevented=0;
      for(const key of [',','.','<','>']){
        h.documentListeners.keydown({key,target:{closest:()=>null},preventDefault(){prevented++;}});
      }
      await Promise.resolve();
      return {prevented,native:h.nativeCalls.slice(native),follow:h.followCalls.slice(calls),
        cameraUnchanged:before===JSON.stringify(api.camera(h.viewer)),roi:m.state.roiIndex,locked:m.state.locked,
        canvasKey:typeof h.viewer.handlers['canvas-key']};
    """)
    assert result == {"prevented": 0, "native": [], "follow": [], "cameraUnchanged": True, "roi": 0,
                      "locked": True, "canvasKey": "function"}


def test_view_report_sends_the_image_centre_and_follow_progress():
    result = run("""
      const reports=[];
      const h=followHarness({bridgeOverrides:{async report_overlay_view(view){
        reports.push(JSON.parse(JSON.stringify(view)));return {ok:true};}}}),m=h.mounted;
      const settle=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
      await settle();
      const opened=reports.length,sent=await m.reportView(),idle=reports[reports.length-1];
      await m.startStageFollow();await m.toggleLock();
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[10,20]});await m.pollStageFollow();
      await settle();await m.reportView();
      const following=reports[reports.length-1];
      await m.stopStageFollow();await settle();
      const stopped=reports[reports.length-1];
      return {opened,sent,idle,following:{seq:following.follow_seq,displacement:following.follow_displacement_um,
        session:following.follow_session,locked:following.locked},
        stopped:{session:stopped.follow_session,seq:stopped.follow_seq,displacement:stopped.follow_displacement_um}};
    """)
    assert result["opened"] == 1  # the open handler reports the handed-over view
    assert result["sent"] is True
    # The window frame is unknown in the fake page, so it is reported as null rather than guessed.
    idle = result["idle"]
    assert idle.pop("target_px") == [400, 250]
    assert idle.pop("target_offset_css") == [0, 0]
    assert idle.pop("target_side_um") == 18
    assert idle.pop("target_rotation_deg") == 45
    assert idle.pop("target_calibrated") is False
    assert len(idle.pop("target_corners_px")) == 4
    assert idle == {"version": 1, "center_px": [400, 250], "zoom": 2, "rotation": 90, "flip": True,
                              "locked": False, "follow_session": None, "follow_seq": None,
                              "follow_displacement_um": None, "container": [800, 500], "window": None}
    assert result["following"] == {"seq": 1, "displacement": [10, 20], "session": "session-one", "locked": True}
    assert result["stopped"] == {"session": None, "seq": None, "displacement": None}


def test_a_follow_move_seen_while_unlocked_is_reported_after_the_throttle():
    result = run("""
      const reports=[];
      const h=followHarness({bridgeOverrides:{async report_overlay_view(view){
        reports.push(JSON.parse(JSON.stringify(view)));return {ok:true};}}}),m=h.mounted;
      const settle=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
      const viewTimers=()=>[...h.timers.values()].filter(t=>t.delay===200);
      await settle();await m.startStageFollow();await settle();
      const camera=JSON.stringify(api.camera(h.viewer)),timers=viewTimers().length,base=reports.length;
      Object.assign(h.snapshot,{seq:1,status:'following',displacement_um:[0,10]});await m.pollStageFollow();
      const scheduled=viewTimers().slice(timers),beforeTimer=reports.length-base;
      scheduled[0]?.fn();await settle();
      const report=reports[reports.length-1],sent=reports.length-base;
      await m.pollStageFollow();  // the same sequence again: nothing new to report
      return {scheduled:scheduled.length,beforeTimer,sent,again:viewTimers().length-timers,
        report:{seq:report.follow_seq,displacement:report.follow_displacement_um,locked:report.locked,
          session:report.follow_session},cameraUnchanged:camera===JSON.stringify(api.camera(h.viewer))};
    """)
    assert result["scheduled"] == 1 and result["beforeTimer"] == 0 and result["sent"] == 1
    assert result["again"] == 1  # only the timer that already ran
    # Unlocked, the press is consumed without moving the view, and the app learns it is drawn as far as it goes.
    assert result["report"] == {"seq": 1, "displacement": [0, 10], "locked": False, "session": "session-one"}
    assert result["cameraUnchanged"] is True


def test_lock_changes_and_follow_start_report_the_view_at_once():
    result = run("""
      const reports=[];
      const h=followHarness({bridgeOverrides:{async report_overlay_view(view){
        reports.push(JSON.parse(JSON.stringify(view)));return {ok:true};}}}),m=h.mounted;
      const settle=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
      const pick=view=>({locked:view.locked,session:view.follow_session,seq:view.follow_seq});
      const step=async action=>{const base=reports.length;await action();await settle();return reports.slice(base).map(pick);};
      await settle();
      const started=await step(()=>m.startStageFollow());
      const locked=await step(()=>m.toggleLock());
      const unlocked=await step(()=>m.toggleLock());
      return {started,locked,unlocked,timers:[...h.timers.values()].filter(t=>t.delay===200).length};
    """)
    assert result["started"] == [{"locked": False, "session": "session-one", "seq": 0}]
    assert result["locked"] == [{"locked": True, "session": "session-one", "seq": 0}]
    assert result["unlocked"] == [{"locked": False, "session": "session-one", "seq": 0}]
    assert result["timers"] == 0  # sent at once, not throttled


def test_moving_the_window_reports_the_new_frame():
    result = run("""
      const reports=[],moves=[];
      let native=false;
      const h=followHarness({bridgeOverrides:{async report_overlay_view(view){
          reports.push(JSON.parse(JSON.stringify(view)));return {ok:true};},
        async start_window_drag(){return native;},
        async move_window(dx,dy){moves.push([dx,dy]);h.win.screenX+=dx;h.win.screenY+=dy;return {ok:true};}}}),m=h.mounted;
      const settle=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
      const viewTimers=()=>[...h.timers.entries()].filter(([,t])=>t.delay===200);
      const fire=()=>{const [[id,timer]]=viewTimers();h.timers.delete(id);timer.fn();};  // a fired timer is gone
      const tick=()=>[...h.intervals.values()].find(t=>t.delay===1000).fn();
      Object.assign(h.win,{screenX:10,screenY:20});
      await settle();await m.reportView();
      const first=reports[reports.length-1].window;
      tick();await settle();
      const idleTick=viewTimers().length;
      // The incremental drag (no native drag here): each applied move is reported once the throttle runs.
      const overlay=h.element('overlay'),event=(x,y)=>({button:0,screenX:x,screenY:y,pointerId:1,
        preventDefault(){},stopImmediatePropagation(){}});
      h.element('window-drag').listeners.pointerdown(event(100,100));await settle();
      overlay.listeners.pointermove(event(150,130));await settle();
      const dragTimers=viewTimers().length;  // scheduled by the applied move, before the button is up
      overlay.listeners.pointerup(event(150,130));await settle();
      fire();await settle();
      const dragged=reports[reports.length-1].window;
      // A native drag ends outside the page; the 1 s tick notices the new frame.
      native=true;
      h.element('window-drag').listeners.pointerdown(event(150,130));await settle();
      Object.assign(h.win,{screenX:400,screenY:300});
      tick();await settle();
      const nativeTimers=viewTimers().length;
      fire();await settle();
      const nativeFrame=reports[reports.length-1].window;
      tick();await settle();
      return {first,idleTick,moves,dragTimers,dragged,nativeTimers,nativeFrame,settledTick:viewTimers().length,
        reports:reports.length};
    """)
    assert result["first"] == [10, 20, 800, 500]
    assert result["idleTick"] == 0  # an unmoved window is not reported again
    assert result["moves"] == [[50, 30]]
    assert result["dragTimers"] == 1 and result["dragged"] == [60, 50, 800, 500]
    assert result["nativeTimers"] == 1 and result["nativeFrame"] == [400, 300, 800, 500]
    assert result["settledTick"] == 0


def test_view_reports_are_throttled_and_update_viewport_still_redraws_rois():
    result = run("""
      const reports=[];
      const h=followHarness({initialContext:{rotation:0,flip:false,rois:[{x:400,y:250,w:20,h:10}],roiIndex:0},
        bridgeOverrides:{async report_overlay_view(view){reports.push(view);return {ok:true};}}});
      const settle=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
      await settle();
      const base=reports.length,viewTimers=()=>[...h.timers.values()].filter(t=>t.delay===200);
      const points=()=>h.element('roi-overlay').children[0].attributes.points,initial=points();
      h.viewer.viewport.panTo(new Point(.41,.255));h.viewer.handlers['update-viewport']();
      h.viewer.viewport.panTo(new Point(.42,.255));h.viewer.handlers['update-viewport']();
      h.viewer.handlers['update-viewport']();
      const pending=viewTimers().length,beforeTimer=reports.length-base,moved=points();
      viewTimers()[0].fn();await settle();
      const sent=reports.length-base,center=reports[reports.length-1].center_px;
      h.viewer.handlers['update-viewport']();
      const unchangedTimers=viewTimers().length;
      h.viewer.viewport.panTo(new Point(.43,.255));
      h.viewer.handlers['update-viewport']();
      const rescheduled=viewTimers().length;
      h.windowListeners.pagehide();
      const plain=followHarness();plain.viewer.viewport.panTo(new Point(.43,.255));plain.viewer.handlers['update-viewport']();
      return {initial,moved,pending,beforeTimer,sent,center,unchangedTimers,rescheduled,cleared:viewTimers().length,
        plainTimers:[...plain.timers.values()].filter(t=>t.delay===200).length};
    """)
    assert result["moved"] != result["initial"]  # the outlines still follow the camera
    assert result["pending"] == 1 and result["beforeTimer"] == 0
    assert result["sent"] == 1 and result["center"] == pytest.approx([420, 255])
    assert result["unchangedTimers"] == 1  # unchanged update-viewport schedules no view report
    assert result["rescheduled"] == 2 and result["cleared"] == 1  # pagehide clears the pending one
    assert result["plainTimers"] == 0  # a bridge without report_overlay_view starts no timer


def test_translucent_html_and_css_define_backdrop_canvas_inside_stage():
    static = MODULE.parent
    html = (static / "translucent.html").read_text(encoding="utf-8")
    css = (static / "translucent-v1.css").read_text(encoding="utf-8")

    stage_start = html.index('<div id="translucent-stage"')
    stage_end = html.index("</div>", stage_start)
    stage_inner = html[stage_start:stage_end]
    backdrop_tag = '<canvas id="translucent-backdrop" aria-hidden="true" hidden></canvas>'
    assert backdrop_tag in stage_inner
    assert stage_inner.index(backdrop_tag) == stage_inner.index(">") + 1
    assert html.index('id="translucent-backdrop"') < html.index('id="roi-overlay"')

    assert "#translucent-backdrop { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; z-index: 0; }" in css
    assert "#translucent-stage .openseadragon-container { position: relative; z-index: 1; }" in css
    assert "isolation: isolate;" in css


def test_dynamic_make_tile_source_and_high_channel_validation_with_fallback():
    result = run("""
      let active = 'c=0&g=original';
      const dyn = api.makeTileSource(info, { ...context, query: '?c=0&g=original' }, { Point }, () => active);
      const urlA = dyn.getTileUrl(0, 1, 0);
      active = 'c=1&win=10%3A200&g=original';
      const urlB = dyn.getTileUrl(0, 1, 0);
      active = '';
      const urlEmpty = dyn.getTileUrl(0, 1, 0);

      // >32 channel col passes validateContext (no hardcoded 32 cap) and normalizes without leading '?'.
      const col40 = Array.from({ length: 40 }, (_, i) => i % 2 === 0 ? '00ff88' : '').join(',');
      const ctx40 = api.validateContext({ ...context, query: '?col=' + encodeURIComponent(col40) + '&g=original' }, context.slide_url);
      const info40 = { ...info, channels: Array.from({ length: 40 }, (_, i) => ({ name: 'C' + i })) };
      const src40 = api.makeTileSource(info40, ctx40, { Point });
      const merged40 = api.validateMergedQuery('?col=' + encodeURIComponent(col40) + '&g=original&t=2&p=4&z=1', context.query, info40);
      const defaultsRestored = api.validateMergedQuery('?g=original&t=2&p=4&z=1', context.query, info40);

      // Minimal info without channels array falls back to syntax-only validation.
      const fallback40 = api.validateMergedQuery('col=' + encodeURIComponent(col40) + '&g=original&t=2&p=4&z=1', context.query, info);

      const col41 = Array.from({ length: 41 }, () => 'ff00aa').join(',');
      const info2 = { ...info, channels: [{ name: 'A' }, { name: 'B' }] };
      const rejections = [];
      for (const op of [
        () => api.validateContext({ ...context, query: 'c=' + '0,'.repeat(8200) }, context.slide_url),
        () => api.validateContext({ ...context, query: 'col=%23ff00aa' }, context.slide_url),
        () => api.makeTileSource(info40, { ...context, query: 'col=' + encodeURIComponent(col41) + '&g=original' }, { Point }),
        () => api.makeTileSource(info2, { ...context, query: 'win=0%3A10%2C0%3A20%2C0%3A30&g=original' }, { Point }),
        () => api.validateMergedQuery('c=0&g=changed&t=2&p=4&z=1', context.query, info2),
        () => api.validateMergedQuery('c=0&g=original&t=2&p=9&z=1', context.query, info2),
        () => api.validateMergedQuery('c=0&g=original&t=2&z=1', context.query, info2),
        () => api.validateMergedQuery('c=0&extra=1&g=original&t=2&p=4&z=1', context.query, info2),
        () => api.validateMergedQuery('col=ff00aa,00ff88,0000ff&g=original&t=2&p=4&z=1', context.query, info2),
        () => api.validateMergedQuery(null, context.query, info2),
      ]) {
        try { op(); rejections.push(null); } catch (e) { rejections.push(e.message); }
      }
      return {
        urlA, urlB, urlEmpty,
        ctx40QueryStartsWithQ: ctx40.query.startsWith('?'),
        src40UrlHasCol: src40.getTileUrl(0, 0, 0).includes('col='),
        merged40HasCol: merged40.includes('col='),
        defaultsRestored,
        fallback40HasCol: fallback40.includes('col='),
        rejections,
      };
    """)
    assert result["urlA"].endswith("/api/tile/1/1/0.jpg?c=0&g=original")
    assert result["urlB"].endswith("/api/tile/1/1/0.jpg?c=1&win=10%3A200&g=original")
    assert result["urlEmpty"].endswith("/api/tile/1/1/0.jpg")
    assert result["ctx40QueryStartsWithQ"] is False
    assert result["src40UrlHasCol"] is True
    assert result["merged40HasCol"] is True
    assert result["defaultsRestored"] == "g=original&t=2&p=4&z=1"
    assert result["fallback40HasCol"] is True
    assert all(msg and "Invalid image display" in msg for msg in result["rejections"])


def test_wait_translucent_display_loop_handles_initial_pull_updates_unchanged_closed_and_expired():
    result = run("""
      const waitCalls = [];
      const queue = [
        { ok: true, launch_token: 'tok-1', revision: 2, query: '?c=1&g=original&t=2&p=4&z=1', expired: false, unchanged: true },
        { ok: true, launch_token: 'wrong-tok', revision: 3, query: '?c=0&g=original&t=2&p=4&z=1', expired: false, unchanged: false },
        { ok: true, launch_token: 'tok-1', revision: 2, query: '?c=0&g=original&t=2&p=4&z=1', expired: false, unchanged: false },
        { ok: true, launch_token: 'tok-1', revision: 3, query: '?c=0&p=999&g=original&t=2&z=1', expired: false, unchanged: false },
        { ok: true, launch_token: 'tok-1', revision: 4, query: '?g=original&t=2&p=4&z=1', expired: false, unchanged: false },
        { ok: false, closed: true },
      ];
      let statePulls = 0;
      const h = harness({
        withWorld: true,
        initialContext: { launch_token: 'tok-1', display_revision: 0 },
        bridgeOverrides: {
          async translucent_display_state() {
            statePulls += 1;
            return { ok: true, launch_token: 'tok-1', revision: 2, query: '?c=1&g=original&t=2&p=4&z=1', expired: false };
          },
          async wait_translucent_display(token, afterRev, timeoutMs) {
            waitCalls.push([token, afterRev, timeoutMs]);
            return queue.shift();
          },
        },
      });
      for (let i = 0; i < 20; i++) await Promise.resolve();
      const urlBeforePaint2 = h.osdOptions.tileSources.getTileUrl(0, 0, 0);
      // fully-loaded-change BEFORE tiled-image-drawn must not advance rev 2 to rev 4.
      h.item.fullyLoaded = true;
      h.viewer.handlers['fully-loaded-change']({ fullyLoaded: true });
      const urlAfterFullyLoadedOnly = h.osdOptions.tileSources.getTileUrl(0, 0, 0);
      // Drawing active tiles completes rev 2 and drains pending rev 4 onto activeQuery.
      const tileRev2 = { level: 0, x: 0, y: 0 };
      h.item.tilesMatrix = { 0: { 0: { 0: tileRev2 } } };
      h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [tileRev2] });
      const afterClosed = {
        statePulls,
        waitCalls,
        maxTilesPerFrame: h.osdOptions.maxTilesPerFrame,
        query: h.mounted.state.query,
        rev: h.mounted.state.displayRevision,
        urlBeforePaint2,
        urlAfterFullyLoadedOnly,
        url: h.osdOptions.tileSources.getTileUrl(0, 0, 0),
        status: h.element('overlay-status').textContent,
        statusHidden: h.element('overlay-status').hidden,
        syncError: h.mounted.state.syncError,
      };

      // Separate mount verifying expired: true stops the loop and shows reopen banner.
      const expWaitCalls = [];
      const hExp = harness({
        withBackdrop: true,
        withWorld: true,
        initialContext: { launch_token: 'tok-exp', display_revision: 1 },
        bridgeOverrides: {
          async wait_translucent_display(token, afterRev, timeoutMs) {
            expWaitCalls.push([token, afterRev, timeoutMs]);
            if (expWaitCalls.length === 1) {
              return { ok: true, launch_token: 'tok-exp', revision: 1, query: context.query, expired: true, reason: 'generation_changed' };
            }
            return { ok: true, launch_token: 'tok-exp', revision: 2, query: '?g=original&t=2&p=4&z=1', expired: false };
          },
        },
      });
      for (let i = 0; i < 10; i++) await Promise.resolve();
      const postExpiredAccepted = hExp.mounted.applyDisplaySnapshot({
        ok: true, launch_token: 'tok-exp', revision: 5, query: '?g=original&t=2&p=4&z=1',
      });
      return {
        afterClosed,
        expired: {
          calls: expWaitCalls.length,
          flag: hExp.mounted.state.expired,
          status: hExp.element('overlay-status').textContent,
          statusHidden: hExp.element('overlay-status').hidden,
          backdropHidden: hExp.element('translucent-backdrop').hidden,
          postExpiredAccepted,
        },
      };
    """)
    assert result["afterClosed"]["statePulls"] == 1
    assert result["afterClosed"]["maxTilesPerFrame"] == 16
    assert result["afterClosed"]["waitCalls"][0] == ["tok-1", 2, 25000]
    assert result["afterClosed"]["waitCalls"][-1] == ["tok-1", 4, 25000]
    assert result["afterClosed"]["query"] == "g=original&t=2&p=4&z=1"
    assert result["afterClosed"]["rev"] == 4
    assert result["afterClosed"]["urlBeforePaint2"].endswith("/api/tile/1/0/0.jpg?c=1&g=original&t=2&p=4&z=1")
    assert result["afterClosed"]["urlAfterFullyLoadedOnly"] == result["afterClosed"]["urlBeforePaint2"]
    assert result["afterClosed"]["url"].endswith("/api/tile/1/0/0.jpg?g=original&t=2&p=4&z=1")
    assert result["afterClosed"]["status"] == ""
    assert result["afterClosed"]["statusHidden"] is True
    assert result["afterClosed"]["syncError"] == ""
    assert result["expired"] == {
        "calls": 1,
        "flag": True,
        "status": "The source image changed. Close and reopen the translucent viewer.",
        "statusHidden": False,
        "backdropHidden": True,
        "postExpiredAccepted": False,
    }


def test_wait_loop_transient_retry_persistent_sync_error_and_selective_status_clearing():
    result = run("""
      // 1) Single transient failure retries immediately with zero error banner.
      let tCount = 0;
      const hTransient = harness({
        withWorld: true,
        initialContext: { launch_token: 'tok-t', display_revision: 0 },
        bridgeOverrides: {
          async wait_translucent_display() {
            tCount += 1;
            if (tCount === 1) throw new Error('temporary ipc hiccup');
            if (tCount === 2) return { ok: true, launch_token: 'tok-t', revision: 1, query: '?c=0&g=original&t=2&p=4&z=1', expired: false };
            return { ok: false, closed: true };
          },
        },
      });
      for (let i = 0; i < 15; i++) await Promise.resolve();
      const transient = {
        calls: tCount,
        rev: hTransient.mounted.state.displayRevision,
        syncError: hTransient.mounted.state.syncError,
        status: hTransient.element('overlay-status').textContent,
      };

      // 2) Two consecutive failures show sync error without resetting tiles, back off 1000ms, and clear on recovery.
      const timers = [];
      let pCount = 0;
      const hPersist = harness({
        withWorld: true,
        initialContext: { launch_token: 'tok-p', display_revision: 0 },
        winOverrides: {
          setTimeout(fn, ms) { timers.push({ fn, ms, cleared: false }); return timers.length; },
          clearTimeout(id) { if (timers[id - 1]) timers[id - 1].cleared = true; },
        },
        bridgeOverrides: {
          async wait_translucent_display() {
            pCount += 1;
            if (pCount <= 2) throw new Error('bridge down');
            if (pCount === 3) return { ok: true, launch_token: 'tok-p', revision: 1, query: '?c=0&g=original&t=2&p=4&z=1', expired: false };
            return { ok: false, closed: true };
          },
        },
      });
      for (let i = 0; i < 15; i++) await Promise.resolve();
      const duringError = {
        calls: pCount,
        resets: hPersist.item.resets,
        syncError: hPersist.mounted.state.syncError,
        status: hPersist.element('overlay-status').textContent,
        backoffMs: timers.filter(t => t.ms === 1000).map(t => t.ms),
      };
      // Trigger the 1000ms backoff timer -> recovery should clear syncError and status.
      timers.find(t => t.ms === 1000).fn();
      for (let i = 0; i < 15; i++) await Promise.resolve();
      const afterRecovery = {
        rev: hPersist.mounted.state.displayRevision,
        syncError: hPersist.mounted.state.syncError,
        status: hPersist.element('overlay-status').textContent,
        statusHidden: hPersist.element('overlay-status').hidden,
      };

      // 3) Sync recovery must NOT clear an unrelated status banner (e.g. opacity failure).
      const timers2 = [];
      let uCount = 0;
      const hUnrelated = harness({
        withWorld: true,
        failOpacity: true,
        initialContext: { launch_token: 'tok-u', display_revision: 0 },
        winOverrides: {
          setTimeout(fn, ms) { timers2.push({ fn, ms }); return timers2.length; },
          clearTimeout() {},
        },
        bridgeOverrides: {
          async wait_translucent_display() {
            uCount += 1;
            if (uCount <= 2) return { ok: false };
            if (uCount === 3) return { ok: true, launch_token: 'tok-u', revision: 0, query: context.query, unchanged: true };
            return { ok: false, closed: true };
          },
        },
      });
      for (let i = 0; i < 15; i++) await Promise.resolve();
      await hUnrelated.mounted.setOpacity(0.7);
      const beforeRecoverStatus = hUnrelated.element('overlay-status').textContent;
      timers2.find(t => t.ms === 1000).fn();
      for (let i = 0; i < 15; i++) await Promise.resolve();
      const afterUnrelatedRecover = {
        beforeRecoverStatus,
        status: hUnrelated.element('overlay-status').textContent,
        syncError: hUnrelated.mounted.state.syncError,
      };

      return { transient, duringError, afterRecovery, afterUnrelatedRecover };
    """)
    assert result["transient"] == {"calls": 3, "rev": 1, "syncError": "", "status": ""}
    assert result["duringError"] == {
        "calls": 2,
        "resets": 0,
        "syncError": "Could not sync contrast settings.",
        "status": "Could not sync contrast settings.",
        "backoffMs": [1000],
    }
    assert result["afterRecovery"] == {"rev": 1, "syncError": "", "status": "", "statusHidden": True}
    assert result["afterUnrelatedRecover"] == {
        "beforeRecoverStatus": "opacity unavailable",
        "status": "opacity unavailable",
        "syncError": "",
    }


def test_backdrop_captures_before_reset_and_clears_on_paint_camera_resize_error_and_pagehide():
    result = run("""
      const h = harness({
        withBackdrop: true,
        withWorld: true,
        initialContext: { launch_token: 'tok-bd', display_revision: 0 },
      });
      const bd = h.element('translucent-backdrop');
      const m = h.mounted;

      // 1) Update triggers backdrop capture; unchanged update-viewport keeps backdrop visible; full paint clears it.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-bd', revision: 1, query: '?c=0&g=original&t=2&p=4&z=1' });
      const afterReq1 = {
        hidden: bd.hidden,
        draws: h.backdropLog.draws.length,
        clears: h.backdropLog.clears.length,
        loaderClears: h.loaderClears.length,
      };
      // Redraw without camera change keeps backdrop visible.
      h.viewer.handlers['update-viewport']();
      const afterStillViewport = { hidden: bd.hidden };
      // Full paint clears backdrop.
      const tile1 = { level: 0, x: 0, y: 0 };
      h.item.tilesMatrix = { 0: { 0: { 0: tile1 } } };
      h.item.fullyLoaded = true;
      h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [tile1] });
      const afterPaint = { hidden: bd.hidden, clears: h.backdropLog.clears.length };

      const finishPaint = () => {
        const tile = { level: 0, x: 0, y: 0 };
        h.item.tilesMatrix = { 0: { 0: { 0: tile } } };
        h.item.fullyLoaded = true;
        h.viewer.handlers['fully-loaded-change']({ fullyLoaded: true });
        h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [tile] });
      };

      // 2) Camera pan/zoom/rotate/flip clears backdrop immediately.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-bd', revision: 2, query: '?c=1&g=original&t=2&p=4&z=1' });
      const visibleBeforePan = !bd.hidden;
      h.viewer.viewport.panTo(new Point(0.45, 0.25));
      h.viewer.handlers['update-viewport']();
      const hiddenAfterPan = bd.hidden;
      // Finish paint for rev 2 so gate settles.
      finishPaint();

      // 3) Rotation or flip change clears backdrop immediately.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-bd', revision: 3, query: '?c=0&g=original&t=2&p=4&z=1' });
      const visibleBeforeFlip = !bd.hidden;
      h.viewer.viewport.setFlip(false);
      h.viewer.handlers['update-viewport']();
      const hiddenAfterFlip = bd.hidden;
      finishPaint();

      // 4) resize() clears backdrop immediately.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-bd', revision: 4, query: '?c=1&g=original&t=2&p=4&z=1' });
      const visibleBeforeResize = !bd.hidden;
      h.element('translucent-stage').clientWidth = 640;
      m.resize();
      const hiddenAfterResize = bd.hidden;
      finishPaint();

      // 5) open-failed clears backdrop immediately.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-bd', revision: 5, query: '?c=0&g=original&t=2&p=4&z=1' });
      const visibleBeforeOpenFail = !bd.hidden;
      h.viewer.handlers['open-failed']();
      const hiddenAfterOpenFail = bd.hidden;
      finishPaint();

      // 6) pagehide clears backdrop immediately.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-bd', revision: 6, query: '?c=1&g=original&t=2&p=4&z=1' });
      const visibleBeforeHide = !bd.hidden;
      h.winListeners.pagehide();
      const hiddenAfterHide = bd.hidden;

      return {
        afterReq1, afterStillViewport, afterPaint,
        visibleBeforePan, hiddenAfterPan,
        visibleBeforeFlip, hiddenAfterFlip,
        visibleBeforeResize, hiddenAfterResize,
        visibleBeforeOpenFail, hiddenAfterOpenFail,
        visibleBeforeHide, hiddenAfterHide,
      };
    """)
    assert result["afterReq1"] == {"hidden": False, "draws": 1, "clears": 1, "loaderClears": 1}
    assert result["afterStillViewport"] == {"hidden": False}
    assert result["afterPaint"] == {"hidden": True, "clears": 2}
    assert result["visibleBeforePan"] is True and result["hiddenAfterPan"] is True
    assert result["visibleBeforeFlip"] is True and result["hiddenAfterFlip"] is True
    assert result["visibleBeforeResize"] is True and result["hiddenAfterResize"] is True
    assert result["visibleBeforeOpenFail"] is True and result["hiddenAfterOpenFail"] is True
    assert result["visibleBeforeHide"] is True and result["hiddenAfterHide"] is True


def test_live_display_a_b_a_locked_roi_camera_invariance_and_stale_tile_error_suppression():
    result = run("""
      const h = harness({
        withBackdrop: true,
        withWorld: true,
        initialContext: {
          rotation: 0, flip: false,
          launch_token: 'tok-aba', display_revision: 0,
          query: 'c=0&win=0%3A255&g=original&t=2&p=4&z=1',
          rois: [{ x: 390, y: 240, w: 20, h: 20 }, { x: 450, y: 250, w: 10, h: 10 }],
          roiIndex: 0,
        },
      });
      const m = h.mounted;
      await m.toggleLock();
      const beforeCamera = api.camera(h.viewer);
      const beforeRoiPoints = h.element('roi-overlay').children.map(b => b.attributes.points);
      const beforeOpacity = m.state.opacity;

      const qA = 'c=0&win=0%3A255&g=original&t=2&p=4&z=1';
      const qB = 'c=0&win=0%3A128&g=original&t=2&p=4&z=1';
      const qC = 'c=0&win=0%3A192&g=original&t=2&p=4&z=1';

      // Start A -> B while locked.
      h.item.fullyLoaded = false;
      const acceptedB = m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-aba', revision: 1, query: '?' + qB });
      const activeDuringB = m.displayGate.getActiveQuery();
      const urlDuringB = h.osdOptions.tileSources.getTileUrl(0, 0, 0);

      // Obsolete tile from A fails -> must be suppressed (no error banner!).
      const activeTileB = { level: 0, x: 0, y: 0, getUrl: () => urlDuringB };
      const staleTileA = { level: 0, x: 0, y: 0, getUrl: () => 'http://localhost:9876/token/s/abc/api/tile/1/0/0.jpg?' + qA };
      h.item.tilesMatrix = { 0: { 0: { 0: activeTileB } } };
      h.viewer.handlers['tile-load-failed']({ tile: staleTileA });
      const statusAfterStaleError = h.element('overlay-status').textContent;

      // Queue C then A while B is still rendering (A -> B -> A coalescing).
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-aba', revision: 2, query: '?' + qC });
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-aba', revision: 3, query: '?' + qA });
      const stillRenderingB = m.displayGate.getActiveQuery();

      // Finish B -> gate must advance straight to A (skipping C).
      h.item.fullyLoaded = true;
      h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [activeTileB] });
      const activeAfterB = m.displayGate.getActiveQuery();
      const urlAfterB = h.osdOptions.tileSources.getTileUrl(0, 0, 0);

      // Active tile failure on A shows error banner and clears backdrop.
      const activeTileA = { level: 0, x: 0, y: 0, getUrl: () => urlAfterB };
      h.item.tilesMatrix = { 0: { 0: { 0: activeTileA } } };
      h.viewer.handlers['tile-load-failed']({ tile: activeTileA });
      const statusAfterActiveError = h.element('overlay-status').textContent;
      const backdropHiddenAfterError = h.element('translucent-backdrop').hidden;

      // Subsequent update paints cleanly and clears the tile-load-failed status.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-aba', revision: 4, query: '?' + qC });
      const activeTileC = { level: 0, x: 0, y: 0 };
      h.item.tilesMatrix = { 0: { 0: { 0: activeTileC } } };
      h.item.fullyLoaded = true;
      h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [activeTileC] });

      return {
        acceptedB,
        activeDuringB,
        stillRenderingB,
        activeAfterB,
        statusAfterStaleError,
        statusAfterActiveError,
        backdropHiddenAfterError,
        statusAfterRecovery: h.element('overlay-status').textContent,
        finalActive: m.displayGate.getActiveQuery(),
        locked: m.state.locked,
        opacityUnchanged: m.state.opacity === beforeOpacity,
        cameraUnchanged: JSON.stringify(beforeCamera) === JSON.stringify(api.camera(h.viewer)),
        roisUnchanged: JSON.stringify(beforeRoiPoints) === JSON.stringify(h.element('roi-overlay').children.map(b => b.attributes.points)),
      };
    """)
    assert result["acceptedB"] is True
    assert result["activeDuringB"] == "c=0&win=0%3A128&g=original&t=2&p=4&z=1"
    assert result["stillRenderingB"] == result["activeDuringB"]
    assert result["activeAfterB"] == "c=0&win=0%3A255&g=original&t=2&p=4&z=1"
    assert result["statusAfterStaleError"] == ""
    assert result["statusAfterActiveError"] == "Some image tiles could not load. Close and reopen the translucent viewer."
    assert result["backdropHiddenAfterError"] is True
    assert result["statusAfterRecovery"] == ""
    assert result["finalActive"] == "c=0&win=0%3A192&g=original&t=2&p=4&z=1"
    assert result["locked"] is True
    assert result["opacityUnchanged"] is True
    assert result["cameraUnchanged"] is True
    assert result["roisUnchanged"] is True


def test_pagehide_teardown_under_minimal_and_full_mocks():
    result = run("""
      // 1) Minimal timer-free VM sandbox with no removeEventListener and no backdrop getContext.
      const fs = require('node:fs');
      const vm = require('node:vm');
      const path = require('node:path');
      const dir = path.dirname(process.argv[1]);
      const sandbox = { URL, URLSearchParams, console, Math, Number, Array, String, Boolean, Promise, Set, Map, Error };
      sandbox.globalThis = sandbox;
      sandbox.window = sandbox;
      vm.createContext(sandbox);
      vm.runInContext(fs.readFileSync(path.join(dir, 'viewer-geometry-v1.js'), 'utf8'), sandbox);
      const mod = { exports: {} };
      vm.runInContext(`(function(module, exports, require){ ${fs.readFileSync(process.argv[1], 'utf8')}\n })`, sandbox)(
        mod, mod.exports, () => sandbox.Nd2ViewerGeometry
      );
      const minimalApi = mod.exports;
      const winHandlers = {};
      let destroyed = 0;
      const els = new Map();
      const getEl = id => {
        if (!els.has(id)) {
          els.set(id, { id, style: {}, dataset: {}, attributes: {}, children: [], clientWidth: 800, clientHeight: 500,
            disabled: false, hidden: false, addEventListener() {}, setAttribute(k, v) { this.attributes[k] = v; },
            replaceChildren() {}, appendChild(c) { return c; }, get lastElementChild() { return null; } });
        }
        return els.get(id);
      };
      const minDoc = { getElementById: getEl, createElementNS: () => getEl('svg-child'), querySelectorAll: () => [], addEventListener() {} };
      const minWin = { innerWidth: 800, innerHeight: 500, addEventListener(n, cb) { winHandlers[n] = cb; } };
      const minViewer = fakeViewer();
      minViewer.destroy = () => { destroyed += 1; };
      const minOSD = () => minViewer; minOSD.Point = Point;
      let minWaitCalls = 0;
      const minBridge = {
        async wait_translucent_display() { minWaitCalls += 1; return { ok: false }; },
      };
      const minMounted = minimalApi.mount({
        window: minWin, document: minDoc, api: minBridge, OSD: minOSD,
        context: { ...context, launch_token: 'tok-min', display_revision: 0 }, info,
      });
      minViewer.handlers.open();
      for (let i = 0; i < 10; i++) await Promise.resolve();
      // Timer-free VM exited cleanly after 2 errors without spinning.
      const timerFreeCalls = minWaitCalls;
      const timerFreeError = minMounted.state.syncError;
      winHandlers.pagehide();
      const postDisposeAccepted = minMounted.applyDisplaySnapshot({ ok: true, launch_token: 'tok-min', revision: 1, query: '?c=0&g=original&t=2&p=4&z=1' });

      // 2) Full mock verifies removeEventListener cleanup and backoff timer cancellation on pagehide.
      const removedWin = [], removedDoc = [], clearedTimers = [];
      let timerId = 0;
      let fullCalls = 0;
      const h = harness({
        withWorld: true,
        initialContext: { launch_token: 'tok-full', display_revision: 0 },
        winOverrides: {
          removeEventListener(name) { removedWin.push(name); },
          setTimeout() { timerId += 1; return timerId; },
          clearTimeout(id) { clearedTimers.push(id); },
        },
        docOverrides: {
          removeEventListener(name) { removedDoc.push(name); },
        },
        bridgeOverrides: {
          async wait_translucent_display() { fullCalls += 1; throw new Error('offline'); },
        },
      });
      for (let i = 0; i < 15; i++) await Promise.resolve();
      h.winListeners.pagehide();
      for (let i = 0; i < 5; i++) await Promise.resolve();

      return {
        destroyed,
        timerFreeCalls,
        timerFreeError,
        postDisposeAccepted,
        fullCalls,
        clearedTimers,
        removedWin,
        removedDoc,
      };
    """)
    assert result["destroyed"] == 1
    assert result["timerFreeCalls"] == 2
    assert result["timerFreeError"] == "Could not sync contrast settings."
    assert result["postDisposeAccepted"] is False
    assert result["fullCalls"] == 2
    assert len(result["clearedTimers"]) >= 1
    assert "resize" in result["removedWin"]
    assert set(["pointerdown", "keydown", "wheel"]).issubset(set(result["removedDoc"]))


def test_watchdog_timeout_preserves_backdrop_across_queued_reset_and_clears_on_late_draw():
    result = run("""
      let nextTimerId = 1;
      const activeTimers = new Map();
      const h = harness({
        withBackdrop: true,
        withWorld: true,
        initialContext: { launch_token: 'tok-wd', display_revision: 0 },
        winOverrides: {
          setTimeout(fn, ms) {
            const id = nextTimerId++;
            activeTimers.set(id, { fn, ms });
            return id;
          },
          clearTimeout(id) { activeTimers.delete(id); },
        },
      });
      const bd = h.element('translucent-backdrop');
      const m = h.mounted;
      const fireWatchdog = () => {
        const entry = [...activeTimers.entries()].find(([, v]) => v.ms === 2000);
        if (!entry) throw new Error('expected 2000ms watchdog timer');
        activeTimers.delete(entry[0]);
        entry[1].fn();
      };

      // Rev 1 captures initial painted image into backdrop; queue Rev 2 while Rev 1 stalls.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-wd', revision: 1, query: '?c=0&win=0:128&g=original&t=2&p=4&z=1' });
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-wd', revision: 2, query: '?c=0&win=0:64&g=original&t=2&p=4&z=1' });
      const beforeTimeout = { hidden: bd.hidden, draws: h.backdropLog.draws.length };

      // Watchdog expires on Rev 1 -> keeps backdrop visible AND starts Rev 2 WITHOUT overwriting backdrop.
      fireWatchdog();
      const afterTimeout1 = {
        hidden: bd.hidden,
        draws: h.backdropLog.draws.length,
        active: m.displayGate.getActiveQuery(),
        rendering: m.displayGate.isRendering(),
      };

      // Watchdog expires on Rev 2 with no pending -> backdrop STILL stays visible.
      fireWatchdog();
      const afterTimeout2 = {
        hidden: bd.hidden,
        draws: h.backdropLog.draws.length,
        rendering: m.displayGate.isRendering(),
      };

      // Late draw finally paints Rev 2 -> clears backdrop cleanly.
      const lateTile = { level: 0, x: 0, y: 0 };
      h.item.tilesMatrix = { 0: { 0: { 0: lateTile } } };
      h.item.fullyLoaded = true;
      h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [lateTile] });
      const afterLateDraw = { hidden: bd.hidden, draws: h.backdropLog.draws.length };

      // After timeout + camera pan (update-viewport clears backdrop), a subsequent reset with hadPainted=false
      // must NOT capture an unpainted/blank canvas.
      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-wd', revision: 3, query: '?c=0&win=0:32&g=original&t=2&p=4&z=1' });
      const drawsAfterRev3 = h.backdropLog.draws.length;
      fireWatchdog();
      h.viewer.viewport.panTo(new Point(0.42, 0.25));
      h.viewer.handlers['update-viewport']();
      const hiddenAfterPan = bd.hidden;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-wd', revision: 4, query: '?c=0&win=0:16&g=original&t=2&p=4&z=1' });
      const afterUnpaintedReset = { hidden: bd.hidden, draws: h.backdropLog.draws.length };

      // Paint Rev 4 cleanly so paintedQuery is non-null again, then verify pose change detected directly in captureBackdrop.
      const tile4 = { level: 0, x: 0, y: 0 };
      h.item.tilesMatrix = { 0: { 0: { 0: tile4 } } };
      h.item.fullyLoaded = true;
      h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [tile4] });

      h.item.fullyLoaded = false;
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-wd', revision: 5, query: '?c=0&win=0:8&g=original&t=2&p=4&z=1' });
      m.applyDisplaySnapshot({ ok: true, launch_token: 'tok-wd', revision: 6, query: '?c=0&win=0:4&g=original&t=2&p=4&z=1' });
      const drawsAfterRev5 = h.backdropLog.draws.length;
      // Pan WITHOUT firing update-viewport before watchdog advances to Rev 6 (hadPainted=false).
      h.viewer.viewport.panTo(new Point(0.48, 0.25));
      fireWatchdog();
      const afterPoseMismatchInCapture = { hidden: bd.hidden, draws: h.backdropLog.draws.length };

      return {
        beforeTimeout,
        afterTimeout1,
        afterTimeout2,
        afterLateDraw,
        drawsAfterRev3,
        hiddenAfterPan,
        afterUnpaintedReset,
        drawsAfterRev5,
        afterPoseMismatchInCapture,
      };
    """)
    assert result["beforeTimeout"] == {"hidden": False, "draws": 1}
    assert result["afterTimeout1"] == {
        "hidden": False,
        "draws": 1,
        "active": "c=0&win=0%3A64&g=original&t=2&p=4&z=1",
        "rendering": True,
    }
    assert result["afterTimeout2"] == {"hidden": False, "draws": 1, "rendering": False}
    assert result["afterLateDraw"] == {"hidden": True, "draws": 1}
    assert result["drawsAfterRev3"] == 2
    assert result["hiddenAfterPan"] is True
    assert result["afterUnpaintedReset"] == {"hidden": True, "draws": 2}
    assert result["drawsAfterRev5"] == 3
    assert result["afterPoseMismatchInCapture"] == {"hidden": True, "draws": 3}


def test_tiled_image_fully_loaded_change_binds_via_world_events_and_cleans_up_on_pagehide():
    result = run("""
      function makeEventedWorld() {
        const worldHandlers = { 'add-item': [], 'remove-item': [] };
        const items = [];
        return {
          items,
          worldHandlers,
          getItemAt(i) { return items[i] || null; },
          addHandler(name, fn) { (worldHandlers[name] ||= []).push(fn); },
          removeHandler(name, fn) {
            if (!worldHandlers[name]) return;
            worldHandlers[name] = worldHandlers[name].filter(cb => cb !== fn);
          },
          emit(name, ev) { for (const fn of [...(worldHandlers[name] || [])]) fn(ev); },
        };
      }
      function makeTiledItem(viewer) {
        const itemHandlers = {};
        return {
          viewer,
          tilesMatrix: {},
          fullyLoaded: false,
          _needsDraw: true,
          itemHandlers,
          reset() { this._needsDraw = true; },
          getDrawArea() { return { x: 0, y: 0, width: 800, height: 500 }; },
          getFullyLoaded() { return this.fullyLoaded; },
          _setFullyLoaded(v) { this.fullyLoaded = Boolean(v); },
          needsDraw() { return this._needsDraw; },
          getClip() { return null; },
          setClip() {},
          addHandler(name, fn) { (itemHandlers[name] ||= []).push(fn); },
          removeHandler(name, fn) {
            if (!itemHandlers[name]) return;
            itemHandlers[name] = itemHandlers[name].filter(cb => cb !== fn);
          },
          emit(name, ev) {
            for (const fn of [...(itemHandlers[name] || [])]) fn({ eventSource: this, ...ev });
          },
        };
      }

      // 1) World add-item / remove-item lifecycle + OSD event ordering + pagehide cleanup.
      const world = makeEventedWorld();
      const elements = new Map();
      function newEl(id) {
        return {
          id, style: {}, dataset: {}, attributes: {}, children: [], listeners: {},
          clientWidth: 800, clientHeight: 500, disabled: false, hidden: false,
          addEventListener(n, cb) { this.listeners[n] = cb; },
          setAttribute(n, v) { this.attributes[n] = v; },
          replaceChildren(...c) { this.children = c; },
          appendChild(c) { this.children.push(c); return c; },
          get lastElementChild() { return this.children[this.children.length - 1]; },
        };
      }
      function getEl(id) { if (!elements.has(id)) elements.set(id, newEl(id)); return elements.get(id); }
      const bd = getEl('translucent-backdrop');
      bd.hidden = true; bd.width = 0; bd.height = 0;
      bd.getContext = kind => kind === '2d' ? { clearRect() {}, drawImage() {} } : null;
      const winListeners = {};
      const win = { innerWidth: 800, innerHeight: 500, addEventListener(n, cb) { winListeners[n] = cb; }, removeEventListener() {} };
      const doc = { getElementById: getEl, createElementNS: (_, n) => newEl(n), querySelectorAll: () => [], addEventListener() {}, removeEventListener() {} };
      const viewer = fakeViewer();
      viewer.drawer = { canvas: { width: 800, height: 500 } };
      viewer.world = world;
      const OSD = () => viewer; OSD.Point = Point;
      const mounted = api.mount({
        window: win, document: doc, api: {}, OSD,
        context: { ...context, launch_token: 'tok-ti', display_revision: 0 }, info,
      });

      const worldAddBound = world.worldHandlers['add-item'].length;
      const worldRemoveBound = world.worldHandlers['remove-item'].length;

      const item1 = makeTiledItem(viewer);
      world.items.push(item1);
      world.emit('add-item', { item: item1 });
      // Open fallback must NOT attach a duplicate listener on item1.
      viewer.handlers.open();
      const item1HandlersAfterOpen = (item1.itemHandlers['fully-loaded-change'] || []).length;

      // Start rev 1 and queue rev 2: TiledImage fully-loaded-change BEFORE tiled-image-drawn must wait!
      mounted.applyDisplaySnapshot({ ok: true, launch_token: 'tok-ti', revision: 1, query: '?c=0&win=0:128&g=original&t=2&p=4&z=1' });
      mounted.applyDisplaySnapshot({ ok: true, launch_token: 'tok-ti', revision: 2, query: '?c=0&win=0:64&g=original&t=2&p=4&z=1' });
      const tile1 = { level: 0, x: 0, y: 0 };
      item1.tilesMatrix = { 0: { 0: { 0: tile1 } } };
      viewer.handlers['tile-loaded']({ tiledImage: item1, tile: tile1 });
      item1.fullyLoaded = true;
      item1.emit('fully-loaded-change', { fullyLoaded: true });
      const beforeDraw = {
        active: mounted.displayGate.getActiveQuery(),
        backdropHidden: bd.hidden,
      };
      // Active draw completes rev 1 and starts rev 2.
      item1._needsDraw = false;
      viewer.handlers['tiled-image-drawn']({ tiledImage: item1, tiles: [tile1] });
      const afterRev1Draw = {
        active: mounted.displayGate.getActiveQuery(),
        rendering: mounted.displayGate.isRendering(),
      };

      // Reverse order on rev 2: tiled-image-drawn first, then TiledImage fully-loaded-change with !needsDraw().
      const tile2 = { level: 0, x: 0, y: 0 };
      item1.tilesMatrix = { 0: { 0: { 0: tile2 } } };
      viewer.handlers['tile-loaded']({ tiledImage: item1, tile: tile2 });
      item1.fullyLoaded = false;
      item1._needsDraw = false;
      viewer.handlers['tiled-image-drawn']({ tiledImage: item1, tiles: [tile2] });
      const stillRenderingRev2 = mounted.displayGate.isRendering();
      item1.fullyLoaded = true;
      item1.emit('fully-loaded-change', { fullyLoaded: true });
      const afterRev2Reverse = {
        rendering: mounted.displayGate.isRendering(),
        backdropHidden: bd.hidden,
      };

      // remove-item unbinds item1's listener; add-item binds item2; pagehide unbinds world and item2.
      world.items.splice(0, 1);
      world.emit('remove-item', { item: item1 });
      const item1HandlersAfterRemove = (item1.itemHandlers['fully-loaded-change'] || []).length;

      const item2 = makeTiledItem(viewer);
      world.items.push(item2);
      world.emit('add-item', { item: item2 });
      const item2HandlersBeforeHide = (item2.itemHandlers['fully-loaded-change'] || []).length;

      winListeners.pagehide();
      const afterHide = {
        worldAdd: world.worldHandlers['add-item'].length,
        worldRemove: world.worldHandlers['remove-item'].length,
        item2Handlers: (item2.itemHandlers['fully-loaded-change'] || []).length,
      };

      // 2) open fallback when viewer.world has getItemAt but no addHandler.
      const fallbackViewer = fakeViewer();
      const fallbackItem = makeTiledItem(fallbackViewer);
      fallbackViewer.world = { getItemAt(i) { return i === 0 ? fallbackItem : null; } };
      const fbWinListeners = {};
      const fbWin = { innerWidth: 800, innerHeight: 500, addEventListener(n, cb) { fbWinListeners[n] = cb; } };
      const fbEls = new Map();
      const fbGetEl = id => { if (!fbEls.has(id)) fbEls.set(id, newEl(id)); return fbEls.get(id); };
      const fbDoc = { getElementById: fbGetEl, createElementNS: (_, n) => newEl(n), querySelectorAll: () => [], addEventListener() {} };
      const fbOSD = () => fallbackViewer; fbOSD.Point = Point;
      api.mount({ window: fbWin, document: fbDoc, api: {}, OSD: fbOSD, context, info });
      fallbackViewer.handlers.open();
      const fallbackBoundOnOpen = (fallbackItem.itemHandlers['fully-loaded-change'] || []).length;
      fbWinListeners.pagehide();
      const fallbackAfterHide = (fallbackItem.itemHandlers['fully-loaded-change'] || []).length;

      return {
        worldAddBound,
        worldRemoveBound,
        item1HandlersAfterOpen,
        beforeDraw,
        afterRev1Draw,
        stillRenderingRev2,
        afterRev2Reverse,
        item1HandlersAfterRemove,
        item2HandlersBeforeHide,
        afterHide,
        fallbackBoundOnOpen,
        fallbackAfterHide,
      };
    """)
    assert result["worldAddBound"] == 1
    assert result["worldRemoveBound"] == 1
    assert result["item1HandlersAfterOpen"] == 1
    assert result["beforeDraw"] == {
        "active": "c=0&win=0%3A128&g=original&t=2&p=4&z=1",
        "backdropHidden": False,
    }
    assert result["afterRev1Draw"] == {
        "active": "c=0&win=0%3A64&g=original&t=2&p=4&z=1",
        "rendering": True,
    }
    assert result["stillRenderingRev2"] is True
    assert result["afterRev2Reverse"] == {"rendering": False, "backdropHidden": True}
    assert result["item1HandlersAfterRemove"] == 0
    assert result["item2HandlersBeforeHide"] == 1
    assert result["afterHide"] == {"worldAdd": 0, "worldRemove": 0, "item2Handlers": 0}
    assert result["fallbackBoundOnOpen"] == 1
    assert result["fallbackAfterHide"] == 0


def test_lut_redraw_update_viewport_skips_view_report_and_laser_annotation_rebuild():
    result = run("""
      const reports = [];
      const laserItem = {
        id: 'slacs-laser-1', type: 'box', x: 390, y: 240, w: 20, h: 12,
        text: 'SLACS_ROI #1', color: '#a0a6ae', slacs: { kind: 'laser_shot', shots: 1, isolation: 1 },
      };
      const h = followHarness({
        withBackdrop: true,
        withWorld: true,
        initialContext: {
          launch_token: 'tok-slacs',
          display_revision: 0,
          rotation: 0,
          flip: false,
          rois: [{ x: 400, y: 250, w: 20, h: 10 }],
          roiIndex: 0,
          laser_items: [laserItem],
        },
        bridgeOverrides: {
          async report_overlay_view(view) { reports.push(view); return { ok: true }; },
        },
      });
      const settle = async () => { for (let i = 0; i < 10; i++) await Promise.resolve(); };
      await h.mounted.startStageFollow();
      await h.mounted.toggleLock();
      await settle();

      const laserLayer = h.element('laser-annotations');
      let laserRebuilds = 0;
      const origReplace = laserLayer.replaceChildren.bind(laserLayer);
      laserLayer.replaceChildren = (...children) => {
        laserRebuilds += 1;
        return origReplace(...children);
      };
      const viewTimers = () => [...h.timers.values()].filter(t => t.delay === 200);
      const baseReports = reports.length;
      const baseViewTimers = viewTimers().length;
      const baseFollowCalls = h.followCalls.length;

      // Apply live LUT updates and fire OSD update-viewport without changing camera/target/follow.
      const applied1 = h.mounted.applyDisplaySnapshot({
        ok: true, launch_token: 'tok-slacs', revision: 1,
        query: '?c=0&win=0%3A192&g=original&t=2&p=4&z=1',
      });
      h.viewer.handlers['update-viewport']();
      const tile1 = { level: 0, x: 0, y: 0 };
      h.item.tilesMatrix = { 0: { 0: { 0: tile1 } } };
      h.item.fullyLoaded = true;
      h.viewer.handlers['tile-loaded']({ tile: tile1 });
      h.viewer.handlers['fully-loaded-change']({ fullyLoaded: true, eventSource: h.item });
      h.viewer.handlers['tiled-image-drawn']({ tiledImage: h.item, tiles: [tile1] });
      h.viewer.handlers['update-viewport']();

      const applied2 = h.mounted.applyDisplaySnapshot({
        ok: true, launch_token: 'tok-slacs', revision: 2,
        query: '?c=0&win=0%3A128&g=original&t=2&p=4&z=1',
      });
      h.viewer.handlers['update-viewport']();
      await settle();

      const duringLut = {
        applied1,
        applied2,
        query: h.mounted.state.query,
        resets: h.item.resets,
        reportsAdded: reports.length - baseReports,
        viewTimersAdded: viewTimers().length - baseViewTimers,
        laserRebuilds,
        followEnabled: h.mounted.state.follow.enabled,
        followSeq: h.mounted.state.follow.seq,
        locked: h.mounted.state.locked,
        followCallsAdded: h.followCalls.length - baseFollowCalls,
      };

      // A genuine viewport pan MUST still rebuild #laser-annotations and schedule a view report.
      h.viewer.viewport.panTo(new Point(0.45, 0.27));
      h.viewer.handlers['update-viewport']();
      const afterPan = {
        laserRebuilds,
        viewTimersAdded: viewTimers().length - baseViewTimers,
      };
      h.windowListeners.pagehide();
      return { duringLut, afterPan };
    """)
    assert result["duringLut"] == {
        "applied1": True,
        "applied2": True,
        "query": "c=0&win=0%3A128&g=original&t=2&p=4&z=1",
        "resets": 2,
        "reportsAdded": 0,
        "viewTimersAdded": 0,
        "laserRebuilds": 0,
        "followEnabled": True,
        "followSeq": 0,
        "locked": True,
        "followCallsAdded": 0,
    }
    assert result["afterPan"]["laserRebuilds"] == 1
    assert result["afterPan"]["viewTimersAdded"] == 1


def test_set_rois_aspect_mismatch_withholds_import_result_and_hides_repair_while_keeping_diagnostics():
    result = run(r"""
      const h = harness({ initialContext: { rois: [{ x: 10, y: 10, w: 1, h: 1, index: 99 }], roiIndex: 0 } });
      const m = h.mounted;
      // Valid 2-step resized pair on 31578x22409 succeeds via setRois.
      const h2step = harness({ infoOverrides: { width: 31578, height: 22409 } });
      const accepted2step = h2step.mounted.setRois({
        ok: true, name: '3-1.txt', coordinateSize: { width: 8000, height: 5676 },
        text: 'INDEX\tX1\tY1\tX2\tY2\tNOTE\n1\t10\t20\t30\t40\ttwo-step',
      });

      // Aspect-mismatched TXT with a repairable zero-area row must withhold importResult,
      // hide & disable Repair, surface both dimensions in status, and keep diagnostics visible.
      const acceptedMismatch = m.setRois({
        ok: true, name: 'wrong.txt', coordinateSize: { width: 1000, height: 1000 },
        text: 'INDEX\tX1\tY1\tX2\tY2\tNOTE\n41\t50\t43\t50\t42\tpoint\n42\t10\t10\t20\t20\tok',
      });
      return {
        accepted2step,
        twoStepCount: h2step.mounted.state.rois.length,
        acceptedMismatch,
        importResult: m.state.importResult,
        reviewHidden: h.element('roi-import-review').hidden,
        repairHidden: h.element('roi-import-repair').hidden,
        repairDisabled: h.element('roi-import-repair').disabled,
        repairCall: m.repairRois(),
        issues: h.element('roi-import-issues').textContent,
        status: h.element('overlay-status').textContent,
        preservedRois: m.state.rois,
      };
    """)
    assert result["accepted2step"] is True and result["twoStepCount"] == 1
    assert result["acceptedMismatch"] is False
    assert result["importResult"] is None
    assert result["reviewHidden"] is False
    assert result["repairHidden"] is True
    assert result["repairDisabled"] is True
    assert result["repairCall"] is False
    assert "INDEX 41" in result["issues"]
    assert "JPG/PNG (1000 × 1000)" in result["status"]
    assert "current image (1000 × 500)" in result["status"]
    assert result["preservedRois"] == [{"x": 10, "y": 10, "w": 1, "h": 1, "index": 99, "label": ""}]


def test_start_display_loop_advances_revision_past_rejected_snapshots_without_spinning():
    result = run("""
      const waitCalls = [];
      let statePulls = 0;
      const queue = [
        // Rejected snapshot (oversized query >16384 bytes) at rev 4 must advance cursor to 4.
        { ok: true, launch_token: 'tok-spin', revision: 4, query: '?c=' + '0,'.repeat(9000) + '&g=original&t=2&p=4&z=1', expired: false, unchanged: false },
        // Mismatched launch_token must NOT advance displayRevision.
        { ok: true, launch_token: 'other-tok', revision: 9, query: '?c=0&p=999&g=original&t=2&p=4&z=1', expired: false, unchanged: false },
        // Next valid update arrives at rev 5 and applies cleanly.
        { ok: true, launch_token: 'tok-spin', revision: 5, query: '?c=0&g=original&t=2&p=4&z=1', expired: false, unchanged: false },
        { ok: false, closed: true },
      ];
      const h = harness({
        withWorld: true,
        initialContext: { launch_token: 'tok-spin', display_revision: 0 },
        bridgeOverrides: {
          async translucent_display_state() {
            statePulls += 1;
            // Initial pull returns a rejected snapshot at rev 3 (wrong base param p=999) -> cursor advances to 3.
            return { ok: true, launch_token: 'tok-spin', revision: 3, query: '?c=0&p=999&g=original&t=2&z=1', expired: false };
          },
          async wait_translucent_display(token, afterRev, timeoutMs) {
            waitCalls.push([token, afterRev, timeoutMs]);
            return queue.shift();
          },
        },
      });
      for (let i = 0; i < 20; i++) await Promise.resolve();
      return {
        statePulls,
        waitCalls,
        finalRev: h.mounted.state.displayRevision,
        finalQuery: h.mounted.state.query,
        status: h.element('overlay-status').textContent,
      };
    """)
    assert result["statePulls"] == 1
    assert result["waitCalls"] == [
        ["tok-spin", 3, 25000],
        ["tok-spin", 4, 25000],
        ["tok-spin", 4, 25000],
        ["tok-spin", 5, 25000],
    ]
    assert result["finalRev"] == 5
    assert result["finalQuery"] == "c=0&g=original&t=2&p=4&z=1"
    assert result["status"] == ""


def test_overlay_pointer_capture_guards_errors_idle_pointerup_cancel_and_lostcapture():
    result = run("""
      const h = harness({
        bridgeOverrides: {
          async start_window_drag() { return false; },
          async move_window() { return { ok: true }; },
        },
      });
      const ov = h.element('overlay');
      const dragBtn = h.element('window-drag');
      const captured = new Set();
      const log = [];
      let throwOnSet = false;
      let throwOnRelease = false;
      ov.setPointerCapture = (id) => {
        log.push(['set', id]);
        if (throwOnSet) throw new Error('NotFoundError');
        captured.add(id);
      };
      ov.hasPointerCapture = (id) => captured.has(id);
      ov.releasePointerCapture = (id) => {
        log.push(['release', id]);
        if (throwOnRelease) throw new Error('NotFoundError');
        captured.delete(id);
      };
      const ev = (extra = {}) => ({
        button: 0, pointerId: 7, screenX: 100, screenY: 120,
        preventDefault() {}, stopImmediatePropagation() {}, ...extra,
      });

      // 1) Plain pointerup without active gesture must NOT call releasePointerCapture.
      ov.listeners.pointerup(ev({ pointerId: 99 }));
      const logAfterIdleUp = log.slice();

      // 2) Active drag tracks pointerId, ignores foreign pointerup, and releases only when held.
      await dragBtn.listeners.pointerdown(ev({ pointerId: 7 }));
      const gesturePtrId = h.mounted.state.gesture?.pointerId;
      ov.listeners.pointerup(ev({ pointerId: 8, screenX: 200, screenY: 200 }));
      const stillActiveAfterForeignUp = Boolean(h.mounted.state.gesture);
      ov.listeners.pointerup(ev({ pointerId: 7, screenX: 110, screenY: 130 }));
      const afterNormalUp = { gesture: h.mounted.state.gesture, captured: [...captured], log: log.slice() };

      // 3) pointercancel releases capture and clears gesture.
      log.length = 0;
      await dragBtn.listeners.pointerdown(ev({ pointerId: 11 }));
      ov.listeners.pointercancel(ev({ pointerId: 11 }));
      const afterCancel = { gesture: h.mounted.state.gesture, captured: [...captured], log: log.slice() };

      // 4) lostpointercapture clears gesture without calling releasePointerCapture.
      log.length = 0;
      await dragBtn.listeners.pointerdown(ev({ pointerId: 12 }));
      captured.delete(12);
      ov.listeners.lostpointercapture(ev({ pointerId: 12 }));
      const afterLost = { gesture: h.mounted.state.gesture, log: log.slice() };

      // 5) Throwing setPointerCapture / releasePointerCapture never crashes handlers.
      log.length = 0;
      throwOnSet = true;
      await dragBtn.listeners.pointerdown(ev({ pointerId: 15 }));
      const activeDespiteSetThrow = Boolean(h.mounted.state.gesture);
      captured.add(15);
      throwOnRelease = true;
      ov.listeners.pointerup(ev({ pointerId: 15 }));
      const gestureAfterReleaseThrow = h.mounted.state.gesture;

      return {
        logAfterIdleUp,
        gesturePtrId,
        stillActiveAfterForeignUp,
        afterNormalUp,
        afterCancel,
        afterLost,
        activeDespiteSetThrow,
        gestureAfterReleaseThrow,
      };
    """)
    assert result["logAfterIdleUp"] == []
    assert result["gesturePtrId"] == 7
    assert result["stillActiveAfterForeignUp"] is True
    assert result["afterNormalUp"] == {
        "gesture": None, "captured": [], "log": [["set", 7], ["release", 7]],
    }
    assert result["afterCancel"] == {
        "gesture": None, "captured": [], "log": [["set", 11], ["release", 11]],
    }
    assert result["afterLost"] == {"gesture": None, "log": [["set", 12]]}
    assert result["activeDespiteSetThrow"] is True
    assert result["gestureAfterReleaseThrow"] is None


def test_read_view_signature_uses_local_laser_target_is_calibrated_and_handles_null():
    result = run("""
      const laserTargetMod = require(require('path').join(require('path').dirname(process.argv[1]), 'laser-target-v1.js'));
      const nullSafe = laserTargetMod.isCalibrated(null, [10, 20, 800, 500], 1);
      const undefSafe = laserTargetMod.isCalibrated(undefined, [10, 20, 800, 500], 1);

      const reports = [];
      const h = followHarness({
        initialContext: {
          laser_target: {
            offset_css: [0, 0], side_um: 18, rotation_deg: 45,
            window: [10, 20, 800, 500], dpr: 2,
          },
        },
        winOverrides: { screenX: 10, screenY: 20, innerWidth: 800, innerHeight: 500, devicePixelRatio: 2 },
        bridgeOverrides: {
          async report_overlay_view(view) { reports.push(view); return { ok: true }; },
        },
      });
      const settle = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
      await settle();

      const viewTimers = () => [...h.timers.values()].filter(t => t.delay === 200);
      const baseTimers = viewTimers().length;

      // Without moving window or changing calibration, update-viewport does NOT schedule a view report.
      h.viewer.handlers['update-viewport']();
      const afterSame = viewTimers().length - baseTimers;

      // Moving the window invalidates laserTarget.isCalibrated(state.target, frame, dpr)
      // even though state.target has no `.calibrated` property -> update-viewport schedules view report.
      h.win.screenX = 50;
      h.viewer.handlers['update-viewport']();
      const afterMoved = viewTimers().length - baseTimers;
      const targetStatus = h.element('laser-target-status').textContent;

      h.windowListeners.pagehide();
      return { nullSafe, undefSafe, afterSame, afterMoved, targetStatus };
    """)
    assert result["nullSafe"] is False
    assert result["undefSafe"] is False
    assert result["afterSame"] == 0
    assert result["afterMoved"] == 1
    assert "Recalibrate" in result["targetStatus"]


def test_locked_hover_rects_refresh_via_resize_observer_details_toggle_and_visibility_fallbacks():
    result = run("""
      const rectReports = [];
      const observers = [];
      class FakeResizeObserver {
        constructor(cb) {
          this.cb = cb;
          this.observed = [];
          this.disconnected = false;
          observers.push(this);
        }
        observe(el) { this.observed.push(el); }
        disconnect() { this.disconnected = true; }
      }
      const rafQueue = [];
      let rafSeq = 0;
      const fakeDetails = {
        listeners: {},
        addEventListener(name, cb) { this.listeners[name] = cb; },
        removeEventListener(name, cb) { if (this.listeners[name] === cb) delete this.listeners[name]; },
      };
      const rectsById = {
        'overlay-lock': { left: 18, top: 456, width: 36, height: 36 },
        'overlay-close': { left: 755, top: 9, width: 36, height: 36 },
        'stage-follow-control': { left: 12, top: 50, width: 140, height: 28 },
        'stage-follow-settings': { left: 12, top: 85, width: 275, height: 180 },
        'opacity-control': { left: 60, top: 464, width: 190, height: 24 },
        'roi-controls': { left: 620, top: 9, width: 120, height: 36 },
        'roi-import-review': { left: 12, top: 320, width: 260, height: 42 },
      };

      const h = followHarness({
        winOverrides: {
          ResizeObserver: FakeResizeObserver,
          requestAnimationFrame(cb) { const id = ++rafSeq; rafQueue.push({ id, cb }); return id; },
          cancelAnimationFrame(id) {
            const idx = rafQueue.findIndex(item => item.id === id);
            if (idx >= 0) rafQueue.splice(idx, 1);
          },
        },
        docOverrides: {
          querySelectorAll(sel) {
            if (sel === '#stage-follow-settings details') return [fakeDetails];
            return [];
          },
        },
        bridgeOverrides: {
          async set_locked_interactive_rects(rects) {
            rectReports.push(JSON.parse(JSON.stringify(rects)));
            return { ok: true, count: rects.length };
          },
          async set_stage_follow_flips(v) {
            return { ok: true, ...v, message: 'Applied temporarily' };
          },
        },
      });
      for (const [id, rect] of Object.entries(rectsById)) {
        h.element(id).getBoundingClientRect = () => ({ ...rect });
      }
      const settle = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
      await h.mounted.pollSlacsDiscovery();
      await settle();

      // Interactive ResizeObserver observes all 7 LOCKED_INTERACTIVE_IDS elements.
      const interactiveObs = observers[1];
      const observedIds = interactiveObs.observed.map(el => el.id);

      // While unlocked, ResizeObserver callbacks do not report rects.
      interactiveObs.cb();
      while (rafQueue.length) rafQueue.shift().cb();
      const countWhileUnlocked = rectReports.length;

      // Lock overlay and open follow settings.
      await h.mounted.toggleLock();
      h.element('stage-follow-options').listeners.click();
      await settle();
      const afterOpenCount = rectReports.length;

      // 1) Coalesced + deduplicated ResizeObserver: unchanged rects produce 0 reports.
      interactiveObs.cb();
      interactiveObs.cb();
      const queuedUnchanged = rafQueue.length;
      while (rafQueue.length) rafQueue.shift().cb();
      const afterUnchangedObs = rectReports.length;

      // 2) Settings grows taller (e.g. <details> expanded): 3 burst callbacks coalesce into 1 report.
      rectsById['stage-follow-settings'].height = 310;
      interactiveObs.cb();
      interactiveObs.cb();
      interactiveObs.cb();
      const queuedBurst = rafQueue.length;
      while (rafQueue.length) rafQueue.shift().cb();
      const afterExpandedObs = rectReports.length;
      const expandedHeight = rectReports.at(-1).find(r => r.y === 85)?.height;

      // 3) Mock-DOM fallback: <details> toggle inside stage-follow-settings & roi-import-review.
      const beforeDetailsToggle = rectReports.length;
      fakeDetails.listeners.toggle();
      const afterFollowDetailsToggle = rectReports.length;
      h.element('roi-import-review').hidden = false;
      h.element('roi-import-review').listeners.toggle();
      const afterReviewToggle = rectReports.length;

      // 4) Visibility fallbacks: followFlipHint, followRoughness, followDisconnected, and importReview.
      const beforeFlipHint = rectReports.length;
      await h.mounted.setFollowFlips({ x: true, y: false });
      await settle();
      const afterFlipHint = rectReports.length;

      const beforeRoughness = rectReports.length;
      h.mounted.setStepAuto(false);
      const afterRoughness = rectReports.length;

      // Unlock briefly to start follow & re-lock, then trigger revokeStageFollow to show followDisconnected.
      await h.mounted.toggleLock();
      await h.mounted.startStageFollow();
      await h.mounted.toggleLock();
      await settle();
      const beforeDisconnected = rectReports.length;
      h.mounted.revokeStageFollow({ session_id: 'session-one', message: 'SLACS exited' });
      const afterDisconnected = rectReports.length;

      // importReview visibility change (visible -> hidden via applyContext while locked).
      h.element('roi-import-review').hidden = false;
      const beforeImportReviewHide = rectReports.length;
      h.mounted.applyContext({ rois: [] });
      const afterImportReviewHide = rectReports.length;

      // 5) pagehide disconnects ResizeObserver and removes <details> toggle listeners.
      h.windowListeners.pagehide();
      return {
        observedIds,
        countWhileUnlocked,
        queuedUnchanged,
        afterOpenCount,
        afterUnchangedObs,
        queuedBurst,
        afterExpandedObs,
        expandedHeight,
        beforeDetailsToggle,
        afterFollowDetailsToggle,
        afterReviewToggle,
        beforeFlipHint,
        afterFlipHint,
        beforeRoughness,
        afterRoughness,
        beforeDisconnected,
        afterDisconnected,
        beforeImportReviewHide,
        afterImportReviewHide,
        disconnected: interactiveObs.disconnected,
        detailsListenerAfterHide: Boolean(fakeDetails.listeners.toggle),
      };
    """)
    assert result["observedIds"] == [
        "overlay-lock", "overlay-close", "stage-follow-control", "stage-follow-settings",
        "opacity-control", "roi-controls", "roi-import-review",
    ]
    assert result["countWhileUnlocked"] == 0
    assert result["queuedUnchanged"] == 1
    assert result["afterUnchangedObs"] == result["afterOpenCount"]
    assert result["queuedBurst"] == 1
    assert result["afterExpandedObs"] == result["afterOpenCount"] + 1
    assert result["expandedHeight"] == 310
    assert result["afterFollowDetailsToggle"] == result["beforeDetailsToggle"] + 1
    assert result["afterReviewToggle"] == result["afterFollowDetailsToggle"] + 1
    assert result["afterFlipHint"] > result["beforeFlipHint"]
    assert result["afterRoughness"] > result["beforeRoughness"]
    assert result["afterDisconnected"] > result["beforeDisconnected"]
    assert result["afterImportReviewHide"] > result["beforeImportReviewHide"]
    assert result["disconnected"] is True
    assert result["detailsListenerAfterHide"] is False


def test_async_native_drag_resolution_does_not_release_superseding_gesture_capture():
    result = run("""
      const pendingDrags = [];
      const h = harness({
        bridgeOverrides: {
          start_window_drag() {
            return new Promise(resolve => { pendingDrags.push(resolve); });
          },
          async move_window() { return { ok: true }; },
        },
      });
      const ov = h.element('overlay');
      const dragBtn = h.element('window-drag');
      const captured = new Set();
      const log = [];
      ov.setPointerCapture = (id) => { log.push(['set', id]); captured.add(id); };
      ov.hasPointerCapture = (id) => captured.has(id);
      ov.releasePointerCapture = (id) => { log.push(['release', id]); captured.delete(id); };
      const ev = (extra = {}) => ({
        button: 0, pointerId: 1, screenX: 100, screenY: 120,
        preventDefault() {}, stopImmediatePropagation() {}, ...extra,
      });

      // First drag starts and awaits start_window_drag() with pointerId 1.
      const first = dragBtn.listeners.pointerdown(ev({ pointerId: 1 }));
      // Before first resolves, a superseding drag starts with the same pointerId 1.
      const second = dragBtn.listeners.pointerdown(ev({ pointerId: 1, screenX: 150 }));
      const secondGesture = h.mounted.state.gesture;

      // Now the stale first start_window_drag() resolves to true.
      pendingDrags[0](true);
      await first;
      const afterStaleResolve = {
        sameGesture: h.mounted.state.gesture === secondGesture,
        stillCaptured: captured.has(1),
        log: log.slice(),
      };

      // When the active second drag resolves to true, it releases capture and clears gesture.
      pendingDrags[1](true);
      await second;
      return {
        afterStaleResolve,
        finalGesture: h.mounted.state.gesture,
        finalCaptured: [...captured],
        finalLog: log.slice(),
      };
    """)
    assert result["afterStaleResolve"] == {
        "sameGesture": True,
        "stillCaptured": True,
        "log": [["set", 1], ["release", 1], ["set", 1]],
    }
    assert result["finalGesture"] is None
    assert result["finalCaptured"] == []
    assert result["finalLog"] == [["set", 1], ["release", 1], ["set", 1], ["release", 1]]
