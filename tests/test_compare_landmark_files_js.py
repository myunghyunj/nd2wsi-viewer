"""A portable comparison fit must identify all displayed image planes."""

import json

import pytest
from node_host import run_node
from test_compare_orientation_js import STATIC, run

SOURCES = """
const bindings = new Map();
for (const [sid, st] of compare.states) {
  bindings.set(sid, {identity:'fingerprint-'+sid, generation:st.spatialContext.sourceGeneration,
    series:sid === 'a' ? 0 : 1, plane:[2,0,3], size:[1000,800],
    umPerPixelXY:[st.pixelSizeUm.x,st.pixelSizeUm.y]});
  frames.get(sid).contentWindow.nd2CompareLandmarkSource=()=>structuredClone(bindings.get(sid));
}
"""


def test_pane_exports_only_current_native_plane_and_full_resolution_identity():
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    start = script.index("window.nd2CompareLandmarkSource =")
    capture = script[start:script.index("\n};", start) + 3]
    result = run_node("""
      const window={}, state={info:{source_identity:'f',generation:'g',seriesIndex:2,
        width:120,height:99,pixelSizeUm:[2,0.75],selection:{t:3,p:4,z:'max'}}};
      const activeFrameParams=()=>({t:5,p:0,z:6}), frameImageReady=()=>true;
    """ + capture + """
      const native=window.nd2CompareLandmarkSource();
      state.plate={}; const plate=window.nd2CompareLandmarkSource();
      state.info.storage='overview-degraded';
      console.log(JSON.stringify({native,plate,degraded:window.nd2CompareLandmarkSource()}));
    """)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["native"]["plane"] == [3, 4, "max"]
    assert out["native"]["umPerPixelXY"] == [0.75, 2]
    assert out["plate"]["series"] == 2 and out["plate"]["plane"] == [5, 0, 6]
    assert out["degraded"] is None


def test_group_load_recomputes_fits_by_source_and_keeps_manual_adjustments():
    result = run(SOURCES + """
      compare.pairs.get('b').orientation = Align.reorient(Align.identity(), 'rotate-right');
      compare.pairs.get('c').forceRelative = true;
      fitAll();
      const b=compare.pairs.get('b');
      b.transform.tx+=3.125; b.transform.ty-=2; updatePairResidual(b);
      const before=JSON.stringify([...compare.pairs].map(([sid,p])=>[sid,p.transform]));
      const saved=JSON.parse(JSON.stringify(alignmentDocument()));
      saved.members.reverse();
      for(const sid of compare.members) compare.pairs.set(sid,newPair());
      loadAlignmentDocument(saved);
      const now=compare.members.map(sid=>[sid,compare.pairs.get(sid).transform]);
      ({exact:before===JSON.stringify(now),orientation:compare.pairs.get('b').orientation,
        shift:compare.pairs.get('b').manualOffset,relative:compare.pairs.get('c').forceRelative,
        rms:compare.pairs.get('c').fit.rms,points:compare.anchorSet.points.length});
    """)
    assert result["exact"] and result["relative"] and result["points"] == 4
    assert result["orientation"]["b"] == 1 and result["shift"] == {"x": 3.125, "y": -2}
    assert result["rms"] == pytest.approx(0)


@pytest.mark.parametrize("linked, mode", [(True, "scale"), (True, "scale-frame"), (False, "scale")])
def test_committing_and_loading_landmarks_preserve_link_settings(linked, mode):
    result = run(SOURCES + f"""
      compare.linked={str(linked).lower()}; compare.linkMode='{mode}';
      fitAll();
      const committed=[compare.committedGroup.linked,compare.committedGroup.linkMode];
      const saved=alignmentDocument();
      loadAlignmentDocument(saved);
      ([committed,[compare.linked,compare.linkMode]]);
    """)
    assert result == [[linked, mode], [linked, mode]]


@pytest.mark.parametrize("mutation", [
    "file.members[1].source.identity='other'",
    "delete file.anchor.source.generation",
    "file.members[0].source.plane[2]++",
    "file.members[0].source.series++",
    "file.members[0].source.umPerPixelXY.reverse(); file.members[0].source.umPerPixelXY[0]*=2",
    "file.anchor.source.size[1]++",
    "file.members[1].source=file.members[0].source",
    "file.members[1].points[1]=file.members[1].points[2]",
    "file.members[1].offset=[1,Infinity]",
    "file.members[1].orientation=[1,1,0,1]",
    "file.members[1].mapping='normalized'",
    "file.coordinateSpace='screen'",
])
def test_invalid_file_never_partially_applies(mutation):
    result = run(SOURCES + """
      fitAll();
      const file=JSON.parse(JSON.stringify(alignmentDocument()));
      const before=JSON.stringify([...compare.pairs]), revision=compare.committedRevision;
    """ + mutation + """;
      let rejected=false;
      try { loadAlignmentDocument(file); } catch { rejected=true; }
      ({rejected, untouched:before===JSON.stringify([...compare.pairs]) &&
        revision===compare.committedRevision});
    """)
    assert result == {"rejected": True, "untouched": True}


def test_draft_and_committed_fit_stay_bound_to_the_original_plane():
    result = run(SOURCES + """
      fitAll();
      bindings.get('b').plane[2]++;
      let stale=false;
      try { alignmentDocument(); } catch { stale=true; }
      startLandmarks();
      const cleared=compare.landmark.edit.pairs.get('b').landmarks.length===0;
      putLandmarks('b',squarePoints);
      bindings.get('b').plane[0]++;
      const committed=commitLandmarkEdit(compare.landmark.edit.editId);
      ({stale,cleared,committed});
    """)
    assert result == {"stale": True, "cleared": True, "committed": False}


def test_rebuilt_caches_can_import_for_identical_acquisitions_and_geometry():
    result = run(SOURCES + """
      fitAll();
      const saved=JSON.parse(JSON.stringify(alignmentDocument()));
      for(const [sid,source] of bindings) {
        source.generation='new-'+sid;
        compare.states.get(sid).spatialContext.sourceGeneration=source.generation;
      }
      loadAlignmentDocument(saved);
      alignmentDocument().members.map(m=>m.source.generation);
    """)
    assert result == ["new-b", "new-c"]


def test_swapped_noisy_fit_round_trips_in_its_original_fitting_direction():
    result = run(SOURCES + """
      compare.members=['b'];compare.pairs.delete('c');
      startLandmarks();putLandmarks('a',squarePoints);
      putLandmarks('b',squarePoints.map((p,i)=>({x:p.x+(i===2?24:0),y:p.y})));
      commitLandmarkEdit(compare.landmark.edit.editId);
      swapComparedSlides();
      const before=compare.pairs.get('a').transform;
      const saved=JSON.parse(JSON.stringify(alignmentDocument()));
      loadAlignmentDocument(saved);
      const after=compare.pairs.get('a').transform;
      ({inverse:saved.members[0].inverseFit, same:
        Object.keys(before).every(k=>Math.abs(before[k]-after[k])<1e-10)});
    """)
    assert result == {"inverse": True, "same": True}


def test_unpainted_or_wrong_plane_cannot_start_collect_or_commit_local_landmarks():
    result = run("""
      const pane = frames.get("b").contentWindow;
      let key = null;
      pane.nd2DisplayedFrameKey=()=>key;
      pane.nd2CompareLandmarkSource=()=>null;
      startLandmarks();
      const startedPending=compare.landmark.active;
      key="b:t0";startLandmarks();
      const edit=compare.landmark.edit;
      putLandmarks("a",squarePoints);putLandmarks("c",squarePoints);
      key=null;putLandmarks("b",squarePoints);
      const ignoredPending=edit.pairs.get("b").landmarks.length===0;
      key="b:t1";putLandmarks("b",squarePoints);
      const ignoredChanged=edit.pairs.get("b").landmarks.length===0;
      key="b:t0";putLandmarks("b",squarePoints);
      const canCommit=landmarkCommitReady(edit);
      key=null;
      const rejected=!commitLandmarkEdit(edit.editId);
      ({startedPending,ignoredPending,ignoredChanged,canCommit,rejected});
    """)
    assert result == {"startedPending": False, "ignoredPending": True, "ignoredChanged": True,
                      "canCommit": True, "rejected": True}


def test_landmarks_and_bookmarks_require_the_requested_plane_to_paint():
    script = r"""
const fs=require("fs"),path=require("path"),root=process.argv[1];
const app=fs.readFileSync(path.join(root,"app.js"),"utf8");
const geometry=require(path.join(root,"viewer-geometry-v1.js"));
const fn=(start,end)=>app.slice(app.indexOf(start),app.indexOf(end,app.indexOf(start))).trim();
const item={reset(){},getFullyLoaded:()=>true},gate=geometry.createTileRefreshGate({getItem:()=>item});
const state={tileRefreshGate:gate,info:{source_identity:"a",generation:"g",width:16,height:16},plate:{t:0},
  viewer:{viewport:{},world:{getItemCount:()=>1}},viewportRelay:{},landmark:{active:true,points:[],needed:4,frameKey:"0"}};
const win={},toasts=[],phrase=()=>"t="+state.plate.t+"&p=0&z=0";
const params=()=>({t:state.plate.t,p:0,z:0});
const pane=Function("window","state","activeFrameContext","activeFrameParams","tileQuery","spatialPaneReady","showToast",
  fn("function spatialImageReady()","function spatialPaneReady()")+"\n"+
  fn("window.nd2DisplayedFrameKey =","// Copy display state")+"\n"+
  fn("function placeLandmark(","function undoLandmark()")+"\nreturn {frameImageReady,placeLandmark};"
)(win,state,()=>({key:String(state.plate.t)}),params,phrase,()=>true,m=>toasts.push(m));
const save={},name={value:"test"},status=[],captures=[];
const doc={"bookmark-name":name,"bookmark-save":save,"bookmark-include-luts":{checked:false}};
win.Nd2ViewBookmarks={capture:()=>{captures.push(state.plate.t);return {name:"test"}}};
const saveSrc=fn("function wireViewBookmarks()",'  $("bookmark-apply-luts").onclick')+"\n}\nwireViewBookmarks();";
Function("window","state","$","frameImageReady","activeFrameParams","safeFilenamePart","downloadJsonFile","bookmarkStatus",
  saveSrc)(win,state,id=>doc[id],pane.frameImageReady,params,x=>x,()=>{},m=>status.push(m));
const draw=()=>gate.onTiledImageDrawn({tiledImage:item,tiles:[{getUrl:()=>"/tile?"+gate.getActiveQuery()}]});
gate.resetState(phrase(),{painted:false});
const beforeFirst=win.nd2DisplayedFrameKey();draw();const original=win.nd2DisplayedFrameKey();
state.plate.t=1;gate.request(phrase());state.plate.t=2;gate.request(phrase());
const pending=[gate.getActiveQuery(),pane.frameImageReady(),win.nd2DisplayedFrameKey(),win.nd2CompareLandmarkSource()];
pane.placeLandmark({x:10,y:10});save.onclick();draw();
const afterFirst=[gate.getActiveQuery(),pane.frameImageReady(),win.nd2DisplayedFrameKey()];draw();
const painted=[pane.frameImageReady(),win.nd2DisplayedFrameKey(),win.nd2CompareLandmarkSource().plane];
pane.placeLandmark({x:10,y:10});save.onclick();
console.log(JSON.stringify({beforeFirst,original,pending,afterFirst,painted,retained:state.landmark.points.length,guarded:toasts.length,captures,status}));
"""
    out = json.loads(run_node(script, STATIC, check=True).stdout)
    assert out["beforeFirst"] is None and out["original"] == "0"
    assert out["pending"] == ["t=1&p=0&z=0", False, None, None]
    assert out["afterFirst"] == ["t=2&p=0&z=0", False, None]
    assert out["painted"] == [True, "2", [2, 0, 0]]
    assert out["retained"] == 0 and out["guarded"] == 2
    assert out["captures"] == [2] and "finish drawing" in out["status"][0]
