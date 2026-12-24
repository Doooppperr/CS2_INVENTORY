/* A saved scan can be opened in place, with the same item filters as live inventory. */
(() => {
  'use strict';
  const select = document.getElementById('inventoryRound');
  const stamp = document.getElementById('detailTime');
  let previousRows;
  function render(rows, snapshot, open, isInventory) {
    const enabled = isInventory && rows.some(row => row.source === 'extra');
    select.hidden = !enabled;
    stamp.hidden = enabled;
    if (!enabled) return;
    if (previousRows !== rows) {
      previousRows = rows;
      select.replaceChildren(...rows.map((row, index) => {
        const time = row.scanned_at.slice(0, 19).replace('T', ' ');
        const label = row.source === 'extra' ? '加扫' : '常规';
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

  // Check only the latest success while the user is reading current inventory.
  // No new scan is requested, and manual history/compare choices stay put.
  function watch(state, api, refresh) {
    let pending = false;
    const reading = () => !document.hidden && state.currentView === 'detail'
      && !state.historicalDetail && state.user?.can_view_inventory_diagnostics
      && !document.getElementById('detailInventory').classList.contains('hidden');
    async function check() {
      const detail = state.detail;
      if (pending || !detail || !reading()) return;
      pending = true;
      try {
        const data = await api('api/admin/scan-plans?target_ids=' + state.currentTarget);
        const latest = data.plans?.[0]?.latest_success;
        if (latest && detail === state.detail && reading()
            && (detail.timeline || []).find(r => r.source === 'extra')?.ref !== 'a:' + latest.id) {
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

  // A purchase of an item already held can appear in both the asset and quantity diffs.
  function changes(diff) {
    const quantities = new Map((diff.changed || []).map(row => [row.name, row]));
    const result = [];
    for (const [group, label, sign] of [['added', '新增', '+'], ['removed', '移除', '−'],
                                         ['reappeared', '再次出现', '+']]) {
      for (const row of diff[group] || []) {
        const change = quantities.get(row.name);
        const same = change && change.after - change.before === row.count && sign === '+';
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

  window.WarehouseRounds = {render, watch, changes};
})();
