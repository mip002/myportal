(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const $$ = selector => [...document.querySelectorAll(selector)];
  const portal = window.portal;
  const isExtension = location.protocol === 'chrome-extension:';
  const small = matchMedia('(max-width: 660px)');
  const engines = {
    google: ['Google', 'https://www.google.com/search?q='],
    bing: ['Bing', 'https://www.bing.com/search?q='],
    baidu: ['百度', 'https://www.baidu.com/s?wd='],
  };
  const defaults = { engine: 'google', pins: [], theme: 'blush', blur: 0, shade: 18 };
  let state = {}, settings = defaults, bookmarks = [], visible = [], groups = [];
  let group = 'home', online = false, saving = false, dragging, clicked, menuButton;
  let toastTimer, selectedIndex = -1, draft, previewURL, reader;

  function node(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
  }

  function glyph(id) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    const use = document.createElementNS(ns, 'use');
    use.setAttribute('href', '#i-' + id);
    svg.setAttribute('aria-hidden', 'true');
    svg.append(use);
    return svg;
  }

  function icon(bookmark) {
    const image = node('img');
    image.alt = '';
    image.draggable = false;
    image.onerror = () => image.remove();
    image.src = bookmark.icon;
    return image;
  }

  function tell(message) {
    if (library?.active()) return library.notice(message);
    if ($('settings').open) {
      $('settings-error').textContent = message;
      return;
    }
    clearTimeout(toastTimer);
    $('toast').textContent = message;
    $('toast').hidden = false;
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3600);
  }

  function drawer(open) {
    document.body.classList.toggle('drawer', open);
    $('toggle').setAttribute('aria-expanded', String(open));
    $('scrim').hidden = !open;
    document.querySelector('main').inert = open;
    document.querySelector('.phone').inert = open;
    if (open) $('avatar').focus();
    else if (small.matches && $('rail').contains(document.activeElement)) $('toggle').focus();
    hideMenus();
  }

  function hideMenus() {
    $$('.popup').forEach(e => { e.hidden = true; });
    $('engine').setAttribute('aria-expanded', 'false');
    $('avatar').setAttribute('aria-expanded', 'false');
    $('query').setAttribute('aria-expanded', 'false');
    $('query').removeAttribute('aria-activedescendant');
    selectedIndex = -1;
  }

  function toggleMenu(target, trigger) {
    const show = $(target).hidden;
    hideMenus();
    if (!show) return;
    menuButton = trigger;
    $(target).hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    $(target).querySelector('button:not(:disabled)')?.focus();
  }

  $('toggle').onclick = () => drawer(true);
  $('scrim').onclick = () => drawer(false);
  small.addEventListener('change', () => drawer(false));
  $('avatar').onclick = () => toggleMenu('profile', $('avatar'));
  $('engine').onclick = () => toggleMenu('engines', $('engine'));
  document.addEventListener('pointerdown', e => {
    if (!e.target.closest('.popup, #avatar, #finder, .more')) hideMenus();
  });
  document.addEventListener('focusin', e => {
    if (!e.target.closest('.popup, #avatar, #finder, .more')) hideMenus();
  });
  document.addEventListener('keydown', e => {
    if (document.querySelector('dialog[open]')) return;
    if (e.key === 'Escape') {
      if (!$('suggest').hidden) return hideMenus();
      if (document.querySelector('.popup:not([hidden])')) {
        hideMenus();
        menuButton?.focus();
      } else if (document.body.classList.contains('drawer')) drawer(false);
      else if (e.target === $('query')) $('query').blur();
    } else if (e.key === '/' && e.target !== $('query') && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      $('query').focus();
    } else if (e.target.closest('.popup button') && ['ArrowUp', 'ArrowDown'].includes(e.key)) {
      const items = [...e.target.closest('.popup').querySelectorAll('button:not(:disabled):not([hidden])')];
      const next = items.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1);
      e.preventDefault();
      items[(next + items.length) % items.length]?.focus();
    }
  });

  // Query text stays local until a user explicitly submits a search.
  function address(text) {
    if (/\s/.test(text)) return null;
    const explicit = /^https?:\/\//i.test(text);
    try {
      const url = new URL(explicit ? text : 'https://' + text);
      if (url.username || url.password || !url.hostname) return null;
      const host = url.hostname;
      if (!explicit && host !== 'localhost' && !host.includes('.') && !host.startsWith('[')) return null;
      return url.href;
    } catch { return null; }
  }

  function suggest() {
    hideMenus();
    const q = $('query').value.trim().toLowerCase();
    if (!q) return;
    const matches = bookmarks.filter(b => [b.title, b.url, b.description].some(x => x?.toLowerCase().includes(q)));
    const options = matches.slice(0, 6).map((b, index) => {
      const item = node('a');
      item.id = 'option-' + index;
      item.href = b.url;
      item.rel = 'noreferrer';
      item.setAttribute('role', 'option');
      item.setAttribute('aria-selected', 'false');
      if (b.icon) item.append(icon(b));
      item.append(node('span', '', b.title), node('small', '', new URL(b.url).hostname));
      return item;
    });
    $('suggest').replaceChildren(...options);
    $('suggest').hidden = !options.length;
    $('query').setAttribute('aria-expanded', String(!!options.length));
  }

  $('query').onfocus = $('query').oninput = suggest;
  $('query').onkeydown = event => {
    if (event.isComposing || $('suggest').hidden || !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    event.preventDefault();
    const options = [...$('suggest').children];
    const step = event.key === 'ArrowDown' ? 1 : -1;
    if (selectedIndex < 0 && step < 0) selectedIndex = 0;
    selectedIndex = (selectedIndex + step + options.length) % options.length;
    options.forEach((el, i) => el.setAttribute('aria-selected', String(i === selectedIndex)));
    $('query').setAttribute('aria-activedescendant', options[selectedIndex].id);
    options[selectedIndex].scrollIntoView({ block: 'nearest' });
  };
  $('search').onsubmit = e => {
    e.preventDefault();
    const q = $('query').value.trim();
    if (!q) return $('query').focus();
    const selected = $('suggest').children[selectedIndex];
    const destination = selected?.href || address(q) || engines[settings.engine][1] + encodeURIComponent(q);
    location.assign(destination);
  };
  $$('[data-engine]').forEach(btn => {
    btn.onclick = () => {
      hideMenus();
      if (btn.dataset.engine !== settings.engine) save({ engine: btn.dataset.engine });
      $('query').focus();
    };
  });

  const groupIcons = new Map(Object.entries({
    '待整理':'tray', '我的工具':'tools', '阅读':'class', '开发':'code', '办公':'bolt',
    '音乐':'video', '文档':'folder', '设计':'ai', '云服务':'cloud',
  }));
  function renderRail() {
    // Earlier offline snapshots kept the inbox and personal tools in the rail.
    const categories = state.categories || [];
    const profile = state.profile_categories ?? categories.filter(c => c.id === 1 || c.id === 2);
    const inProfile = new Set(profile.map(c => c.id));
    groups = [['home', '首页', 'home'], ['all', '全部', 'all']];
    for (const category of [...categories.filter(c => !inProfile.has(c.id)), ...profile]) {
      const symbol = groupIcons.get(category.name) || 'folder';
      groups.push([String(category.id), category.name, symbol, inProfile.has(category.id)]);
    }
    if (!groups.some(([key]) => key === group)) group = 'home';
    const scrollTop = $('groups').scrollTop;
    const counts = new Map();
    for (const b of bookmarks) {
      const key = String(b.category_id);
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    $('groups').replaceChildren();
    $('profile-groups').replaceChildren();
    for (const [key, label, symbol, personal] of groups) {
      const btn = node('button', personal ? '' : 'rail-btn');
      btn.title = label;
      btn.dataset.group = key;
      btn.append(glyph(symbol), node('span', '', label));
      if (personal) btn.append(node('small', '', counts.get(key) || 0));
      btn.onclick = () => {
        group = key;
        drawer(false);
        renderGrid();
        if (personal) (small.matches ? $('toggle') : $('avatar')).focus();
        window.scrollTo(0, 0);
      };
      $(personal ? 'profile-groups' : 'groups').append(btn);
    }
    $('groups').scrollTop = scrollTop;
  }

  function groupItems() {
    if (group === 'all') return bookmarks;
    if (group !== 'home') return bookmarks.filter(b => String(b.category_id) === group);
    const byId = new Map(bookmarks.map(b => [b.id, b]));
    const pinned = settings.pins.map(id => byId.get(id)).filter(Boolean);
    return pinned.length ? pinned : bookmarks;
  }

  function shortcut(b) {
    const item = node('div', 'item');
    const anchor = node('a', 'shortcut');
    anchor.href = b.url;
    anchor.rel = 'noreferrer';
    const title = b.title || new URL(b.url).hostname;
    anchor.title = title + '\n' + b.url;
    const face = node('span', 'face');
    face.setAttribute('aria-hidden', 'true');
    const fallback = () => { face.textContent = Array.from(title)[0]?.toUpperCase() || '↗'; };
    if (b.icon) {
      const image = icon(b);
      image.onerror = fallback;
      face.append(image);
    } else fallback();
    anchor.append(face, node('span', 'label', title));
    const more = node('button', 'more');
    more.append(glyph('more'));
    more.setAttribute('aria-label', '操作 ' + title);
    more.onclick = e => {
      const rect = more.getBoundingClientRect();
      showContext(b, more, rect.left, rect.bottom, e.detail === 0);
    };
    item.oncontextmenu = e => {
      e.preventDefault();
      const rect = face.getBoundingClientRect();
      showContext(b, anchor, e.clientX || rect.left, e.clientY || rect.bottom, true);
    };
    item.append(anchor, more);
    anchor.draggable = online && group === 'home' && visible.length > 1;
    if (anchor.draggable) {
      anchor.ondragstart = e => {
        dragging = b.id;
        e.dataTransfer.setData('text/plain', String(b.id));
        e.dataTransfer.effectAllowed = 'move';
        item.classList.add('moving');
        hideMenus();
      };
      item.ondragover = e => {
        if (dragging == null || dragging === b.id) return;
        e.preventDefault();
        item.classList.add('target');
      };
      item.ondragleave = e => { if (!item.contains(e.relatedTarget)) item.classList.remove('target'); };
      item.ondrop = e => {
        e.preventDefault();
        if (dragging != null) reorder(dragging, b.id);
        endDrag();
      };
      anchor.ondragend = endDrag;
    }
    return item;
  }

  function renderGrid() {
    $$('[data-group]').forEach(btn => btn.setAttribute('aria-current', String(btn.dataset.group === group)));
    const [,name,,personal] = groups.find(([key]) => key === group);
    $('avatar-name').textContent = personal ? name : 'My Portal';
    $('group-name').textContent = name;
    $('shortcuts').setAttribute('aria-label', name);
    visible = groupItems();
    $('shortcuts').replaceChildren(...visible.map(shortcut));
    $('empty').hidden = !!visible.length;
  }

  function endDrag() {
    dragging = null;
    $$('.moving,.target').forEach(el => el.classList.remove('moving', 'target'));
  }

  function reorder(from, to) {
    const ids = visible.map(b => b.id);
    const start = ids.indexOf(from), end = ids.indexOf(to);
    if (start < 0 || end < 0 || start === end || group !== 'home') return;
    ids.splice(end, 0, ids.splice(start, 1)[0]);
    save({ pins: ids });
  }

  function showContext(b, trigger, x, y, focus) {
    hideMenus();
    clicked = b;
    menuButton = trigger;
    const menu = $('context');
    $('pin').textContent = settings.pins.includes(b.id) ? '取消置顶' : '置顶到首页';
    $('earlier').hidden = $('later').hidden = !online || group !== 'home' || visible.length < 2;
    $('earlier').disabled = b === visible[0];
    $('later').disabled = b === visible.at(-1);
    $('pin').hidden = $('edit').hidden = !online;
    menu.hidden = false;
    menu.style.left = Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8)) + 'px';
    if (focus) menu.querySelector('button:not(:disabled):not([hidden])')?.focus();
  }

  $('pin').onclick = () => {
    hideMenus();
    const pins = settings.pins;
    save({ pins: pins.includes(clicked.id) ? pins.filter(id => id !== clicked.id) : [...pins, clicked.id] });
  };
  let editor, library, initialAction = true;
  async function changed() {
    await Promise.all([portal.afterWrite(), library?.reload()]);
  }
  function edit(id) {
    if (!online) return tell('离线时仅可查看收藏。');
    hideMenus();
    drawer(false);
    editor ??= window.createBookmarkEditor({ api: portal.api, changed, tell });
    editor.open(id);
  }
  function organize() {
    if (!online) return tell('离线时仅可查看收藏。');
    if ($('settings').open) $('settings').close();
    drawer(false);
    library ??= window.createLibrary({ api: portal.api, changed, edit, icons: () => bookmarks });
    library.open();
  }
  $('edit').onclick = () => edit(clicked.id);
  $$('[data-add]').forEach(btn => btn.onclick = () => edit());
  $$('[data-library]').forEach(btn => btn.onclick = organize);
  $('copy').onclick = async () => {
    hideMenus();
    try { await navigator.clipboard.writeText(clicked.url); tell('网址已复制'); }
    catch { tell('复制失败，请检查剪贴板权限。'); }
  };
  for (const [key, step] of [['earlier', -1], ['later', 1]]) {
    $(key).onclick = () => {
      hideMenus();
      reorder(clicked.id, visible[visible.indexOf(clicked) + step]?.id);
    };
  }
  $$('[data-open]').forEach(btn => {
    btn.onclick = () => { hideMenus(); portal.open(btn.dataset.open); };
  });

  async function save(patch) {
    if (!online || saving) { tell(online ? '正在保存，请稍后再试。' : '离线时仅可查看收藏。'); return false; }
    if (patch.pins?.length > 500) { tell('首页最多可置顶 500 条收藏。'); return false; }
    saving = true;
    try { await portal.save(patch); return true; }
    catch (err) { tell(err.message || '保存失败，请重试。'); return false; }
    finally { saving = false; }
  }

  // Appearance changes preview locally. Only pressing Save sends a patch.
  function wallpaper(prefs, source) {
    const custom = prefs.theme === 'custom' && !!source;
    $('wall').dataset.theme = prefs.theme === 'custom' && !custom ? 'blush' : prefs.theme;
    $('photo').hidden = !custom;
    if (custom) $('photo').src = source;
    else $('photo').removeAttribute('src');
    document.documentElement.style.setProperty('--blur', prefs.blur + 'px');
    document.documentElement.style.setProperty('--shade', prefs.shade / 100);
  }

  function preview() {
    const source = draft.remove ? null : previewURL || state.wallpaper;
    const image = $('custom').querySelector('img');
    image.hidden = !source;
    if (source) image.src = source;
    else image.removeAttribute('src');
    $('custom').querySelector('span').textContent = source ? '我的图片' : '上传图片';
    $('uploaded').hidden = !source && (!settings.wallpaper_id || draft.remove);
    $$('#presets button').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.theme === draft.theme));
    });
    draft.blur = Number($('blur').value);
    draft.shade = Number($('tint').value);
    $('blur-text').value = draft.blur + ' px';
    $('tint-text').value = draft.shade + '%';
    wallpaper(draft, source);
  }

  function syncStatus() {
    $('appearance').disabled = !online;
    const stamp = state.updatedAt ? new Date(state.updatedAt).toLocaleString('zh-CN', { hour12: false }) : '';
    $('sync-status').textContent = (online ? '已连接' : '离线只读') + (stamp ? ' · 上次同步 ' + stamp : '');
    $('cache').hidden = !isExtension;
    $('cache').textContent = state.cacheEnabled ? '清除并关闭离线缓存' : '启用离线缓存';
    $('cache-state').textContent = !isExtension ? '安装新标签页扩展后可离线查看收藏。'
      : state.cacheEnabled ? '此浏览器配置可离线查看最近 7 天同步的收藏和壁纸。请勿在共享设备上开启。' : '本机离线缓存已关闭。';
  }

  $$('[data-settings]').forEach(btn => {
    btn.onclick = () => {
      drawer(false);
      draft = { ...settings, initial: settings };
      $('settings-error').textContent = '';
      $('blur').value = draft.blur;
      $('tint').value = draft.shade;
      syncStatus();
      preview();
      $('settings').showModal();
      $('settings').scrollTop = 0;
    };
  });
  $('cancel').onclick = () => $('settings').close();
  $('settings').onclose = () => {
    clearUpload();
    draft = null;
    $('custom').querySelector('img').removeAttribute('src');
    wallpaper(settings, state.wallpaper);
  };
  $$('#presets button').forEach(btn => {
    btn.onclick = () => {
      if (btn === $('custom') && (!state.wallpaper || draft.remove) && !previewURL) return $('upload').click();
      draft.theme = btn.dataset.theme;
      preview();
    };
  });
  $('blur').oninput = $('tint').oninput = preview;
  function clearUpload() {
    reader?.abort();
    reader = previewURL = null;
    $('upload').value = '';
  }
  $('change').onclick = () => $('upload').click();
  $('upload').onchange = () => {
    const file = $('upload').files[0];
    if (!file) return;
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type) || file.size > 32 * 1024 * 1024)
      return tell('请选择不超过 32 MB 的 JPEG、PNG 或 WebP 图片。');
    reader?.abort();
    const pending = new FileReader();
    reader = pending;
    pending.onload = () => {
      if (reader !== pending || !draft) return;
      previewURL = pending.result;
      draft.file = file;
      draft.remove = false;
      draft.theme = 'custom';
      preview();
    };
    pending.onerror = () => tell('无法预览这张图片，请重新选择。');
    pending.readAsDataURL(file);
  };
  $('remove').onclick = () => {
    clearUpload();
    draft.remove = true;
    draft.file = null;
    draft.theme = 'blush';
    preview();
  };
  $('preferences').onsubmit = async e => {
    e.preventDefault();
    const patch = {};
    if (reader?.readyState === FileReader.LOADING) return tell('图片读取中，请稍后保存。');
    if (draft.initial.version !== settings.version) return tell('另一处已更新设置，请重新打开设置后再修改。');
    for (const key of ['theme', 'blur', 'shade']) if (draft[key] !== draft.initial[key]) patch[key] = draft[key];
    if (draft.file && draft.theme === 'custom') Object.assign(patch, { wall: draft.file, theme: 'custom' });
    else if (draft.remove && settings.wallpaper_id) Object.assign(patch, { wall: null, theme: draft.theme });
    if (!Object.keys(patch).length) return $('settings').close();
    $('apply').disabled = true;
    $('apply').textContent = '正在保存…';
    if (await save(patch)) $('settings').close();
    $('apply').disabled = false;
    $('apply').textContent = '保存外观';
  };
  $$('[data-refresh], #cache').forEach(btn => {
    btn.onclick = async () => {
      btn.disabled = true;
      $('settings-error').textContent = '';
      try {
        if (btn.id === 'cache') {
          if (state.cacheEnabled) await portal.clear();
          else await portal.enable();
        } else await portal.refresh();
      } catch (err) { tell(err.message || '同步失败，请重试。'); }
      finally { btn.disabled = false; }
    };
  });

  function render(next) {
    if (state && next.status === 'ready' && state.status === 'ready' && state.etag &&
        state.etag === next.etag && state.cacheEnabled === next.cacheEnabled) {
      state = next;
      if ($('settings').open) syncStatus();
      return;
    }
    state = next;
    hideMenus();
    endDrag();
    online = state.status === 'ready';
    const allowed = online || (state.status === 'offline' && (state.cached || (!isExtension && state.updatedAt)));
    $('workspace').hidden = !allowed;
    $('gate').hidden = allowed;
    if (!allowed) {
      editor?.close();
      library?.close();
      bookmarks = visible = groups = [];
      settings = defaults;
      clicked = menuButton = null;
      group = 'home';
      $('query').value = '';
      $('group-name').textContent = '首页';
      $('toast').hidden = true;
      $('avatar-name').textContent = 'My Portal';
      for (const id of ['shortcuts', 'groups', 'profile-groups', 'suggest']) $(id).replaceChildren();
      $('settings').close();
      drawer(false);
      wallpaper(defaults, null);
      const messages = {
        auth: ['登录已过期，请重新登录。', '登录 My Portal', '/'],
        guest: ['当前账号可使用已授权的工具。', '打开我的工具', '/shared/'],
        loading: ['正在读取门户…'],
        offline: ['当前离线，本机没有可用的收藏缓存。', '重新连接'],
        error: ['暂时无法读取门户。', '重新加载'],
      };
      const [message, label, path] = messages[state.status] || messages.error;
      $('message').textContent = message;
      $('continue').hidden = !label;
      $('continue').textContent = label || '';
      $('continue').onclick = async () => {
        if (path) return portal.open(path);
        try { await portal.refresh(); } catch { location.reload(); }
      };
      return;
    }
    settings = { ...defaults, ...state.settings };
    bookmarks = state.bookmarks.filter(b => /^https?:\/\//i.test(b.url) && URL.canParse(b.url));
    $('read-only').hidden = online;
    $$('[data-open],[data-add],[data-library],#engine').forEach(btn => { btn.disabled = !online; });
    $('engine').querySelector('span').textContent = engines[settings.engine][0];
    $$('[data-engine]').forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.engine === settings.engine)));
    renderRail();
    renderGrid();
    if ($('settings').open) syncStatus();
    else wallpaper(settings, state.wallpaper);
    if (document.activeElement === $('query')) suggest();
    if (online && initialAction) {
      initialAction = false;
      const params = new URLSearchParams(location.search);
      if (['edit','add','library'].some(key => params.has(key))) {
        history.replaceState(null, '', location.pathname);
        if (/^[1-9]\d*$/.test(params.get('edit'))) edit(Number(params.get('edit')));
        else if (params.get('add') === '1') edit();
        else organize();
      }
    }
  }

  window.addEventListener('pageshow', e => { if (e.persisted) portal.refresh(); });
  if (portal) portal.subscribe(render);
  else render({ status: 'error' });
})();
