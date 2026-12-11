"""Tests for the shared initial pyramidal cache Shading Correction prompt and boot/shell wiring."""

from __future__ import annotations

import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from node_host import NODE, run_node
from test_theme_materials_js import run as run_material_check

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "nd2wsi" / "static"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


class _DomSummary(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.ids: list[str] = []
        self.scripts: list[tuple[str | None, str]] = []
        self._in_script = False
        self._script_src: str | None = None
        self._script_buf: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attr_map = dict(attrs)
        if "id" in attr_map and attr_map["id"]:
            self.ids.append(attr_map["id"])
        if tag == "script":
            self._in_script = True
            self._script_src = attr_map.get("src")
            self._script_buf = []

    def handle_data(self, data: str):
        if self._in_script:
            self._script_buf.append(data)

    def handle_endtag(self, tag: str):
        if tag == "script" and self._in_script:
            self.scripts.append((self._script_src, "".join(self._script_buf)))
            self._in_script = False
            self._script_src = None
            self._script_buf = []


def test_static_markup_and_script_order_contracts():
    for js_name in ("initial-shading-prompt-v1.js", "shell-v1.js"):
        proc = subprocess.run(
            [NODE, "--check", str(STATIC / js_name)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    partial_html = (STATIC / "initial-shading-prompt.html").read_text(encoding="utf-8")
    partial = _DomSummary(partial_html)
    for expected_id in (
        "initial-shading-prompt",
        "initial-shading-prompt-title",
        "initial-shading-prompt-count",
        "initial-shading-prompt-close",
        "initial-shading-prompt-file",
        "initial-shading-prompt-body",
        "initial-shading-prompt-estimate",
        "initial-shading-prompt-no",
        "initial-shading-prompt-yes",
    ):
        assert partial.ids.count(expected_id) == 1

    boot_html = (STATIC / "boot.html").read_text(encoding="utf-8")
    boot = _DomSummary(boot_html)
    assert "initial-shading-prompt" not in boot.ids
    assert boot.scripts and boot.scripts[0][0] is None and boot.scripts[0][1].strip()

    shell_html = (STATIC / "shell.html").read_text(encoding="utf-8")
    shell = _DomSummary(shell_html)
    assert shell.ids.count("initial-shading-prompt") == 1
    assert shell.ids.count("shading-confirm") == 1
    assert 'href="static/initial-shading-prompt-v1.css"' in shell_html
    assert (
        shell_html.index('href="static/materials-v1.css"')
        < shell_html.index('href="static/initial-shading-prompt-v1.css"')
    )
    assert (
        shell_html.index('id="initial-shading-prompt"')
        < shell_html.index('src="static/initial-shading-prompt-v1.js"')
        < shell_html.index('src="static/shell-v1.js"')
    )


@pytest.mark.parametrize("light", [False, True])
def test_prompt_surface_backdrop_and_buttons_match_theme_tokens(light: bool):
    run_material_check(
        r"""
const css = read('initial-shading-prompt-v1.css');
const tokens = theme(spec.light);
const dialog = themedDeclarations(css, '#initial-shading-prompt', spec.light);
assert.equal(dialog.background, 'var(--material-popover)');
assert.equal(dialog['box-shadow'], 'var(--material-popover-shadow)');
assert.equal(dialog['backdrop-filter'], 'var(--material-popover-filter)');
assert.equal(dialog['border-radius'], 'var(--panel-radius)');
assert.equal(dialog.border, '1px solid var(--hairline)');
assert.equal(dialog.color, 'var(--label)');

const backdropRule = rules(css).find(r => r.selectors.includes(
  spec.light ? ':root.light #initial-shading-prompt::backdrop' : '#initial-shading-prompt::backdrop'
));
assert.ok(backdropRule, 'missing ::backdrop rule');
assert.ok(backdropRule.declarations.background.includes('var(--material-scrim'));

const rgbHex = value => value.match(/^#([\da-f]{2})([\da-f]{2})([\da-f]{2})$/i).slice(1).map(p => parseInt(p, 16));
for (const [state, token] of [['default', '--primary-fill'], ['hover', '--primary-hover'], ['active', '--primary-pressed']]) {
  const yes = controlStyle(css, ['.initial-shading-prompt-actions button', '#initial-shading-prompt-yes'], state, spec.light);
  assert.equal(yes.background, `var(${token})`);
  assert.equal(yes.color, 'var(--primary-ink)');
  assert.equal(yes['border-radius'], 'var(--control-radius)');
  assert.equal(yes['min-height'], 'var(--control-height)');
  assert.equal(yes['box-shadow'], state === 'active' ? 'none' : 'var(--control-shadow)');
  assert.ok(contrastRatio(rgbHex(resolve(yes.background, tokens)), rgbHex(resolve(yes.color, tokens))) >= 4.5);
}

for (const [state, token] of [['default', '--material-button'], ['hover', '--material-button-hover'], ['active', '--material-button-pressed']]) {
  const no = controlStyle(css, ['.initial-shading-prompt-actions button', '#initial-shading-prompt-no'], state, spec.light);
  assert.equal(no.background, `var(${token})`);
  assert.equal(no.color, 'var(--label)');
  assert.equal(no['border-radius'], 'var(--control-radius)');
  assert.equal(no['min-height'], 'var(--control-height)');
  const fill = rgba(resolve(no.background, tokens));
  const ink = rgba(resolve(no.color, tokens));
  const bg = resolve(tokens['--material-popover'], tokens);
  for (const underlying of [[0, 0, 0], [255, 255, 255]]) {
    for (const surface of paintedBackgrounds(bg, underlying)) {
      const btnBg = over(fill, surface);
      assert.ok(contrastRatio(over(ink, btnBg), btnBg) >= 4.5);
    }
  }
}
""",
        {"light": light},
    )


def test_prompt_component_handles_choices_dismissal_dedup_and_queue_serialization():
    script = r"""
const path = require('node:path');
const assert = require('node:assert/strict');
const Prompt = require(path.join(process.argv[1], 'initial-shading-prompt-v1.js'));

function makeDom() {
  const byId = new Map();
  const makeNode = (tag, id = '') => {
    const handlers = {};
    const node = {
      tag, id, open: false, hidden: false, textContent: '', className: '', type: '', isConnected: true,
      children: [], attrs: {}, handlers,
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      append(...xs) { this.children.push(...xs); },
      addEventListener(k, fn) { if (!handlers[k]) handlers[k] = []; handlers[k].push(fn); },
      dispatch(k, ev = {}) {
        const event = { target: this, defaultPrevented: false, propagated: true,
          preventDefault() { this.defaultPrevented = true; },
          stopPropagation() { this.propagated = false; }, ...ev };
        for (const fn of handlers[k] || []) fn(event);
        return event;
      },
      showModal() { this.open = true; },
      close() { this.open = false; this.dispatch('close'); },
      focus() { doc.activeElement = this; },
      getBoundingClientRect: () => ({ left: 100, right: 480, top: 100, bottom: 320 }),
      querySelector(sel) { return sel.startsWith('#') ? byId.get(sel.slice(1)) : null; },
    };
    if (id) byId.set(id, node);
    return node;
  };
  for (const [id, tag] of [
    ['initial-shading-prompt', 'dialog'],
    ['initial-shading-prompt-title', 'h2'],
    ['initial-shading-prompt-count', 'span'],
    ['initial-shading-prompt-close', 'button'],
    ['initial-shading-prompt-file', 'div'],
    ['initial-shading-prompt-body', 'p'],
    ['initial-shading-prompt-estimate', 'p'],
    ['initial-shading-prompt-no', 'button'],
    ['initial-shading-prompt-yes', 'button'],
  ]) makeNode(tag, id);
  const trigger = makeNode('button', 'trigger');
  const doc = {
    activeElement: trigger,
    body: makeNode('body'),
    getElementById: id => byId.get(id) || null,
    createElement: tag => makeNode(tag),
  };
  return { doc, byId, trigger };
}

(async () => {
  const { doc, byId, trigger } = makeDom();
  const mgr = Prompt.createPromptManager();
  const dialog = byId.get('initial-shading-prompt');
  const yes = byId.get('initial-shading-prompt-yes');
  const no = byId.get('initial-shading-prompt-no');
  const closeBtn = byId.get('initial-shading-prompt-close');
  const countEl = byId.get('initial-shading-prompt-count');
  const fileEl = byId.get('initial-shading-prompt-file');
  const estEl = byId.get('initial-shading-prompt-estimate');

  // 1. Multi-file batch: skips ineligible/cached, deduplicates resolved_path, shows 1 of 2 / 2 of 2
  const items = [
    { path: '/data/cached.nd2', resolved_path: '/data/cached.nd2', name: 'cached.nd2', eligible: false, estimated_seconds: null },
    { path: '/data/first.nd2', resolved_path: '/data/first.nd2', name: 'first.nd2', eligible: true, estimated_seconds: 120 },
    { path: '/data/./first.nd2', resolved_path: '/data/first.nd2', name: 'first.nd2', eligible: true, estimated_seconds: 120 },
    { path: '/data/plate.nd2', resolved_path: '/data/plate.nd2', name: 'plate.nd2', eligible: false, estimated_seconds: null },
    { path: '/data/second.nd2', resolved_path: '/data/second.nd2', name: 'second.nd2', eligible: true, estimated_seconds: null },
  ];
  const batchPromise = mgr.resolveChoices(items, { doc });
  await Promise.resolve();
  assert.equal(dialog.open, true);
  assert.equal(fileEl.textContent, 'first.nd2');
  assert.equal(countEl.hidden, false);
  assert.equal(countEl.textContent, 'File 1 of 2');
  assert.equal(estEl.hidden, false);
  assert.equal(estEl.textContent, 'Est. time: about 2 min');
  const yesClick = yes.dispatch('click');
  assert.equal(yesClick.propagated, false);
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(dialog.open, true);
  assert.equal(fileEl.textContent, 'second.nd2');
  assert.equal(countEl.textContent, 'File 2 of 2');
  assert.equal(estEl.hidden, true);
  // Click inside dialog bounds does NOT dismiss
  dialog.dispatch('click', { target: dialog, clientX: 200, clientY: 200 });
  assert.equal(dialog.open, true);
  // Click No for second file
  no.dispatch('click');
  const res = await batchPromise;
  assert.equal(res.promptedCount, 2);
  assert.deepEqual(res.choices, { '/data/first.nd2': true, '/data/second.nd2': false });
  assert.deepEqual(res.ordered, [false, true, true, false, false]);
  assert.equal(doc.activeElement, trigger);

  // 2. Dismissal paths: Esc (cancel), close (x), backdrop click outside rect -> all resolve false
  for (const triggerDismiss of [
    () => {
      const ev = dialog.dispatch('cancel');
      assert.equal(ev.defaultPrevented, true);
    },
    () => closeBtn.dispatch('click'),
    () => dialog.dispatch('click', { target: dialog, clientX: 10, clientY: 10 }),
  ]) {
    const p = mgr.resolveChoices([{ path: '/data/x.nd2', resolved_path: '/data/x.nd2', name: 'x.nd2', eligible: true }], { doc });
    await Promise.resolve();
    assert.equal(dialog.open, true);
    assert.equal(countEl.hidden, true);
    triggerDismiss();
    const out = await p;
    assert.deepEqual(out.choices, { '/data/x.nd2': false });
    assert.deepEqual(out.ordered, [false]);
  }

  // 3. Overlapping batches serialize on queue without colliding
  const events = [];
  const p1 = mgr.resolveChoices([{ path: '/a.nd2', resolved_path: '/a.nd2', name: 'a.nd2', eligible: true }], { doc });
  const p2 = mgr.resolveChoices([{ path: '/b.nd2', resolved_path: '/b.nd2', name: 'b.nd2', eligible: true }], { doc });
  await Promise.resolve();
  events.push(fileEl.textContent);
  yes.dispatch('click');
  const r1 = await p1;
  await Promise.resolve();
  await Promise.resolve();
  events.push(fileEl.textContent);
  no.dispatch('click');
  const r2 = await p2;
  assert.deepEqual(events, ['a.nd2', 'b.nd2']);
  assert.deepEqual(r1.choices, { '/a.nd2': true });
  assert.deepEqual(r2.choices, { '/b.nd2': false });

  // 4. Lazy dialog creation fallback when partial markup wasn't pre-inserted
  const bareById = new Map();
  const bareNode = (tag) => {
    const h = {};
    return {
      tag, id: '', open: false, hidden: false, textContent: '', children: [],
      setAttribute() {},
      append(...xs) {
        for (const x of xs) {
          this.children.push(x);
          if (x?.id) bareById.set(x.id, x);
        }
      },
      addEventListener(k, fn) { (h[k] = h[k] || []).push(fn); },
      dispatch(k) { for (const fn of h[k] || []) fn({ target: this, preventDefault() {}, stopPropagation() {} }); },
      showModal() { this.open = true; },
      close() { this.open = false; this.dispatch('close'); },
      focus() {},
    };
  };
  const bareDoc = {
    body: bareNode('body'),
    getElementById: id => bareById.get(id) || null,
    createElement: tag => bareNode(tag),
  };
  const lazyPromise = mgr.resolveChoices([{ path: '/lazy.nd2', resolved_path: '/lazy.nd2', name: 'lazy.nd2', eligible: true }], { doc: bareDoc });
  await Promise.resolve();
  assert.equal(bareById.get('initial-shading-prompt').open, true);
  bareById.get('initial-shading-prompt-yes').dispatch('click');
  const lazyRes = await lazyPromise;
  assert.deepEqual(lazyRes.choices, { '/lazy.nd2': true });

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch(e => { console.error(e); process.exit(1); });
"""
    res = run_node(script, STATIC, check=True)
    assert json.loads(res.stdout) == {"ok": True}


def test_async_close_macrotask_does_not_dismiss_next_prompt_in_batch():
    script = r"""
const path = require('node:path');
const assert = require('node:assert/strict');
const Prompt = require(path.join(process.argv[1], 'initial-shading-prompt-v1.js'));

function makeAsyncCloseDom() {
  const byId = new Map();
  const makeNode = (tag, id = '') => {
    const handlers = {};
    const node = {
      tag, id, open: false, hidden: false, textContent: '', children: [],
      setAttribute() {},
      append(...xs) { this.children.push(...xs); },
      addEventListener(k, fn) { (handlers[k] = handlers[k] || []).push(fn); },
      dispatch(k, ev = {}) {
        const event = { target: this, preventDefault() {}, stopPropagation() {}, ...ev };
        for (const fn of handlers[k] || []) fn(event);
      },
      showModal() { this.open = true; },
      close() {
        this.open = false;
        // Simulate real browser/WKWebView HTMLDialogElement.close() queuing 'close' on the macrotask queue.
        setTimeout(() => this.dispatch('close'), 0);
      },
      focus() {},
    };
    if (id) byId.set(id, node);
    return node;
  };
  for (const [id, tag] of [
    ['initial-shading-prompt', 'dialog'],
    ['initial-shading-prompt-title', 'h2'],
    ['initial-shading-prompt-count', 'span'],
    ['initial-shading-prompt-close', 'button'],
    ['initial-shading-prompt-file', 'div'],
    ['initial-shading-prompt-body', 'p'],
    ['initial-shading-prompt-estimate', 'p'],
    ['initial-shading-prompt-no', 'button'],
    ['initial-shading-prompt-yes', 'button'],
  ]) makeNode(tag, id);
  return {
    doc: {
      body: makeNode('body'),
      getElementById: id => byId.get(id) || null,
      createElement: tag => makeNode(tag),
    },
    byId,
  };
}

const macroTick = () => new Promise(resolve => setTimeout(resolve, 10));

(async () => {
  const { doc, byId } = makeAsyncCloseDom();
  const mgr = Prompt.createPromptManager();
  const dialog = byId.get('initial-shading-prompt');
  const yes = byId.get('initial-shading-prompt-yes');
  const no = byId.get('initial-shading-prompt-no');
  const fileEl = byId.get('initial-shading-prompt-file');

  const items = [
    { path: '/batch/file1.nd2', resolved_path: '/batch/file1.nd2', name: 'file1.nd2', eligible: true },
    { path: '/batch/file2.nd2', resolved_path: '/batch/file2.nd2', name: 'file2.nd2', eligible: true },
  ];

  // Case 1: [Yes, Yes] across async close macrotask
  const pYesYes = mgr.resolveChoices(items, { doc });
  await Promise.resolve();
  assert.equal(dialog.open, true);
  assert.equal(fileEl.textContent, 'file1.nd2');
  yes.dispatch('click');
  // Let File 1's queued 'close' macrotask execute AFTER File 2 has called showModal()
  await macroTick();
  assert.equal(dialog.open, true);
  assert.equal(fileEl.textContent, 'file2.nd2');
  yes.dispatch('click');
  const resYesYes = await pYesYes;
  await macroTick();
  assert.deepEqual(resYesYes.choices, { '/batch/file1.nd2': true, '/batch/file2.nd2': true });

  // Case 2: [Yes, No] across async close macrotask
  const pYesNo = mgr.resolveChoices(items, { doc });
  await Promise.resolve();
  assert.equal(dialog.open, true);
  assert.equal(fileEl.textContent, 'file1.nd2');
  yes.dispatch('click');
  await macroTick();
  assert.equal(dialog.open, true);
  assert.equal(fileEl.textContent, 'file2.nd2');
  no.dispatch('click');
  const resYesNo = await pYesNo;
  await macroTick();
  assert.deepEqual(resYesNo.choices, { '/batch/file1.nd2': true, '/batch/file2.nd2': false });

  // Case 3: external dialog.close() still settles active prompt as false
  const pExternal = mgr.resolveChoices([items[0]], { doc });
  await Promise.resolve();
  assert.equal(dialog.open, true);
  dialog.close();
  const resExternal = await pExternal;
  assert.deepEqual(resExternal.choices, { '/batch/file1.nd2': false });

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch(e => { console.error(e); process.exit(1); });
"""
    res = run_node(script, STATIC, check=True)
    assert json.loads(res.stdout) == {"ok": True}


def test_boot_html_prompt_gating_reentrancy_recent_and_smoke_bypass():
    boot_html = (STATIC / "boot.html").read_text(encoding="utf-8")
    code = re.search(r"<script>([\s\S]*?)</script>", boot_html).group(1)

    harness = r"""
const fs = require('node:fs');
const path = require('node:path');
const vm = require('vm');
const assert = require('node:assert/strict');
const Prompt = require(path.join(process.argv[1], 'initial-shading-prompt-v1.js'));
const code = process.argv[2];

function makeBootEnv(opts = {}) {
  const nodes = new Map();
  const makeNode = (id = '') => {
    const handlers = {};
    const node = {
      id, hidden: id === 'recent-files', disabled: false, textContent: '', title: '', value: '',
      dataset: {}, style: {}, children: [], handlers,
      classList: { add() {}, remove() {} },
      append(...xs) { this.children.push(...xs); },
      replaceChildren(...xs) { this.children = [...xs]; },
      addEventListener(k, fn) { (handlers[k] = handlers[k] || []).push(fn); },
      dispatch(k, ev = {}) { for (const fn of handlers[k] || []) fn({ stopPropagation() {}, ...ev }); },
    };
    if (id) nodes.set(id, node);
    return node;
  };
  for (const id of ['drop', 'status', 'bar', 'fill', 'pct', 'update', 'recent-files', 'recent-list']) makeNode(id);

  const openCalls = [];
  const fetchCalls = [];
  const replacedUrls = [];
  const winHandlers = {};
  const promptMock = opts.disablePrompt ? undefined : {
    resolveChoices: async (items) => {
      promptMock.seen.push(items);
      if (opts.onPrompt) return await opts.onPrompt(items);
      const choices = {};
      for (const it of items) if (it.eligible) choices[it.resolved_path || it.path] = true;
      return { choices, ordered: items.map(it => Boolean(it.eligible)), promptedCount: items.filter(it => it.eligible).length };
    },
    seen: [],
  };

  const api = opts.noBridge ? undefined : {
    pick_paths: opts.pick_paths,
    inspect_open_paths: opts.inspect_open_paths,
    take_initial_paths: opts.take_initial_paths,
    window_context: opts.window_context,
    open_slide: async () => { openCalls.push(['open_slide']); return '/s/legacy/'; },
    open_paths: async (paths, shadowChoices) => {
      openCalls.push(shadowChoices !== undefined ? [paths, shadowChoices] : [paths]);
      if (opts.onOpenPaths) return await opts.onOpenPaths(paths, shadowChoices);
      return '/s/opened/';
    },
    pending: async () => false,
    recent_files: async () => ({ ok: true, items: [] }),
    update_status: async () => ({ available: false, mode: 'sparkle' }),
    status: async () => '',
    progress: async () => -1,
  };

  const win = {
    Nd2InitialShadingPrompt: promptMock,
    pywebview: api ? { api } : undefined,
    addEventListener(k, fn) { (winHandlers[k] = winHandlers[k] || []).push(fn); },
    dispatch(k) { for (const fn of winHandlers[k] || []) fn({}); },
  };
  const ctx = vm.createContext({
    document: {
      getElementById: id => nodes.get(id) || null,
      createElement: tag => makeNode(tag),
      addEventListener() {},
    },
    window: win,
    pywebview: win.pywebview,
    location: { pathname: '/', replace: url => replacedUrls.push(url) },
    fetch: async (url, init = {}) => {
      fetchCalls.push({ url, body: init.body ? JSON.parse(init.body) : null });
      if (url.endsWith('/api/recent-files')) return { ok: false, status: 404 };
      if (url.endsWith('/api/open/preflight')) {
        return {
          ok: true,
          json: async () => ({
            items: [{ path: init.body ? JSON.parse(init.body).paths[0] : '', resolved_path: '/canon/rec.nd2', name: 'rec.nd2', eligible: opts.recentEligible !== false, estimated_seconds: 60 }],
          }),
        };
      }
      if (url.endsWith('/api/open')) {
        return { ok: true, json: async () => ({ sid: 'rec1', url: '/s/rec1/' }) };
      }
      return { ok: false, status: 404 };
    },
    setInterval: () => 1, clearInterval() {}, setTimeout() {}, Promise, JSON, Array, Object, String, Boolean,
  });
  ctx.window.window = ctx.window;
  vm.runInContext(code, ctx);
  return { ctx, nodes, win, openCalls, fetchCalls, replacedUrls, promptMock };
}

(async () => {
  const flush = async (n = 20) => { for (let i = 0; i < n; i++) await Promise.resolve(); };

  // 1. Click #drop -> pick_paths -> prompt Yes -> open_paths(paths, shadow_choices) + ignore re-entrant #drop clicks and queue drops
  let resolvePick, resolvePrompt, promptCalls = 0;
  const e1 = makeBootEnv({
    pick_paths: () => new Promise(r => { resolvePick = r; }),
    inspect_open_paths: async paths => paths.map(p => ({ path: p, resolved_path: p, name: path.basename(p), eligible: p.endsWith('.nd2'), estimated_seconds: 90 })),
    onPrompt: items => {
      promptCalls += 1;
      const choices = {};
      for (const it of items) if (it.eligible) choices[it.resolved_path || it.path] = true;
      const out = { choices, ordered: items.map(it => Boolean(it.eligible)), promptedCount: Object.keys(choices).length };
      if (promptCalls === 1) return new Promise(r => { resolvePrompt = () => r(out); });
      return Promise.resolve(out);
    },
  });
  e1.nodes.get('drop').dispatch('click');
  e1.nodes.get('drop').dispatch('click'); // ignored while picking
  e1.win.__pydrop_multi(['/queued.nd2']); // queued while picking
  resolvePick(['/a.nd2', '/b.svs']);
  await flush();
  // Now prompting is active: #drop click ignored and another drop queues
  e1.nodes.get('drop').dispatch('click');
  e1.win.__pydrop_multi(['/queued2.nd2']);
  assert.equal(e1.openCalls.length, 0);
  resolvePrompt();
  await flush(40);
  assert.deepEqual(JSON.parse(JSON.stringify(e1.openCalls)), [
    [['/a.nd2', '/b.svs'], { '/a.nd2': true }],
    [['/queued.nd2', '/queued2.nd2'], { '/queued.nd2': true, '/queued2.nd2': true }],
  ]);
  assert.deepEqual(e1.replacedUrls, ['/s/opened/']);

  // 2. When user clicks No (all choices false), open_paths receives NO shadow_choices arg
  const e2 = makeBootEnv({
    pick_paths: async () => ['/no.nd2'],
    inspect_open_paths: async () => [{ path: '/no.nd2', resolved_path: '/no.nd2', name: 'no.nd2', eligible: true }],
    onPrompt: async () => ({ choices: { '/no.nd2': false }, ordered: [false], promptedCount: 1 }),
  });
  e2.nodes.get('drop').dispatch('click');
  await flush();
  assert.deepEqual(JSON.parse(JSON.stringify(e2.openCalls)), [[['/no.nd2']]]);

  // 3. Browser-mode openRecentPath routes through /api/open/preflight and passes shadow_correction: true on Yes
  const e3 = makeBootEnv({ noBridge: true, recentEligible: true });
  e3.ctx.openRecentPath('/raw/rec.nd2');
  await flush();
  const opens3 = e3.fetchCalls.filter(c => c.url !== '/api/recent-files');
  assert.deepEqual(JSON.parse(JSON.stringify(opens3)), [
    { url: '/api/open/preflight', body: { paths: ['/raw/rec.nd2'] } },
    { url: '/api/open', body: { path: '/raw/rec.nd2', shadow_correction: true } },
  ]);
  assert.deepEqual(e3.replacedUrls, ['/s/rec1/']);

  // 4. take_initial_paths with prompt: false (--gui-smoke / agent) opens without prompting
  const e4 = makeBootEnv({
    take_initial_paths: async () => ({ paths: ['/smoke.nd2'], prompt: false }),
    inspect_open_paths: async () => { throw new Error('must not inspect during gui-smoke'); },
  });
  e4.win.dispatch('pywebviewready');
  await flush();
  assert.equal(e4.promptMock.seen.length, 0);
  assert.deepEqual(JSON.parse(JSON.stringify(e4.openCalls)), [[['/smoke.nd2']]]);

  // 5. take_initial_paths with prompt: true (User launch) prompts
  const e5 = makeBootEnv({
    take_initial_paths: async () => ({ paths: ['/user.nd2'], prompt: true }),
    inspect_open_paths: async paths => [{ path: paths[0], resolved_path: '/user.nd2', name: 'user.nd2', eligible: true }],
  });
  e5.win.dispatch('pywebviewready');
  await flush();
  assert.equal(e5.promptMock.seen.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(e5.openCalls)), [[['/user.nd2'], { '/user.nd2': true }]]);

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch(e => { console.error(e); process.exit(1); });
"""
    res = run_node(harness, STATIC, code, check=True)
    assert json.loads(res.stdout) == {"ok": True}


def test_shell_open_many_preflight_dedup_keydown_and_gesture_blockers():
    script = r"""
const fs = require('node:fs');
const path = require('node:path');
const vm = require('vm');
const assert = require('node:assert/strict');
const shell = fs.readFileSync(path.join(process.argv[1], 'shell-v1.js'), 'utf8');

const slice = (a, b) => shell.slice(shell.indexOf(a), shell.indexOf(b, shell.indexOf(a)));
const openSection = slice('function openMany(', 'let tabClosePending =');

const fetches = [];
const openedPayloads = [];
let dialogOpen = false;
const promptedBatches = [];

const ctx = vm.createContext({
  quitTornDown: false,
  busyTabs: [],
  busyTab: null,
  busyTimer: null,
  render() {},
  updateBusyTabNode() { return false; },
  showError(msg) { throw new Error('unexpected error: ' + msg); },
  refresh: async () => {},
  document: {},
  window: {
    Nd2InitialShadingPrompt: {
      canonicalKey: item => item.resolved_path || item.path,
      resolveChoices: async (items) => {
        promptedBatches.push(items);
        return {
          choices: { '/canon/a.nd2': true, '/canon/c.nd2': false },
          ordered: [true, true, false, false],
          promptedCount: 2,
        };
      },
    },
  },
  fetch: async (url, opts = {}) => {
    const body = opts.body ? JSON.parse(opts.body) : null;
    fetches.push({ url, body });
    if (url === 'api/open/preflight') {
      return {
        ok: true,
        json: async () => ({
          items: [
            { path: '/dir/a.nd2', resolved_path: '/canon/a.nd2', name: 'a.nd2', eligible: true, estimated_seconds: 60 },
            { path: '/dir/./a.nd2', resolved_path: '/canon/a.nd2', name: 'a.nd2', eligible: true, estimated_seconds: 60 },
            { path: '/dir/cached.nd2', resolved_path: '/canon/cached.nd2', name: 'cached.nd2', eligible: false },
            { path: '/dir/c.nd2', resolved_path: '/canon/c.nd2', name: 'c.nd2', eligible: true, estimated_seconds: 90 },
          ],
        }),
      };
    }
    if (url === 'api/open') {
      openedPayloads.push(body);
      return { ok: true, json: async () => ({ sid: 's' + openedPayloads.length }) };
    }
    return { ok: true, json: async () => ({}) };
  },
  Math, String, Array, Object, Promise, JSON, setInterval: () => 1, clearInterval() {},
});

vm.runInContext(openSection, ctx);

(async () => {
  await ctx.openMany(['/dir/a.nd2', '/dir/./a.nd2', '/dir/cached.nd2', '/dir/c.nd2']);
  assert.equal(promptedBatches.length, 1);
  assert.equal(fetches[0].url, 'api/open/preflight');
  assert.deepEqual(JSON.parse(JSON.stringify(openedPayloads.map(p => ({ path: p.path, shadow_correction: p.shadow_correction ?? null })))), [
    { path: '/dir/a.nd2', shadow_correction: true },
    { path: '/dir/./a.nd2', shadow_correction: true },
    { path: '/dir/cached.nd2', shadow_correction: null },
    { path: '/dir/c.nd2', shadow_correction: null },
  ]);

  // Verify shell-v1.js includes initial-shading-prompt in both keydown guards, gesture blockers, and browser newtab prompt
  assert.ok(shell.includes('if ($("initial-shading-prompt")?.open) return;'));
  const keydownGuardCount = shell.split('if ($("initial-shading-prompt")?.open) return;').length - 1;
  assert.equal(keydownGuardCount, 2);
  assert.ok(shell.includes('$("initial-shading-prompt")?.open) scopes = []'));
  assert.ok(shell.includes('"initial-shading-prompt"'));
  assert.ok(shell.includes('if (path?.trim()) openMany([path.trim()]);'));

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch(e => { console.error(e); process.exit(1); });
"""
    res = run_node(script, STATIC, check=True)
    assert json.loads(res.stdout) == {"ok": True}
