const $ = id => document.getElementById(id);
const settings = document.querySelector('details');
let tab, configured = false, submitted = false;

function message(text, error = false) {
  $('status').textContent = text;
  $('status').classList.toggle('error', error);
}

function update() {
  $('clear').hidden = !configured;
  $('token').placeholder = configured ? '已配置，输入新令牌可替换' : '在此粘贴令牌';
  settings.open = false;
  $('save').disabled = submitted || !tab?.url;
}

async function initialize() {
  [tab] = await chrome.tabs.query({ currentWindow: true, active: true });
  if (tab?.id != null) {
    const badge = await chrome.action.getBadgeText({ tabId: tab.id });
    if (badge) {
      message(await chrome.action.getTitle({ tabId: tab.id }), badge === '!');
      await chrome.action.setBadgeText({ tabId: tab.id, text: '' });
      await chrome.action.setTitle({ tabId: tab.id, title: '收藏到 My Portal' });
    }
  }
  if (!/^https?:\/\//i.test(tab?.url)) {
    tab = null;
    $('capture').hidden = true;
    message('请在 HTTP 或 HTTPS 网页上使用收藏功能。', true);
  } else {
    $('title').textContent = tab.title || new URL(tab.url).hostname;
    $('url').textContent = $('url').title = tab.url;
  }
  configured = Boolean((await chrome.storage.local.get('token')).token);
  update();
}

$('settings').onsubmit = async event => {
  event.preventDefault();
  const token = $('token').value.trim();
  if (!/^[!-~]+$/.test(token)) return message('请检查令牌，不能含空格或汉字。', true);
  await chrome.storage.local.set({ token });
  $('token').value = '';
  configured = true;
  update();
  message('令牌已保存。');
};

$('clear').onclick = async () => {
  await chrome.storage.local.remove('token');
  $('token').value = '';
  configured = false;
  update();
  message('已从此浏览器移除令牌。');
};

$('capture').onsubmit = async event => {
  event.preventDefault();
  if ($('save').disabled) return;
  $('save').disabled = true;
  message('正在收藏…');
  try {
    const result = await chrome.runtime.sendMessage({
      kind: 'save', url: tab.url, title: tab.title, note: $('note').value,
    });
    submitted = result.ok;
    message(result.message, !result.ok);
    if (submitted) $('capture').hidden = true;
    if (!result.ok && result.message.includes('令牌')) settings.open = true;
  } catch {
    message('未收到扩展响应，请重新打开收藏面板。', true);
  } finally {
    $('save').disabled = submitted || !tab?.url;
  }
};

initialize().catch(() => message('无法读取当前页或扩展设置，请重新打开收藏面板。', true));
