"""Suivi Colis: a desktop window to follow every parcel from one place.

Paste a tracking number (La Poste, Colissimo, Chronopost, AliExpress / Cainiao,
DHL...), the app finds the carrier, fetches the history and keeps the parcel in
a list that refreshes itself. Parcels are saved in %APPDATA%\\SuiviColis.

Run:  python app.py      (needs pywebview)
      python app.py --fond   refresh everything with no window, then quit (for a scheduled background refresh)
Exe:  python build_exe.py
"""
import json
import os
import re
import sys
import threading
import time
import uuid
import webbrowser

import webview

import mailscan
import notify
import sync
import tracker

if getattr(sys, "frozen", False):
    BUNDLE = sys._MEIPASS
else:
    BUNDLE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SuiviColis")
DATA_FILE = os.path.join(DATA_DIR, "colis.json")
_LOCK = threading.Lock()
_BROWSER_LOCK = threading.Lock()
CLICK_JS = """(() => {{ const re = new RegExp({pattern}, "i");
  const b = [...document.querySelectorAll("button, a, [role=button]")].find(e => re.test(e.innerText || ""));
  if (b) {{ b.click(); return true; }} return false; }})()"""
TEXT_JS = "document.body ? document.body.innerText : ''"


def page_text(url: str, click: str = "", done: str = "", fail: str = "", timeout: float = 40) -> str:
    """Open a carrier's tracking page in a hidden window (a real browser, so sites that
    block scripts let it in), click its "details" button, and return the visible text."""
    with _BROWSER_LOCK:  # one page at a time
        win = webview.create_window("Suivi Colis - lecture", url, hidden=True)
        text, clicked, start = "", False, time.time()
        try:
            while time.time() - start < timeout:
                time.sleep(1)
                try:
                    text = win.evaluate_js(TEXT_JS) or ""
                except Exception:
                    continue
                if fail and re.search(fail, text, re.I) and not (done and re.search(done, text)):
                    break
                if done and re.search(done, text):
                    time.sleep(1.5)  # let the last rows render
                    text = win.evaluate_js(TEXT_JS) or text
                    break
                if click and not clicked and re.search(click, text, re.I):
                    clicked = bool(win.evaluate_js(CLICK_JS.format(pattern=json.dumps(click))))
        finally:
            win.destroy()
        return text


def _load() -> dict:
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.setdefault("parcels", [])
    data.setdefault("ignored", [])  # numbers found in mails that the user did not want
    data.setdefault("settings", {})
    data.setdefault("removed", {})  # number -> when it was deleted (so the phone deletes it too)
    data.setdefault("settings_at", "")
    for key in ("dhl_key", "kd_key", "kd_secret", "sync_code", "sync_url"):
        data["settings"].setdefault(key, "")
    return data


def _save(data: dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATA_FILE)


NOTIFY_TITLES = {"livre": "Colis livré", "a_retirer": "Colis à retirer", "probleme": "Problème sur un colis"}


QUIET = False  # background mode: a helper program tells the phone, no toast on the PC


def _notify_change(parcel: dict, before, after):
    """Toast when a parcel reaches a state worth knowing. Not on its first check (just added)."""
    if QUIET or not before or before == after or after not in NOTIFY_TITLES:
        return
    last = (parcel["result"].get("last") or {}).get("label", "")
    notify.toast(f"{NOTIFY_TITLES[after]} : {parcel.get('name') or parcel['number']}", last)


_SYNC_TIMER = None
_SYNC_STATE = {"ok": None, "at": "", "error": ""}


def _do_sync() -> dict:
    res = sync.sync_now(_load, _save, _LOCK)
    _SYNC_STATE.update({"ok": res["ok"], "at": res.get("at", _SYNC_STATE["at"]), "error": res.get("error", "")})
    return res


def _sync_soon(delay: float = 3):
    """A change was made: send it to the phone a few seconds later (several changes, one sync)."""
    global _SYNC_TIMER
    if _SYNC_TIMER:
        _SYNC_TIMER.cancel()
    _SYNC_TIMER = threading.Timer(delay, _do_sync)
    _SYNC_TIMER.daemon = True
    _SYNC_TIMER.start()


def _ensure_sync_code():
    with _LOCK:
        data = _load()
        if not data["settings"].get("sync_code"):
            data["settings"]["sync_code"] = sync.new_code()
            _save(data)


class Api:
    """Called from the page (window.pywebview.api.*). Every method returns plain JSON."""

    def list(self):
        with _LOCK:
            return _load()["parcels"]

    def add(self, numbers: str, name: str = ""):
        """One or several numbers (pasted list, separated by spaces, commas or lines)."""
        wanted = [tracker.clean(n) for n in re.split(r"[\s,;]+", numbers or "")]
        wanted = [n for n in wanted if len(n) >= 6]
        with _LOCK:
            data = _load()
            known = {p["number"] for p in data["parcels"]}
            added = []
            for n in wanted:
                if n in known:
                    continue
                parcel = {"id": uuid.uuid4().hex[:10], "number": n, "name": (name or "").strip()[:80],
                          "name_at": sync.now(), "added": sync.now(), "result": None}
                data["parcels"].insert(0, parcel)
                known.add(n)
                added.append(parcel["id"])
            _save(data)
        for pid in added:
            self.refresh(pid)
        if added:
            _sync_soon()
        return {"added": added, "skipped": len(wanted) - len(added)}

    def scan_mail(self, days: int = 30):
        """Tracking numbers found in the Outlook mailboxes, minus the known and ignored ones."""
        res = mailscan.scan(int(days))
        with _LOCK:
            data = _load()
            skip = {p["number"] for p in data["parcels"]} | set(data["ignored"])
        res["found"] = [f for f in res["found"] if f["number"] not in skip]
        return res

    def add_found(self, chosen: list, ignored: list):
        """Add the numbers ticked in the mail list; remember the others so they stay hidden."""
        with _LOCK:
            data = _load()
            data["ignored"] = sorted(set(data["ignored"]) | {tracker.clean(n) for n in ignored or []})[-500:]
            _save(data)
        _sync_soon()
        added = []
        for item in chosen or []:
            added += self.add(item.get("number", ""), item.get("name", ""))["added"]
        return {"added": added}

    def refresh(self, pid: str):
        with _LOCK:
            data = _load()
            parcel = next((p for p in data["parcels"] if p["id"] == pid), None)
            keys = data["settings"]
        if not parcel:
            return None
        result = tracker.track(parcel["number"], keys.get("dhl_key", ""),  # network: outside the lock
                               keys.get("kd_key", ""), keys.get("kd_secret", ""), page_text=page_text)
        old = {}
        with _LOCK:
            data = _load()
            for p in data["parcels"]:
                if p["id"] == pid:
                    # A failed refresh keeps the last good history instead of wiping it
                    old = p.get("result") or {}
                    if not result.get("events") and old.get("events"):
                        old["messages"] = result.get("messages", [])
                        old["checked"] = result.get("checked")
                        result = old
                    p["result"] = result
                    parcel = p
            _save(data)
        if parcel.get("result") is result:
            _notify_change(parcel, old.get("state"), result.get("state"))
        _sync_soon(10)
        return parcel

    def refresh_all(self, include_delivered: bool = False):
        ids = [p["id"] for p in self.list()
               if include_delivered or (p.get("result") or {}).get("state") != "livre"]
        for pid in ids:
            self.refresh(pid)
        _do_sync()
        return self.list()

    def rename(self, pid: str, name: str):
        with _LOCK:
            data = _load()
            for p in data["parcels"]:
                if p["id"] == pid:
                    p["name"] = (name or "").strip()[:80]
                    p["name_at"] = sync.now()
            _save(data)
        _sync_soon()
        return True

    def remove(self, pid: str):
        with _LOCK:
            data = _load()
            for p in data["parcels"]:
                if p["id"] == pid:
                    data["removed"][p["number"]] = sync.now()
            data["parcels"] = [p for p in data["parcels"] if p["id"] != pid]
            _save(data)
        _sync_soon()
        return True

    def open_link(self, url: str):
        if re.match(r"https://", url or ""):
            webbrowser.open(url)
        return True

    def get_settings(self):
        with _LOCK:
            return _load()["settings"]

    def save_settings(self, settings: dict):
        with _LOCK:
            data = _load()
            before = {k: data["settings"].get(k, "") for k in sync.SHARED_SETTINGS}
            for key in ("dhl_key", "kd_key", "kd_secret", "sync_code", "sync_url"):
                data["settings"][key] = str((settings or {}).get(key, "")).strip()
            data["settings"]["sync_code"] = data["settings"]["sync_code"].upper()
            if before != {k: data["settings"][k] for k in sync.SHARED_SETTINGS}:
                data["settings_at"] = sync.now()
            _save(data)
        _do_sync()
        return True

    def sync(self):
        """Pull what the phone changed, send what the PC changed. Returns the status and the list."""
        res = _do_sync()
        return {"sync": res, "parcels": self.list()}

    def sync_status(self):
        return _SYNC_STATE

    def info(self):
        return {"platform": "pc"}


def background_refresh():
    """SuiviColis.exe --fond: refresh every parcel with no window (FedEx included, through
    the hidden browser), then quit. Meant for a scheduled task, every 30 min."""
    global QUIET
    QUIET = True
    host = webview.create_window("Suivi Colis", html="", hidden=True)  # keeps the GUI loop alive

    def work():
        try:
            _ensure_sync_code()
            _do_sync()  # parcels added on the phone get refreshed too
            Api().refresh_all()  # ends with a sync: the phone sees the news
        finally:
            host.destroy()

    webview.start(work)


def main():
    if "--fond" in sys.argv:
        background_refresh()
        return
    _ensure_sync_code()
    with open(os.path.join(BUNDLE, "ui.html"), encoding="utf-8") as f:
        html = f.read()
    webview.create_window("Suivi Colis", html=html, js_api=Api(), width=1060, height=760,
                          min_size=(420, 520), background_color="#0b1220")
    webview.start()


if __name__ == "__main__":
    main()
