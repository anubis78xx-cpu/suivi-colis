/* Suivi Colis on the phone: the page's API (window.pywebview.api), like colis/app.py on the PC.
 *
 * The page (ui.html, shared with the PC) calls the same methods on both. Here the data
 * lives in the app's private storage (Native.load / Native.save), the network goes
 * through the native bridge (Native.http), and the parcels meet the PC's on the sync
 * server. The merge below is the same as colis/sync.py: keep both in step.
 */
"use strict";
(() => {
  const N = window.Native;
  const CONFIG = (() => { try { return JSON.parse(N.config() || "{}"); } catch (e) { return {}; } })();
  const SHARED_SETTINGS = ["dhl_key", "kd_key", "kd_secret"];
  const DEFAULT_SYNC_URL = CONFIG.sync_url || "";

  /* ---------- network through the app (no CORS) */
  let seq = 0;
  const pending = {};
  window.__nativeHttp = (id, status, text) => {
    const done = pending[id];
    delete pending[id];
    if (done) done({ status, text });
  };
  window.nativeHttp = (method, url, headers, body) => new Promise((resolve) => {
    const id = ++seq;
    pending[id] = resolve;
    N.http(id, method, url, JSON.stringify(headers || {}), body == null ? "" : String(body));
  });

  /* ---------- local data */
  const pad = (x) => String(x).padStart(2, "0");
  const now = () => {
    const d = new Date();
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  };

  function load() {
    let data;
    try { data = JSON.parse(N.load() || "{}") || {}; } catch (e) { data = {}; }
    data.parcels = data.parcels || [];
    data.ignored = data.ignored || [];
    data.removed = data.removed || {};
    data.settings_at = data.settings_at || "";
    data.settings = data.settings || {};
    for (const k of [...SHARED_SETTINGS, "sync_code", "sync_url"]) if (data.settings[k] === undefined) data.settings[k] = "";
    if (!data.settings.sync_code && !data.code_from_config && CONFIG.sync_code) {
      data.settings.sync_code = CONFIG.sync_code;  // first start: the code of the PC, set at build time
      data.code_from_config = true;
    }
    return data;
  }
  const save = (data) => N.save(JSON.stringify(data));

  /* ---------- merge, same as colis/sync.py */
  function shared(data) {
    const s = data.settings || {};
    const settings = {};
    for (const k of SHARED_SETTINGS) settings[k] = s[k] || "";
    return { parcels: data.parcels || [], removed: data.removed || {}, ignored: data.ignored || [],
             settings, settings_at: data.settings_at || "" };
  }
  const checked = (p) => (p.result || {}).checked || "";

  function merge(a, b) {
    a = shared(a || {}); b = shared(b || {});
    const removed = { ...a.removed };
    for (const [n, when] of Object.entries(b.removed)) if (when > (removed[n] || "")) removed[n] = when;
    const byNumber = new Map();
    for (const p of [...a.parcels, ...b.parcels]) {
      const other = byNumber.get(p.number);
      if (!other) { byNumber.set(p.number, { ...p }); continue; }
      const first = (other.added || "") <= (p.added || "") ? other : p;
      const out = { ...first };  // the oldest copy keeps its id and date
      const named = (p.name_at || "") > (other.name_at || "") ? p : other;
      out.name = named.name || ""; out.name_at = named.name_at || "";
      const fresh = checked(p) > checked(other) ? p : other;
      out.result = fresh.result === undefined ? null : fresh.result;
      byNumber.set(p.number, out);
    }
    const parcels = [...byNumber.values()].filter(p => !(p.number in removed && removed[p.number] >= (p.added || "")));
    const key = (p) => `${p.added || ""}\u0000${p.number}`;
    parcels.sort((x, y) => (key(x) < key(y) ? 1 : key(x) > key(y) ? -1 : 0));
    const newest = a.settings_at >= b.settings_at ? a : b;
    const rem = Object.entries(removed).sort((x, y) => (x[1] < y[1] ? -1 : x[1] > y[1] ? 1 : 0)).slice(-1000);
    return { parcels, removed: Object.fromEntries(rem),
             ignored: [...new Set([...a.ignored, ...b.ignored])].sort().slice(-500),
             settings: newest.settings, settings_at: newest.settings_at };
  }

  function canon(v) {  // JSON with sorted keys, to compare two states
    if (Array.isArray(v)) return `[${v.map(canon).join(",")}]`;
    if (v && typeof v === "object") return `{${Object.keys(v).sort().map(k => `${JSON.stringify(k)}:${canon(v[k])}`).join(",")}}`;
    return JSON.stringify(v === undefined ? null : v);
  }

  const syncState = { ok: null, at: "", error: "" };

  async function call(method, url, code, body) {
    const r = await window.nativeHttp(method, url + "/state",
      { "Authorization": `Bearer ${code}`, "Content-Type": "application/json" }, body ? JSON.stringify(body) : null);
    if (r.status < 0) throw new Error("serveur injoignable");
    let doc = null;
    try { doc = JSON.parse(r.text || "null"); } catch (e) { doc = null; }
    return { status: r.status, doc };
  }

  async function syncOnce() {
    const st = load().settings;
    const code = st.sync_code, url = (st.sync_url || DEFAULT_SYNC_URL).replace(/\/+$/, "");
    if (!code) return { ok: false, error: "pas de code de synchro (Réglages)" };
    try {
      for (let i = 0; i < 4; i++) {
        let { status, doc } = await call("GET", url, code);
        if (status !== 200) return { ok: false, error: (doc || {}).error || `serveur: erreur ${status}` };
        const remote = doc.state;
        const data = load();
        const merged = merge(shared(data), remote || {});
        Object.assign(data, { parcels: merged.parcels, removed: merged.removed, ignored: merged.ignored, settings_at: merged.settings_at });
        Object.assign(data.settings, merged.settings);  // sync code and address stay local
        save(data);
        if (remote && canon(merge(remote, {})) === canon(merged)) return { ok: true, at: now() };
        ({ status, doc } = await call("PUT", url, code, { base: doc.v || 0, state: merged }));
        if (status === 200) return { ok: true, at: now() };
        if (status !== 409) return { ok: false, error: (doc || {}).error || `serveur: erreur ${status}` };
      }
      return { ok: false, error: "trop de changements en même temps, réessaie" };
    } catch (e) {
      return { ok: false, error: e.message || String(e) };
    }
  }

  let syncing = null;
  async function doSync() {
    if (syncing) return syncing;  // one at a time
    syncing = syncOnce().then((res) => {
      Object.assign(syncState, { ok: res.ok, at: res.at || syncState.at, error: res.error || "" });
      return res;
    }).finally(() => { syncing = null; });
    return syncing;
  }
  let timer = null;
  const syncSoon = (ms = 3000) => { clearTimeout(timer); timer = setTimeout(doSync, ms); };

  /* ---------- the API the page calls */
  const api = {
    info: async () => ({ platform: "android" }),
    list: async () => load().parcels,

    add: async (numbers, name = "") => {
      const wanted = String(numbers || "").split(/[\s,;]+/).map(Tracker.clean).filter(n => n.length >= 6);
      const data = load();
      const known = new Set(data.parcels.map(p => p.number));
      const added = [];
      for (const n of wanted) {
        if (known.has(n)) continue;
        const id = Math.random().toString(16).slice(2, 12).padEnd(10, "0");
        data.parcels.unshift({ id, number: n, name: String(name || "").trim().slice(0, 80), name_at: now(), added: now(), result: null });
        known.add(n);
        added.push(id);
      }
      save(data);
      await Promise.all(added.map(id => api.refresh(id)));
      if (added.length) syncSoon();
      return { added, skipped: wanted.length - added.length };
    },

    refresh: async (pid) => {
      let data = load();
      const parcel = data.parcels.find(p => p.id === pid);
      if (!parcel) return null;
      const keys = data.settings;
      let result;
      try {
        result = await Tracker.track(parcel.number, keys.dhl_key, keys.kd_key, keys.kd_secret);
      } catch (e) {
        result = { number: parcel.number, ok: false, error: String(e), events: [], messages: [`erreur: ${e.message || e}`] };
      }
      data = load();  // the network took time: other changes may have landed
      let out = null;
      for (const p of data.parcels) {
        if (p.id !== pid) continue;
        const old = p.result || {};
        // A failed refresh keeps the last good history instead of wiping it
        if (!(result.events || []).length && (old.events || []).length) {
          old.messages = result.messages || [];
          old.checked = result.checked || old.checked;
          result = old;
        }
        p.result = result;
        out = p;
      }
      save(data);
      syncSoon(10000);
      return out;
    },

    refresh_all: async (includeDelivered = false) => {
      const ids = load().parcels.filter(p => includeDelivered || (p.result || {}).state !== "livre").map(p => p.id);
      for (let i = 0; i < ids.length; i += 3) await Promise.all(ids.slice(i, i + 3).map(api.refresh));
      await doSync();
      return load().parcels;
    },

    rename: async (pid, name) => {
      const data = load();
      for (const p of data.parcels) if (p.id === pid) { p.name = String(name || "").trim().slice(0, 80); p.name_at = now(); }
      save(data);
      syncSoon();
      return true;
    },

    remove: async (pid) => {
      const data = load();
      for (const p of data.parcels) if (p.id === pid) data.removed[p.number] = now();
      data.parcels = data.parcels.filter(p => p.id !== pid);
      save(data);
      syncSoon();
      return true;
    },

    open_link: async (url) => { if (/^https:\/\//.test(url || "")) N.openUrl(url); return true; },
    copy: async (text) => { N.copy(String(text || "")); return true; },
    get_settings: async () => load().settings,

    save_settings: async (settings) => {
      const data = load();
      const before = SHARED_SETTINGS.map(k => data.settings[k] || "").join("\u0000");
      for (const k of [...SHARED_SETTINGS, "sync_code", "sync_url"]) data.settings[k] = String((settings || {})[k] || "").trim();
      data.settings.sync_code = data.settings.sync_code.toUpperCase();
      if (SHARED_SETTINGS.map(k => data.settings[k]).join("\u0000") !== before) data.settings_at = now();
      save(data);
      await doSync();
      return true;
    },

    sync: async () => ({ sync: await doSync(), parcels: load().parcels }),
    sync_status: async () => syncState,

    /* ---------- new version of the app, published on your own server */
    app_version: async () => JSON.parse(N.appVersion()),
    check_update: async () => {
      if (!CONFIG.update_url) return { available: false, error: "adresse des mises à jour inconnue" };
      const base = CONFIG.update_url.replace(/\/+$/, "");
      const r = await window.nativeHttp("GET", `${base}/version.json?t=${Date.now()}`, { "Cache-Control": "no-cache" });
      if (r.status !== 200) return { available: false, error: r.status < 0 ? "serveur injoignable" : `erreur ${r.status}` };
      let v;
      try { v = JSON.parse(r.text); } catch (e) { return { available: false, error: "réponse illisible" }; }
      const mine = JSON.parse(N.appVersion());
      return { available: Number(v.code) > mine.code, name: v.name, code: v.code, notes: v.notes || "",
               url: /^https?:/.test(v.apk) ? v.apk : `${base}/${v.apk}` };
    },
    install_update: async (url) => { N.installUpdate(url); return true; },
  };

  window.pywebview = { api };
  // The page's own script has registered its listener by then
  document.addEventListener("DOMContentLoaded", () => window.dispatchEvent(new Event("pywebviewready")));
})();
