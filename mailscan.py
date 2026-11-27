"""Find tracking numbers in the classic Outlook mailboxes (all stores, read only).

Looks at the inbox of every store for the last days, keeps the mails that talk
about a shipment, and pulls out the numbers that look like tracking numbers.
Reading a mail through COM does not mark it as read; nothing is ever changed.

Strict formats (S10 postal, Colissimo, Cainiao LP..., UPS 1Z...) are accepted
anywhere in the mail. Plain digit strings (FedEx, GLS, DPD, Mondial Relay...)
only next to a word like "suivi" or "tracking", or inside a tracking link, so
order numbers, phone numbers and prices are left out.
"""
import datetime as dt
import re

OL_INBOX = 6
SHIPPING = re.compile(r"exp[ée]di|suivi|colis|livraison|tracking|track|shipped|shipment|en route|"
                      r"transporteur|parcel|package|delivery|envoi", re.I)
STRICT = re.compile(r"\b(?:[A-Z]{2}\d{9}[A-Z]{2}|\d[A-Z]\d{11}|LP\d{14}|1Z[0-9A-Z]{16}|4PX\d{10,20}[A-Z]{0,2}|"
                    r"(?:CN|AE|YT|UB|LX|LY|UE|SY|CAINIAO)[0-9A-Z]{10,22}|JJD\d{10,20}|TBA\d{9,12})\b")
NEAR = re.compile(r"(?:n[°o]\.?\s*(?:de\s+)?(?:suivi|colis|tracking)|num[ée]ro\s+de\s+(?:suivi|colis|tracking)|"
                  r"tracking(?:\s+(?:number|no\.?|id|code))?|suivi|track(?:ing)?\s*#|waybill|awb|"
                  r"lettre\s+de\s+transport)\W{0,30}([A-Z0-9][A-Z0-9 -]{6,30}[A-Z0-9])", re.I)
LINK = re.compile(r"(?<=[?&#])(?:trknbr|tracknum|trackingnumber|tracking_number|tracking-id|trackingid|code|match|"
                  r"numeroExpedition|numColis|nums|mailNoList|itemCode|parcelNumber|id)=([A-Za-z0-9]{8,30})", re.I)
# Number in the link path: dpd.fr/traces_10104010433447 (Lidl), .../tracking/XXXX
LINK_PATH = re.compile(r"(?:/traces?_|/track(?:ing)?/|/suivi/)([A-Za-z0-9]{8,30})(?=[?#&/\"]|$)", re.I)
URL = re.compile(r"https?://[^\s<>\"']+", re.I)
TRACKING_SITE = re.compile(r"fedex|ups\.com|laposte|colissimo|chronopost|dhl|gls-group|dpd|mondialrelay|"
                           r"colisprive|cainiao|17track|4px|parcelsapp|track|suivi", re.I)
# Numbers that are clearly something else (dates, phone numbers, amounts)
NOISE = re.compile(r"^(?:0[1-9]\d{8}|33\d{9}|20\d{6}|\d{1,7})$")
# Order numbers ("Commande 3077...") and AliExpress product ids (1005..., 16 digits) are no parcels
ORDER = re.compile(r"(?:commande|order|cmd)\s*(?:n[°o]\.?\s*)?[:#]?\s*([A-Z0-9-]{6,30})", re.I)
ALI_ID = re.compile(r"^1005\d{12}$")
# AliExpress never puts the tracking number in its mails, only the order: the site has it
ALI_SHIPPED = re.compile(r"(?:commande|order)\s*#?\s*(\d{12,20})\s*:?\s*(?:commande\s+)?(?:exp[ée]di[ée]e|shipped)", re.I)


def _clean(n: str) -> str:
    return re.sub(r"[\s-]", "", n).upper()


def _plausible(n: str) -> bool:
    if not 8 <= len(n) <= 30 or NOISE.match(n):
        return False
    if n.isalpha():
        return False
    digits = sum(c.isdigit() for c in n)
    return digits >= 6  # tracking numbers are mostly digits; order refs like P2TGFP6H are not


def numbers_in(text: str) -> list:
    found = []
    for m in STRICT.finditer(text):
        found.append(m.group(0))
    for m in NEAR.finditer(text):
        found.append(_clean(m.group(1)))
    for url in URL.findall(text):
        # only links to a tracking page, not every link in a newsletter; images are tracking
        # pixels (Chronopost tag.gif?...&ID=3828294338): their ID is no parcel
        if TRACKING_SITE.search(url) and not re.search(r"\.(?:gif|png|jpe?g)\b|tagmail", url, re.I):
            for m in (*LINK.finditer(url), *LINK_PATH.finditer(url)):
                found.append(_clean(m.group(1)))
    orders = {_clean(m.group(1)) for m in ORDER.finditer(text)}
    out = []
    for n in found:
        if _plausible(n) and n not in out and n not in orders and not ALI_ID.match(n):
            out.append(n)
    return out


def _iso(value) -> str:
    try:
        return dt.datetime(value.year, value.month, value.day, value.hour, value.minute).isoformat(timespec="minutes")
    except Exception:
        return ""


STALE_DAYS = 3


def scan(days: int = 30, max_per_store: int = 400) -> dict:
    """Return {"found": [{number, sender, subject, received, store}],
    "ali_orders": [{order, received, store}], "errors": [...]}."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return {"found": [], "errors": ["pywin32 manquant: la recherche dans les mails est indisponible"]}
    pythoncom.CoInitialize()  # called from a worker thread
    try:
        try:
            ns = win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")
        except Exception as err:
            return {"found": [], "errors": [f"Outlook injoignable ({err.__class__.__name__})"]}
        cutoff = dt.datetime.now() - dt.timedelta(days=days)
        found, errors, seen, ali, stale = [], [], set(), [], []
        for store in ns.Stores:
            try:
                inbox = store.GetDefaultFolder(OL_INBOX)
            except Exception:
                continue
            try:
                items = inbox.Items
                items.Sort("[ReceivedTime]", True)
            except Exception as err:
                errors.append(f"{store.DisplayName}: {err.__class__.__name__}")
                continue
            for i, item in enumerate(items):
                if i >= max_per_store:
                    break
                try:
                    received = item.ReceivedTime
                    day = dt.datetime(received.year, received.month, received.day)
                    # newest mail several days old: this mailbox's sync is probably stuck (Gmail 800CCC0F)
                    if i == 0 and dt.datetime.now() - day > dt.timedelta(days=STALE_DAYS):
                        stale.append(f"{store.DisplayName} (dernier mail le {day:%d/%m})")
                    if day < cutoff:
                        break
                    subject = item.Subject or ""
                    body = item.Body or ""
                except Exception:
                    continue  # meeting requests, reports... no ReceivedTime or Body
                shipped = ALI_SHIPPED.search(subject)
                if shipped and not any(a["order"] == shipped.group(1) for a in ali):
                    ali.append({"order": shipped.group(1), "received": _iso(received), "store": store.DisplayName})
                if not SHIPPING.search(subject + " " + body[:3000]):
                    continue
                for n in numbers_in(subject + "\n" + body[:20000]):
                    if n in seen:
                        continue
                    seen.add(n)
                    try:
                        sender = item.SenderName or ""
                    except Exception:
                        sender = ""
                    found.append({"number": n, "sender": sender[:60], "subject": subject[:120],
                                  "received": _iso(received), "store": store.DisplayName})
        return {"found": found, "ali_orders": ali, "errors": errors, "stale": stale}
    finally:
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    import json
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(scan(int(sys.argv[1]) if len(sys.argv) > 1 else 30), ensure_ascii=False, indent=1))
