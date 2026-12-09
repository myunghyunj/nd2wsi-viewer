/* Shared initial pyramidal cache Shading Correction prompt and batch queue. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Nd2InitialShadingPrompt = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const DIALOG_ID = "initial-shading-prompt";
  const PICKER_ID = "initial-shading-algorithm-picker";
  const DEFAULT_ALGORITHM = "qhd_2d_affine";
  const ALGORITHMS = Object.freeze([
    Object.freeze({
      id: "qhd_2d_affine",
      short_label: "1 · 2D Quadrature Phase + Dark Offset",
      description:
        "Tracks local stage tilt/backlash and 2D tile seams with sCMOS dark-pedestal restoration, 32-px sinc deconvolution, and C2 splines.",
      recommended: true,
    }),
    Object.freeze({
      id: "basic_2d_modulated",
      short_label: "2 · 2D Virtual-Tile BaSiC + Envelope",
      description:
        "Non-parametric 2D DCT flat-field and dark-field tile profile (Peng et al. BaSiC) with phase alignment and C2 spatial modulation.",
      recommended: false,
    }),
    Object.freeze({
      id: "variational_log_gsr",
      short_label: "3 · Variational Log-GSR / VSNR",
      description:
        "Local primal-dual directional log-shading decomposition (Escande/Rottmayer) for irregular, aperiodic, or drifting bands.",
      recommended: false,
    }),
  ]);
  const VALID_ALGORITHM_IDS = new Set(ALGORITHMS.map((item) => item.id));
  const BODY_TEXT =
    "Generate the initial pyramidal cache with Shading Correction applied? " +
    "Original pixel measurements stay unchanged. If no valid shading pattern is detected, " +
    "a regular pyramid will be generated automatically.";

  function canonicalKey(itemOrPath) {
    if (typeof itemOrPath === "string") return itemOrPath;
    if (!itemOrPath || typeof itemOrPath !== "object") return "";
    if (typeof itemOrPath.resolved_path === "string" && itemOrPath.resolved_path) {
      return itemOrPath.resolved_path;
    }
    if (typeof itemOrPath.path === "string" && itemOrPath.path) {
      return itemOrPath.path;
    }
    return "";
  }

  function displayName(item) {
    if (item && typeof item.name === "string" && item.name) return item.name;
    const raw = canonicalKey(item);
    return raw ? String(raw).split(/[\\/]/).pop() || raw : "Slide";
  }

  function estimateLabel(seconds) {
    if (seconds === null || seconds === undefined || !Number.isFinite(Number(seconds)) || Number(seconds) < 0) {
      return "";
    }
    return "Est. time: about " + Math.max(1, Math.ceil(Number(seconds) / 60)) + " min";
  }

  function renderPicker(pickerEl, doc, selectedId, onSelect) {
    if (!pickerEl || !doc || typeof doc.createElement !== "function" || typeof pickerEl.append !== "function") {
      return false;
    }
    if (typeof pickerEl.replaceChildren === "function") pickerEl.replaceChildren();
    else if (Array.isArray(pickerEl.children)) pickerEl.children.length = 0;

    for (const alg of ALGORITHMS) {
      const checked = alg.id === selectedId;
      const btn = doc.createElement("button");
      btn.type = "button";
      btn.className = "shading-alg-option" + (checked ? " is-selected" : "");
      if (!btn.dataset) btn.dataset = {};
      btn.dataset.algorithm = alg.id;
      btn.setAttribute?.("role", "radio");
      btn.setAttribute?.("aria-checked", String(checked));

      const dot = doc.createElement("span");
      dot.className = "shading-alg-radio";
      dot.setAttribute?.("aria-hidden", "true");

      const content = doc.createElement("span");
      content.className = "shading-alg-content";

      const head = doc.createElement("span");
      head.className = "shading-alg-head";

      const title = doc.createElement("span");
      title.className = "shading-alg-title";
      title.textContent = alg.short_label;
      head.append(title);

      if (alg.recommended) {
        const badge = doc.createElement("span");
        badge.className = "shading-alg-badge recommended";
        badge.textContent = "Recommended";
        head.append(badge);
      }

      const desc = doc.createElement("span");
      desc.className = "shading-alg-desc";
      desc.textContent = alg.description;

      content.append(head, desc);
      btn.append(dot, content);
      btn.addEventListener("click", (ev) => {
        ev?.stopPropagation?.();
        onSelect(alg.id);
      });
      pickerEl.append(btn);
    }
    return true;
  }

  function createDialogDom(doc) {
    if (!doc || typeof doc.createElement !== "function" || !doc.body?.append) return null;
    const dialog = doc.createElement("dialog");
    dialog.id = DIALOG_ID;
    dialog.setAttribute?.("aria-labelledby", "initial-shading-prompt-title");
    dialog.setAttribute?.("aria-describedby", "initial-shading-prompt-body initial-shading-prompt-estimate");

    const head = doc.createElement("div");
    head.className = "initial-shading-prompt-head";

    const heading = doc.createElement("div");
    heading.className = "initial-shading-prompt-heading";

    const title = doc.createElement("h2");
    title.id = "initial-shading-prompt-title";
    title.textContent = "Shading Correction";

    const count = doc.createElement("span");
    count.id = "initial-shading-prompt-count";
    count.hidden = true;

    heading.append(title, count);

    const closeBtn = doc.createElement("button");
    closeBtn.id = "initial-shading-prompt-close";
    closeBtn.type = "button";
    closeBtn.setAttribute?.("aria-label", "Close");
    closeBtn.textContent = "×";

    head.append(heading, closeBtn);

    const fileEl = doc.createElement("div");
    fileEl.id = "initial-shading-prompt-file";

    const bodyEl = doc.createElement("p");
    bodyEl.id = "initial-shading-prompt-body";
    bodyEl.textContent = BODY_TEXT;

    const pickerEl = doc.createElement("div");
    pickerEl.id = PICKER_ID;
    pickerEl.className = "shading-algorithm-picker";
    pickerEl.setAttribute?.("role", "radiogroup");
    pickerEl.setAttribute?.("aria-label", "Shading Correction algorithm");

    const estimateEl = doc.createElement("p");
    estimateEl.id = "initial-shading-prompt-estimate";
    estimateEl.hidden = true;

    const actions = doc.createElement("div");
    actions.className = "initial-shading-prompt-actions";

    const noBtn = doc.createElement("button");
    noBtn.id = "initial-shading-prompt-no";
    noBtn.type = "button";
    noBtn.textContent = "No";

    const yesBtn = doc.createElement("button");
    yesBtn.id = "initial-shading-prompt-yes";
    yesBtn.type = "button";
    yesBtn.textContent = "Yes";

    actions.append(noBtn, yesBtn);
    dialog.append(head, fileEl, bodyEl, pickerEl, estimateEl, actions);
    doc.body.append(dialog);
    return dialog;
  }

  function createPromptManager() {
    let queueTail = Promise.resolve();
    let currentAlgorithm = DEFAULT_ALGORITHM;
    const wiredDialogs = new WeakSet();
    const states = new WeakMap();

    function setAlgorithm(algId) {
      if (typeof algId === "string" && VALID_ALGORITHM_IDS.has(algId)) {
        currentAlgorithm = algId;
      }
      return currentAlgorithm;
    }

    function getSelectedAlgorithm() {
      return currentAlgorithm;
    }

    function getElements(doc) {
      if (!doc || typeof doc.getElementById !== "function") return null;
      let dialog = doc.getElementById(DIALOG_ID);
      if (!dialog) dialog = createDialogDom(doc);
      if (!dialog) return null;
      const byId = (id) => doc.getElementById(id) || dialog.querySelector?.("#" + id) || null;
      const noBtn = byId("initial-shading-prompt-no");
      const yesBtn = byId("initial-shading-prompt-yes");
      const closeBtn = byId("initial-shading-prompt-close");
      const fileEl = byId("initial-shading-prompt-file");
      const countEl = byId("initial-shading-prompt-count");
      const estimateEl = byId("initial-shading-prompt-estimate");
      const pickerEl = byId(PICKER_ID);
      if (!noBtn || !yesBtn || !fileEl) return null;
      return { dialog, noBtn, yesBtn, closeBtn, fileEl, countEl, estimateEl, pickerEl };
    }

    function settleDialog(dialog, choice) {
      const entry = states.get(dialog);
      if (!entry || entry.settled) return;
      entry.settled = true;
      states.delete(dialog);
      if (dialog.open) {
        if (typeof dialog.close === "function") dialog.close();
        else dialog.open = false;
      }
      const prev = entry.previousFocus;
      if (prev && typeof prev.focus === "function" && prev.isConnected !== false) {
        try {
          prev.focus({ preventScroll: true });
        } catch (_) {
          // Ignore focus restoration errors on detached elements.
        }
      }
      entry.resolve(choice === true);
    }

    function ensureWired(els) {
      const { dialog, noBtn, yesBtn, closeBtn } = els;
      if (wiredDialogs.has(dialog)) return;
      wiredDialogs.add(dialog);

      yesBtn.addEventListener("click", (event) => {
        event?.stopPropagation?.();
        settleDialog(dialog, true);
      });
      noBtn.addEventListener("click", (event) => {
        event?.stopPropagation?.();
        settleDialog(dialog, false);
      });
      if (closeBtn) {
        closeBtn.addEventListener("click", (event) => {
          event?.stopPropagation?.();
          settleDialog(dialog, false);
        });
      }
      dialog.addEventListener("cancel", (event) => {
        event?.preventDefault?.();
        event?.stopPropagation?.();
        settleDialog(dialog, false);
      });
      dialog.addEventListener("click", (event) => {
        event?.stopPropagation?.();
        if (event?.target === dialog && typeof dialog.getBoundingClientRect === "function") {
          const rect = dialog.getBoundingClientRect();
          if (
            event.clientX < rect.left ||
            event.clientX > rect.right ||
            event.clientY < rect.top ||
            event.clientY > rect.bottom
          ) {
            settleDialog(dialog, false);
          }
        }
      });
      dialog.addEventListener("close", () => {
        if (dialog.open) return;
        settleDialog(dialog, false);
      });
      dialog.addEventListener("keydown", (event) => {
        event?.stopPropagation?.();
      });
    }

    function promptItem(item, options = {}) {
      const doc = options.doc || (typeof document !== "undefined" ? document : null);
      if (typeof options.defaultAlgorithm === "string" && VALID_ALGORITHM_IDS.has(options.defaultAlgorithm)) {
        currentAlgorithm = options.defaultAlgorithm;
      }
      if (typeof options.ask === "function") {
        return Promise.resolve()
          .then(() => options.ask(item, { index: options.index || 0, total: options.total || 1, algorithm: currentAlgorithm }))
          .then((ans) => {
            if (ans && typeof ans === "object") {
              if (typeof ans.algorithm === "string" && VALID_ALGORITHM_IDS.has(ans.algorithm)) {
                currentAlgorithm = ans.algorithm;
              }
              return ans.apply === true;
            }
            return ans === true;
          }, () => false);
      }
      const els = getElements(doc);
      if (!els) return Promise.resolve(false);
      ensureWired(els);

      const { dialog, noBtn, fileEl, countEl, estimateEl, pickerEl } = els;
      if (states.has(dialog)) settleDialog(dialog, false);
      if (dialog.open) {
        if (typeof dialog.close === "function") dialog.close();
        else dialog.open = false;
      }

      const index = Number.isInteger(options.index) ? options.index : 0;
      const total = Number.isInteger(options.total) && options.total > 0 ? options.total : 1;
      fileEl.textContent = displayName(item);
      if (countEl) {
        if (total > 1) {
          countEl.textContent = `File ${index + 1} of ${total}`;
          countEl.hidden = false;
        } else {
          countEl.textContent = "";
          countEl.hidden = true;
        }
      }
      if (estimateEl) {
        const label = estimateLabel(item?.estimated_seconds);
        estimateEl.textContent = label;
        estimateEl.hidden = !label;
      }
      if (pickerEl) {
        const refreshCards = (nextAlg) => {
          setAlgorithm(nextAlg);
          renderPicker(pickerEl, doc, currentAlgorithm, refreshCards);
        };
        renderPicker(pickerEl, doc, currentAlgorithm, refreshCards);
      }

      const previousFocus = doc.activeElement || null;
      return new Promise((resolve) => {
        states.set(dialog, { settled: false, resolve, previousFocus });
        try {
          if (typeof dialog.showModal === "function") dialog.showModal();
          else dialog.open = true;
        } catch (_) {
          states.delete(dialog);
          resolve(false);
          return;
        }
        if (typeof noBtn.focus === "function") {
          try {
            noBtn.focus({ preventScroll: true });
          } catch (_) {
            // Ignore focus error in minimal DOM mocks.
          }
        }
      });
    }

    function enqueue(task) {
      const run = queueTail.then(task, task);
      queueTail = run.catch(() => {});
      return run;
    }

    function resolveChoices(items, options = {}) {
      const list = Array.isArray(items) ? items : [];
      const uniqueEligible = [];
      const seenKeys = new Set();
      for (const item of list) {
        if (!item || item.eligible !== true) continue;
        const key = canonicalKey(item);
        if (!key || seenKeys.has(key)) continue;
        seenKeys.add(key);
        uniqueEligible.push({ key, item });
      }

      if (!uniqueEligible.length) {
        return Promise.resolve({
          choices: {},
          algorithms: {},
          selectedAlgorithm: currentAlgorithm,
          ordered: list.map(() => false),
          promptedCount: 0,
        });
      }

      return enqueue(async () => {
        const choices = {};
        const algorithms = {};
        const total = uniqueEligible.length;
        if (options.resetAlgorithm !== false) {
          currentAlgorithm =
            typeof options.defaultAlgorithm === "string" && VALID_ALGORITHM_IDS.has(options.defaultAlgorithm)
              ? options.defaultAlgorithm
              : DEFAULT_ALGORITHM;
        }
        for (let i = 0; i < total; i++) {
          const { key, item } = uniqueEligible[i];
          const itemOpts = i === 0 ? options : { ...options, defaultAlgorithm: undefined };
          const chosen = (await promptItem(item, { ...itemOpts, index: i, total })) === true;
          Object.defineProperty(choices, key, {
            value: chosen,
            enumerable: true,
            writable: true,
            configurable: true,
          });
          if (chosen) {
            Object.defineProperty(algorithms, key, {
              value: currentAlgorithm,
              enumerable: true,
              writable: true,
              configurable: true,
            });
          }
        }
        const ordered = list.map((item) => {
          if (!item || item.eligible !== true) return false;
          const key = canonicalKey(item);
          return key ? choices[key] === true : false;
        });
        return {
          choices,
          algorithms,
          selectedAlgorithm: currentAlgorithm,
          ordered,
          promptedCount: total,
        };
      });
    }

    function isOpen(doc = typeof document !== "undefined" ? document : null) {
      return Boolean(doc?.getElementById?.(DIALOG_ID)?.open);
    }

    return {
      DIALOG_ID,
      PICKER_ID,
      ALGORITHMS,
      DEFAULT_ALGORITHM,
      canonicalKey,
      displayName,
      estimateLabel,
      getSelectedAlgorithm,
      setAlgorithm,
      promptItem,
      resolveChoices,
      isOpen,
      createPromptManager,
    };
  }

  return createPromptManager();
});
