/* Per-image display LUTs only. Source pixels and other viewer state are untouched. */
(function (root, factory) {
  if (typeof module === "object" && module.exports)
    module.exports = factory(require("./lut-transfer-v1.js"));
  else root.Nd2LutPersistence = factory(root.Nd2LutTransfer);
})(typeof globalThis !== "undefined" ? globalThis : this, function (defaultTransfer) {
  "use strict";

  const FORMAT = "nd2wsi-lut-settings/1";
  const MAX_CHANNELS = 512;
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
  // Only known codes leave this module. In particular, never relay a server
  // exception, filename, or a fetch error containing the local capability URL.
  const explanations = {
    source_changed: "The source is missing or changed. Export the LUTs before reopening the slide.",
    source_metadata_changed: "The source metadata changed. Export the LUTs before reopening the slide.",
    invalid_lut: "Check each channel's minimum, maximum and gamma.",
    lock_timeout: "The settings file is busy. Retry in a moment.",
    disk_full: "Free some disk space, then retry.",
    permission_denied: "Check write access to the viewer's LUT settings folder, then retry.",
    io_error: "The settings folder could not be accessed. Check the disk and retry.",
    internal_error: "The viewer could not process the request. Retry or export the LUTs.",
    unavailable: "Settings are unavailable for this source. Export the LUTs before reopening.",
    transport_error: "The local viewer service is offline or unreachable. Retry or export the LUTs.",
    timeout: "The viewer did not confirm the request in time. Retry or export the LUTs.",
    invalid_response: "The viewer returned an invalid response. Retry or export the LUTs.",
    http_error: "The viewer rejected the request. Retry or export the LUTs.",
  };
  const httpCodes = { 400: "invalid_lut", 403: "permission_denied", 409: "source_changed",
    500: "internal_error", 503: "lock_timeout", 507: "disk_full" };
  function requestError(method, code, status = null) {
    const action = method === "POST" ? "save" : "read";
    const label = status ? ` (HTTP ${status})` : "";
    return Object.assign(new Error(`LUT ${action}${label}: ${explanations[code]}`), { code, status });
  }

  // Recovery files carry the same source fingerprint as view bookmarks. Never
  // include the original path, session, endpoint, raw pixels or annotations.
  function recoveryMetadata(info) {
    const index = n => Number.isSafeInteger(n) && n >= 0;
    const { width, height, dtype, seriesIndex = 0, source_identity: source } = info || {};
    const selected = info?.selection || {};
    const t = selected.t ?? 0, p = selected.p ?? seriesIndex, z = selected.z_resolved ?? selected.z ?? "mid";
    if (![width, height, seriesIndex, t, p].every(index) || !width || !height ||
        !(index(z) || z === "mid" || z === "max") ||
        typeof dtype !== "string" || !/^[a-zA-Z0-9<>=|]{1,32}$/.test(dtype) ||
        !Array.isArray(info.channels) || !info.channels.length || info.channels.length > MAX_CHANNELS) return null;
    const labels = info.channels.map(ch => ch?.label);
    if (!labels.every(s => typeof s === "string" && s.length <= 256 && !/[\x00-\x1f\x7f]/.test(s))) return null;
    return { source: typeof source === "string" && /^[a-f0-9]{64}$/.test(source) ? source : null,
      dimensions: [width, height], seriesIndex, selection: { t, p, z }, dtype, labels };
  }
  // The Fetch spec lets a page keep at most 64 KiB of keepalive request bodies
  // in flight; a larger keepalive request rejects at once. The same limit as
  // annotation-store-v1.js, with headroom for both requests of one pagehide;
  // a LUT body (at most 512 channels) never reaches it, the rule just stays in
  // one shape.
  const KEEPALIVE_BODY_LIMIT = 60 * 1024;
  const keepaliveFits = body => new TextEncoder().encode(body).length <= KEEPALIVE_BODY_LIMIT;

  function createController({ info, readLuts, fetch, reportError = () => {},
    onSaveState = () => {}, now = () => Date.now(),
    setTimeout: setTimer = setTimeout, clearTimeout: clearTimer = clearTimeout,
    transfer = defaultTransfer, endpoint = "api/lut-settings" } = {}) {
    let status = "unloaded", disposed = false;
    let timer = null, loading = null, saving = null, loadError = null;
    let revision = 0, savedRevision = 0;
    let pendingBody = null, pendingError = null, lastSavedBody = null, lastWarning = null;
    const identity = recoveryMetadata(info);
    let autoRetryBlocked = false;
    const dirty = () => revision !== savedRevision;
    const copy = luts => luts.map(lut => ({ ...lut }));

    function warn(message) {
      if (disposed || message === lastWarning) return;
      lastWarning = message;
      try { reportError(message); } catch (_) { /* A notification cannot break persistence. */ }
    }

    // Structured transitions for the pane's auto-save indicator; "idle" means
    // nothing is pending any more (an edit returned to the saved values).
    function emit(saveState, message) {
      if (disposed) return;
      const event = { channel: "lut", state: saveState, at: now() };
      if (message) event.message = String(message);
      try { onSaveState(event); } catch (_) { /* An indicator cannot break persistence. */ }
    }

    function metadata() {
      if (!transfer || typeof transfer.currentLut !== "function" ||
          typeof transfer.fitsChannel !== "function" || !record(info) ||
          !Array.isArray(info.channels) || !info.channels.length ||
          info.channels.length > MAX_CHANNELS ||
          typeof info.dtype !== "string" || !info.dtype.trim())
        throw new Error("LUT channel metadata is unavailable or invalid.");
      for (const channel of info.channels) {
        if (!record(channel) || !record(channel.window) ||
            !transfer.fitsChannel(channel, transfer.currentLut(channel, null), info.dtype))
          throw new Error("LUT channel defaults are invalid.");
      }
      return info.channels;
    }

    function normalizeHexColor(raw) {
      if (raw === undefined || raw === null || raw === "") return "";
      if (typeof raw !== "string" || !/^[0-9A-Fa-f]{6}$/.test(raw)) {
        throw new Error("LUT channel color must be a 6-digit hex value.");
      }
      return raw.toUpperCase();
    }

    function checkedLuts(values, allowDefaults) {
      const channels = metadata();
      if (!Array.isArray(values) || values.length !== channels.length)
        throw new Error("Saved LUT settings do not match this image's channels.");
      const result = [];
      for (let index = 0; index < channels.length; index++) {
        const channel = channels[index];
        const value = values[index];
        const supportsColor = typeof channel.color === "string" ||
          typeof channel.metadataColor === "string";
        if (!(allowDefaults && value == null)) {
          const validKeys = record(value) &&
            ["lo", "hi", "gamma"].every(key => Object.hasOwn(value, key)) &&
            (supportsColor
              ? Object.keys(value).every(key =>
                  key === "lo" || key === "hi" || key === "gamma" || key === "color")
              : Object.keys(value).length === 3);
          if (!validKeys)
            throw new Error("LUT settings must contain only minimum, maximum and gamma.");
        }
        const lut = transfer.currentLut(channel, value);
        if (!transfer.fitsChannel(channel, lut, info.dtype))
          throw new Error("LUT values are invalid for this image's pixel type.");
        if (supportsColor && record(value) && Object.hasOwn(value, "color")) {
          const hex = normalizeHexColor(value.color);
          const metaRaw = typeof channel.metadataColor === "string"
            ? channel.metadataColor : channel.color;
          const metaHex = typeof metaRaw === "string" && /^[0-9A-Fa-f]{6}$/.test(metaRaw.replace(/^#/, ""))
            ? metaRaw.replace(/^#/, "").toUpperCase() : "";
          if (hex && hex !== metaHex) lut.color = hex;
        }
        result.push(lut);
      }
      return result;
    }

    const encode = luts => JSON.stringify({ format: FORMAT, luts });
    function cancelTimer() {
      if (timer !== null) clearTimer(timer);
      timer = null;
    }

    function schedule() {
      cancelTimer();
      if (disposed || status === "unavailable" || !dirty() || pendingError || autoRetryBlocked) return;
      timer = setTimer(() => {
        timer = null;
        flush().catch(() => {}); // flush reports the failure and retains dirty state.
      }, 250);
    }

    async function request(init) {
      const method = init.method || "GET";
      const abort = typeof AbortController === "function" ? new AbortController() : null;
      const send = async () => {
        let response;
        try {
          response = await fetch(endpoint, abort ? { ...init, signal: abort.signal } : init);
        } catch (_) {
          throw requestError(method, "transport_error");
        }
        const http = Number.isInteger(response?.status) && response.status >= 100 && response.status <= 599
          ? response.status : null;
        let payload;
        try { payload = await response.json(); } catch (_) { /* retain HTTP status even for HTML/empty responses */ }
        if (response?.ok !== true || !record(payload) || payload.ok !== true) {
          const code = typeof payload?.code === "string" && Object.hasOwn(explanations, payload.code)
            ? payload.code : httpCodes[http] || (response?.ok ? "invalid_response" : "http_error");
          throw requestError(method, code, http);
        }
        return payload;
      };
      // Leave time to answer the shell before its eight-second pane deadline.
      // A timeout never acknowledges a write, even if its reply arrives later.
      let deadline;
      const timeout = new Promise((_, reject) => {
        deadline = setTimer(() => {
          reject(requestError(method, "timeout"));
          abort?.abort();
        }, 6000);
      });
      try { return await Promise.race([send(), timeout]); }
      finally { clearTimer(deadline); }
    }

    async function load() {
      if (disposed || status === "unavailable" || status === "ready") return null;
      if (loading) return loading.then(value => value && copy(value));
      loading = (async () => {
        // Assign the shared promise before even a synchronous fetch failure can
        // run finally; a later edit must be able to retry that failed read.
        await Promise.resolve();
        try {
          const payload = await request({ cache: "no-store" });
          if (disposed) return null;
          if (payload.available === false) {
            // A coded failure is recoverable. A legacy unsupported source
            // without a store stays display-only, unless edits already exist.
            const code = typeof payload.code === "string" && Object.hasOwn(explanations, payload.code)
              ? payload.code : null;
            if (dirty() || (code && info?.storage !== "overview-degraded" && info?.channels?.length)) {
              throw requestError("GET", code || "unavailable");
            }
            status = "unavailable";
            cancelTimer();
            if (typeof payload.warning === "string" && payload.warning) warn(payload.warning);
            emit("unavailable", typeof payload.warning === "string" && payload.warning
              ? payload.warning : "LUT settings are not saved for this source.");
            return null;
          }
          metadata();
          if (payload.available !== true || !Object.hasOwn(payload, "settings"))
            throw new Error("The saved LUT settings response is invalid.");
          let restored = null;
          if (payload.settings !== null) {
            const settings = payload.settings;
            if (!record(settings) || settings.format !== FORMAT ||
                Object.keys(settings).length !== 2 || !Object.hasOwn(settings, "luts"))
              throw new Error("The saved LUT settings format is invalid.");
            restored = checkedLuts(settings.luts, false);
          }
          status = "ready";
          loadError = null;
          lastWarning = null;
          lastSavedBody = restored === null ? null : encode(restored);
          if (typeof payload.warning === "string" && payload.warning) warn(payload.warning);
          // A retry after editing must establish safe access, not restore stale
          // values over the user's new changes. Only initial load returns values.
          return revision === 0 ? restored : null;
        } catch (error) {
          if (disposed) return null;
          status = "failed";
          loadError = error.code ? error
            : requestError("GET", "invalid_response");
          warn(loadError.message + " No saved values were applied; saving is blocked until reading succeeds.");
          return null;
        } finally {
          loading = null;
        }
      })();
      return loading.then(value => value && copy(value));
    }

    function changed({ initialAuto = false } = {}) {
      if (disposed || status === "unavailable") return;
      // Initial histogram fitting is a display fallback, not a user edit. If
      // another channel was already edited, keep the full snapshot current.
      if (initialAuto && revision === 0) return;
      let body;
      try {
        body = encode(checkedLuts(readLuts(), true));
      } catch (error) {
        revision++;
        pendingBody = null;
        pendingError = error;
        cancelTimer();
        warn("LUT changes are not saved. " + error.message);
        // unsaved, but not a transient failure: nothing retries it until the
        // next valid edit, so the indicator shows it as pending, not failed
        emit("dirty", error.message);
        return;
      }
      if (body === pendingBody && !pendingError) {
        schedule();
        emit(dirty() ? "dirty" : "idle");
        return;
      }
      revision++;
      pendingBody = body;
      pendingError = null;
      autoRetryBlocked = false;
      if (!saving && body === lastSavedBody) savedRevision = revision;
      schedule();
      emit(dirty() ? "dirty" : "idle");
    }

    async function saveLatest({ keepalive = false } = {}) {
      let posted = false;
      try {
        if (status !== "ready") await load();
        if (status === "unavailable") return;
        if (status !== "ready") throw loadError || new Error("LUT settings are not available for saving.");
        while (dirty() && !disposed) {
          if (pendingError) throw pendingError;
          const body = pendingBody, writingRevision = revision;
          if (body !== lastSavedBody) {
            emit("saving");
            const init = { method: "POST", cache: "no-store",
              headers: { "Content-Type": "application/json" }, body };
            // pagehide: the browser keeps the request alive after the page is
            // gone, for a body within the keepalive budget
            if (keepalive && keepaliveFits(body)) init.keepalive = true;
            try { await request(init); }
            catch (error) {
              // We may have lost the acknowledgement after the server wrote.
              // Reverting to the previously saved values must then POST again.
              if (["transport_error", "timeout", "invalid_response"].includes(error.code)) lastSavedBody = null;
              throw error;
            }
            lastSavedBody = body;
            posted = true;
          }
          savedRevision = writingRevision;
          lastWarning = null;
          autoRetryBlocked = false;
          if (posted && !dirty()) emit("saved");
          // A completed older request never clears a newer dirty snapshot.
        }
        if (dirty()) throw new Error("LUT changes remain unsaved after the controller was disposed.");
        if (!posted) emit("idle"); // the pending edit matched the saved values
      } catch (error) {
        warn("LUT changes are not saved. " + error.message);
        autoRetryBlocked = ["source_changed", "source_metadata_changed", "invalid_lut", "unavailable"].includes(error.code);
        emit(error === pendingError || autoRetryBlocked ? "dirty" : "failed", error.message);
        throw error;
      }
    }

    function flush(options = {}) {
      cancelTimer();
      if (!dirty() || status === "unavailable") return Promise.resolve();
      if (disposed) return Promise.reject(new Error("LUT changes remain unsaved after the controller was disposed."));
      if (!saving) {
        saving = saveLatest(options).then(value => { saving = null; return value; },
          error => { saving = null; throw error; });
      }
      return saving.then(() => dirty() ? flush(options) : undefined);
    }

    function dispose() {
      disposed = true;
      cancelTimer();
    }

    // Read-only views for the pane's periodic retry and pagehide flush: a
    // validation failure (pendingError) is not retried, only a new edit is.
    const isDirty = () => !disposed && status !== "unavailable" && dirty() && !pendingError;

    function recovery() {
      if (disposed || !dirty()) return null;
      const snapshot = pendingBody && identity && !pendingError
        ? { ...JSON.parse(JSON.stringify(identity)), ...JSON.parse(pendingBody) } : null;
      return { revision, snapshot };
    }

    // This permits one close handshake to skip its POST. It never marks the
    // edit saved or clears the body. A cancelled close can always retry.
    function canSkipForClose(expectedRevision) {
      if (disposed || saving || loading || !dirty() || revision !== expectedRevision) return false;
      cancelTimer();
      return true;
    }

    return { load, changed, flush, dispose, isDirty, status: () => status,
      canRetry: () => !autoRetryBlocked, recovery, canSkipForClose };
  }

  return { createController, FORMAT, KEEPALIVE_BODY_LIMIT };
});
