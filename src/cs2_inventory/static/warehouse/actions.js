/* 仓库管理与批量操作。只写入当前账号的订阅、备注和偏好。 */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const action = (id, label) => `<button type="button" class="ghost" data-action="${id}">${label}</button>`;

  function bind({api, esc, toast, refresh, remark, scans, changed}) {
    const dialog = $('warehouseManage'), tagField = $('warehouseTagInput');
    const actionBar = $('warehouseManageActions'), status = $('warehouseManageStatus');
    let rows, admin, privileged, saving = false;

    async function mutate(path, method, data, success, close = true) {
      if (saving) return;
      saving = true;
      const inDialog = dialog.open;
      const controls = [...dialog.querySelectorAll('input,button')];
      if (inDialog) {
        status.textContent = '正在保存…';
        controls.forEach(b => { b.disabled = true; });
      }
      try {
        const result = await api(path, {method, body: data && JSON.stringify(data)});
        if (inDialog && close) dialog.close();
        toast(typeof success === 'function' ? success(result) : success);
        changed();
        await refresh();
      } catch (error) {
        if (dialog.open && inDialog) status.textContent = error.message;
        else toast(error.message, false);
      } finally {
        controls.forEach(b => { b.disabled = false; });
        saving = false;
      }
    }

    function join(selected) {
      return mutate('api/warehouse/subscriptions', 'POST',
        {target_ids: selected.map(x => x.id)}, result => `已加入我的监控 · ${result.added} 个仓库`);
    }
    const mark = (kind, enabled, label) => mutate('api/warehouse/marks', 'PATCH',
      {target_ids: rows.map(x => x.id), kind, enabled, label}, '仓库已更新');

    function open(selected, opts) {
      if (!selected.length || saving) return;
      rows = selected;
      admin = opts.admin;
      privileged = opts.privileged;
      const single = rows.length === 1 ? rows[0] : null;
      const canMark = !admin || privileged || rows.every(x => x.mine);
      $('warehouseManageHeading').textContent = single ? single.name : `已选 ${rows.length} 个仓库`;
      const tools = [];
      if (admin && privileged && rows.some(x => !x.mine)) tools.push(action('subscribe', '加入我的监控'));
      if (single && (!admin || single.mine)) tools.push(action('remark', '编辑我的备注'));
      $('warehouseTagForm').hidden = !canMark;
      if (canMark) {
        for (const [key, label] of [['pinned', '置顶'], ['favorite', '收藏']]) {
          const all = rows.every(x => x.marks[key]);
          tools.push(action(key, (all ? '取消' : '') + label));
        }
      }
      if (privileged) {
        tools.push(action('plan', '扫描频率'));
        if (single) tools.push(action('results', '加扫记录'), action('scan', '立即扫描'));
      }
      actionBar.innerHTML = tools.join('');
      actionBar.hidden = !tools.length;
      $('warehouseRemoval').innerHTML = single ? action('remove', admin ? '删除全站目标' : '取消监控') : '';
      tagField.value = '';
      const labels = [...new Set(rows.flatMap(x => x.marks.tags))].sort();
      $('warehouseCurrentTags').innerHTML = labels.map(tag =>
        `<button class="ghost" type="button" data-action="untag" data-tag="${esc(tag)}"
           aria-label="移除标签 ${esc(tag)}">${esc(tag)}<span>移除</span></button>`).join('');
      $('warehouseTagNames').replaceChildren(...opts.tags.map(label => new Option(label, label)));
      status.textContent = '';
      dialog.showModal();
    }

    dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
    dialog.onclick = event => {
      const b = event.target.closest('[data-action]');
      if (!b || saving) return;
      const row = rows[0], key = b.dataset.action;
      if (key === 'close') dialog.close();
      if (key === 'subscribe' && privileged) join(rows);
      if (key === 'remark') {
        dialog.close();
        remark(row.id, row.steamid, admin ? row.my_remark : row.remark);
      }
      if (key === 'pinned' || key === 'favorite') mark(key, !rows.every(x => x.marks[key]));
      if (key === 'untag') mark('tag', false, b.dataset.tag);
      if (key === 'plan' && privileged) {
        dialog.close();
        scans.open(rows);
      }
      if (key === 'results' && privileged) {
        dialog.close();
        scans.history(row);
      }
      if (key === 'scan' && privileged) {
        mutate(`api/admin/scan-plans/${row.id}/run-now`, 'POST', null, '已提交单次加扫');
      }
      if (key === 'remove') {
        const question = admin ? `删除「${row.name}」及其全部订阅和快照？` : `取消监控「${row.name}」？`;
        if (confirm(question)) {
          mutate(`api/${admin ? 'admin/targets' : 'monitors'}/${row.id}`, 'DELETE',
            null, admin ? '监控目标已删除' : '已取消监控');
        }
      }
    };
    $('warehouseTagForm').onsubmit = event => {
      event.preventDefault();
      const label = tagField.value.trim();
      if (label) mark('tag', true, label);
      else tagField.focus();
    };
    return {open, join};
  }

  window.WarehouseActions = {bind};
})();
