importScripts('llm.js', 'prompts.js');

// Клик по иконке расширения открывает боковую панель.
chrome.runtime.onInstalled.addListener(() => {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
});
chrome.runtime.onStartup.addListener(() => {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
});

async function getSettings() {
  const { settings } = await chrome.storage.local.get('settings');
  return Object.assign({}, self.ThreadsPrompts.DEFAULT_SETTINGS, settings || {});
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.type) return false;

  if (msg.type === 'llm') {
    (async () => {
      try {
        const settings = msg.settings || await getSettings();
        const text = await self.ThreadsLLM.callLLM(settings, msg.system, msg.user, msg.maxTokens);
        sendResponse({ ok: true, text });
      } catch (e) {
        sendResponse({ ok: false, error: String(e && e.message || e) });
      }
    })();
    return true;
  }

  if (msg.type === 'openrouter-models') {
    (async () => {
      try {
        sendResponse({ ok: true, models: await self.ThreadsLLM.listOpenRouterModels() });
      } catch (e) {
        sendResponse({ ok: false, error: String(e && e.message || e) });
      }
    })();
    return true;
  }

  if (msg.type === 'open-panel' && sender.tab) {
    chrome.sidePanel.open({ tabId: sender.tab.id }).catch(() => {});
    return false;
  }

  return false;
});
