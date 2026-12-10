#!/usr/bin/env python3
"""Screenshot of a web page with headless Chrome/Chromium (reddit-research skill).

    python3 screenshot.py https://core.telegram.org/api/stars -o shots/telegram-stars.png
    python3 screenshot.py URL -o out.png --width 1280 --height 1800 --wait 4000 --jpeg

For official pages, documentation, pricing pages and articles cited in a report.
Not for reddit.com: headless Chrome is not logged in and Reddit blocks it — use
media.py for a post's own pictures and videos instead. Read-only: opens the page,
takes the picture, closes.
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_pdf import find_browser  # noqa: E402

BLOCKED = ("reddit.com", "redd.it")


def shoot(url, out, width=1280, height=1600, wait=3000, scale=1):
    host = urllib.parse.urlparse(url).netloc.lower()
    if any(host == b or host.endswith("." + b) for b in BLOCKED):
        raise SystemExit("reddit.com не скриншотим (браузер без входа, Reddit блокирует). "
                         "Для картинок и видео постов используйте media.py posts.")
    browser = find_browser()
    if not browser:
        raise SystemExit("Не нашёл Chrome/Chromium. Укажите CHROME_PATH.")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    png = out.with_suffix(".png")
    profile = tempfile.mkdtemp(prefix="shot-profile-")
    cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
           "--no-first-run", "--no-default-browser-check", "--user-data-dir=" + profile,
           "--window-size=%d,%d" % (width, height), "--force-device-scale-factor=%s" % scale,
           "--virtual-time-budget=%d" % wait, "--lang=ru-RU",
           "--screenshot=" + str(png.resolve()), url]
    png.unlink(missing_ok=True)
    # Chrome on macOS sometimes keeps running after writing the file: wait for the
    # file to appear and stop growing, then close the browser ourselves.
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    last, stable, deadline = -1, 0, time.time() + 90
    try:
        while time.time() < deadline:
            if proc.poll() is not None and not png.exists():
                break
            size = png.stat().st_size if png.exists() else -1
            stable = stable + 1 if size > 0 and size == last else 0
            if stable >= 3:
                break
            last = size
            time.sleep(0.5)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        shutil.rmtree(profile, ignore_errors=True)
    if not png.exists() or png.stat().st_size < 2000:
        raise SystemExit("Скриншот не получился:\n%s" % err[-800:])
    if out.suffix.lower() in (".jpg", ".jpeg"):
        ff = shutil.which("ffmpeg") or str(Path("~/.local/bin/ffmpeg").expanduser())
        r = subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(png), "-q:v", "3", str(out)],
                           capture_output=True, text=True)
        if r.returncode == 0:
            png.unlink(missing_ok=True)
            return out
    return png


def main():
    ap = argparse.ArgumentParser(description="Web page screenshot (headless Chrome)")
    ap.add_argument("url")
    ap.add_argument("-o", "--out", required=True, help="file .png or .jpg")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=1600)
    ap.add_argument("--wait", type=int, default=3000, help="ms to let the page render")
    ap.add_argument("--scale", type=float, default=1)
    a = ap.parse_args()
    print(shoot(a.url, a.out, a.width, a.height, a.wait, a.scale))


if __name__ == "__main__":
    main()
