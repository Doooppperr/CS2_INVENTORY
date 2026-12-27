/* 实际批次与每日计划分开显示。刷新只读取管理状态，不派发任务。 */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const count = value => Number(value).toLocaleString('zh-CN');
  const stamp = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', hourCycle:'h23'
  });
  const time = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', hour:'2-digit', minute:'2-digit', hourCycle:'h23'
  });
  const names = {queued:'已排队', running:'进行中', completed:'已结束',
    completed_with_errors:'有失败项', failed:'失败', cancelled:'已取消'};

  function renderBatch(batch) {
    const state = $('batchState'), note = $('batchUnfinished'), failed = $('batchFailures');
    state.hidden = $('batchTotals').hidden = !batch;
    note.hidden = !batch?.not_run;
    if (!batch) {
      $('batchTimes').textContent = '尚无定时扫描记录。';
      return;
    }
    state.dataset.state = batch.status;
    state.textContent = names[batch.status] || '待确认';
    const times = [];
    const first = batch.started_at || batch.created_at;
    if (first) times.push((batch.started_at ? '开始 ' : '创建 ') + stamp.format(new Date(first)));
    if (batch.finished_at) {
      const sameDay = batch.finished_at.slice(0,10) === first?.slice(0,10);
      times.push('结束 ' + (sameDay ? time : stamp).format(new Date(batch.finished_at)));
    }
    $('batchTimes').textContent = times.join(' · ');
    for (const [id,key] of [['batchTotal','total'],['batchCompleted','completed'],['batchFailed','failed'],['batchPending','remaining_jobs']]) {
      $(id).textContent = count(batch[key]);
    }
    if (batch.not_run) note.textContent = count(batch.not_run) + ' 个目标未执行或未计入结果';
    if (batch.failed) {
      const url = new URL($('overviewTargets').href);
      url.searchParams.set('failed_batch',batch.id);
      failed.href = url.href;
      failed.setAttribute('aria-label', '查看本轮失败的 ' + count(batch.failed) + ' 个目标');
    } else {
      failed.removeAttribute('href');
      failed.removeAttribute('aria-label');
    }
  }

  function diagnostics(s, visible) {
    const box = $('overviewDiagnostics');
    box.hidden = !visible;
    if (!visible) return;
    const q = s.quota, o = s.official_quota;
    const rows = [
      ['今日估算用量 / 参考值', count(q.daily_used) + ' / ' + count(q.daily_budget) + ' credits'],
      ['账期估算余额', count(q.billing_remaining) + ' credits'],
      ['账期起点', stamp.format(new Date(q.billing_period_start)) + ' · ' + (q.billing_period_source === 'provider_subscription' ? '供应商订阅' : '每月 25 日估算')],
      ['预警 / 严重预警线', count(q.warning_reserve) + ' / ' + count(q.critical_reserve) + ' credits'],
      ['单仓每日基础用量', count(q.estimated_scheduled_credits_per_target_day) + ' credits'],
      ['供应商今日 / 本月', o?.payload?.today != null && o?.payload?.month != null
        ? o.payload.today + ' / ' + o.payload.month : '暂无供应商记录'],
      ['监控目标 / 参考值', count(s.targets) + ' / ' + count(s.target_limit)],
      ['已兑换 / 已撤销续期码', count(s.activation_codes.redeemed) + ' / ' + count(s.activation_codes.revoked)],
      ['名称翻译待处理 / 失败', count(s.localization.pending_jobs) + ' / ' + count(s.localization.failed_jobs)]
    ];
    if (o?.checked_at) rows.push(['供应商记录时间', stamp.format(new Date(o.checked_at))]);
    $('quotaState').textContent = {warning:'额度预警',critical:'额度严重预警'}[q.warning_level] || '';
    $('overviewMetrics').replaceChildren(...rows.map(([title,value]) => {
      const item = document.createElement('div'), dt = document.createElement('dt'), dd = document.createElement('dd');
      dt.textContent = title;
      dd.textContent = value;
      item.append(dt,dd);
      return item;
    }));
  }

  let current = 0, timer;
  async function load({read,privileged,active}) {
    const root = $('adminStatus'), feedback = $('overviewFeedback'), message = $('overviewMessage');
    const retry = $('overviewRetry'), refresh = $('refreshBatch'), results = $('overviewResults');
    const request = ++current, fromRetry = document.activeElement === retry;
    clearTimeout(timer);
    root.setAttribute('aria-busy','true');
    refresh.setAttribute('aria-disabled','true');
    retry.disabled = true;
    if (results.hidden) {
      feedback.hidden = false;
      retry.hidden = true;
      message.textContent = '正在读取运行概况…';
    }
    refresh.onclick = retry.onclick = () => {
      if (root.getAttribute('aria-busy') !== 'true') load({read,privileged,active});
    };
    try {
      const s = await read();
      if (request !== current || !active()) return;
      renderBatch(s.latest_daily_batch);
      $('overviewSchedule').textContent = s.scheduled_scan_hours_beijing.map(h => String(h).padStart(2,'0') + ':00').join(' / ');
      $('overviewTargetCount').textContent = count(s.targets);
      $('overviewQueueSummary').hidden = !privileged;
      if (privileged) $('overviewQueue').textContent = count(s.pending_jobs);
      $('overviewCodes').textContent = count(s.activation_codes.unused);
      diagnostics(s,privileged);
      feedback.hidden = true;
      results.hidden = false;
      if (fromRetry && (document.activeElement === document.body || feedback.contains(document.activeElement))) $('batchHeading').focus();
      if (['queued','running'].includes(s.latest_daily_batch?.status)) {
        const update = () => {
          if (request !== current || !active()) return;
          if (document.hidden) timer = setTimeout(update, 15000);
          else load({read,privileged,active});
        };
        timer = setTimeout(update, 15000);
      }
    } catch {
      if (request !== current || !active()) return;
      message.textContent = results.hidden ? '运行概况读取失败。' : '未能刷新，仍显示上次结果';
      feedback.hidden = retry.hidden = false;
    } finally {
      if (request === current) {
        root.setAttribute('aria-busy','false');
        refresh.removeAttribute('aria-disabled');
        retry.disabled = false;
      }
    }
  }
  window.AdminOverview = {load};
})();
