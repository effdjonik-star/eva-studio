#!/usr/bin/env python3
"""xt — чтение публичных данных X или Threads через обычный браузер Веры (Chrome или Safari).

Один и тот же файл лежит в скилах x-analyzer и threads-analyzer; площадку задаёт
обёртка (переменная XT_PLATFORM = x | threads). Вход делает только Вера (`login`).
Скрипт ничего не публикует, не лайкает и не подписывается. Пароли не видит и не
хранит: читает страницы в отдельном окне её браузера, где она уже вошла
(запасной режим `browser playwright` — отдельный профиль Chrome ~/XT-Analyzer/chrome-profile).
"""
import argparse, json, os, random, re, statistics, sys, time, urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path.home() / "XT-Analyzer"
PROFILE = ROOT / "chrome-profile"
DATA = ROOT / "data"
BASE = {"x": "https://x.com", "threads": "https://www.threads.com"}
LOGIN = {"x": "https://x.com/i/flow/login", "threads": "https://www.threads.com/login"}
AUTH_COOKIE = {"x": "auth_token", "threads": "sessionid"}
LIMIT = {"x": 280, "threads": 500}
P = os.environ.get("XT_PLATFORM", "")
CMD = os.environ.get("XT_CMD", "xt")


class Stop(Exception):
    """Остановиться и передать Вере подсказку."""


# ---------------- браузер ----------------
CONFIG = ROOT / "config.json"
DEFAULT_BROWSER = {"x": "chrome", "threads": "safari"}  # обычный браузер Веры, где она уже вошла
APPS = {
    "chrome": dict(app="Google Chrome", tab="active tab of window id wid",
                   run="tell application \"Google Chrome\" to return execute active tab of window id wid javascript code",
                   menu="в Chrome: меню «Вид» → «Разработчик» → «Разрешить JavaScript из Apple Events»"),
    "safari": dict(app="Safari", tab="current tab of window id wid",
                   run="tell application \"Safari\" to return do JavaScript code in current tab of window id wid",
                   menu="в Safari: Настройки → Дополнения → «Показывать функции для веб-разработчиков»; "
                        "затем Настройки → Разработчик → «Разрешить JavaScript из Apple Events»"),
}


def config():
    try:
        return json.loads(CONFIG.read_text())
    except Exception:
        return {}


def browser_kind():
    """chrome / safari — обычный браузер Веры (её вход); playwright — отдельное окно Chrome со своим профилем."""
    k = (os.environ.get("XT_BROWSER") or config().get(f"{P}_browser") or DEFAULT_BROWSER[P]).lower()
    return k if k in ("chrome", "safari", "playwright") else DEFAULT_BROWSER[P]


def open_ctx(pw):
    PROFILE.mkdir(parents=True, exist_ok=True)
    try:
        return pw.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False,
            viewport={"width": 1280, "height": 900}, locale="en-US")
    except Exception as e:
        if "ProcessSingleton" in str(e) or "SingletonLock" in str(e):
            raise Stop("Отдельное окно анализатора уже открыто. Закройте его или дождитесь конца "
                       "другой команды и запустите ещё раз.")
        raise


class Net:
    """Собирает JSON-ответы, которые сайт сам загружает при просмотре страницы."""
    def __init__(self, page):
        self.blobs, self.status = [], []
        page.on("response", self.on)

    def on(self, r):
        u = r.url
        if "graphql" not in u and "/api/" not in u:
            return
        self.status.append(r.status)
        if r.status != 200:
            return
        try:
            self.blobs.append(r.json())
        except Exception:
            pass

    def check(self):
        if 429 in self.status[-20:]:
            raise Stop("Сайт ограничил частоту запросов (429). Остановитесь минимум на 30–60 минут.")


def embedded(page):
    """JSON, встроенный в HTML (Threads отдаёт первые посты прямо в странице)."""
    out = []
    try:
        texts = page.eval_on_selector_all('script[type="application/json"]', "els => els.map(e => e.textContent)")
    except Exception:
        return out
    for t in texts:
        if t and ("thread_items" in t or "follower_count" in t):
            try:
                out.append(json.loads(t))
            except Exception:
                pass
    return out


class PlaywrightDriver:
    """Отдельное окно Chrome со своим профилем ~/XT-Analyzer/chrome-profile (запасной режим)."""
    def __init__(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        try:
            self.ctx = open_ctx(self.pw)
        except Exception:
            self.pw.stop()
            raise
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.net = Net(self.page)

    def goto(self, url):
        self.net.blobs.clear()
        self.page.goto(url, wait_until="domcontentloaded")
        pause(3, 5)

    def scroll(self, dy):
        self.page.mouse.wheel(0, dy)

    def blobs(self):
        return self.net.blobs + embedded(self.page)

    def url(self):
        return self.page.url

    def body(self):
        try:
            return self.page.inner_text("body", timeout=3000)[:4000]
        except Exception:
            return ""

    def check(self):
        self.net.check()

    def logged_in(self):
        now = time.time()
        for c in self.ctx.cookies(BASE[P]):
            if c["name"] == AUTH_COOKIE[P] and c.get("value") and (c.get("expires", -1) in (-1, 0) or c["expires"] > now):
                return True
        return False

    def wait_closed(self):
        try:
            self.page.wait_for_event("close", timeout=0)
        except Exception:
            pass

    def close(self):
        try:
            self.ctx.close()
        finally:
            self.pw.stop()


# Перехват ответов сайта внутри вкладки: страница сама подгружает посты при прокрутке,
# скрипт лишь складывает копии этих ответов в скрытый блок #__xtbox на странице.
# Блок в DOM нужен потому, что Chrome выполняет команды из AppleScript в отдельном «мире»
# скриптов: переменные страницы оттуда не видны, а элементы страницы — видны.
HOOK_CORE = r"""(function(){if(window.__xtHook)return;window.__xtHook=1;
var box=document.getElementById('__xtbox');if(!box){box=document.createElement('div');box.id='__xtbox';box.hidden=true;
document.documentElement.appendChild(box);}
var keep=function(u,s,t){u=String(u||'');if(!/graphql|\/api\//.test(u))return;var b=document.getElementById('__xtbox');if(!b)return;
b.setAttribute('data-st',((b.getAttribute('data-st')||'')+' '+s).slice(-200));
if(s==200&&t&&t.length<8e6){var e=document.createElement('script');e.type='application/x-xt';e.textContent=t;b.appendChild(e);}};
var o=XMLHttpRequest.prototype.open,se=XMLHttpRequest.prototype.send;
XMLHttpRequest.prototype.open=function(m,u){this.__xtu=u;return o.apply(this,arguments)};
XMLHttpRequest.prototype.send=function(){var x=this;x.addEventListener('load',function(){try{
keep(x.__xtu,x.status,(x.responseType===''||x.responseType==='text')?x.responseText:'')}catch(e){}});
return se.apply(this,arguments)};
var f=window.fetch;if(f){window.fetch=function(i,init){return f.apply(this,arguments).then(function(r){try{
var u=(typeof i==='string')?i:(i&&i.url);r.clone().text().then(function(t){keep(u,r.status,t)})}catch(e){}return r})}}
})()"""
# Вставка перехвата в саму страницу (для Chrome): тег <script> с тем же nonce, что у скриптов сайта.
INJECT_JS = r"""(function(){if(document.getElementById('__xtbox'))return 'ok';var s=document.createElement('script');
var n=document.querySelector('script[nonce]');if(n)s.nonce=n.nonce||n.getAttribute('nonce');s.textContent=%s;
(document.head||document.documentElement).appendChild(s);s.remove();
return document.getElementById('__xtbox')?'ok':'blocked'})()"""
OUT = r"""var o=document.getElementById('__xtout');if(!o){o=document.createElement('script');o.id='__xtout';
o.type='application/x-xt';document.documentElement.appendChild(o);}o.textContent=JSON.stringify(%s);String(o.textContent.length)"""
EMB_JS = "(function(){" + OUT.replace("String(o.textContent.length)", "return String(o.textContent.length)") % (
    r"""[].map.call(document.querySelectorAll('script[type="application/json"]'),function(s){return s.textContent})
.filter(function(t){return t&&(t.indexOf('thread_items')>=0||t.indexOf('follower_count')>=0)})""") + "})()"
# новые перехваченные ответы → в #__xtout, прочитанные удаляются из блока
NEW_JS = "(function(){var c=[].slice.call(document.querySelectorAll('#__xtbox > script'));" + \
    OUT.replace("String(o.textContent.length)", "c.forEach(function(e){e.remove()});return String(o.textContent.length)") % \
    "c.map(function(e){return e.textContent})" + "})()"
# X — одностраничное приложение: первые посты грузятся сразу после открытия страницы, раньше,
# чем успевает встать перехват. Поэтому в X перехват ставится на главной, а к профилю или поиску
# переходим внутри приложения (как при клике по ссылке) — тогда перехват видит все ответы.
SEARCH_TYPE_JS = r"""(function(h){var i=document.querySelector('input[type=search]')||document.querySelector('input[placeholder]');
if(!i)return 'no';i.focus();var set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
set.call(i,h);i.dispatchEvent(new Event('input',{bubbles:true}));i.dispatchEvent(new Event('change',{bubbles:true}));
['keydown','keypress','keyup'].forEach(function(t){i.dispatchEvent(new KeyboardEvent(t,{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true}))});
return 'ok'})(%s)"""
SEARCH_PROFILES_JS = r"""(function(){var a=[].slice.call(document.querySelectorAll('a[href*="filter=profiles"]'));
if(!a.length)return 'wait';a[0].click();return 'ok'})()"""
SEARCH_CLICK_JS = r"""(function(h){h=h.toLowerCase();var a=[].slice.call(document.querySelectorAll('a[href]')).filter(function(x){
var p=x.getAttribute('href').split('?')[0].replace(/\/$/,'').toLowerCase();return p=='/@'+h||p.endsWith('/@'+h)});
if(!a.length&&/filter=profiles/.test(location.search)&&document.body.innerText.indexOf('Подписаться')+document.body.innerText.indexOf('Follow')>-2)return 'none';
if(!a.length)return 'wait';a[0].click();return 'ok'})(%s)"""
SPA_JS = r"""(function(u){history.pushState({},'',u);window.dispatchEvent(new PopStateEvent('popstate',{state:{}}));
return location.href})(%s)"""
CHUNK = 400000


def parse_text(t):
    """Ответ сайта → JSON. Бывает префикс for (;;); и несколько JSON подряд по строкам."""
    t = t.strip()
    if t.startswith("for (;;);"):
        t = t[9:]
    try:
        return [json.loads(t)]
    except Exception:
        out = []
        for line in t.splitlines():
            try:
                out.append(json.loads(line))
            except Exception:
                pass
        return out


class UserBrowserDriver:
    """Читает страницы в обычном Chrome или Safari Веры, где она уже вошла.
    Открывает для работы своё окно и трогает только его; вкладки Веры не меняет."""

    def __init__(self, kind):
        if sys.platform != "darwin":
            raise Stop("Чтение через обычный браузер работает только на Mac.")
        self.kind, self.a = kind, APPS[kind]
        self.WIN = ROOT / f"{kind}_window_{P}"
        self.wid = None
        try:
            wid = int(self.WIN.read_text())
            if self.osa('on run argv\ntell application "%s" to return (exists window id ((item 1 of argv) as integer)) as text\nend run'
                        % self.a["app"], str(wid)) == "true":
                self.wid = wid
        except (OSError, ValueError):
            pass
        if self.wid is None:
            if kind == "safari":
                make = 'make new document with properties {URL:"%s"}' % BASE[P]
            else:
                make = 'make new window\nset URL of active tab of front window to "%s"' % BASE[P]
            self.wid = int(self.osa('tell application "%s"\n%s\ndelay 2\nreturn (id of front window) as text\nend tell'
                                    % (self.a["app"], make)))
            ROOT.mkdir(parents=True, exist_ok=True)
            self.WIN.write_text(str(self.wid))
            print(f"  · открыто отдельное окно {self.a['app']} для анализатора — не закрывайте его во время работы",
                  file=sys.stderr)
            time.sleep(4)
        self.captured, self.emb = [], []

    def osa(self, script, *args):
        import subprocess
        r = subprocess.run(["osascript", "-e", script, *args], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            err = r.stderr.strip()
            if "JavaScript" in err and ("Apple Events" in err or "turned off" in err or "выключ" in err):
                raise Stop(f"{self.a['app']} нужно один раз разрешить чтение страниц: {self.a['menu']}.")
            if "-1743" in err or "not allowed" in err.lower() or "not authorized" in err.lower():
                raise Stop(f"macOS не разрешила управлять {self.a['app']}. Системные настройки → Конфиденциальность "
                           f"и безопасность → Автоматизация: разрешите Терминалу управлять {self.a['app']}.")
            if "-1728" in err or "Invalid index" in err or "get window" in err:
                try:
                    self.WIN.unlink()
                except OSError:
                    pass
                raise Stop(f"Окно {self.a['app']} анализатора закрыли. Запустите команду ещё раз — оно откроется заново.")
            if "JavaScript" in err:
                raise Stop(f"{self.a['app']} не дал выполнить чтение страницы. Проверьте: {self.a['menu']}. Ошибка: {err[:200]}")
            raise Stop(f"Не удалось обратиться к {self.a['app']}: {err[:300]}")
        return r.stdout.rstrip("\n")

    def js(self, code):
        out = self.osa('on run argv\nset wid to (item 1 of argv) as integer\nset code to item 2 of argv\n%s\nend run'
                       % self.a["run"], str(self.wid), code)
        return "" if out == "missing value" else out

    def read_out(self, n):
        parts, i = [], 0
        while i < n:
            parts.append(self.js("document.getElementById('__xtout').textContent.slice(%d,%d)" % (i, i + CHUNK)))
            i += CHUNK
        return json.loads("".join(parts) or "[]")

    def hook(self):
        if self.kind == "safari":  # Safari выполняет команды прямо в странице
            self.js(HOOK_CORE + ";'ok'")
            ok = self.js("String(!!document.getElementById('__xtbox'))") == "true"
        else:
            ok = self.js(INJECT_JS % json.dumps(HOOK_CORE)) == "ok"
        if not ok:
            raise Stop(f"{self.a['app']}: страница не дала поставить перехват (защита сайта). "
                       f"Попробуйте запасной режим: {CMD} browser playwright")

    def wait_ready(self):
        time.sleep(2)
        for _ in range(30):
            if self.js("document.readyState") == "complete":
                break
            time.sleep(1)

    def load(self, url):
        self.osa('on run argv\nset wid to (item 1 of argv) as integer\n'
                 'tell application "%s" to set URL of %s to (item 2 of argv)\nend run' % (self.a["app"], self.a["tab"]),
                 str(self.wid), url)
        self.wait_ready()
        self.front()
        pause(2, 3)
        self.hook()

    def goto(self, url):
        if P == "x":
            # перехват должен стоять до первого запроса: главная → переход внутри приложения
            # каждый раз свежая главная: иначе X берёт профиль из памяти и не запрашивает его заново
            self.load(BASE["x"] + "/home")
            self.captured, self.emb = [], []
            self.js("(function(){var b=document.getElementById('__xtbox');b.innerHTML='';b.removeAttribute('data-st')})();'ok'")
            self.js(SPA_JS % json.dumps(url.replace(BASE["x"], "")))
            time.sleep(1)
            if self.js("location.href").split("?")[0].rstrip("/") != url.split("?")[0].rstrip("/"):
                self.load(url)  # приложение не перешло — открываем страницу напрямую
            pause(3, 5)
            return
        m = re.fullmatch(re.escape(BASE["threads"]) + r"/@([\w.]+)/?", url)
        if P == "threads" and m and self.via_search(m.group(1)):
            return
        self.load(url)
        self.captured, self.emb = [], []
        for t in self.read_out(int(self.js(EMB_JS) or 0)):
            self.emb += parse_text(t)

    def via_search(self, handle):
        """Threads: профиль открывается как у человека — страница поиска, ввод ника, клик по аккаунту в выдаче."""
        self.load(BASE["threads"] + "/search")
        self.captured, self.emb = [], []
        if self.js(SEARCH_TYPE_JS % json.dumps(handle)) != "ok":
            print(f"  · {handle}: поле поиска не найдено — открываю профиль по ссылке", file=sys.stderr)
            return False
        for _ in range(10):  # Enter → страница выдачи, там вкладка «Профили»
            pause(0.8, 1.2)
            if self.js(SEARCH_PROFILES_JS) == "ok":
                break
        r = ""
        for _ in range(12):
            pause(0.8, 1.2)
            r = self.js(SEARCH_CLICK_JS % json.dumps(handle))
            if r in ("ok", "none"):
                break
        if r != "ok":
            print(f"  · {handle}: аккаунта нет в выдаче поиска — открываю профиль по ссылке", file=sys.stderr)
            return False
        for _ in range(10):
            time.sleep(1)
            if self.js("location.pathname").rstrip("/").lower() == "/@" + handle.lower():
                pause(3, 5)
                return True
        print(f"  · {handle}: переход из поиска не случился — открываю профиль по ссылке", file=sys.stderr)
        return False

    def front(self):
        """Сайты не подгружают посты в скрытой вкладке: выводим окно анализатора вперёд."""
        if self.js("document.visibilityState") != "visible":
            self.osa('on run argv\nset wid to (item 1 of argv) as integer\ntell application "%s"\n'
                     'set index of window id wid to 1\nactivate\nend tell\nend run' % self.a["app"], str(self.wid))
            for _ in range(6):  # во время загрузки Safari ненадолго считает окно скрытым
                time.sleep(1.5)
                if self.js("document.visibilityState") == "visible":
                    return
            if self.js("document.visibilityState") != "visible":
                raise Stop(f"Окно {self.a['app']} анализатора не видно на экране, а в скрытом окне сайт не подгружает "
                           "посты — данные вышли бы неполными. Сделайте окно видимым: оно должно быть на текущем "
                           "рабочем столе (не в другом Space и не под полноэкранным приложением), экран не заблокирован. "
                           "Потом повторите команду.")

    def scroll(self, dy):
        self.front()
        self.js("window.scrollBy(0,%d);void 0" % dy)

    def blobs(self):
        for t in self.read_out(int(self.js(NEW_JS) or 0)):
            self.captured += parse_text(t)
        return self.captured + self.emb

    def url(self):
        return self.js("location.href")

    def body(self):
        return self.js("(document.body&&document.body.innerText||'').slice(0,4000)")

    def check(self):
        st = self.js("(document.getElementById('__xtbox')||{getAttribute:function(){return ''}}).getAttribute('data-st')||''")
        if "429" in st.split()[-20:]:
            raise Stop("Сайт ограничил частоту запросов (429). Остановитесь минимум на 30–60 минут.")

    def logged_in(self):
        """Куку сессии из обычного браузера не прочитать: смотрим, предлагает ли страница войти."""
        if P == "x":
            q = "!!document.querySelector('[data-testid=\"SideNav_AccountSwitcher_Button\"],[data-testid=\"AppTabBar_Profile_Link\"]')"
        else:
            q = ("!document.querySelector('a[href*=\"/login\"]')&&"
                 "!/\\bLog in\\b/.test(((document.body&&document.body.innerText)||'').slice(0,3000))")
        return self.js("String(%s)" % q) == "true"

    def wait_closed(self):
        pass

    def close(self):
        pass


def driver():
    k = browser_kind()
    return PlaywrightDriver() if k == "playwright" else UserBrowserDriver(k)


def need_login(d):
    if not d.logged_in():
        raise Stop(f"Вход в {P} не виден. Войдите в {P} в браузере анализатора и проверьте: {CMD} status")


def guard(d):
    u = d.url()
    if any(w in u for w in ("/login", "/i/flow/", "/i/jf/onboarding", "redirect_after_login")):
        raise Stop(f"Сайт отправил на страницу входа: в {P} вход не выполнен или сессия закончилась. "
                   f"Войдите сами ({CMD} login) и повторите.")
    if "/account/access" in u or "/challenge" in u or "/checkpoint" in u:
        raise Stop(f"Сайт просит подтвердить аккаунт. Пройдите проверку сами ({CMD} open) и повторите позже.")
    body = d.body().lower()
    for w in ("verify you are human", "are you a robot", "unusual activity", "captcha", "something went wrong. try reloading"):
        if w in body:
            raise Stop(f"Сайт показал проверку или ошибку («{w}»). Пройдите её сами ({CMD} open), "
                       "подождите и повторите позже. Обходить проверки скилл не будет.")


FAST = os.environ.get("XT_FAST") == "1"  # быстрый режим: короче ожидания, длиннее прокрутки


def pause(a=1.8, b=3.6):
    k = 0.4 if FAST else 1.0
    time.sleep(random.uniform(a * k, b * k))


# ---------------- разбор JSON ----------------
def walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


def x_sn(user_result):
    r = user_result or {}
    return ((r.get("core") or {}).get("screen_name") or (r.get("legacy") or {}).get("screen_name") or "").lower()


def x_parse(blobs):
    tweets, users = {}, {}
    for b in blobs:
        for d in walk(b):
            if d.get("__typename") == "User" and (
                    "relationship_counts" in d or (isinstance(d.get("legacy"), dict) and "followers_count" in d["legacy"])):
                # формат X с конца 2026: relationship_counts / tweet_counts; раньше — всё в legacy
                L, C = d.get("legacy") or {}, d.get("core") or {}
                R, T = d.get("relationship_counts") or {}, d.get("tweet_counts") or {}
                sn = x_sn(d)
                if sn:
                    users[sn] = dict(handle=sn, name=C.get("name") or L.get("name"), id=d.get("rest_id"),
                                     created_at=C.get("created_at") or L.get("created_at"),
                                     followers=R.get("followers", L.get("followers_count")),
                                     following=R.get("following", L.get("friends_count")),
                                     posts=T.get("tweets", L.get("statuses_count")),
                                     media=T.get("media_tweets", L.get("media_count")),
                                     bio=(d.get("profile_bio") or {}).get("description") or L.get("description"),
                                     location=(d.get("location") or {}).get("location") or L.get("location"),
                                     verified=d.get("is_blue_verified"))
            L = d.get("legacy")
            if "rest_id" in d and isinstance(L, dict) and "full_text" in L and "created_at" in L:
                author = x_sn(((d.get("core") or {}).get("user_results") or {}).get("result"))
                media = (L.get("extended_entities") or {}).get("media") or []
                kinds = sorted({m.get("type") for m in media if m.get("type")})
                dur = max([((m.get("video_info") or {}).get("duration_millis") or 0) for m in media] or [0]) / 1000
                note = ((((d.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}).get("text"))
                tweets[d["rest_id"]] = dict(
                    id=d["rest_id"], author=author, created_at=L["created_at"], text=note or L["full_text"],
                    views=int((d.get("views") or {}).get("count") or 0) or None,
                    likes=L.get("favorite_count"), reposts=L.get("retweet_count"), replies=L.get("reply_count"),
                    quotes=L.get("quote_count"), bookmarks=L.get("bookmark_count"),
                    is_repost="retweeted_status_result" in L, is_reply=bool(L.get("in_reply_to_status_id_str")),
                    is_quote=bool(L.get("is_quote_status")),
                    thread_id=L.get("conversation_id_str"),
                    media=kinds, video_s=round(dur, 1) if dur else None,
                    url=f"https://x.com/{author}/status/{d['rest_id']}")
    return tweets, users


def th_parse(blobs):
    posts, users = {}, {}
    for b in blobs:
        for d in walk(b):
            if "username" in d and "follower_count" in d:
                users[d["username"].lower()] = dict(handle=d["username"].lower(), name=d.get("full_name"),
                                                    followers=d.get("follower_count"), bio=d.get("biography"),
                                                    verified=d.get("is_verified"), id=d.get("pk") or d.get("id"))
            if "taken_at" in d and "code" in d and "like_count" in d and isinstance(d.get("user"), dict):
                info = d.get("text_post_app_info") or {}
                cap = d.get("caption") or {}
                author = (d["user"].get("username") or "").lower()
                mt = {1: "photo", 2: "video", 8: "carousel", 19: "text"}.get(d.get("media_type"), str(d.get("media_type")))
                posts[d["code"]] = dict(
                    id=d["code"], author=author,
                    created_at=datetime.fromtimestamp(d["taken_at"], timezone.utc).isoformat(),
                    text=cap.get("text") if isinstance(cap, dict) else None,
                    likes=d.get("like_count"), replies=info.get("direct_reply_count"),
                    reposts=info.get("repost_count"), quotes=info.get("quote_count"), reshares=info.get("reshare_count"),
                    media=[] if mt == "text" else [mt], video_s=d.get("video_duration"),
                    is_reply=bool(info.get("reply_to_author")),
                    url=f"https://www.threads.com/@{author}/post/{d['code']}")
    return posts, users


def parse(blobs):
    return (x_parse if P == "x" else th_parse)(blobs)


def ts(p):
    c = p["created_at"]
    if c[:1].isalpha():
        return datetime.strptime(c, "%a %b %d %H:%M:%S %z %Y")
    return datetime.fromisoformat(c)


def metric_key(posts):
    """«Выстрел»: в X — просмотры, в Threads — лайки (просмотры там не публичны)."""
    return "views" if P == "x" and any(p.get("views") for p in posts) else "likes"


# ---------------- сбор ----------------
def collect_profile(d, handle, n, max_scrolls, since=None):
    """Листает профиль. Причина остановки: n — набрали сколько просили; end — новые посты кончились
    (долистали до первого поста); since — встретился пост старше даты since; max — кончились прокрутки."""
    url = f"{BASE[P]}/{handle}" if P == "x" else f"{BASE[P]}/@{handle}"
    d.goto(url)
    guard(d)
    stale, last, why = 0, -1, "max"
    for i in range(max_scrolls):
        posts, _ = parse(d.blobs())
        own = [p for p in posts.values() if p["author"] == handle]
        if len(own) >= n:
            why = "n"
            break
        if since and own and min(ts(p) for p in own) < since:
            why = "since"
            break
        stale = stale + 1 if len(own) == last else 0
        if stale >= (3 if FAST else 5):
            why = "end"
            break
        last = len(own)
        d.scroll(random.randint(4000, 6000) if FAST else random.randint(2200, 3400))
        pause()
        d.check()
        if i % 10 == 9:
            print(f"  …{handle}: собрано {len(own)}", file=sys.stderr)
    posts, users = parse(d.blobs())
    own = {k: v for k, v in posts.items() if v["author"] == handle}
    return users.get(handle), own, why


def save(handle, prof, posts):
    d = DATA / P / handle
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    if prof:
        prof["snapshot_at"] = datetime.now(timezone.utc).isoformat()
        (d / f"profile_{stamp}.json").write_text(json.dumps(prof, ensure_ascii=False, indent=1))
    if posts:
        (d / f"posts_{stamp}.json").write_text(json.dumps(list(posts.values()), ensure_ascii=False, indent=1))
    return d


def cmd_browser(a):
    c = config()
    c[f"{P}_browser"] = a.kind
    ROOT.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(c, ensure_ascii=False, indent=1))
    where = {"chrome": "обычный Chrome Веры", "safari": "Safari Веры",
             "playwright": "отдельное окно Chrome (профиль ~/XT-Analyzer/chrome-profile)"}[a.kind]
    print(f"{P}: теперь читаем через {where}. Проверить: {CMD} status")


def cmd_login(a):
    d = driver()
    try:
        if isinstance(d, UserBrowserDriver):
            d.load(LOGIN[P])
            print(f"В открывшемся окне {d.a['app']} войдите своим логином и паролем (в чат их не пишите). "
                  f"Потом проверьте: {CMD} status")
            return
        d.page.goto(LOGIN[P])
        print("Войдите в открывшемся окне Chrome своим логином и паролем (в чат их не пишите).\n"
              "Когда увидите ленту — просто закройте окно Chrome.")
        d.wait_closed()
    finally:
        d.close()


def cmd_open(a):
    """Открыть окно анализатора, например чтобы Вера сама прошла проверку."""
    d = driver()
    try:
        if isinstance(d, UserBrowserDriver):
            d.load(BASE[P])
            print(f"Окно {d.a['app']} открыто.")
            return
        d.page.goto(BASE[P])
        print("Окно открыто. Закройте его, когда закончите.")
        d.wait_closed()
    finally:
        d.close()


def cmd_status(a):
    d = driver()
    try:
        ok = True
        if isinstance(d, PlaywrightDriver):
            ok = d.logged_in()  # нет куки — дальше и проверять нечего
        if ok:
            if isinstance(d, UserBrowserDriver):
                d.load(BASE[P] + ("/home" if P == "x" else "/"))
                pause(2, 3)
            else:
                d.goto(BASE[P] + ("/home" if P == "x" else "/"))
            try:
                guard(d)
                ok = d.logged_in()
            except Stop:
                ok = False
    finally:
        d.close()
    how = {"chrome": "обычный Chrome", "safari": "Safari", "playwright": "отдельное окно Chrome"}[browser_kind()]
    print(f"{P} ({how}): {'вход выполнен' if ok else 'НЕТ входа — войдите сами: ' + CMD + ' login'}")
    sys.exit(0 if ok else 3)


def cmd_scan(a):
    handles = [h.lstrip("@").lower() for h in a.handles]
    if len(handles) > 10:
        raise Stop("За один заход не больше 10 аккаунтов.")
    n = 10 ** 6 if a.all else a.n
    since = datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc) if a.since else None
    d = driver()
    try:
        for h in handles:
            for attempt in (1, 2):  # страница иногда не успевает догрузиться с первого раза
                prof, posts, why = collect_profile(d, h, n, a.max_scrolls, since)
                if posts or prof:
                    break
                pause(5, 8)
            if not posts and not prof:
                print(json.dumps(dict(handle=h, posts_collected=0, logged_in=d.logged_in(),
                                      note="Ничего не собрано: профиля нет, он закрыт, нужен вход, "
                                           "или сайт сменил формат данных. Данные не сохранены."), ensure_ascii=False))
                pause(6, 12)
                continue
            out = save(h, prof, posts)
            first = min((ts(p) for p in posts.values()), default=None)
            print(json.dumps(dict(handle=h, followers=(prof or {}).get("followers"), created_at=(prof or {}).get("created_at"),
                                  posts_collected=len(posts), earliest=first.isoformat() if first else None,
                                  stopped={"n": "набрано --n", "end": "долистал до первого поста",
                                           "since": "есть посты старше --since", "max": "кончились прокрутки"}[why],
                                  reached_first_post=why == "end",
                                  logged_in=d.logged_in(), dir=str(out)), ensure_ascii=False))
            pause(6, 12)
    finally:
        d.close()


def cmd_post(a):
    """Один пост: метрики + первые ответы (ответы — только как аудитория, в агрегате)."""
    d = driver()
    try:
        d.goto(a.url)
        guard(d)
        for _ in range(a.scrolls):
            d.scroll(2500)
            pause()
            d.check()
        posts, _ = parse(d.blobs())
    finally:
        d.close()
    out = ROOT / "posts" / P
    out.mkdir(parents=True, exist_ok=True)
    pid = a.url.split("?")[0].rstrip("/").split("/")[-1]
    f = out / f"{pid}.json"
    f.write_text(json.dumps(list(posts.values()), ensure_ascii=False, indent=1))
    main_post = posts.get(pid)
    print(json.dumps(dict(post=main_post, replies_collected=len(posts) - (1 if main_post else 0), file=str(f)),
                     ensure_ascii=False, indent=1))


def cmd_search(a):
    q = urllib.parse.quote(a.query)
    if P == "x":
        url = f"{BASE['x']}/search?q={q}&src=typed_query&f={'live' if a.latest else 'top'}"
    else:
        url = f"{BASE['threads']}/search?q={q}&serp_type=default" + ("&filter=recent" if a.latest else "")
    d = driver()
    try:
        d.goto(url)
        guard(d)
        for _ in range(a.scrolls):
            d.scroll(3000)
            pause()
            d.check()
        posts, users = parse(d.blobs())
    finally:
        d.close()
    key = metric_key(posts.values())
    rows = sorted(posts.values(), key=lambda p: p.get(key) or 0, reverse=True)
    out = ROOT / "search"
    out.mkdir(parents=True, exist_ok=True)
    f = out / f"{P}_{datetime.now():%Y%m%d_%H%M%S}.json"
    f.write_text(json.dumps(dict(query=a.query, platform=P, posts=rows, users=users), ensure_ascii=False, indent=1))
    authors = {}
    for p in rows:
        s = authors.setdefault(p["author"], dict(author=p["author"], posts=0, best=0, best_url=None,
                                                 followers=(users.get(p["author"]) or {}).get("followers")))
        s["posts"] += 1
        if (p.get(key) or 0) >= s["best"]:
            s["best"], s["best_url"] = p.get(key) or 0, p["url"]
    res = dict(query=a.query, metric=key, posts_found=len(rows), file=str(f),
               authors=sorted(authors.values(), key=lambda s: s["best"], reverse=True)[:a.top])
    if not rows:
        res["note"] = ("Постов не собрано. Если в окне браузера посты были видны — сайт сменил формат данных, "
                       "нужно поправить разбор в scripts/xt.py; если нет — по запросу пусто или нужен вход.")
    print(json.dumps(res, ensure_ascii=False, indent=1))


# ---------------- статистика ----------------
def load(handle):
    d = DATA / P / handle
    profs = sorted(d.glob("profile_*.json"))
    posts = {}
    for f in sorted(d.glob("posts_*.json")):
        for p in json.loads(f.read_text()):
            posts[p["id"]] = p
    return [json.loads(f.read_text()) for f in profs], posts


def own_posts(posts):
    own = [p for p in posts.values() if not p.get("is_repost") and not p.get("is_reply")]
    own.sort(key=ts)
    return own


def cmd_stats(a):
    tz = ZoneInfo(a.tz)
    now = datetime.now(timezone.utc)
    res = []
    for h in [x.lstrip("@").lower() for x in a.handles]:
        profs, posts = load(h)
        if not posts and not profs:
            res.append(dict(handle=h, error=f"нет данных — сначала {CMD} scan"))
            continue
        prof = profs[-1] if profs else {}
        own = own_posts(posts)
        key = metric_key(own)
        vals = [p.get(key) or 0 for p in own]
        med = statistics.median(vals) if vals else 0
        first = ts(own[0]) if own else None
        created = None
        if prof.get("created_at"):
            try:
                created = datetime.strptime(prof["created_at"], "%a %b %d %H:%M:%S %z %Y")
            except ValueError:
                pass
        start = created or first
        days = max((now - start).days, 1) if start else None
        span = max((ts(own[-1]) - first).days, 1) if len(own) > 1 else 1
        hours, wd = {}, {}
        for p in own:
            t = ts(p).astimezone(tz)
            hours.setdefault(t.hour, []).append(p.get(key) or 0)
            wd.setdefault(t.strftime("%a"), []).append(p.get(key) or 0)
        top = sorted(own, key=lambda p: p.get(key) or 0, reverse=True)[:a.top]
        growth = None
        snaps = [x for x in profs if x.get("followers") is not None and x.get("snapshot_at")]
        if len(snaps) >= 2 and (datetime.fromisoformat(snaps[-1]["snapshot_at"]) -
                                datetime.fromisoformat(snaps[0]["snapshot_at"])).total_seconds() >= 86400:
            profs = snaps  # прирост считаем только по замерам, между которыми хотя бы сутки
            t0 = datetime.fromisoformat(profs[0]["snapshot_at"]); t1 = datetime.fromisoformat(profs[-1]["snapshot_at"])
            dd = (t1 - t0).total_seconds() / 86400
            growth = dict(from_=profs[0]["followers"], to=profs[-1]["followers"], days=round(dd, 1),
                          per_day=round((profs[-1]["followers"] - profs[0]["followers"]) / dd, 1))
        nums = ("views", "likes", "replies", "reposts")
        res.append(dict(
            handle=h, platform=P, followers=prof.get("followers"), following=prof.get("following"),
            posts_total_profile=prof.get("posts"), bio=prof.get("bio"),
            account_created=created.date().isoformat() if created else None,
            first_post_collected=first.date().isoformat() if first else None,
            age_days=days, age_source="дата регистрации" if created else "первый собранный пост",
            followers_per_day_avg=round(prof["followers"] / days, 1) if prof.get("followers") and days else None,
            snapshots_growth=growth,
            own_posts_collected=len(own), posts_per_day=round(len(own) / span, 2) if own else None,
            metric=key, median=med,
            share_media=round(sum(bool(p.get("media")) for p in own) / len(own), 2) if own else None,
            share_video=round(sum("video" in (p.get("media") or []) for p in own) / len(own), 2) if own else None,
            first_posts=[dict(date=ts(p).date().isoformat(), **{k: p.get(k) for k in nums},
                              text=(p.get("text") or "")[:120], url=p["url"]) for p in own[:a.first]],
            top_posts=[dict(date=ts(p).date().isoformat(), score=round((p.get(key) or 0) / med, 1) if med else None,
                            **{k: p.get(k) for k in nums},
                            text=(p.get("text") or "")[:160], url=p["url"]) for p in top],
            best_hours=sorted(((hh, round(statistics.median(v))) for hh, v in hours.items() if len(v) >= 2), key=lambda x: -x[1])[:5],
            weekday_median={k: round(statistics.median(v)) for k, v in wd.items()},
            note="мало данных" if len(own) < 10 else None))
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.out:
        o = Path(a.out).expanduser(); o.mkdir(parents=True, exist_ok=True)
        (o / f"summary_{P}.json").write_text(txt)
    print(txt)


# ---------------- что работает в текстах (основа для написания постов) ----------------
URL_RE = re.compile(r"https?://\S+")


def feats(p):
    t = re.sub(r"\s*https://t\.co/\S+\s*$", "", p.get("text") or "")  # X дописывает ссылку на медиа
    lines = [l for l in t.split("\n") if l.strip()]
    return dict(len=len(t), lines=len(lines), first_line=(lines[0] if lines else "")[:200],
                question="?" in t, link=bool(URL_RE.search(t)), hashtags=len(re.findall(r"(?<!\w)#\w+", t)),
                media=bool(p.get("media")), video="video" in (p.get("media") or []), quote=bool(p.get("is_quote")), text=t)


def group(rows):
    if not rows:
        return None
    f = [r["f"] for r in rows]
    share = lambda k: round(sum(bool(x[k]) for x in f) / len(f), 2)
    return dict(n=len(rows), median_len=round(statistics.median(x["len"] for x in f)),
                median_lines=round(statistics.median(x["lines"] for x in f)),
                share_question=share("question"), share_media=share("media"), share_video=share("video"),
                share_link=share("link"), share_hashtags=share("hashtags"), share_quote=share("quote"))


def cmd_patterns(a):
    tz = ZoneInfo(a.tz)
    rows, skipped = [], []
    for h in [x.lstrip("@").lower() for x in a.handles]:
        own = own_posts(load(h)[1])
        if len(own) < 5:
            skipped.append(f"{h}: {len(own)} постов — мало для медианы")
            continue
        key = metric_key(own)
        med = statistics.median(p.get(key) or 0 for p in own)
        for p in own:
            rows.append(dict(p=p, f=feats(p), key=key, value=p.get(key) or 0,
                             score=round((p.get(key) or 0) / med, 2) if med else None))
    scored = [r for r in rows if r["score"] is not None]
    if not scored:
        raise Stop(f"Нет данных для сравнения. Сначала {CMD} scan по аккаунтам (от 5 своих постов у каждого). "
                   + "; ".join(skipped))
    scored.sort(key=lambda r: r["score"], reverse=True)
    hits = [r for r in scored if r["score"] >= a.hit]
    rest = [r for r in scored if r["score"] < a.hit]
    edges = [80, 180, 280] if P == "x" else [100, 250, 500]
    names = [f"до {edges[0]}", f"{edges[0]}–{edges[1]}", f"{edges[1]}–{edges[2]}", f"больше {edges[2]}"]
    buckets = {n: [] for n in names}
    for r in scored:
        buckets[names[sum(r["f"]["len"] > e for e in edges)]].append(r["score"])
    out = dict(
        platform=P, accounts=len(a.handles) - len(skipped), posts=len(scored), skipped=skipped,
        hit_rule=f"score ≥ {a.hit} (метрика поста / медиана его автора)",
        hits=group(hits), rest=group(rest),
        by_length={k: dict(n=len(v), median_score=round(statistics.median(v), 2)) for k, v in buckets.items() if v},
        top=[dict(author=r["p"]["author"], score=r["score"], metric=r["key"], value=r["value"],
                  likes=r["p"].get("likes"), replies=r["p"].get("replies"), reposts=r["p"].get("reposts"),
                  local_time=ts(r["p"]).astimezone(tz).strftime("%a %H:%M"), media=r["p"].get("media"),
                  len=r["f"]["len"], first_line=r["f"]["first_line"], text=r["f"]["text"], url=r["p"]["url"])
             for r in scored[:a.top]],
        note="мало данных: выводы только как гипотезы" if len(scored) < 30 or len(hits) < 5 else None)
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    if a.out:
        o = Path(a.out).expanduser(); o.mkdir(parents=True, exist_ok=True)
        (o / f"patterns_{P}.json").write_text(txt)
    print(txt)


# ---------------- проверка черновиков ----------------
def weighted_len(t):
    """Длина так, как её считает площадка. X: ссылка = 23, эмодзи и иероглифы = 2."""
    if P != "x":
        return len(t)
    t = URL_RE.sub("x" * 23, t)
    n = 0
    for ch in t:
        o = ord(ch)
        n += 1 if (o <= 4351 or 8192 <= o <= 8205 or 8208 <= o <= 8223 or 8242 <= o <= 8247) else 2
    return n


def cmd_check(a):
    """Черновик: Markdown, текст каждого поста — в блоке ```post … ```."""
    src = Path(a.file).expanduser().read_text()
    blocks = re.findall(r"```post[^\n]*\n(.*?)\n```", src, flags=re.S)
    if not blocks:
        raise Stop("В файле нет блоков ```post … ``` — нечего проверять.")
    limit = a.limit or LIMIT[P]
    bad = 0
    for i, b in enumerate(blocks, 1):
        n = weighted_len(b.strip())
        ok = n <= limit
        bad += not ok
        tags = len(re.findall(r"(?<!\w)#\w+", b))
        warn = ""
        if P == "threads" and tags > 1:
            warn = "  ⚠ больше одного тега: Threads делает темой только один"
        print(f"{i:>3}. {n:>4}/{limit} {'ок ' if ok else 'ДЛИННО: −' + str(n - limit)}  {b.strip().splitlines()[0][:60]}{warn}")
    print(f"Постов: {len(blocks)}, не проходят по длине: {bad}")
    sys.exit(1 if bad else 0)


def main():
    if P not in BASE:
        sys.exit("Запускайте через обёртку скила (xa или tha): она задаёт площадку XT_PLATFORM.")
    ap = argparse.ArgumentParser(prog=Path(CMD).name)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("browser"); s.add_argument("kind", choices=("chrome", "safari", "playwright")); s.set_defaults(f=cmd_browser)
    sp.add_parser("login").set_defaults(f=cmd_login)
    sp.add_parser("open").set_defaults(f=cmd_open)
    sp.add_parser("status").set_defaults(f=cmd_status)
    s = sp.add_parser("scan"); s.add_argument("handles", nargs="+")
    s.add_argument("--n", type=int, default=60); s.add_argument("--all", action="store_true", help="листать до первого поста")
    s.add_argument("--max-scrolls", type=int, default=120)
    s.add_argument("--since", help="YYYY-MM-DD: перестать листать, как только встретился пост старше этой даты")
    s.set_defaults(f=cmd_scan)
    s = sp.add_parser("post"); s.add_argument("url")
    s.add_argument("--scrolls", type=int, default=6); s.set_defaults(f=cmd_post)
    s = sp.add_parser("search"); s.add_argument("query")
    s.add_argument("--latest", action="store_true"); s.add_argument("--scrolls", type=int, default=8)
    s.add_argument("--top", type=int, default=25); s.set_defaults(f=cmd_search)
    s = sp.add_parser("stats"); s.add_argument("handles", nargs="+")
    s.add_argument("--tz", default="America/New_York"); s.add_argument("--top", type=int, default=5)
    s.add_argument("--first", type=int, default=10); s.add_argument("--out"); s.set_defaults(f=cmd_stats)
    s = sp.add_parser("patterns"); s.add_argument("handles", nargs="+")
    s.add_argument("--tz", default="America/New_York"); s.add_argument("--top", type=int, default=20)
    s.add_argument("--hit", type=float, default=2.0, help="во сколько раз выше медианы автора считать выстрелом")
    s.add_argument("--out"); s.set_defaults(f=cmd_patterns)
    s = sp.add_parser("check"); s.add_argument("file")
    s.add_argument("--limit", type=int, help="свой предел длины (например 25000 для X Premium)"); s.set_defaults(f=cmd_check)
    a = ap.parse_args()
    try:
        a.f(a)
    except Stop as e:
        print(f"СТОП: {e}", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
