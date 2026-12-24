/* 额外扫描只走专用接口。普通仓库快照、选中状态和加扫结果互相独立。 */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const base = 'api/admin/scan-plans';
  const planText = p => {
    if (p.mode === 'fixed') return `定点加扫 ${p.times.length} 次`;
    if (p.mode !== 'interval') return '基础三轮';
    const m = p.interval_minutes;
    return m % 60 ? `每 ${m} 分钟` : `每 ${m / 60} 小时`;
  };
  const timeText = iso => iso ? iso.slice(5, 16).replace('T', ' ') : '—';
  const runText = {
    queued: '排队中', running: '扫描中', failed: '失败', success: '成功', skipped: '已跳过',
  };

  function bind({api, esc, toast, refresh, cardTime}) {
    const dialog = $('warehouseScan'), form = $('scanPlanForm'), save = $('scanSave');
    const mode = $('scanMode'), interval = $('scanInterval'), times = $('scanTimes');
    const duration = $('scanDuration'), status = $('scanPlanStatus');
    const results = $('warehouseResults'), resultTime = $('warehouseResultTime');
    const resultQuery = $('warehouseResultQuery'), resultLocked = $('warehouseResultLocked');
    const resultSummary = $('warehouseResultSummary'), resultList = $('warehouseResultList');
    let selection = [], preview, timer, loaded = false, saving = false;
    let planRequest, pendingList, resultRequest, currentRun, items = [], shown = 80;

    const post = (path, body, signal) => api(path, {method: 'POST', body: JSON.stringify(body), signal});
    const fetchPlans = (ids, {signal, counts = false} = {}) =>
      api(`${base}?target_ids=${ids.join(',')}${counts ? '&include_counts=1' : ''}`, {signal});
    const pausePreview = () => {
      clearTimeout(timer);
      preview?.abort();
      save.disabled = true;
    };

    function showMetrics(data = {}) {
      const first = data.plans?.[0];
      if (data.base_times) $('scanBaseTimes').textContent = data.base_times.join(' · ');
      $('scanEstimate').textContent = data.plans ? `${data.estimated_extra_24h} 次` : '—';
      $('scanCredits').textContent = data.plans ? `${data.estimated_credits_24h} credits` : '—';
      $('scanNext').textContent = timeText(first?.next_scan_at);
      $('scanExpiryLabel').hidden = $('scanExpiry').hidden = !first?.expires_at;
      $('scanExpiry').textContent = timeText(first?.expires_at);
    }

    function renderMode() {
      const periodic = mode.value === 'interval', fixed = mode.value === 'fixed';
      $('scanIntervalGroup').hidden = interval.disabled = !periodic;
      $('scanTimesGroup').hidden = $('scanTimesGroup').disabled = !fixed;
      $('scanDurationGroup').hidden = duration.disabled = mode.value === 'default' || !mode.value;
    }

    function payload() {
      const data = {target_ids: selection.map(x => x.id), mode: mode.value};
      if (mode.value === 'interval') data.interval_minutes = Number(interval.value);
      if (mode.value === 'fixed') data.times = [...times.querySelectorAll('input')].map(x => x.value);
      if (mode.value !== 'default' && duration.value) {
        data.duration_minutes = duration.value === 'current'
          ? Math.max(1, Math.ceil((Date.parse(duration.dataset.expires) - Date.now()) / 60000))
          : Number(duration.value);
      }
      return data;
    }

    function estimate() {
      pausePreview();
      renderMode();
      status.textContent = '';
      showMetrics();
      if (!loaded || saving || !mode.value || !form.checkValidity()) return;
      const request = preview = new AbortController();
      timer = setTimeout(async () => {
        try {
          const data = await post(base + '/estimate', payload(), request.signal);
          if (request.signal.aborted) return;
          showMetrics(data);
          if (mode.value === 'fixed' && data.plans[0]?.mode === 'default') {
            status.textContent = '所选时间均为基础扫描，请另选加扫时间。';
            return;
          }
          save.disabled = false;
        } catch (error) {
          if (!request.signal.aborted) status.textContent = error.message;
        }
      }, 240);
    }

    function appendTime(value = '') {
      const row = document.createElement('div');
      const time = document.createElement('input');
      time.type = 'time';
      time.required = true;
      time.value = value;
      time.setAttribute('aria-label', '加扫时间');
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'ghost';
      remove.textContent = '移除';
      remove.onclick = () => {
        if (times.children.length === 1) time.value = '';
        else row.remove();
        estimate();
      };
      row.append(time, remove);
      times.append(row);
      return time;
    }

    $('addScanTime').onclick = () => { appendTime().focus(); estimate(); };
    form.addEventListener('input', estimate);
    form.onsubmit = async event => {
      event.preventDefault();
      if (save.disabled || saving || !loaded) return;
      saving = save.disabled = true;
      preview?.abort();
      const body = payload();
      status.textContent = '正在保存…';
      const buttons = [...dialog.querySelectorAll('button,select,input')].filter(b => !b.disabled);
      for (const control of buttons) control.disabled = true;
      try {
        await post(base, body);
        dialog.close();
        toast(`已更新 ${selection.length} 个仓库的扫描计划`);
        await refresh();
      } catch (error) {
        status.textContent = error.message;
        save.disabled = false;
      } finally {
        saving = false;
        for (const control of buttons) control.disabled = false;
      }
    };
    dialog.addEventListener('cancel', e => { if (saving) e.preventDefault(); });
    dialog.addEventListener('close', () => { planRequest?.abort(); pausePreview(); loaded = false; });
    for (const button of document.querySelectorAll('[data-scan-close]')) {
      button.onclick = () => button.closest('dialog').close();
    }

    async function open(rows) {
      if (!rows.length || saving || dialog.open) return;
      selection = rows;
      loaded = false;
      pausePreview();
      const title = rows.length === 1 ? rows[0].name : `${rows.length} 个仓库`;
      $('warehouseScanTitle').textContent = `扫描频率 · ${title}`;
      form.reset();
      duration.querySelector('[value=current]')?.remove();
      mode.querySelector('[value=""]')?.remove();
      mode.disabled = true;
      showMetrics();
      renderMode();
      status.textContent = '正在读取扫描计划…';
      dialog.showModal();
      const request = planRequest = new AbortController();
      try {
        const data = await fetchPlans(rows.map(x => x.id), {signal: request.signal});
        if (request.signal.aborted) return;
        const p = data.plans[0], single = rows.length === 1;
        if (!single) {
          const choose = new Option('选择批量设置', '');
          choose.disabled = true;
          mode.prepend(choose);
        }
        mode.value = single ? p.mode : '';
        interval.value = single ? p.interval_minutes ?? 60 : 60;
        times.replaceChildren();
        for (const t of single && p.times.length ? p.times : ['']) appendTime(t);
        if (single && p.expires_at) {
          duration.dataset.expires = p.expires_at;
          duration.add(new Option(`保持至 ${timeText(p.expires_at)}`, 'current'));
          duration.value = 'current';
        }
        showMetrics(data);
        if (!single) $('scanNext').textContent = '—';
        status.textContent = '';
        mode.disabled = false;
        loaded = true;
        renderMode();
        mode.focus();
      } catch (error) {
        if (!request.signal.aborted) status.textContent = error.message;
      }
    }

    function renderResults() {
      const q = resultQuery.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
      const accepted = items.filter(x => (!resultLocked.checked || x.locked) &&
        q.every(t => x.name.toLocaleLowerCase().includes(t)));
      const count = accepted.reduce((sum, x) => sum + x.count, 0);
      const locked = accepted.reduce((sum, x) => sum + (x.locked ? x.count : 0), 0);
      resultSummary.textContent = `${count} 件 · 黄锁 ${locked} 件${currentRun.coverage === 'partial' ? ' · 部分库存' : ''}`;
      resultList.innerHTML = accepted.slice(0, shown).map(x =>
        `<div class="warehouse-result-row"><span>${esc(x.name)}</span><span>${x.locked ? '黄锁' : ''}</span><b>${x.count}</b></div>`
      ).join('');
      $('warehouseResultMore').hidden = accepted.length <= shown;
    }

    function clearResults(message) {
      resultSummary.textContent = message;
      resultList.replaceChildren();
      $('warehouseResultMore').hidden = true;
      resultQuery.disabled = resultLocked.disabled = true;
      items = [];
    }

    async function readRun() {
      resultRequest?.abort();
      const request = resultRequest = new AbortController();
      clearResults('正在读取…');
      try {
        const data = await api(`${base}/${resultTime.dataset.target}/results/${resultTime.value}`,
          {signal: request.signal});
        if (request.signal.aborted) return;
        currentRun = data.run;
        if (currentRun.status !== 'success') {
          clearResults(currentRun.error || runText[currentRun.status] || '暂无结果');
          return;
        }
        // 扫描响应按资产返回。名称与保护状态相同的资产在界面中合并计数。
        const grouped = new Map();
        for (const asset of data.items) {
          const name = asset.name || asset.raw_name;
          const locked = Boolean(asset.is_trade_protected);
          const key = JSON.stringify([name, locked]);
          const item = grouped.get(key) || {name, locked, count: 0};
          item.count += Number(asset.amount ?? 1);
          grouped.set(key, item);
        }
        items = [...grouped.values()].sort((a, b) => Number(b.locked) - Number(a.locked) || b.count - a.count);
        resultQuery.disabled = resultLocked.disabled = false;
        shown = 80;
        renderResults();
      } catch (error) {
        if (!request.signal.aborted) clearResults(error.message);
      }
    }

    async function history(row) {
      if (results.open) return;
      const request = pendingList = new AbortController();
      $('warehouseResultsTitle').textContent = `加扫记录 · ${row.name}`;
      resultTime.dataset.target = String(row.id);
      resultTime.replaceChildren();
      resultQuery.value = '';
      resultLocked.checked = false;
      resultTime.disabled = true;
      clearResults('正在读取…');
      results.showModal();
      try {
        const data = await api(`${base}/${row.id}/results?limit=100`, {signal: request.signal});
        if (request.signal.aborted) return;
        for (const run of data.results) {
          const stamp = timeText(run.finished_at || run.started_at || run.scheduled_at);
          resultTime.add(new Option(`${stamp} · ${runText[run.status] || run.status}`, run.id));
        }
        if (!data.results.length) return clearResults('暂无加扫记录');
        resultTime.disabled = false;
        await readRun();
      } catch (error) {
        if (!request.signal.aborted) clearResults(error.message);
      }
    }

    resultTime.onchange = readRun;
    resultQuery.oninput = resultLocked.onchange = () => { shown = 80; renderResults(); };
    $('warehouseResultMore').onclick = () => { shown += 80; renderResults(); };
    results.addEventListener('close', () => {
      pendingList?.abort();
      resultRequest?.abort();
      resultTime.replaceChildren();
      clearResults('');
    });

    function showInventory(node, item, run) {
      if (run?.status !== 'success' || run.coverage !== 'complete' ||
          !Number.isInteger(run.total_items) || !Number.isInteger(run.protected_items)) return;
      const stamp = Date.parse(run.finished_at);
      if (!Number.isFinite(stamp)) return;
      const row = node.closest('.warehouse-row');
      const newer = previous => !previous || stamp > Date.parse(previous);
      const time = cardTime(run.finished_at);
      // A partial regular scan may have updated just one section since the extra scan.
      function update(metric, previous, count) {
        if (!newer(previous)) return;
        const cell = row.querySelector(`[data-metric="${metric}"]`);
        cell.querySelector('strong').textContent = count.toLocaleString('zh-CN');
        cell.querySelector('time')?.remove();
        cell.insertAdjacentHTML('beforeend', time);
      }
      update('stock', item.last_complete_snapshot_at, run.total_items);
      update('protected', item.inventory_sections?.protected?.updated_at, run.protected_items);
      const other = row.querySelector('.warehouse-row-meta > .card-round + span');
      if (other && newer(item.inventory_sections?.other?.updated_at)) {
        const count = run.total_items - run.protected_items;
        other.innerHTML = `其他可见 ${count.toLocaleString('zh-CN')} 件 ${time}`;
      }
    }

    function populate(plans, node, item) {
      const plan = plans.get(item.id);
      if (!plan) return;
      const trigger = node.querySelector('[data-action=plan]');
      trigger.textContent = planText(plan);
      trigger.title = plan.times.length ? `加扫 ${plan.times.join(' · ')}` : '设置扫描频率';
      const latest = plan.latest;
      if (plan.next_scan_at) {
        node.querySelector('[data-next]').textContent = `下次 ${timeText(plan.next_scan_at)}`;
      }
      if (latest) {
        const link = node.querySelector('[data-action=results]');
        link.hidden = false;
        const label = latest.status === 'success' ? '上次' : runText[latest.status] || '上次';
        link.textContent = `${label} ${timeText(latest.finished_at || latest.started_at || latest.scheduled_at)}`;
        link.title = '查看加扫记录';
      }
      showInventory(node, item, plan.latest_success);
    }

    async function hydrate(root, rows) {
      if (!rows.length) return;
      const nodes = [...root.querySelectorAll('.warehouse-schedule')];
      try {
        const data = await fetchPlans(rows.map(x => x.id), {counts: true});
        const plans = new Map(data.plans.map(p => [p.target_id, p]));
        nodes.forEach((node, index) => { if (node.isConnected) populate(plans, node, rows[index]); });
      } catch {
        for (const node of nodes) node.querySelector('[data-action=plan]').textContent = '重新读取';
      }
    }

    return {open, history, hydrate};
  }
  window.WarehouseScans = {bind};
})();
