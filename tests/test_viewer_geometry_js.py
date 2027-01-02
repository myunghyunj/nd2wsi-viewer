"""Viewer geometry shared by the main pane and the translucent window: functions, no state."""

import json
from pathlib import Path

import pytest
from node_host import run_node

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi" / "static"
MODULE = STATIC / "viewer-geometry-v1.js"

SETUP = r"""
const geometry=require(process.argv[1]);
class Point{constructor(x,y){this.x=x;this.y=y;}}
const OSD={Point};
// Server order: level 0 is full resolution. 768/1092 is a level whose
// scale*width drifts to 768.0000000000001 and would request a fourth column.
const info={width:1092,height:500,tileSize:256,
  levels:[{width:1092,height:500,path:'0'},{width:768,height:256,path:'1'},
    {width:501,height:251,path:'2'},{width:256,height:128,path:'3'}]};
function fakeViewport({flip=false,width=800,height=600,zoom=2.5,scale=.5,offset={x:100,y:50}}={}){
  // element = image * scale + offset; the flip is the module's job, not OSD's.
  const calls=[];
  return {calls,
    getFlip(){return flip;},
    getContainerSize(){return new Point(width,height);},
    imageToViewerElementCoordinates(p){return new Point(p.x*scale+offset.x,p.y*scale+offset.y);},
    viewerElementToImageCoordinates(p){return new Point((p.x-offset.x)/scale,(p.y-offset.y)/scale);},
    getZoom(current){calls.push(['getZoom',current]);return zoom;},
    zoomTo(...args){calls.push(['zoomTo',...args]);zoom=args[0];},
    panTo(...args){calls.push(['panTo',...args]);},
    imageToViewportCoordinates(x,y){calls.push(['toViewport',typeof x]);
      return typeof x==='object'?new Point(x.x/info.width,x.y/info.width):new Point(x/info.width,y/info.width);},
  };
}
"""


def run(body):
    script = SETUP + "\nprocess.stdout.write(JSON.stringify((()=>{\n" + body + "\n})()));"
    result = run_node(script, MODULE, check=True)
    return json.loads(result.stdout)


def test_tile_source_reverses_levels_and_counts_exact_tiles_on_odd_sized_levels():
    out = run("""
      const source=geometry.makeTileSource({info,OSD});
      const levels=[0,1,2,3];
      return {shape:[source.width,source.height,source.tileSize,source.tileOverlap,source.minLevel,source.maxLevel],
        scales:levels.map(l=>source.getLevelScale(l)),
        tiles:levels.map(l=>source.getNumTiles(l)),
        pointTiles:source.getNumTiles(0) instanceof Point,
        drifted:levels.map(l=>Math.ceil(source.getLevelScale(l)*info.width/info.tileSize)),
        url:source.getTileUrl(1,2,0)};
    """)
    assert out["shape"] == [1092, 500, 256, 0, 0, 3]
    assert out["scales"] == pytest.approx([256 / 1092, 501 / 1092, 768 / 1092, 1])
    assert out["tiles"] == [{"x": 1, "y": 1}, {"x": 2, "y": 1}, {"x": 3, "y": 1}, {"x": 5, "y": 2}]
    assert out["pointTiles"] is True
    # OSD's default scale-based count would ask for one tile past the edge here.
    assert out["drifted"][2] == 4
    assert out["url"] == "api/tile/2/2/0.jpg"


def test_tile_url_prefixes_base_url_and_reads_a_query_function_per_request():
    out = run("""
      const fixed=geometry.makeTileSource({info,OSD,baseUrl:'http://localhost:9876/token/s/abc/',
        query:'?c=0%2C2&g=original'});
      let current='?c=0',reads=0;
      const live=geometry.makeTileSource({info,OSD,query:()=>{reads++;return current;}});
      const before=reads;
      const first=live.getTileUrl(3,1,0);
      current='?c=1&t=2';
      const second=live.getTileUrl(3,1,0);
      current='';
      const third=live.getTileUrl(0,0,0);
      return {fixed:fixed.getTileUrl(0,3,1),before,first,second,third,reads};
    """)
    assert out["fixed"] == "http://localhost:9876/token/s/abc/api/tile/3/3/1.jpg?c=0%2C2&g=original"
    assert out["before"] == 0
    assert out["first"] == "api/tile/0/1/0.jpg?c=0"
    assert out["second"] == "api/tile/0/1/0.jpg?c=1&t=2"
    assert out["third"] == "api/tile/3/0/0.jpg"
    assert out["reads"] == 3


def test_tile_bounds_doubles_source_dimensions_on_finest_enhance_2x_tiles():
    out = run("""
      class Rect{constructor(x,y,w,h){this.x=x;this.y=y;this.width=w;this.height=h;}}
      let q='?c=0';
      const src=geometry.makeTileSource({info,OSD:{Point,Rect},query:()=>q});
      const normOff=src.getTileBounds(3,1,0,false);
      const srcOff=src.getTileBounds(3,1,0,true);
      const edgeOff=src.getTileBounds(3,4,1,true);
      q='?c=0&enhance=2x';
      const normOn=src.getTileBounds(3,1,0,false);
      const srcOn=src.getTileBounds(3,1,0,true);
      const edgeOn=src.getTileBounds(3,4,1,true);
      const coarseOn=src.getTileBounds(2,1,0,true);
      return {
        isRect: srcOn instanceof Rect,
        normOff, srcOff, edgeOff,
        normOn, srcOn, edgeOn, coarseOn,
      };
    """)
    assert out["isRect"] is True
    assert out["normOff"] == pytest.approx({"x": 256 / 1092, "y": 0.0, "width": 256 / 1092, "height": 256 / 1092})
    assert out["normOn"] == pytest.approx(out["normOff"])
    assert out["srcOff"] == {"x": 0, "y": 0, "width": 256, "height": 256}
    assert out["srcOn"] == {"x": 0, "y": 0, "width": 512, "height": 512}
    # Edge tile at x=4 (1092 - 1024 = 68 px wide), y=1 (500 - 256 = 244 px high)
    assert out["edgeOff"] == {"x": 0, "y": 0, "width": 68, "height": 244}
    assert out["edgeOn"] == {"x": 0, "y": 0, "width": 136, "height": 488}
    # Overview levels are not 2x super-sampled
    assert out["coarseOn"] == {"x": 0, "y": 0, "width": 256, "height": 256}


def test_tile_bounds_and_tile_at_point_eliminate_odd_dimension_floor_pyramid_shift():
    out = run("""
      class Rect{constructor(x,y,w,h){this.x=x;this.y=y;this.width=w;this.height=h;}}
      const W0=15351, H0=12700, tileSize=512;
      const levels=[];
      for(let k=0;k<6;k++){
        const ds=1<<k;
        levels.push({path:String(k),width:Math.floor(W0/ds),height:Math.floor(H0/ds),downsample:ds});
      }
      const oddInfo={width:W0,height:H0,tileSize,levels};
      const src=geometry.makeTileSource({info:oddInfo,OSD:{Point,Rect}});
      const checks=[];
      for(let osdL=0;osdL<=src.maxLevel;osdL++){
        const srvIdx=src.maxLevel-osdL;
        const lv=levels[srvIdx];
        const ds=lv.downsample;
        const num=src.getNumTiles(osdL);
        for(const tx of [0, Math.min(3, num.x-1), num.x-1]){
          const ty=Math.min(2, num.y-1);
          const b=src.getTileBounds(osdL,tx,ty,false);
          const sx=Math.min(tileSize, lv.width-tx*tileSize);
          const sy=Math.min(tileSize, lv.height-ty*tileSize);
          checks.push({
            srvIdx, tx, ty,
            errX: Math.abs(b.x*W0 - tx*tileSize*ds),
            errY: Math.abs(b.y*W0 - ty*tileSize*ds),
            errW: Math.abs(b.width*W0 - sx*ds),
            errH: Math.abs(b.height*W0 - sy*ds),
          });
        }
      }
      // At L3 (osdL=2, ds=8, lv.width=1918), point 1536.4 level-px = 12291.2 L0-px lies inside tx=3
      // (old OSD default scale*width mapped 12291.2/15351*1918 = 1535.699 -> tx=2!).
      const boundaryPt=src.getTileAtPoint(2, new Point((1536.4*8)/W0, (1024.4*8)/W0));
      const farCornerPt=src.getTileAtPoint(2, new Point(1.0, H0/W0));
      const negCornerPt=src.getTileAtPoint(2, new Point(-0.05, -0.05));
      return {checks, boundaryPt, farCornerPt, negCornerPt};
    """)
    for c in out["checks"]:
        assert c["errX"] == pytest.approx(0.0, abs=1e-9), c
        assert c["errY"] == pytest.approx(0.0, abs=1e-9), c
        assert c["errW"] == pytest.approx(0.0, abs=1e-9), c
        assert c["errH"] == pytest.approx(0.0, abs=1e-9), c
    assert out["boundaryPt"] == {"x": 3, "y": 2}
    assert out["farCornerPt"] == {"x": 3, "y": 3}
    assert out["negCornerPt"] == {"x": 0, "y": 0}


@pytest.mark.parametrize("flip", [False, True])
def test_point_conversions_mirror_x_only_when_the_viewport_is_flipped(flip):
    out = run(f"""
      const viewport=fakeViewport({{flip:{json.dumps(flip)}}});
      const element=geometry.imageToViewerElementPoint(viewport,{{x:200,y:100}},OSD);
      const image=geometry.viewerElementToImagePoint(viewport,{{x:200,y:100}},OSD);
      const coerced=geometry.flipAwareElementPoint(viewport,{{x:'200',y:'100'}},OSD);
      const absent=geometry.flipAwareElementPoint(undefined,{{x:200,y:100}},OSD);
      const back=geometry.viewerElementToImagePoint(viewport,element,OSD);
      return {{element,image,coerced,absent,back,points:[element,image,coerced].every(p=>p instanceof Point)}};
    """)
    assert out["element"] == ({"x": 600, "y": 100} if flip else {"x": 200, "y": 100})
    assert out["image"] == ({"x": 1000, "y": 100} if flip else {"x": 200, "y": 100})
    assert out["coerced"] == ({"x": 600, "y": 100} if flip else {"x": 200, "y": 100})
    assert out["absent"] == {"x": 200, "y": 100}
    assert out["back"] == {"x": 200, "y": 100}
    assert out["points"] is True


@pytest.mark.parametrize("flip", [False, True])
def test_rect_corners_project_clockwise_from_the_top_left(flip):
    out = run(f"""
      const viewport=fakeViewport({{flip:{json.dumps(flip)}}});
      const named=geometry.rectCornersToElementPoints(viewport,{{x:10,y:20,width:30,height:40}},OSD);
      const short=geometry.rectCornersToElementPoints(viewport,{{x:10,y:20,w:30,h:40}},OSD);
      return {{named,short}};
    """)
    mirror = (lambda x: 800 - x) if flip else (lambda x: x)
    expected = [{"x": mirror(105), "y": 60}, {"x": mirror(120), "y": 60},
                {"x": mirror(120), "y": 80}, {"x": mirror(105), "y": 80}]
    assert out["named"] == expected
    assert out["short"] == expected


@pytest.mark.parametrize("with_osd", [True, False])
def test_center_on_preserving_zoom_keeps_the_zoom_and_pans_immediately(with_osd):
    out = run(f"""
      const viewport=fakeViewport({{zoom:2.5}});
      const center=geometry.centerOnPreservingZoom(viewport,{{x:819,y:109.2}},{"OSD" if with_osd else "undefined"});
      return {{center,calls:viewport.calls,zoom:viewport.getZoom(true)}};
    """)
    assert out["center"] == pytest.approx({"x": .75, "y": .1})
    assert out["calls"][0] == ["toViewport", "object" if with_osd else "number"]
    assert out["calls"][1:4] == [["getZoom", True], ["zoomTo", 2.5, None, True], ["panTo", out["center"], True]]
    assert out["zoom"] == 2.5


def test_module_loads_before_both_viewers_and_the_callers_delegate_to_it():
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    translucent_page = (STATIC / "translucent.html").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    translucent = (STATIC / "translucent-v1.js").read_text(encoding="utf-8")
    assert index.index("viewer-geometry-v1.js") < index.index("app.js")
    assert translucent_page.index("viewer-geometry-v1.js") < translucent_page.index("translucent-v1.js")
    # The pane keeps its function names (tests slice app.js by them) as thin callers.
    for name in ("makeTileSource", "flipAwareViewerElementPoint", "viewerElementToImagePoint",
                 "imageToViewerElementPoint", "panToAstromapRoi", "resetTiledImage"):
        assert f"function {name}(" in app
    assert "window.Nd2ViewerGeometry.makeTileSource({" in app
    assert "window.Nd2ViewerGeometry.centerOnPreservingZoom(" in app
    reset_start = app.index("function resetTiledImage(")
    reset_end = app.index("\n}", reset_start) + 2
    assert "window.Nd2ViewerGeometry.resetTiledImage(" in app[reset_start:reset_end]
    for osd_call in ("imageToViewerElementCoordinates", "viewerElementToImageCoordinates", "getNumTiles",
                     "_setFullyLoaded", "tilesMatrix"):
        assert osd_call not in app and osd_call not in translucent
    assert 'require("./viewer-geometry-v1.js")' in translucent
    assert "root.Nd2ViewerGeometry" in translucent
    script = r"""
const fs=require('fs'),vm=require('vm');const context={};vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
const api=context.Nd2ViewerGeometry;
process.stdout.write(JSON.stringify({globals:Object.keys(context),exports:Object.keys(api).sort(),
  functions:Object.values(api).every(value=>typeof value==='function')}));
"""
    result = run_node(script, MODULE, check=True)
    out = json.loads(result.stdout)
    assert out["globals"] == ["Nd2ViewerGeometry"]
    assert out["exports"] == [
        "centerOnPreservingZoom",
        "createTileRefreshGate",
        "flipAwareElementPoint",
        "imageToViewerElementPoint",
        "isActiveTile",
        "makeTileSource",
        "normalizeQuery",
        "rectCornersToElementPoints",
        "resetTiledImage",
        "viewerElementToImagePoint",
    ]
    assert out["functions"] is True


def test_reset_tiled_image_clears_matrix_clip_fully_loaded_and_optional_image_loader():
    out = run("""
      const missing = [
        geometry.resetTiledImage(null),
        geometry.resetTiledImage(undefined),
        geometry.resetTiledImage({}),
      ];

      function makeItem({ drawArea = { x: 0, y: 0, width: 100, height: 100 }, clip = { x: 1, y: 2 } } = {}) {
        const events = [];
        const item = {
          tilesMatrix: { 0: { 0: { 0: { id: 'old' } } } },
          viewer: { imageLoader: { clear() { events.push('clearImageLoader'); } } },
          reset() { events.push('reset'); },
          getDrawArea() { events.push('getDrawArea'); return drawArea; },
          _setFullyLoaded(v) { events.push(['_setFullyLoaded', v]); },
          getClip() { events.push('getClip'); return clip; },
          setClip(c) { events.push(['setClip', c]); },
        };
        return { item, events };
      }

      const plain = makeItem();
      const plainOk = geometry.resetTiledImage(plain.item);

      const cleared = makeItem();
      const clearedOk = geometry.resetTiledImage(cleared.item, { clearImageLoader: true });

      const offscreenNull = makeItem({ drawArea: null });
      const offscreenNullOk = geometry.resetTiledImage(offscreenNull.item);

      const offscreenFalse = makeItem({ drawArea: false });
      const offscreenFalseOk = geometry.resetTiledImage(offscreenFalse.item);

      let minimalReset = 0;
      const minimalOk = geometry.resetTiledImage({ reset() { minimalReset++; } }, null);

      return {
        missing,
        plainOk,
        plainEvents: plain.events,
        plainMatrix: plain.item.tilesMatrix,
        clearedOk,
        clearedEvents: cleared.events,
        offscreenNullOk,
        offscreenNullEvents: offscreenNull.events,
        offscreenFalseOk,
        offscreenFalseEvents: offscreenFalse.events,
        minimalOk,
        minimalReset,
      };
    """)
    assert out["missing"] == [False, False, False]
    assert out["plainOk"] is True
    assert out["plainEvents"] == [
        "reset",
        "getDrawArea",
        ["_setFullyLoaded", False],
        "getClip",
        ["setClip", {"x": 1, "y": 2}],
    ]
    assert out["plainMatrix"] == {}
    assert out["clearedOk"] is True
    assert out["clearedEvents"] == [
        "clearImageLoader",
        "reset",
        "getDrawArea",
        ["_setFullyLoaded", False],
        "getClip",
        ["setClip", {"x": 1, "y": 2}],
    ]
    assert out["offscreenNullOk"] is True
    assert out["offscreenNullEvents"] == ["reset", "getDrawArea", "getClip", ["setClip", {"x": 1, "y": 2}]]
    assert out["offscreenFalseOk"] is True
    assert out["offscreenFalseEvents"] == ["reset", "getDrawArea", "getClip", ["setClip", {"x": 1, "y": 2}]]
    assert out["minimalOk"] is True
    assert out["minimalReset"] == 1


def test_normalize_query_strips_leading_question_mark_and_handles_non_strings():
    out = run("""
      const fs = require('fs'), vm = require('vm');
      const vmCtx = {};
      vm.createContext(vmCtx);
      vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), vmCtx);
      const nullProto = Object.create(null);
      return {
        empty: [
          geometry.normalizeQuery(),
          geometry.normalizeQuery(null),
          geometry.normalizeQuery(''),
          geometry.normalizeQuery('?'),
          geometry.normalizeQuery(0),
          geometry.normalizeQuery(false),
          geometry.normalizeQuery(nullProto),
        ],
        stripped: geometry.normalizeQuery('?c=0,1&win=0:255&g=g1'),
        encoded: geometry.normalizeQuery('c=0%2C1&win=0%3A255&g=g1'),
        paramsObj: geometry.normalizeQuery(new URLSearchParams('c=0&win=0:128')),
        numeric: geometry.normalizeQuery(42),
        noUrlSearchParams: vmCtx.Nd2ViewerGeometry.normalizeQuery('?c=0&g=1'),
      };
    """)
    assert out["empty"] == ["", "", "", "", "", "", ""]
    assert out["stripped"] == "c=0%2C1&win=0%3A255&g=g1"
    assert out["encoded"] == "c=0%2C1&win=0%3A255&g=g1"
    assert out["paramsObj"] == "c=0&win=0%3A128"
    assert out["numeric"] == "42="
    assert out["noUrlSearchParams"] == "c=0&g=1"


def test_is_active_tile_uses_tiles_matrix_identity_with_url_fallback():
    out = run("""
      const tileA = { level: 1, x: 2, y: 3, getUrl: () => 'api/tile/1/2/3.jpg?c=0&win=0:128' };
      const tileB = { level: 1, x: 2, y: 3, getUrl: () => 'api/tile/1/2/3.jpg?c=0&win=0:128' };
      const itemWithMatrix = { tilesMatrix: { 1: { 2: { 3: tileB } } } };
      const clearedItem = { tilesMatrix: {} };

      const mockTileMatch = { getUrl: () => 'api/tile/0/0/0.jpg?c=0,1&win=0:128' };
      const mockTileMiss = { getUrl: () => 'api/tile/0/0/0.jpg?c=0,1&win=0:255' };
      const mockTileBare = { getUrl: () => 'api/tile/0/0/0.jpg' };

      return {
        matrixActive: geometry.isActiveTile(itemWithMatrix, tileB, 'different'),
        matrixStaleSameUrl: geometry.isActiveTile(itemWithMatrix, tileA, 'c=0&win=0:128'),
        matrixCleared: geometry.isActiveTile(clearedItem, tileB, 'c=0&win=0:128'),
        urlFallbackMatch: geometry.isActiveTile({}, mockTileMatch, '?c=0%2C1&win=0%3A128'),
        urlFallbackMiss: geometry.isActiveTile(null, mockTileMiss, 'c=0,1&win=0:128'),
        urlFallbackBareEmpty: geometry.isActiveTile({}, mockTileBare, ''),
        urlFallbackBareMismatch: geometry.isActiveTile({}, mockTileBare, 'c=0'),
        minimalFallback: [
          geometry.isActiveTile({}, {}, 'c=0'),
          geometry.isActiveTile(null, null, 'c=0'),
        ],
      };
    """)
    assert out["matrixActive"] is True
    assert out["matrixStaleSameUrl"] is False
    assert out["matrixCleared"] is False
    assert out["urlFallbackMatch"] is True
    assert out["urlFallbackMiss"] is False
    assert out["urlFallbackBareEmpty"] is True
    assert out["urlFallbackBareMismatch"] is False
    assert out["minimalFallback"] == [True, True]


def test_tile_refresh_gate_coalesces_requests_and_preserves_a_b_a_revisits():
    out = run("""
      const log = [];
      let fullyLoaded = true;
      let loaderClears = 0;
      let redraws = 0;
      const item = {
        tilesMatrix: {},
        viewer: { imageLoader: { clear() { loaderClears++; } } },
        reset() { log.push(['reset', gate.getActiveQuery()]); },
        getDrawArea() { return { x: 0, y: 0, width: 100, height: 100 }; },
        _setFullyLoaded(v) { fullyLoaded = v; },
        getFullyLoaded() { return fullyLoaded; },
        getClip() { return null; },
        setClip() {},
      };
      const viewer = { forceRedraw() { redraws++; } };
      const gate = geometry.createTileRefreshGate({
        getItem: () => item,
        getViewer: () => viewer,
        onBeforeReset: () => log.push(['beforeReset', gate.getActiveQuery()]),
        onPaintComplete: (q) => log.push(['complete', q]),
      });

      gate.init('?c=0&win=0:255');
      const initQuery = gate.getActiveQuery();
      const dupIgnored = gate.request('c=0&win=0%3A255');
      const forceAccepted = gate.request('c=0&win=0:255', { force: true });
      const tileInit = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileInit } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileInit] });

      // A -> B -> C -> A while B is in flight
      const reqB = gate.request('?c=0&win=0:128');
      const duringB = gate.getActiveQuery();
      const reqC = gate.request('?c=0&win=0:96');
      const reqBackA = gate.request('?c=0&win=0:255');
      const tileB = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileB } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileB] });
      const activeAfterB = gate.getActiveQuery();
      const renderingAfterB = gate.isRendering();

      const tileA = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileA } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileA] });
      const settledRendering = gate.isRendering();
      const dupAfterA = gate.request('c=0&win=0:255');

      // A -> B -> B: pending matches newly painted query so no redundant reset
      const reqB2 = gate.request('c=0&win=0:128');
      const reqB2Same = gate.request('?c=0&win=0%3A128');
      const tileB2 = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileB2 } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileB2] });

      return {
        initQuery, dupIgnored, forceAccepted, reqB, duringB, reqC, reqBackA,
        activeAfterB, renderingAfterB, settledRendering, dupAfterA,
        reqB2, reqB2Same, finalRendering: gate.isRendering(),
        loaderClears, redraws, log,
      };
    """)
    assert out["initQuery"] == "c=0&win=0%3A255"
    assert out["dupIgnored"] is False
    assert out["forceAccepted"] is True
    assert out["reqB"] is True
    assert out["duringB"] == "c=0&win=0%3A128"
    assert out["reqC"] is True
    assert out["reqBackA"] is True
    assert out["activeAfterB"] == "c=0&win=0%3A255"
    assert out["renderingAfterB"] is True
    assert out["settledRendering"] is False
    assert out["dupAfterA"] is False
    assert out["reqB2"] is True
    assert out["reqB2Same"] is True
    assert out["finalRendering"] is False
    assert out["loaderClears"] == 4
    assert out["redraws"] == 4
    assert out["log"] == [
        ["beforeReset", "c=0&win=0%3A255"],
        ["reset", "c=0&win=0%3A255"],
        ["complete", "c=0&win=0%3A255"],
        ["beforeReset", "c=0&win=0%3A128"],
        ["reset", "c=0&win=0%3A128"],
        ["complete", "c=0&win=0%3A128"],
        ["beforeReset", "c=0&win=0%3A255"],
        ["reset", "c=0&win=0%3A255"],
        ["complete", "c=0&win=0%3A255"],
        ["beforeReset", "c=0&win=0%3A128"],
        ["reset", "c=0&win=0%3A128"],
        ["complete", "c=0&win=0%3A128"],
    ]


def test_tile_refresh_gate_waits_for_full_visible_coverage_and_active_tiles():
    out = run("""
      const completed = [];
      let fullyLoaded = false;
      const otherItem = {};
      const item = {
        tilesMatrix: {},
        reset() {},
        getDrawArea() { return { x: 0, y: 0, width: 200, height: 200 }; },
        _setFullyLoaded(v) { fullyLoaded = v; },
        getFullyLoaded() { return fullyLoaded; },
      };
      const gate = geometry.createTileRefreshGate({
        getItem: () => item,
        getViewer: () => ({ forceRedraw() {} }),
        onPaintComplete: (q) => completed.push(q),
      });

      const staleTile = { level: 1, x: 0, y: 0 };
      item.tilesMatrix = { 1: { 0: { 0: staleTile } } };
      gate.init('c=0&win=0:255');
      gate.request('c=0&win=0:128');
      gate.request('c=0&win=0:80');

      // Blank draw, wrong tiledImage, and stale tile must not complete.
      gate.onTiledImageDrawn({ tiledImage: otherItem, tiles: [staleTile] });
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [] });
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [staleTile] });
      const stillRenderingAfterStale = gate.isRendering();

      // First of two visible tiles draws while getFullyLoaded() is still false.
      const tile1 = { level: 1, x: 0, y: 0 };
      const tile2 = { level: 1, x: 1, y: 0 };
      item.tilesMatrix = { 1: { 0: { 0: tile1 }, 1: { 0: tile2 } } };
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tile1] });
      gate.onFullyLoadedChange({ fullyLoaded: false });
      const stillRenderingPartial = gate.isRendering();

      // Second tile finishes -> getFullyLoaded() becomes true -> completes via onTiledImageDrawn
      // and advances to queued win=0:80.
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tile1, tile2] });
      const queryAfterFirst = gate.getActiveQuery();
      const renderingSecond = gate.isRendering();

      // Second render: fully-loaded-change before draw must NOT complete prematurely;
      // mixed frames with stale tiles must NOT complete; active draw completes cleanly.
      fullyLoaded = false;
      gate.onFullyLoadedChange({ fullyLoaded: true });
      const blockedByGetFullyLoaded = gate.isRendering();
      fullyLoaded = true;
      gate.onFullyLoadedChange({ fullyLoaded: true });
      const blockedBeforeDraw = gate.isRendering();
      const tile3 = { level: 1, x: 0, y: 0 };
      item.tilesMatrix = { 1: { 0: { 0: tile3 } } };
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tile3, staleTile] });
      const blockedByMixedFrame = gate.isRendering();
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tile3] });

      return {
        stillRenderingAfterStale,
        stillRenderingPartial,
        queryAfterFirst,
        renderingSecond,
        blockedByGetFullyLoaded,
        blockedBeforeDraw,
        blockedByMixedFrame,
        finalRendering: gate.isRendering(),
        completed,
      };
    """)
    assert out["stillRenderingAfterStale"] is True
    assert out["stillRenderingPartial"] is True
    assert out["queryAfterFirst"] == "c=0&win=0%3A80"
    assert out["renderingSecond"] is True
    assert out["blockedByGetFullyLoaded"] is True
    assert out["blockedBeforeDraw"] is True
    assert out["blockedByMixedFrame"] is True
    assert out["finalRendering"] is False
    assert out["completed"] == ["c=0&win=0%3A128", "c=0&win=0%3A80"]


def test_tile_refresh_gate_progress_watchdog_resets_on_tile_loaded_and_recovers_on_stall():
    out = run("""
      // Start timer IDs at 0 to prove falsy timer ID 0 is still cleared properly.
      let nextTimerId = 0;
      const activeTimers = new Map();
      const timerLog = [];
      const setTimer = (fn, ms) => {
        const id = nextTimerId++;
        activeTimers.set(id, { fn, ms });
        timerLog.push(['set', id, ms]);
        return id;
      };
      const clearTimer = (id) => {
        activeTimers.delete(id);
        timerLog.push(['clear', id]);
      };

      const completed = [];
      let fullyLoaded = false;
      const item = {
        tilesMatrix: {},
        reset() {},
        getDrawArea() { return { x: 0, y: 0, width: 100, height: 100 }; },
        _setFullyLoaded(v) { fullyLoaded = v; },
        getFullyLoaded() { return fullyLoaded; },
      };
      const gate = geometry.createTileRefreshGate({
        getItem: () => item,
        getViewer: () => ({ forceRedraw() {} }),
        onPaintComplete: (q) => completed.push(q),
        setTimer,
        clearTimer,
        stallTimeoutMs: 2000,
      });

      const staleTile = { level: 0, x: 0, y: 0 };
      gate.init('c=0&win=0:255');
      gate.request('c=0&win=0:128');
      const idAfterStart = [...activeTimers.keys()];

      // Stale tile progress must NOT reset the watchdog.
      gate.onTileLoaded({ tiledImage: item, tile: staleTile });
      const idsAfterStaleLoad = [...activeTimers.keys()];

      // Active tile progress clears timer 0 and arms timer 1.
      const activeTileB = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: activeTileB } } };
      gate.onTileLoaded({ tiledImage: item, tile: activeTileB });
      const idsAfterActiveLoad = [...activeTimers.keys()];

      // Queue return to original A (A -> B -> A) and expire B's watchdog.
      gate.request('c=0&win=0:255');
      const timer1 = activeTimers.get(1);
      activeTimers.delete(1);
      timer1.fn();
      const afterTimeoutActive = gate.getActiveQuery();
      const afterTimeoutRendering = gate.isRendering();
      const idsAfterTimeout = [...activeTimers.keys()];

      // Now expire A's watchdog with NO pending query, then verify late draw recovery.
      const timer2 = activeTimers.get(2);
      activeTimers.delete(2);
      timer2.fn();
      const afterSecondTimeoutRendering = gate.isRendering();
      // Late draw for A when fully loaded records paintedQuery = A so identical request becomes no-op.
      const activeTileA = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: activeTileA } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [activeTileA] });
      const dupAfterLateDraw = gate.request('c=0&win=0:255');

      // Also verify that after a timeout WITHOUT late draw, requesting prior A still resets!
      gate.request('c=0&win=0:64');
      const timer3 = activeTimers.get(3);
      activeTimers.delete(3);
      timer3.fn();
      const reqAfterUnpaintedTimeout = gate.request('c=0&win=0:255');

      return {
        idAfterStart,
        idsAfterStaleLoad,
        idsAfterActiveLoad,
        afterTimeoutActive,
        afterTimeoutRendering,
        idsAfterTimeout,
        afterSecondTimeoutRendering,
        dupAfterLateDraw,
        reqAfterUnpaintedTimeout,
        completed,
        timerLog,
      };
    """)
    assert out["idAfterStart"] == [0]
    assert out["idsAfterStaleLoad"] == [0]
    assert out["idsAfterActiveLoad"] == [1]
    assert out["afterTimeoutActive"] == "c=0&win=0%3A255"
    assert out["afterTimeoutRendering"] is True
    assert out["idsAfterTimeout"] == [2]
    assert out["afterSecondTimeoutRendering"] is False
    assert out["dupAfterLateDraw"] is False
    assert out["reqAfterUnpaintedTimeout"] is True
    assert out["completed"] == [None, None, "c=0&win=0%3A255", None]
    assert out["timerLog"][:4] == [
        ["set", 0, 2000],
        ["clear", 0],
        ["set", 1, 2000],
        ["set", 2, 2000],
    ]


def test_tile_refresh_gate_handles_offscreen_missing_item_errors_reset_state_and_dispose():
    out = run("""
      let nextId = 1;
      const timers = new Map();
      const cleared = [];
      const setTimer = (fn, ms) => { const id = nextId++; timers.set(id, { fn, ms }); return id; };
      const clearTimer = (id) => { timers.delete(id); cleared.push(id); };

      const completed = [];
      const errors = [];
      let drawArea = null;
      let currentItem = null;
      let redraws = 0;

      const makeItem = () => ({
        tilesMatrix: {},
        viewer: { imageLoader: { clear() {} } },
        reset() {},
        getDrawArea() { return drawArea; },
        _setFullyLoaded() {},
        getFullyLoaded() { return false; },
      });

      const gate = geometry.createTileRefreshGate({
        getItem: () => currentItem,
        getViewer: () => ({ forceRedraw() { redraws++; } }),
        onPaintComplete: (q) => completed.push(q),
        onActiveTileError: (ev) => errors.push(ev.message),
        setTimer,
        clearTimer,
      });

      // Missing item completes immediately without arming watchdog.
      gate.init('c=0');
      gate.request('c=1');
      const missingState = { rendering: gate.isRendering(), timers: timers.size, redraws, painted: gate.isPainted('c=1') };

      // Offscreen item (null and false drawArea) completes immediately without arming watchdog.
      currentItem = makeItem();
      drawArea = null;
      gate.request('c=2');
      const offscreenNull = { rendering: gate.isRendering(), timers: timers.size, painted: gate.isPainted('c=2') };
      drawArea = false;
      gate.request('c=3');
      gate.onTiledImageDrawn({ tiledImage: currentItem, tiles: [] });
      const offscreenFalse = { rendering: gate.isRendering(), timers: timers.size, painted: gate.isPainted('c=3') };

      // Onscreen item: test stale vs active tile-load-failed.
      drawArea = { x: 0, y: 0, width: 100, height: 100 };
      const staleTile = { level: 0, x: 0, y: 0 };
      gate.request('c=4');
      gate.request('c=5'); // queued pending
      const activeTile = { level: 0, x: 0, y: 0 };
      currentItem.tilesMatrix = { 0: { 0: { 0: activeTile } } };

      const staleFailed = gate.onTileLoadFailed({ tiledImage: currentItem, tile: staleTile, message: 'stale' });
      const wrongItemFailed = gate.onTileLoadFailed({ tiledImage: {}, tile: activeTile, message: 'wrong-item' });
      const activeFailed = gate.onTileLoadFailed({ tiledImage: currentItem, tile: activeTile, message: 'active-404' });
      const advancedAfterError = gate.getActiveQuery();
      const renderingAfterError = gate.isRendering();

      // resetState clears pending/rendering/watchdog and records normalized query.
      gate.resetState('?c=9&g=g2');
      const afterResetState = {
        active: gate.getActiveQuery(),
        rendering: gate.isRendering(),
        timers: timers.size,
        dupNoop: gate.request('c=9&g=g2'),
      };

      // dispose clears watchdog and ignores all further requests and events.
      gate.request('c=10');
      const timersBeforeDispose = timers.size;
      gate.dispose();
      const afterDispose = {
        rendering: gate.isRendering(),
        timers: timers.size,
        reqIgnored: gate.request('c=11'),
        failIgnored: gate.onTileLoadFailed({ tiledImage: currentItem, tile: activeTile, message: 'after-dispose' }),
      };

      return {
        missingState,
        offscreenNull,
        offscreenFalse,
        staleFailed,
        wrongItemFailed,
        activeFailed,
        advancedAfterError,
        renderingAfterError,
        afterResetState,
        timersBeforeDispose,
        afterDispose,
        completed,
        errors,
        clearedCount: cleared.length,
      };
    """)
    assert out["missingState"] == {"rendering": False, "timers": 0, "redraws": 1, "painted": False}
    assert out["offscreenNull"] == {"rendering": False, "timers": 0, "painted": False}
    assert out["offscreenFalse"] == {"rendering": False, "timers": 0, "painted": False}
    assert out["staleFailed"] is False
    assert out["wrongItemFailed"] is False
    assert out["activeFailed"] is True
    assert out["advancedAfterError"] == "c=5"
    assert out["renderingAfterError"] is True
    assert out["afterResetState"] == {
        "active": "c=9&g=g2",
        "rendering": False,
        "timers": 0,
        "dupNoop": False,
    }
    assert out["timersBeforeDispose"] == 1
    assert out["afterDispose"] == {
        "rendering": False,
        "timers": 0,
        "reqIgnored": False,
        "failIgnored": False,
    }
    assert out["completed"] == ["c=1", "c=2", "c=3"]
    assert out["errors"] == ["active-404"]
    assert out["clearedCount"] >= 3


def test_tile_refresh_gate_works_in_timer_free_vm_sandbox():
    script = r"""
const fs = require('fs'), vm = require('vm');
const sandbox = { URLSearchParams };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
const out = vm.runInContext(`(() => {
  const g = Nd2ViewerGeometry;
  const completed = [];
  let loaded = false;
  const item = {
    tilesMatrix: {},
    reset() {},
    getDrawArea() { return { x: 0, y: 0, width: 64, height: 64 }; },
    _setFullyLoaded(v) { loaded = v; },
    getFullyLoaded() { return loaded; },
  };
  const gate = g.createTileRefreshGate({
    getItem: () => item,
    getViewer: () => ({ forceRedraw() {} }),
    onPaintComplete: (q) => completed.push(q),
  });
  gate.init('?c=0');
  const started = gate.request('?c=1');
  const tile = { level: 0, x: 0, y: 0 };
  item.tilesMatrix = { 0: { 0: { 0: tile } } };
  gate.onTileLoaded({ tiledImage: item, tile });
  loaded = true;
  gate.onTiledImageDrawn({ tiledImage: item, tiles: [tile] });
  gate.dispose();
  return {
    hasSetTimeout: typeof setTimeout,
    started,
    active: gate.getActiveQuery(),
    rendering: gate.isRendering(),
    completed,
  };
})()`, sandbox);
process.stdout.write(JSON.stringify(out));
"""
    result = run_node(script, MODULE, check=True)
    out = json.loads(result.stdout)
    assert out == {
        "hasSetTimeout": "undefined",
        "started": True,
        "active": "c=1",
        "rendering": False,
        "completed": ["c=1"],
    }


def test_tile_refresh_gate_paint_complete_ordering_reverse_order_offscreen_and_redraw():
    out = run("""
      const events = [];
      let fullyLoaded = false;
      let needsDraw = true;
      let drawArea = { x: 0, y: 0, width: 256, height: 256 };
      let redraws = 0;
      const otherItem = {};
      const item = {
        tilesMatrix: {},
        reset() { needsDraw = true; },
        getDrawArea() { return drawArea; },
        _setFullyLoaded(v) { fullyLoaded = v; },
        getFullyLoaded() { return fullyLoaded; },
        needsDraw() { return needsDraw; },
      };
      const viewer = { forceRedraw() { redraws += 1; } };
      const gate = geometry.createTileRefreshGate({
        getItem: () => item,
        getViewer: () => viewer,
        onBeforeReset: (_item, meta) => events.push(['before', gate.getActiveQuery(), meta]),
        onPaintComplete: (q, meta) => events.push(['complete', q, meta]),
      });

      gate.init('c=0&win=0:255');

      // 1) Normal OSD 5.0.1 order: tile-loaded -> fully-loaded-change BEFORE tiled-image-drawn.
      gate.request('c=0&win=0:128');
      gate.request('c=0&win=0:64');
      const tileB = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileB } } };
      gate.onTileLoaded({ tiledImage: item, tile: tileB });
      fullyLoaded = true;
      // Wrong eventSource and false fullyLoaded must be ignored.
      gate.onFullyLoadedChange({ eventSource: otherItem, fullyLoaded: true });
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: false });
      // Real TiledImage fully-loaded-change fires BEFORE draw: must NOT advance gate!
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: true });
      // A subsequent fullyLoaded: false clears fullyLoadedReady until fullyLoaded becomes true again.
      fullyLoaded = false;
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: false });
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileB] });
      const stillRenderingAfterResetReady = gate.isRendering();
      gate.onTileLoaded({ tiledImage: item, tile: tileB });
      fullyLoaded = true;
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: true });
      const beforeDrawState = {
        active: gate.getActiveQuery(),
        rendering: gate.isRendering(),
        completes: events.filter(e => e[0] === 'complete').length,
      };
      // Now tiled-image-drawn paints active tiles -> completes B with hasPending: true and starts C.
      needsDraw = false;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileB] });
      const afterBDraw = {
        active: gate.getActiveQuery(),
        rendering: gate.isRendering(),
      };

      // 2) Partial draw then 2nd tile loads -> dirtySinceDraw blocks premature completion.
      const tileC1 = { level: 0, x: 0, y: 0 };
      const tileC2 = { level: 0, x: 1, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileC1 }, 1: { 0: tileC2 } } };
      gate.onTileLoaded({ tiledImage: item, tile: tileC1 });
      fullyLoaded = false;
      needsDraw = false;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileC1] });
      // Second tile arrives -> dirtySinceDraw becomes true; even with needsDraw=false, must wait for draw.
      gate.onTileLoaded({ tiledImage: item, tile: tileC2 });
      fullyLoaded = true;
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: true });
      const blockedByDirtySinceDraw = gate.isRendering();
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileC1, tileC2] });
      const afterCDraw = gate.isRendering();

      // 3) Reverse order: tiled-image-drawn first, then fully-loaded-change with !dirtySinceDraw & !needsDraw().
      gate.request('c=0&win=0:32');
      const tileD = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileD } } };
      gate.onTileLoaded({ tiledImage: item, tile: tileD });
      fullyLoaded = false;
      needsDraw = false;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileD] });
      const stillWaitingReverse = gate.isRendering();
      fullyLoaded = true;
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: true });
      const doneAfterReverse = gate.isRendering();

      // 4) fully-loaded-change with !drawnActive and needsDraw() === false requests a redraw tick.
      gate.request('c=0&win=0:16');
      const redrawsBefore = redraws;
      needsDraw = false;
      fullyLoaded = true;
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: true });
      const redrawTriggered = redraws - redrawsBefore;
      const waitingForRedrawTick = gate.isRendering();
      const tileE = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileE } } };
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileE] });

      // 5) fully-loaded-change completes immediately if item moved offscreen mid-render.
      gate.request('c=0&win=0:8');
      drawArea = null;
      fullyLoaded = true;
      gate.onFullyLoadedChange({ eventSource: item, fullyLoaded: true });
      const doneOffscreen = gate.isRendering();
      drawArea = { x: 0, y: 0, width: 256, height: 256 };

      // 6) Pending identical to active query (A -> B -> B) reports hasPending: false.
      gate.request('c=0&win=0:4');
      gate.request('?c=0&win=0%3A4');
      const tileF = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileF } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileF] });

      return {
        stillRenderingAfterResetReady,
        beforeDrawState,
        afterBDraw,
        blockedByDirtySinceDraw,
        afterCDraw,
        stillWaitingReverse,
        doneAfterReverse,
        redrawTriggered,
        waitingForRedrawTick,
        doneOffscreen,
        events,
      };
    """)
    assert out["stillRenderingAfterResetReady"] is True
    assert out["beforeDrawState"] == {
        "active": "c=0&win=0%3A128",
        "rendering": True,
        "completes": 0,
    }
    assert out["afterBDraw"] == {"active": "c=0&win=0%3A64", "rendering": True}
    assert out["blockedByDirtySinceDraw"] is True
    assert out["afterCDraw"] is False
    assert out["stillWaitingReverse"] is True
    assert out["doneAfterReverse"] is False
    assert out["redrawTriggered"] == 1
    assert out["waitingForRedrawTick"] is True
    assert out["doneOffscreen"] is False
    completes = [e for e in out["events"] if e[0] == "complete"]
    assert completes == [
        ["complete", "c=0&win=0%3A128", {"timedOut": False, "hasPending": True}],
        ["complete", "c=0&win=0%3A64", {"timedOut": False, "hasPending": False}],
        ["complete", "c=0&win=0%3A32", {"timedOut": False, "hasPending": False}],
        ["complete", "c=0&win=0%3A16", {"timedOut": False, "hasPending": False}],
        ["complete", "c=0&win=0%3A8", {"timedOut": False, "hasPending": False}],
        ["complete", "c=0&win=0%3A4", {"timedOut": False, "hasPending": False}],
    ]
    befores = [e for e in out["events"] if e[0] == "before"]
    assert all(entry[2] == {"hadPainted": True} for entry in befores)


def test_tile_refresh_gate_watchdog_metadata_had_painted_and_reset_state_unpainted():
    out = run("""
      let nextId = 1;
      const timers = new Map();
      const setTimer = (fn, ms) => { const id = nextId++; timers.set(id, { fn, ms }); return id; };
      const clearTimer = (id) => { timers.delete(id); };

      const beforeLog = [];
      const completeLog = [];
      let fullyLoaded = false;
      const item = {
        tilesMatrix: {},
        reset() {},
        getDrawArea() { return { x: 0, y: 0, width: 100, height: 100 }; },
        _setFullyLoaded(v) { fullyLoaded = v; },
        getFullyLoaded() { return fullyLoaded; },
      };
      const gate = geometry.createTileRefreshGate({
        getItem: () => item,
        getViewer: () => ({ forceRedraw() {} }),
        onBeforeReset: (_item, meta) => beforeLog.push([gate.getActiveQuery(), meta]),
        onPaintComplete: (q, meta) => completeLog.push([q, meta]),
        setTimer,
        clearTimer,
        stallTimeoutMs: 2000,
      });

      gate.init('c=0&win=0:255');
      gate.request('c=0&win=0:128');
      gate.request('c=0&win=0:64');
      // Expire B's watchdog with C pending -> timedOut: true, hasPending: true, then C starts with hadPainted: false.
      const t1 = [...timers.keys()][0];
      const cb1 = timers.get(t1).fn;
      timers.delete(t1);
      cb1();

      // Expire C's watchdog with NO pending -> timedOut: true, hasPending: false.
      const t2 = [...timers.keys()][0];
      const cb2 = timers.get(t2).fn;
      timers.delete(t2);
      cb2();

      // Late draw recovers paintedQuery = C and fires timedOut: false, hasPending: false.
      const tileC = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileC } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileC] });
      const dupAfterLateDraw = gate.request('c=0&win=0:64');

      // resetState(q, { painted: false }) updates activeQuery, clears timers/rendering, and clears paintedQuery.
      gate.request('c=0&win=0:32');
      const timersBeforeReset = timers.size;
      gate.resetState('?c=1&g=g2', { painted: false });
      const afterUnpaintedReset = {
        active: gate.getActiveQuery(),
        rendering: gate.isRendering(),
        timers: timers.size,
      };
      // Requesting the same query still resets because paintedQuery is null, with hadPainted: false.
      const reqSameAfterUnpainted = gate.request('c=1&g=g2');

      // Default resetState(q) marks paintedQuery = activeQuery so identical request is a no-op.
      gate.resetState('?c=2&g=g2');
      const reqSameAfterPainted = gate.request('c=2&g=g2');

      return {
        beforeLog,
        completeLog,
        dupAfterLateDraw,
        timersBeforeReset,
        afterUnpaintedReset,
        reqSameAfterUnpainted,
        reqSameAfterPainted,
      };
    """)
    assert out["beforeLog"] == [
        ["c=0&win=0%3A128", {"hadPainted": True}],
        ["c=0&win=0%3A64", {"hadPainted": False}],
        ["c=0&win=0%3A32", {"hadPainted": True}],
        ["c=1&g=g2", {"hadPainted": False}],
    ]
    assert out["completeLog"] == [
        [None, {"timedOut": True, "hasPending": True}],
        [None, {"timedOut": True, "hasPending": False}],
        ["c=0&win=0%3A64", {"timedOut": False, "hasPending": False}],
    ]
    assert out["dupAfterLateDraw"] is False
    assert out["timersBeforeReset"] == 1
    assert out["afterUnpaintedReset"] == {"active": "c=1&g=g2", "rendering": False, "timers": 0}
    assert out["reqSameAfterUnpainted"] is True
    assert out["reqSameAfterPainted"] is False


def test_tile_refresh_gate_active_failure_blocks_late_draw_promotion_and_allows_retry():
    out = run("""
      const completed = [];
      const errors = [];
      let fullyLoaded = false;
      const item = {
        tilesMatrix: {},
        reset() {},
        getDrawArea() { return { x: 0, y: 0, width: 256, height: 256 }; },
        _setFullyLoaded(v) { fullyLoaded = v; },
        getFullyLoaded() { return fullyLoaded; },
      };
      const gate = geometry.createTileRefreshGate({
        getItem: () => item,
        getViewer: () => ({ forceRedraw() {} }),
        onPaintComplete: (q, meta) => completed.push([q, meta]),
        onActiveTileError: (ev) => errors.push(ev.message),
      });

      gate.init('c=0&win=0:255');
      gate.request('c=0&win=0:128');
      const tileFail = { level: 0, x: 0, y: 0 };
      const tileSibling = { level: 0, x: 1, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileFail }, 1: { 0: tileSibling } } };

      // Partial tile failure drops rendering and marks activeFailed=true.
      const handled = gate.onTileLoadFailed({ tiledImage: item, tile: tileFail, message: 'tile-500' });
      const renderingAfterFail = gate.isRendering();

      // Sibling tile finishing later with getFullyLoaded() === true MUST NOT promote the failed pass.
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileSibling] });
      const completesAfterSiblingDraw = completed.length;

      // Retrying the exact same query MUST trigger a fresh reset (not be deduplicated as painted).
      const retryAccepted = gate.request('c=0&win=0:128');
      const renderingOnRetry = gate.isRendering();

      // Fresh reset clears activeFailed so painting now succeeds normally.
      const tileRetry = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileRetry } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileRetry] });
      const dupAfterCleanRetry = gate.request('c=0&win=0:128');

      // resetState({ painted: false }) also clears activeFailed so a late draw can recover.
      gate.request('c=0&win=0:64');
      const tileFail2 = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileFail2 } } };
      gate.onTileLoadFailed({ tiledImage: item, tile: tileFail2, message: 'tile-503' });
      gate.resetState('c=0&win=0:64', { painted: false });
      const tileAfterReset = { level: 0, x: 0, y: 0 };
      item.tilesMatrix = { 0: { 0: { 0: tileAfterReset } } };
      fullyLoaded = true;
      gate.onTiledImageDrawn({ tiledImage: item, tiles: [tileAfterReset] });

      return {
        handled,
        renderingAfterFail,
        completesAfterSiblingDraw,
        retryAccepted,
        renderingOnRetry,
        dupAfterCleanRetry,
        errors,
        completed,
      };
    """)
    assert out["handled"] is True
    assert out["renderingAfterFail"] is False
    assert out["completesAfterSiblingDraw"] == 0
    assert out["retryAccepted"] is True
    assert out["renderingOnRetry"] is True
    assert out["dupAfterCleanRetry"] is False
    assert out["errors"] == ["tile-500", "tile-503"]
    assert out["completed"] == [
        ["c=0&win=0%3A128", {"timedOut": False, "hasPending": False}],
        ["c=0&win=0%3A64", {"timedOut": False, "hasPending": False}],
    ]


def test_tile_refresh_gate_pending_force_drains_across_all_sites_and_clears_on_reset_or_dispose():
    out = run("""
      let nextId = 1;
      const timers = new Map();
      const setTimer = (fn, ms) => { const id = nextId++; timers.set(id, { fn, ms }); return id; };
      const clearTimer = (id) => { timers.delete(id); };

      let resets = 0;
      let fullyLoaded = false;
      let drawArea = { x: 0, y: 0, width: 100, height: 100 };
      const makeItem = () => ({
        tilesMatrix: {},
        reset() { resets += 1; },
        getDrawArea() { return drawArea; },
        _setFullyLoaded(v) { fullyLoaded = v; },
        getFullyLoaded() { return fullyLoaded; },
      });
      let currentItem = makeItem();
      let onBeforeHook = null;
      const completes = [];

      const gate = geometry.createTileRefreshGate({
        getItem: () => currentItem,
        getViewer: () => ({ forceRedraw() {} }),
        onBeforeReset: (it, meta) => { if (onBeforeHook) onBeforeHook(it, meta); },
        onPaintComplete: (q, meta) => completes.push([q, meta]),
        setTimer,
        clearTimer,
        stallTimeoutMs: 2000,
      });

      const paintActive = () => {
        const tile = { level: 0, x: 0, y: 0 };
        currentItem.tilesMatrix = { 0: { 0: { 0: tile } } };
        fullyLoaded = true;
        gate.onTiledImageDrawn({ tiledImage: currentItem, tiles: [tile] });
      };

      // 1) completePaint drain site: forced same-query request while rendering survives a later non-force request.
      gate.init('c=0&win=0:255');
      gate.request('c=0&win=0:128');
      gate.request('c=0&win=0:128', { force: true });
      gate.request('c=0&win=0:128'); // non-force must NOT clear pendingForce
      paintActive();
      const afterFirstPaint = { rendering: gate.isRendering(), resets, completes: completes.slice() };
      paintActive();
      const afterForcedDrain = { rendering: gate.isRendering(), resets, completes: completes.slice() };

      // 2) !item drain site: forced pending query drains cleanly when item disappears before completePaint.
      completes.length = 0;
      resets = 0;
      gate.request('c=0&win=0:96');
      gate.request('c=0&win=0:96', { force: true });
      const savedItem = currentItem;
      let queuedOnce = false;
      onBeforeHook = () => {
        if (!queuedOnce && currentItem === null) {
          queuedOnce = true;
        }
      };
      // Paint completes on savedItem, draining into next beginReset with currentItem === null.
      const tileForNull = { level: 0, x: 0, y: 0 };
      savedItem.tilesMatrix = { 0: { 0: { 0: tileForNull } } };
      fullyLoaded = true;
      currentItem = null;
      // Trigger complete via savedItem? getItem() must match during onTiledImageDrawn, so swap inside onPaintComplete.
      currentItem = savedItem;
      onBeforeHook = null;

      // Test !item and offscreen drain sites directly via onBeforeReset / onPaintComplete queueing.
      let nullForced = 0;
      let offscreenForced = 0;
      let mode = 'null';
      let hookItem = null;
      const drainEvents = [];
      const gate2 = geometry.createTileRefreshGate({
        getItem: () => hookItem,
        getViewer: () => ({ forceRedraw() {} }),
        onPaintComplete: (q, meta) => {
          drainEvents.push([mode, q, meta]);
        },
        setTimer,
        clearTimer,
      });
      gate2.init('c=0');
      // 2a) completePaint -> !item when item is nulled after paint begins
      hookItem = makeItem();
      gate2.request('c=1');
      gate2.request('c=1', { force: true });
      const tNull = { level: 0, x: 0, y: 0 };
      hookItem.tilesMatrix = { 0: { 0: { 0: tNull } } };
      fullyLoaded = true;
      const origOnPaint = drainEvents.length;
      // Switch item to null right as forced drain begins by replacing getItem behavior via gate3.
      let item3 = makeItem();
      const g3Events = [];
      const gate3 = geometry.createTileRefreshGate({
        getItem: () => item3,
        getViewer: () => ({ forceRedraw() {} }),
        onPaintComplete: (q, meta) => {
          g3Events.push([q, meta]);
          if (meta.hasPending && g3Events.length === 1) {
            if (mode === 'null') item3 = null;
            else if (mode === 'offscreen') drawArea = null;
          }
        },
        setTimer,
        clearTimer,
      });
      gate3.init('c=0');
      gate3.request('c=1');
      gate3.request('c=1', { force: true });
      const t3 = { level: 0, x: 0, y: 0 };
      item3.tilesMatrix = { 0: { 0: { 0: t3 } } };
      fullyLoaded = true;
      gate3.onTiledImageDrawn({ tiledImage: item3, tiles: [t3] });
      nullForced = g3Events.length;
      const nullFinalRendering = gate3.isRendering();

      // 3) offscreen drain site
      mode = 'offscreen';
      drawArea = { x: 0, y: 0, width: 100, height: 100 };
      item3 = makeItem();
      g3Events.length = 0;
      gate3.resetState('c=0');
      gate3.request('c=2');
      gate3.request('c=2', { force: true });
      const t4 = { level: 0, x: 0, y: 0 };
      item3.tilesMatrix = { 0: { 0: { 0: t4 } } };
      fullyLoaded = true;
      gate3.onTiledImageDrawn({ tiledImage: item3, tiles: [t4] });
      offscreenForced = g3Events.length;
      const offscreenFinalRendering = gate3.isRendering();
      drawArea = { x: 0, y: 0, width: 100, height: 100 };

      // 4) onTileLoadFailed drain site clears pendingForce after draining
      resets = 0;
      gate.resetState('c=0');
      gate.request('c=3');
      gate.request('c=3', { force: true });
      const failTile = { level: 0, x: 0, y: 0 };
      currentItem.tilesMatrix = { 0: { 0: { 0: failTile } } };
      gate.onTileLoadFailed({ tiledImage: currentItem, tile: failTile });
      const resetsAfterFailDrain = resets;
      paintActive();
      const afterFailDrainPaint = { rendering: gate.isRendering(), resets };

      // 5) armWatchdog drain site clears pendingForce after draining
      resets = 0;
      gate.resetState('c=0');
      gate.request('c=4');
      gate.request('c=4', { force: true });
      const [wdId, wdTimer] = [...timers.entries()].at(-1);
      timers.delete(wdId);
      wdTimer.fn();
      const resetsAfterWatchdogDrain = resets;
      paintActive();
      const afterWatchdogDrainPaint = { rendering: gate.isRendering(), resets };

      // 6) resetState and dispose clear pendingForce
      gate.resetState('c=0');
      gate.request('c=5');
      gate.request('c=5', { force: true });
      gate.resetState('c=5');
      const dupAfterResetState = gate.request('c=5');
      gate.request('c=6');
      gate.request('c=6', { force: true });
      gate.dispose();
      const reqAfterDispose = gate.request('c=6', { force: true });

      return {
        afterFirstPaint,
        afterForcedDrain,
        nullForced,
        nullFinalRendering,
        offscreenForced,
        offscreenFinalRendering,
        resetsAfterFailDrain,
        afterFailDrainPaint,
        resetsAfterWatchdogDrain,
        afterWatchdogDrainPaint,
        dupAfterResetState,
        reqAfterDispose,
      };
    """)
    assert out["afterFirstPaint"]["rendering"] is True
    assert out["afterFirstPaint"]["resets"] == 2
    assert out["afterFirstPaint"]["completes"] == [
        ["c=0&win=0%3A128", {"timedOut": False, "hasPending": True}]
    ]
    assert out["afterForcedDrain"]["rendering"] is False
    assert out["afterForcedDrain"]["resets"] == 2
    assert out["afterForcedDrain"]["completes"] == [
        ["c=0&win=0%3A128", {"timedOut": False, "hasPending": True}],
        ["c=0&win=0%3A128", {"timedOut": False, "hasPending": False}],
    ]
    assert out["nullForced"] == 2 and out["nullFinalRendering"] is False
    assert out["offscreenForced"] == 2 and out["offscreenFinalRendering"] is False
    assert out["resetsAfterFailDrain"] == 2
    assert out["afterFailDrainPaint"] == {"rendering": False, "resets": 2}
    assert out["resetsAfterWatchdogDrain"] == 2
    assert out["afterWatchdogDrainPaint"] == {"rendering": False, "resets": 2}
    assert out["dupAfterResetState"] is False
    assert out["reqAfterDispose"] is False
