// Общие промты и настройки по умолчанию. Подключается и в боковую панель, и в страницу Threads.

(function () {
  const DEFAULT_STYLES = [
    {
      id: 'expert',
      name: 'Эксперт по делу',
      text: 'Пиши как практик, который разбирается в теме. Добавь ценность: конкретное наблюдение из опыта, уточняющий вопрос или дополнение к мысли автора. Без воды и без комплиментов вроде «отличный пост».'
    },
    {
      id: 'warm',
      name: 'Тёплый и свой',
      text: 'Пиши тепло и по-человечески, как подруга или хороший знакомый автора. Поддержи, поделись коротким личным откликом, можно один уместный эмодзи. Без пафоса и без лести.'
    },
    {
      id: 'provocateur',
      name: 'Живой провокатор',
      text: 'Пиши живо и смело: мягко не соглашайся с одной мыслью автора или предложи неожиданный угол, чтобы начался диалог. Без грубости и оскорблений, без токсичности.'
    },
    {
      id: 'humor',
      name: 'Коротко и с юмором',
      text: 'Одна короткая остроумная фраза по теме поста, разговорный язык, можно иронию. Не высмеивай автора.'
    },
    {
      id: 'question',
      name: 'Вопрос автору',
      text: 'Задай автору один конкретный, неочевидный вопрос по сути поста, на который хочется ответить. Можно коротко объяснить, почему спрашиваешь.'
    }
  ];

  const DEFAULT_SETTINGS = {
    provider: 'anthropic',
    apiKey: '',
    model: '',
    about: '',            // «Бренд / о себе» — кто комментирует
    myUsername: '',       // свой ник, чтобы не комментировать свои посты
    language: 'русский',
    maxChars: 220,
    dailyLimit: 40,       // комментариев в сутки
    dailyLikeLimit: 100   // лайков в сутки
  };

  const DEFAULT_TASK = {
    instruction: 'Комментируй по делу, живым языком, как реальный человек. Не продавай и не давай ссылок.',
    styleId: 'expert',
    count: 5,
    minLikes: 3,
    minReplies: 0,
    maxAgeHours: 5,
    noMedia: false,
    topicFilter: '',
    source: 'feed',       // feed — листать ленту и выбирать интересные; filters — по фильтрам
    everyN: 3,            // в режиме ленты: примерно 1 комментарий на N постов
    styleMenId: '',       // стиль для постов мужчин ('' — тот же, что основной)
    authorGender: '',     // '' — любые авторы, 'men' — только мужчины, 'women' — только женщины
    doLike: true,
    doComment: true,
    mode: 'review',       // review — проверяю сама; auto — публикует сам
    pauseMin: 60,
    pauseMax: 150
  };

  function styleById(styles, id) {
    return (styles || []).find(s => s.id === id) || DEFAULT_STYLES[0];
  }

  function buildCommentPrompt({ settings, task, style, post, variants }) {
    const n = variants || 1;
    const system = [
      'Ты пишешь комментарии к чужим постам в соцсети Threads от лица живого человека.',
      settings.about ? ('Кто ты (говори от этого лица, но не упоминай это прямо, не рекламируй себя): ' + settings.about) : '',
      'Стиль: ' + (style ? style.text : ''),
      task.instruction ? ('Задание пользователя: ' + task.instruction) : '',
      'Правила:',
      '- Язык комментария: ' + (settings.language || 'русский') + ' (если пост на другом языке — пиши на языке поста).',
      '- Длина: не больше ' + (settings.maxChars || 220) + ' символов. Обычно 1–2 предложения.',
      '- Отвечай именно на содержание этого поста, чтобы было видно, что ты его прочитал.',
      '- Никаких хэштегов, ссылок, призывов подписаться и рекламы.',
      '- Не начинай с «Отличный пост», «Согласна», «Полностью поддерживаю» и похожих шаблонов.',
      '- Пиши как человек: без канцелярита, без списков, без кавычек вокруг всего ответа.',
      n > 1 ? ('- Дай ' + n + ' заметно разных варианта.') : '',
      'Ответ — строго JSON без пояснений: {"variants": ["текст комментария"' + (n > 1 ? ', …' : '') + ']}.',
      'Если пост не подходит для комментария (оскорбления, трагедия, непонятно о чём) — верни {"variants": [], "skip": "причина"}.'
    ].filter(Boolean).join('\n');

    const user = [
      'Автор: @' + (post.author || 'unknown'),
      'Пост:',
      '"""',
      (post.text || '').slice(0, 3000),
      '"""',
      post.hasMedia ? '(К посту приложены фото или видео — ты их не видишь, не описывай их.)' : ''
    ].filter(Boolean).join('\n');

    return { system, user };
  }

  function extractJson(text) {
    if (!text) return null;
    const cleaned = text.replace(/```json|```/g, '');
    const start = cleaned.indexOf('{');
    const end = cleaned.lastIndexOf('}');
    if (start === -1 || end <= start) return null;
    try { return JSON.parse(cleaned.slice(start, end + 1)); } catch (e) { return null; }
  }

  function parseVariants(text) {
    const j = extractJson(text);
    if (j && Array.isArray(j.variants)) {
      return {
        variants: j.variants.map(v => String(v).trim().replace(/^["«]|["»]$/g, '')).filter(Boolean),
        skip: j.skip || ''
      };
    }
    // Модель ответила не JSON — берём текст как есть.
    const plain = (text || '').trim();
    return { variants: plain ? [plain] : [], skip: '' };
  }

  const GENDER_RULE = {
    men: 'Автор поста — мужчина. Определи по нику (мужское имя), по тексту (о себе в мужском роде, «my wife», «as a dad», «I\'m a guy», «husband here») и по смыслу. Если пол автора неясен или это бренд/страница — НЕ оставляй пост.',
    women: 'Автор поста — женщина. Определи по нику (женское имя), по тексту (о себе в женском роде, «my husband», «as a mom», «I\'m a woman») и по смыслу. Если пол автора неясен или это бренд/страница — НЕ оставляй пост.'
  };

  function buildFilterPrompt(topic, posts, gender) {
    const system = 'Ты отбираешь посты из ленты Threads. Оставь только те, что подходят под ВСЕ условия пользователя. ' +
      'Ответ — строго JSON без пояснений: {"keep": [номера подходящих постов]}.';
    const list = posts.map((p, i) => '#' + i + ' @' + p.author + ': ' + (p.text || '').replace(/\s+/g, ' ').slice(0, 400)).join('\n');
    const conds = [];
    if (topic) conds.push('Тема: ' + topic);
    if (gender && GENDER_RULE[gender]) conds.push(GENDER_RULE[gender]);
    const user = 'Условия, какие посты нужны:\n- ' + conds.join('\n- ') + '\n\nПосты:\n' + list;
    return { system, user };
  }

  function buildPickPrompt(posts, settings, hint) {
    const system = [
      'Ты помогаешь выбрать в ленте Threads посты, под которыми стоит оставить комментарий от лица этого человека:',
      settings.about || '(описание не задано)',
      hint ? ('Пожелание пользователя, какие посты интереснее: ' + hint) : '',
      'Для каждого поста определи:',
      '- g: пол автора — "m" мужчина, "f" женщина, "u" непонятно/бренд (по нику, имени и тексту: «my wife», «my husband», «as a mom», «I\'m a guy» и т.п.);',
      '- s: от 0 до 10 — насколько живо и уместно его прокомментировать. Высоко: личные истории, вопросы к аудитории, мнения, юмор, отношения, возраст, свобода, жизнь, увлечения, близкие этому человеку темы, посты, где у комментария будет внимание. Низко (0–3): реклама и продажи, политика, новости, смерть и трагедии, болезни, посты без смысла, ссылки, посты на языке, на котором этот человек не пишет (' + (settings.language || 'русский') + ').',
      'Ответ — строго JSON без пояснений: {"posts": [{"i": номер, "g": "m|f|u", "s": число}]}.'
    ].filter(Boolean).join('\n');
    const user = posts.map((p, i) => '#' + i + ' @' + p.author + ' (❤️' + p.likes + ' 💬' + p.replies + '): ' + (p.text || '').replace(/\s+/g, ' ').slice(0, 400)).join('\n');
    return { system, user };
  }

  function parsePick(text, total) {
    const j = extractJson(text);
    if (!j || !Array.isArray(j.posts)) return null;
    const out = [];
    j.posts.forEach(x => {
      const i = Number(x.i);
      if (!Number.isInteger(i) || i < 0 || i >= total) return;
      out[i] = { g: ['m', 'f'].includes(x.g) ? x.g : 'u', s: Number(x.s) || 0 };
    });
    return out;
  }

  function parseKeep(text, total) {
    const j = extractJson(text);
    if (!j || !Array.isArray(j.keep)) return null;
    return j.keep.map(Number).filter(n => Number.isInteger(n) && n >= 0 && n < total);
  }

  function buildParseTaskPrompt(freeText, styles) {
    const system = [
      'Пользователь описывает своими словами, какие посты в Threads комментировать и как. Преврати это в настройки.',
      'Ответ — строго JSON без пояснений с полями (пропусти поле, если пользователь о нём не говорил):',
      '{"count": число веток, "minLikes": минимум лайков, "minReplies": минимум комментариев, "maxAgeHours": не старше скольки часов,',
      ' "noMedia": true если нужны посты без фото/видео, "topicFilter": "описание темы постов для отбора, пусто если тема любая",',
      ' "instruction": "как именно писать комментарии — подробная инструкция для нейросети на основе слов пользователя",',
      ' "styleId": один из [' + styles.map(s => '"' + s.id + '" (' + s.name + ')').join(', ') + '],',
      ' "authorGender": "men" если комментировать только мужчин, "women" если только женщин, "" если любых,',
      ' "doLike": ставить ли лайки}'
    ].join('\n');
    return { system, user: freeText };
  }

  const api = {
    DEFAULT_STYLES, DEFAULT_SETTINGS, DEFAULT_TASK,
    styleById, buildCommentPrompt, parseVariants,
    buildFilterPrompt, parseKeep, buildPickPrompt, parsePick, buildParseTaskPrompt, extractJson
  };
  (typeof self !== 'undefined' ? self : window).ThreadsPrompts = api;
})();
