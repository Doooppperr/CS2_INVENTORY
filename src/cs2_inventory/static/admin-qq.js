(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const types = {notify_added:'普通新增', notify_removed:'减少物品', notify_protected:'新增黄锁'};
  const statuses = {pending:'待发送', sending:'发送中', sent:'已发送', failed:'发送失败', cancelled:'已取消'};
  const base = 'api/admin/qq';
  const clock = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'
  });

  async function load({api, esc, fmt, toast}) {
    const root = $('adminQqPage'), dialog = $('qqBinding'), editor = $('qqEditor');
    const read = path => api(base + path, {cache:'no-store'});
    const write = (path, body, method='POST') => api(base + path, {method, body:JSON.stringify(body)});
    let data, group, recordTimer, requestId = 0, writing = false;

    function show(view) {
      clearTimeout(recordTimer);
      requestId++;
      $('qqMessage').textContent = '';
      $('qqRetry').hidden = true;
      for (const id of ['qqGroups','qqBot','qqEditor','qqRecords']) $(id).hidden = id !== view;
      $(view).querySelector('h2').focus({preventScroll:true});
      window.scrollTo(0,0);
    }
    async function save(button, action, feedback) {
      if (writing) return;
      writing = button.disabled = true;
      if (feedback) feedback.textContent = '';
      try {
        await action();
      } catch (e) {
        if (feedback) feedback.textContent = e.message;
        else toast(e.message, false);
      } finally {
        writing = button.disabled = false;
      }
    }
    function submit(form, action, feedback) {
      form.onsubmit = event => {
        event.preventDefault();
        save(event.submitter || form.querySelector('[type=submit]'), action, feedback);
      };
    }
    for (const button of root.querySelectorAll('[data-close]')) {
      button.onclick = () => { if (!writing) button.closest('dialog').close(); };
    }
    for (const modal of root.querySelectorAll('dialog')) {
      modal.oncancel = event => { if (writing) event.preventDefault(); };
    }
    for (const button of root.querySelectorAll('[data-copy]')) {
      button.onclick = async () => {
        const field = $(button.dataset.copy);
        const feedback = text => {
          if (dialog.open) $('qqBindFeedback').textContent = text;
          else toast(text);
        };
        try {
          await navigator.clipboard.writeText(field.textContent);
          feedback('已复制');
        } catch {
          const range = document.createRange();
          range.selectNodeContents(field);
          window.getSelection().removeAllRanges();
          window.getSelection().addRange(range);
          feedback('已选中，请手动复制');
        }
      };
    }

    function settings() {
      const bot = data.bot;
      $('qqAppId').value = bot.app_id;
      $('qqSecret').value = '';
      $('qqAppId').oninput = () => {
        const reuse = bot.configured && $('qqAppId').value.trim() === bot.app_id;
        $('qqSecret').required = !reuse;
        $('qqSecret').placeholder = reuse ? '留空沿用原密钥' : '';
      };
      $('qqAppId').oninput();
      $('qqUrl').textContent = bot.callback_url;
      $('qqCallback').textContent = bot.callback_at ? '最近回调 ' + fmt(bot.callback_at) : '尚未收到回调';
      $('qqBot').querySelector('[data-back]').hidden = !bot.configured;
      show('qqBot');
    }
    $('qqSettings').onclick = settings;
    submit($('qqBot'), async () => {
      await write('/bot', {app_id:$('qqAppId').value.trim(), secret:$('qqSecret').value.trim()});
      $('qqSecret').value = '';
      command = null;
      await refresh();
    });

    function renderGroups() {
      const list = $('qqGroupList');
      list.replaceChildren();
      if (!data.groups.length) list.innerHTML = '<p class="empty">尚未绑定 QQ 群</p>';
      for (const item of data.groups) {
        const row = $('qqGroupRow').content.firstElementChild.cloneNode(true);
        row.querySelector('.qq-edit span').textContent = item.name;
        row.querySelector('.qq-edit').setAttribute('aria-label', `管理 ${item.name}`);
        row.querySelector('.qq-count').textContent = `${item.target_ids.length} 个仓库`;
        row.querySelector('.qq-types').textContent = Object.keys(types).filter(key => item[key])
          .map(key => types[key]).join('、') || '未选通知类型';
        const state = row.querySelector('.qq-state');
        state.textContent = !item.enabled ? '已暂停' : item.can_send === false ? '无法发送' :
          item.can_send === null ? '发送权限未知' : '可发送';
        state.classList.toggle('qq-attention', item.enabled && item.can_send === false);
        row.querySelector('[data-action=edit]').onclick = () => edit(item);
        const toggle = row.querySelector('[data-action=toggle]');
        toggle.textContent = item.enabled ? '暂停' : '恢复';
        toggle.onclick = () => save(toggle, async () => {
          await write(`/groups/${item.id}`, {enabled:!item.enabled}, 'PUT');
          item.enabled = !item.enabled;
          renderGroups();
          list.children[data.groups.indexOf(item)].querySelector('[data-action=toggle]').focus();
        });
        const test = row.querySelector('[data-action=test]');
        test.onclick = () => save(test, async () => {
          await write(`/groups/${item.id}/test`, {});
          historyView(item.id);
        });
        list.append(row);
      }
      $('qqBind').querySelector('span').textContent = data.binding.pending_name ? '确认绑定' : '绑定 QQ 群';
    }

    async function refresh(editId) {
      try {
        data = await read('');
        if (!data.bot.configured) return settings();
        renderGroups();
        const created = data.groups.find(item => item.id === editId);
        if (created) edit(created);
        else show('qqGroups');
      } catch (e) {
        $('qqMessage').textContent = e.message;
        $('qqRetry').hidden = false;
        $('qqRetry').onclick = () => refresh(editId);
      }
    }
    for (const button of root.querySelectorAll('[data-back]')) {
      button.onclick = () => {
        if (writing) return;
        $('qqSecret').value = '';
        if (!$('qqRecords').hidden) return refresh();
        show('qqGroups');
      };
    }

    // 绑定码只在当前页面保留。关闭弹窗或收到群消息后即停止轮询。
    let command = null, confirmingId = null, pollTimer, expiryTimer, bindingVersion = 0;
    function stopBinding() {
      bindingVersion++;
      confirmingId = null;
      clearTimeout(pollTimer);
      clearTimeout(expiryTimer);
    }
    function displayBinding(binding, message) {
      stopBinding();
      const version = bindingVersion;
      const remaining = Date.parse(binding.expires_at) - Date.now();
      const ended = !binding.binding_id || remaining <= 0 || !!binding.already_bound;
      const pending = !ended && !!binding.pending_name;
      const waiting = !pending && !ended;
      data.binding = ended ? {} : binding;
      $('qqBind').querySelector('span').textContent = pending ? '确认绑定' : '绑定 QQ 群';
      $('qqBindTitle').textContent = pending ? '确认绑定' : '绑定 QQ 群';
      $('qqPending').hidden = $('qqPendingName').disabled = !pending;
      $('qqExpired').hidden = !ended;
      $('qqNewCode').textContent = binding.already_bound ? '换一个群' : '重新生成';
      $('qqCopyCommand').hidden = !waiting;
      $('qqMention').hidden = !waiting;
      $('qqCommand').textContent = waiting ? `绑定 ${command.code}` : '';
      $('qqBindFeedback').textContent = '';
      $('qqExpires').textContent = ended ? (message || (binding.already_bound ? '该 QQ 群已绑定' : '绑定码已失效')) :
        [waiting && '等待群消息', binding.expires_at && `${clock.format(new Date(binding.expires_at))} 到期`].filter(Boolean).join('　');
      $('qqPendingName').value = pending ? binding.pending_name : '';
      if (!dialog.open) dialog.showModal();
      if (!waiting) command = null;
      if (ended) {
        $('qqNewCode').focus();
        return;
      }
      expiryTimer = setTimeout(() => displayBinding({}), remaining + 50);
      if (pending) {
        confirmingId = binding.binding_id;
        $('qqPendingName').focus();
        return;
      }
      async function poll() {
        try {
          const result = await read('');
          if (version !== bindingVersion) return;
          const next = result.binding;
          if (next.binding_id !== binding.binding_id) return displayBinding({}, '本次绑定已失效');
          if (next.pending_name || next.already_bound) return displayBinding(next);
        } catch (e) {
          if (version === bindingVersion) $('qqBindFeedback').textContent = e.message;
        }
        if (version === bindingVersion) pollTimer = setTimeout(poll, 2000);
      }
      pollTimer = setTimeout(poll, 2000);
    }
    dialog.onclose = stopBinding;
    async function newCode() {
      command = await write('/binding', {});
      displayBinding({binding_id:command.binding_id, expires_at:command.expires_at});
    }
    $('qqBind').onclick = () => save($('qqBind'), async () => {
      const {binding} = await read('');
      if (binding.pending_name || (command && command.binding_id === binding.binding_id)) {
        displayBinding(binding);
      } else await newCode();
    });
    for (const button of [$('qqNewCode'),$('qqRebind')]) {
      button.onclick = () => save(button, newCode, $('qqBindFeedback'));
    }
    submit($('qqConfirm'), async () => {
      if (!confirmingId) return;
      try {
        const result = await write('/groups', {name:$('qqPendingName').value.trim(), binding_id:confirmingId});
        dialog.close();
        await refresh(result.id);
      } catch (e) {
        if (e.status !== 409) throw e;
        displayBinding({}, e.message);
      }
    }, $('qqBindFeedback'));

    const selected = new Map();
    const only = $('qqSelected'), all = $('qqSelectAll'), search = $('qqSearch'), targetError = $('qqTargetError');
    let matches;
    // 窄屏的仓库列表在群设置下方，切回双栏时重新对齐搜索框和操作栏。
    matchMedia('(max-width: 720px)').addEventListener('change', event => {
      if (!editor.hidden && !event.matches && document.activeElement === search) window.scrollTo(0,0);
    });
    function edit(item) {
      group = item;
      $('qqGroupName').value = item.name;
      for (const key of Object.keys(types)) editor.elements[key].checked = item[key];
      selected.clear();
      const ids = new Set(item.target_ids);
      for (const target of data.targets) {
        if (ids.has(target.id)) selected.set(target.id, target.steamid);
      }
      search.value = '';
      only.setAttribute('aria-pressed','false');
      show('qqEditor');
      filterTargets();
    }
    function updateSelection() {
      targetError.hidden = true;
      const count = matches.filter(item => selected.has(item.id)).length;
      only.textContent = `已选 ${selected.size}`;
      only.title = only.getAttribute('aria-pressed') === 'true' ? '显示全部' : '只看已选';
      only.setAttribute('aria-label', `${only.title}，已选 ${selected.size} 个仓库`);
      all.checked = count > 0 && count === matches.length;
      all.indeterminate = count > 0 && count < matches.length;
      $('qqAll').hidden = !matches.length;
      $('qqAll').querySelector('span').textContent = `全选当前结果（${matches.length}）`;
    }
    function filterTargets() {
      const q = search.value.trim().toLowerCase();
      const picked = only.getAttribute('aria-pressed') === 'true';
      matches = data.targets.filter(item => (!picked || selected.has(item.id)) &&
        (item.name.toLowerCase().includes(q) || item.steamid.includes(q)));
      $('qqTargets').innerHTML = matches.map(item => `<label>
        <input type="checkbox" value="${item.id}" ${selected.has(item.id) ? 'checked' : ''}>
        <span>${esc(item.name)}</span><span class="qq-muted">${esc(item.steamid)}</span></label>`).join('')
        || `<p class="empty">${q ? '没有匹配的仓库' : picked ? '未选择仓库' : '暂无在监控的仓库'}</p>`;
      updateSelection();
    }
    search.oninput = filterTargets;
    search.onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
    only.onclick = () => {
      only.setAttribute('aria-pressed', String(only.getAttribute('aria-pressed') !== 'true'));
      filterTargets();
    };
    all.onchange = () => {
      for (const {id, steamid} of matches) {
        if (all.checked) selected.set(id, steamid);
        else selected.delete(id);
      }
      filterTargets();
    };
    $('qqTargets').onchange = event => {
      const id = Number(event.target.value);
      if (event.target.checked) selected.set(id, matches.find(item => item.id === id).steamid);
      else selected.delete(id);
      if (only.getAttribute('aria-pressed') === 'true') filterTargets();
      else updateSelection();
    };
    submit(editor, async () => {
      const changes = {name:$('qqGroupName').value.trim()};
      for (const key of Object.keys(types)) changes[key] = editor.elements[key].checked;
      const targets = Array.from(selected, ([id, steamid]) => ({id, steamid}));
      try {
        await write(`/groups/${group.id}`, {...changes, targets}, 'PUT');
      } catch (e) {
        if (e.status !== 409) throw e;
        data = await read('');
        renderGroups();
        group = data.groups.find(item => item.id === group.id);
        if (!group) return show('qqGroups');
        const current = new Map(data.targets.map(item => [item.id, item.steamid]));
        for (const [id, steamid] of selected) {
          if (current.get(id) !== steamid) selected.delete(id);
        }
        only.setAttribute('aria-pressed','false');
        filterTargets();
        targetError.textContent = e.message;
        targetError.hidden = false;
        targetError.scrollIntoView({block:'center'});
        return;
      }
      Object.assign(group, changes, {target_ids:targets.map(item => item.id)});
      renderGroups();
      show('qqGroups');
    });
    const remove = $('qqRemove'), error = remove.querySelector('[role=alert]');
    $('qqUnbind').onclick = () => {
      error.textContent = '';
      $('qqRemoveTitle').textContent = `解除「${group.name}」的绑定？`;
      remove.showModal();
    };
    submit($('qqRemoveForm'), async () => {
      await write(`/groups/${group.id}`, undefined, 'DELETE');
      remove.close();
      data.groups = data.groups.filter(item => item.id !== group.id);
      renderGroups();
      show('qqGroups');
    }, error);

    const filter = $('qqGroupFilter');
    let page = 1;
    function historyView(id) {
      show('qqRecords');
      filter.replaceChildren(new Option('全部群',''));
      for (const item of data.groups) filter.add(new Option(item.name,item.id));
      filter.value = id || '';
      records(1);
    }
    function record(item) {
      const time = item.sent_at || item.created_at;
      const status = statuses[item.status];
      return `<article>
        <span class="qq-sender">${esc(item.group_name)}</span>
        <p class="qq-content">${esc(item.content)}</p>
        <div class="qq-result${item.status === 'failed' ? ' qq-attention' : ''}">
          ${item.kind === 'test' ? '测试 · ' : ''}${status}
          <time datetime="${esc(time)}" title="${item.sent_at ? '发送时间' : '创建时间'}">${esc(fmt(time))}</time>
        </div>
        ${item.error ? `<p class="qq-error">${esc(item.error)}</p>` : ''}
      </article>`;
    }
    async function records(next, polling=false) {
      clearTimeout(recordTimer);
      const id = ++requestId;
      const query = new URLSearchParams({page:next});
      if (filter.value) query.set('group_id', filter.value);
      if (!polling) {
        $('qqMessages').textContent = '正在读取…';
        $('qqPager').hidden = true;
      }
      try {
        const result = await read('/deliveries?' + query);
        if (id !== requestId) return;
        const {items, total, page_size} = result;
        page = result.page;
        const pages = Math.ceil(total / page_size);
        $('qqMessages').innerHTML = items.map(record).join('') || '<p class="empty">暂无发送记录</p>';
        $('qqPager').hidden = pages < 2;
        $('qqPage').textContent = `${page} / ${pages}`;
        $('qqPrev').disabled = page <= 1;
        $('qqNext').disabled = page >= pages;
        if (items.some(item => ['pending','sending'].includes(item.status))) {
          recordTimer = setTimeout(() => records(page, true), 3000);
        }
      } catch (e) {
        if (id !== requestId) return;
        $('qqMessages').textContent = e.message;
        $('qqPager').hidden = true;
        page = next;
      }
    }
    $('qqHistory').onclick = () => historyView();
    filter.onchange = () => records(1);
    $('qqRefresh').onclick = () => records(page);
    $('qqPrev').onclick = () => records(page-1);
    $('qqNext').onclick = () => records(page+1);
    return refresh();
  }
  window.AdminQQ = {load};
})();
