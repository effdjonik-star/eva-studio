#!/usr/bin/env python3
"""Media for reddit-research reports: images, galleries and videos from Reddit
posts, videos and thumbnails from YouTube and other sites, poster frames and
contact sheets (storyboards) for videos. Everything is read-only.

    python3 media.py posts --ids 1abc,1def --out media/          # Reddit posts
    python3 media.py posts --ids 1abc --out media/ --comments    # + images in comments
    python3 media.py url https://www.youtube.com/watch?v=ID --out media/ [--video]
    python3 media.py sheet media/1abc.mp4 --out media/1abc-sheet.jpg [--frames 6]

Writes/updates DIR/media.json: one entry per file with kind (image | video | gif
| thumb), local paths (file, poster, sheet), source and post metadata, so the
report can cite the source next to every picture.

Needs: ffmpeg/ffprobe for videos and image conversion; yt-dlp for YouTube and
other non-Reddit video (optional). Reddit itself is read through reddit_api.py
(the user's browser or API keys), media files come from Reddit's media CDN
(i.redd.it, preview.redd.it, v.redd.it; video and sound tracks are merged).

Rules: NSFW posts are skipped unless --allow-nsfw; never publish or re-upload
anything; images are downscaled for the PDF (max 1600 px, JPEG).
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 reddit-research-media/1.0"
MAX_SIDE = int(os.environ.get("MEDIA_MAX_SIDE", "1600"))
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif")


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def tool(name):
    p = shutil.which(name)
    if p:
        return p
    for d in ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"):
        c = Path(d).expanduser() / name
        if c.exists():
            return str(c)
    return None


FFMPEG, FFPROBE, YTDLP = tool("ffmpeg"), tool("ffprobe"), tool("yt-dlp")


def run(cmd, timeout=600):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def fetch(url, dest, timeout=120, referer=None):
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    from reddit_api import ssl_context
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    return dest


def unesc(u):
    return html.unescape(u or "")


# --------------------------------------------------------------------------- conversions

def to_jpeg(src, dest, max_side=MAX_SIDE):
    """Any image (png/webp/gif first frame) -> downscaled JPEG. Falls back to a copy."""
    if not FFMPEG:
        if str(src) != str(dest):
            shutil.copyfile(src, dest)
        return dest
    vf = "scale='if(gt(iw,ih),min(%d,iw),-2)':'if(gt(iw,ih),-2,min(%d,ih))'" % (max_side, max_side)
    res = run([FFMPEG, "-y", "-loglevel", "error", "-i", str(src), "-frames:v", "1",
               "-vf", vf, "-q:v", "3", str(dest)])
    if res.returncode != 0 or not Path(dest).exists():
        raise RuntimeError("ffmpeg не смог сконвертировать %s: %s" % (src, res.stderr[-300:]))
    return dest


def duration(video):
    if not FFPROBE:
        return None
    res = run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(video)])
    try:
        return float(res.stdout.strip())
    except ValueError:
        return None


def poster(video, dest, at=None):
    d = duration(video) or 2.0
    t = at if at is not None else min(1.0, d / 3)
    res = run([FFMPEG, "-y", "-loglevel", "error", "-ss", "%.2f" % t, "-i", str(video),
               "-frames:v", "1", "-vf", "scale='min(%d,iw)':-2" % MAX_SIDE, "-q:v", "3", str(dest)])
    return dest if res.returncode == 0 and Path(dest).exists() else None


def sheet(video, dest, frames=6, cols=3, width=520):
    """Contact sheet: `frames` evenly spaced frames in a grid (a storyboard of the clip)."""
    d = duration(video)
    if not d or not FFMPEG:
        return None
    rows = -(-frames // cols)
    fps = frames / max(d, 0.5)
    vf = "fps=%.5f,scale=%d:-2,tile=%dx%d:padding=6:margin=6:color=white" % (fps, width, cols, rows)
    res = run([FFMPEG, "-y", "-loglevel", "error", "-i", str(video), "-vf", vf,
               "-frames:v", "1", "-q:v", "3", str(dest)])
    return dest if res.returncode == 0 and Path(dest).exists() else None


# --------------------------------------------------------------------------- reddit

def reddit_items(d, include_preview=True):
    """Media found in a raw Reddit post (data dict of a t3 thing)."""
    items = []
    if d.get("is_gallery") and d.get("media_metadata"):
        order = [it.get("media_id") for it in (d.get("gallery_data") or {}).get("items", [])] \
            or list(d["media_metadata"])
        for mid in order:
            m = d["media_metadata"].get(mid) or {}
            s = m.get("s") or {}
            if m.get("e") == "Image" and s.get("u"):
                items.append({"kind": "image", "url": unesc(s["u"])})
            elif m.get("e") == "AnimatedImage" and (s.get("mp4") or s.get("gif")):
                items.append({"kind": "gif", "url": unesc(s.get("mp4") or s.get("gif"))})
        return items
    rv = ((d.get("secure_media") or {}).get("reddit_video")
          or (d.get("media") or {}).get("reddit_video"))
    if rv:
        items.append({"kind": "video", "url": rv.get("fallback_url"), "duration": rv.get("duration")})
        return items
    url = unesc(d.get("url_overridden_by_dest") or d.get("url") or "")
    host = urllib.parse.urlparse(url).netloc.lower()
    if d.get("post_hint") == "image" or url.lower().split("?")[0].endswith(IMG_EXT):
        items.append({"kind": "gif" if url.lower().split("?")[0].endswith(".gif") else "image", "url": url})
        return items
    prev = d.get("preview") or {}
    if prev.get("reddit_video_preview"):
        items.append({"kind": "video", "url": prev["reddit_video_preview"].get("fallback_url")})
        return items
    if any(h in host for h in ("youtube.com", "youtu.be", "vimeo.com", "streamable.com")):
        items.append({"kind": "external", "url": url})
        return items
    if include_preview and prev.get("images"):
        src = (prev["images"][0].get("source") or {}).get("url")
        if src:
            items.append({"kind": "image", "url": unesc(src), "preview": True})
    return items


COMMENT_IMG = re.compile(r"https://(?:preview|i)\.redd\.it/[^\s)\]\"']+")


def comment_items(comments, min_score=2, limit=6):
    out, seen = [], set()
    for c in sorted(comments, key=lambda c: -c.get("score", 0)):
        if c.get("score", 0) < min_score:
            continue
        for u in COMMENT_IMG.findall(c.get("body", "")):
            u = unesc(u)
            if u in seen:
                continue
            seen.add(u)
            out.append({"kind": "image", "url": u, "comment": c.get("permalink"), "score": c.get("score")})
            if len(out) >= limit:
                return out
    return out


def has_audio(path):
    if not FFPROBE:
        return True
    res = run([FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type",
               "-of", "csv=p=0", str(path)])
    return "audio" in res.stdout


def download_reddit_video(item, base):
    """v.redd.it: video-only MP4 (fallback_url) + separate audio track (CMAF or older DASH
    naming), merged with ffmpeg. Videos without sound stay silent."""
    if not item.get("url"):
        return None
    out = Path(str(base) + ".mp4")
    vid = Path(str(base) + ".video.mp4")
    fetch(item["url"], vid)
    audio = None
    root = item["url"].split("?")[0].rsplit("/", 1)[0]
    for name in ("CMAF_AUDIO_128.mp4", "CMAF_AUDIO_64.mp4", "DASH_AUDIO_128.mp4",
                 "DASH_AUDIO_64.mp4", "DASH_audio.mp4", "audio"):
        a = Path(str(base) + ".audio.mp4")
        try:
            fetch("%s/%s" % (root, name), a, timeout=60)
        except Exception:
            continue
        if a.stat().st_size > 2000 and has_audio(a):
            audio = a
            break
        a.unlink(missing_ok=True)
    if audio and FFMPEG:
        res = run([FFMPEG, "-y", "-loglevel", "error", "-i", str(vid), "-i", str(audio),
                   "-c", "copy", "-map", "0:v:0", "-map", "1:a:0", "-shortest", str(out)])
        if res.returncode == 0 and out.exists():
            vid.unlink(missing_ok=True); audio.unlink(missing_ok=True)
            return out
    if audio:
        audio.unlink(missing_ok=True)
    vid.replace(out)
    return out


def finish_video(path, base, entry, frames=6):
    p = poster(path, Path(str(base) + "-poster.jpg"))
    s = sheet(path, Path(str(base) + "-sheet.jpg"), frames=frames)
    entry.update({"file": str(path), "poster": str(p) if p else None, "sheet": str(s) if s else None,
                  "duration": round(duration(path) or 0, 1)})
    return entry


def save_item(item, base, entry, frames=6, video_ok=True):
    kind = item["kind"]
    if kind in ("image",):
        ext = Path(urllib.parse.urlparse(item["url"]).path).suffix.lower() or ".jpg"
        raw = Path(str(base) + ".src" + ext)
        fetch(item["url"], raw)
        jpg = to_jpeg(raw, Path(str(base) + ".jpg"))
        if raw != jpg:
            raw.unlink(missing_ok=True)
        entry.update({"file": str(jpg)})
        return entry
    if kind == "gif":
        ext = ".mp4" if ".mp4" in item["url"] else ".gif"
        raw = Path(str(base) + ext)
        fetch(item["url"], raw)
        return finish_video(raw, base, entry, frames) if FFMPEG else entry.update({"file": str(raw)}) or entry
    if kind == "video" and video_ok:
        path = download_reddit_video(item, base)
        return finish_video(path, base, entry, frames) if path else None
    if kind == "external":
        return save_url(item["url"], base, entry, video=video_ok, frames=frames)
    return None


def fetch_raw_post(r, pid, with_comments):
    """Raw t3 data + (optionally) compact comments, one request."""
    data = r.get("/comments/%s" % pid, {"limit": 40 if with_comments else 1, "depth": 1, "sort": "top"})
    d = data[0]["data"]["children"][0]["data"]
    comments = []
    if with_comments and len(data) > 1:
        for c in data[1]["data"]["children"]:
            if c.get("kind") == "t1":
                cd = c["data"]
                comments.append({"body": cd.get("body", ""), "score": cd.get("score", 0),
                                 "permalink": "https://www.reddit.com" + cd.get("permalink", "")})
    return d, comments


def cmd_posts(a):
    from reddit_api import Reddit, post_id, iso
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(out)
    r = Reddit(force_mode="browser" if a.browser else None)
    ids = [post_id(x.strip()) for x in a.ids.split(",") if x.strip()]
    for pid in ids:
        try:
            d, comments = fetch_raw_post(r, pid, a.comments)
        except Exception as e:  # keep going: one bad post must not stop the batch
            log("✗ %s: %s" % (pid, e)); continue
        if d.get("over_18") and not a.allow_nsfw:
            log("· %s: NSFW, пропускаю" % pid); continue
        meta = {"post_id": pid, "subreddit": d.get("subreddit"), "title": d.get("title"),
                "score": d.get("score"), "num_comments": d.get("num_comments"),
                "created": iso(d.get("created_utc")),
                "permalink": "https://www.reddit.com" + d.get("permalink", "")}
        items = reddit_items(d)[: a.max_per_post]
        if a.comments:
            items += comment_items(comments, limit=a.max_comment_images)
        if not items:
            log("· %s: медиа нет" % pid); continue
        for n, item in enumerate(items, 1):
            base = out / ("%s-%d" % (pid, n) if len(items) > 1 else pid)
            entry = dict(meta, kind=item["kind"], source_url=item.get("url"),
                         from_comment=item.get("comment"), comment_score=item.get("score"))
            try:
                res = save_item(item, base, entry, frames=a.frames, video_ok=not a.no_video)
            except Exception as e:
                log("✗ %s #%d (%s): %s" % (pid, n, item["kind"], e)); continue
            if res:
                manifest[Path(res["file"]).name] = res
                log("✓ %s #%d %s → %s" % (pid, n, item["kind"], Path(res["file"]).name))
    save_manifest(out, manifest)
    print(json.dumps({"dir": str(out), "files": len(manifest)}, ensure_ascii=False))


# --------------------------------------------------------------------------- any url (yt-dlp)

def youtube_id(url):
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/)([\w-]{11})", url)
    return m.group(1) if m else None


def save_url(url, base, entry, video=False, frames=6, max_height=480, section=None):
    base = Path(base)
    lower = url.lower().split("?")[0]
    if lower.endswith(IMG_EXT):
        raw = Path(str(base) + ".src" + Path(lower).suffix)
        fetch(url, raw)
        entry.update({"kind": "image", "file": str(to_jpeg(raw, Path(str(base) + ".jpg")))})
        raw.unlink(missing_ok=True)
        return entry
    yid = youtube_id(url)
    if yid:  # thumbnail without yt-dlp
        for q in ("maxresdefault", "hqdefault"):
            try:
                t = Path(str(base) + "-thumb.jpg")
                fetch("https://i.ytimg.com/vi/%s/%s.jpg" % (yid, q), t)
                if t.stat().st_size > 3000:
                    entry.update({"kind": "thumb", "file": str(t), "thumb": str(t)})
                    break
            except Exception:
                continue
    if not video:
        return entry if entry.get("file") else None
    if not YTDLP:
        log("· yt-dlp не установлен — видео не скачано, только превью")
        return entry if entry.get("file") else None
    tmpl = str(base) + ".%(ext)s"
    cmd = [YTDLP, "--no-playlist", "--no-progress", "-f",
           "bv*[height<=%d]+ba/b[height<=%d]/b" % (max_height, max_height),
           "--merge-output-format", "mp4", "-o", tmpl]
    if FFMPEG:
        cmd += ["--ffmpeg-location", str(Path(FFMPEG).parent)]
    if section:
        cmd += ["--download-sections", "*%s" % section]
    res = run(cmd + [url], timeout=1800)
    mp4 = Path(str(base) + ".mp4")
    if res.returncode != 0 or not mp4.exists():
        log("✗ yt-dlp: %s" % res.stderr.strip()[-400:])
        return entry if entry.get("file") else None
    entry["kind"] = "video"
    return finish_video(mp4, base, entry, frames)


def cmd_url(a):
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(out)
    name = a.name or youtube_id(a.url) or re.sub(r"\W+", "-", urllib.parse.urlparse(a.url).path).strip("-")[:40] or "media"
    entry = {"source_url": a.url, "title": a.title}
    res = save_url(a.url, out / name, entry, video=a.video, frames=a.frames,
                   max_height=a.max_height, section=a.section)
    if not res:
        raise SystemExit("Не удалось скачать: %s" % a.url)
    manifest[Path(res["file"]).name] = res
    save_manifest(out, manifest)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_sheet(a):
    if not FFMPEG:
        raise SystemExit("Нужен ffmpeg.")
    s = sheet(Path(a.video), Path(a.out), frames=a.frames, cols=a.cols)
    if not s:
        raise SystemExit("Не получилось сделать раскадровку.")
    print(s)


# --------------------------------------------------------------------------- manifest

def load_manifest(out):
    p = out / "media.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_manifest(out, manifest):
    (out / "media.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Media for reddit-research reports")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("posts", help="images/galleries/videos of Reddit posts")
    p.add_argument("--ids", required=True, help="comma-separated post ids or links")
    p.add_argument("--out", required=True)
    p.add_argument("--max-per-post", type=int, default=4)
    p.add_argument("--comments", action="store_true", help="also images posted in top comments")
    p.add_argument("--max-comment-images", type=int, default=4)
    p.add_argument("--frames", type=int, default=6, help="frames in a video contact sheet")
    p.add_argument("--no-video", action="store_true", help="skip video downloads")
    p.add_argument("--allow-nsfw", action="store_true")
    p.add_argument("--browser", action="store_true", help="force the browser mode of reddit_api")
    p.set_defaults(func=cmd_posts)
    p = sub.add_parser("url", help="any image or video link (YouTube etc. via yt-dlp)")
    p.add_argument("url"); p.add_argument("--out", required=True)
    p.add_argument("--name"); p.add_argument("--title")
    p.add_argument("--video", action="store_true", help="download the video, not only the thumbnail")
    p.add_argument("--max-height", type=int, default=480)
    p.add_argument("--section", help='part of a long video, e.g. "0-120" (seconds)')
    p.add_argument("--frames", type=int, default=6)
    p.set_defaults(func=cmd_url)
    p = sub.add_parser("sheet", help="contact sheet from a local video")
    p.add_argument("video"); p.add_argument("--out", required=True)
    p.add_argument("--frames", type=int, default=6); p.add_argument("--cols", type=int, default=3)
    p.set_defaults(func=cmd_sheet)
    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
