#!/usr/bin/env python3
"""Read-only Reddit client for the reddit-research skill.

Stdlib only (Python 3.8+). Logs in with the user's own Reddit "script" app
(OAuth2 password grant or a refresh token). Never posts, votes or comments.

Credentials (environment variables win over the file):
  REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET,
  REDDIT_USERNAME, REDDIT_PASSWORD        (password grant), or
  REDDIT_REFRESH_TOKEN                     (instead of username/password)
File: ~/.config/reddit-research/credentials.env  (KEY=VALUE lines),
or the path in REDDIT_CREDENTIALS_FILE.

Commands (JSON goes to stdout, or to --out):
  login                          one-time browser sign-in: saves a read-only
                                 refresh token (no password stored)
  whoami                         check that login works
  find-subs QUERY                find subreddits on a topic
  about SUB                      one subreddit's info
  search QUERY [--sub SUB]       search posts (whole Reddit or one subreddit)
  listing SUB --kind top         a subreddit's top/hot/new/rising/controversial
  thread POST                    a post with its comments (id or URL)
  collect --plan plan.json --out DIR
                                 batch: searches + listings + top threads,
                                 writes posts.json, threads/*.json, digest.md
"""

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

AUTHORIZE_URL = os.environ.get("REDDIT_AUTHORIZE_URL", "https://www.reddit.com/api/v1/authorize")
REDIRECT_URI = os.environ.get("REDDIT_REDIRECT_URI", "http://localhost:8080")
LOGIN_SCOPES = "identity read mysubreddits"
AUTH_URL = os.environ.get("REDDIT_AUTH_URL", "https://www.reddit.com/api/v1/access_token")
API_BASE = os.environ.get("REDDIT_API_BASE", "https://oauth.reddit.com").rstrip("/")
PUBLIC_BASE = os.environ.get("REDDIT_PUBLIC_BASE", "https://www.reddit.com").rstrip("/")
CRED_FILE = Path(os.environ.get(
    "REDDIT_CREDENTIALS_FILE", "~/.config/reddit-research/credentials.env")).expanduser()
TOKEN_CACHE = Path("~/.cache/reddit-research/token.json").expanduser()
THROTTLE_FILE = Path("~/.cache/reddit-research/throttle").expanduser()
# Reddit allows ~100 requests/minute per app. Several subagents share one app,
# so the pause between requests is enforced across processes via a lock file.
MIN_INTERVAL = float(os.environ.get("REDDIT_MIN_INTERVAL", "0.7"))
VERSION = "1.0"


class RedditError(Exception):
    pass


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- TLS

_SSL_CTX = None


def ssl_context():
    """python.org builds on macOS ship without CA certificates. Fall back to
    certifi, or to the macOS system root certificates, so no setup is needed."""
    global _SSL_CTX
    if _SSL_CTX is not None:
        return _SSL_CTX
    import ssl
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and sys.platform == "darwin":
        try:
            import certifi  # type: ignore
            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            bundle = Path("~/.cache/reddit-research/macos-roots.pem").expanduser()
            if not bundle.exists() or bundle.stat().st_size < 1000:
                import subprocess
                pem = subprocess.run(
                    ["security", "find-certificate", "-a", "-p",
                     "/System/Library/Keychains/SystemRootCertificates.keychain"],
                    capture_output=True, text=True).stdout
                bundle.parent.mkdir(parents=True, exist_ok=True)
                bundle.write_text(pem)
            ctx = ssl.create_default_context(cafile=str(bundle))
    _SSL_CTX = ctx
    return ctx


def urlopen(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


# --------------------------------------------------------------------------- credentials

def load_credentials():
    creds = {}
    if CRED_FILE.exists():
        for line in CRED_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            creds[key.strip()] = val.strip().strip('"').strip("'")
    for key in ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USERNAME",
                "REDDIT_PASSWORD", "REDDIT_REFRESH_TOKEN", "REDDIT_USER_AGENT"):
        if os.environ.get(key):
            creds[key] = os.environ[key]
    return creds


# --------------------------------------------------------------------------- browser bridge (macOS)
# Reads reddit.com JSON from inside a tab of the user's own logged-in browser
# (Safari or Google Chrome), via AppleScript. Needs, once, the browser's
# "Allow JavaScript from Apple Events" option.

BROWSERS = {
    "safari": {"app": "Safari", "exec": "do JavaScript js in tb",
               "menu": "в Safari: Настройки → Дополнения → включить «Показывать функции "
                       "для веб-разработчиков»; затем Настройки → вкладка «Разработчик» → "
                       "включить «Разрешить JavaScript из Apple Events»"},
    "chrome": {"app": "Google Chrome", "exec": "execute tb javascript js",
               "menu": "в Chrome: меню «Вид» → «Разработчик» → «Разрешить JavaScript из "
                       "Apple Events»"},
}

_FIND_TAB = r"""
on run argv
  set js to item 1 of argv
  tell application "%(app)s"
    repeat with w in windows
      repeat with tb in tabs of w
        set u to ""
        try
          set u to URL of tb
        end try
        if u starts with "https://www.reddit.com" then
          return %(exec)s
        end if
      end repeat
    end repeat
  end tell
  return "NO_REDDIT_TAB"
end run
"""

_JS = ("(function(){try{var x=new XMLHttpRequest();x.open('GET',%s,false);x.send();"
       "return x.status+'\\n'+x.responseText;}catch(e){return '0\\n'+e;}})()")

_browser = None


def _app_installed(app):
    return Path("/Applications/%s.app" % app).exists() or \
        Path("~/Applications/%s.app" % app).expanduser().exists() or \
        (app == "Safari" and Path("/System/Applications/Safari.app").exists())


def _app_running(app):
    import subprocess
    res = subprocess.run(["osascript", "-e", 'application "%s" is running' % app],
                         capture_output=True, text=True)
    return res.stdout.strip() == "true"


def chrome_available():  # name kept: "a browser bridge is possible here"
    return sys.platform == "darwin" and any(_app_installed(b["app"]) for b in BROWSERS.values())


def _osascript(script, args=(), browser=None, timeout=90):
    import subprocess
    res = subprocess.run(["osascript", "-e", script] + list(args),
                         capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        err = res.stderr.strip()
        b = BROWSERS.get(browser or "", {})
        if "JavaScript" in err:
            raise RedditError("Браузеру нужно один раз разрешить чтение страниц: %s."
                              % b.get("menu", "включите «Разрешить JavaScript из Apple Events»"))
        if "-1743" in err or "not allowed" in err.lower() or "not authorized" in err.lower():
            raise RedditError("macOS не разрешила управлять браузером. Системные настройки → "
                              "Конфиденциальность и безопасность → Автоматизация: разрешите "
                              "управлять %s." % b.get("app", "браузером"))
        raise RedditError("Не удалось обратиться к браузеру: %s" % err[:300])
    return res.stdout.rstrip("\n")


def _pick_browser():
    """REDDIT_BROWSER=safari|chrome (env or credentials.env) wins; else a running browser that already has a
    reddit.com tab (Safari first); else a running Safari, then Chrome."""
    global _browser
    if _browser:
        return _browser
    env = (os.environ.get("REDDIT_BROWSER") or load_credentials().get("REDDIT_BROWSER") or "").lower()
    if env in BROWSERS:
        _browser = env
        return env
    running = [k for k, b in BROWSERS.items() if _app_installed(b["app"]) and _app_running(b["app"])]
    for k in running:
        try:
            out = _osascript(_FIND_TAB % {"app": BROWSERS[k]["app"], "exec": "u"}, ["x"], k)
        except RedditError:
            continue
        if out.startswith("https://www.reddit.com"):
            _browser = k
            return k
    _browser = running[0] if running else ("safari" if _app_installed("Safari") else "chrome")
    return _browser


def chrome_fetch(url):
    """GET a reddit.com URL from inside the user's logged-in browser tab."""
    k = _pick_browser()
    b = BROWSERS[k]
    script = _FIND_TAB % b
    js = _JS % json.dumps(url)
    out = _osascript(script, [js], k)
    if out == "NO_REDDIT_TAB":
        log("· Открываю reddit.com в %s…" % b["app"])
        _osascript('tell application "%s" to open location "https://www.reddit.com/"' % b["app"], (), k)
        time.sleep(8)
        out = _osascript(script, [js], k)
        if out == "NO_REDDIT_TAB":
            raise RedditError("Не получилось открыть reddit.com в %s." % b["app"])
    status, _, body = out.partition("\n")
    try:
        return int(status), body
    except ValueError:
        return 0, out


# --------------------------------------------------------------------------- client

class Reddit:
    def __init__(self, allow_public=True, force_mode=None, min_interval=MIN_INTERVAL):
        """Modes: oauth (own API app), browser (the user's logged-in Chrome on macOS),
        public (no account; Reddit usually blocks it). Default: oauth if keys are
        saved, else browser on a Mac with Chrome, else public."""
        force_mode = force_mode or os.environ.get("REDDIT_MODE") or None
        self.creds = load_credentials() if force_mode in (None, "oauth") else {}
        self.min_interval = min_interval
        self._last = 0.0
        self.token = None
        has_app = self.creds.get("REDDIT_CLIENT_ID") and self.creds.get("REDDIT_CLIENT_SECRET")
        has_user = (self.creds.get("REDDIT_USERNAME") and self.creds.get("REDDIT_PASSWORD")) \
            or self.creds.get("REDDIT_REFRESH_TOKEN")
        if force_mode == "oauth" and not (has_app and has_user):
            raise RedditError("Нет ключей Reddit в %s (см. SETUP.md)." % CRED_FILE)
        if force_mode:
            self.mode = force_mode
        elif has_app and has_user:
            self.mode = "oauth"
        elif chrome_available():
            self.mode = "browser"
        elif allow_public:
            self.mode = "public"
        else:
            raise RedditError("Нет способа прочитать Reddit: нет ключей API и нет Safari/Chrome на Mac.")
        if self.mode == "browser":
            log("· Читаю Reddit через ваш браузер (%s), где вы залогинены." % BROWSERS[_pick_browser()]["app"])
        elif self.mode == "public":
            log("· Режим без аккаунта (публичный): Reddit часто его блокирует.")
        user = self.creds.get("REDDIT_USERNAME", "unknown")
        self.user_agent = self.creds.get("REDDIT_USER_AGENT") or \
            "script:reddit-research:v%s (by /u/%s)" % (VERSION, user)

    # ---- auth
    def _get_token(self):
        if self.token and self.token["expires_at"] > time.time() + 60:
            return self.token["access_token"]
        cache_key = "%s|%s" % (self.creds.get("REDDIT_CLIENT_ID"), self.creds.get("REDDIT_USERNAME", "rt"))
        if TOKEN_CACHE.exists():
            try:
                cached = json.loads(TOKEN_CACHE.read_text())
                if cached.get("key") == cache_key and cached["expires_at"] > time.time() + 60:
                    self.token = cached
                    return cached["access_token"]
            except (ValueError, KeyError):
                pass
        if self.creds.get("REDDIT_REFRESH_TOKEN"):
            form = {"grant_type": "refresh_token",
                    "refresh_token": self.creds["REDDIT_REFRESH_TOKEN"]}
        else:
            form = {"grant_type": "password",
                    "username": self.creds["REDDIT_USERNAME"],
                    "password": self.creds["REDDIT_PASSWORD"]}
        basic = base64.b64encode(("%s:%s" % (self.creds["REDDIT_CLIENT_ID"],
                                             self.creds["REDDIT_CLIENT_SECRET"])).encode()).decode()
        req = urllib.request.Request(
            AUTH_URL, data=urllib.parse.urlencode(form).encode(), method="POST",
            headers={"Authorization": "Basic " + basic, "User-Agent": self.user_agent})
        try:
            with urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            data = {"error": "HTTP %s" % e.code}
        except urllib.error.URLError as e:
            raise RedditError("Нет связи с Reddit: %s" % e.reason)
        if "access_token" not in data and self.creds.get("REDDIT_REFRESH_TOKEN"):
            raise RedditError("Сохранённый вход в Reddit больше не действует (%s). Так бывает, если "
                              "сменили пароль Reddit или отозвали доступ приложения. Войдите заново "
                              "один раз: python3 reddit_api.py login" % data.get("error", data))
        if "access_token" not in data:
            raise RedditError("Reddit не выдал токен: %s. Частая причина: неверный пароль, "
                              "включена 2FA, или приложение не типа 'script'." % data.get("error", data))
        self.token = {"key": cache_key, "access_token": data["access_token"],
                      "expires_at": time.time() + int(data.get("expires_in", 3600))}
        try:
            TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_CACHE.write_text(json.dumps(self.token))
            os.chmod(TOKEN_CACHE, 0o600)
        except OSError:
            pass
        return self.token["access_token"]

    # ---- raw GET with rate limiting and retries
    def get(self, path, params=None):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        params["raw_json"] = 1
        if self.mode == "oauth":
            url = API_BASE + path
        else:
            url = PUBLIC_BASE + (path if path.endswith(".json") else path.rstrip("/") + ".json")
        url += "?" + urllib.parse.urlencode(params)
        for attempt in range(5):
            self._throttle()
            if self.mode == "browser":
                status, text = chrome_fetch(url)
                if status == 200:
                    try:
                        return json.loads(text)
                    except ValueError:
                        raise RedditError("Reddit вернул не данные, а страницу (%s). Возможно, "
                                          "Reddit просит пройти проверку — откройте reddit.com в "
                                          "браузере и проверьте." % path)
                if status in (429, 500, 502, 503, 504, 0):
                    pause = min(90, 15 * (attempt + 1))
                    log("… Reddit ответил %s, жду %.0f с" % (status or "без ответа", pause))
                    time.sleep(pause)
                    continue
                if status == 404:
                    raise RedditError("Не найдено (404): %s" % path)
                if status == 403:
                    raise RedditError("Доступ закрыт (403): %s. Сабреддит приватный/забанен, или "
                                      "Reddit заблокировал запрос — проверьте, что вы залогинены "
                                      "в браузере." % path)
                raise RedditError("HTTP %s для %s" % (status, path))
            headers = {"User-Agent": self.user_agent}
            if self.mode == "oauth":
                headers["Authorization"] = "bearer " + self._get_token()
            req = urllib.request.Request(url, headers=headers)
            try:
                with urlopen(req, timeout=40) as resp:
                    self._respect_ratelimit(resp.headers)
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 401 and self.mode == "oauth" and attempt == 0:
                    self.token = None
                    try:
                        TOKEN_CACHE.unlink()
                    except OSError:
                        pass
                    continue
                if e.code in (429, 500, 502, 503, 504):
                    pause = min(60, 5 * (attempt + 1))
                    reset = e.headers.get("x-ratelimit-reset") if e.headers else None
                    if reset:
                        try:
                            pause = max(pause, min(120, float(reset)))
                        except ValueError:
                            pass
                    log("… Reddit ответил %s, жду %.0f с" % (e.code, pause))
                    time.sleep(pause)
                    continue
                if e.code == 404:
                    raise RedditError("Не найдено (404): %s" % path)
                if e.code == 403:
                    raise RedditError("Доступ закрыт (403): %s. Сабреддит приватный/забанен, "
                                      "или Reddit не пускает этот IP." % path)
                raise RedditError("HTTP %s для %s" % (e.code, path))
            except urllib.error.URLError as e:
                if attempt < 2:
                    time.sleep(3)
                    continue
                raise RedditError("Нет связи с Reddit: %s" % e.reason)
        raise RedditError("Reddit не ответил после повторов: %s" % path)

    def _throttle(self):
        """Global pause between requests, shared by all processes on this machine."""
        # without an account Reddit allows only ~10 requests/minute
        if self.mode == "public":
            interval = max(self.min_interval, float(os.environ.get("REDDIT_PUBLIC_INTERVAL", "6.5")))
        elif self.mode == "browser":  # a person-like pace in the user's own browser
            interval = max(self.min_interval, float(os.environ.get("REDDIT_BROWSER_INTERVAL", "2.5")))
        else:
            interval = self.min_interval
        try:
            import fcntl
        except ImportError:  # Windows: per-process only
            wait = interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            return
        THROTTLE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(THROTTLE_FILE, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                try:
                    last = float(f.read().strip() or 0)
                except ValueError:
                    last = 0.0
                wait = last + interval - time.time()
                if wait > 0:
                    time.sleep(wait)
                f.seek(0); f.truncate(); f.write(repr(time.time())); f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _respect_ratelimit(self, headers):
        try:
            remaining = float(headers.get("x-ratelimit-remaining", "100"))
            reset = float(headers.get("x-ratelimit-reset", "0"))
        except ValueError:
            return
        if remaining < 3 and reset > 0:
            log("… лимит запросов почти исчерпан, жду %.0f с" % reset)
            time.sleep(reset + 1)

    # ---- paginated listing
    def listing(self, path, params, limit):
        out, after = [], None
        while len(out) < limit:
            page = dict(params, limit=min(100, limit - len(out)), after=after)
            data = self.get(path, page)
            if isinstance(data, list):  # defensive
                data = data[0]
            children = data.get("data", {}).get("children", [])
            out.extend(children)
            after = data.get("data", {}).get("after")
            if not after or not children:
                break
        return out[:limit]

    # ---- high level
    def whoami(self):
        if self.mode == "browser":
            me = self.get("/api/me.json").get("data") or {}
            if not me.get("name"):
                raise RedditError("Вы не залогинены в Reddit в %s. Войдите на reddit.com в этом "
                                  "браузере и повторите." % BROWSERS[_pick_browser()]["app"])
            return {"mode": "browser", "browser": BROWSERS[_pick_browser()]["app"],
                    "user": me.get("name"), "karma": me.get("total_karma")}
        if self.mode != "oauth":
            return {"mode": self.mode, "user": None}
        me = self.get("/api/v1/me")
        return {"mode": "oauth", "user": me.get("name"), "karma": me.get("total_karma")}

    def find_subs(self, query, limit=25, include_nsfw=False):
        items = self.listing("/subreddits/search", {"q": query, "include_over_18": "on" if include_nsfw else None}, limit)
        return [compact_sub(c["data"]) for c in items if c.get("kind") == "t5"]

    def about(self, sub):
        return compact_sub(self.get("/r/%s/about" % clean_sub(sub)).get("data", {}))

    def search(self, query, sub=None, sort="relevance", t="year", limit=50):
        if sub:
            path, params = "/r/%s/search" % clean_sub(sub), {"q": query, "restrict_sr": 1}
        else:
            path, params = "/search", {"q": query, "type": "link"}
        params.update(sort=sort, t=t)
        return [compact_post(c["data"]) for c in self.listing(path, params, limit) if c.get("kind") == "t3"]

    def subreddit_listing(self, sub, kind="top", t="year", limit=50):
        params = {"t": t} if kind in ("top", "controversial") else {}
        return [compact_post(c["data"]) for c in
                self.listing("/r/%s/%s" % (clean_sub(sub), kind), params, limit) if c.get("kind") == "t3"]

    def thread(self, post, limit=200, depth=4, sort="top"):
        pid = post_id(post)
        data = self.get("/comments/%s" % pid, {"limit": limit, "depth": depth, "sort": sort})
        post_data = compact_post(data[0]["data"]["children"][0]["data"])
        comments, more = [], [0]

        def walk(children, level):
            for c in children:
                if c.get("kind") == "more":
                    more[0] += c.get("data", {}).get("count", 0)
                    continue
                if c.get("kind") != "t1":
                    continue
                d = c["data"]
                body = d.get("body", "")
                if body not in ("[deleted]", "[removed]"):
                    comments.append({
                        "id": d.get("id"), "depth": level, "score": d.get("score", 0),
                        "author": d.get("author"), "body": body,
                        "created": iso(d.get("created_utc")),
                        "permalink": "https://www.reddit.com" + d.get("permalink", ""),
                        "is_op": bool(d.get("is_submitter")),
                    })
                replies = d.get("replies")
                if isinstance(replies, dict):
                    walk(replies.get("data", {}).get("children", []), level + 1)

        walk(data[1]["data"]["children"], 0)
        post_data["comments"] = comments
        post_data["comments_not_loaded"] = more[0]
        return post_data


# --------------------------------------------------------------------------- helpers

def clean_sub(sub):
    return re.sub(r"^(/?r/)", "", sub.strip()).strip("/")


def post_id(post):
    post = post.strip()
    m = re.search(r"/comments/([a-z0-9]+)", post)
    if m:
        return m.group(1)
    return re.sub(r"^t3_", "", post)


def iso(ts):
    if not ts:
        return None
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def compact_sub(d):
    return {
        "name": d.get("display_name"), "title": d.get("title"),
        "subscribers": d.get("subscribers"), "active_users": d.get("active_user_count") or d.get("accounts_active"),
        "description": (d.get("public_description") or "")[:400],
        "nsfw": bool(d.get("over18")), "created": iso(d.get("created_utc")),
        "type": d.get("subreddit_type"),
        "url": "https://www.reddit.com" + (d.get("url") or "/r/%s/" % d.get("display_name")),
    }


def compact_post(d):
    url = d.get("url_overridden_by_dest") or d.get("url")
    permalink = "https://www.reddit.com" + d.get("permalink", "")
    return {
        "id": d.get("id"), "subreddit": d.get("subreddit"), "title": d.get("title"),
        "selftext": d.get("selftext") or "", "score": d.get("score", 0),
        "upvote_ratio": d.get("upvote_ratio"), "num_comments": d.get("num_comments", 0),
        "created": iso(d.get("created_utc")), "author": d.get("author"),
        "flair": d.get("link_flair_text"), "nsfw": bool(d.get("over_18")),
        "permalink": permalink, "link": url if url and url != permalink else None,
    }


def write_json(obj, out):
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text, encoding="utf-8")
        log("✓ записано: %s" % out)
    else:
        print(text)


def trim(text, n):
    text = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    return text if len(text) <= n else text[:n].rstrip() + " […]"


# --------------------------------------------------------------------------- login

def save_credential(key, value):
    CRED_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = CRED_FILE.read_text(encoding="utf-8").splitlines() if CRED_FILE.exists() else []
    lines = [l for l in lines if not l.strip().startswith(key + "=")]
    lines.append("%s=%s" % (key, value))
    CRED_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(CRED_FILE, 0o600)


def login(open_browser=True, timeout=300):
    """Authorization-code flow for a 'script' or 'web app' with redirect uri
    http://localhost:8080. Gets a permanent refresh token limited to read scopes."""
    import http.server
    import secrets
    import webbrowser

    creds = load_credentials()
    if not (creds.get("REDDIT_CLIENT_ID") and creds.get("REDDIT_CLIENT_SECRET")):
        raise RedditError("Сначала впишите REDDIT_CLIENT_ID и REDDIT_CLIENT_SECRET в %s (см. SETUP.md)." % CRED_FILE)
    state = secrets.token_urlsafe(16)
    url = AUTHORIZE_URL + "?" + urllib.parse.urlencode({
        "client_id": creds["REDDIT_CLIENT_ID"], "response_type": "code", "state": state,
        "redirect_uri": REDIRECT_URI, "duration": "permanent", "scope": LOGIN_SCOPES})
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in q or "error" in q:
                result.update({k: v[0] for k, v in q.items()})
                ok = "code" in q and q.get("state", [""])[0] == state
                msg = ("Готово! Можно закрыть вкладку и вернуться в Claude." if ok
                       else "Вход не удался: %s" % q.get("error", ["state mismatch"])[0])
            else:
                msg = "Жду ответа Reddit…"
            body = ("<html><meta charset=utf-8><body style='font:18px sans-serif;padding:40px'>%s</body></html>"
                    % msg).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    parsed = urllib.parse.urlparse(REDIRECT_URI)
    server = http.server.HTTPServer((parsed.hostname or "localhost", parsed.port or 8080), Handler)
    server.timeout = 5
    log("Откройте в браузере и нажмите Allow (Разрешить):\n%s\n" % url)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    deadline = time.time() + timeout
    while "code" not in result and "error" not in result and time.time() < deadline:
        server.handle_request()
    server.server_close()
    if result.get("state") != state or "code" not in result:
        raise RedditError("Вход не завершён: %s" % (result.get("error") or "время ожидания вышло"))

    basic = base64.b64encode(("%s:%s" % (creds["REDDIT_CLIENT_ID"], creds["REDDIT_CLIENT_SECRET"])).encode()).decode()
    ua = creds.get("REDDIT_USER_AGENT") or "script:reddit-research:v%s (login)" % VERSION
    req = urllib.request.Request(AUTH_URL, method="POST", data=urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT_URI}).encode(),
        headers={"Authorization": "Basic " + basic, "User-Agent": ua})
    try:
        with urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise RedditError("Reddit не обменял код на токен (HTTP %s)" % e.code)
    if "refresh_token" not in data:
        raise RedditError("Reddit не выдал постоянный токен: %s" % data.get("error", "нет refresh_token"))
    save_credential("REDDIT_REFRESH_TOKEN", data["refresh_token"])
    try:
        TOKEN_CACHE.unlink()
    except OSError:
        pass
    r = Reddit()
    me = r.whoami()
    save_credential("REDDIT_USERNAME", me.get("user") or "")
    return {"ok": True, "user": me.get("user"), "scopes": LOGIN_SCOPES,
            "saved_to": str(CRED_FILE)}


# --------------------------------------------------------------------------- collect

def collect(r, plan, out_dir, max_chars=1500):
    """Run a collection plan. plan keys (all optional except one source):
    queries: [str]                 searched site-wide
    subreddits: [str]              searched with each query, and listed (top)
    time: all|year|month|week      default year
    sort: relevance|top|new|comments  default relevance
    per_query: int                 posts per search, default 40
    per_listing: int               posts per subreddit top listing, default 30 (0 = skip)
    threads: int                   how many best posts get full comments, default 25
    comments_per_thread: int       default 60
    min_score: int                 drop posts below this score, default 2
    """
    out = Path(out_dir)
    (out / "threads").mkdir(parents=True, exist_ok=True)
    t = plan.get("time", "year")
    sort = plan.get("sort", "relevance")
    per_query = int(plan.get("per_query", 40))
    per_listing = int(plan.get("per_listing", 30))
    n_threads = int(plan.get("threads", 25))
    cpt = int(plan.get("comments_per_thread", 60))
    min_score = int(plan.get("min_score", 2))
    queries = plan.get("queries", [])
    subs = [clean_sub(s) for s in plan.get("subreddits", [])]

    posts, found_by, errors = {}, {}, []

    def add(items, source):
        for p in items:
            if p["id"] not in posts:
                posts[p["id"]] = p
            found_by.setdefault(p["id"], []).append(source)

    for q in queries:
        try:
            log("→ поиск по Reddit: %s" % q)
            add(r.search(q, sort=sort, t=t, limit=per_query), "search:%s" % q)
        except RedditError as e:
            errors.append(str(e)); log("! %s" % e)
        for s in subs:
            try:
                log("→ поиск в r/%s: %s" % (s, q))
                add(r.search(q, sub=s, sort=sort, t=t, limit=max(10, per_query // 2)), "r/%s:%s" % (s, q))
            except RedditError as e:
                errors.append(str(e)); log("! %s" % e)
    if per_listing > 0:
        for s in subs:
            try:
                log("→ топ r/%s за %s" % (s, t))
                add(r.subreddit_listing(s, "top", t=t, limit=per_listing), "top:r/%s" % s)
            except RedditError as e:
                errors.append(str(e)); log("! %s" % e)

    kept = [p for p in posts.values() if (p["score"] or 0) >= min_score]
    for p in kept:
        p["found_by"] = found_by.get(p["id"], [])
    # engagement rank: comments weigh more than upvotes for "discussion" value
    kept.sort(key=lambda p: (p["score"] or 0) + 3 * (p["num_comments"] or 0), reverse=True)
    write_json(kept, out / "posts.json")

    threads = []
    for p in kept[:n_threads]:
        if not p["num_comments"]:
            continue
        path = out / "threads" / ("%s.json" % p["id"])
        try:
            if path.exists():
                th = json.loads(path.read_text(encoding="utf-8"))
            else:
                log("→ комментарии: %s" % p["title"][:70])
                th = r.thread(p["id"], limit=cpt * 2, depth=4)
                path.write_text(json.dumps(th, ensure_ascii=False, indent=2), encoding="utf-8")
            threads.append(th)
        except RedditError as e:
            errors.append(str(e)); log("! %s" % e)

    # digest: compact human/LLM-readable text
    lines = ["# Дайджест сбора Reddit", "",
             "- Собрано: %s" % datetime.now().strftime("%Y-%m-%d %H:%M"),
             "- Режим: %s" % r.mode,
             "- Период: %s · сортировка поиска: %s" % (t, sort),
             "- Запросы: %s" % "; ".join(queries),
             "- Сабреддиты: %s" % ", ".join("r/" + s for s in subs),
             "- Постов после фильтра (score ≥ %d): %d · веток с комментариями: %d"
             % (min_score, len(kept), len(threads)), ""]
    by_sub = {}
    for p in kept:
        by_sub[p["subreddit"]] = by_sub.get(p["subreddit"], 0) + 1
    lines.append("## Посты по сабреддитам")
    for s, n in sorted(by_sub.items(), key=lambda x: -x[1])[:30]:
        lines.append("- r/%s: %d" % (s, n))
    lines += ["", "## Ветки с комментариями (самые обсуждаемые)", ""]
    thread_ids = set()
    for th in threads:
        thread_ids.add(th["id"])
        lines.append("### [%s] r/%s · ⬆%s · 💬%s · %s" % (
            th["id"], th["subreddit"], th["score"], th["num_comments"], th["created"]))
        lines.append("**%s**" % th["title"])
        lines.append(th["permalink"])
        if th.get("selftext"):
            lines.append("> " + trim(th["selftext"], max_chars).replace("\n", "\n> "))
        top = sorted(th["comments"], key=lambda c: -(c["score"] or 0))[:cpt]
        for c in top:
            lines.append("- (⬆%s%s) %s — %s" % (
                c["score"], ", автор поста" if c["is_op"] else "",
                trim(c["body"], max_chars // 2).replace("\n", " "), c["permalink"]))
        lines.append("")
    lines += ["## Остальные посты (без комментариев)", ""]
    for p in kept:
        if p["id"] in thread_ids:
            continue
        lines.append("- [%s] r/%s · ⬆%s · 💬%s · %s — **%s** %s" % (
            p["id"], p["subreddit"], p["score"], p["num_comments"], p["created"],
            p["title"], p["permalink"]))
        if p.get("selftext"):
            lines.append("  > " + trim(p["selftext"], 400).replace("\n", " "))
    if errors:
        lines += ["", "## Ошибки сбора", ""] + ["- " + e for e in errors]
    (out / "digest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = {"mode": r.mode, "posts": len(kept), "threads": len(threads),
               "comments": sum(len(th["comments"]) for th in threads),
               "subreddits": by_sub, "errors": errors,
               "files": {"posts": str(out / "posts.json"), "threads": str(out / "threads"),
                         "digest": str(out / "digest.md")}}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


# --------------------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only Reddit client (reddit-research skill)")
    ap.add_argument("--public", action="store_true",
                    help="ignore saved credentials and read Reddit without an account")
    ap.add_argument("--browser", action="store_true",
                    help="read Reddit through your logged-in Safari/Chrome (macOS)")
    ap.add_argument("--require-account", action="store_true",
                    help="fail instead of falling back to no-account mode")
    ap.add_argument("--out", help="write JSON here instead of stdout")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login"); p.add_argument("--no-browser", action="store_true")
    sub.add_parser("whoami")
    p = sub.add_parser("find-subs"); p.add_argument("query"); p.add_argument("--limit", type=int, default=25)
    p.add_argument("--nsfw", action="store_true")
    p = sub.add_parser("about"); p.add_argument("sub")
    p = sub.add_parser("search"); p.add_argument("query"); p.add_argument("--sub")
    p.add_argument("--sort", default="relevance", choices=["relevance", "top", "new", "comments", "hot"])
    p.add_argument("--time", default="year", choices=["hour", "day", "week", "month", "year", "all"])
    p.add_argument("--limit", type=int, default=50)
    p = sub.add_parser("listing"); p.add_argument("sub")
    p.add_argument("--kind", default="top", choices=["top", "hot", "new", "rising", "controversial"])
    p.add_argument("--time", default="year", choices=["hour", "day", "week", "month", "year", "all"])
    p.add_argument("--limit", type=int, default=50)
    p = sub.add_parser("thread"); p.add_argument("post")
    p.add_argument("--limit", type=int, default=200); p.add_argument("--depth", type=int, default=4)
    p.add_argument("--sort", default="top", choices=["top", "best", "new", "controversial", "old", "qa"])
    p = sub.add_parser("collect"); p.add_argument("--plan", required=True)
    p.add_argument("--dir", required=True, help="output folder")
    p.add_argument("--max-chars", type=int, default=1500)

    a = ap.parse_args(argv)
    try:
        if a.cmd == "login":
            write_json(login(open_browser=not a.no_browser), a.out)
            return 0
        mode = "public" if a.public else "browser" if a.browser else None
        r = Reddit(allow_public=not a.require_account, force_mode=mode)
        if a.cmd == "whoami":
            res = r.whoami()
        elif a.cmd == "find-subs":
            res = r.find_subs(a.query, a.limit, a.nsfw)
        elif a.cmd == "about":
            res = r.about(a.sub)
        elif a.cmd == "search":
            res = r.search(a.query, a.sub, a.sort, a.time, a.limit)
        elif a.cmd == "listing":
            res = r.subreddit_listing(a.sub, a.kind, a.time, a.limit)
        elif a.cmd == "thread":
            res = r.thread(a.post, a.limit, a.depth, a.sort)
        elif a.cmd == "collect":
            plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
            res = collect(r, plan, a.dir, a.max_chars)
        write_json(res, a.out)
    except RedditError as e:
        log("ОШИБКА: %s" % e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
