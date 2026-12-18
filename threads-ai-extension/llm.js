// Вызов нейросети. Работает в service worker (background.js) — там нет CORS-ограничений
// для хостов из host_permissions. Ключ хранится только в chrome.storage.local этого браузера.

const PROVIDERS = {
  anthropic: {
    label: 'Claude (Anthropic)',
    defaultModel: 'claude-opus-5-5',
    models: [
      { id: 'claude-opus-5-5', note: 'самая умная, $4 / $20 за 1M' },
      { id: 'claude-sonnet-5-5', note: 'баланс, $2 / $10 за 1M' },
      { id: 'claude-haiku-5-5', note: 'самая дешёвая, $0.10 / $0.50 за 1M' }
    ],
    keyHint: 'sk-ant-…  (console.anthropic.com → API Keys)'
  },
  openrouter: {
    label: 'OpenRouter (любые модели: DeepSeek, GPT, Gemini, Claude…)',
    defaultModel: 'deepseek/deepseek-chat',
    models: [],
    keyHint: 'sk-or-…  (openrouter.ai → Keys)'
  },
  openai: {
    label: 'OpenAI (ChatGPT)',
    defaultModel: '',
    models: [],
    keyHint: 'sk-…  (platform.openai.com → API keys)'
  },
  deepseek: {
    label: 'DeepSeek напрямую',
    defaultModel: 'deepseek-chat',
    models: [{ id: 'deepseek-chat' }, { id: 'deepseek-reasoner' }],
    keyHint: 'sk-…  (platform.deepseek.com → API keys)'
  }
};

async function readError(res) {
  let body = '';
  try { body = await res.text(); } catch (e) { /* ignore */ }
  let msg = body;
  try {
    const j = JSON.parse(body);
    msg = (j.error && (j.error.message || j.error)) || j.message || body;
  } catch (e) { /* not json */ }
  if (typeof msg !== 'string') msg = JSON.stringify(msg);
  if (res.status === 401 || res.status === 403) return 'Неверный или неактивный API-ключ (' + res.status + '): ' + msg.slice(0, 200);
  if (res.status === 429) return 'Слишком много запросов или закончились деньги на балансе (429): ' + msg.slice(0, 200);
  return 'Ошибка API ' + res.status + ': ' + msg.slice(0, 300);
}

async function callAnthropic({ apiKey, model, system, user, maxTokens }) {
  const body = {
    model,
    max_tokens: Math.max(maxTokens || 1500, 1500),
    system,
    messages: [{ role: 'user', content: user }],
    // Короткие комментарии не требуют долгих размышлений.
    output_config: { effort: 'low' }
  };
  const headers = {
    'content-type': 'application/json',
    'x-api-key': apiKey,
    'anthropic-version': '2026-10-21',
    'anthropic-dangerous-direct-browser-access': 'true'
  };
  // Для Opus 5.5 / Sonnet 5.5: если модель откажет по фильтру безопасности,
  // сервер сам повторит запрос на подходящей модели.
  if (/^claude-(opus|sonnet)-5-5/.test(model)) {
    headers['anthropic-beta'] = 'server-side-fallback-2026-07-01';
    body.fallbacks = 'default';
  }
  const res = await fetch('https://api.anthropic.com/v1/messages', {
    method: 'POST', headers, body: JSON.stringify(body)
  });
  if (!res.ok) throw new Error(await readError(res));
  const data = await res.json();
  if (data.stop_reason === 'refusal') {
    throw new Error('Модель отказалась отвечать на этот пост (фильтр безопасности). Пропускаю.');
  }
  const text = (data.content || []).filter(b => b.type === 'text').map(b => b.text).join('\n').trim();
  if (!text) throw new Error('Модель вернула пустой ответ' + (data.stop_reason ? ' (' + data.stop_reason + ')' : ''));
  return text;
}

async function callOpenAICompatible({ url, apiKey, model, system, user, maxTokens, extraHeaders, useCompletionTokens }) {
  const body = {
    model,
    messages: [
      { role: 'system', content: system },
      { role: 'user', content: user }
    ]
  };
  if (useCompletionTokens) body.max_completion_tokens = Math.max(maxTokens || 1500, 2000);
  else body.max_tokens = maxTokens || 1500;
  const res = await fetch(url, {
    method: 'POST',
    headers: Object.assign({
      'content-type': 'application/json',
      'authorization': 'Bearer ' + apiKey
    }, extraHeaders || {}),
    body: JSON.stringify(body)
  });
  if (!res.ok) throw new Error(await readError(res));
  const data = await res.json();
  const choice = data.choices && data.choices[0];
  const text = choice && choice.message && (choice.message.content || '').trim();
  if (!text) throw new Error('Модель вернула пустой ответ');
  return text;
}

async function callLLM(settings, system, user, maxTokens) {
  const provider = settings.provider || 'anthropic';
  const apiKey = (settings.apiKey || '').trim();
  const model = (settings.model || '').trim() || PROVIDERS[provider].defaultModel;
  if (!apiKey) throw new Error('Не указан API-ключ. Открой вкладку «Настройки».');
  if (!model) throw new Error('Не выбрана модель. На вкладке «Настройки» нажми «Загрузить доступные модели» и выбери одну.');

  if (provider === 'anthropic') {
    return callAnthropic({ apiKey, model, system, user, maxTokens });
  }
  if (provider === 'openrouter') {
    return callOpenAICompatible({
      url: 'https://openrouter.ai/api/v1/chat/completions',
      apiKey, model, system, user, maxTokens,
      extraHeaders: { 'X-Title': 'ThreadsAI extension' }
    });
  }
  if (provider === 'openai') {
    return callOpenAICompatible({
      url: 'https://api.openai.com/v1/chat/completions',
      apiKey, model, system, user, maxTokens, useCompletionTokens: true
    });
  }
  if (provider === 'deepseek') {
    return callOpenAICompatible({
      url: 'https://api.deepseek.com/chat/completions',
      apiKey, model, system, user, maxTokens
    });
  }
  throw new Error('Неизвестный провайдер: ' + provider);
}

async function listOpenRouterModels() {
  const res = await fetch('https://openrouter.ai/api/v1/models');
  if (!res.ok) throw new Error(await readError(res));
  const data = await res.json();
  return (data.data || []).map(m => {
    const p = m.pricing || {};
    const inP = p.prompt ? (parseFloat(p.prompt) * 1e6) : null;
    const outP = p.completion ? (parseFloat(p.completion) * 1e6) : null;
    const price = (inP != null && outP != null) ? ('$' + +inP.toFixed(2) + ' / $' + +outP.toFixed(2) + ' за 1M') : '';
    return { id: m.id, note: (m.name || '') + (price ? ' — ' + price : '') };
  });
}

// Список моделей, реально доступных по ключу пользователя.
async function listModels(provider, apiKey) {
  if (provider === 'openrouter') return listOpenRouterModels();
  if (!apiKey) throw new Error('Сначала вставь API-ключ.');
  let url, headers;
  if (provider === 'openai') {
    url = 'https://api.openai.com/v1/models';
    headers = { authorization: 'Bearer ' + apiKey };
  } else if (provider === 'deepseek') {
    url = 'https://api.deepseek.com/models';
    headers = { authorization: 'Bearer ' + apiKey };
  } else if (provider === 'anthropic') {
    url = 'https://api.anthropic.com/v1/models?limit=100';
    headers = {
      'x-api-key': apiKey,
      'anthropic-version': '2026-10-21',
      'anthropic-dangerous-direct-browser-access': 'true'
    };
  } else {
    throw new Error('Неизвестный провайдер: ' + provider);
  }
  const res = await fetch(url, { headers });
  if (!res.ok) throw new Error(await readError(res));
  const data = await res.json();
  let models = (data.data || []).map(m => ({ id: m.id, created: m.created || Date.parse(m.created_at || '') / 1000 || 0, note: m.display_name || '' }));
  if (provider === 'openai') {
    // Оставляем только текстовые чат-модели.
    models = models.filter(m => /^(gpt|o\d|chatgpt)/i.test(m.id) &&
      !/(audio|realtime|tts|transcribe|image|search|embedding|instruct|codex|moderation|dall|whisper|preview)/i.test(m.id));
  }
  models.sort((a, b) => b.created - a.created);
  return models;
}

self.ThreadsLLM = { PROVIDERS, callLLM, listOpenRouterModels, listModels };
