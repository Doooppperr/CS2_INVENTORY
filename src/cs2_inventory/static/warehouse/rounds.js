/* A saved scan can be opened in place, with the same item filters as live inventory. */
(() => {
  'use strict';
  const select = document.getElementById('inventoryRound');
  const stamp = document.getElementById('detailTime');
  const sourceLabel = row => row.scan_source === 'initial' ? '首扫'
    : row.source === 'extra' ? '加扫' : row.scan_source === 'scheduled' ? '定时' : '常规';
  const initialLabel = status => ({
    queued: '首扫排队中', running: '首次扫描中', failed: '首扫失败', cancelled: '首扫已取消',
  })[status] || '';

  // 只使用服务器已经按本人可见范围计算的状态。上一轮的件数和时间仍可查。
  function scanNotice(row) {
    const first = initialLabel(row.initial_scan_status);
    if (first && row.initial_scan_status !== 'failed') return first;
    if (row.updating) return '扫描中';
    const notice = row.inventory_notice || row.scan_status;
    if (notice === 'private') return '库存未公开';
    return first || (notice === 'failed' ? '本轮扫描失败' : '');
  }

  // 只观察本人的首次任务。切换到后台时停止读取，任务结束后合并刷新一次列表。
  function trackInitial({read, active, update, refresh}) {
    const pending = new Map();
    let timer, checking = false, interval = 2500, needsRefresh = false;
    function schedule(delay = interval) {
      clearTimeout(timer);
      timer = undefined;
      if (!checking && (pending.size || needsRefresh) && active() && !document.hidden) {
        timer = setTimeout(check, delay);
      }
    }
    function add(jobId, item) {
      if (!jobId || !item) return;
      // 退订再加时，仓库编号可能沿用，只有新订阅的任务可以更新这一行。
      if (pending.get(item.id)?.jobId !== jobId) {
        pending.set(item.id, {jobId, status: item.initial_scan_status || 'queued'});
      }
      if (timer === undefined) schedule();
    }
    async function check() {
      timer = undefined;
      if (checking || document.hidden || !active()) return;
      checking = true;
      let interrupted = false;
      try {
        await Promise.all([...pending].map(async ([id, record]) => {
          let status;
          try {
            status = (await read('api/jobs/' + encodeURIComponent(record.jobId), {cache:'no-store'})).status;
          } catch (error) {
            if (![401, 403, 404, 410].includes(error.status)) { interrupted = true; return; }
            status = 'unavailable';
          }
          if (pending.get(id) !== record) return;
          if (status !== 'queued' && status !== 'running') {
            pending.delete(id);
            needsRefresh = true;
          }
          if (record.status !== status && active()) {
            record.status = status;
            update(id, status);
          }
        }));
        if (needsRefresh && active() && !document.hidden) {
          await refresh();
          needsRefresh = false;
        }
      } catch {
        interrupted = true;
      } finally {
        checking = false;
        interval = interrupted ? Math.min(30000, interval * 2) : 2500;
        schedule();
      }
    }
    document.addEventListener('visibilitychange', () => schedule(0));
    window.addEventListener('pageshow', e => { if (e.persisted) schedule(0); });
    return add;
  }

  let previousRows;
  function render(rows, snapshot, open, isInventory) {
    const enabled = isInventory && (rows.length > 1 || rows.some(row => row.source === 'extra' || row.scan_source === 'initial'));
    select.hidden = !enabled;
    select.disabled = rows.length < 2;
    stamp.hidden = enabled;
    if (!enabled) return;
    if (previousRows !== rows) {
      previousRows = rows;
      select.replaceChildren(...rows.map((row, index) => {
        const time = row.scanned_at.slice(0, 19).replace('T', ' ');
        const label = sourceLabel(row);
        const option = new Option(time + ' · ' + label, index ? row.ref : '');
        option.title = row.total_items + ' 件';
        return option;
      }));
    }
    const saved = snapshot && rows.find(row => row.id === snapshot.id);
    if (snapshot && !saved) {
      select.hidden = true;
      stamp.hidden = false;
      return;
    }
    const value = saved && saved !== rows[0] ? saved.ref : '';
    select.value = value;
    select.onchange = async () => {
      const ref = select.value;
      const shown = await open(ref);
      if (!shown && select.value === ref) select.value = value;
    };
  }

  // Check visible saved inventory while the user is reading the latest round.
  // No new scan is requested, and manual history/compare choices stay put.
  function watch(state, api, refresh) {
    let pending = false;
    const reading = () => !document.hidden && state.currentView === 'detail'
      && !state.historicalDetail && !state.detail?.monitor?.updating
      && !document.getElementById('detailInventory').classList.contains('hidden');
    async function check() {
      const detail = state.detail;
      if (pending || !detail || !reading()) return;
      pending = true;
      try {
        const data = await api('api/monitors/' + state.currentTarget + '/revision');
        if (detail === state.detail && reading() && data.revision !== detail.revision) {
          await refresh(state.currentTarget);
        }
      } catch { /* A transient refresh error leaves the open scan intact. */ }
      finally { pending = false; }
    }
    document.addEventListener('visibilitychange', check);
    window.addEventListener('pageshow', event => { if (event.persisted) check(); });
    setInterval(check, 60000);
    return check;
  }

  // 仅在同一次完整扫描中合并同名物品。异步更新的两个分区各自保留数量和时间。
  function visibleInventory(data, {matches, only, sort, limit}) {
    const sections = data.inventory_sections;
    const combined = Boolean(data.sections_same_complete_round || !sections);
    let groups;
    if (combined) {
      const byName = new Map();
      const items = sections ? Object.values(sections).flatMap(part => part.items || []) : data.items || [];
      for (const item of items) {
        if (!matches(item.name)) continue;
        const row = byName.get(item.name) || {name:item.name, total:0, locked:0};
        row.total += item.count;
        if (item.is_trade_protected) row.locked += item.count;
        byName.set(item.name, row);
      }
      groups = [{id:'inventory', items:[...byName.values()].filter(row => !only || row.locked > 0),
        known:sections ? sections.protected?.total_items != null : data.total_items != null}];
    } else {
      groups = (only ? ['protected'] : ['protected','other']).map(id => {
        const part = sections[id] || {};
        const items = (part.items || []).filter(row => matches(row.name)).map(row =>
          ({name:row.name, total:row.count, locked:id === 'protected' ? row.count : 0}));
        return {id, items, known:part.total_items != null, updated:part.updated_at};
      });
    }
    const byName = (a,b) => a.name.localeCompare(b.name,'zh-CN');
    const quantity = row => only ? row.locked : row.total;
    let count = 0, shown = 0, units = 0;
    for (const group of groups) {
      group.items.sort((a,b) => {
        if (sort === 'count') return quantity(b) - quantity(a) || byName(a,b);
        if (sort === 'name') return byName(a,b);
        return Number(b.locked > 0) - Number(a.locked > 0) || byName(a,b);
      });
      count += group.items.length;
      for (const item of group.items) units += quantity(item);
      group.items = group.items.slice(0, limit);
      shown += group.items.length;
    }
    return {count, shown, units, groups};
  }

  // 一次增减可同时出现在逐件变化和同名数量变化中。
  function changes(diff) {
    const quantities = new Map((diff.changed || []).map(row => [row.name, row]));
    const result = [];
    for (const [group, label, sign] of [['added', '新增', '+'], ['removed', '移除', '−'],
                                         ['reappeared', '再次出现', '+']]) {
      for (const row of diff[group] || []) {
        const change = quantities.get(row.name);
        const same = change && change.after - change.before === (sign === '+' ? row.count : -row.count);
        const units = same ? `${change.before} → ${change.after} 件` : `${sign}${row.count} 件`;
        if (same) quantities.delete(row.name);
        result.push({name: row.name, l: label, v: units});
      }
    }
    for (const row of quantities.values()) {
      result.push({name: row.name, l: '数量', v: `${row.before} → ${row.after} 件`});
    }
    return result;
  }

  window.WarehouseRounds = {render, watch, changes, sourceLabel, initialLabel, scanNotice, trackInitial, visibleInventory};
})();
