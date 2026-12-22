'use strict';
const $ = id => document.getElementById(id);
const managing = location.pathname.startsWith('/people/');
let users = [], tools = [], selected;

function element(tag, text, css) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (css) node.className = css;
  return node;
}

async function api(path, body, method = body ? 'POST' : 'GET') {
  let response;
  try {
    response = await fetch('/access-api/v1/' + path, {
      method, credentials: 'same-origin', cache: 'no-store', redirect: 'manual',
      headers: body ? { 'Content-Type': 'application/json', 'X-Portal': '1' } : {},
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(20000),
    });
  } catch {
    throw new Error('未收到门户响应，请重新加载并确认结果。');
  }
  if (response.type === 'opaqueredirect' || response.status === 401)
    throw new Error('登录已过期，请重新加载页面登录。');
  const result = await response.json().catch(() => null);
  if (!response.ok) throw new Error(result?.error || '请求失败，请重试。');
  return result;
}

function localPath(path) {
  if (typeof path !== 'string' || !path.startsWith('/')) return null;
  try {
    const url = new URL(path, location.origin);
    if (url.origin === location.origin && !url.username && !url.password) return url.href;
  } catch {}
  return null;
}

function toolCard(tool) {
  const path = localPath(tool.path);
  const card = element(path ? 'a' : 'div', null, 'tool');
  if (path) card.href = path;
  const initial = Array.from(tool.name)[0];
  const icon = element('span', initial, 'symbol');
  icon.setAttribute('aria-hidden', 'true');
  const src = localPath(tool.icon);
  if (src) {
    const image = element('img');
    image.alt = '';
    image.onerror = () => { icon.textContent = initial; };
    image.src = src;
    icon.replaceChildren(image);
  }
  const copy = element('div');
  copy.append(element('h2', tool.name));
  if (tool.description) copy.append(element('p', tool.description));
  card.append(icon, copy);
  if (path) {
    const arrow = element('span', '→', 'arrow');
    arrow.setAttribute('aria-hidden', 'true');
    card.append(arrow);
  }
  return card;
}

function action(text, user, handler) {
  const button = element('button', text);
  button.setAttribute('aria-label', text + '，' + user.username);
  button.onclick = () => handler(user);
  return button;
}

function userRow(user) {
  const row = element('article', null, 'row');
  const name = element('div');
  name.append(element('h2', user.display_name), element('p', user.username));
  const granted = user.tools.map(id => tools.find(t => t.id === id)?.name || id);
  const rights = element('span', granted.length ? granted.join('、') : '未授权工具', 'rights');
  const status = user.enabled ? element('span', '已启用', 'active') : element('span', '已停用', 'inactive');
  const buttons = element('div', null, 'actions');
  buttons.append(action('管理权限', user, edit), action('重置密码', user, reset));
  row.append(name, rights, status, buttons);
  return row;
}

function renderUsers() {
  const q = $('query').value.trim().toLowerCase();
  const shown = users.filter(u => [u.username, u.display_name].some(s => s.toLowerCase().includes(q)));
  $('controls').hidden = !users.length;
  $('count').textContent = '共 ' + shown.length + ' 个好友账号';
  $('content').className = shown.length ? 'users' : '';
  $('content').replaceChildren(...shown.map(userRow));
  if (!shown.length) {
    const message = q ? '没有找到匹配的账号。' : '还没有好友账号。点击“新建账号”添加第一位好友。';
    $('content').append(element('div', message, 'empty'));
  }
}

function showError(error) {
  $('status').textContent = '';
  $('error').querySelector('span').textContent = error.message;
  $('error').hidden = false;
  $('add').hidden = $('controls').hidden = true;
  $('content').replaceChildren();
}

async function loadUsers() {
  $('add').disabled = true;
  $('content').inert = true;
  try {
    const data = await api('users');
    users = data.users;
    tools = data.tools;
    renderUsers();
    $('add').hidden = false;
  } catch (error) {
    showError(error);
  } finally {
    $('add').disabled = $('content').inert = false;
  }
}

async function initialize() {
  $('heading').textContent = managing ? '好友账号' : '我的工具';
  document.title = $('heading').textContent + ' · My Portal';
  const me = await api('me');
  $('status').textContent = '';
  if (me.owner) {
    $('home').hidden = $('switch').hidden = false;
    $('brand').href = '/';
    if (!managing) {
      $('switch').textContent = '好友账号';
      $('switch').href = '/people/';
    }
  }
  if (managing) {
    if (!me.owner) return location.replace('/shared/');
    $('intro').textContent = '分别授权每位好友可以打开的工具。私人导航和书签仅自己可见。';
    await loadUsers();
  } else {
    $('intro').textContent = '当前账号　' + me.username;
    if (new URLSearchParams(location.search).get('denied') === '1') {
      $('status').textContent = '此工具尚未授权，请联系管理员。';
      $('status').className = 'inactive';
    }
    $('content').className = 'tools';
    $('content').replaceChildren(...me.tools.map(toolCard));
    if (!me.tools.length) {
      $('content').className = '';
      $('content').append(element('div', '还没有可用工具。请联系门户管理员为你开通。', 'empty'));
    }
  }
}

function edit(user) {
  selected = user;
  const creating = !user;
  const dialog = $('editor');
  dialog.querySelector('form').reset();
  dialog.querySelector('[role=alert]').textContent = '';
  $('editor-title').textContent = creating ? '新建账号' : '管理权限';
  $('identity').hidden = $('username').disabled = $('display-name').disabled = !creating;
  $('account').hidden = creating;
  $('person').textContent = user ? user.display_name + '（' + user.username + '）' : '';
  $('enabled').checked = !!user?.enabled;
  $('save').textContent = creating ? '创建账号' : '保存权限';
  $('choices').replaceChildren(...tools.map(tool => {
    const label = element('label');
    const box = element('input');
    box.type = 'checkbox';
    box.value = tool.id;
    box.checked = !!user?.tools.includes(tool.id);
    label.append(box, element('span', tool.name));
    return label;
  }));
  if (!tools.length) $('choices').append(element('p', '暂时没有可授权的工具。'));
  dialog.showModal();
  $(creating ? 'username' : 'enabled').focus();
  dialog.scrollTop = 0;
}

function reset(user) {
  selected = user;
  $('reset-message').textContent = '确认重置 ' + user.display_name + '（' + user.username + '）的登录密码吗？原密码将失效。';
  $('reset').querySelector('[role=alert]').textContent = '';
  $('reset').showModal();
}

function credentials(result, title) {
  $('credentials-title').textContent = title;
  $('details').value = [location.origin + '/shared/', '用户名　' + result.username, '密码　' + result.password].join('\n');
  $('copy-state').textContent = '';
  $('credentials').showModal();
}

async function submit(dialog) {
  if (dialog.hasAttribute('aria-busy')) return;
  const alert = dialog.querySelector('[role=alert]');
  alert.textContent = '';
  const resetting = dialog.id === 'reset';
  const creating = !selected;
  const path = selected ? 'users/' + encodeURIComponent(selected.username) : 'users';
  const grants = [...$('choices').querySelectorAll('input:checked')].map(box => box.value);
  const controls = dialog.querySelectorAll('button, input:enabled');
  try {
    dialog.setAttribute('aria-busy', 'true');
    controls.forEach(c => { c.disabled = true; });
    let result;
    if (resetting) {
      result = await api(path + '/reset', {});
    } else if (creating) {
      const displayName = $('display-name').value.trim();
      if (!displayName) throw new Error('请输入显示名。');
      result = await api(path, { username: $('username').value, display_name: displayName, tools: grants });
    } else {
      await api(path, { enabled: $('enabled').checked, tools: grants }, 'PATCH');
    }
    if ((resetting || creating) && !result?.password)
      throw new Error('没有收到密码，请重新加载并确认账号状态。');
    dialog.close();
    $('status').textContent = '';
    if (resetting || creating) {
      credentials(result, resetting ? '密码已重置' : '账号已创建');
    } else {
      $('status').textContent = '已保存 ' + selected.username + ' 的账号状态和工具权限。';
    }
    $('query').value = '';
    loadUsers();
  } catch (error) {
    alert.textContent = error.message;
    alert.scrollIntoView({ block: 'nearest' });
  } finally {
    dialog.removeAttribute('aria-busy');
    controls.forEach(c => { c.disabled = false; });
  }
}

$('query').oninput = renderUsers;
$('add').onclick = () => edit(null);
for (const id of ['editor', 'reset']) {
  const dialog = $(id);
  dialog.querySelector('[data-cancel]').onclick = () => dialog.close();
  dialog.oncancel = event => { if (dialog.hasAttribute('aria-busy')) event.preventDefault(); };
  dialog.querySelector('form').onsubmit = event => { event.preventDefault(); submit(dialog); };
}
$('copy').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('details').value);
    $('copy-state').textContent = '已复制到剪贴板。请只发给对应好友。';
  } catch {
    $('details').select();
    $('copy-state').textContent = '已选中登录资料，请手动复制。';
  }
};
$('saved').onclick = () => $('credentials').close();
$('credentials').onclose = () => { $('details').value = ''; };
window.addEventListener('pagehide', () => { $('details').value = ''; });
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
initialize().catch(showError);
