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

  function bind({api, esc, toast, refresh}) {
    const dialog = $('warehouseScan'), form = $('scanPlanForm'), save = $('scanSave');
    const mode = $('scanMode'), interval = $('scanInterval'), times = $('scanTimes');
    const duration = $('scanDuration'), status = $('scanPlanStatus');
    const results = $('warehouseResults'), resultTime = $('warehouseResultTime');
    const resultQuery = $('warehouseResultQuery'), resultLocked = $('warehouseResultLocked');
    const resultSummary = $('warehouseResultSummary'), resultList = $('warehouseResultList');
    const reset = $('warehouseResultReset'), scroll = $('warehouseResultScroll');
    let selection = [], preview, timer, loaded = false, saving = false;
    let planRequest, pendingList, resultRequest, currentRun, items = [], shown = 80;

    const post = (path, body, signal) => api(path, {method: 'POST', body: JSON.stringify(body), signal});
    const fetchPlans = (ids, {signal} = {}) =>
      api(`${base}?target_ids=${ids.join(',')}`, {signal});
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
      const q = resultQuery.value.trim(), only = resultLocked.checked;
      const matches = window.InventoryItemSearch.compile(q);
      // 先按单件的显示名、市场名匹配，再汇总同名同保护状态的数量。
      const grouped = new Map();
      for (const asset of items) {
        const name = asset.name || asset.raw_name;
        const locked = Boolean(asset.is_trade_protected);
        if ((only && !locked) || !matches(name, asset.market_name, asset.raw_name)) continue;
        const key = JSON.stringify([name, locked]);
        const item = grouped.get(key) || {name, locked, count: 0};
        item.count += Number(asset.amount ?? 1);
        grouped.set(key, item);
      }
      const accepted = [...grouped.values()].sort((a, b) => Number(b.locked) - Number(a.locked) || b.count - a.count);
      const count = accepted.reduce((sum, x) => sum + x.count, 0);
      const locked = accepted.reduce((sum, x) => sum + (x.locked ? x.count : 0), 0);
      let summary;
      if (!items.length) summary = currentRun.total_items === 0 ? '本次加扫 0 件' : '暂无加扫明细';
      else if (!accepted.length) summary = q ? '没有匹配的饰品' : '本次加扫无黄锁';
      else if (only || locked === count) summary = `黄锁 ${locked} 件`;
      else summary = `${count} 件 · 黄锁 ${locked} 件`;
      resultSummary.textContent = summary + (currentRun.coverage === 'partial' ? ' · 部分库存' : '');
      if (reset) reset.hidden = !q && !only;
      resultList.innerHTML = accepted.slice(0, shown).map(x =>
        `<div class="warehouse-result-row"><span>${esc(x.name)}</span><span>${x.locked && !only ? '黄锁' : ''}</span><b>${x.count} 件</b></div>`
      ).join('');
      $('warehouseResultMore').hidden = accepted.length <= shown;
    }

    function clearResults(message) {
      resultSummary.textContent = message;
      resultList.replaceChildren();
      if (reset) reset.hidden = true;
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
        items = data.items;
        resultQuery.disabled = resultLocked.disabled = false;
        filterResults();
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

    function filterResults() {
      shown = 80;
      renderResults();
      if (scroll) scroll.scrollTop = 0;
    }

    resultTime.onchange = readRun;
    resultQuery.oninput = resultLocked.onchange = filterResults;
    if (reset) reset.onclick = () => {
      const previous = resultQuery.value ? resultQuery : resultLocked;
      resultQuery.value = '';
      resultLocked.checked = false;
      filterResults();
      previous.focus({preventScroll: true});
    };
    $('warehouseResultMore').onclick = () => {
      const previous = scroll?.scrollTop;
      shown += 80;
      renderResults();
      if (scroll) {
        scroll.focus({preventScroll:true});
        scroll.scrollTop = previous;
      }
    };
    results.addEventListener('close', () => {
      pendingList?.abort();
      resultRequest?.abort();
      resultTime.replaceChildren();
      clearResults('');
    });

    function populate(plans, node, item) {
      const plan = plans.get(item.id);
      if (!plan) return;
      const trigger = node.querySelector('[data-action=plan]');
      trigger.textContent = planText(plan);
      trigger.toggleAttribute('data-default', plan.mode === 'default');
      trigger.title = plan.times.length ? `加扫 ${plan.times.join(' · ')}` : '设置扫描频率';
      const latest = plan.latest;
      if (plan.next_scan_at) {
        node.querySelector('[data-next]').textContent = `下次 ${timeText(plan.next_scan_at)}`;
      }
      if (latest) {
        const link = node.querySelector('[data-action=results]');
        link.hidden = false;
        const stamp = timeText(latest.finished_at || latest.started_at || latest.scheduled_at);
        const displayed = node.closest('.warehouse-row').querySelector('.warehouse-row-meta > time')?.dateTime;
        const success = latest.status === 'success';
        const label = success ? '加扫' : latest.status === 'running' ? '加扫中' : '加扫' + (runText[latest.status] || latest.status);
        link.textContent = success && displayed && displayed === latest.finished_at ? '查看加扫记录' : `${label} ${stamp}`;
        link.title = `查看加扫记录 · ${stamp} · ${runText[latest.status] || latest.status}`;
        link.setAttribute('aria-label', `${item.name} · ${link.title}`);
        link.setAttribute('aria-haspopup', 'dialog');
      }
    }

    async function hydrate(root, rows) {
      if (!rows.length) return;
      const nodes = [...root.querySelectorAll('.warehouse-schedule')];
      try {
        const data = await fetchPlans(rows.map(x => x.id));
        const plans = new Map(data.plans.map(p => [p.target_id, p]));
        nodes.forEach((node, index) => { if (node.isConnected) populate(plans, node, rows[index]); });
      } catch {
        for (const node of nodes) {
          const trigger = node.querySelector('[data-action=plan]');
          trigger.removeAttribute('data-default');
          trigger.textContent = '重新读取';
        }
      }
    }

    return {open, history, hydrate};
  }
  window.WarehouseScans = {bind};
})();
