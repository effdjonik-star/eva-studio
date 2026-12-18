// Работает на страницах threads.com. Умеет:
//  - собирать посты из ленты с фильтрами (scan);
//  - открывать ответ к посту, вставлять текст и публиковать (reply);
//  - ставить лайк (like);
//  - показывать кнопку ✦ у каждого поста для ручной генерации комментария.
// Все селекторы собраны в SEL — если Threads поменяет вёрстку, править только здесь.

(function () {
  if (window.__threadsAiLoaded) return;
  window.__threadsAiLoaded = true;

  const SEL = {
    post: 'div[data-pressable-container="true"]',
    postLink: 'a[href*="/post/"]',
    authorLink: 'a[href^="/@"]',
    time: 'time[datetime]',
    textbox: '[contenteditable="true"][role="textbox"], div[contenteditable="true"]',
    dialog: 'div[role="dialog"]'
  };
  // Подписи кнопок. Threads кладёт их в <svg><title> (раньше — в aria-label),
  // например: «Поставить "Нравится"», «Ответ», «Сделать репост».
  const LABELS = {
    reply: ['ответ', 'ответить', 'reply', 'комментарий', 'comment'],
    publish: ['опубликовать', 'post', 'ответ', 'ответить', 'reply', 'отправить', 'send']
  };
  const isLikeLabel = (l) => l.includes('нравится') || /^(un)?like$/.test(l);
  const isUnlikeLabel = (l) => /^(убрать|не нрав|отменить|unlike|удалить)/.test(l);

  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const rnd = (a, b) => a + Math.random() * (b - a);
  const norm = (s) => (s || '').replace(/["«»“”']/g, '').replace(/\s+/g, ' ').trim().toLowerCase();

  function isVisible(el) {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function parseCount(str) {
    if (!str) return 0;
    let s = str.replace(/\s/g, '').replace(',', '.').toLowerCase();
    const m = s.match(/([\d.]+)(тыс|k|млн|m)?/);
    if (!m) return 0;
    let n = parseFloat(m[1]);
    if (m[2] === 'тыс' || m[2] === 'k') n *= 1000;
    if (m[2] === 'млн' || m[2] === 'm') n *= 1e6;
    return Math.round(n);
  }

  function postIdFromHref(href) {
    const m = (href || '').match(/\/post\/([A-Za-z0-9_-]+)/);
    return m ? m[1] : null;
  }

  // Подпись элемента: aria-label кнопки или иконки, либо <title> внутри svg.
  function labelOf(el) {
    if (!el) return '';
    const own = el.getAttribute && el.getAttribute('aria-label');
    if (own) return norm(own);
    const svg = el.matches && el.matches('svg') ? el : el.querySelector && el.querySelector('svg');
    if (!svg) return '';
    const al = svg.getAttribute('aria-label');
    if (al) return norm(al);
    const t = svg.querySelector('title');
    return t ? norm(t.textContent) : '';
  }

  // Кнопка действия поста. match — список подписей или функция-проверка.
  function findActionButton(container, match) {
    const test = typeof match === 'function' ? match : (l) => match.includes(l);
    const nodes = container.querySelectorAll('[role="button"], button');
    for (const n of nodes) {
      if (n.closest('.tai-root')) continue;
      const l = labelOf(n);
      if (l && test(l)) return n;
    }
    // Запасной путь: иконка с подписью без обёртки-кнопки.
    for (const svg of container.querySelectorAll('svg')) {
      const l = labelOf(svg);
      if (l && test(l)) return svg.closest('[role="button"], button') || svg;
    }
    return null;
  }

  function actionCount(btn) {
    if (!btn) return 0;
    const t = (btn.innerText || btn.textContent || '').trim();
    return parseCount(t);
  }

  // Собственный текст поста: блоки dir="auto" вне ссылок и без вложенных dir="auto".
  function postText(container) {
    const parts = [];
    container.querySelectorAll('[dir="auto"]').forEach(el => {
      if (el.querySelector('[dir="auto"]')) return;
      if (el.closest('a') || el.closest('time') || el.querySelector('time')) return;
      if (el.closest('[role="button"]')) return;
      if (el.closest('.tai-root')) return;
      // Служебные строки (время, «Перевести», счётчики) убираем построчно.
      const t = (el.innerText || '').split('\n').map(x => x.trim()).filter(x => x &&
        !/^[\d\s.,]+(тыс\.?|k|млн)?$/i.test(x) &&
        !/^(переведено|перевести|translate|see translation|посмотреть перевод|см\. перевод|ещё|more)$/i.test(x) &&
        !/^\d+\s*(сек|мин|ч|д|дн|нед|s|m|h|d|w)\.?$/i.test(x)).join('\n');
      if (!t) return;
      parts.push(t);
    });
    // Убираем дубли (Threads иногда рендерит одно и то же дважды).
    return [...new Set(parts)].join('\n').trim();
  }

  function hasMedia(container) {
    if (container.querySelector('video')) return true;
    const imgs = container.querySelectorAll('img');
    for (const img of imgs) {
      const alt = norm(img.getAttribute('alt'));
      if (alt.includes('фото профиля') || alt.includes('profile picture') || alt.includes('аватар')) continue;
      if (img.closest(SEL.authorLink)) continue;
      const r = img.getBoundingClientRect();
      if (r.width >= 80 && r.height >= 80) return true;
    }
    return false;
  }

  function isLiked(btn) {
    if (!btn) return false;
    const svg = btn.matches('svg') ? btn : btn.querySelector('svg');
    if (isUnlikeLabel(labelOf(btn))) return true;
    const fill = svg && (svg.getAttribute('fill') || getComputedStyle(svg).fill || '');
    return /rgb\(255,\s*48,\s*64\)|#ff3040/i.test(fill);
  }

  function readPost(container) {
    // Ищем ссылку на пост, внутри которой есть время — это «шапка» именно этого поста.
    let link = null;
    for (const a of container.querySelectorAll(SEL.postLink)) {
      if (a.querySelector(SEL.time)) { link = a; break; }
    }
    if (!link) link = container.querySelector(SEL.postLink);
    if (!link) return null;
    const id = postIdFromHref(link.getAttribute('href'));
    if (!id) return null;
    const timeEl = link.querySelector(SEL.time) || container.querySelector(SEL.time);
    const dt = timeEl ? new Date(timeEl.getAttribute('datetime')) : null;
    const ageMin = dt && !isNaN(dt) ? Math.round((Date.now() - dt.getTime()) / 60000) : null;

    let author = '';
    for (const a of container.querySelectorAll(SEL.authorLink)) {
      const t = (a.innerText || '').trim();
      const m = (a.getAttribute('href') || '').match(/^\/@([^/?#]+)/);
      if (m && t) { author = m[1]; break; }
    }
    if (!author) {
      const m = (link.getAttribute('href') || '').match(/\/@([^/]+)\/post/);
      if (m) author = m[1];
    }

    const likeBtn = findActionButton(container, isLikeLabel);
    const replyBtn = findActionButton(container, LABELS.reply);
    const url = new URL(link.getAttribute('href'), location.origin).href;
    return {
      id, url, author,
      text: postText(container),
      ageMin,
      likes: actionCount(likeBtn),
      replies: actionCount(replyBtn),
      liked: isLiked(likeBtn),
      hasMedia: hasMedia(container)
    };
  }

  function allPosts() {
    return [...document.querySelectorAll(SEL.post)].filter(c => !c.parentElement.closest(SEL.post));
  }

  function passes(p, f, exclude) {
    if (!p || !p.text) return 'нет текста';
    if (exclude.has(p.id)) return 'уже комментировали';
    if (f.myUsername && norm(p.author) === norm(f.myUsername)) return 'свой пост';
    if (f.noMedia && p.hasMedia) return 'есть вложения';
    if (f.minLikes && p.likes < f.minLikes) return 'мало лайков';
    if (f.minReplies && p.replies < f.minReplies) return 'мало комментариев';
    if (f.maxAgeHours && p.ageMin != null && p.ageMin > f.maxAgeHours * 60) return 'старый пост';
    return '';
  }

  async function scan({ filters, need, maxScrolls, exclude }) {
    const excludeSet = new Set(exclude || []);
    const found = new Map();
    const counted = new Set();
    const stats = { seen: 0, rejected: {} };
    let stale = 0;
    for (let i = 0; i <= (maxScrolls || 12); i++) {
      const before = found.size;
      const seenIds = new Set();
      for (const c of allPosts()) {
        const p = readPost(c);
        if (!p || seenIds.has(p.id)) continue;
        seenIds.add(p.id);
        if (counted.has(p.id)) continue;
        counted.add(p.id);
        stats.seen++;
        const why = passes(p, filters || {}, excludeSet);
        if (why) { stats.rejected[why] = (stats.rejected[why] || 0) + 1; continue; }
        found.set(p.id, p);
      }
      if (found.size >= need) break;
      stale = found.size === before ? stale + 1 : 0;
      if (stale >= 4) break;
      window.scrollBy({ top: window.innerHeight * rnd(0.8, 1.4), behavior: 'smooth' });
      await sleep(rnd(1200, 2200));
    }
    return { posts: [...found.values()], stats };
  }

  function findContainerById(postId) {
    for (const c of allPosts()) {
      for (const a of c.querySelectorAll(SEL.postLink)) {
        if (postIdFromHref(a.getAttribute('href')) === postId && a.querySelector(SEL.time)) return c;
      }
    }
    for (const c of allPosts()) {
      if (c.querySelector('a[href*="/post/' + postId + '"]')) return c;
    }
    return null;
  }

  async function waitFor(fn, timeout = 8000, step = 250) {
    const end = Date.now() + timeout;
    while (Date.now() < end) {
      const v = fn();
      if (v) return v;
      await sleep(step);
    }
    return null;
  }

  async function like(postId) {
    const c = await waitFor(() => findContainerById(postId), 8000);
    if (!c) return { ok: false, error: 'Пост не найден на странице' };
    const btn = findActionButton(c, isLikeLabel);
    if (!btn) return { ok: false, error: 'Кнопка лайка не найдена' };
    if (isLiked(btn)) return { ok: true, already: true };
    btn.scrollIntoView({ block: 'center', behavior: 'smooth' });
    await sleep(rnd(500, 1100));
    btn.click();
    await sleep(800);
    return { ok: true };
  }

  function visibleTextbox(root) {
    const boxes = [...(root || document).querySelectorAll(SEL.textbox)].filter(isVisible);
    return boxes[boxes.length - 1] || null;
  }

  // Поле ответа прямо на странице поста («Ответьте автору…»).
  function inlineReplyBox() {
    const boxes = [...document.querySelectorAll(SEL.textbox)].filter(isVisible).filter(b => !b.closest(SEL.dialog));
    const byPh = boxes.find(b => /ответьте|reply to|ответить/i.test(b.getAttribute('aria-placeholder') || b.getAttribute('aria-label') || ''));
    return byPh || null;
  }

  const boxText = (box) => (box.innerText || '').replace(/\s+/g, ' ').trim();

  // Вставка текста в редактор Threads (Lexical). Если вкладка не в фокусе
  // (а при работе из боковой панели так и есть), execCommand не срабатывает —
  // тогда «вставляем из буфера» событием paste и ждём, пока редактор примет текст.
  async function insertText(box, text) {
    const probe = text.replace(/\s+/g, ' ').trim().slice(0, 12);
    box.focus();
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(box);
    range.collapse(false);
    sel.removeAllRanges();
    sel.addRange(range);
    try { document.execCommand('insertText', false, text); } catch (e) { /* ignore */ }
    if (await waitFor(() => boxText(box).includes(probe), 700, 100)) return true;
    if (boxText(box)) return false; // что-то вставилось, но не то — не дублируем
    const dt = new DataTransfer();
    dt.setData('text/plain', text);
    box.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
    return !!(await waitFor(() => boxText(box).includes(probe), 3000, 150));
  }

  // Кнопка отправки рядом с полем: поднимаемся от поля вверх, пока не встретим кнопки.
  // В Threads это иконка с подписью «Ответ» или кнопка «Опубликовать».
  function findPublishButton(box) {
    const br = box.getBoundingClientRect();
    let node = box;
    for (let depth = 0; depth < 10 && node; depth++) {
      node = node.parentElement;
      if (!node) break;
      const cands = [...node.querySelectorAll('[role="button"], button')]
        .filter(b => isVisible(b) && !b.contains(box) && !b.closest('.tai-root'));
      if (!cands.length) continue;
      for (const b of cands) {
        const r = b.getBoundingClientRect();
        if (Math.abs(r.top - br.top) > 220) continue; // не кнопки самого поста
        const l = norm(b.innerText) || labelOf(b);
        if (!LABELS.publish.includes(l)) continue;
        if (b.getAttribute('aria-disabled') === 'true' || b.disabled) continue;
        return b;
      }
    }
    return null;
  }

  // Пишет ответ к посту. Работает и на странице поста (встроенное поле),
  // и в ленте (кнопка «Ответ» → окно или переход на страницу поста).
  async function reply(postId, text, publish) {
    // Встроенное поле берём, только если открыта страница именно этого поста.
    let box = location.pathname.includes('/post/' + postId) ? inlineReplyBox() : null;
    if (!box) {
      const c = await waitFor(() => findContainerById(postId), 8000);
      if (!c) return { ok: false, error: 'Пост не найден на странице' };
      const btn = findActionButton(c, LABELS.reply);
      if (!btn) return { ok: false, error: 'Кнопка ответа не найдена' };
      btn.scrollIntoView({ block: 'center', behavior: 'smooth' });
      await sleep(rnd(500, 1000));
      btn.click();
      box = await waitFor(() => {
        const d = [...document.querySelectorAll(SEL.dialog)].filter(isVisible).pop();
        return (d && visibleTextbox(d)) || inlineReplyBox();
      }, 10000);
    }
    if (!box) return { ok: false, error: 'Поле ответа не открылось' };
    box.scrollIntoView({ block: 'center', behavior: 'smooth' });
    await sleep(rnd(400, 900));
    if (boxText(box)) return { ok: false, error: 'В поле ответа уже есть текст — не трогаю' };
    if (!(await insertText(box, text))) return { ok: false, error: 'Не удалось вставить текст' };
    if (!publish) return { ok: true, published: false };

    await sleep(rnd(800, 1600));
    const pub = await waitFor(() => findPublishButton(box), 6000);
    if (!pub) return { ok: false, error: 'Кнопка отправки не найдена (текст вставлен — можно нажать вручную)' };
    pub.click();
    // Ждём, пока поле очистится / окно закроется.
    const done = await waitFor(() => !document.contains(box) || !isVisible(box) || !boxText(box), 15000, 400);
    return done ? { ok: true, published: true } : { ok: false, error: 'Публикация не подтвердилась — проверь пост вручную' };
  }

  function diagnose() {
    const posts = allPosts();
    const sample = posts.slice(0, 3).map(readPost);
    return {
      url: location.href,
      containers: posts.length,
      parsed: posts.map(readPost).filter(Boolean).length,
      sample
    };
  }

  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (!msg || !msg.cmd) return false;
    (async () => {
      try {
        if (msg.cmd === 'ping') return sendResponse({ ok: true });
        if (msg.cmd === 'scan') return sendResponse({ ok: true, ...(await scan(msg)) });
        if (msg.cmd === 'read') {
          const c = await waitFor(() => findContainerById(msg.postId), 8000);
          return sendResponse(c ? { ok: true, post: readPost(c) } : { ok: false, error: 'Пост не найден' });
        }
        if (msg.cmd === 'like') return sendResponse(await like(msg.postId));
        if (msg.cmd === 'reply') return sendResponse(await reply(msg.postId, msg.text, msg.publish !== false));
        if (msg.cmd === 'diagnose') return sendResponse({ ok: true, ...diagnose() });
        sendResponse({ ok: false, error: 'unknown cmd' });
      } catch (e) {
        sendResponse({ ok: false, error: String(e && e.message || e) });
      }
    })();
    return true;
  });

  // ---------- Кнопка ✦ у каждого поста ----------

  let popup = null;
  function closePopup() { if (popup) { popup.remove(); popup = null; } }
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closePopup(); });

  async function getStore() {
    const s = await chrome.storage.local.get(['settings', 'styles', 'task']);
    const P = window.ThreadsPrompts;
    return {
      settings: Object.assign({}, P.DEFAULT_SETTINGS, s.settings || {}),
      styles: (s.styles && s.styles.length) ? s.styles : P.DEFAULT_STYLES,
      task: Object.assign({}, P.DEFAULT_TASK, s.task || {})
    };
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  async function openPopup(anchor, container) {
    closePopup();
    const post = readPost(container);
    popup = el('div', 'tai-root tai-popup');
    const head = el('div', 'tai-head');
    head.append(el('span', 'tai-logo', 'threads ai'));
    const x = el('button', 'tai-x', '×');
    x.onclick = (e) => { e.stopPropagation(); closePopup(); };
    head.append(x);
    popup.append(head);
    const body = el('div', 'tai-body');
    popup.append(body);

    const r = anchor.getBoundingClientRect();
    popup.style.top = Math.min(window.innerHeight - 380, r.bottom + 6) + 'px';
    popup.style.left = Math.max(8, Math.min(window.innerWidth - 360, r.right - 340)) + 'px';
    popup.addEventListener('click', e => e.stopPropagation());
    document.body.append(popup);

    if (!post || !post.text) {
      body.append(el('div', 'tai-note', 'Не удалось прочитать текст этого поста.'));
      return;
    }

    const store = await getStore();
    const styleSel = el('select', 'tai-select');
    store.styles.forEach(s => {
      const o = el('option', null, s.name); o.value = s.id;
      if (s.id === store.task.styleId) o.selected = true;
      styleSel.append(o);
    });
    const genBtn = el('button', 'tai-btn tai-primary', '💬 Сгенерировать комментарий');
    const likeBtn = el('button', 'tai-btn', post.liked ? '❤️ Уже лайкнут' : '🤍 Поставить лайк');
    body.append(styleSel, genBtn, likeBtn);

    likeBtn.onclick = async () => {
      const res = await like(post.id);
      likeBtn.textContent = res.ok ? '❤️ Лайк поставлен' : ('Ошибка: ' + res.error);
    };

    genBtn.onclick = async () => {
      genBtn.disabled = true;
      genBtn.textContent = '✨ Пишу варианты…';
      const P = window.ThreadsPrompts;
      const style = P.styleById(store.styles, styleSel.value);
      const { system, user } = P.buildCommentPrompt({ settings: store.settings, task: store.task, style, post, variants: 3 });
      const res = await chrome.runtime.sendMessage({ type: 'llm', system, user, maxTokens: 900 });
      genBtn.disabled = false;
      genBtn.textContent = '🔄 Ещё варианты';
      body.querySelectorAll('.tai-variant, .tai-note').forEach(n => n.remove());
      if (!res || !res.ok) {
        body.append(el('div', 'tai-note tai-err', (res && res.error) || 'Нет ответа от нейросети'));
        return;
      }
      const parsed = P.parseVariants(res.text);
      if (!parsed.variants.length) {
        body.append(el('div', 'tai-note', 'Нейросеть советует пропустить: ' + (parsed.skip || 'без причины')));
        return;
      }
      parsed.variants.forEach((v, i) => {
        const card = el('div', 'tai-variant');
        card.append(el('div', 'tai-vlabel', 'Вариант ' + (i + 1)));
        const ta = el('textarea', 'tai-ta'); ta.value = v; ta.rows = 3;
        const row = el('div', 'tai-row');
        const ins = el('button', 'tai-btn tai-small tai-primary', 'Вставить в ответ');
        const cp = el('button', 'tai-btn tai-small', 'Копировать');
        ins.onclick = async () => {
          ins.textContent = '…';
          closePopup();
          const r2 = await reply(post.id, ta.value, false);
          if (!r2.ok) alert('ThreadsAI: ' + r2.error);
        };
        cp.onclick = async () => { await navigator.clipboard.writeText(ta.value); cp.textContent = 'Скопировано'; };
        row.append(ins, cp);
        card.append(ta, row);
        body.append(card);
      });
    };
  }

  function addSparkles() {
    for (const c of allPosts()) {
      if (c.querySelector(':scope .tai-spark')) continue;
      const replyBtn = findActionButton(c, LABELS.reply);
      if (!replyBtn) continue;
      const row = replyBtn.parentElement && replyBtn.parentElement.parentElement;
      if (!row) continue;
      const b = el('button', 'tai-root tai-spark', '✦');
      b.title = 'ThreadsAI: сгенерировать комментарий';
      b.addEventListener('click', (e) => {
        e.preventDefault(); e.stopPropagation();
        openPopup(b, c);
      }, true);
      row.append(b);
    }
  }

  document.addEventListener('click', closePopup);
  let t = null;
  new MutationObserver(() => {
    clearTimeout(t);
    t = setTimeout(addSparkles, 600);
  }).observe(document.body, { childList: true, subtree: true });
  setTimeout(addSparkles, 1500);
})();
