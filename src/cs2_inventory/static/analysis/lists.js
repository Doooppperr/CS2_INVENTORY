import {
  accountLink, briefDay, column, coverage, esc, fmt, icon, itemLink, locked, metricList,
  pager, pct, rowNumber, signed, table, timestamp
} from './components.js';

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

export function matrix(data, state) {
  const action = state.dir === 'add' ? '新进黄锁' : '减仓';
  const firstDay = briefDay(data.dates[0]);
  const metrics = metricList([
    [firstDay + action, fmt(data.today_total), true],
    coverage(data, firstDay + '可比仓库'),
    ['涉及饰品', fmt(data.total), false, '款']
  ]);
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
    ${column(state, 'add', '新进黄锁')}${column(state, 'remove', '减仓')}${column(state, 'net', '净变化')}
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
