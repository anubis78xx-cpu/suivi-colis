"""Builds the Suivi Colis phone app (APK) and, with --publish, puts it on your own server
so the phones that have it get the update.

    python colis/android/build_apk.py                       build colis/dist/SuiviColis-<v>.apk
    python colis/android/build_apk.py --publish "notes"     build, then publish as the new version

Before each new version: raise versionCode (+1) and versionName in app/build.gradle,
or the phones will not see an update.

What it does:
  1. assets/index.html  = colis/ui.html (the PC page) + android_api.js + tracker.js
  2. assets/config.json = sync code and server of the PC app (%APPDATA%/SuiviColis/colis.json),
     and the secret update address. Generated, never committed.
  3. icons from colis/build_exe.py (same icon as the PC)
  4. gradle assembleRelease (JDK 17, Gradle 8.11.1 and the SDK in %LOCALAPPDATA%/Android),
     signed with this PC's debug key, the same every time, so updates install over the old app
  5. --publish: copies the APK and version.json to /opt/apps/suivicolis-<token>/ on the
     server (Caddy serves /apps/), and removes the older APKs there.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
COLIS = os.path.dirname(HERE)
ASSETS = os.path.join(HERE, "app", "src", "main", "assets")
RES = os.path.join(HERE, "app", "src", "main", "res")
TOOLS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android")
DATA_FILE = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SuiviColis", "colis.json")
SSH_KEY = os.path.join(os.path.expanduser("~"), ".ssh", "server-key.pem")

sys.path.insert(0, COLIS)
import sync  # noqa: E402  (colis/sync.py)


def version():
    gradle = open(os.path.join(HERE, "app", "build.gradle"), encoding="utf-8").read()
    return int(re.search(r"versionCode (\d+)", gradle).group(1)), re.search(r'versionName "([^"]+)"', gradle).group(1)


def pc_settings():
    """Sync code and server of the PC app; creates the code and the update token if missing."""
    try:
        data = json.load(open(DATA_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        data = {"parcels": [], "settings": {}}
    st = data.setdefault("settings", {})
    changed = False
    if not st.get("sync_code"):
        st["sync_code"], changed = sync.new_code(), True
    if not st.get("update_token"):
        st["update_token"], changed = secrets.token_hex(8), True
    if changed:
        os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)
        tmp = DATA_FILE + ".tmp"
        json.dump(data, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(tmp, DATA_FILE)
    sync_url = (st.get("sync_url") or sync.DEFAULT_URL).rstrip("/")
    server = sync_url.rsplit("/streamhub-sync", 1)[0]
    folder = f"suivicolis-{st['update_token']}"
    return {"sync_code": st["sync_code"], "sync_url": sync_url,
            "update_url": f"{server}/apps/{folder}", "folder": folder, "host": re.sub(r"^https?://", "", server)}


def write_assets(cfg):
    ui = open(os.path.join(COLIS, "ui.html"), encoding="utf-8").read()
    hook = '<script src="android_api.js"></script>\n<script src="tracker.js"></script>\n<script>'
    assert ui.count("<script>") == 1, "ui.html: one inline <script> expected"
    open(os.path.join(ASSETS, "index.html"), "w", encoding="utf-8").write(ui.replace("<script>", hook))
    json.dump({k: cfg[k] for k in ("sync_code", "sync_url", "update_url")},
              open(os.path.join(ASSETS, "config.json"), "w", encoding="utf-8"))


def write_icons():
    import build_exe  # colis/build_exe.py: the PC icon
    from PIL import Image
    tmp = os.path.join(tempfile.mkdtemp(), "colis.ico")
    build_exe.make_icon(tmp)
    big = Image.open(tmp)
    big.size = max(big.ico.sizes())
    big = big.convert("RGBA")
    for folder, size in (("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)):
        os.makedirs(os.path.join(RES, f"mipmap-{folder}"), exist_ok=True)
        big.resize((size, size), Image.LANCZOS).save(os.path.join(RES, f"mipmap-{folder}", "ic_launcher.png"))


def gradle_build():
    jdk = next(os.path.join(TOOLS, d) for d in os.listdir(TOOLS) if d.startswith("jdk-17"))
    gradle = next(os.path.join(TOOLS, d, "bin", "gradle.bat") for d in os.listdir(TOOLS) if d.startswith("gradle-"))
    env = {**os.environ, "JAVA_HOME": jdk}
    subprocess.run([gradle, "-p", HERE, "assembleRelease", "-q"], check=True, env=env)
    return os.path.join(HERE, "app", "build", "outputs", "apk", "release", "app-release.apk")


def ssh(cfg, *args):
    ip = cfg["host"].split(".sslip.io")[0].replace("-", ".")
    return ["-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *args], f"ubuntu@{ip}"


def publish(cfg, apk, code, name, notes):
    tmp = tempfile.mkdtemp()
    vfile = os.path.join(tmp, "version.json")
    json.dump({"code": code, "name": name, "apk": os.path.basename(apk), "notes": notes},
              open(vfile, "w", encoding="utf-8"), ensure_ascii=False)
    opts, target = ssh(cfg)
    subprocess.run(["scp", *opts, apk, vfile, f"{target}:/tmp/"], check=True)
    folder = f"/opt/apps/{cfg['folder']}"
    script = (f"set -e; sudo mkdir -p {folder}; "
              f"sudo find {folder} -name 'SuiviColis-*.apk' ! -name '{os.path.basename(apk)}' -delete; "
              f"sudo mv /tmp/{os.path.basename(apk)} /tmp/version.json {folder}/; "
              f"sudo chmod 644 {folder}/*; sudo chmod 755 /opt/apps {folder}")
    subprocess.run(["ssh", *opts, target, script], check=True)


def main():
    code, name = version()
    cfg = pc_settings()
    write_assets(cfg)
    write_icons()
    built = gradle_build()
    os.makedirs(os.path.join(COLIS, "dist"), exist_ok=True)
    apk = os.path.join(COLIS, "dist", f"SuiviColis-{name}.apk")
    shutil.copy2(built, apk)
    out = {"success": True, "apk": apk, "version": name, "code": code, "size": os.path.getsize(apk)}
    if "--publish" in sys.argv:
        i = sys.argv.index("--publish")
        notes = sys.argv[i + 1] if len(sys.argv) > i + 1 else ""
        publish(cfg, apk, code, name, notes)
        out["published"] = f"{cfg['update_url']}/version.json"
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
