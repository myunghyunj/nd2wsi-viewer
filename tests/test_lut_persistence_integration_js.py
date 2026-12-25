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


def test_startup_restores_hidden_channels_and_custom_colors_and_readluts_serializes_them():
    script = r"""
const fs=require('fs'),vm=require('vm');
const source=fs.readFileSync(process.argv[1]+'/app.js','utf8');
const saved=[
  {lo:100,hi:1500,gamma:0.8,color:'FF00FF'},
  {lo:200,hi:3000,gamma:1.0},
  {lo:900,hi:7300,gamma:1.0,visible:false},
];
let capturedReadLuts=null;
const state={
  info:{name:'scan.nd2',dtype:'uint16',rgb:false,channels:[
    {label:'CY3',color:'FF0000',window:{start:0,end:65535}},
    {label:'DAPI',color:'0000FF',window:{start:0,end:65535}},
    {label:'BF',color:'FFFFFF',window:{start:0,end:65535}},
  ]},
  channels:[0,1,2],
  soloPrevChannels:null,
  luts:[null,null,null],
};
const controller={load:async()=>saved,changed:()=>{},dispose:()=>{}};
const window={
  Nd2LutPersistence:{createController:(opts)=>{capturedReadLuts=opts.readLuts;return controller;}},
  Nd2LutTransfer:require(process.argv[1]+'/lut-transfer-v1.js'),
  Nd2ViewState:{applyDisplay(){}},
  parent:{},
  addEventListener(){},
};
const context=vm.createContext({state,window,currentSlideSid:()=>'slide',showToast(){},fetch:async()=>({})});
vm.runInContext(source.slice(source.indexOf('async function initializeDisplayLuts('),
  source.indexOf('function acceptLutHistograms(')),context);
context.initializeDisplayLuts().then(()=>{
  const serialized=capturedReadLuts();
  state.soloPrevChannels=[0,1];
  state.channels=[1];
  const whileSolo=capturedReadLuts();
  process.stdout.write(JSON.stringify({
    channels:state.channels,
    colors:state.info.channels.map(c=>c.color),
    metaColors:state.info.channels.map(c=>c.metadataColor),
    luts:state.luts,
    serialized,
    whileSolo,
  }));
}).catch(error=>{console.error(error);process.exitCode=1;});
"""
    result = run_node(script, STATIC, check=True)
    out = json.loads(result.stdout)
    assert out["colors"] == ["FF00FF", "0000FF", "FFFFFF"]
    assert out["metaColors"] == ["FF0000", "0000FF", "FFFFFF"]
    assert out["luts"] == [
        {"lo": 100, "hi": 1500, "gamma": 0.8},
        {"lo": 200, "hi": 3000, "gamma": 1.0},
        {"lo": 900, "hi": 7300, "gamma": 1.0},
    ]
    assert out["serialized"] == [
        {"lo": 100, "hi": 1500, "gamma": 0.8, "color": "FF00FF"},
        {"lo": 200, "hi": 3000, "gamma": 1.0},
        {"lo": 900, "hi": 7300, "gamma": 1.0, "visible": False},
    ]
    assert out["whileSolo"] == out["serialized"]
