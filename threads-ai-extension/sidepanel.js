// Боковая панель: настройки, стили и «программа», которая проходит по ленте и комментирует.
const P = window.ThreadsPrompts;
const L = window.ThreadsLLM;
const $ = (id) => document.getElementById(id);

const state = {
  settings: null, styles: null, task: null,
  running: false, stop: false,
  reviewResolve: null
};

// ---------- хранилище ----------

async function loadAll() {
  const s = await chrome.storage.local.get(['settings', 'styles', 'task']);
  state.settings = Object.assign({}, P.DEFAULT_SETTINGS, s.settings || {});
  if (!state.settings.apiKeys) state.settings.apiKeys = {};
  state.styles = (s.styles && s.styles.length) ? s.styles : P.DEFAULT_STYLES.slice();
  state.task = Object.assign({}, P.DEFAULT_TASK, s.task || {});
}
const saveSettings = () => chrome.storage.local.set({ settings: state.settings });
const saveStyles = () => chrome.storage.local.set({ styles: state.styles });
const saveTask = () => chrome.storage.local.set({ task: state.task });

function todayKey() {
  const d = new Date();
  return d.getFullYear() + '-' + (d.getMonth() + 1) + '-' + d.getDate();
}
async function getCounters() {
  const { counters } = await chrome.storage.local.get('counters');
  if (!counters || counters.date !== todayKey()) return { date: todayKey(), comments: 0, likes: 0 };
  return counters;
}
async function bumpCounter(kind) {
  const c = await getCounters();
  c[kind]++;
  await chrome.storage.local.set({ counters: c });
  renderToday(c);
  return c;
}
function renderToday(c) { $('today').textContent = '💬 ' + c.comments + ' · ❤️ ' + c.likes; }

async function getDoneIds() {
  const { doneIds } = await chrome.storage.local.get('doneIds');
  return doneIds || [];
}
async function addDoneId(id) {
  const ids = await getDoneIds();
  ids.push(id);
  await chrome.storage.local.set({ doneIds: ids.slice(-5000) });
}
async function addLog(entry) {
  const { log } = await chrome.storage.local.get('log');
  const arr = log || [];
  arr.unshift(Object.assign({ at: new Date().toISOString() }, entry));
  await chrome.storage.local.set({ log: arr.slice(0, 1000) });
}

// ---------- вкладки ----------

document.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => {
  document.querySelectorAll('.tab').forEach(x => x.classList.toggle('active', x === t));
  document.querySelectorAll('.pane').forEach(p => p.classList.toggle('active', p.id === 'pane-' + t.dataset.tab));
  if (t.dataset.tab === 'log') renderLog();
}));

// ---------- форма задания ----------

const TASK_NUM = ['everyN', 'count', 'minLikes', 'minReplies', 'maxAgeHours', 'pauseMin', 'pauseMax'];
const TASK_BOOL = ['noMedia', 'doLike', 'doComment'];

function renderStyleSelect() {
  const sel = $('styleId');
  sel.innerHTML = '';
  const men = $('styleMenId');
  men.innerHTML = '<option value="">Тот же, что основной</option>';
  state.styles.forEach(s => {
    const o = document.createElement('option');
    o.value = s.id; o.textContent = s.name;
    sel.append(o);
    men.append(o.cloneNode(true));
  });
  sel.value = state.styles.some(s => s.id === state.task.styleId) ? state.task.styleId : state.styles[0].id;
  men.value = state.styles.some(s => s.id === state.task.styleMenId) ? state.task.styleMenId : '';
}
function applySourceClass() {
  const src = (document.querySelector('input[name=source]:checked') || {}).value || 'feed';
  document.body.classList.toggle('src-feed', src === 'feed');
  document.body.classList.toggle('src-filters', src === 'filters');
}
document.querySelectorAll('input[name=source]').forEach(r => r.addEventListener('change', applySourceClass));

function fillTask() {
  const t = state.task;
  $('instruction').value = t.instruction || '';
  TASK_NUM.forEach(k => { $(k).value = t[k]; });
  TASK_BOOL.forEach(k => { $(k).checked = !!t[k]; });
  $('topicFilter').value = t.topicFilter || '';
  $('authorGender').value = t.authorGender || '';
  document.querySelectorAll('input[name=mode]').forEach(r => { r.checked = r.value === t.mode; });
  document.querySelectorAll('input[name=source]').forEach(r => { r.checked = r.value === (t.source || 'feed'); });
  $('feedHint').value = t.feedHint || '';
  renderStyleSelect();
  applySourceClass();
}

function readTask() {
  const t = state.task;
  t.instruction = $('instruction').value.trim();
  t.styleId = $('styleId').value;
  t.styleMenId = $('styleMenId').value;
  const src = document.querySelector('input[name=source]:checked');
  t.source = src ? src.value : 'feed';
  t.feedHint = $('feedHint').value.trim();
  if (!t.everyN || t.everyN < 1) t.everyN = 3;
  TASK_NUM.forEach(k => { const v = parseFloat($(k).value); t[k] = isNaN(v) ? 0 : v; });
  TASK_BOOL.forEach(k => { t[k] = $(k).checked; });
  t.topicFilter = $('topicFilter').value.trim();
  t.authorGender = $('authorGender').value;
  const m = document.querySelector('input[name=mode]:checked');
  t.mode = m ? m.value : 'review';
  if (t.count < 1) t.count = 1;
  if (t.pauseMin < 10) t.pauseMin = 10;
  if (t.pauseMax < t.pauseMin) t.pauseMax = t.pauseMin;
  saveTask();
  return t;
}

document.querySelectorAll('#pane-task input, #pane-task select, #pane-task textarea').forEach(el => {
  if (el.id === 'freeText') return;
  el.addEventListener('change', readTask);
});

$('parseBtn').addEventListener('click', async () => {
  const text = $('freeText').value.trim();
  if (!text) return;
  const btn = $('parseBtn');
  btn.disabled = true; btn.textContent = '✨ Разбираю…';
  try {
    const { system, user } = P.buildParseTaskPrompt(text, state.styles);
    const out = await llm(system, user, 800);
    const j = P.extractJson(out);
    if (!j) throw new Error('Не получилось разобрать ответ нейросети');
    const t = state.task;
    ['count', 'minLikes', 'minReplies', 'maxAgeHours'].forEach(k => { if (typeof j[k] === 'number') t[k] = j[k]; });
    ['noMedia', 'doLike'].forEach(k => { if (typeof j[k] === 'boolean') t[k] = j[k]; });
    if (typeof j.topicFilter === 'string') t.topicFilter = j.topicFilter;
    if (['', 'men', 'women'].includes(j.authorGender)) t.authorGender = j.authorGender;
    if (typeof j.instruction === 'string' && j.instruction) t.instruction = j.instruction;
    if (j.styleId && state.styles.some(s => s.id === j.styleId)) t.styleId = j.styleId;
    saveTask();
    fillTask();
    btn.textContent = '✅ Готово — проверь поля ниже';
  } catch (e) {
    btn.textContent = '⚠️ ' + e.message;
  }
  btn.disabled = false;
  setTimeout(() => { btn.textContent = '✨ Разобрать в настройки'; }, 4000);
});

// ---------- нейросеть ----------

function effectiveSettings() {
  const s = Object.assign({}, state.settings);
  s.apiKey = (s.apiKeys || {})[s.provider] || '';
  return s;
}
function llm(system, user, maxTokens) {
  return L.callLLM(effectiveSettings(), system, user, maxTokens);
}

// ---------- связь со страницей Threads ----------

async function getThreadsTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !/^https:\/\/(www\.)?threads\.(com|net)\//.test(tab.url || '')) {
    throw new Error('Открой threads.com в текущей вкладке и запусти снова.');
  }
  return tab;
}

async function ensureContent(tabId) {
  try {
    const r = await chrome.tabs.sendMessage(tabId, { cmd: 'ping' });
    if (r && r.ok) return;
  } catch (e) { /* скрипт ещё не загружен */ }
  await chrome.scripting.insertCSS({ target: { tabId }, files: ['content.css'] });
  await chrome.scripting.executeScript({ target: { tabId }, files: ['prompts.js', 'content.js'] });
  await sleep(300);
}

async function send(tabId, msg) {
  await ensureContent(tabId);
  const r = await chrome.tabs.sendMessage(tabId, msg);
  return r || { ok: false, error: 'Страница не ответила' };
}

function waitTabComplete(tabId, timeout = 20000) {
  return new Promise(resolve => {
    const done = () => { chrome.tabs.onUpdated.removeListener(fn); clearTimeout(t); resolve(); };
    const fn = (id, info) => { if (id === tabId && info.status === 'complete') done(); };
    const t = setTimeout(done, timeout);
    chrome.tabs.onUpdated.addListener(fn);
  });
}

async function openPostInTab(tabId, url) {
  await chrome.tabs.update(tabId, { url });
  await waitTabComplete(tabId);
  await sleep(2500);
}

// Адрес ленты, с которой начали: туда возвращаемся после ответов.
function feedUrlOf(url) {
  return url && !/\/post\//.test(url) ? url : 'https://www.threads.com/';
}
async function backToFeed(tab) {
  const cur = await chrome.tabs.get(tab.id);
  if (cur.url !== tab.feedUrl) {
    setStatus('Возвращаюсь в ленту…');
    await openPostInTab(tab.id, tab.feedUrl);
  }
}
function scanSummary(stats, picked) {
  const rej = Object.entries(stats.rejected || {}).map(([k, v]) => k + ': ' + v).join(', ');
  return 'Просмотрено постов: ' + stats.seen + ', подходят: ' + picked + (rej ? ' (отсеяно — ' + rej + ')' : '');
}

const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const rand = (a, b) => a + Math.random() * (b - a);

async function sleepWithStatus(sec, label) {
  const end = Date.now() + sec * 1000;
  while (Date.now() < end) {
    if (state.stop) return;
    setStatus(label + ' ' + Math.ceil((end - Date.now()) / 1000) + ' сек…');
    await sleep(500);
  }
}

// ---------- прогресс ----------

function setStatus(t) { $('progStatus').textContent = t; }
function setBadge(text, cls) {
  const b = $('progBadge');
  b.textContent = text;
  b.className = 'badge' + (cls ? ' ' + cls : '');
}
function logLine(text, cls) {
  const li = document.createElement('li');
  li.textContent = text;
  if (cls) li.className = cls;
  $('runlog').append(li);
  li.scrollIntoView({ block: 'nearest' });
}
function setProgress(done, total) {
  $('barFill').style.width = Math.min(100, Math.round(done / Math.max(1, total) * 100)) + '%';
  $('progTitle').textContent = 'Комментирование · ' + done + ' / ' + total;
}

// ---------- проверка комментария вручную ----------

function showReview(post, variants) {
  $('review').classList.remove('hidden');
  const pv = $('reviewPost');
  pv.innerHTML = '';
  const b = document.createElement('b');
  b.textContent = '@' + post.author + ' · ❤️ ' + post.likes + ' · 💬 ' + post.replies;
  pv.append(b, document.createTextNode(post.text));
  const box = $('reviewVariants');
  box.innerHTML = '';
  variants.forEach((v, i) => {
    const wrap = document.createElement('label');
    wrap.className = 'variant';
    const r = document.createElement('input');
    r.type = 'radio'; r.name = 'rv'; r.value = i; r.checked = i === 0;
    const ta = document.createElement('textarea');
    ta.rows = 3; ta.value = v;
    ta.addEventListener('focus', () => { r.checked = true; });
    wrap.append(r, ta);
    box.append(wrap);
  });
  return new Promise(resolve => { state.reviewResolve = resolve; });
}
function resolveReview(action) {
  if (!state.reviewResolve) return;
  let text = '';
  if (action === 'publish') {
    const r = document.querySelector('input[name=rv]:checked');
    const wrap = r && r.closest('.variant');
    text = wrap ? wrap.querySelector('textarea').value.trim() : '';
    if (!text) return;
  }
  const fn = state.reviewResolve;
  state.reviewResolve = null;
  $('review').classList.add('hidden');
  fn({ action, text });
}
$('rvPublish').addEventListener('click', () => resolveReview('publish'));
$('rvSkip').addEventListener('click', () => resolveReview('skip'));
$('rvRegen').addEventListener('click', () => resolveReview('regen'));

// ---------- программа ----------

async function generate(post, n, styleId) {
  const style = P.styleById(state.styles, styleId || state.task.styleId);
  const { system, user } = P.buildCommentPrompt({ settings: state.settings, task: state.task, style, post, variants: n });
  const out = await llm(system, user, 900);
  return P.parseVariants(out);
}

async function aiFilter(posts, topic, gender) {
  const keep = [];
  for (let i = 0; i < posts.length; i += 20) {
    if (state.stop) break;
    const chunk = posts.slice(i, i + 20);
    setStatus('AI-фильтр: проверяю посты ' + (i + 1) + '–' + (i + chunk.length) + ' из ' + posts.length + '…');
    const { system, user } = P.buildFilterPrompt(topic, chunk, gender);
    const out = await llm(system, user, 600);
    const idx = P.parseKeep(out, chunk.length);
    if (idx === null) { keep.push(...chunk); continue; } // не поняли ответ — не теряем посты
    idx.forEach(k => keep.push(chunk[k]));
  }
  return keep;
}

// Режим «листать ленту»: берём новые посты порциями, из каждых N выбираем самый интересный.
async function* feedCandidates(tab, task, settings) {
  const seen = new Set(await getDoneIds());
  const n = Math.max(1, Math.round(task.everyN || 3));
  let empty = 0;
  while (!state.stop) {
    await backToFeed(tab);
    setStatus('Листаю ленту…');
    const scan = await send(tab.id, {
      cmd: 'scan', need: n * 4, maxScrolls: 6,
      exclude: [...seen],
      filters: {
        minLikes: task.minLikes, minReplies: task.minReplies, maxAgeHours: task.maxAgeHours,
        noMedia: task.noMedia, myUsername: settings.myUsername
      }
    });
    if (!scan.ok) throw new Error(scan.error);
    const posts = scan.posts;
    posts.forEach(p => seen.add(p.id));
    logLine(scanSummary(scan.stats, posts.length));
    if (!scan.stats.seen) throw new Error('На странице не нашлось ни одного поста. Открой ленту Threads (threads.com) и запусти снова.');
    if (!posts.length) {
      if (++empty >= 3) {
        logLine('Подходящих постов больше нет. Ослабь фильтры (меньше лайков, старше по времени) или открой другую ленту.', 'bad');
        return;
      }
      continue;
    }
    empty = 0;
    setStatus('Выбираю интересные посты из ' + posts.length + '…');
    const { system, user } = P.buildPickPrompt(posts, settings, task.feedHint);
    let picks = null;
    try { picks = P.parsePick(await llm(system, user, 900), posts.length); }
    catch (e) { if (/ключ|401|403/.test(e.message)) throw e; logLine('Ошибка выбора постов: ' + e.message, 'bad'); }
    for (let i = 0; i < posts.length; i += n) {
      let best = -1, bestScore = -1;
      for (let k = i; k < Math.min(i + n, posts.length); k++) {
        const sc = picks && picks[k] ? picks[k].s : (k === i ? 5 : 0);
        if (sc > bestScore) { bestScore = sc; best = k; }
      }
      if (best < 0 || bestScore < 5) continue;
      const g = picks && picks[best] ? picks[best].g : 'u';
      yield { post: posts[best], gender: g, styleId: g === 'm' && task.styleMenId ? task.styleMenId : task.styleId };
      if (state.stop) return;
    }
  }
}

async function* filterCandidates(tab, task, settings) {
  setStatus('Собираю ленту…');
  const aiFiltering = !!(task.topicFilter || task.authorGender);
  const need = task.count * (aiFiltering ? (task.topicFilter && task.authorGender ? 8 : 5) : 2) + 3;
  const scan = await send(tab.id, {
    cmd: 'scan', need, maxScrolls: 25,
    exclude: await getDoneIds(),
    filters: {
      minLikes: task.minLikes, minReplies: task.minReplies, maxAgeHours: task.maxAgeHours,
      noMedia: task.noMedia, myUsername: settings.myUsername
    }
  });
  if (!scan.ok) throw new Error(scan.error);
  logLine(scanSummary(scan.stats, scan.posts.length));
  let posts = scan.posts;
  if (aiFiltering && posts.length && !state.stop) {
    posts = await aiFilter(posts, task.topicFilter, task.authorGender);
    logLine('После AI-фильтра' + (task.authorGender === 'men' ? ' (только мужчины)' : task.authorGender === 'women' ? ' (только женщины)' : '') + ': ' + posts.length);
  }
  if (!posts.length) throw new Error('Не нашлось подходящих постов. Ослабь фильтры или открой другую ленту (поиск по теме, профиль).');
  const styleId = task.authorGender === 'men' && task.styleMenId ? task.styleMenId : task.styleId;
  for (const post of posts) yield { post, gender: task.authorGender === 'men' ? 'm' : 'u', styleId };
}

async function run() {
  const task = readTask();
  const settings = state.settings;
  if (!task.doComment && !task.doLike) { alert('Включи хотя бы одно действие: комментарий или лайк.'); return; }
  if (!effectiveSettings().apiKey && task.doComment) { alert('Добавь API-ключ на вкладке «Настройки».'); return; }

  let tab;
  try { tab = await getThreadsTab(); } catch (e) { alert(e.message); return; }
  tab.feedUrl = feedUrlOf(tab.url);

  state.running = true; state.stop = false;
  $('runBtn').classList.add('hidden');
  $('stopBtn').classList.remove('hidden');
  $('progress').classList.remove('hidden');
  $('runlog').innerHTML = '';
  setBadge('работает');
  setProgress(0, task.count);

  let done = 0;
  try {
    const counters = await getCounters();
    if (task.doComment && counters.comments >= settings.dailyLimit) {
      throw new Error('Дневной лимит комментариев исчерпан (' + settings.dailyLimit + '). Можно поднять в настройках.');
    }

    const feedMode = task.source === 'feed';
    const source = feedMode ? feedCandidates(tab, task, settings) : filterCandidates(tab, task, settings);

    let lastAction = 0;
    for await (const item of source) {
      const post = item.post;
      if (state.stop || done >= task.count) break;
      const c = await getCounters();
      if (task.doComment && c.comments >= settings.dailyLimit) { logLine('Достигнут дневной лимит комментариев.', 'bad'); break; }

      const short = (item.gender === 'm' ? '♂ ' : item.gender === 'f' ? '♀ ' : '') + '@' + post.author + ': ' + post.text.replace(/\s+/g, ' ').slice(0, 60) + '…';
      let text = '';

      if (task.doComment) {
        let decided = false;
        while (!decided && !state.stop) {
          setStatus('Пишу комментарий для ' + short);
          let gen;
          try { gen = await generate(post, task.mode === 'review' ? 3 : 1, item.styleId); }
          catch (e) { logLine('Ошибка нейросети: ' + e.message, 'bad'); if (/ключ|401|403/.test(e.message)) throw e; break; }
          if (!gen.variants.length) { logLine('Пропуск ' + short + ' — ' + (gen.skip || 'нейросеть не стала писать')); break; }

          if (task.mode === 'review') {
            setBadge('ждёт тебя');
            setStatus('Проверь комментарий и нажми «Опубликовать» или «Пропустить».');
            const d = await showReview(post, gen.variants);
            setBadge('работает');
            if (d.action === 'regen') continue;
            if (d.action === 'skip' || d.action === 'stop') { logLine('Пропущено: ' + short); decided = true; text = ''; break; }
            text = d.text;
          } else {
            text = gen.variants[0];
          }
          decided = true;
        }
        if (state.stop) break;
        if (!text) continue;
      }

      // Пауза между действиями, чтобы не выглядеть как бот.
      const pause = rand(task.pauseMin, task.pauseMax);
      const waited = (Date.now() - lastAction) / 1000;
      if (lastAction && waited < pause) await sleepWithStatus(pause - waited, 'Пауза перед следующим действием:');
      if (state.stop) break;

      // Открываем страницу поста: там есть поле «Ответьте…» — так надёжнее, чем из ленты.
      setStatus('Открываю пост ' + short);
      await openPostInTab(tab.id, post.url);
      const where = await send(tab.id, { cmd: 'read', postId: post.id });
      if (!where.ok) { logLine('Пост не открылся, пропускаю: ' + short, 'bad'); lastAction = Date.now(); continue; }
      if (where.post && where.post.liked) post.liked = true;

      let liked = false;
      if (task.doLike && !post.liked) {
        const cc = await getCounters();
        if (cc.likes < settings.dailyLikeLimit) {
          setStatus('Ставлю лайк: ' + short);
          const r = await send(tab.id, { cmd: 'like', postId: post.id });
          if (r.ok && !r.already) { liked = true; await bumpCounter('likes'); }
          else if (!r.ok) logLine('Лайк не поставлен: ' + r.error, 'bad');
          await sleep(rand(1500, 3500));
        }
      }

      if (text) {
        setStatus('Публикую комментарий: ' + short);
        const r = await send(tab.id, { cmd: 'reply', postId: post.id, text, publish: true });
        if (!r.ok) {
          logLine('Не опубликовано (' + short + '): ' + r.error, 'bad');
          lastAction = Date.now();
          continue;
        }
        await bumpCounter('comments');
      }

      await addDoneId(post.id);
      await addLog({ url: post.url, author: post.author, post: post.text.slice(0, 300), comment: text, liked });
      done++;
      lastAction = Date.now();
      setProgress(done, task.count);
      logLine((text ? '💬 ' : '') + (liked ? '❤️ ' : '') + short + (text ? ' → «' + text + '»' : ''), 'ok');
    }

    try { await backToFeed(tab); } catch (e) { /* вкладку могли закрыть */ }
    setBadge(state.stop ? 'остановлено' : 'готово', state.stop ? 'err' : 'done');
    setStatus((state.stop ? 'Остановлено. ' : 'Готово. ') + 'Сделано: ' + done + ' из ' + task.count + '.');
  } catch (e) {
    setBadge('ошибка', 'err');
    setStatus(e.message);
    logLine(e.message, 'bad');
  } finally {
    state.running = false;
    state.reviewResolve = null;
    $('review').classList.add('hidden');
    $('runBtn').classList.remove('hidden');
    $('stopBtn').classList.add('hidden');
  }
}

$('runBtn').addEventListener('click', () => { if (!state.running) run(); });
$('stopBtn').addEventListener('click', () => {
  state.stop = true;
  if (state.reviewResolve) { const fn = state.reviewResolve; state.reviewResolve = null; fn({ action: 'stop' }); }
  setStatus('Останавливаю…');
});

// ---------- стили ----------

let editingStyleId = null;
function renderStyles() {
  const list = $('stylesList');
  list.innerHTML = '';
  state.styles.forEach(s => {
    const item = document.createElement('div');
    item.className = 'style-item';
    const b = document.createElement('b'); b.textContent = s.name;
    const p = document.createElement('p'); p.textContent = s.text;
    const row = document.createElement('div'); row.className = 'row';
    const ed = document.createElement('button'); ed.className = 'btn ghost'; ed.textContent = 'Изменить';
    const del = document.createElement('button'); del.className = 'btn ghost'; del.textContent = 'Удалить';
    ed.onclick = () => {
      editingStyleId = s.id;
      $('newStyleName').value = s.name; $('newStyleText').value = s.text;
      $('addStyleBtn').textContent = 'Сохранить изменения';
      $('newStyleName').scrollIntoView({ behavior: 'smooth' });
    };
    del.onclick = () => {
      if (state.styles.length <= 1) return;
      if (!confirm('Удалить стиль «' + s.name + '»?')) return;
      state.styles = state.styles.filter(x => x.id !== s.id);
      saveStyles(); renderStyles(); renderStyleSelect();
    };
    row.append(ed, del);
    item.append(b, p, row);
    list.append(item);
  });
}
$('addStyleBtn').addEventListener('click', () => {
  const name = $('newStyleName').value.trim();
  const text = $('newStyleText').value.trim();
  if (!name || !text) return;
  if (editingStyleId) {
    const s = state.styles.find(x => x.id === editingStyleId);
    if (s) { s.name = name; s.text = text; }
  } else {
    state.styles.push({ id: 'custom-' + Date.now(), name, text });
  }
  editingStyleId = null;
  $('newStyleName').value = ''; $('newStyleText').value = '';
  $('addStyleBtn').textContent = 'Добавить стиль';
  saveStyles(); renderStyles(); renderStyleSelect();
});
$('resetStylesBtn').addEventListener('click', () => {
  if (!confirm('Вернуть стандартные стили? Твои стили будут удалены.')) return;
  state.styles = P.DEFAULT_STYLES.slice();
  saveStyles(); renderStyles(); renderStyleSelect();
});

// ---------- настройки ----------

function renderProviderUI() {
  const p = $('provider').value;
  const info = L.PROVIDERS[p];
  $('keyHint').textContent = 'Где взять: ' + info.keyHint + '. Ключ хранится только в этом браузере.';
  $('apiKey').value = (state.settings.apiKeys || {})[p] || '';
  $('model').placeholder = info.defaultModel || 'нажми «Загрузить доступные модели»';
  const dl = $('modelList');
  dl.innerHTML = '';
  info.models.forEach(m => {
    const o = document.createElement('option');
    o.value = m.id; if (m.note) o.label = m.note;
    dl.append(o);
  });
  $('modelSelect').classList.add('hidden');
}

function fillSettings() {
  const s = state.settings;
  const sel = $('provider');
  sel.innerHTML = '';
  Object.entries(L.PROVIDERS).forEach(([id, info]) => {
    const o = document.createElement('option');
    o.value = id; o.textContent = info.label;
    sel.append(o);
  });
  sel.value = s.provider;
  renderProviderUI();
  $('model').value = s.model || '';
  ['about', 'myUsername', 'language'].forEach(k => { $(k).value = s[k] || ''; });
  ['maxChars', 'dailyLimit', 'dailyLikeLimit'].forEach(k => { $(k).value = s[k]; });
}

function readSettings() {
  const s = state.settings;
  const prevProvider = s.provider;
  s.provider = $('provider').value;
  s.apiKeys = s.apiKeys || {};
  s.apiKeys[s.provider] = $('apiKey').value.trim();
  if (prevProvider !== s.provider && !$('model').value.trim()) s.model = '';
  s.model = $('model').value.trim();
  s.about = $('about').value.trim();
  s.myUsername = $('myUsername').value.trim().replace(/^@/, '');
  s.language = $('language').value.trim() || 'русский';
  s.maxChars = parseInt($('maxChars').value, 10) || 220;
  s.dailyLimit = parseInt($('dailyLimit').value, 10) || 40;
  s.dailyLikeLimit = parseInt($('dailyLikeLimit').value, 10) || 100;
  s.apiKey = s.apiKeys[s.provider]; // для кнопки ✦ на странице
  return saveSettings();
}

$('provider').addEventListener('change', () => { $('model').value = ''; renderProviderUI(); });
$('saveSettingsBtn').addEventListener('click', async () => {
  await readSettings();
  const b = $('saveSettingsBtn');
  b.textContent = '✅ Сохранено';
  setTimeout(() => { b.textContent = 'Сохранить'; }, 1500);
});
$('testKeyBtn').addEventListener('click', async () => {
  await readSettings();
  $('testResult').textContent = 'Проверяю…';
  try {
    const out = await llm('Ответь одним словом.', 'Скажи «работает».', 50);
    $('testResult').textContent = '✅ Ключ работает. Ответ модели: ' + out.slice(0, 60);
  } catch (e) {
    $('testResult').textContent = '⚠️ ' + e.message;
  }
});
$('loadModelsBtn').addEventListener('click', async () => {
  await readSettings();
  $('testResult').textContent = 'Загружаю модели…';
  try {
    const p = state.settings.provider;
    const models = await L.listModels(p, (state.settings.apiKeys || {})[p]);
    if (!models.length) throw new Error('Список моделей пуст.');
    const sel = $('modelSelect');
    sel.innerHTML = '';
    const first = document.createElement('option');
    first.value = ''; first.textContent = '— выбери модель (' + models.length + ') —';
    sel.append(first);
    models.forEach(m => {
      const o = document.createElement('option');
      o.value = m.id; o.textContent = m.id + (m.note && m.note !== m.id ? ' — ' + m.note : '');
      if (m.id === $('model').value) o.selected = true;
      sel.append(o);
    });
    sel.classList.remove('hidden');
    $('testResult').textContent = 'Выбери модель в списке, затем «Проверить ключ» и «Сохранить».';
  } catch (e) {
    $('testResult').textContent = '⚠️ ' + e.message;
  }
});
$('modelSelect').addEventListener('change', async () => {
  if (!$('modelSelect').value) return;
  $('model').value = $('modelSelect').value;
  await readSettings();
});
$('diagBtn').addEventListener('click', async () => {
  const out = $('diagOut');
  out.classList.remove('hidden');
  try {
    const tab = await getThreadsTab();
    const r = await send(tab.id, { cmd: 'diagnose' });
    out.textContent = JSON.stringify(r, null, 2);
  } catch (e) {
    out.textContent = e.message;
  }
});

// ---------- журнал ----------

async function renderLog() {
  const { log } = await chrome.storage.local.get('log');
  const list = $('logList');
  list.innerHTML = '';
  if (!log || !log.length) { list.textContent = 'Пока пусто.'; return; }
  log.forEach(e => {
    const item = document.createElement('div'); item.className = 'log-item';
    const a = document.createElement('a'); a.href = e.url; a.target = '_blank'; a.textContent = '@' + e.author;
    const meta = document.createElement('div'); meta.className = 'meta';
    meta.textContent = new Date(e.at).toLocaleString('ru-RU') + (e.liked ? ' · ❤️ лайк' : '');
    const txt = document.createElement('div'); txt.className = 'txt';
    txt.textContent = e.comment ? '💬 ' + e.comment : '(только лайк)';
    item.append(a, meta, txt);
    list.append(item);
  });
}
$('clearLogBtn').addEventListener('click', async () => {
  if (!confirm('Очистить журнал? Список уже прокомментированных постов сохранится, чтобы не комментировать их повторно.')) return;
  await chrome.storage.local.set({ log: [] });
  renderLog();
});
$('exportLogBtn').addEventListener('click', async () => {
  const { log } = await chrome.storage.local.get('log');
  const q = (v) => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
  const rows = [['Дата', 'Автор', 'Ссылка', 'Пост', 'Комментарий', 'Лайк']]
    .concat((log || []).map(e => [e.at, e.author, e.url, e.post, e.comment, e.liked ? 'да' : '']));
  const csv = '\ufeff' + rows.map(r => r.map(q).join(',')).join('\n');
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url; a.download = 'threadsai-log.csv'; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
});

// ---------- старт ----------

(async function init() {
  await loadAll();
  fillTask();
  fillSettings();
  renderStyles();
  renderToday(await getCounters());
  if (!(state.settings.apiKeys || {})[state.settings.provider]) {
    document.querySelector('.tab[data-tab="settings"]').click();
  }
})();
