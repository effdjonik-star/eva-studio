#!/usr/bin/env python3
"""Turn a Markdown report into a styled PDF (A4) with a cover page.

Stdlib only. Markdown -> HTML (uses the `markdown` package if installed,
otherwise a built-in converter for headings, lists, quotes, tables, code,
bold/italic, links), then prints the HTML to PDF with headless Chrome /
Chromium / Edge / Brave.

Usage:
  python3 build_pdf.py report.md -o report.pdf --title "..." --subtitle "..."
  python3 build_pdf.py report.md --html-only      # just write report.html

Browser lookup: $CHROME_PATH, then the usual macOS / Linux / Windows paths.
"""

import argparse
import html
import os
import re
import shutil
import subprocess
import time
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSS_FILE = HERE.parent / "references" / "report.css"

BROWSER_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Arc.app/Contents/MacOS/Arc",
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "microsoft-edge", "brave-browser",
    "/opt/pw-browsers/chromium",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


# --------------------------------------------------------------------------- markdown

def inline(text):
    """Inline markdown on already-escaped text."""
    codes = []

    def keep_code(m):
        codes.append("<code>%s</code>" % m.group(1))
        return "\x00%d\x00" % (len(codes) - 1)

    text = re.sub(r"`([^`]+)`", keep_code, text)
    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", r'<img alt="\1" src="\2">', text)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', text)
    text = re.sub(r'(?<!["=>])(https?://[^\s<)]+[^\s<).,;:!?»"])', r'<a href="\1">\1</a>', text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", text)
    text = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"<em>\1</em>", text)
    text = re.sub(r"~~(.+?)~~", r"<del>\1</del>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], text)


def slug(text, seen):
    s = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    s = re.sub(r"[\s]+", "-", s) or "section"
    base, i = s, 2
    while s in seen:
        s = "%s-%d" % (base, i); i += 1
    seen.add(s)
    return s


def md_to_html(md):
    lines = md.replace("\r\n", "\n").split("\n")
    out, i, seen, toc = [], 0, set(), []
    para = []

    def flush_para():
        if para:
            out.append("<p>%s</p>" % inline(html.escape(" ".join(para), quote=False)))
            para.clear()

    def is_table_sep(s):
        return bool(re.match(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$", s))

    def cells(s):
        s = s.strip()
        if s.startswith("|"): s = s[1:]
        if s.endswith("|"): s = s[:-1]
        return [c.strip() for c in s.split("|")]

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            flush_para(); i += 1; continue
        # fenced code
        if stripped.startswith("```"):
            flush_para(); i += 1; buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i]); i += 1
            i += 1
            out.append("<pre><code>%s</code></pre>" % html.escape("\n".join(buf)))
            continue
        # page break marker
        if stripped in ("<!-- pagebreak -->", "\\pagebreak", "\\newpage"):
            flush_para(); out.append('<div class="pagebreak"></div>'); i += 1; continue
        # heading
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*$", stripped)
        if m:
            flush_para()
            level, text = len(m.group(1)), m.group(2)
            anchor = slug(text, seen)
            if level in (1, 2):
                toc.append((level, text, anchor))
            out.append('<h%d id="%s">%s</h%d>' % (level, anchor, inline(html.escape(text, quote=False)), level))
            i += 1; continue
        # hr
        if re.match(r"^(\*\s*){3,}$|^(-\s*){3,}$|^(_\s*){3,}$", stripped):
            flush_para(); out.append("<hr>"); i += 1; continue
        # table
        if "|" in stripped and i + 1 < len(lines) and is_table_sep(lines[i + 1]):
            flush_para()
            head = cells(stripped); i += 2; rows = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(cells(lines[i])); i += 1
            t = ["<table><thead><tr>"] + ["<th>%s</th>" % inline(html.escape(c, quote=False)) for c in head]
            t.append("</tr></thead><tbody>")
            for r in rows:
                t.append("<tr>" + "".join("<td>%s</td>" % inline(html.escape(c, quote=False)) for c in r) + "</tr>")
            t.append("</tbody></table>")
            out.append("".join(t)); continue
        # blockquote (consecutive > lines)
        if stripped.startswith(">"):
            flush_para(); buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(re.sub(r"^\s*>\s?", "", lines[i])); i += 1
            inner = md_to_html("\n".join(buf))[0]
            out.append("<blockquote>%s</blockquote>" % inner); continue
        # lists (with nesting by indentation)
        if re.match(r"^\s*([-*+]|\d+[.)])\s+", line):
            flush_para()
            stack = []  # (indent, tag)
            while i < len(lines):
                l = lines[i]
                mm = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", l)
                if not mm:
                    if l.strip() and l.startswith("  ") and stack and out[-1].endswith("</li>"):
                        out[-1] = out[-1][:-5] + " " + inline(html.escape(l.strip(), quote=False)) + "</li>"
                        i += 1; continue
                    break
                indent = len(mm.group(1).replace("\t", "    "))
                tag = "ol" if mm.group(2)[0].isdigit() else "ul"
                while stack and indent < stack[-1][0]:
                    item = stack.pop()
                    out.append("</%s>" % item[1])
                    if len(item) == 3:
                        out.append("</li>")
                if not stack or indent > stack[-1][0]:
                    if stack:  # nest inside previous li
                        out[-1] = out[-1][:-5]
                        stack.append((indent, tag, True))
                    else:
                        stack.append((indent, tag))
                    out.append("<%s>" % tag)
                text = mm.group(3)
                cb = re.match(r"^\[( |x|X)\]\s+(.*)$", text)
                if cb:
                    text = ("☑ " if cb.group(1).lower() == "x" else "☐ ") + cb.group(2)
                out.append("<li>%s</li>" % inline(html.escape(text, quote=False)))
                i += 1
            while stack:
                item = stack.pop()
                out.append("</%s>" % item[1])
                if len(item) == 3:
                    out.append("</li>")
            continue
        para.append(stripped); i += 1
    flush_para()
    return "\n".join(out), toc


FIG_LINE = re.compile(r'^\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)\s*$')


def extract_figures(md):
    """Lines that hold only an image become figures; consecutive ones form a gallery.

    ![Подпись](media/a.jpg)                      -> figure with caption
    ![Подпись](media/v-poster.jpg "media/v.mp4") -> figure linked to a video, with a ▶ badge
    Several image lines in a row                 -> grid of 2 or 3 columns
    """
    lines, out, figs, i = md.split("\n"), [], [], 0
    while i < len(lines):
        if FIG_LINE.match(lines[i]):
            group = []
            while i < len(lines) and FIG_LINE.match(lines[i]):
                group.append(FIG_LINE.match(lines[i]).groups()); i += 1
            figs.append(group)
            out += ["", "FIGBLOCK%dX" % (len(figs) - 1), ""]
            continue
        out.append(lines[i]); i += 1
    return "\n".join(out), figs


def render_figures(group):
    n = len(group)
    cls = "n1" if n == 1 else "n2" if n in (2, 4) else "n3"
    parts = []
    for cap, src, link in group:
        img = '<img src="%s" alt="%s">' % (html.escape(src), html.escape(cap))
        video = bool(link) and re.search(r"\.(mp4|mov|webm|m4v)$|youtu|vimeo|v\.redd\.it", link, re.I)
        if link:
            img = '<a href="%s">%s</a>' % (html.escape(link), img)
        capt = "<figcaption>%s</figcaption>" % inline(html.escape(cap, quote=False)) if cap else ""
        parts.append('<figure%s>%s%s</figure>' % (' class="video"' if video else "", img, capt))
    return '<div class="figs %s">%s</div>' % (cls, "".join(parts))


def convert(md):
    md, figs = extract_figures(md)
    body, toc = _convert(md)
    for k, group in enumerate(figs):
        token = "FIGBLOCK%dX" % k
        body = body.replace("<p>%s</p>" % token, render_figures(group)).replace(token, render_figures(group))
    return body, toc


def _convert(md):
    try:
        import markdown  # type: ignore
        body = markdown.markdown(md, extensions=["tables", "fenced_code", "toc", "sane_lists"])
        toc = [(int(m.group(1)), re.sub("<[^>]+>", "", m.group(3)), m.group(2))
               for m in re.finditer(r'<h([12]) id="([^"]+)">(.*?)</h\1>', body)]
        return body, toc
    except ImportError:
        return md_to_html(md)


# --------------------------------------------------------------------------- html / pdf

def build_html(md, title, subtitle, meta, toc_on=True):
    body, toc = convert(md)
    # drop a leading H1 identical to the cover title
    body = re.sub(r'^\s*<h1[^>]*>\s*%s\s*</h1>' % re.escape(html.escape(title, quote=False)), "", body, count=1)
    css = CSS_FILE.read_text(encoding="utf-8") if CSS_FILE.exists() else ""
    toc_html = ""
    entries = [t for t in toc if t[1].strip() != title.strip()]
    if toc_on and len(entries) >= 3:
        items = "".join('<li class="l%d"><a href="#%s">%s</a></li>' % (lvl, a, inline(html.escape(t, quote=False)))
                        for lvl, t, a in entries if lvl == 2 or len(entries) < 12)
        toc_html = '<nav class="toc"><h2>Содержание</h2><ol>%s</ol></nav><div class="pagebreak"></div>' % items
    meta_html = "".join("<div>%s</div>" % inline(html.escape(m, quote=False)) for m in meta)
    return """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>{t}</title>
<style>{css}</style></head>
<body>
<section class="cover">
  <div class="brand">Reddit Research</div>
  <h1 class="cover-title">{t}</h1>
  <div class="cover-sub">{s}</div>
  <div class="cover-meta">{meta}</div>
</section>
<div class="pagebreak"></div>
{toc}
<main>{body}</main>
</body></html>""".format(t=html.escape(title), s=inline(html.escape(subtitle or "", quote=False)),
                         meta=meta_html, css=css, toc=toc_html, body=body)


def find_browser():
    env = os.environ.get("CHROME_PATH")
    if env and (Path(env).exists() or shutil.which(env)):
        return env
    for c in BROWSER_CANDIDATES:
        if os.path.isabs(c) and Path(c).exists():
            return c
        if not os.path.isabs(c) and shutil.which(c):
            return shutil.which(c)
    return None


def print_pdf(html_path, pdf_path):
    browser = find_browser()
    if not browser:
        raise SystemExit("Не нашёл Chrome/Chromium/Edge для печати PDF. Установите Google Chrome "
                         "или укажите путь в переменной CHROME_PATH. HTML-версия: %s" % html_path)
    profile = tempfile.mkdtemp(prefix="pdf-profile-")
    cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
           "--no-first-run", "--no-default-browser-check", "--user-data-dir=" + profile,
           "--no-pdf-header-footer", "--print-to-pdf-no-header",
           "--run-all-compositor-stages-before-draw", "--virtual-time-budget=5000",
           "--print-to-pdf=" + str(pdf_path), Path(html_path).resolve().as_uri()]
    # Headless Chrome sometimes keeps running after it has written a large PDF.
    # Wait until the file is complete (ends with %%EOF and stops growing), then stop it.
    if Path(pdf_path).exists():
        Path(pdf_path).unlink()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    last, stable, deadline = -1, 0, time.time() + 900
    try:
        while proc.poll() is None and time.time() < deadline:
            time.sleep(1)
            p = Path(pdf_path)
            if not p.exists():
                continue
            size = p.stat().st_size
            if size > 1000 and size == last:
                with open(p, "rb") as fh:
                    fh.seek(max(0, size - 32))
                    done = b"%%EOF" in fh.read()
                stable = stable + 1 if done else 0
                if stable >= 3:
                    break
            else:
                stable = 0
            last = size
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        out, err = proc.communicate()
        shutil.rmtree(profile, ignore_errors=True)
    if not Path(pdf_path).exists() or Path(pdf_path).stat().st_size < 1000:
        raise SystemExit("Браузер не сохранил PDF.\n%s\n%s" % ((out or "")[-800:], (err or "")[-1500:]))
    return browser


def main():
    ap = argparse.ArgumentParser(description="Markdown report -> PDF")
    ap.add_argument("markdown")
    ap.add_argument("-o", "--output", help="PDF path (default: next to the .md)")
    ap.add_argument("--title", help="cover title (default: first # heading)")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--meta", action="append", default=[], help="cover line, repeatable")
    ap.add_argument("--no-toc", action="store_true")
    ap.add_argument("--html-only", action="store_true")
    a = ap.parse_args()

    src = Path(a.markdown)
    md = src.read_text(encoding="utf-8")
    title = a.title
    if not title:
        m = re.search(r"^#\s+(.+)$", md, re.M)
        title = m.group(1).strip() if m else src.stem
    meta = a.meta or ["Дата: %s" % datetime.now().strftime("%d.%m.%Y")]
    page = build_html(md, title, a.subtitle, meta, toc_on=not a.no_toc)
    html_path = src.with_suffix(".html")
    html_path.write_text(page, encoding="utf-8")
    if a.html_only:
        print(html_path); return
    pdf_path = Path(a.output) if a.output else src.with_suffix(".pdf")
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    browser = print_pdf(html_path, pdf_path)
    print("✓ PDF: %s (%.0f КБ, браузер: %s)" % (pdf_path, pdf_path.stat().st_size / 1024, Path(browser).name),
          file=sys.stderr)
    print(pdf_path)


if __name__ == "__main__":
    main()
