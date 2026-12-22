(() => {
  'use strict';
  const $ = id => document.getElementById('library' + (id ? '-' + id : ''));
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  function button(text, fn, cls) {
    const b = el('button', text, cls);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }
  const positions = {rail:'主栏', profile:'头像菜单', hidden:'隐藏'};
  const labels = {title:'标题', url:'网址', category_id:'分类', note:'备注', description:'描述', locks:'锁定', status:'整理状态'};
  const actors = {user:'手动修改', dot:'Dot 整理', restore:'恢复记录', metadata:'自动补全', categories:'分类调整'};

  window.createLibrary = function ({api,changed,edit,icons}) {
    const dialog = $(), items = $('items'), confirm = $('confirm'), create = $('create');
    const tabs = [...dialog.querySelectorAll('[data-pane]')];
    const active = () => dialog.open;
    let data, pane, ticket = 0, busy = false, timer, refreshTimer;
    function notice(message, error=false) {
      clearTimeout(timer);
      $('note').textContent = message;
      $('note').dataset.error = String(error);
      if (!error && message) timer = setTimeout(() => notice(''), 3600);
    }
    function close() {
      ticket++;
      clearTimeout(refreshTimer);
      confirm.close();
      dialog.close();
      data = null;
      $('accept').onclick = null;
      $('question').textContent = $('error').textContent = '';
      items.replaceChildren();
      $('category').replaceChildren();
      $('search').value = '';
      $('status').value = 'all';
      create.reset();
      notice('');
    }
    dialog.oncancel = e => { e.preventDefault(); if (!busy) close(); };
    $('close').onclick = () => { if (!busy) close(); };
    confirm.oncancel = e => { if (busy) e.preventDefault(); };
    $('cancel').onclick = () => confirm.close();
    $('add').onclick = () => edit();
    const category = id => data?.categories.find(c => c.id === id)?.name || '原分类 #' + id;
    function showLinks() {
      if (!data || pane !== 'links') return;
      const q = $('search').value.trim().toLowerCase();
      const status = $('status').value, cid = Number($('category').value);
      const iconById = new Map(icons().map(b => [b.id, b.icon]));
      const results = data.bookmarks.filter(b => {
        if (cid && cid !== b.category_id) return false;
        if (status === 'failed' ? !['retry','failed'].includes(b.fetch_status) : status !== 'all' && b.status !== status) return false;
        return !q || [b.title,b.url,b.note,b.description].some(s => s?.toLowerCase().includes(q));
      });
      const rows = results.map(b => {
        const row = el('article', null, 'lib-entry');
        let icon = el('span',Array.from(b.title || '书')[0],'lib-icon');
        if (iconById.get(b.id)) {
          const img = el('img');
          img.alt = '';
          img.loading = 'lazy';
          img.src = iconById.get(b.id);
          icon = img;
        }
        const link = el('a');
        if (/^https?:\/\//i.test(b.url) && URL.canParse(b.url)) {
          link.href = b.url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
        }
        link.title = b.url;
        const info = [category(b.category_id), link.hostname];
        if (b.status === 'pending' && b.category_id !== 1) info.push('待整理');
        const state = {queued:'抓取中', retry:'等待重试', failed:'抓取失败'}[b.fetch_status];
        if (state) info.push(state);
        link.append(el('strong',b.title),el('small',info.filter(Boolean).join(' · ')));
        const change = button('编辑', () => edit(b.id));
        change.setAttribute('aria-label', '编辑 ' + b.title);
        row.append(icon,link,change);
        return row;
      });
      items.replaceChildren(el('p', rows.length ? '共 ' + rows.length + ' 条书签' : '没有匹配的书签。'), ...rows);
    }
    for (const key of ['search','category','status']) $(key).oninput = () => {showLinks();items.scrollTop = 0;};
    function setBusy(value) {
      busy = value;
      for (const b of [...tabs, $('refresh'), $('cancel'), $('accept'), $('close'), create.querySelector('button')])
        b.disabled = value;
      items.inert = value;
    }
    async function write(run, message) {
      if (busy) return;
      const current = ticket;
      setBusy(true);
      $('error').textContent = '';
      try {
        const result = await run();
        if (!active() || current !== ticket) return;
        confirm.close();
        notice(typeof message === 'function' ? message(result) : message);
        await changed();
      } catch (e) {
        if (!active() || current !== ticket) return;
        if (confirm.open) $('error').textContent = e.message;
        else notice(e.message, true);
      } finally { setBusy(false); }
    }
    function ask(title, message, label, run, success) {
      $('confirm').querySelector('h3').textContent = title;
      $('question').textContent = message;
      $('error').textContent = '';
      $('accept').textContent = label;
      $('accept').onclick = () => write(run, success);
      confirm.showModal();
      $('cancel').focus();
    }
    create.onsubmit = e => {
      e.preventDefault();
      const name = create.elements.namedItem('name').value.trim();
      if (!name) return notice('请填写分类名称。', true);
      write(() => api('categories',{name}), r => {
        create.reset();
        return r.duplicate ? '该分类已存在。' : '已添加分类“' + r.category.name + '”。';
      });
    };
    function folder(c) {
      const block = el('details', null, 'lib-folder');
      const summary = el('summary');
      summary.append(el('strong',c.name),el('small', positions[c.location] + ' · ' + c.bookmark_ids.length + ' 条'));
      const form = el('form');
      function field(title, input) {
        const label = el('label', title);
        label.append(input);
        form.append(label);
        return input;
      }
      const name = field('名称',el('input'));
      Object.assign(name, {value:c.name, readOnly:c.id === 1, required:true, maxLength:40});
      const location = field('入口',el('select'));
      for (const [key,label] of Object.entries(positions)) location.add(new Option(label,key));
      location.value = c.location;
      const weight = field('排序（大数靠前）',el('input'));
      Object.assign(weight,{type:'number',min:-999,max:999,required:true,value:c.weight});
      form.append(el('button','保存','lib-action'));
      const submit = op => api('categories/manage',{revision:data.revision,actions:[{id:c.id,...op}]});
      form.onsubmit = e => {
        e.preventDefault();
        const op = {action:'edit',name:name.value.trim(),weight:Number(weight.value),location:location.value};
        write(() => submit(op), '已更新分类。');
      };
      block.append(summary,form);
      if (c.id !== 1) {
        if (c.bookmark_ids.length) {
          const select = el('select');
          select.setAttribute('aria-label','合并目标');
          select.add(new Option('选择合并目标',''));
          for (const other of data.categories) if (other.id !== c.id) select.add(new Option(other.name,other.id));
          const merge = button('合并分类', () => {
            const target_id = Number(select.value);
            if (!target_id) return select.focus();
            ask('合并分类', '将“' + c.name + '”中的 ' + c.bookmark_ids.length + ' 条书签移入“' +
                category(target_id) + '”并移除原分类。可在修改记录中恢复。', '合并',
                () => submit({action:'merge',target_id}), '已合并分类。');
          });
          const group = el('div', null, 'lib-merge');
          group.append(select,merge);
          if (c.locked_ids.length) {
            block.append(el('p', c.locked_ids.length + ' 条书签锁定了分类，解锁后才能合并。'));
            select.disabled = merge.disabled = true;
          }
          block.append(group);
        } else block.append(button('删除空分类', () => ask('删除空分类','删除“' + c.name + '”？可在修改记录中恢复。','删除',
            () => submit({action:'delete'}),'已删除空分类。'),'lib-remove'));
      }
      return block;
    }
    function display(key,value) {
      if (key === 'category_id') return category(value);
      if (key === 'locks') return value?.map(k=>labels[k]).join('、') || '未锁定';
      if (key === 'status') return value==='done'?'已整理':'待整理';
      return value || '空';
    }
    function history() {
      const list = new Map();
      for (const h of data.history) {
        const key = h.batch_id || 'single-' + h.id;
        if (!list.has(key)) list.set(key,{...h, rows:[]});
        list.get(key).rows.push(h);
      }
      for (const h of data.folders) {
        const rows = list.get(h.batch_id)?.rows || [];
        list.set(h.batch_id,{...h,rows,actor:'categories'});
      }
      const events = [...list.values()].sort((a,b) => b.created_at.localeCompare(a.created_at)).map(h => {
        const block = el('details',null,'lib-event');
        const label = actors[h.actor] || '书签修改';
        const summary = el('summary');
        const title = h.actor === 'categories' ? (h.actions?.length || 1) + ' 项调整' :
          h.rows.length > 1 ? h.rows.length + ' 条书签' : h.title;
        summary.append(el('strong',label + ' · ' + title),el('small', new Date(h.created_at).toLocaleString('zh-CN',{hour12:false})));
        block.append(summary);
        if (h.batch_id) block.append(el('small','批次 ' + h.batch_id));
        if (h.actor === 'categories' && h.actions) {
          for (const a of h.actions) {
            const value = a.action === 'edit' ? [a.name,positions[a.location],a.weight != null?'排序 '+a.weight:''].filter(Boolean).join(' · ')
              : a.action === 'delete' ? '删除空分类' : (a.action === 'move' ? '部分移入' : '合并到') + '“' + category(a.target_id) + '”';
            block.append(el('p',category(a.id) + ' · ' + value));
          }
        }
        if (h.undone_by) block.append(el('p','本批次已恢复。'));
        else if (h.batch_id && (h.actor === 'categories' || h.rows.length > 1))
          block.append(button('恢复整批',() => ask('恢复整批','将同时撤回本批次的修改。若遇到后续修改冲突，将保留现状。',
            '恢复整批',() => api('batches/'+h.batch_id+'/restore',{}),'已恢复整批修改。')));
        for (const row of h.rows) {
          if (h.rows.length > 1 || h.actor === 'categories') block.append(el('strong',row.title));
          for (const [key,label] of Object.entries(labels)) {
            const before = display(key,row.before[key]), after = display(key,row.after[key]);
            if (before === after) continue;
            const line = el('p',label+'　');
            line.append(el('del',before),' → ',el('ins',after));
            block.append(line);
          }
          if (h.actor !== 'categories') block.append(button('恢复该条', () => ask('恢复书签',
            '将“' + row.title + '”恢复到此次修改前的状态。','恢复',() => api('history/'+row.id+'/restore',{}),'已恢复书签。')));
        }
        return block;
      });
      items.replaceChildren(...(events.length?events:[el('p','还没有修改记录。')]));
    }
    async function reload() {
      if (!active()) return;
      clearTimeout(refreshTimer);
      const token = ++ticket, scroll = items.scrollTop;
      items.setAttribute('aria-busy','true');
      try {
        let result;
        if (pane === 'log') {
          const [h,c] = await Promise.all([api('history'),api('categories')]);
          result = {...h,categories:c.categories,folders:c.history};
        } else result = await api(pane === 'folders' ? 'categories' : 'state');
        if (!active() || token !== ticket) return;
        data = result;
        if ($('note').dataset.error === 'true') notice('');
        if (pane === 'log') history();
        else if (pane === 'folders') items.replaceChildren(...data.categories.map(folder));
        else {
          const select = $('category'), current = select.value;
          select.replaceChildren(new Option('所有分类',''), ...data.categories.map(c=>new Option(c.name,c.id)));
          if (data.categories.some(c=>String(c.id)===current)) select.value = current;
          showLinks();
          if (data.bookmarks.some(b=>b.fetch_status === 'queued'))
            refreshTimer = setTimeout(() => {if (active() && !document.hidden && dialog.matches(':modal') && !busy) reload();},10000);
        }
        items.scrollTop = scroll;
      } catch(e) {
        if (token === ticket) { items.replaceChildren();data=null;notice(e.message,true); }
      } finally {
        if (token === ticket) items.removeAttribute('aria-busy');
      }
    }
    function choose(next) {
      pane = next;
      data = null;
      notice('');
      items.replaceChildren(el('p','正在读取…'));
      tabs.forEach(t => t.setAttribute('aria-pressed',String(t.dataset.pane===pane)));
      create.hidden = pane !== 'folders';
      $('filters').hidden = pane !== 'links';
      reload();
    }
    tabs.forEach(t=>t.onclick = () => choose(t.dataset.pane));
    $('refresh').onclick = reload;
    return {active,notice,reload,close,open(){
      dialog.showModal();
      choose('links');
      $('search').focus({preventScroll:true});
    }};
  };
})();
