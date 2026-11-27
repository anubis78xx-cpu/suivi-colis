"""Builds dist/SuiviColis.exe (single file) with PyInstaller, then installs it.

Uses the StreamHub build venv (pywebview + PyInstaller + Pillow), kept outside the repo:
    & "$env:LOCALAPPDATA\\StreamHub-build\\venv\\Scripts\\python.exe" colis\\build_exe.py

Install = copy to %LOCALAPPDATA%\\Programs\\SuiviColis plus Desktop and Start menu shortcuts.
"""
import json
import math
import os
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "SuiviColis-build")
INSTALL = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "Programs", "SuiviColis")


def _squircle(size, n=5.0, pad=28):
    """Rounded-square (superellipse) mask, like Windows 11 and phone icons."""
    big = size * 4
    img = Image.new("L", (big, big), 0)
    r = big / 2 - pad * 4
    pts = []
    for i in range(720):
        t = 2 * math.pi * i / 720
        c, s = math.cos(t), math.sin(t)
        pts.append((big / 2 + math.copysign(abs(c) ** (2 / n) * r, c),
                    big / 2 + math.copysign(abs(s) ** (2 / n) * r, s)))
    ImageDraw.Draw(img).polygon(pts, fill=255)
    return img.resize((size, size), Image.LANCZOS)


def _gradient(size, c1, c2, angle):
    a = math.radians(angle)
    dx, dy = math.cos(a), math.sin(a)
    ramp = Image.linear_gradient("L").resize((size, size))  # 0 at top -> 255 at bottom
    # project each pixel on the gradient direction, built from two linear ramps
    horiz = ramp.rotate(90)
    t = Image.blend(horiz, ramp, abs(dy) / (abs(dx) + abs(dy)))
    if dx < 0:
        t = t.transpose(Image.FLIP_LEFT_RIGHT)
    return Image.composite(Image.new("RGB", (size, size), c2), Image.new("RGB", (size, size), c1), t)


def make_icon(path):
    """A white parcel in motion (speed lines) on a sunset gradient, orange to pink."""
    S = 1024
    bg = _gradient(S, (251, 146, 60), (236, 72, 153), 60).convert("RGBA")
    art = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(art)
    for i, (y, length) in enumerate(((430, 230), (540, 300), (650, 190))):  # speed lines
        d.rounded_rectangle((150, y - 22, 150 + length, y + 22), radius=22, fill=(255, 255, 255, 170 - i * 30))
    cx, cy, w, h = 600, 380, 230, 240  # isometric box: top, left and right faces
    d.polygon([(cx, cy - h * 0.55), (cx + w, cy - h * 0.05), (cx, cy + h * 0.45), (cx - w, cy - h * 0.05)],
              fill=(255, 255, 255, 255))
    d.polygon([(cx - w, cy - h * 0.05), (cx, cy + h * 0.45), (cx, cy + h * 1.35), (cx - w, cy + h * 0.85)],
              fill=(255, 237, 230, 255))
    d.polygon([(cx + w, cy - h * 0.05), (cx, cy + h * 0.45), (cx, cy + h * 1.35), (cx + w, cy + h * 0.85)],
              fill=(255, 222, 214, 255))
    d.line([(cx - 115, cy - 72), (cx + 115, cy - 12)], fill=(236, 72, 153, 255), width=34)  # tape
    shade = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shade.putalpha(art.split()[-1].point(lambda v: int(v * 0.3)))
    shade = shade.filter(ImageFilter.GaussianBlur(28))
    lifted = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    lifted.paste(shade, (0, 30), shade)
    bg = Image.alpha_composite(Image.alpha_composite(bg, lifted), art)
    icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    icon.paste(bg, (0, 0), _squircle(S))
    icon.resize((256, 256), Image.LANCZOS).save(
        path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def shortcut(lnk, target, icon):
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
          "$s.TargetPath=$env:TARGET;$s.WorkingDirectory=$env:WORKDIR;"
          "$s.IconLocation=$env:ICON;$s.Description='Suivi Colis, tous les transporteurs';$s.Save()")
    env = {**os.environ, "LNK": lnk, "TARGET": target, "WORKDIR": os.path.dirname(target), "ICON": icon}
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env=env)


def main():
    os.makedirs(BUILD, exist_ok=True)
    icon = os.path.join(BUILD, "colis.ico")
    make_icon(icon)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "SuiviColis", "--icon", icon,
        "--add-data", f"{os.path.join(HERE, 'ui.html')}{os.pathsep}.",
        "--paths", HERE,
        "--distpath", os.path.join(HERE, "dist"),
        "--workpath", os.path.join(BUILD, "work"),
        "--specpath", BUILD,
        os.path.join(HERE, "app.py"),
    ], check=True)
    exe = os.path.join(HERE, "dist", "SuiviColis.exe")

    os.makedirs(INSTALL, exist_ok=True)
    installed = os.path.join(INSTALL, "SuiviColis.exe")
    shutil.copy2(exe, installed)
    shutil.copy2(icon, os.path.join(INSTALL, "colis.ico"))
    Image.open(icon).save(os.path.join(INSTALL, "colis.png"))  # icon of the notifications (notify.py)
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    start_menu = os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs")
    links = []
    for folder in (desktop, start_menu):
        if os.path.isdir(folder):
            lnk = os.path.join(folder, "Suivi Colis.lnk")
            shortcut(lnk, installed, os.path.join(INSTALL, "colis.ico"))
            links.append(lnk)
    print(json.dumps({"success": True, "exe": installed, "size": os.path.getsize(exe), "shortcuts": links}))


if __name__ == "__main__":
    main()
