import {
  accountLink, briefDay, column, coverage, empty, esc, fmt, icon, itemLink, locked, metricList,
  pager, pct, rowNumber, signed, table, timestamp
} from './components.js';
import {defaults, href} from './route.js';

function drill(item, mode, count, label, day = '', people = null) {
  if (count == null) return '<span class="an-muted">—</span>';
  if (!count) return '<span class="an-zero">0</span>';
  const by = people != null ? `，${fmt(people)} 仓` : '';
  return `<button type="button" class="an-number${mode === 'holding' ? '' : ' an-emphasis'}"
    data-detail="${mode}" data-item="${esc(item.item_key)}" data-day="${esc(day)}"
    aria-label="${esc(item.name)}，${esc(label)} ${fmt(count)} 件${by}" aria-haspopup="dialog">
    ${fmt(count)}${people != null ? `<span>${fmt(people)} 仓</span>` : ''}</button>`;
}

function nameCell(data, index, link) {
  return `<th scope="row"><div class="an-name">
    <span class="an-order">${fmt(rowNumber(data, index))}</span>${link}
  </div></th>`;
}

function pinnedHeading(label) {
  return `<th scope="col"><div class="an-pinned-title">
    <span>${label}</span><span class="an-scroll-keys" hidden>
      <button type="button" data-slide="-1" aria-label="向左查看数据">${icon('chevron-left')}</button>
      <button type="button" data-slide="1" aria-label="向右查看数据">${icon('chevron-right')}</button>
    </span></div></th>`;
}

function lastScanLink(data, state) {
  // 接口返回范围内最近一条扫描的北京时间。只提供日期入口，当前统计仍按所选日期显示。
  const date = data.updated_at?.slice(0, 10);
  if (data.observed[0] || !date || date >= data.dates[0]) return '';
  const sort = state.sort.includes('-') ? {sort: 'total', order: 'desc'} : {};
  const url = href({...state, ...sort, date, page: 1});
  return `<a data-route class="an-last-scan" href="${esc(url)}"
    aria-label="查看最近有扫描记录的日期 ${esc(date)}">查看${esc(briefDay(date))}</a>`;
}

function matrixEmpty(data, state, action) {
  if (!data.observed.some(Boolean)) {
    const period = state.days === 1 ? briefDay(data.dates[0]) : '所选时间内';
    return empty(period + '暂无扫描记录');
  }
  if (!data.compared.some(Boolean)) {
    const {date, days, tag, q, lock} = state;
    const url = href({...defaults('holdings'), date, days, tag, q, lock});
    return `<p class="an-state">暂无可对比记录<a data-route href="${esc(url)}">查看持仓</a></p>`;
  }
  return empty(state.q || state.lock ? '没有匹配的记录' : '已对比的仓库没有' + action);
}

export function matrix(data, state) {
  const action = state.dir === 'add' ? '黄锁加仓' : '减仓';
  const firstDay = briefDay(data.dates[0]);
  const totals = [
    [firstDay + action, fmt(data.today_total), true],
    coverage(data, firstDay + '可比仓库')
  ];
  if (data.compared.some(Boolean)) totals.push(['涉及饰品', fmt(data.total), false, '款']);
  const metrics = metricList(totals, lastScanLink(data, state));
  if (!data.rows.length) return metrics + matrixEmpty(data, state, action);
  const daily = data.dates.map((date, i) => column(
    state, date, briefDay(date), `${date} ${action} · ${fmt(data.compared[i])} / ${fmt(data.target_count)} 仓库可比`
  )).join('');
  const headers = `${pinnedHeading('饰品')}${daily}
    ${column(state, 'total', `${state.days} 日合计`)}
    ${column(state, 'holding', '持仓')}${column(state, 'locked', '黄锁')}`;
  const rows = data.rows.map((row, i) => {
    const cells = row.cells.map((cell, index) => `<td>
      ${drill(row, 'day', cell.count, data.dates[index] + ' ' + action, data.dates[index], cell.people)}
    </td>`).join('');
    return `<tr>
      ${nameCell(data, i, itemLink(state, row))}${cells}
      <td>${drill(row, state.dir, row.total, `${state.days} 日${action}`)}</td>
      <td>${drill(row, 'holding', row.holding, '当前持仓')}</td>
      <td>${locked(row.locked)}</td>
    </tr>`;
  }).join('');
  return metrics + table(action, headers, rows, 'an-matrix') + pager(data, state);
}

export function holdings(data, state) {
  const headers = `${pinnedHeading('饰品')}
    ${column(state, 'holders', '大商数')}${column(state, 'holding', '持仓')}
    ${column(state, 'locked', '黄锁')}${column(state, 'ratio', '黄锁占比')}
    ${column(state, 'net', `${state.days} 日净变化`)}<th scope="col">前五占比</th>
    <th scope="col">前五大商持仓</th>`;
  const rows = data.rows.map((row, i) => `<tr>
    ${nameCell(data, i, itemLink(state, row))}
    <td>${fmt(row.holders)}</td><td>${drill(row, 'holding', row.holding, '当前持仓')}</td>
    <td>${locked(row.locked)}</td><td>${pct(row.ratio)}</td><td>${signed(row.net)}</td>
    <td>${pct(row.concentration)}</td><td><div class="an-top-five">${row.top.map(leader =>
      `<span>${accountLink(state, leader)}<b>${fmt(leader.holding)}</b></span>`
    ).join('') || '—'}</div></td>
  </tr>`).join('');
  return metricList([['饰品', fmt(data.total), false, '款'],
    ['有记录的仓库', `${fmt(data.holding_warehouses ?? data.observed[0])} / ${fmt(data.target_count)}`, false, '仓']])
    + table('持仓分析', headers, rows, 'an-positions') + pager(data, state);
}

export function warehouses(data, state) {
  const headers = `${pinnedHeading('大商')}
    ${column(state, 'holding', '持仓')}${column(state, 'types', '款数')}${column(state, 'locked', '黄锁')}
    ${column(state, 'add', '黄锁加仓')}${column(state, 'remove', '减仓')}${column(state, 'net', '净变化')}
    ${column(state, 'updated_at', '更新于')}`;
  const rows = data.rows.map((row, i) => `<tr>
    ${nameCell(data, i, accountLink(state, row))}
    <td>${fmt(row.holding)}</td><td>${fmt(row.types)}</td><td>${locked(row.locked)}</td>
    <td>${fmt(row.add)}</td><td>${fmt(row.remove)}</td><td>${signed(row.net)}</td>
    <td>${timestamp(row.updated_at)}</td>
  </tr>`).join('');
  return metricList([['大商', fmt(data.total), false, '仓'], coverage(data)]) +
    table('大商分析', headers, rows, 'an-accounts') + pager(data, state);
}
