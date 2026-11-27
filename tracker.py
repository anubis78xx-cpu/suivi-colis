"""Parcel tracking engine: guess the carrier from the number, ask the free
sources that answer without a key, and merge everything into one timeline.

Sources with data (no account needed):
  laposte  La Poste, Colissimo, Chronopost and international postal numbers
           once the parcel reaches France (the unified tracking used by laposte.fr)
  cainiao  AliExpress / Cainiao and most Chinese shippers (global.cainiao.com)
  gls      GLS (the public tracking used by gls-group.com)
  4px      4PX, a big AliExpress shipper (track.4px.com)
  bpost    Belgian post, used by some parcels from China
  dhl      only with a free DHL API key (developer.dhl.com), optional
  kd100    KeyDelivery, only with a free account (50 parcels a month, no
           card): FedEx, UPS, Mondial Relay, DPD, Colis Privé... Asked only
           when nothing else found the parcel, to save the monthly quota.
  browser  carriers that block direct access (FedEx): the app opens their own
           tracking page in a hidden window, like a real browser, and reads it.
           Only inside the app (see app.page_text), not from the command line.
Every other carrier gets a direct link to its tracking page, number filled in.

Standard library only, so the .exe stays small.
"""
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0 Safari/537.36")
TIMEOUT = 20

LINKS = {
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
}

DELIVERED = re.compile(r"livr[ée]|distribu[ée]|remis|delivered|signed|sign[ée]|récupéré|retiré", re.I)
# Failed delivery attempt, or waiting at a post office / pickup point: the user has to act
ATTEMPT = re.compile(r"avis de passage|n.a pas pu|pas pu .tre|tentative|absent|[àa] retirer|disponible (dans|en|au)|"
                     r"point relais|bureau de poste|ready for pick|available for pick|attempt", re.I)
PROBLEM = re.compile(r"retour|return|refus|perdu|lost|endommag|damag|échec|failed|bloqu|incident|douane.*(attente|bloq)", re.I)


def clean(number: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", number or "").upper()


def guess(n: str) -> dict:
    """Which sources to ask and which carriers it may be, from the number's shape."""
    sources, carriers = [], []
    s10 = re.fullmatch(r"[A-Z]{2}\d{9}([A-Z]{2})", n)
    if s10:
        # International postal format: origin country at the end. La Poste tracks
        # it once in France; Cainiao knows the Chinese leg.
        sources += ["laposte"]
        carriers += ["La Poste / Colissimo"]
        if s10.group(1) != "FR":
            sources += ["cainiao"]
            carriers += ["AliExpress / Cainiao"]
        if s10.group(1) == "BE":
            sources += ["bpost"]
            carriers += ["bpost"]
        elif n[:2] in ("XA", "XB", "XC", "XD", "XE", "XF", "XG", "XH", "XJ", "XK", "XL", "XM", "XN", "XP"):
            carriers.insert(0, "Chronopost")
    elif re.fullmatch(r"\d[A-Z]\d{11}", n) or re.fullmatch(r"[A-Z]{2}\d{11}", n):
        sources += ["laposte"]
        carriers += ["La Poste / Colissimo", "Chronopost"]
    elif n.startswith("1Z") and len(n) == 18:
        carriers += ["UPS"]
    elif n.startswith(("TBA", "TBM")):
        carriers += ["Amazon"]
    elif re.fullmatch(r"JJD\d+|JVGL\d+|\d{10}", n):
        sources += ["dhl"]
        carriers += ["DHL"]
    elif re.fullmatch(r"\d{8}", n):
        carriers += ["Mondial Relay"]
    elif n.startswith("4PX"):
        sources += ["4px"]
        carriers += ["4PX"]
    elif re.fullmatch(r"\d{12}|\d{15}|\d{20}|\d{22}", n):
        carriers += ["FedEx", "Colis Privé", "GLS", "DPD"]
        if len(n) == 12:
            sources += ["gls"]
    elif re.fullmatch(r"\d{14}", n):
        carriers += ["DPD", "GLS", "Colis Privé"]
    elif re.fullmatch(r"\d{11,13}", n):
        carriers += ["GLS", "Mondial Relay", "Colis Privé", "DHL"]
        sources += ["laposte", "gls"]
    elif re.fullmatch(r"[A-Z0-9]{8}", n) and re.search(r"\d", n) and re.search(r"[A-Z]", n):
        carriers += ["GLS"]  # GLS short TrackID
        sources += ["gls"]
    chinese = re.match(r"(LP|CN|AE|ALS|CAINIAO|LX|LY|LW|UB|UE|UG|YT|SY|YANWEN|EB|SF|JD|CY|ES|LZ|LT|LN)", n)
    # Short all-digit numbers also exist in China: asking Cainiao would show a stranger's parcel
    if chinese or (not sources and not re.fullmatch(r"\d{1,11}", n)):
        # AliExpress and most Chinese shippers: Cainiao answers for many of them
        if "cainiao" not in sources:
            sources.append("cainiao")
        if "AliExpress / Cainiao" not in carriers:
            carriers.append("AliExpress / Cainiao")
    # La Poste has many formats (lettre suivie, partner numbers...) and only answers for
    # the exact number: always worth a free try
    if "laposte" not in sources and 10 <= len(n) <= 15:
        sources.append("laposte")
    return {"sources": sources, "carriers": carriers}


def _get(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json",
                                               "Accept-Language": "fr-FR,fr;q=0.9", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace") or "null")
        except ValueError:
            return e.code, None


def _iso(value) -> str:
    """Any date the sources give (ISO text, 'YYYY-MM-DD HH:MM:SS', epoch ms) -> ISO text."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        v = float(value)
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v).isoformat(timespec="minutes")
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).isoformat(timespec="minutes")
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone().replace(tzinfo=None).isoformat(timespec="minutes")
    except ValueError:
        return text


# ---------------------------------------------------------------- sources

def laposte(n: str) -> dict:
    status, data = _get(f"https://www.laposte.fr/ssu/sun/back/suivi-unifie/{urllib.parse.quote(n)}?lang=fr")
    if isinstance(data, list):
        # A reference search: these can be other people's parcels, keep only this exact number
        data = next((d for d in data if isinstance(d, dict)
                     and (d.get("shipment") or {}).get("idShip", "").upper() == n), None)
        if not data:
            return {"source": "La Poste", "found": False, "message": "numéro inconnu de La Poste"}
    data = data if isinstance(data, dict) else {}
    ship = data.get("shipment")
    if status != 200 or not ship:
        msg = (data.get("response") or {}).get("returnMessage") or data.get("detail") or f"erreur {status}"
        return {"source": "La Poste", "found": False, "message": msg}
    events = [{"date": _iso(e.get("date")), "label": e.get("label") or e.get("code") or "",
               "location": "", "source": "La Poste"} for e in ship.get("event") or []]
    ctx = ship.get("contextData") or {}
    return {"source": "La Poste", "found": True, "events": events,
            "product": ship.get("product") or "", "delivered": bool(ship.get("isFinal")),
            "estimated": _iso(ship.get("estimDate") or ship.get("deliveryDate") or ""),
            "origin": (ctx.get("originCountry") or ""), "destination": (ctx.get("arrivalCountry") or "")}


def cainiao(n: str) -> dict:
    status, data = _get(f"https://global.cainiao.com/global/detail.json?mailNos={urllib.parse.quote(n)}&lang=fr-FR")
    mods = (data or {}).get("module") or []
    mod = mods[0] if mods else {}
    details = mod.get("detailList") or []
    if status != 200 or not details:
        return {"source": "Cainiao", "found": False, "message": "aucune information chez Cainiao"}
    dest = str(mod.get("destCountry") or "")
    if dest and not re.match(r"fr", dest, re.I):
        return {"source": "Cainiao", "found": False,
                "message": f"Cainiao connaît ce numéro mais pour un colis vers {dest}: sûrement pas le tien"}
    events = []
    for d in details:
        desc = (d.get("desc") or "").strip()
        place = re.match(r"^\[([^\]]+)\]\s*", desc)  # "[Paris, France] Arrived at..."
        generic = (d.get("standerdDesc") or "").strip()
        if generic.lower().startswith("note du transporteur"):
            generic = ""
        events.append({"date": _iso(d.get("timeStr") or d.get("time")),
                       "label": (desc[place.end():] if place else desc) or generic or d.get("descTitle") or "",
                       "location": place.group(1) if place else "",
                       "stage": ((d.get("group") or {}).get("nodeDesc") or "") if isinstance(d.get("group"), dict) else "",
                       "source": "Cainiao"})
    st = str(mod.get("status") or "").upper()
    # The French last-mile number (often Colissimo) can appear in the data: follow it
    handoff = sorted({m for m in re.findall(r"\b(?:\d[A-Z]\d{11}|[A-Z]{2}\d{9}FR)\b", json.dumps(mod)) if m != n})
    return {"source": "Cainiao", "found": True, "events": events,
            "delivered": st in ("SIGN", "DELIVERED", "DELIVERY_SUCCESS") or "SIGN" in st,
            "status_text": mod.get("statusDesc") or "",
            "origin": mod.get("originCountry") or "", "destination": mod.get("destCountry") or "",
            "handoff": handoff}


def gls(n: str) -> dict:
    status, data = _get(f"https://gls-group.com/app/service/open/rest/FR/fr/rstt029?match={urllib.parse.quote(n)}"
                        "&type=&caller=witt002")
    units = (data or {}).get("tuStatus") or []
    if status != 200 or not units:
        return {"source": "GLS", "found": False, "message": "aucune information chez GLS"}
    u = units[0]
    events = []
    for h in u.get("history") or []:
        addr = h.get("address") or {}
        events.append({"date": _iso(f"{h.get('date', '')} {h.get('time', '')}".strip()),
                       "label": h.get("evtDscr") or "",
                       "location": ", ".join(x for x in (addr.get("city"), addr.get("countryName")) if x),
                       "source": "GLS"})
    bar = u.get("progressBar") or {}
    return {"source": "GLS", "found": bool(events), "events": events,
            "delivered": str(bar.get("statusInfo") or "").upper() == "DELIVERED",
            "message": "aucune information chez GLS"}


def fourpx(n: str) -> dict:
    req = urllib.request.Request("https://track.4px.com/track/v2/front/listTrackV3",
                                 data=json.dumps({"queryCodes": [n], "language": "fr"}).encode(),
                                 headers={"User-Agent": UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = json.loads(r.read().decode("utf-8", "replace") or "null") or {}
    items = data.get("data") or []
    tracks = (items[0].get("tracks") if items else None) or []
    if not tracks:
        return {"source": "4PX", "found": False, "message": "aucune information chez 4PX"}
    events = [{"date": _iso(t.get("tkDateStr") or t.get("tkDate")),
               "label": t.get("tkDesc") or t.get("tkCodeDesc") or "",
               "location": t.get("tkLocation") or "", "source": "4PX"} for t in tracks]
    return {"source": "4PX", "found": True, "events": events}


def bpost(n: str) -> dict:
    status, data = _get(f"https://track.bpost.cloud/track/items?itemIdentifier={urllib.parse.quote(n)}")
    items = (data or {}).get("items") or []
    if status != 200 or not items:
        return {"source": "bpost", "found": False, "message": "aucune information chez bpost"}
    events = []
    for e in items[0].get("events") or []:
        key = e.get("key") or {}
        text = (key.get("FR") or key.get("EN") or {}).get("description", "") if isinstance(key, dict) else ""
        loc = e.get("location")
        events.append({"date": _iso(f"{e.get('date', '')} {e.get('time', '')}".strip()),
                       "label": text or e.get("description") or "",
                       "location": loc.get("locationName", "") if isinstance(loc, dict) else "",
                       "source": "bpost"})
    return {"source": "bpost", "found": bool(events), "events": events, "message": "aucune information chez bpost"}


def _kd100(path: str, body: dict, key: str, secret: str):
    raw = json.dumps(body, separators=(",", ":"))
    sign = hashlib.md5((raw + key + secret).encode()).hexdigest().upper()
    req = urllib.request.Request(f"https://www.kd100.com/api/v1/{path}", data=raw.encode(),
                                 headers={"User-Agent": UA, "Content-Type": "application/json",
                                          "API-Key": key, "signature": sign})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "null") or {}
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace") or "null") or {"code": e.code}
        except ValueError:
            return {"code": e.code}


def kd100(n: str, key: str, secret: str) -> dict:
    """KeyDelivery: finds the carrier, then the history. Counts against the free monthly quota."""
    found = _kd100("carriers/detect", {"tracking_number": n}, key, secret)
    carriers = [c for c in found.get("data") or [] if isinstance(c, dict) and c.get("carrier_id")]
    if found.get("code") != 200 or not carriers:
        return {"source": "KeyDelivery", "found": False,
                "message": f"KeyDelivery ne reconnaît pas ce numéro ({found.get('message') or found.get('code')})"}
    last_error = ""
    for c in carriers[:2]:
        res = _kd100("tracking/realtime", {"carrier_id": c["carrier_id"], "tracking_number": n,
                                            "area_show": 1, "order": "desc"}, key, secret)
        data = res.get("data") or {}
        items = data.get("items") or []
        if res.get("code") == 200 and items:
            name = c.get("carrier_name") or c["carrier_id"]
            events = [{"date": _iso(i.get("time")), "label": i.get("context") or "",
                       "location": i.get("location") or i.get("area_name") or "",
                       "stage": i.get("order_status_description") or "", "source": name} for i in items]
            return {"source": name, "found": True, "events": events,
                    "delivered": data.get("order_status_code") == 3}
        last_error = res.get("message") or str(res.get("code"))
    return {"source": "KeyDelivery", "found": False, "message": f"KeyDelivery: {last_error}"}


# ---------------------------------------------------------------- read in a hidden browser
# page_text(url, click, done, fail) is given by the app: it loads the page in a hidden
# window, clicks the first button matching `click`, and returns the visible text once
# `done` (or `fail`) matches. Each carrier below says how to read its page.

def _num_date(d: str, m: str, y: str, hm: str = "") -> str:
    return f"{y}-{m}-{d}" + (f"T{int(hm.split(':')[0]):02d}:{hm.split(':')[1]}" if hm else "")


def _place(text: str) -> str:
    """'ALCANTARILLA ES' -> 'Alcantarilla ES': words in title case, region and country codes kept."""
    words = text.split()
    codes = 0  # trailing short words are codes (MU ES)
    while codes < len(words) - 1 and len(words[-1 - codes].strip(",")) <= 2:
        codes += 1
    return " ".join([w.title() for w in words[:len(words) - codes]] + words[len(words) - codes:])


def parse_fedex(text: str) -> dict:
    start = text.rfind("Historique du trajet")
    end = text.find("Vue d'ensemble", start)
    if start < 0:
        return {"source": "FedEx", "found": False, "message": "FedEx ne montre pas d'historique pour ce numéro"}
    events, day, cur = [], None, None
    for line in (l.strip() for l in text[start:end if end > 0 else None].splitlines()):
        if not line:
            continue
        m = re.match(r"\w+,?\s*(\d{2})/(\d{2})/(\d{4})", line)
        if m:
            day, cur = m.groups(), None
            continue
        if day and re.fullmatch(r"\d{1,2}:\d{2}", line):
            cur = {"date": _num_date(*day, line), "label": "", "location": "", "source": "FedEx"}
            events.append(cur)
        elif cur is not None and not cur["label"]:
            cur["label"] = line
        elif cur is not None and not cur["location"]:
            cur["location"] = _place(line)
    est = re.search(r"LIVRAISON ESTIM[ÉE]E\s*\n\s*(\d{2})/(\d{2})/(\d{4})", text)
    window = re.search(r"ESTIM[ÉE]E ENTRE\s*\n\s*(\d{1,2}:\d{2})", text)
    service = re.search(r"\nSERVICE\s*\n\s*(.+)", text)
    origin = re.search(r"\nDe\s*\n\s*(.+)", text)
    events = [e for e in events if e["label"]]
    return {"source": "FedEx", "found": bool(events), "events": events,
            "estimated": _num_date(*est.groups(), window.group(1) if window else "") if est else "",
            "product": service.group(1).strip() if service else "",
            "origin": _place(origin.group(1).strip()) if origin else "",
            "message": "FedEx ne montre pas d'historique pour ce numéro"}


def parse_dpd(text: str) -> dict:
    """trace.dpd.fr rows: '17/11/2026<TAB>06:44<TAB>Votre colis est en préparation...<TAB>Lieu'."""
    events = []
    for m in re.finditer(r"^(\d{2})/(\d{2})/(\d{4})\t(\d{1,2}:\d{2})\t([^\t\n]+)\t?([^\t\n]*)$", text, re.M):
        d, mo, y, hm, label, where = m.groups()
        events.append({"date": _num_date(d, mo, y, hm), "label": label.strip(),
                       "location": _place(where.strip()) if where.strip() else "", "source": "DPD"})
    return {"source": "DPD", "found": bool(events), "events": events,
            "delivered": bool(events) and bool(re.match(r"(votre )?colis (a été )?livré", events[0]["label"], re.I)),
            "message": "DPD ne montre pas d'historique pour ce numéro"}


BROWSER_PAGES = {
    "DPD": {
        "url": "https://trace.dpd.fr/fr/trace/{n}",
        "click": "",
        "done": r"Les étapes de ma livraison\s*\n\s*Date",
        "fail": r"pas en mesure de retrouver le num[ée]ro de colis",
        "parse": parse_dpd,
    },
    "FedEx": {
        "url": "https://www.fedex.com/fedextrack/?trknbr={n}&cntry_code=fr&locale=fr_FR",
        "click": r"Afficher plus de d[ée]tails|View more details",
        "done": r"Vue d.ensemble des envois",
        "fail": r"introuvable|aucun résultat|ne parvenons pas|n'avons pas trouv|not found",
        "parse": parse_fedex,
    },
}


def browser_track(carrier: str, n: str, page_text) -> dict:
    site = BROWSER_PAGES[carrier]
    text = page_text(site["url"].format(n=urllib.parse.quote(n)), site["click"], site["done"], site["fail"])
    if not text:
        return {"source": carrier, "found": False, "message": f"page {carrier} injoignable"}
    return site["parse"](text)


def dhl(n: str, key: str) -> dict:
    if not key:
        return {"source": "DHL", "found": False, "message": "clé DHL gratuite non configurée (Réglages)"}
    status, data = _get(f"https://api-eu.dhl.com/track/shipments?trackingNumber={urllib.parse.quote(n)}&language=fr",
                        {"DHL-API-Key": key})
    ships = (data or {}).get("shipments") or []
    if status != 200 or not ships:
        return {"source": "DHL", "found": False, "message": (data or {}).get("detail") or f"erreur {status}"}
    s = ships[0]
    events = [{"date": _iso(e.get("timestamp")), "label": e.get("description") or e.get("status") or "",
               "location": ((e.get("location") or {}).get("address") or {}).get("addressLocality", ""),
               "source": "DHL"} for e in s.get("events") or []]
    return {"source": "DHL", "found": True, "events": events,
            "delivered": ((s.get("status") or {}).get("statusCode") == "delivered")}


# ---------------------------------------------------------------- French everywhere
# Cainiao (and 4PX, KeyDelivery...) answer in English even when asked for French.
# The usual carrier sentences are translated here, offline; any other English
# sentence goes once to Google's free translation (no key), then stays cached.

FR_PHRASES = [  # (English pattern, French), first match wins; {0} = the captured place
    (r"^(the )?(package|parcel|item|shipment) (has been )?delivered\b.*", "Livré"),
    (r"^delivered\b.*", "Livré"),
    (r"^(the )?(package|parcel)? ?(was )?signed( for)?\b.*", "Livré (signé)"),
    (r"^out for delivery\b.*|.*\b(is )?out for delivery\b.*", "En cours de livraison"),
    (r"^(delivery attempt(ed)?|attempted delivery)\b.*|.*\bdelivery (was )?unsuccessful\b.*", "Tentative de livraison, destinataire absent"),
    (r".*\b(ready|available) for (pick ?up|collection)\b.*", "Disponible au point de retrait"),
    (r"^accepted by (the )?carrier\b.*", "Pris en charge par le transporteur"),
    (r"^(order|package) (has been )?picked up\b.*|^picked up\b.*|^pick ?up (success|completed)\b.*", "Colis enlevé"),
    (r"^(seller|merchant|sender) (has )?(shipped|dispatched).*|^package (has been )?shipped\b.*", "Le vendeur a expédié le colis"),
    (r"^(order )?(information|info) received\b.*|^shipping (label|information) created\b.*|"
     r"^electronic information (submitted|received)\b.*|^the seller has created the shipping order.*", "Informations d'envoi reçues"),
    (r"^(package )?(left|departed( from)?|depart(ed)? from|leave) (the )?sorting cent(er|re) of transit\b.*", "A quitté le centre de tri de transit"),
    (r"^(package )?(arrived|arrive) at (the )?sorting cent(er|re) of transit\b.*", "Arrivé au centre de tri de transit"),
    (r"^inbound (in|at) (the )?sorting cent(er|re)\b.*|^(arrived|arrive) at (the )?sorting cent(er|re)\b.*", "Arrivé au centre de tri"),
    (r"^outbound (in|from) (the )?sorting cent(er|re)\b.*|^(left|departed( from)?|leave) (the )?sorting cent(er|re)\b.*", "A quitté le centre de tri"),
    (r"^(package |parcel )?(arrived|arrive) at (the )?(departure|origin) (transport )?hub\b.*|^arrived at departure airport\b.*", "Arrivé au hub de départ"),
    (r"^(package |parcel )?(left|departed( from)?|leave) (the )?(departure|origin) (transport )?hub\b.*", "A quitté le hub de départ"),
    (r"^(handed over to|hand over to|delivered to) (the )?(airline|carrier|line ?haul)\b.*", "Remis à la compagnie aérienne"),
    (r"^(arrived|arrive) (at|in) (the )?destination (country|airport|hub)\b.*", "Arrivé dans le pays de destination"),
    (r"^(flight )?(departed|departure)\b.*|.*\bflight (has )?departed\b.*", "Avion parti"),
    (r"^(flight )?(arrived|arrival)\b.*(destination|airport).*|.*\bflight (has )?arrived\b.*", "Avion arrivé à destination"),
    (r"^(arrived|arrive) at (the )?(linehaul|line haul|transit) (office|hub)\b.*", "Arrivé au hub de transit"),
    (r"^(left|departed|leave) (from )?(the )?(linehaul|line haul|transit) (office|hub)\b.*", "A quitté le hub de transit"),
    (r"^export customs clearance (started|in progress)\b.*", "Dédouanement export en cours"),
    (r"^export customs clearance (success|completed|complete)\b.*|^export clearance success\b.*", "Dédouanement export terminé"),
    (r"^import customs clearance (started|in progress)\b.*|^(customs clearance|clearance) (started|in progress|processing)\b.*", "Dédouanement en cours"),
    (r"^import customs clearance (success|completed|complete)\b.*|^(customs )?clearance (success|completed|complete)\b.*|"
     r"^released (from|by) customs\b.*", "Dédouanement terminé"),
    (r".*\b(held|detained) (by|at|in) customs\b.*", "Retenu en douane"),
    (r"^(handed over to|hand over to|received by|transferred to) (the )?(last[- ]mile|local|delivery|domestic) (courier|carrier|company)\b.*",
     "Remis au transporteur local"),
    (r"^(arrived|arrive) at (the )?(local )?(delivery|distribution) (center|centre|station|hub|facility)\b.*", "Arrivé au centre de distribution"),
    (r"^(arrived|arrive) at (the )?(post office|delivery office)\b.*", "Arrivé au bureau de poste"),
    (r"^in transit\b.*|^(package|parcel) (is )?in transit\b.*", "En transit"),
    (r"^(processing|processed) at\b.*|^(package|parcel) (is )?(being )?processed\b.*", "En cours de traitement"),
    (r"^(arrived|arrive) at\b.*", "Arrivé au centre"),
    (r"^(departed|left|leave)\b.*", "Parti du centre"),
    (r"^(returned|return(ing)?) to (the )?sender\b.*", "Retourné à l'expéditeur"),
]
FR_STAGES = {"in transit": "En transit", "delivered": "Livré", "out for delivery": "En cours de livraison",
             "picked up": "Enlevé", "info received": "Informations reçues", "pending": "En attente",
             "exception": "Incident", "customs": "Douane", "shipped": "Expédié", "returned": "Retourné"}
ENGLISH = re.compile(r"\b(the|of|has|been|was|is|at|by|from|to|in|package|parcel|item|order|arrived|departed|left|"
                     r"accepted|delivered|delivery|sorting|center|centre|customs|clearance|carrier|shipment|"
                     r"received|transit|hub|flight|out|ready|pick|attempt|processing|inbound|outbound)\b", re.I)
FRENCH = re.compile(r"[éèêàçùûôî]|\b(le|la|les|du|des|au|aux|est|colis|votre|envoi|été)\b", re.I)
_TR_CACHE: dict = {}


def _google_fr(text: str) -> str:
    """Google's free web translation (no key). Original text back on any failure."""
    url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=fr&dt=t&q="
           + urllib.parse.quote(text))
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=8) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        out = "".join(part[0] for part in data[0] if part and part[0]).strip()
        return out or text
    except Exception:  # noqa: BLE001 - offline, blocked, format changed: keep the English
        return text


def to_french(text: str) -> str:
    """A carrier's sentence in French (unchanged if it already is, or empty)."""
    s = (text or "").strip()
    if not s or FRENCH.search(s) or not ENGLISH.search(s):
        return s
    if s in _TR_CACHE:
        return _TR_CACHE[s]
    low = s.lower().rstrip(".")
    fr = next((tr for pat, tr in FR_PHRASES if re.fullmatch(pat, low)), None)
    if fr is None:
        fr = FR_STAGES.get(low) or _google_fr(s)
    _TR_CACHE[s] = fr
    return fr


def _frenchify(events: list) -> None:
    labels = {e["label"] for e in events if e.get("label")}
    with ThreadPoolExecutor(max_workers=6) as pool:  # unknown sentences go online in parallel
        fr = dict(zip(labels, pool.map(to_french, labels)))
    for e in events:
        if e.get("label"):
            e["label"] = fr[e["label"]]
        if e.get("stage"):
            e["stage"] = FR_STAGES.get(e["stage"].strip().lower(), e["stage"])


# ---------------------------------------------------------------- main entry

def track(number: str, dhl_key: str = "", kd_key: str = "", kd_secret: str = "", page_text=None) -> dict:
    n = clean(number)
    if len(n) < 6:
        return {"number": n, "ok": False, "error": "numéro trop court"}
    g = guess(n)
    calls = {"laposte": lambda: laposte(n), "cainiao": lambda: cainiao(n), "dhl": lambda: dhl(n, dhl_key),
             "gls": lambda: gls(n), "4px": lambda: fourpx(n), "bpost": lambda: bpost(n)}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {s: pool.submit(calls[s]) for s in g["sources"]}
        results = []
        for name, fut in futures.items():
            try:
                results.append(fut.result())
            except Exception as err:  # network down, site changed...
                results.append({"source": name, "found": False, "message": f"indisponible ({err.__class__.__name__})"})
    # AliExpress parcel handed to La Poste with a new number: add that leg too
    for r in list(results):
        for other in r.get("handoff") or []:
            extra = laposte(other)
            if extra.get("found"):
                extra["source"] = f"La Poste ({other})"
                for e in extra["events"]:
                    e["source"] = extra["source"]
                results.append(extra)

    # Carriers that block direct access: read their own page in the app's hidden browser
    if page_text and not any(r.get("found") for r in results):
        for carrier in (c for c in g["carriers"] if c in BROWSER_PAGES):
            try:
                res = browser_track(carrier, n, page_text)
            except Exception as err:
                res = {"source": carrier, "found": False, "message": f"lecture de la page impossible ({err.__class__.__name__})"}
            results.append(res)
            if res.get("found"):
                break

    # Nothing free knew it: ask KeyDelivery (FedEx, UPS, Mondial Relay, DPD...) if set up
    if kd_key and kd_secret and not any(r.get("found") for r in results):
        try:
            results.append(kd100(n, kd_key, kd_secret))
        except Exception as err:
            results.append({"source": "KeyDelivery", "found": False, "message": f"indisponible ({err.__class__.__name__})"})

    found = [r for r in results if r.get("found")]
    _frenchify([e for r in found for e in r.get("events") or []])  # before merging: same step, two languages
    events, seen = [], set()
    for r in found:
        for e in r.get("events") or []:
            key = (e["date"][:16], e["label"].strip().lower())
            if e["label"] and key not in seen:
                seen.add(key)
                events.append(e)
    events.sort(key=lambda e: e["date"], reverse=True)

    last_label = events[0]["label"] if events else ""
    delivered = any(r.get("delivered") for r in found) or bool(
        last_label and DELIVERED.search(last_label) and not ATTEMPT.search(last_label))
    if delivered:
        state = "livre"
    elif last_label and ATTEMPT.search(last_label):
        state = "a_retirer"
    elif events and PROBLEM.search(events[0]["label"]):
        state = "probleme"
    elif events:
        state = "en_route"
    else:
        state = "inconnu"
    carriers = [r["source"] for r in found]  # only a carrier that answered: the shape alone is a guess
    names = [c for c in g["carriers"] if c in LINKS]
    if not found and not [c for c in names if c != "AliExpress / Cainiao"]:
        names = list(LINKS)  # shape unknown and nothing found: offer every carrier's page
    if "17TRACK (tous transporteurs)" not in names:
        names.append("17TRACK (tous transporteurs)")
    links = [{"name": c, "url": LINKS[c].format(n=urllib.parse.quote(n))} for c in names]
    return {
        "number": n, "ok": True, "state": state, "carriers": carriers,
        "guess": g["carriers"], "events": events,
        "last": events[0] if events else None,
        "estimated": next((r.get("estimated") for r in found if r.get("estimated")), ""),
        "product": next((r.get("product") for r in found if r.get("product")), ""),
        "origin": next((r.get("origin") for r in found if r.get("origin")), ""),
        "messages": [f"{r['source']}: {r.get('message')}" for r in results if not r.get("found") and r.get("message")],
        "links": links,
        "checked": datetime.now().isoformat(timespec="minutes"),
    }


if __name__ == "__main__":
    import sys
    print(json.dumps(track(sys.argv[1] if len(sys.argv) > 1 else "LP00648612345678"), ensure_ascii=False, indent=1))
