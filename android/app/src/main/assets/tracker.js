/* Suivi Colis on the phone: the tracking engine, port of colis/tracker.py.
 *
 * Same sources, same rules, same result shape as the PC (the two apps share their
 * parcels through the sync), so keep both files in step. Network calls go through
 * the app's native bridge (nativeHttp, see android_api.js): no browser CORS limits.
 * Not here: FedEx read in a hidden browser (the PC does it and the sync brings it).
 */
"use strict";
window.Tracker = (() => {
  const LINKS = {
    "La Poste / Colissimo": "https://www.laposte.fr/outils/suivre-vos-envois?code={n}",
    "Chronopost": "https://www.chronopost.fr/tracking-no-cms/suivi-page?listeNumerosLT={n}",
    "AliExpress / Cainiao": "https://global.cainiao.com/newDetail.htm?mailNoList={n}",
    "Mondial Relay": "https://www.mondialrelay.fr/suivi-de-colis/?numeroExpedition={n}",
    "Colis Privé": "https://www.colisprive.com/moncolis/pages/detailColis.aspx?numColis={n}",
    "GLS": "https://gls-group.com/FR/fr/suivi-colis?match={n}",
    "DPD": "https://trace.dpd.fr/fr/trace/{n}",
    "UPS": "https://www.ups.com/track?loc=fr_FR&tracknum={n}",
    "DHL": "https://www.dhl.com/fr-fr/home/suivi.html?tracking-id={n}",
    "FedEx": "https://www.fedex.com/fedextrack/?trknbr={n}",
    "Amazon": "https://www.amazon.fr/gp/css/order-history",
    "4PX": "https://track.4px.com/#/result/0/{n}",
    "bpost": "https://track.bpost.cloud/btr/web/#/search?itemCode={n}&lang=fr",
    "17TRACK (tous transporteurs)": "https://t.17track.net/fr#nums={n}",
  };

  const DELIVERED = /livr[ée]|distribu[ée]|remis|delivered|signed|sign[ée]|récupéré|retiré/i;
  const ATTEMPT = /avis de passage|n.a pas pu|pas pu .tre|tentative|absent|[àa] retirer|disponible (dans|en|au)|point relais|bureau de poste|ready for pick|available for pick|attempt/i;
  const PROBLEM = /retour|return|refus|perdu|lost|endommag|damag|échec|failed|bloqu|incident|douane.*(attente|bloq)/i;

  const clean = (number) => String(number || "").replace(/[^A-Za-z0-9]/g, "").toUpperCase();
  const q = encodeURIComponent;

  function guess(n) {
    const sources = [], carriers = [];
    const s10 = n.match(/^[A-Z]{2}\d{9}([A-Z]{2})$/);
    if (s10) {
      sources.push("laposte"); carriers.push("La Poste / Colissimo");
      if (s10[1] !== "FR") { sources.push("cainiao"); carriers.push("AliExpress / Cainiao"); }
      if (s10[1] === "BE") { sources.push("bpost"); carriers.push("bpost"); }
      else if (["XA", "XB", "XC", "XD", "XE", "XF", "XG", "XH", "XJ", "XK", "XL", "XM", "XN", "XP"].includes(n.slice(0, 2))) carriers.unshift("Chronopost");
    } else if (/^\d[A-Z]\d{11}$/.test(n) || /^[A-Z]{2}\d{11}$/.test(n)) {
      sources.push("laposte"); carriers.push("La Poste / Colissimo", "Chronopost");
    } else if (n.startsWith("1Z") && n.length === 18) {
      carriers.push("UPS");
    } else if (n.startsWith("TBA") || n.startsWith("TBM")) {
      carriers.push("Amazon");
    } else if (/^(JJD\d+|JVGL\d+|\d{10})$/.test(n)) {
      sources.push("dhl"); carriers.push("DHL");
    } else if (/^\d{8}$/.test(n)) {
      carriers.push("Mondial Relay");
    } else if (n.startsWith("4PX")) {
      sources.push("4px"); carriers.push("4PX");
    } else if (/^(\d{12}|\d{15}|\d{20}|\d{22})$/.test(n)) {
      carriers.push("FedEx", "Colis Privé", "GLS", "DPD");
      if (n.length === 12) sources.push("gls");
    } else if (/^\d{14}$/.test(n)) {
      carriers.push("DPD", "GLS", "Colis Privé");
    } else if (/^\d{11,13}$/.test(n)) {
      carriers.push("GLS", "Mondial Relay", "Colis Privé", "DHL"); sources.push("laposte", "gls");
    } else if (/^[A-Z0-9]{8}$/.test(n) && /\d/.test(n) && /[A-Z]/.test(n)) {
      carriers.push("GLS"); sources.push("gls");  // GLS short TrackID
    }
    const chinese = /^(LP|CN|AE|ALS|CAINIAO|LX|LY|LW|UB|UE|UG|YT|SY|YANWEN|EB|SF|JD|CY|ES|LZ|LT|LN)/.test(n);
    // Short all-digit numbers also exist in China: asking Cainiao would show a stranger's parcel
    if (chinese || (!sources.length && !/^\d{1,11}$/.test(n))) {
      if (!sources.includes("cainiao")) sources.push("cainiao");
      if (!carriers.includes("AliExpress / Cainiao")) carriers.push("AliExpress / Cainiao");
    }
    if (!sources.includes("laposte") && n.length >= 10 && n.length <= 15) sources.push("laposte");
    return { sources, carriers };
  }

  async function getJson(url, headers, method, body) {
    const r = await window.nativeHttp(method || "GET", url, headers || {}, body);
    if (r.status < 0) throw new Error(r.text || "réseau");
    let data = null;
    try { data = JSON.parse(r.text || "null"); } catch (e) { data = null; }
    return { status: r.status, data };
  }

  const pad = (x) => String(x).padStart(2, "0");
  const localIso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

  /** Any date the sources give (ISO text, 'YYYY-MM-DD HH:MM:SS', epoch ms) -> local ISO text. */
  function iso(value) {
    if (value === null || value === undefined || value === "") return "";
    if (typeof value === "number" || /^\d+$/.test(String(value))) {
      const v = Number(value);
      return localIso(new Date(v > 1e11 ? v : v * 1000));
    }
    const t = String(value).trim();
    let m = t.match(/^(\d{4})[-/](\d{2})[-/](\d{2}) (\d{2}):(\d{2})(:\d{2})?$/);
    if (m) return `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}`;
    if (/^\d{4}-\d{2}-\d{2}$/.test(t)) return t;
    m = t.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/);
    if (m) {
      if (!m[5]) return `${m[1]}T${m[2]}`;
      const d = new Date(t.replace(" ", "T"));
      return isNaN(d) ? t : localIso(d);
    }
    return t;
  }

  /* ------------------------------------------------------------ sources */

  async function laposte(n) {
    let { status, data } = await getJson(`https://www.laposte.fr/ssu/sun/back/suivi-unifie/${q(n)}?lang=fr`);
    if (Array.isArray(data)) {
      // A reference search: these can be other people's parcels, keep only this exact number
      data = data.find(d => d && typeof d === "object" && String((d.shipment || {}).idShip || "").toUpperCase() === n);
      if (!data) return { source: "La Poste", found: false, message: "numéro inconnu de La Poste" };
    }
    data = data && typeof data === "object" ? data : {};
    const ship = data.shipment;
    if (status !== 200 || !ship) {
      const msg = (data.response || {}).returnMessage || data.detail || `erreur ${status}`;
      return { source: "La Poste", found: false, message: msg };
    }
    const events = (ship.event || []).map(e => ({ date: iso(e.date), label: e.label || e.code || "", location: "", source: "La Poste" }));
    const ctx = ship.contextData || {};
    return { source: "La Poste", found: true, events, product: ship.product || "", delivered: !!ship.isFinal,
             estimated: iso(ship.estimDate || ship.deliveryDate || ""),
             origin: ctx.originCountry || "", destination: ctx.arrivalCountry || "" };
  }

  async function cainiao(n) {
    const { status, data } = await getJson(`https://global.cainiao.com/global/detail.json?mailNos=${q(n)}&lang=fr-FR`);
    const mods = (data || {}).module || [];
    const mod = mods[0] || {};
    const details = mod.detailList || [];
    if (status !== 200 || !details.length) return { source: "Cainiao", found: false, message: "aucune information chez Cainiao" };
    const dest = String(mod.destCountry || "");
    if (dest && !/^fr/i.test(dest)) {
      return { source: "Cainiao", found: false, message: `Cainiao connaît ce numéro mais pour un colis vers ${dest}: sûrement pas le tien` };
    }
    const events = details.map(d => {
      const desc = String(d.desc || "").trim();
      const place = desc.match(/^\[([^\]]+)\]\s*/);  // "[Paris, France] Arrived at..."
      let generic = String(d.standerdDesc || "").trim();
      if (generic.toLowerCase().startsWith("note du transporteur")) generic = "";
      return { date: iso(d.timeStr || d.time), label: (place ? desc.slice(place[0].length) : desc) || generic || d.descTitle || "",
               location: place ? place[1] : "",
               stage: d.group && typeof d.group === "object" ? (d.group.nodeDesc || "") : "", source: "Cainiao" };
    });
    const st = String(mod.status || "").toUpperCase();
    // The French last-mile number (often Colissimo) can appear in the data: follow it
    const handoff = [...new Set((JSON.stringify(mod).match(/\b(?:\d[A-Z]\d{11}|[A-Z]{2}\d{9}FR)\b/g) || []).filter(m => m !== n))].sort();
    return { source: "Cainiao", found: true, events,
             delivered: ["SIGN", "DELIVERED", "DELIVERY_SUCCESS"].includes(st) || st.includes("SIGN"),
             status_text: mod.statusDesc || "", origin: mod.originCountry || "", destination: mod.destCountry || "", handoff };
  }

  async function gls(n) {
    const { status, data } = await getJson(`https://gls-group.com/app/service/open/rest/FR/fr/rstt029?match=${q(n)}&type=&caller=witt002`);
    const units = (data || {}).tuStatus || [];
    if (status !== 200 || !units.length) return { source: "GLS", found: false, message: "aucune information chez GLS" };
    const u = units[0];
    const events = (u.history || []).map(h => {
      const addr = h.address || {};
      return { date: iso(`${h.date || ""} ${h.time || ""}`.trim()), label: h.evtDscr || "",
               location: [addr.city, addr.countryName].filter(Boolean).join(", "), source: "GLS" };
    });
    const bar = u.progressBar || {};
    return { source: "GLS", found: events.length > 0, events,
             delivered: String(bar.statusInfo || "").toUpperCase() === "DELIVERED", message: "aucune information chez GLS" };
  }

  async function fourpx(n) {
    const { data } = await getJson("https://track.4px.com/track/v2/front/listTrackV3",
      { "Content-Type": "application/json" }, "POST", JSON.stringify({ queryCodes: [n], language: "fr" }));
    const items = (data || {}).data || [];
    const tracks = (items[0] && items[0].tracks) || [];
    if (!tracks.length) return { source: "4PX", found: false, message: "aucune information chez 4PX" };
    const events = tracks.map(t => ({ date: iso(t.tkDateStr || t.tkDate), label: t.tkDesc || t.tkCodeDesc || "",
                                      location: t.tkLocation || "", source: "4PX" }));
    return { source: "4PX", found: true, events };
  }

  async function bpost(n) {
    const { status, data } = await getJson(`https://track.bpost.cloud/track/items?itemIdentifier=${q(n)}`);
    const items = (data || {}).items || [];
    if (status !== 200 || !items.length) return { source: "bpost", found: false, message: "aucune information chez bpost" };
    const events = (items[0].events || []).map(e => {
      const key = e.key || {};
      const text = key && typeof key === "object" ? ((key.FR || key.EN || {}).description || "") : "";
      const loc = e.location;
      return { date: iso(`${e.date || ""} ${e.time || ""}`.trim()), label: text || e.description || "",
               location: loc && typeof loc === "object" ? (loc.locationName || "") : "", source: "bpost" };
    });
    return { source: "bpost", found: events.length > 0, events, message: "aucune information chez bpost" };
  }

  async function kd100Call(path, body, key, secret) {
    const raw = JSON.stringify(body);
    const sign = window.Native.md5(raw + key + secret).toUpperCase();
    const { status, data } = await getJson(`https://www.kd100.com/api/v1/${path}`,
      { "Content-Type": "application/json", "API-Key": key, "signature": sign }, "POST", raw);
    return data || { code: status };
  }

  /** KeyDelivery: finds the carrier, then the history. Counts against the free monthly quota. */
  async function kd100(n, key, secret) {
    const found = await kd100Call("carriers/detect", { tracking_number: n }, key, secret);
    const carriers = (found.data || []).filter(c => c && typeof c === "object" && c.carrier_id);
    if (found.code !== 200 || !carriers.length) {
      return { source: "KeyDelivery", found: false, message: `KeyDelivery ne reconnaît pas ce numéro (${found.message || found.code})` };
    }
    let lastError = "";
    for (const c of carriers.slice(0, 2)) {
      const res = await kd100Call("tracking/realtime", { carrier_id: c.carrier_id, tracking_number: n, area_show: 1, order: "desc" }, key, secret);
      const data = res.data || {};
      const items = data.items || [];
      if (res.code === 200 && items.length) {
        const name = c.carrier_name || c.carrier_id;
        const events = items.map(i => ({ date: iso(i.time), label: i.context || "", location: i.location || i.area_name || "",
                                         stage: i.order_status_description || "", source: name }));
        return { source: name, found: true, events, delivered: data.order_status_code === 3 };
      }
      lastError = res.message || String(res.code);
    }
    return { source: "KeyDelivery", found: false, message: `KeyDelivery: ${lastError}` };
  }

  async function dhl(n, key) {
    if (!key) return { source: "DHL", found: false, message: "clé DHL gratuite non configurée (Réglages)" };
    const { status, data } = await getJson(`https://api-eu.dhl.com/track/shipments?trackingNumber=${q(n)}&language=fr`, { "DHL-API-Key": key });
    const ships = (data || {}).shipments || [];
    if (status !== 200 || !ships.length) return { source: "DHL", found: false, message: (data || {}).detail || `erreur ${status}` };
    const s = ships[0];
    const events = (s.events || []).map(e => ({ date: iso(e.timestamp), label: e.description || e.status || "",
      location: (((e.location || {}).address) || {}).addressLocality || "", source: "DHL" }));
    return { source: "DHL", found: true, events, delivered: (s.status || {}).statusCode === "delivered" };
  }

  /* ------------------------------------------------------------ French everywhere */

  const FR_PHRASES = [
    [String.raw`^(the )?(package|parcel|item|shipment) (has been )?delivered\b.*`, "Livré"],
    [String.raw`^delivered\b.*`, "Livré"],
    [String.raw`^(the )?(package|parcel)? ?(was )?signed( for)?\b.*`, "Livré (signé)"],
    [String.raw`^out for delivery\b.*|.*\b(is )?out for delivery\b.*`, "En cours de livraison"],
    [String.raw`^(delivery attempt(ed)?|attempted delivery)\b.*|.*\bdelivery (was )?unsuccessful\b.*`, "Tentative de livraison, destinataire absent"],
    [String.raw`.*\b(ready|available) for (pick ?up|collection)\b.*`, "Disponible au point de retrait"],
    [String.raw`^accepted by (the )?carrier\b.*`, "Pris en charge par le transporteur"],
    [String.raw`^(order|package) (has been )?picked up\b.*|^picked up\b.*|^pick ?up (success|completed)\b.*`, "Colis enlevé"],
    [String.raw`^(seller|merchant|sender) (has )?(shipped|dispatched).*|^package (has been )?shipped\b.*`, "Le vendeur a expédié le colis"],
    [String.raw`^(order )?(information|info) received\b.*|^shipping (label|information) created\b.*|^electronic information (submitted|received)\b.*|^the seller has created the shipping order.*`, "Informations d'envoi reçues"],
    [String.raw`^(package )?(left|departed( from)?|depart(ed)? from|leave) (the )?sorting cent(er|re) of transit\b.*`, "A quitté le centre de tri de transit"],
    [String.raw`^(package )?(arrived|arrive) at (the )?sorting cent(er|re) of transit\b.*`, "Arrivé au centre de tri de transit"],
    [String.raw`^inbound (in|at) (the )?sorting cent(er|re)\b.*|^(arrived|arrive) at (the )?sorting cent(er|re)\b.*`, "Arrivé au centre de tri"],
    [String.raw`^outbound (in|from) (the )?sorting cent(er|re)\b.*|^(left|departed( from)?|leave) (the )?sorting cent(er|re)\b.*`, "A quitté le centre de tri"],
    [String.raw`^(package |parcel )?(arrived|arrive) at (the )?(departure|origin) (transport )?hub\b.*|^arrived at departure airport\b.*`, "Arrivé au hub de départ"],
    [String.raw`^(package |parcel )?(left|departed( from)?|leave) (the )?(departure|origin) (transport )?hub\b.*`, "A quitté le hub de départ"],
    [String.raw`^(handed over to|hand over to|delivered to) (the )?(airline|carrier|line ?haul)\b.*`, "Remis à la compagnie aérienne"],
    [String.raw`^(arrived|arrive) (at|in) (the )?destination (country|airport|hub)\b.*`, "Arrivé dans le pays de destination"],
    [String.raw`^(flight )?(departed|departure)\b.*|.*\bflight (has )?departed\b.*`, "Avion parti"],
    [String.raw`^(flight )?(arrived|arrival)\b.*(destination|airport).*|.*\bflight (has )?arrived\b.*`, "Avion arrivé à destination"],
    [String.raw`^(arrived|arrive) at (the )?(linehaul|line haul|transit) (office|hub)\b.*`, "Arrivé au hub de transit"],
    [String.raw`^(left|departed|leave) (from )?(the )?(linehaul|line haul|transit) (office|hub)\b.*`, "A quitté le hub de transit"],
    [String.raw`^export customs clearance (started|in progress)\b.*`, "Dédouanement export en cours"],
    [String.raw`^export customs clearance (success|completed|complete)\b.*|^export clearance success\b.*`, "Dédouanement export terminé"],
    [String.raw`^import customs clearance (started|in progress)\b.*|^(customs clearance|clearance) (started|in progress|processing)\b.*`, "Dédouanement en cours"],
    [String.raw`^import customs clearance (success|completed|complete)\b.*|^(customs )?clearance (success|completed|complete)\b.*|^released (from|by) customs\b.*`, "Dédouanement terminé"],
    [String.raw`.*\b(held|detained) (by|at|in) customs\b.*`, "Retenu en douane"],
    [String.raw`^(handed over to|hand over to|received by|transferred to) (the )?(last[- ]mile|local|delivery|domestic) (courier|carrier|company)\b.*`, "Remis au transporteur local"],
    [String.raw`^(arrived|arrive) at (the )?(local )?(delivery|distribution) (center|centre|station|hub|facility)\b.*`, "Arrivé au centre de distribution"],
    [String.raw`^(arrived|arrive) at (the )?(post office|delivery office)\b.*`, "Arrivé au bureau de poste"],
    [String.raw`^in transit\b.*|^(package|parcel) (is )?in transit\b.*`, "En transit"],
    [String.raw`^(processing|processed) at\b.*|^(package|parcel) (is )?(being )?processed\b.*`, "En cours de traitement"],
    [String.raw`^(arrived|arrive) at\b.*`, "Arrivé au centre"],
    [String.raw`^(departed|left|leave)\b.*`, "Parti du centre"],
    [String.raw`^(returned|return(ing)?) to (the )?sender\b.*`, "Retourné à l'expéditeur"],
  ].map(([p, fr]) => [new RegExp(`^(?:${p})$`, "s"), fr]);
  const FR_STAGES = { "in transit": "En transit", "delivered": "Livré", "out for delivery": "En cours de livraison",
    "picked up": "Enlevé", "info received": "Informations reçues", "pending": "En attente",
    "exception": "Incident", "customs": "Douane", "shipped": "Expédié", "returned": "Retourné" };
  const ENGLISH = /\b(the|of|has|been|was|is|at|by|from|to|in|package|parcel|item|order|arrived|departed|left|accepted|delivered|delivery|sorting|center|centre|customs|clearance|carrier|shipment|received|transit|hub|flight|out|ready|pick|attempt|processing|inbound|outbound)\b/i;
  const FRENCH = /[éèêàçùûôî]|\b(le|la|les|du|des|au|aux|est|colis|votre|envoi|été)\b/i;
  const trCache = {};

  async function googleFr(text) {
    try {
      const r = await window.nativeHttp("GET", "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=fr&dt=t&q=" + q(text), {});
      const data = JSON.parse(r.text);
      const out = data[0].filter(p => p && p[0]).map(p => p[0]).join("").trim();
      return out || text;
    } catch (e) {
      return text;  // offline, blocked, format changed: keep the English
    }
  }

  async function toFrench(text) {
    const s = String(text || "").trim();
    if (!s || FRENCH.test(s) || !ENGLISH.test(s)) return s;
    if (s in trCache) return trCache[s];
    const low = s.toLowerCase().replace(/\.+$/, "");
    let fr = null;
    for (const [re, tr] of FR_PHRASES) if (re.test(low)) { fr = tr; break; }
    if (fr === null) fr = FR_STAGES[low] || await googleFr(s);
    trCache[s] = fr;
    return fr;
  }

  async function frenchify(events) {
    const labels = [...new Set(events.filter(e => e.label).map(e => e.label))];
    const fr = {};
    await Promise.all(labels.map(async l => { fr[l] = await toFrench(l); }));
    for (const e of events) {
      if (e.label) e.label = fr[e.label];
      if (e.stage) e.stage = FR_STAGES[e.stage.trim().toLowerCase()] || e.stage;
    }
  }

  /* ------------------------------------------------------------ main entry */

  const fail = (source, err) => ({ source, found: false, message: `indisponible (${(err && err.message) || err})` });

  async function track(number, dhlKey, kdKey, kdSecret) {
    const n = clean(number);
    if (n.length < 6) return { number: n, ok: false, error: "numéro trop court" };
    const g = guess(n);
    const calls = { laposte: () => laposte(n), cainiao: () => cainiao(n), dhl: () => dhl(n, dhlKey),
                    gls: () => gls(n), "4px": () => fourpx(n), bpost: () => bpost(n) };
    const results = await Promise.all(g.sources.map(s => calls[s]().catch(err => fail(s, err))));
    // AliExpress parcel handed to La Poste with a new number: add that leg too
    for (const r of [...results]) {
      for (const other of r.handoff || []) {
        const extra = await laposte(other).catch(() => ({}));
        if (extra.found) {
          extra.source = `La Poste (${other})`;
          extra.events.forEach(e => { e.source = extra.source; });
          results.push(extra);
        }
      }
    }
    // Nothing free knew it: ask KeyDelivery (FedEx, UPS, Mondial Relay, DPD...) if set up
    if (kdKey && kdSecret && !results.some(r => r.found)) {
      results.push(await kd100(n, kdKey, kdSecret).catch(err => fail("KeyDelivery", err)));
    }

    const found = results.filter(r => r.found);
    await frenchify(found.flatMap(r => r.events || []));  // before merging: same step, two languages
    const events = [], seen = new Set();
    for (const r of found) {
      for (const e of r.events || []) {
        const key = `${e.date.slice(0, 16)}|${e.label.trim().toLowerCase()}`;
        if (e.label && !seen.has(key)) { seen.add(key); events.push(e); }
      }
    }
    events.sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));

    const lastLabel = events.length ? events[0].label : "";
    const delivered = found.some(r => r.delivered) || !!(lastLabel && DELIVERED.test(lastLabel) && !ATTEMPT.test(lastLabel));
    let state;
    if (delivered) state = "livre";
    else if (lastLabel && ATTEMPT.test(lastLabel)) state = "a_retirer";
    else if (events.length && PROBLEM.test(events[0].label)) state = "probleme";
    else if (events.length) state = "en_route";
    else state = "inconnu";
    const carriers = found.length ? found.map(r => r.source) : g.carriers;
    let names = g.carriers.filter(c => c in LINKS);
    if (!found.length && !names.filter(c => c !== "AliExpress / Cainiao").length) names = Object.keys(LINKS);
    if (!names.includes("17TRACK (tous transporteurs)")) names.push("17TRACK (tous transporteurs)");
    const first = (k) => (found.find(r => r[k]) || {})[k] || "";
    return {
      number: n, ok: true, state, carriers, guess: g.carriers, events,
      last: events[0] || null,
      estimated: first("estimated"), product: first("product"), origin: first("origin"),
      messages: results.filter(r => !r.found && r.message).map(r => `${r.source}: ${r.message}`),
      links: names.map(c => ({ name: c, url: LINKS[c].replace("{n}", q(n)) })),
      checked: localIso(new Date()),
    };
  }

  return { track, clean, guess, iso, toFrench };
})();
