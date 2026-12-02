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
      const activeFrameParams=()=>({t:5,p:0,z:6}), spatialImageReady=()=>true;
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
