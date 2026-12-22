/* 全部、指定客户、我的仓库采用相同列和操作。列表不推断数据范围或扫描权限。 */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const number = v => Number.isInteger(v) ? v.toLocaleString('zh-CN') : '—';
  const periods = [['1', '1日内新增'], ['7', '7日内新增']];

  function bind(options) {
    const {api, state, esc, fmt, cardTime, consoleUrl, appUrl, pathFor, navigate, params,
      resetPage, adminLink, toast} = options;
    const all = {prefix: 'adminTarget', root: $('adminTargets')};
    const mine = {prefix: 'monitor', root: $('monitorList')};
    const scopes = [all, mine];
    const icon = id => `<svg class="ui-icon" aria-hidden="true"><use href="${esc(appUrl('static/ui/reicon.svg'))}#${id}"></use></svg>`;
    const scans = WarehouseScans.bind(options);
    const actions = WarehouseActions.bind({...options, scans, changed: clearSelection});
    let current, generation = 0, rows = [], tags = [], selected = new Map(), signature;
    const writable = () => !['expired', 'grace'].includes(state.user.entitlement?.status);
    const privileged = () => Boolean(state.user.can_view_inventory_diagnostics);
    const group = admin => admin ? all : mine;

    function setTag(select, value, choices) {
      select.replaceChildren(new Option('全部标签', ''));
      const values = new Set(choices);
      if (value) values.add(value);
      for (const t of values) select.add(new Option(t, t));
      select.value = value;
    }

    for (const scope of scopes) {
      const {prefix, root} = scope;
      scope.filter = $(prefix + 'Filter');
      scope.tag = $(prefix + 'Tag');
      scope.order = $(prefix + 'Order');
      scope.bulk = $(prefix + 'Bulk');
      scope.filter.value = params.get('warehouse_filter') || '';
      if (scope === mine) scope.order.value = params.get('order') === 'recent_scan' ? 'recent_scan' : 'newest';
      setTag(scope.tag, params.get('tag') || '', []);
      scope.filter.onchange = scope.tag.onchange = () => resetPage(scope === all);
      if (scope === mine) scope.order.onchange = () => resetPage(false);
      scope.bulk.onclick = e => {
        const cmd = e.target.closest('[data-action]')?.dataset.action;
        if (cmd === 'clear') clearSelection();
        if (cmd === 'manage') manage([...selected.values()]);
        if (cmd === 'plan' && privileged()) scans.open([...selected.values()]);
      };
      root.onchange = e => {
        const box = e.target;
        if (!box.matches('[data-pick]')) return;
        const items = box.dataset.pick === 'page' ? rows : rows.filter(x => x.id === Number(box.dataset.pick));
        if (box.checked && selected.size + items.filter(x => !selected.has(x.id)).length > 500) {
          toast('单次最多选择 500 个仓库', false);
        } else {
          for (const row of items) box.checked ? selected.set(row.id, row) : selected.delete(row.id);
        }
        syncSelection();
      };
      root.onclick = e => {
        const open = e.target.closest('.target-open,.card-open');
        if (open) {
          if (e.button || e.ctrlKey || e.shiftKey || e.metaKey || e.altKey) return;
          const id = Number(open.dataset.id);
          e.preventDefault();
          navigate(pathFor(id, scope === all), id);
          return;
        }
        const button = e.target.closest('[data-action]');
        if (!button) return;
        const row = rows.find(x => x.id === Number(button.closest('article').dataset.target));
        if (!row) return;
        const cmd = button.dataset.action;
        if (cmd === 'manage') manage([row]);
        if (cmd === 'remark') options.remark(row.id, row.steamid, scope === all ? row.my_remark : row.remark);
        if (cmd === 'subscribe' && privileged()) actions.join([row]);
        if (cmd === 'plan' && privileged()) scans.open([row]);
        if (cmd === 'results' && privileged()) scans.history(row);
      };
    }

    function manage(selectedRows) {
      actions.open(selectedRows, {admin: current === all, privileged: privileged(), tags});
    }

    function clearSelection() {
      selected.clear();
      if (current) syncSelection();
    }

    function syncSelection() {
      const {bulk, root} = current;
      bulk.hidden = !selected.size;
      bulk.querySelector('[data-count]').textContent = `已选 ${selected.size} 个`;
      bulk.querySelector('[data-action=plan]').hidden = !privileged();
      const page = root.querySelector('[data-pick=page]');
      const boxes = [...root.querySelectorAll('[data-pick]:not([data-pick=page])')];
      for (const input of boxes) {
        input.checked = selected.has(Number(input.dataset.pick));
        input.closest('article').classList.toggle('is-selected', input.checked);
      }
      if (page) {
        page.checked = boxes.length > 0 && boxes.every(x => x.checked);
        page.indeterminate = !page.checked && boxes.some(x => x.checked);
      }
    }

    function fields(query, admin) {
      const {filter, tag, order} = group(admin);
      if (filter.value && (filter.value !== 'attention' || writable())) query.set('warehouse_filter', filter.value);
      if (tag.value) query.set('tag', tag.value);
      if (!admin && order.value === 'recent_scan' && writable()) query.set('order', order.value);
    }

    function resetFilters() {
      mine.tag.value = mine.filter.value = '';
      mine.order.value = 'newest';
      clearSelection();
    }

    async function loadTags(scope, serial, initialRows) {
      const args = new URLSearchParams({scope: scope === all ? 'all' : 'mine'});
      if (scope === all && state.adminSubscriber !== null) args.set('subscriber_id', state.adminSubscriber);
      let choices;
      try {
        choices = (await api('api/warehouse/tags?' + args)).tags;
      } catch {
        choices = [...new Set(initialRows.flatMap(x => x.marks.tags))].sort();
      }
      if (generation !== serial) return;
      tags = choices;
      setTag(scope.tag, scope.tag.value, tags);
    }

    function head() {
      return `<div class="warehouse-head warehouse-columns">
        <input type="checkbox" data-pick="page" aria-label="选择本页仓库" ${writable() ? '' : 'disabled'}>
        <span>仓库</span><span class="warehouse-locked">${icon('lock')}黄锁</span>
        <span>完整库存</span><span>1 日新增</span><span>7 日新增</span>
        ${privileged() ? '<span>扫描频率</span>' : ''}<span></span>
      </div>`;
    }

    function identity(row, admin) {
      const name = esc(row.name);
      const href = esc(consoleUrl(pathFor(row.id, admin)));
      const link = admin ? adminLink(row.id, href, name) :
        `<a class="card-open" href="${href}" data-id="${row.id}" aria-label="查看${name}的库存">${name}</a>`;
      const attributes = [];
      if (row.marks.pinned) attributes.push('置顶');
      attributes.push(...row.marks.tags.map(esc));
      if (privileged() && row.scan_label && row.scan_status !== 'ready') attributes.push(esc(row.scan_label));
      const nickname = row.persona_name && row.persona_name !== row.name ? row.persona_name : '';
      const details = [nickname, row.name === row.steamid ? '' : row.steamid].filter(Boolean).map(esc).join(' · ');
      const sorted = admin && state.adminOrder === 'recent_scan';
      const clock = privileged() ? 'last_scan_at' : 'last_success_at';
      return `<div class="target-identity">
        <h4 id="warehouse-name-${row.id}">${row.marks.favorite ? icon('star') : ''}${link}</h4>
        ${details ? `<div class="target-steamid">${details}</div>` : ''}
        ${attributes.length ? `<div class="warehouse-attributes">${attributes.join(' · ')}</div>` : ''}
        ${sorted ? `<div class="target-sorted-time">${privileged() ? '上次扫描' : '最近成功扫描'} ${cardTime(row[clock]) || '—'}</div>` : ''}
      </div>`;
    }

    function aliases(row) {
      const remarks = row.remarks || [];
      const q = state.adminTargetQuery.trim().toLocaleLowerCase();
      const match = q && remarks.find(r => r.remark !== row.name && r.remark.toLocaleLowerCase().includes(q));
      const list = remarks.map(r => `<div><dt>${esc(r.username)}</dt><dd>${esc(r.remark)}</dd></div>`).join('');
      if (!remarks.length) return `<span class="target-subs">${row.subscriber_count} 人订阅</span>`;
      return `<details class="target-aliases"><summary>${row.subscriber_count} 人订阅 · ${remarks.length} 条备注</summary><dl>${list}</dl></details>
        ${match ? `<span class="target-match">匹配备注：${esc(match.remark)}</span>` : ''}`;
    }

    function rowHtml(row, admin) {
      const locked = row.inventory_sections?.protected || {};
      const other = row.inventory_sections?.other || {};
      const name = esc(row.name), id = row.id;
      const subscribed = !admin || row.mine;
      const quick = subscribed ? `<button class="remark-edit" type="button" data-action="remark" data-id="${id}"
        aria-label="修改${name}的个人备注" title="编辑我的备注">${icon('edit')}</button>` :
        privileged() ? `<button type="button" data-action="subscribe" aria-label="将${name}加入我的监控" title="加入我的监控">${icon('plus')}</button>` : '';
      const focus = new URLSearchParams({focus_account: id, group: 'accounts', scope: admin ? 'all' : 'mine'});
      const extras = admin ? aliases(row) :
        `<a class="card-round" href="${esc(consoleUrl('dashboard') + '?' + focus)}">本轮新增</a>
         <span>其他可见 ${number(other.total_items)} 件 ${cardTime(other.updated_at)}</span>`;
      return `<article class="warehouse-row warehouse-columns" data-target="${id}" aria-labelledby="warehouse-name-${id}">
        <input type="checkbox" data-pick="${id}" aria-label="选择${name}" ${writable() ? '' : 'disabled'}>
        ${identity(row, admin)}
        <div class="warehouse-count warehouse-locked" data-metric="protected">
          <span>黄锁</span><strong>${number(locked.total_items)}</strong>${cardTime(locked.updated_at)}
        </div>
        <div class="warehouse-count" data-metric="stock">
          <span>完整库存</span><strong>${number(row.total_items)}</strong>${cardTime(row.last_complete_snapshot_at)}
        </div>
        ${periods.map(([days, title]) => {
          const n = row.protected_additions?.[days];
          return `<button class="growth-window" type="button" data-growth-days="${days}" aria-label="${title} ${number(n)}"
            aria-expanded="false" aria-controls="warehouse-growth-${id}">
            <span>${days} 日新增</span><b>${n == null ? '—' : '+' + number(n)}</b></button>`;
        }).join('')}
        ${privileged() ? `<div class="warehouse-schedule">
          <button type="button" data-action="plan" aria-label="设置${name}的扫描频率">设置频率</button>
          <button type="button" data-action="results" hidden></button><span data-next></span>
        </div>` : ''}
        <div class="warehouse-tools" ${writable() ? '' : 'hidden'}>
          ${quick}<button type="button" data-action="manage" aria-label="管理${name}" title="管理仓库">${icon('settings')}</button>
        </div>
        <div class="warehouse-row-meta">${extras}</div>
        <div class="target-growth-detail" aria-label="加仓物品" aria-live="polite" id="warehouse-growth-${id}" hidden></div>
      </article>`;
    }

    function render(data, admin, empty = '') {
      current = group(admin);
      const {root, filter, order} = current;
      const signatureNow = [state.user.id, admin, state.adminSubscriber, state.adminFailedBatch, admin ? state.adminTargetQuery :
        $('monitorSearch').value, filter.value, current.tag.value, order.value].join('\n');
      if (signature !== signatureNow) selected.clear();
      signature = signatureNow;
      rows = data.items.map(x => ({...x, name: admin ? x.label : x.remark || x.persona_name || x.steamid,
        marks: x.marks || {tags: [], pinned: false, favorite: false}}));
      for (const row of rows) if (selected.has(row.id)) selected.set(row.id, row);
      filter.querySelector('[value=attention]').disabled = !writable();
      if (!admin) {
        order.querySelector('[value=recent_scan]').disabled = !writable();
        $('warehouseAdd').disabled = !data.entitlement.can_add_monitor;
      }
      if (!writable()) {
        if (filter.value === 'attention') filter.value = '';
        order.value = 'newest';
      }
      root.classList.toggle('has-plans', privileged());
      root.innerHTML = rows.length ? head() + rows.map(row => rowHtml(row, admin)).join('') : empty;
      if (!rows.length && (current.filter.value || current.tag.value)) {
        const reset = document.createElement('button');
        reset.type = 'button';
        reset.className = 'ghost';
        reset.textContent = '清除筛选';
        reset.onclick = () => {
          current.filter.value = current.tag.value = '';
          resetPage(admin);
        };
        root.replaceChildren(reset);
      }
      syncSelection();
      tags = [...new Set(rows.flatMap(x => x.marks.tags))];
      loadTags(current, ++generation, rows);
      if (privileged()) scans.hydrate(root, rows);
      AdminTargetGrowth.attach(root.querySelectorAll('article'), {
        read: api, fmt, esc, personal: !admin, detailPath: id => consoleUrl(pathFor(id, admin)),
        navigate(id, name, progress) {
          const filters = new URLSearchParams({protected: '1', item: name});
          navigate(pathFor(id, admin) + '&' + filters, id, progress);
        },
      });
    }

    function showAdd(visible) {
      $('subscriptionTools').classList.toggle('hidden', !visible);
      $('warehouseAdd').setAttribute('aria-expanded', String(visible));
      if (visible) $('steamid').focus();
    }
    $('warehouseAdd').onclick = () => showAdd($('subscriptionTools').classList.contains('hidden'));
    $('cancelWarehouseAdd').onclick = () => { showAdd(false); $('warehouseAdd').focus(); };

    function addDetailControls(target) {
      if (!privileged()) return;
      const parent = document.querySelector('#detailView .detail-actions');
      if (parent.querySelector('[data-extra-history]')) return;
      const row = {...target, name: target.remark || target.persona_name || target.steamid};
      const history = document.createElement('button'), plan = document.createElement('button');
      history.type = plan.type = 'button';
      history.className = plan.className = 'ghost';
      history.dataset.extraHistory = '';
      history.textContent = '加扫记录';
      plan.textContent = '扫描频率';
      history.onclick = () => scans.history(row);
      plan.onclick = () => scans.open([row]);
      parent.append(history, plan);
    }

    return {render, fields, showAdd, resetFilters, addDetailControls};
  }
  window.WarehouseList = {bind};
})();
