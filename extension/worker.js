const endpoint = 'https://portal.example.invalid/portal-api/v1/bookmarks';
const patterns = ['https://*/*', 'http://*/*'];

// A logout in a different portal tab must also invalidate this profile's snapshot.
chrome.tabs.onUpdated.addListener(async (id, change, tab) => {
  const raw = change.url || (change.status === 'loading' && tab.url);
  if (!raw || !raw.startsWith('https://portal.example.invalid/')) return;
  if (/^\/(?:auth|logout)(?:\/|$)/.test(new URL(raw).pathname)) {
    await navigator.locks.request('writeSnapshot', async () => {
      await chrome.storage.local.set({invalidateStart: Date.now()});
      await chrome.storage.local.remove('ownerStartV2');
    });
  }
});

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
  await chrome.contextMenus.removeAll();
  chrome.contextMenus.create({
    id: 'page', title: '收藏此页到 My Portal', contexts: ['page'], documentUrlPatterns: patterns,
  });
  chrome.contextMenus.create({
    id: 'link', title: '收藏链接到 My Portal', contexts: ['link'], targetUrlPatterns: patterns,
  });
});

async function save({ url, title, note }) {
  const { token } = await chrome.storage.local.get('token');
  if (!url || !URL.canParse(url) || !/^https?:\/\//i.test(url))
    throw new Error('只能收藏 HTTP 或 HTTPS 网页。');
  if (new URL(url).username || new URL(url).password) throw new Error('不能收藏带账号或密码的网址。');
  if (url.length > 4096) throw new Error('网址长度超过 4096 个字符。');
  const payload = { url };
  if (title?.trim()) payload.title = Array.from(title.trim()).slice(0, 200).join('');
  if (note?.trim()) payload.note = note.trim();
  let response;
  try {
    response = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(token ? {Authorization: 'Bearer ' + token} : {'X-Portal': '1'}) },
      body: JSON.stringify(payload),
      credentials: token ? 'omit' : 'include',
      referrerPolicy: 'no-referrer',
      redirect: 'manual',
      signal: AbortSignal.timeout(15000),
    });
  } catch {
    throw new Error('未收到门户响应，请检查连接后重试。');
  }
  if ([401, 403].includes(response.status) || response.type === 'opaqueredirect')
    throw new Error(token ? '收藏令牌无效，请重新设置。' : '请先在新标签页登录门户的所有者账号。');
  const result = await response.json().catch(() => null);
  if (!response.ok || !result?.bookmark) throw new Error(result?.error || '未确认收藏成功，请检查门户。');
  await chrome.storage.local.set({newBookmark:Date.now()});
  return result.duplicate ? '这个网址已经收藏，原记录已保留。' : '已收藏到待整理。';
}

// Keep the request in the worker so closing the popup does not cancel a save.
function attempt(fields) {
  return save(fields).then(message => ({ ok: true, message }))
    .catch(error => ({ ok: false, message: error.message }));
}

chrome.runtime.onMessage.addListener((request, sender, respond) => {
  if (sender.url !== chrome.runtime.getURL('popup.html') || request.kind !== 'save') return;
  attempt(request).then(respond);
  return true;
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (tab?.id == null) return;
  const tabId = tab.id;
  const fields = info.menuItemId === 'link' ? { url: info.linkUrl } : { url: info.pageUrl, title: tab.title };
  const result = await attempt(fields);
  // Per-tab feedback disappears on navigation. Closing a tab may race the badge update.
  await Promise.all([
    chrome.action.setBadgeBackgroundColor({ color: result.ok ? '#006952' : '#B32D24', tabId }),
    chrome.action.setBadgeText({ text: result.ok ? '✓' : '!', tabId }),
    chrome.action.setTitle({ title: result.message, tabId }),
  ]).catch(() => {});
});
