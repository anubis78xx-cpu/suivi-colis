"""Suivi Colis sync: the same parcel list on the PC and on the phone.

Both apps keep their own copy and meet on the StreamHub sync service of your own
AWS server (streamhub/server/sync_server.py), with a sync code of their own. That
service stores one JSON document per code with a version number; a write based on
an old version is refused (409) and the app merges again.

Shared part of the data (the rest, like the sync code itself, stays local):
    parcels   [{id, number, name, name_at, added, result}]
    removed   {number: when}   a parcel deleted on one side disappears on the other
    ignored   [numbers]        mail numbers the user did not want (PC)
    settings  {dhl_key, kd_key, kd_secret} + settings_at

The same merge exists in JavaScript for the phone (android/app/src/main/assets/android_api.js):
keep both in step.
"""
import json
import secrets
import time
import urllib.error
import urllib.request

DEFAULT_URL = ""
SHARED_SETTINGS = ("dhl_key", "kd_key", "kd_secret")
TIMEOUT = 15


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def new_code() -> str:
    """Same shape as the StreamHub codes: 5 groups of 4 letters or digits."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(5))


def shared(data: dict) -> dict:
    s = data.get("settings") or {}
    return {
        "parcels": data.get("parcels") or [],
        "removed": data.get("removed") or {},
        "ignored": data.get("ignored") or [],
        "settings": {k: s.get(k, "") for k in SHARED_SETTINGS},
        "settings_at": data.get("settings_at") or "",
    }


def _checked(p: dict) -> str:
    return (p.get("result") or {}).get("checked") or ""


def merge(a: dict, b: dict) -> dict:
    """Two shared states -> one. Same result whatever the order (ties go to `a`)."""
    a, b = shared(a or {}), shared(b or {})
    removed = dict(a["removed"])
    for n, when in b["removed"].items():
        if when > removed.get(n, ""):
            removed[n] = when
    by_number = {}
    for p in a["parcels"] + b["parcels"]:
        other = by_number.get(p["number"])
        if other is None:
            by_number[p["number"]] = dict(p)
            continue
        first, second = (other, p) if (other.get("added") or "") <= (p.get("added") or "") else (p, other)
        out = dict(first)  # the oldest copy keeps its id and date
        named = p if (p.get("name_at") or "") > (other.get("name_at") or "") else other
        out["name"], out["name_at"] = named.get("name", ""), named.get("name_at", "")
        fresh = p if _checked(p) > _checked(other) else other
        out["result"] = fresh.get("result")
        by_number[p["number"]] = out
    parcels = [p for p in by_number.values()
               if not (p["number"] in removed and removed[p["number"]] >= (p.get("added") or ""))]
    parcels.sort(key=lambda p: (p.get("added") or "", p["number"]), reverse=True)
    newest = a if a["settings_at"] >= b["settings_at"] else b
    return {
        "parcels": parcels,
        "removed": {n: w for n, w in sorted(removed.items(), key=lambda x: x[1])[-1000:]},
        "ignored": sorted(set(a["ignored"]) | set(b["ignored"]))[-500:],
        "settings": newest["settings"],
        "settings_at": newest["settings_at"],
    }


def _call(method: str, url: str, code: str, body=None):
    req = urllib.request.Request(url + "/state", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {code}", "Content-Type": "application/json",
                                          "User-Agent": "SuiviColis-PC"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


def sync_now(load, save, lock) -> dict:
    """Pull, merge, push. load/save/lock are the app's own (colis.json). Returns a status dict."""
    with lock:
        settings = load()["settings"]
    code, url = settings.get("sync_code", ""), (settings.get("sync_url") or DEFAULT_URL).rstrip("/")
    if not code:
        return {"ok": False, "error": "pas de code de synchro"}
    try:
        for _ in range(4):
            status, doc = _call("GET", url, code)
            if status != 200:
                return {"ok": False, "error": (doc or {}).get("error") or f"serveur: erreur {status}"}
            remote = doc.get("state")
            with lock:
                data = load()
                merged = merge(shared(data), remote or {})
                data.update({k: v for k, v in merged.items() if k != "settings"})
                data["settings"].update(merged["settings"])  # sync code and address stay local
                save(data)
            if remote is not None and json.dumps(merge(remote, {}), sort_keys=True) == json.dumps(merged, sort_keys=True):
                return {"ok": True, "at": now()}
            status, doc = _call("PUT", url, code, {"base": doc.get("v", 0), "state": merged})
            if status == 200:
                return {"ok": True, "at": now()}
            if status != 409:
                return {"ok": False, "error": (doc or {}).get("error") or f"serveur: erreur {status}"}
        return {"ok": False, "error": "trop de changements en même temps, réessaie"}
    except (urllib.error.URLError, OSError, ValueError) as err:
        return {"ok": False, "error": f"serveur injoignable ({err.__class__.__name__})"}
