(() => {
  'use strict';

  const toolsUrl = 'https://portal.example.invalid/shared/';
  function el(tag, props, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  }

  window.createBookmarkEditor = function ({api, changed, tell}) {
    const dialog = el('dialog', {id:'bookmark-editor'});
    const heading = el('h2', {id:'bookmark-heading'});
    dialog.setAttribute('aria-labelledby', heading.id);
    const cancel = el('button', {type:'button'}, '取消');
    const notice = el('p', {role:'status'});
    const error = el('p', {role:'alert'});
    const form = el('form', {autocomplete:'off'});
    const fields = el('fieldset', {});
    const save = el('button', {type:'submit', className:'primary'});
    const retry = el('button', {type:'button'}, '重新抓取');
    const footer = el('footer', {}, error, el('div', {className:'editor-actions'}, retry, save));
    const inputs = {}, locks = {};
    let item, generation = 0, busy = false, uncertain = false;
    const button = text => el('button', {type:'button', className:'editor-secondary'}, text);

    function field(label, name, input, lockable = false) {
      inputs[name] = input;
      input.name = name;
      input.id = 'bookmark-' + name;
      const row = el('div', {className:'editor-label'}, el('label', {htmlFor:input.id}, label));
      if (lockable) {
        const box = el('input', {type:'checkbox', name:'locks', value:name});
        box.setAttribute('aria-label', '锁定' + label);
        locks[name] = box;
        row.append(el('label', {className:'editor-lock'}, box, '锁定'));
        input.oninput = () => {
          if (item) box.checked = item.locks.includes(name) || value(name) !== item[name];
        };
      }
      fields.append(row, input);
    }
    field('网址', 'url', el('input', {
      type:'url', required:true, maxLength:4096, placeholder:'https://', spellcheck:false
    }));
    field('标题', 'title', el('input', {maxLength:200, placeholder:'留空自动获取网页标题'}), true);
    field('分类', 'category_id', el('select', {required:true}), true);
    const create = button('新建分类');
    const categoryName = el('input', {name:'name', maxLength:40, placeholder:'分类名称'});
    categoryName.setAttribute('aria-label','分类名称');
    const add = button('创建并选中');
    const newCategory = el('div', {id:'bookmark-new-category', hidden:true}, categoryName, add);
    create.setAttribute('aria-controls', newCategory.id);
    fields.append(el('div', {className:'editor-choice'}, inputs.category_id, create), newCategory);
    field('备注', 'note', el('textarea', {rows:2, maxLength:500, placeholder:'记下收藏原因或整理要求'}));
    field('描述', 'description', el('textarea', {rows:2, maxLength:1000, placeholder:'简要说明网页内容'}), true);
    field('整理状态', 'status', el('select', {}, new Option('待整理','pending'), new Option('已整理','done')));
    const hint = el('p', {});
    fields.append(hint);
    form.append(fields, footer);
    dialog.append(el('header', {}, heading, cancel), notice, form);
    document.body.append(dialog);

    function value(name) {
      return name === 'category_id' ? Number(inputs[name].value) : inputs[name].value.trim();
    }
    function changes() {
      const patch = {};
      for (const name of Object.keys(inputs)) {
        if (value(name) !== (item[name] ?? '')) patch[name] = value(name);
      }
      const selected = Object.keys(locks).filter(key => locks[key].checked);
      if (Object.keys(patch).length || selected.length !== item.locks.length ||
          selected.some(key => !item.locks.includes(key))) patch.locks = selected;
      return patch;
    }
    function showCreate(show) {
      create.textContent = show ? '取消新建' : '新建分类';
      create.setAttribute('aria-expanded', String(show));
      newCategory.hidden = !show;
      if (show) categoryName.focus();
      else categoryName.value = '';
    }
    create.onclick = () => showCreate(newCategory.hidden);
    categoryName.onkeydown = event => {
      if (event.key === 'Enter' && !event.isComposing) {
        event.preventDefault();
        add.click();
      }
    };
    function refreshHint() {
      hint.textContent = item ? '手动修改会勾选锁定，自动整理时会保留锁定项。'
        : value('category_id') === 1 ? '保存后进入待整理，自动获取网页信息和图标。'
          : '已指定分类，保存后会直接标为已整理。';
    }
    inputs.category_id.onchange = refreshHint;
    function setBusy(active) {
      busy = active;
      dialog.setAttribute('aria-busy', String(active));
      fields.disabled = cancel.disabled = active;
      save.disabled = add.disabled = active || uncertain;
      retry.disabled = active || uncertain || item?.fetch_status === 'queued';
    }
    function close() {
      generation++;
      dialog.close();
      item = null;
      form.reset();
      inputs.category_id.replaceChildren();
      error.textContent = notice.textContent = '';
      setBusy(false);
    }
    cancel.onclick = close;
    dialog.oncancel = event => { event.preventDefault(); if (!busy) close(); };

    async function open(id) {
      if (dialog.open) return;
      const current = ++generation;
      const editing = id != null;
      uncertain = false;
      setBusy(false);
      heading.textContent = editing ? '编辑书签' : '添加收藏';
      form.hidden = true;
      notice.textContent = '正在读取书签…';
      dialog.showModal();
      dialog.scrollTop = 0;
      try {
        const state = await api(editing ? 'editor/' + id : 'editor');
        if (current !== generation) return;
        item = state.bookmark;
        if (editing && !item) throw new Error('未找到这条书签，可能已在其他设备移除。');
        inputs.category_id.replaceChildren(...state.categories.map(c => new Option(c.name, c.id)));
        for (const name of Object.keys(inputs)) inputs[name].value = item?.[name] ?? '';
        inputs.category_id.value = String(item?.category_id ?? state.inbox_id ?? 1);
        inputs.url.readOnly = item?.url === toolsUrl;
        inputs.title.required = editing;
        inputs.title.placeholder = editing ? '书签标题' : '留空自动获取网页标题';
        inputs.status.hidden = inputs.status.previousElementSibling.hidden = !editing;
        for (const [key, box] of Object.entries(locks)) {
          box.parentElement.hidden = !editing;
          box.checked = item?.locks.includes(key) ?? false;
        }
        showCreate(false);
        refreshHint();
        retry.hidden = !editing || inputs.url.readOnly;
        retry.textContent = item?.fetch_status === 'queued' ? '正在抓取' : '重新抓取';
        save.textContent = editing ? '保存修改' : '保存收藏';
        notice.textContent = item?.fetch_status === 'failed' ? '上次抓取失败，可重新抓取。' : '';
        setBusy(false);
        form.hidden = false;
        (editing ? inputs.title : inputs.url).focus({preventScroll:true});
      } catch (err) {
        if (current === generation) notice.textContent = err.message || '读取失败，请稍后再试。';
      }
    }

    // A committed write must never be retried just because refreshing the home page failed.
    async function write(request, onSuccess) {
      if (busy || uncertain) return;
      const current = generation;
      error.textContent = '';
      setBusy(true);
      let result;
      try {
        result = await request();
      } catch (err) {
        if (current !== generation) return;
        uncertain = ['TimeoutError','AbortError','TypeError'].includes(err.name) ||
          /超时|未收到|未确认|timeout/i.test(err.message);
        error.textContent = uncertain ? '未确认保存结果。请保留草稿，核对最新记录后再操作。'
          : err.message || '保存失败，请检查输入。';
        setBusy(false);
        return;
      }
      if (current !== generation) return;
      setBusy(false);
      onSuccess(result);
      try { await changed(); }
      catch {
        if (current === generation) notice.textContent = '已创建分类，首页暂未同步。';
        else tell('已保存，首页暂未同步。请刷新查看。');
      }
    }
    add.onclick = () => {
      const name = categoryName.value.trim();
      if (!name) {
        categoryName.focus();
        error.textContent = '请填写分类名称。';
        return;
      }
      write(() => api('categories', {name}), ({category, duplicate}) => {
        const select = inputs.category_id;
        if (![...select.options].some(o => o.value === String(category.id)))
          select.add(new Option(category.name, category.id));
        select.value = String(category.id);
        select.dispatchEvent(new Event('input'));
        refreshHint();
        showCreate(false);
        select.focus();
        notice.textContent = duplicate ? '已选中现有同名分类。' : '已创建并选中新分类。';
      });
    };
    retry.onclick = () => {
      if (Object.keys(changes()).length) {
        error.textContent = '还有未保存的修改，请先保存再重新抓取。';
        return;
      }
      write(() => api('bookmarks/' + item.id + '/retry', {}), () => {
        close();
        tell('已加入抓取队列。');
      });
    };
    form.onsubmit = event => {
      event.preventDefault();
      if (busy || uncertain || form.hidden) return;
      if (!newCategory.hidden && categoryName.value.trim()) {
        error.textContent = '请先创建新分类或取消新建。';
        add.focus();
        return;
      }
      if (!/^https?:\/\//i.test(value('url'))) {
        error.textContent = '请输入完整的 HTTP 或 HTTPS 网址。';
        inputs.url.focus();
        return;
      }
      if (item) {
        const patch = changes();
        if (!Object.keys(patch).length) return close();
        write(() => api('bookmarks/' + item.id, {...patch, version:item.version}, 'PATCH'), () => {
          close();
          tell('已保存书签。');
        });
      } else {
        const body = {url:value('url')};
        for (const key of ['title','description','note']) if (value(key)) body[key] = value(key);
        if (value('category_id') !== 1) body.category_id = value('category_id');
        write(() => api('bookmarks', body), ({duplicate}) => {
          close();
          tell(duplicate ? '该网址已收藏，保留了原记录。' : body.category_id ? '已保存收藏。' : '已收藏到待整理。');
        });
      }
    };
    return {open, close};
  };
})();
