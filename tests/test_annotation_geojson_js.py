"""GeoJSON import preserves source geometry and appends atomically to owned marks."""

import json
from pathlib import Path

import pytest
from node_host import run_node

STATIC = Path(__file__).resolve().parents[1] / "nd2wsi" / "static"

SETUP = r"""
const fs=require('fs'),vm=require('vm'),path=require('path');
const geo=require(process.argv[1]);
const source=fs.readFileSync(path.join(path.dirname(process.argv[1]),'app.js'),'utf8');
const section=(start,end)=>source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start)));
const state={info:{name:'slide.nd2',width:1000,height:800,selection:{t:0,p:0,z:'mid'}},
  annotations:[{id:'manual',type:'box',x:10,y:20,w:30,h:40,text:'Keep me'}],
  annContext:0,annSite:null,annRevision:0,annReady:true,plate:null,quitPreparing:false};
const messages=[],statuses=[],saved=[],downloads=[];
let locked=false,ready=true;
const elements=new Map();
const element=id=>{if(!elements.has(id))elements.set(id,{value:'selected',hidden:true});return elements.get(id);};
const store=require(path.join(path.dirname(process.argv[1]),'annotation-store-v1.js'));
const context={window:{Nd2AnnotationGeoJSON:geo,Nd2AnnotationStore:store},state,console,Blob,Date,Set,JSON,Number,Array,Error,
  annotationOwnerReady:()=>ready,annLocked:()=>locked,$:element,
  annotationsChanged(){state.annRevision++;saved.push(JSON.parse(JSON.stringify(state.annotations)));},
  setAnnStatus:message=>statuses.push(message),showToast:message=>messages.push(message),closeEditor(){},
  pixelSize:()=>[.5,.5],geojsonFilename:()=> 'slide.geojson',
  downloadJsonFile:(doc,filename,mime)=>downloads.push({doc,filename,mime})};
vm.createContext(context);
vm.runInContext('let annCounter=0;\n'+
  section('async function openAnnotationFile','function downloadJsonFile')+
  section('function annotationFeature','function safeFilenamePart')+
  section('function exportAnnotationsGeoJSON','function rebuildAnnList')+
  '\nthis.api={openAnnotationFile,annotationFeature,annotationsToGeoJSON,annotationDocument,annotationItemsForThisSlide,exportAnnotationsGeoJSON,exportAnnotationsJSON};',context);
const api=context.api;
const feature=(geometry,properties={name:'ROI'})=>({type:'Feature',geometry,properties});
const collection=features=>({type:'FeatureCollection',features});
const file=(data,name='import.geojson')=>({name,size:100,text:async()=>JSON.stringify(data)});
const polygon={type:'Polygon',coordinates:[[[100,100],[240,100],[220,220],[100,200],[100,100]],
  [[130,130],[160,130],[150,160],[130,130]]]};
"""


def run(body):
    script = SETUP + "\n(async()=>{\n" + body + "\n})().then(value=>process.stdout.write(JSON.stringify(value))).catch(error=>{console.error(error);process.exit(1);});"
    result = run_node(script, STATIC / "annotation-geojson-v1.js", check=True)
    return json.loads(result.stdout)


def test_native_export_import_preserves_pixel_geometry_names_and_colors():
    result = run("""
      const items=[{type:'pin',x:12.25,y:34.5,text:'pin',color:'#d55e00'},
        {type:'line',x1:20.5,y1:40.25,x2:70.75,y2:90,text:'ruler'},
        {type:'box',x:100.5,y:200.25,w:30.75,h:40.125,text:'box'}];
      const exported=api.annotationsToGeoJSON(items),parsed=geo.parse(exported,state.info);
      return {types:parsed.map(item=>item.type),same:JSON.stringify(api.annotationsToGeoJSON(parsed))===JSON.stringify(exported),
        source:items,parsed:parsed.map(({geojson,...item})=>item)};
    """)
    assert result["types"] == ["pin", "line", "box"]
    assert result["same"] is True
    assert result["parsed"] == result["source"]


def test_portable_marks_identify_equal_sized_scenes_and_refuse_ambiguous_legacy_files():
    result = run("""
      state.plate={focus:0};state.info.plate={annotationScope:'plane',P:1};
      state.info.seriesCount=2;
      state.info.seriesList=[0,1].map(index=>({index,width:1000,height:800,tCount:1,zCount:3}));
      context.activeFrameParams=()=>({t:0,p:0,z:1});context.annotationStore={ownsFrame:()=>true};
      const at=index=>{state.info.seriesIndex=index;state.info.selection={p:index};};
      const accepts=doc=>{try{return api.annotationItemsForThisSlide(doc).verified;}catch{return false;}};
      at(1);
      const native=api.annotationDocument();api.exportAnnotationsGeoJSON();const geo=downloads[0].doc;
      const own=[accepts(native),accepts(geo)];
      at(0);const other=[accepts(native),accepts(geo)];
      const legacy=structuredClone(native);delete legacy.source.seriesIndex;legacy.selection.p=0;
      const ambiguous=accepts(legacy);
      at(1);state.info.seriesList[0].width=200;
      return {selection:native.selection,own,other,ambiguous,unique:accepts(legacy)};
    """)
    assert result == {"selection": {"t": 0, "p": 1, "z": 1}, "own": [True, True],
                      "other": [False, False], "ambiguous": False, "unique": True}


def test_replaced_acquisition_requires_explicit_reattachment_for_native_and_geojson():
    result = run("""
      state.info.source_identity='first';
      const native=api.annotationDocument();api.exportAnnotationsGeoJSON();
      const geoFile=file(downloads[0].doc), nativeFile=file(native,'saved.annotations.json');
      state.info.source_identity='replacement';
      let asked=0;
      context.window.confirm=()=>{asked++;return false;};
      const rejected=[await api.openAnnotationFile(nativeFile),await api.openAnnotationFile(geoFile)];
      const before=saved.length;
      context.window.confirm=()=>{asked++;return true;};
      const recovery=file({format:'nd2wsi-annotation-conflict/1',payload:native},'recovery.json');
      const accepted=await api.openAnnotationFile(recovery);
      return {asked,rejected,before,accepted,after:saved.length};
    """)
    assert result == {"asked": 3, "rejected": [False, False], "before": 0, "accepted": True, "after": 1}


def test_large_valid_geojson_download_reopens_under_the_file_limit():
    result = run("""
      const points=Array.from({length:160000},(_,i)=>[i%950+1,Math.floor(i/950)+1]);
      const text=JSON.stringify(collection([feature({type:'LineString',coordinates:points})]));
      const uploaded={name:'large.geojson',size:text.length,text:async()=>text};
      const first=await api.openAnnotationFile(uploaded);
      let download;
      context.URL={createObjectURL:blob=>{download=blob;return 'blob:test';}};
      context.setTimeout=()=>{};
      context.document={createElement:()=>({click(){},remove(){}}),body:{append(){}}};
      vm.runInContext(section('function downloadJsonFile','function annotationFeature'),context);
      api.exportAnnotationsGeoJSON();
      state.annotations=[];
      const second=await api.openAnnotationFile({name:'saved.geojson',size:download.size,text:()=>download.text()});
      return {first,withinLimit:download.size<=geo.MAX_BYTES,second,
        points:state.annotations.find(a=>a.type==='geojson')?.geojson.geometry.coordinates.length};
    """)
    assert result == {"first": True, "withinLimit": True, "second": True, "points": 160000}


def test_recovery_import_reads_large_indented_drafts_and_bounds_utf8_save_bytes():
    result = run("""
      const draft=items=>({format:'nd2wsi-annotation-conflict/1',payload:{items}});
      const makeFile=(data,spaces=0)=>{
        const blob=new Blob([JSON.stringify(data,null,spaces)]);
        blob.name='annotation-conflict.json';
        return blob;
      };
      const coords=Array.from({length:249000},(_,i)=>[i%1000,i%800]);
      const item={id:'path',type:'geojson',geojson:feature({type:'LineString',coordinates:coords})};
      const legacy=makeFile(draft([item]),1);
      const recovered=await api.openAnnotationFile(legacy);
      const points=state.annotations[0].geojson.geometry.coordinates.length;
      const pin={id:'pin',type:'pin',x:1,y:2,text:'界'.repeat(2_700_000)};
      const current=makeFile(draft([pin]));
      const utf8=await api.openAnnotationFile(current);
      const ordinary=await api.openAnnotationFile(makeFile({items:[pin]}));
      pin.text='界'.repeat(3_400_000);
      const tooLarge=await api.openAnnotationFile(makeFile(draft([pin])));
      let read=false;
      const absurd=await api.openAnnotationFile({name:'draft.json',size:64*1024*1024+1,
        text:async()=>{read=true;},slice:()=>{read=true;}});
      return {legacyOver:legacy.size>geo.MAX_BYTES,recovered,points,utf8,ordinary,tooLarge,absurd,read,
        stored:state.annotations[0].text.length};
    """)
    assert result == {"legacyOver": True, "recovered": True, "points": 249000, "utf8": True,
                      "ordinary": False, "tooLarge": False, "absurd": False, "read": False, "stored": 2700000}


def test_stale_draft_uses_source_dimensions_for_both_revision_formats():
    result = run("""
      const old='a'.repeat(64),changed='b'.repeat(64);
      state.info.source_identity=old;
      const source={name:state.info.name,width:1000,height:800,identity:old};
      const payload={source,items:[{id:'old',type:'pin',x:2,y:3}]};
      const doc={format:'nd2wsi-annotation-conflict/1',expected_revision:'missing@'+old+':150:1000x800',
        current_revision:'missing@'+changed+':300:32x32',payload};
      const current=await api.openAnnotationFile(file(doc,'draft.json'));
      state.info.source_identity=changed;state.info.width=32;state.info.height=32;
      const wrong=await api.openAnnotationFile(file(doc,'draft.json'));
      state.info.source_identity=old;state.info.width=1000;state.info.height=800;
      source.width=source.height=32;doc.expected_revision='missing@'+old+':150';
      const legacy=await api.openAnnotationFile(file(doc,'old-draft.json'));
      return {current,wrong,legacy};
    """)
    assert result == {"current": True, "wrong": False, "legacy": True}


def test_aggregate_geojson_export_checks_total_points_features_and_bytes():
    result = run("""
      const coordinates=Array.from({length:130000},(_,i)=>[i%1000,i%800]);
      const path=feature({type:'LineString',coordinates});
      state.annotations=[];
      const first=await api.openAnnotationFile(file(path)),second=await api.openAnnotationFile(file(path));
      const count=state.annotations.length;api.exportAnnotationsGeoJSON();const points=messages.at(-1);
      const pin={type:'pin',x:1,y:1};
      state.annotations=Array.from({length:10001},(_,i)=>({...pin,id:String(i)}));
      api.exportAnnotationsGeoJSON();const features=messages.at(-1);
      state.annotations=[{...pin,id:'one',text:'界'.repeat(1_400_000)}];
      api.exportAnnotationsGeoJSON();const expanded=messages.at(-1);
      state.annotations=[{...pin,id:'one',text:'界'.repeat(2_700_000)}];
      api.exportAnnotationsGeoJSON();const bytes=messages.at(-1);
      return {first,second,count,points,features,expanded,bytes,downloads:downloads.length};
    """)
    assert result["first"] and result["second"] and result["count"] == 2
    assert result["downloads"] == 0
    assert "250000 coordinate points" in result["points"] and "Export .json" in result["points"]
    assert "10000 GeoJSON features" in result["features"]
    assert "Reopening" in result["expanded"] and "Export .json" in result["expanded"]
    assert "8 MB" in result["bytes"] and "Split the marks" in result["bytes"]


def test_recovery_preserves_identical_foreign_items_and_refuses_unmatched_drafts():
    result = run("""
      const first={id:'foreign-1',type:'ellipse',radii:[1,2]}, second={id:'foreign-2',type:'spline'};
      state.annForeignItems=[first,second];
      const pin={id:'local',type:'pin',x:1,y:2};
      const payload={items:[pin,second,{radii:[1,2],type:'ellipse',id:'foreign-1'}]};
      const wrap=()=>file({format:'nd2wsi-annotation-conflict/1',payload},'draft.json');
      const ordinary=await api.openAnnotationFile(file(payload,'ordinary.json'));
      const recovered=await api.openAnnotationFile(wrap());
      const kept=state.annForeignItems[0]===first&&state.annForeignItems[1]===second;
      payload.items[0]={...pin,id:'later'};payload.items[2].radii=[2,1];
      const changed=await api.openAnnotationFile(wrap());
      payload.items=[pin,second,second];
      const duplicate=await api.openAnnotationFile(wrap());
      return {ordinary,recovered,changed,duplicate,kept,ids:state.annotations.map(a=>a.id),message:messages.at(-1)};
    """)
    assert result["recovered"] and result["kept"] and result["ids"] == ["local"]
    assert not result["ordinary"] and not result["changed"] and not result["duplicate"]
    assert "Both files are preserved" in result["message"] and "manually" in result["message"]


@pytest.mark.parametrize("kind", ["FeatureCollection", "Feature", "array"])
def test_qupath_polygons_holes_and_foreign_metadata_roundtrip_without_repair(kind):
    result = run(f"""
      const original=feature({{...polygon,plane:{{c:-1,z:0,t:0}},isEllipse:false}},
        {{name:'Tumour',objectType:'annotation',classification:{{names:['Tumour','Low grade'],color:[213,94,0,180]}},
         isLocked:true,measurements:{{Area:123.4}},metadata:{{review:'accepted'}}}});
      original.id='qupath-id';original.bbox=[100,100,240,220];original.nucleusGeometry={{type:'Point',coordinates:[140,140]}};
      const data={json.dumps(kind)}==='FeatureCollection'?collection([original]):
        {json.dumps(kind)}==='Feature'?original:[original];
      const before=JSON.stringify(data),items=geo.parse(data,state.info),restored=geo.featureForAnnotation(items[0]);
      return {{same:JSON.stringify(original)===JSON.stringify(restored),unchanged:before===JSON.stringify(data),
        type:items[0].type,color:items[0].color,bounds:geo.bounds(restored.geometry)}};
    """)
    assert result == {"same": True, "unchanged": True, "type": "geojson", "color": "#d55e00",
                      "bounds": {"x": 100, "y": 100, "w": 140, "h": 120}}


def test_multipart_shapes_and_polylines_keep_parts_and_holes_on_display_and_export():
    result = run("""
      const geometries=[{type:'MultiPoint',coordinates:[[1,2],[3,4]]},
        {type:'LineString',coordinates:[[1,2],[3,4],[5,2]]},
        {type:'MultiLineString',coordinates:[[[1,2],[3,4]],[[5,6],[7,8]]]},
        {type:'MultiPolygon',coordinates:[polygon.coordinates,[[[300,300],[320,300],[310,320],[300,300]]]]}];
      return geometries.map(geometry=>{
        const original=feature(geometry),item=geo.parse(original,state.info)[0];
        const parts=geo.displayParts(item.geojson.geometry,(x,y)=>({x:1000-y*2,y:x*2}));
        return {same:JSON.stringify(geo.featureForAnnotation(item))===JSON.stringify(original),
          paths:parts.paths.length,points:parts.points.length,
          holes:parts.paths.map(path=>(path.d.match(/ Z/g)||[]).length)};});
    """)
    assert result == [
        {"same": True, "paths": 0, "points": 2, "holes": []},
        {"same": True, "paths": 1, "points": 0, "holes": [0]},
        {"same": True, "paths": 2, "points": 0, "holes": [0, 0]},
        {"same": True, "paths": 2, "points": 0, "holes": [2, 1]},
    ]


def test_legacy_qupath_color_rgb_is_used_and_preserved():
    result = run("""
      const original=feature({type:'Point',coordinates:[1,2]},{colorRGB:-2793984});
      const item=geo.parse(original,state.info)[0];
      return {color:item.color,same:JSON.stringify(geo.featureForAnnotation(item))===JSON.stringify(original)};
    """)
    assert result == {"color": "#d55e00", "same": True}


def test_import_appends_unique_ids_and_persists_through_native_annotation_document():
    result = run("""
      const manual=state.annotations[0],before=JSON.stringify(manual);
      const input=collection([feature(polygon),feature({type:'Point',coordinates:[80,90]})]);
      input.features[0].id='manual';input.features[1].id='manual';
      const accepted=await api.openAnnotationFile(file(input));
      const doc=api.annotationDocument(),reopened=api.annotationItemsForThisSlide(JSON.parse(JSON.stringify(doc)));
      return {accepted,manualSame:state.annotations[0]===manual&&JSON.stringify(manual)===before,
        count:state.annotations.length,unique:new Set(state.annotations.map(a=>a.id)).size,
        saveCount:saved.length,saved:saved[0],reopened:reopened.items,status:statuses.at(-1)};
    """)
    assert result["accepted"] is True
    assert result["manualSame"] is True
    assert result["count"] == result["unique"] == 3
    assert result["saveCount"] == 1
    assert result["saved"] == result["reopened"]
    assert "added to existing annotations" in result["status"]
    assert "source not verified" in result["status"]


@pytest.mark.parametrize("problem", [
    "{type:'Point',coordinates:[-1,20]}",
    "{type:'Point',coordinates:[1001,20]}",
    "{type:'Point',coordinates:[1,2,3]}",
    "{type:'Point',coordinates:['1',2]}",
    "{type:'LineString',coordinates:[[1,2]]}",
    "{type:'Polygon',coordinates:[[[1,2],[3,4],[5,6],[8,9]]]}",
    "{type:'Point',coordinates:[1,2],plane:{c:-1,z:1,t:0}}",
    "{type:'Point',coordinates:[1,2],plane:{c:0,z:0,t:0}}",
    "{type:'GeometryCollection',geometries:[]}",
    "{type:'Polygon',coordinates:[[[1,2],[4,2],[4,5],[1,5],[1,2]]],isEllipse:true}",
])
def test_bad_later_feature_rejects_whole_import_without_altering_manual_marks(problem):
    result = run(f"""
      const before=JSON.stringify(state.annotations),original=state.annotations;
      const accepted=await api.openAnnotationFile(file(collection([feature(polygon),feature({problem})])));
      return {{accepted,unchanged:before===JSON.stringify(state.annotations)&&original===state.annotations,
        saves:saved.length,error:messages.at(-1)}};
    """)
    assert result["accepted"] is False
    assert result["unchanged"] is True
    assert result["saves"] == 0
    assert "Feature 2:" in result["error"]


@pytest.mark.parametrize("metadata", [
    {"source": {"name": "other.nd2", "width": 1000, "height": 800}},
    {"source": {"name": "slide.nd2", "width": 999, "height": 800}},
    {"source": {"name": "slide.nd2", "width": 1000, "height": 800}, "selection": {"t": 1}},
    {"selection": {"t": 1}},
    {"source": "slide.nd2", "selection": {"t": 1}},
    {"coordinate_space": "micrometres"},
    {"crs": {"type": "name", "properties": {"name": "EPSG:4326"}}},
])
def test_source_plane_or_coordinate_space_mismatch_cannot_replace_existing_marks(metadata):
    result = run(f"""
      const before=JSON.stringify(state.annotations),input={{...collection([feature(polygon)]),...{json.dumps(metadata)}}};
      const accepted=await api.openAnnotationFile(file(input));
      return {{accepted,unchanged:before===JSON.stringify(state.annotations),saves:saved.length}};
    """)
    assert result == {"accepted": False, "unchanged": True, "saves": 0}


@pytest.mark.parametrize("change", ["state.annContext++", "state.annSite=1", "locked=true", "ready=false", "state.quitPreparing=true"])
def test_pending_file_read_cannot_import_into_changed_or_locked_annotation_owner(change):
    result = run(f"""
      let finish;const before=JSON.stringify(state.annotations);
      const pending=api.openAnnotationFile({{name:'pending.geojson',size:100,text:()=>new Promise(resolve=>{{finish=resolve;}})}});
      {change};finish(JSON.stringify(collection([feature(polygon)])));
      const accepted=await pending;
      return {{accepted,unchanged:before===JSON.stringify(state.annotations),saves:saved.length}};
    """)
    assert result == {"accepted": False, "unchanged": True, "saves": 0}


def test_newer_import_wins_and_concurrent_manual_edits_survive_geojson_append():
    result = run("""
      let finish;
      const old=api.openAnnotationFile({name:'old.geojson',size:100,text:()=>new Promise(resolve=>{finish=resolve;})});
      state.annotations.push({id:'new-manual',type:'pin',x:7,y:8});state.annRevision++;
      const latest=await api.openAnnotationFile(file(feature({type:'Point',coordinates:[20,30]}),'new.geojson'));
      finish(JSON.stringify(feature({type:'Point',coordinates:[80,90]})));
      return {latest,old:await old,count:state.annotations.length,manual:state.annotations[1],
        imported:state.annotations[2].geojson.geometry,status:statuses.at(-1),saves:saved.length};
    """)
    assert result["latest"] is True
    assert result["old"] is False
    assert result["count"] == 3
    assert result["manual"] == {"id": "new-manual", "type": "pin", "x": 7, "y": 8}
    assert result["imported"] == {"type": "Point", "coordinates": [20, 30]}
    assert result["saves"] == 1
    assert "new.geojson" in result["status"]


def test_geojson_empty_array_and_oversized_file_never_clear_manual_annotations():
    result = run("""
      const before=JSON.stringify(state.annotations);let read=false;
      const empty=await api.openAnnotationFile(file([]));
      const oversized=await api.openAnnotationFile({name:'large.geojson',size:geo.MAX_BYTES+1,text:()=>{read=true;return '[]';}});
      return {empty,oversized,read,unchanged:before===JSON.stringify(state.annotations),saves:saved.length};
    """)
    assert result == {"empty": False, "oversized": False, "read": False, "unchanged": True, "saves": 0}


def test_native_file_with_an_undrawable_item_is_refused_before_anything_changes():
    result = run("""
      const before=JSON.stringify(state.annotations);
      const accepted=await api.openAnnotationFile(file({source:'slide.nd2',items:[
        {type:'pin',x:1,y:2},{type:'box',x:0,y:0,w:'wide',h:4}]},'colleague.annotations.json'));
      return {accepted,unchanged:before===JSON.stringify(state.annotations),saves:saved.length,message:messages.at(-1)};
    """)
    assert result["accepted"] is False and result["unchanged"] is True and result["saves"] == 0
    assert result["message"] == "could not open annotations: annotation 2: coordinates must be finite numbers"


def test_native_file_colors_and_missing_ids_are_repaired_on_open():
    result = run("""
      const accepted=await api.openAnnotationFile(file({source:'slide.nd2',items:[
        {type:'pin',x:1,y:2,color:16711680},{type:'pin',x:3,y:4,text:12},{id:'dup',type:'pin',x:5,y:6},{id:'dup',type:'pin',x:7,y:8}]},
        'converted.annotations.json'));
      const ids=state.annotations.map(item=>item.id);
      return {accepted,colors:state.annotations.map(item=>item.color??null),text:state.annotations[1].text,
        unique:new Set(ids).size===ids.length&&ids.every(id=>typeof id==='string'&&id),kept:ids[2]};
    """)
    assert result == {"accepted": True, "colors": [None, None, None, None], "text": "12",
                      "unique": True, "kept": "dup"}


def test_geojson_export_includes_the_label_still_being_typed():
    result = run("""
      element('ann-editor').hidden=false;
      context.closeEditor=()=>{state.annotations[0].text='typed, not yet entered';element('ann-editor').hidden=true;};
      api.exportAnnotationsGeoJSON();
      return {name:downloads[0].doc.features[0].properties.name,editorOpen:!element('ann-editor').hidden};
    """)
    assert result == {"name": "typed, not yet entered", "editorOpen": False}


def test_exports_leave_out_sidecar_items_the_viewer_cannot_draw_and_say_so():
    # A file holding them would be refused when opened again; the sidecar
    # keeps them, since this viewer never changes them.
    result = run("""
      api.exportAnnotationsJSON();
      const plain=messages.length;
      state.annForeignItems=[{id:'odd',type:'ellipse',cx:1,cy:2,r:3}];
      api.exportAnnotationsJSON();api.exportAnnotationsGeoJSON();
      const reopened=await api.openAnnotationFile(file(downloads[1].doc,'slide.annotations.json'));
      return {plain,items:downloads[1].doc.items.map(item=>item.id),features:downloads[2].doc.features.length,
        messages,reopened,kept:state.annForeignItems.map(item=>item.id),status:statuses.at(-1)};
    """)
    note = " · 1 item(s) this viewer cannot draw are not included; the sidecar keeps them"
    assert result["plain"] == 0  # nothing to add without such items
    assert result["items"] == ["manual"] and result["features"] == 1
    assert result["messages"] == ["exported 1 annotation" + note, "exported 1 annotation as GeoJSON" + note]
    assert result["reopened"] is True
    # opening the export again keeps them too, so the note stays true
    assert result["kept"] == ["odd"]
    assert result["status"].endswith("1 item(s) this viewer cannot draw stay in the sidecar")


def test_an_appended_file_leaves_ids_and_room_for_the_sidecar_items_kept_aside():
    # Every save sends the kept items with the marks, so they count too.
    result = run("""
      context.Date={now:()=>0};
      state.annForeignItems=Array.from({length:10},(_,i)=>({id:'a0'+i,type:'ellipse'}));
      const accepted=await api.openAnnotationFile(file(feature({type:'Point',coordinates:[1,2]})));
      const imported=state.annotations.at(-1).id;
      state.annForeignItems=[{id:'large',type:'ellipse',note:'x'.repeat(geo.MAX_BYTES-200)}];
      const before=JSON.stringify(state.annotations);
      const large=await api.openAnnotationFile(file(feature({type:'Point',coordinates:[3,4]})));
      return {accepted,imported,large,unchanged:before===JSON.stringify(state.annotations),error:messages.at(-1)};
    """)
    assert result["accepted"] is True
    assert result["imported"] not in {f"a0{i}" for i in range(10)}
    assert result["large"] is False and result["unchanged"] is True
    assert result["error"] == "could not open annotations: the combined annotations exceed the 8 MB import limit"


def test_geojson_export_adds_source_binding_and_roundtrip_validates_it():
    result = run("""
      api.exportAnnotationsGeoJSON();const output=downloads[0];
      const parsed=api.annotationItemsForThisSlide(output.doc);
      return {source:output.doc.source,space:output.doc.coordinate_space,selection:output.doc.selection,
        mime:output.mime,verified:parsed.verified,append:parsed.append,type:parsed.items[0].type};
    """)
    assert result == {"source": {"name": "slide.nd2", "width": 1000, "height": 800},
                      "space": "level-0-pixels", "selection": {"t": 0, "p": 0, "z": "mid"},
                      "mime": "application/geo+json", "verified": True, "append": True, "type": "box"}


def test_renderer_uses_existing_display_transform_and_evenodd_holes_without_editing_geometry():
    result = run("""
      const nodes=[];const item=geo.parse(feature(polygon),state.info)[0];item.id='shape';
      const before=JSON.stringify(item);
      Object.assign(context,{toEl:(x,y)=>({x:1000-y*2,y:x*2}),annColor:()=> '#d55e00',
        hexAlpha:()=> 'rgba(213,94,0,.08)',chip(){},
        svgEl:(tag,attributes,parent)=>{const node={tag,attributes,parent,addEventListener(){}};nodes.push(node);return node;}});
      vm.runInContext(section('function renderImportedGeoJSON','/* ---- alignment landmarks'),context);
      context.renderImportedGeoJSON(item,{});
      return {path:nodes.find(node=>node.tag==='path').attributes,
        unchanged:before===JSON.stringify(item)};
    """)
    assert result["unchanged"] is True
    assert result["path"]["d"] == (
        "M800 200 L800 480 L560 440 L600 200 L800 200 Z "
        "M740 260 L740 320 L680 300 L740 260 Z"
    )
    assert result["path"]["fill-rule"] == "evenodd"
    assert result["path"]["stroke-width"] == 1.5


def test_annotation_file_picker_loads_geojson_parser_before_app():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'accept=".json,.geojson,application/json,application/geo+json"' in html
    assert html.index("annotation-geojson-v1.js") < html.index("static/app.js")
