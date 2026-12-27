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
    const onlyLocked = scope => scope.locked.getAttribute('aria-pressed') === 'true';
    const showLocked = (scope, active) => scope.locked.setAttribute('aria-pressed', String(active));
    const canMark = row => writable() && (current === mine || privileged() || row.mine);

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
      scope.summary = $(prefix + 'Summary');
      scope.locked = $(prefix + 'Protected');
      scope.toggle = $(prefix + 'FiltersToggle');
      scope.toggle.onclick = () => {
        scope.toggle.setAttribute('aria-expanded', String(scope.toggle.getAttribute('aria-expanded') !== 'true'));
      };
      const category = params.get('warehouse_filter');
      scope.filter.value = category && category !== 'protected' ? category : '';
      showLocked(scope, category === 'protected' || params.get('protected_only') === '1');
      scope.locked.onclick = () => {
        showLocked(scope, !onlyLocked(scope));
        resetPage(scope === all);
      };
      if (scope === mine) scope.order.value = params.get('order') === 'recent_scan' ? 'recent_scan' : 'newest';
      setTag(scope.tag, params.get('tag') || '', []);
      scope.filter.onchange = scope.tag.onchange = () => {
        resetPage(scope === all);
      };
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
        const items = rows.filter(x=>canMark(x) && (box.dataset.pick === 'page' || x.id === Number(box.dataset.pick)));
        if (box.checked && selected.size + items.filter(x => !selected.has(x.id)).length > 500) {
          toast('单次最多选择 500 个仓库', false);
        } else {
          for (const row of items) box.checked ? selected.set(row.id, row) : selected.delete(row.id);
        }
        syncSelection();
      };
      root.onclick = e => {
        const open = e.target.closest('.target-open,.card-open,.locked-open,.stock-open');
        if (open) {
          if (e.button || e.ctrlKey || e.shiftKey || e.metaKey || e.altKey) return;
          const id = Number(open.dataset.id);
          e.preventDefault();
          const locked = open.classList.contains('locked-open');
          navigate(pathFor(id, scope === all) + (locked ? '&protected=1' : ''), id);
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
      const boxes = [...root.querySelectorAll('[data-pick]:not([data-pick=page]):enabled')];
      for (const input of boxes) {
        input.checked = selected.has(Number(input.dataset.pick));
        input.closest('article').classList.toggle('is-selected', input.checked);
      }
      if (page) {
        page.disabled = !boxes.length;
        page.checked = boxes.length > 0 && boxes.every(x => x.checked);
        page.indeterminate = !page.checked && boxes.some(x => x.checked);
      }
    }

    function fields(query, admin) {
      const scope = group(admin);
      const {filter, tag, order} = scope;
      const category = filter.value !== 'attention' || writable() ? filter.value : '';
      if (category) query.set('warehouse_filter', category);
      if (onlyLocked(scope)) {
        if (category) query.set('protected_only', '1');
        else query.set('warehouse_filter', 'protected');
      }
      if (tag.value) query.set('tag', tag.value);
      if (!admin && order.value === 'recent_scan' && writable()) query.set('order', order.value);
    }

    function resetFilters() {
      mine.tag.value = mine.filter.value = '';
      mine.order.value = 'newest';
      showLocked(mine, false);
      clearSelection();
    }

    // 换查询范围时，旧结果不能再被当作新筛选下的仓库操作。翻页的选择仍由 render 按范围恢复。
    function changingScope(admin) {
      const {root, bulk, summary} = group(admin);
      bulk.hidden = true;
      summary.querySelector('[data-total]').textContent = '—';
      summary.querySelector('[data-coverage]').textContent = '';
      if (admin) return;
      root.inert = true;
      const link = $('monitorLockedLink');
      if (link) {
        link.removeAttribute('href');
        link.onclick = null;
      }
      $('myCount').textContent = state.user.entitlement?.monitor_count ?? '—';
      $('lastScan').parentElement.hidden = true;
      $('monitorMatches').hidden = false;
      $('monitorMatches').textContent = '正在读取…';
      $('monitorRetry').hidden = true;
      $('pageLabel').parentElement.inert = true;
    }

    // 只按实际订阅数切换布局，搜索到一个结果时仍保留原来的工具位置。
    function personalLayout(data) {
      const container = $('monitorView'), query = $('monitorSearch');
      const single = data.entitlement.monitor_count === 1;
      const {root, locked, toggle, filter, tag, order} = mine;
      const link = $('monitorLockedLink'), toggleLabel = toggle.querySelector('span');
      if (!link || !toggleLabel) return; // 旧页面继续使用原工具栏。
      if (single !== container.classList.contains('is-single')) {
        container.classList.toggle('is-single', single);
        const search = query.closest('.warehouse-search');
        if (single) {
          root.after(search);
          search.prepend(locked, toggle);
          const active = query.value || tag.value || filter.value || order.value !== 'newest';
          toggle.setAttribute('aria-expanded', String(Boolean(active)));
        } else {
          $('warehouseAdd').before(locked);
          $('monitorFilters').before(toggle);
          $('inventoryHeading').before(search);
          toggle.setAttribute('aria-expanded', 'false');
        }
        toggle.setAttribute('aria-controls', single ? 'monitorSearch monitorFilters' : 'monitorFilters');
        toggleLabel.textContent = single ? '搜索与筛选' : '筛选';
      }

      const row = single && data.items.length === 1 ? data.items[0] : null;
      const known = Number.isInteger(row?.inventory_sections?.protected?.total_items);
      link.querySelector('span').textContent = known && WarehouseRounds.scanNotice(row) ? '已有黄锁' : '黄锁';
      if (!known) {
        link.removeAttribute('href');
        link.onclick = null;
        return;
      }
      const path = pathFor(row.id, false) + '&protected=1';
      link.href = consoleUrl(path);
      link.onclick = event => {
        if (event.button || event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
        event.preventDefault();
        navigate(path, row.id);
      };
    }

    function renderSummary(data) {
      if (current === mine) personalLayout(data);
      const {summary, filter} = current;
      const stats = data.protected_summary;
      const filtered = filter.value || current.tag.value || current.order.value !== 'newest';
      current.toggle.classList.toggle('has-filter', Boolean(filtered));
      const label = current.toggle.querySelector('span')?.textContent || '筛选';
      current.toggle.setAttribute('aria-label', filtered ? label + '已启用' : label);
      if (!stats) {
        summary.querySelector('[data-total]').textContent = '—';
        summary.querySelector('[data-coverage]').textContent = '';
        return;
      }
      const {accounts, items, observed, total} = stats;
      summary.querySelector('[data-total]').textContent = total && !observed ? '—' : number(items);
      const coverage = [];
      if (observed) coverage.push(`${number(accounts)} 个仓库`);
      if (observed < total) coverage.push(`已扫描 ${number(observed)} / ${number(total)} 个`);
      summary.querySelector('[data-coverage]').textContent = coverage.join(' · ');
    }

    async function loadTags(scope, serial, initialRows) {
      const args = new URLSearchParams({scope: scope === all ? 'all' : 'mine'});
      if (scope === all && privileged() && state.adminSubscriber !== null) args.set('subscriber_id', state.adminSubscriber);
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
        <span>完整库存</span><span>1 日黄锁新增</span><span>7 日黄锁新增</span>
        ${privileged() ? '<span>扫描</span>' : ''}<span></span>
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
      const notice = WarehouseRounds.scanNotice(row);
      const initial = row.initial_scan_status && notice;
      const status = privileged() ? row.scan_label : notice;
      if (!initial && status && row.scan_status !== 'ready') attributes.push(esc(status));
      const nickname = row.persona_name && row.persona_name !== row.name ? row.persona_name : '';
      const details = [nickname, row.name === row.steamid ? '' : row.steamid].filter(Boolean)
        .map(value => `<span>${esc(value)}</span>`).join('');
      const sorted = admin && state.adminOrder === 'recent_scan';
      const clock = privileged() ? 'last_scan_at' : 'last_success_at';
      return `<div class="target-identity">
        <h4 id="warehouse-name-${row.id}">${row.marks.favorite ? icon('star') : ''}${link}
          ${initial ? `<span role="status" data-initial-status>${initial}</span>` : ''}</h4>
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
      const href = esc(consoleUrl(pathFor(id, admin)));
      const subscribed = !admin || row.mine;
      const quick = subscribed ? `<button class="remark-edit" type="button" data-action="remark" data-id="${id}"
        aria-label="修改${name}的个人备注" title="编辑我的备注">${icon('edit')}</button>` :
        privileged() ? `<button type="button" data-action="subscribe" aria-label="将${name}加入我的监控" title="加入我的监控">${icon('plus')}</button>` : '';
      const focus = new URLSearchParams({a_view: 'protected', focus_account: id, group: 'accounts',
        scope: admin ? 'all' : 'mine'});
      const stamps = [locked.updated_at, other.updated_at, row.last_complete_snapshot_at];
      const sameTime = row.sections_same_complete_round && stamps.every(Boolean) &&
        new Set(stamps.map(value => Math.floor(Date.parse(value) / 60000))).size === 1;
      const round = Number.isInteger(locked.total_items)
        ? `<a class="card-round" href="${esc(consoleUrl('dashboard') + '?' + focus)}">本轮新增</a>` : '';
      const visible = Number.isInteger(other.total_items)
        ? `<span>其他可见 ${number(other.total_items)} 件 ${sameTime ? '' : cardTime(other.updated_at)}</span>` : '';
      const commonTime = sameTime ? cardTime(row.last_complete_snapshot_at) : '';
      const meta = admin ? aliases(row) : (round || visible) && `<span class="warehouse-secondary">${round}${visible}</span>`;
      return `<article class="warehouse-row warehouse-columns" data-target="${id}" aria-labelledby="warehouse-name-${id}">
        <input type="checkbox" data-pick="${id}" aria-label="选择${name}" ${canMark(row) ? '' : 'disabled'}>
        ${identity(row, admin)}
        <a class="warehouse-count warehouse-locked locked-open${locked.total_items ? ' has-locked' : ''}" data-metric="protected" data-id="${id}"
           href="${href}&amp;protected=1" aria-label="查看${name}的黄锁物品 ${number(locked.total_items)} 件">
          <span>黄锁</span><strong>${number(locked.total_items)}</strong>${sameTime ? '' : cardTime(locked.updated_at)}
        </a>
        <a class="warehouse-count stock-open" data-metric="stock" data-id="${id}"
           href="${href}" aria-label="查看${name}的完整库存 ${number(row.total_items)} 件">
          <span>完整库存</span><strong>${number(row.total_items)}</strong>${sameTime ? '' : cardTime(row.last_complete_snapshot_at)}
        </a>
        ${periods.map(([days, title]) => {
          const n = row.protected_additions?.[days];
          return `<button class="growth-window" type="button" data-growth-days="${days}" aria-label="${title} ${number(n)}"
            aria-expanded="false" aria-controls="warehouse-growth-${id}">
            <span>${days} 日新增</span><b>${n == null ? '—' : n ? '+' + number(n) : '0'}</b></button>`;
        }).join('')}
        ${privileged() ? `<div class="warehouse-schedule">
          <button type="button" data-action="plan" aria-label="设置${name}的扫描频率">设置频率</button>
          <button type="button" data-action="results" hidden></button><span data-next></span>
        </div>` : ''}
        <div class="warehouse-tools" ${writable() ? '' : 'hidden'}>
          ${quick}<button type="button" data-action="manage" aria-label="管理${name}" title="管理仓库">${icon('settings')}</button>
        </div>
        ${commonTime || meta ? `<div class="warehouse-row-meta">${commonTime}${meta}</div>` : ''}
        <div class="target-growth-detail" aria-label="加仓物品" aria-live="polite" id="warehouse-growth-${id}" hidden></div>
      </article>`;
    }

    function render(data, admin, empty = '') {
      current = group(admin);
      const {root, filter, order} = current;
      if (!admin) {
        root.hidden = root.inert = false;
        $('pageLabel').parentElement.inert = false;
      }
      renderSummary(data);
      const signatureNow = [state.user.id, admin, writable(), privileged(), state.adminSubscriber, state.adminFailedBatch, admin ? state.adminTargetQuery :
        $('monitorSearch').value, filter.value, onlyLocked(current), current.tag.value, order.value].join('\n');
      const sameScope = signature === signatureNow;
      if (!sameScope) selected.clear();
      signature = signatureNow;
      const previousRows = rows;
      rows = data.items.map(x => ({...x, name: admin ? x.label : x.remark || x.persona_name || x.steamid,
        marks: x.marks || {tags: [], pinned: false, favorite: false}}));
      for (const row of rows) if (selected.has(row.id)) selected.set(row.id, row);
      filter.querySelector('[value=attention]').disabled = !writable();
      if (!admin) {
        order.querySelector('[value=recent_scan]').disabled = !writable();
        $('warehouseAdd').disabled = !data.entitlement.can_add_monitor;
        const fresh = data.entitlement.monitor_count === 0 && data.entitlement.can_add_monitor;
        const container = $('monitorView');
        const wasFresh = container.classList.contains('is-new');
        container.classList.toggle('is-new', fresh);
        if (fresh || wasFresh) showAdd(fresh, false);
        if (fresh) empty = '';
      }
      if (!writable()) {
        if (filter.value === 'attention') filter.value = '';
        order.value = 'newest';
      }
      root.classList.toggle('has-plans', privileged());
      const previous = [...root.querySelectorAll('article.warehouse-row')];
      const samePage = sameScope && rows.length && rows.length === previous.length &&
        rows.every((row, i) => row.id === previousRows[i]?.id);
      // 首扫完成只替换发生变化的行，保留其他仓库已展开的明细和键盘焦点。
      const changed = [];
      if (samePage) {
        rows.forEach((row, i) => {
          if (JSON.stringify(row) === JSON.stringify(previousRows[i])) return;
          const old = previous[i], focused = old.contains(document.activeElement);
          old.outerHTML = rowHtml(row, admin);
          const added = root.querySelector(`article[data-target="${row.id}"]`);
          changed.push(added);
          if (focused) added.querySelector('.card-open,.target-open')?.focus({preventScroll:true});
        });
      } else {
        root.innerHTML = rows.length ? head() + rows.map(row => rowHtml(row, admin)).join('') : empty;
        changed.push(...root.querySelectorAll('article'));
      }
      if (!rows.length && (admin || !$('monitorView').classList.contains('is-new')) && (current.filter.value || onlyLocked(current) || current.tag.value)) {
        const title = document.createElement('strong');
        title.textContent = onlyLocked(current) ? '没有含黄锁物品的仓库' : '没有匹配的仓库';
        const reset = document.createElement('button');
        reset.type = 'button';
        reset.className = 'ghost';
        reset.textContent = '清除筛选';
        reset.onclick = () => {
          current.filter.value = current.tag.value = '';
          showLocked(current, false);
          resetPage(admin);
        };
        const container = document.createElement('div');
        container.className = 'empty monitor-empty';
        container.append(title, reset);
        root.replaceChildren(container);
      }
      syncSelection();
      tags = [...new Set(rows.flatMap(x => x.marks.tags))];
      loadTags(current, ++generation, rows);
      if (privileged()) scans.hydrate(root, rows);
      AdminTargetGrowth.attach(changed, {
        read: api, fmt, esc, personal: !admin, detailPath: id => consoleUrl(pathFor(id, admin)),
        navigate(id, name, progress) {
          const filters = new URLSearchParams({protected: '1', item: name});
          navigate(pathFor(id, admin) + '&' + filters, id, progress);
        },
      });
    }

    function showAdd(visible, focus = true) {
      if ($('monitorView').classList.contains('is-new')) visible = true;
      $('subscriptionTools').classList.toggle('hidden', !visible);
      $('warehouseAdd').setAttribute('aria-expanded', String(visible));
      if (visible && focus) $('steamid').focus();
    }
    $('warehouseAdd').onclick = () => showAdd($('subscriptionTools').classList.contains('hidden'));
    $('cancelWarehouseAdd').onclick = () => {
      showAdd(false);
      // 额度用尽时，同一位置显示的仍是账号提示。
      if (!$('steamid').disabled) $('message').textContent = '';
      $('warehouseAdd').focus();
    };
    $('subscriptionTools').addEventListener('keydown', e => {
      if (e.key === 'Escape' && !e.isComposing && !$('monitorView').classList.contains('is-new')) {
        $('cancelWarehouseAdd').click();
      }
    });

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

    return {render, fields, showAdd, resetFilters, addDetailControls, changingScope};
  }
  window.WarehouseList = {bind};
})();
