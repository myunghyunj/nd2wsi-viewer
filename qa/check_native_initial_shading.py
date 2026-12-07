"""Check initial Shading Correction prompt UI and Agent policy in one private Agent window."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path

os.environ["ND2WSI_DISABLE_UPDATES"] = "1"
os.environ["ND2WSI_APP_NAME"] = "nd2wsi-viewer Initial Shading QA"

if importlib.util.find_spec("nd2wsi") is None:
    ROOT = Path(__file__).resolve().parents[1]
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import webview  # noqa: E402
import zarr  # noqa: E402

import nd2wsi  # noqa: E402
from nd2wsi import app  # noqa: E402
from nd2wsi.convert import build_group_attrs, existing_cache_store  # noqa: E402
from nd2wsi.reader import ChannelInfo, PlaneSource  # noqa: E402
from nd2wsi.server_registry import SlideRegistry  # noqa: E402
from nd2wsi.translucent_smoke import (  # noqa: E402
    bridge_result,
    pane_eval,
    save_cocoa_snapshot,
    wait_for,
)
from nd2wsi.window_sessions import create_window_session  # noqa: E402

qa = Path(os.environ["ASTROMAP_QA_ROOT"]).resolve()
report_path = qa / os.environ["ASTROMAP_QA_REPORT"]
session = create_window_session("agent", qa / "sessions")
os.environ["ND2WSI_LUT_SETTINGS_ROOT"] = str(session.exports_root / "lut-settings")
os.environ["ND2WSI_UI_SETTINGS_ROOT"] = str(session.exports_root / "ui-settings")
api, window = app.create_app_window(None, window_session=session)

report: dict = {
    "ok": False,
    "module": nd2wsi.__file__,
    "session": session.as_dict(),
    "scope": "initial-shading-prompt-and-agent-policy",
    "screenshots": {},
}


def check(value, message):
    if not value:
        raise AssertionError(message)


def write_report():
    exports_report = session.exports_root / "initial-shading-native-report.json"
    report["exports_report"] = str(exports_report)
    payload = json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    exports_report.write_text(payload, encoding="utf-8")
    report_path.write_text(payload, encoding="utf-8")
    print(json.dumps({"ok": report["ok"], "exports_report": str(exports_report)}), flush=True)


def create_uncached_eligible_nd2(path: Path) -> Path:
    import limnd2

    h, w = 600, 700
    rng = np.random.default_rng(23)
    img = rng.integers(250, 900, size=(h, w, 2), dtype=np.uint16)
    attrs = limnd2.ImageAttributes.create(
        width=w, height=h, component_count=2, bits=16, sequence_count=1
    )
    with limnd2.Nd2Writer(str(path)) as writer:
        writer.imageAttributes = attrs
        writer.setImage(0, img)
        mf = limnd2.MetadataFactory(pixel_calibration=0.5)
        mf.addPlane(name="FITC", color="#00FF00")
        mf.addPlane(name="CY3", color="#FF0000")
        writer.pictureMetadata = mf.createMetadata()
    return path


def create_synthetic_store() -> Path:
    """Build only private QA pixels inside session.exports_root."""
    yy, xx = np.indices((1024, 1536))
    raw = np.stack(((xx * 3 + yy) % 4096, (yy * 5 + 700) % 4096)).astype(np.uint16)
    source = PlaneSource(
        data=None,
        dtype=raw.dtype,
        shape=raw.shape,
        rgb=False,
        channels=[
            ChannelInfo("FITC", (0, 255, 80)),
            ChannelInfo("DAPI", (60, 100, 255)),
        ],
        pixel_size_um=(0.5, 0.5),
        source_name="initial-shading-QA.nd2",
        selection={"t": 0, "p": 0, "z": 0},
    )
    levels = [raw[:, ::factor, ::factor] for factor in (1, 2, 4, 8)]
    attrs = build_group_attrs(
        source,
        [data.shape[1:] for data in levels],
        256,
        [dict(start=0, end=4095, min=0, max=4095)] * 2,
    )
    store = session.exports_root / "synthetic.ome.zarr"
    group = zarr.open_group(str(store), mode="w")
    for index, data in enumerate(levels):
        group.create_array(str(index), data=data, chunks=(1, 256, 256))
    group.attrs.update(attrs)
    return store


INSPECT_MODAL_JS = r"""(() => {
  const parseRgba = (str) => {
    const m = String(str || '').match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (!m) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
  };
  const over = (fg, bg) => {
    const a = fg[3] + bg[3] * (1 - fg[3]);
    if (a <= 0) return [0, 0, 0, 0];
    return [
      (fg[0] * fg[3] + bg[0] * bg[3] * (1 - fg[3])) / a,
      (fg[1] * fg[3] + bg[1] * bg[3] * (1 - fg[3])) / a,
      (fg[2] * fg[3] + bg[2] * bg[3] * (1 - fg[3])) / a,
      a,
    ];
  };
  const lum = (rgb) => {
    const c = rgb.slice(0, 3).map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  };
  const contrast = (fg, bg) => {
    const l1 = lum(fg), l2 = lum(bg);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  const rootStyle = getComputedStyle(document.documentElement);
  const dialog = document.getElementById('initial-shading-prompt');
  const yes = document.getElementById('initial-shading-prompt-yes');
  const no = document.getElementById('initial-shading-prompt-no');
  const closeBtn = document.getElementById('initial-shading-prompt-close');
  const fileEl = document.getElementById('initial-shading-prompt-file');
  const countEl = document.getElementById('initial-shading-prompt-count');
  const bodyEl = document.getElementById('initial-shading-prompt-body');
  const estEl = document.getElementById('initial-shading-prompt-estimate');

  const dStyle = getComputedStyle(dialog);
  const bStyle = getComputedStyle(dialog, '::backdrop');
  const yStyle = getComputedStyle(yes);
  const nStyle = getComputedStyle(no);
  const fStyle = getComputedStyle(fileEl);
  const pStyle = getComputedStyle(bodyEl);

  const dRect = dialog.getBoundingClientRect();
  const yRect = yes.getBoundingClientRect();
  const nRect = no.getBoundingClientRect();

  const isLight = document.documentElement.classList.contains('light');
  const baseCanvas = isLight ? [255, 255, 255, 1] : [25, 25, 25, 1];
  const dBg = parseRgba(dStyle.backgroundColor) || baseCanvas;
  const popSurface = over(dBg, baseCanvas);

  const yesBg = over(parseRgba(yStyle.backgroundColor) || [0, 113, 227, 1], popSurface);
  const yesFg = over(parseRgba(yStyle.color) || [255, 255, 255, 1], yesBg);
  const yesContrast = contrast(yesFg, yesBg);

  const noBg = over(parseRgba(nStyle.backgroundColor) || [255, 255, 255, 0.05], popSurface);
  const noFg = over(parseRgba(nStyle.color) || [255, 255, 255, 0.88], noBg);
  const noContrast = contrast(noFg, noBg);

  const bodyFg = over(parseRgba(pStyle.color) || [255, 255, 255, 0.78], popSurface);
  const bodyContrast = contrast(bodyFg, popSurface);

  const fileBg = over(parseRgba(fStyle.backgroundColor) || [0, 0, 0, 0.28], popSurface);
  const fileFg = over(parseRgba(fStyle.color) || [255, 255, 255, 0.88], fileBg);
  const fileContrast = contrast(fileFg, fileBg);

  return {
    light: isLight,
    open: Boolean(dialog?.open),
    tokens: {
      materialPopover: rootStyle.getPropertyValue('--material-popover').trim(),
      materialPopoverFilter: rootStyle.getPropertyValue('--material-popover-filter').trim(),
      materialScrim: rootStyle.getPropertyValue('--material-scrim').trim(),
      primaryFill: rootStyle.getPropertyValue('--primary-fill').trim(),
      controlRadius: rootStyle.getPropertyValue('--control-radius').trim(),
    },
    dialog: {
      rect: [dRect.x, dRect.y, dRect.width, dRect.height],
      backgroundColor: dStyle.backgroundColor,
      backgroundImage: dStyle.backgroundImage,
      backdropFilter: dStyle.backdropFilter || dStyle.webkitBackdropFilter || '',
      borderRadius: dStyle.borderRadius,
      backdropBackgroundColor: bStyle?.backgroundColor || '',
    },
    yes: {
      rect: [yRect.x, yRect.y, yRect.width, yRect.height],
      backgroundColor: yStyle.backgroundColor,
      color: yStyle.color,
      borderRadius: yStyle.borderRadius,
      contrast: yesContrast,
    },
    no: {
      rect: [nRect.x, nRect.y, nRect.width, nRect.height],
      backgroundColor: nStyle.backgroundColor,
      color: nStyle.color,
      borderRadius: nStyle.borderRadius,
      contrast: noContrast,
    },
    text: {
      count: countEl.hidden ? null : countEl.textContent,
      file: fileEl.textContent,
      estimate: estEl.hidden ? null : estEl.textContent,
      bodyContrast,
      fileContrast,
    },
    hasCloseButton: Boolean(closeBtn),
  };
})()"""


def assert_modal_style_and_geometry(info: dict, *, light: bool, label: str) -> None:
    check(info["open"], f"{label}: dialog is not open")
    check(info["light"] is light, f"{label}: unexpected light flag {info['light']}")
    tokens = info["tokens"]
    check(tokens["materialPopover"], f"{label}: missing --material-popover token")
    check(tokens["materialPopoverFilter"], f"{label}: missing --material-popover-filter token")
    check(tokens["materialScrim"], f"{label}: missing --material-scrim token")
    check(tokens["primaryFill"].lower() == "#0071e3", f"{label}: unexpected --primary-fill {tokens['primaryFill']!r}")
    check(tokens["controlRadius"] == "8px", f"{label}: unexpected --control-radius {tokens['controlRadius']!r}")

    d = info["dialog"]
    check(d["rect"][2] > 200 and d["rect"][3] > 100, f"{label}: dialog bounding rect invalid: {d['rect']}")
    expected_bg = "rgba(255, 255, 255, 0.82)" if light else "rgba(25, 25, 25, 0.78)"
    check(d["backgroundColor"] == expected_bg, f"{label}: dialog background {d['backgroundColor']} != {expected_bg}")
    check("blur(26px)" in d["backdropFilter"], f"{label}: dialog backdrop filter mismatch: {d['backdropFilter']!r}")
    check(d["borderRadius"] == "14px", f"{label}: dialog border-radius {d['borderRadius']!r}")
    expected_scrim = "rgba(0, 0, 0, 0.24)" if light else "rgba(0, 0, 0, 0.32)"
    if d["backdropBackgroundColor"]:
        check(
            d["backdropBackgroundColor"] == expected_scrim,
            f"{label}: backdrop scrim {d['backdropBackgroundColor']!r} != {expected_scrim!r}",
        )

    y = info["yes"]
    check(y["rect"][2] > 40 and y["rect"][3] >= 28, f"{label}: Yes button rect invalid: {y['rect']}")
    check(y["backgroundColor"] == "rgb(0, 113, 227)", f"{label}: Yes fill {y['backgroundColor']!r}")
    check(y["color"] == "rgb(255, 255, 255)", f"{label}: Yes color {y['color']!r}")
    check(y["borderRadius"] == "8px", f"{label}: Yes borderRadius {y['borderRadius']!r}")
    check(y["contrast"] >= 4.5, f"{label}: Yes contrast too low: {y['contrast']:.2f}")

    n = info["no"]
    check(n["rect"][2] > 40 and n["rect"][3] >= 28, f"{label}: No button rect invalid: {n['rect']}")
    check(n["borderRadius"] == "8px", f"{label}: No borderRadius {n['borderRadius']!r}")
    check(n["contrast"] >= 4.5, f"{label}: No contrast too low: {n['contrast']:.2f}")

    t = info["text"]
    check(t["bodyContrast"] >= 4.5, f"{label}: body text contrast too low: {t['bodyContrast']:.2f}")
    check(t["fileContrast"] >= 4.5, f"{label}: file pill contrast too low: {t['fileContrast']:.2f}")


def exercise_prompt_ui(*, is_boot: bool) -> dict:
    """Exercise Nd2InitialShadingPrompt directly in real WKWebView across dark and light themes."""
    if is_boot:
        window.evaluate_js("""(() => {
          window.__qaDropClicks = 0;
          const drop = document.getElementById('drop');
          if (drop && !window.__qaDropHooked) {
            window.__qaDropHooked = true;
            drop.addEventListener('click', () => { window.__qaDropClicks += 1; });
          }
          return Boolean(drop);
        })()""")

    theme_results = {}
    for theme in ("dark", "light"):
        is_light = theme == "light"
        window.evaluate_js(
            f"document.documentElement.classList.toggle('light', {str(is_light).lower()}); true"
        )
        # 1. Start multi-file batch: [ineligible, eligible #1, dup eligible #1, eligible #2]
        window.evaluate_js("""(() => {
          window.__qaBatchResult = null;
          window.__qaBatchDone = false;
          window.Nd2InitialShadingPrompt.resolveChoices([
            { path: '/qa/cached.nd2', resolved_path: '/qa/cached.nd2', name: 'cached.nd2', eligible: false, estimated_seconds: null },
            { path: '/qa/first.nd2', resolved_path: '/qa/first.nd2', name: 'first.nd2', eligible: true, estimated_seconds: 120 },
            { path: '/qa/./first.nd2', resolved_path: '/qa/first.nd2', name: 'first.nd2', eligible: true, estimated_seconds: 120 },
            { path: '/qa/second.nd2', resolved_path: '/qa/second.nd2', name: 'second.nd2', eligible: true, estimated_seconds: null }
          ], { doc: document }).then((res) => {
            window.__qaBatchResult = res;
            window.__qaBatchDone = true;
          });
          return true;
        })()""")
        wait_for(
            lambda: window.evaluate_js("window.Nd2InitialShadingPrompt.isOpen(document)"),
            description=f"{'boot' if is_boot else 'shell'} {theme} file 1 open",
        )
        file1_info = window.evaluate_js(INSPECT_MODAL_JS)
        assert_modal_style_and_geometry(
            file1_info, light=is_light, label=f"{'boot' if is_boot else 'shell'}-{theme}-file1"
        )
        check(
            file1_info["text"]["count"] == "File 1 of 2",
            f"Expected 'File 1 of 2', got {file1_info['text']['count']!r}",
        )
        check(file1_info["text"]["file"] == "first.nd2", f"Unexpected file1 label: {file1_info['text']}")
        check(
            file1_info["text"]["estimate"] == "Est. time: about 2 min",
            f"Unexpected estimate: {file1_info['text']['estimate']!r}",
        )

        # Capture visual evidence on shell.html in both themes
        if not is_boot:
            snap_path = session.exports_root / f"initial-shading-prompt-{theme}.png"
            report["screenshots"][f"shell_{theme}"] = str(save_cocoa_snapshot(window, snap_path))

        # Clicking inside dialog box must NOT dismiss and must NOT bubble to #drop
        inside_open = window.evaluate_js("""(() => {
          const dialog = document.getElementById('initial-shading-prompt');
          const r = dialog.getBoundingClientRect();
          dialog.dispatchEvent(new MouseEvent('click', {
            bubbles: true, cancelable: true,
            clientX: r.left + r.width / 2, clientY: r.top + r.height / 2
          }));
          return dialog.open;
        })()""")
        check(inside_open is True, "Inside dialog click unexpectedly dismissed the modal")

        # Click Yes for File 1 -> advances to File 2 of 2
        window.evaluate_js("document.getElementById('initial-shading-prompt-yes').click(); true")
        wait_for(
            lambda: window.evaluate_js(
                "window.Nd2InitialShadingPrompt.isOpen(document) && "
                "document.getElementById('initial-shading-prompt-file')?.textContent === 'second.nd2'"
            ),
            description=f"{'boot' if is_boot else 'shell'} {theme} file 2 open",
        )
        file2_info = window.evaluate_js(INSPECT_MODAL_JS)
        check(
            file2_info["text"]["count"] == "File 2 of 2",
            f"Expected 'File 2 of 2', got {file2_info['text']['count']!r}",
        )
        check(file2_info["text"]["estimate"] is None, f"Expected hidden estimate on file 2: {file2_info['text']}")

        # Click No for File 2
        window.evaluate_js("document.getElementById('initial-shading-prompt-no').click(); true")
        batch_res = wait_for(
            lambda: window.evaluate_js("window.__qaBatchDone ? window.__qaBatchResult : null"),
            description=f"{'boot' if is_boot else 'shell'} {theme} batch resolve",
        )
        check(
            batch_res
            == {
                "choices": {"/qa/first.nd2": True, "/qa/second.nd2": False},
                "ordered": [False, True, True, False],
                "promptedCount": 2,
            },
            f"Unexpected batch result ({theme}): {batch_res}",
        )
        check(not window.evaluate_js("window.Nd2InitialShadingPrompt.isOpen(document)"), "Dialog stayed open")

        # 2. Verify all dismissal paths resolve to false: Esc (cancel), close (x), backdrop click
        dismissal_results = {}
        for mode in ("esc_cancel", "close_button", "backdrop_click"):
            window.evaluate_js("""(() => {
              window.__qaDismissRes = null;
              window.__qaDismissDone = false;
              window.Nd2InitialShadingPrompt.resolveChoices([
                { path: '/qa/dismiss.nd2', resolved_path: '/qa/dismiss.nd2', name: 'dismiss.nd2', eligible: true, estimated_seconds: 60 }
              ], { doc: document }).then((res) => {
                window.__qaDismissRes = res;
                window.__qaDismissDone = true;
              });
              return true;
            })()""")
            wait_for(
                lambda: window.evaluate_js("window.Nd2InitialShadingPrompt.isOpen(document)"),
                description=f"{mode} open",
            )
            if mode == "esc_cancel":
                # Verify keydown propagation stops at the dialog, then dispatch dialog cancel (Esc)
                key_isolated = window.evaluate_js("""(() => {
                  let leaked = false;
                  const listener = () => { leaked = true; };
                  window.addEventListener('keydown', listener);
                  const dialog = document.getElementById('initial-shading-prompt');
                  dialog.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                  window.removeEventListener('keydown', listener);
                  dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
                  return !leaked;
                })()""")
                check(key_isolated, "Escape keydown leaked past #initial-shading-prompt")
            elif mode == "close_button":
                window.evaluate_js("document.getElementById('initial-shading-prompt-close').click(); true")
            else:
                window.evaluate_js("""(() => {
                  const dialog = document.getElementById('initial-shading-prompt');
                  dialog.dispatchEvent(new MouseEvent('click', {
                    bubbles: true, cancelable: true, clientX: 2, clientY: 2
                  }));
                  return true;
                })()""")
            d_res = wait_for(
                lambda: window.evaluate_js("window.__qaDismissDone ? window.__qaDismissRes : null"),
                description=f"{mode} resolved",
            )
            check(
                d_res == {"choices": {"/qa/dismiss.nd2": False}, "ordered": [False], "promptedCount": 1},
                f"{mode} did not resolve false: {d_res}",
            )
            dismissal_results[mode] = d_res

        theme_results[theme] = {
            "file1": file1_info,
            "file2_count": file2_info["text"]["count"],
            "batch": batch_res,
            "dismissals": dismissal_results,
        }

    if is_boot:
        drop_clicks = window.evaluate_js("window.__qaDropClicks")
        check(drop_clicks == 0, f"Prompt interaction/dismissal triggered #drop ({drop_clicks} clicks)")
        theme_results["drop_clicks"] = drop_clicks
    else:
        # Reset to dark theme and verify #shading-confirm remains intact
        window.evaluate_js("document.documentElement.classList.remove('light'); true")
        shading_confirm = window.evaluate_js("""(() => {
          const dlg = document.getElementById('shading-confirm');
          const title = document.getElementById('shading-confirm-title');
          const persistence = document.getElementById('shading-confirm-persistence');
          const estimate = document.getElementById('shading-confirm-estimate');
          const cancel = document.getElementById('shading-confirm-cancel');
          const cont = document.getElementById('shading-confirm-continue');
          return {
            exists: Boolean(dlg && title && persistence && estimate && cancel && cont),
            open: Boolean(dlg?.open),
            title: title?.textContent,
            cancelBg: cancel ? getComputedStyle(cancel).backgroundColor : null,
            continueBg: cont ? getComputedStyle(cont).backgroundColor : null,
          };
        })()""")
        check(shading_confirm["exists"] and not shading_confirm["open"], f"#shading-confirm corrupted: {shading_confirm}")
        check(shading_confirm["title"] == "Shading Correction", f"#shading-confirm title mismatch: {shading_confirm}")
        theme_results["shading_confirm_intact"] = shading_confirm

    return theme_results


def run():
    try:
        context = api.window_context()
        check(
            context["role"] == "agent" and context["id"] == session.id,
            f"Wrong Agent window identity: {context}",
        )
        wait_for(lambda: window.evaluate_js("!!window.pywebview?.api"), description="Agent bridge")
        bridged = bridge_result(window, "pywebview.api.window_context()")
        check(
            bridged["role"] == "agent" and bridged["id"] == session.id,
            f"Bridge identity mismatch: {bridged}",
        )

        # 1. Agent policy verification against an uncached eligible ND2 fixture
        uncached_nd2 = create_uncached_eligible_nd2(session.exports_root / "uncached_eligible.nd2")
        inspected_py = api.inspect_open_paths([str(uncached_nd2)])
        inspected_js = bridge_result(
            window, f"pywebview.api.inspect_open_paths([{json.dumps(str(uncached_nd2))}])"
        )
        for label, items in (("python", inspected_py), ("bridge", inspected_js)):
            check(len(items) == 1, f"{label} inspect_open_paths length mismatch: {items}")
            check(
                items[0]["eligible"] is False and items[0]["estimated_seconds"] is None,
                f"{label} Agent window did not suppress initial shading prompt: {items}",
            )

        # Agent take_initial_paths suppresses prompting even with an initial slide
        agent_initial = app.Api(uncached_nd2, window_session=session).take_initial_paths()
        check(
            agent_initial == {"paths": [str(uncached_nd2)], "prompt": False},
            f"Agent take_initial_paths did not suppress prompting: {agent_initial}",
        )

        # Agent SlideRegistry refuses shared cache construction
        agent_reg = SlideRegistry(window_session=session)
        refused = False
        try:
            agent_reg.open_path(uncached_nd2, shadow_correction=True)
        except PermissionError:
            refused = True
        check(refused, "Agent SlideRegistry.open_path did not raise PermissionError for uncached ND2")
        check(
            existing_cache_store(uncached_nd2, read_only=True) is None
            and not (session.exports_root / "nd2wsi").exists(),
            "Agent policy check unexpectedly wrote a shared cache",
        )
        report["agent_policy"] = {
            "window_context": bridged,
            "inspect_open_paths": inspected_js[0],
            "take_initial_paths": agent_initial,
            "shared_cache_refused": True,
            "shared_cache_absent": True,
        }

        # 2. Exercise window.Nd2InitialShadingPrompt on boot.html in real WKWebView
        wait_for(
            lambda: window.evaluate_js("typeof window.Nd2InitialShadingPrompt?.resolveChoices === 'function'"),
            description="boot.html Nd2InitialShadingPrompt",
        )
        boot_has_drop_outside_dialog = window.evaluate_js("""(() => {
          const drop = document.getElementById('drop');
          const dlg = document.getElementById('initial-shading-prompt');
          return Boolean(drop && dlg && !drop.contains(dlg));
        })()""")
        check(boot_has_drop_outside_dialog, "boot.html #initial-shading-prompt is missing or inside #drop")
        report["boot_ui"] = exercise_prompt_ui(is_boot=True)

        # 3. Load shell.html on a private synthetic store and exercise prompt UI + #shading-confirm parity
        store = create_synthetic_store()
        api._httpd, url = app.start_server(store, window_session=session)
        window.load_url(url)
        wait_for(
            lambda: pane_eval(window, "!!(state.info && state.annReady && state.viewer.isOpen())"),
            timeout=60,
            description="private synthetic slide",
        )
        wait_for(
            lambda: window.evaluate_js(
                "typeof readyFrames === 'object' && readyFrames.size === 1 && "
                "typeof window.Nd2InitialShadingPrompt?.resolveChoices === 'function'"
            ),
            description="shell.html ready with Nd2InitialShadingPrompt",
        )
        report["shell_ui"] = exercise_prompt_ui(is_boot=False)
        report["ok"] = True
    except BaseException:
        report["error"] = traceback.format_exc()
    finally:
        write_report()
        api._close_translucent_windows()
        window.destroy()


try:
    webview.start(run, private_mode=True)
except BaseException:
    report["error"] = (report.get("error") or "") + traceback.format_exc()
    write_report()
finally:
    if api._httpd is not None:
        api._stop_server_for_update()
    session.mark_closed()
