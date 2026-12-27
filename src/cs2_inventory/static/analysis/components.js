import {beijingDay, defaults, href, periodOptions, relativeDay, toItem, toWarehouse} from './route.js';

const number = new Intl.NumberFormat('zh-CN');
const time = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
});

export const esc = value => String(value ?? '').replace(/[&<>"']/g,
  ch => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[ch]));
export const fmt = value => value == null ? '—' : number.format(value);
export const signed = value => (value > 0 ? '+' : '') + fmt(value);
export const pct = value => value == null ? '—' : (value * 100).toFixed(1) + '%';
export const timestamp = value => value ? time.format(new Date(value)) : '—';
export const locked = value => `<span${value > 0 ? ' class="an-gold"' : ''}>${fmt(value)}</span>`;
export const rowNumber = (data, index) => (data.page - 1) * data.per_page + index + 1;

export function icon(name) {
  const source = document.getElementById('inventoryAnalysis').dataset.sprite;
  return `<svg class="ui-icon" aria-hidden="true"><use href="${esc(source)}#${name}"/></svg>`;
}

export function briefDay(day) {
  const today = beijingDay();
  if (day === today) return '今日';
  if (day === relativeDay(today, -1)) return '昨日';
  return day.slice(5).replace('-', '/');
}

export function controls(state) {
  const {view, dir, target, days, date, lock, q} = state;
  const warehouse = view === 'warehouses';
  const lookup = view === 'item';
  const placeholder = warehouse ? '搜索备注、昵称或 SteamID' : lookup ? '搜索单品' : '搜索饰品';
  const switcher = view === 'matrix' ? `
    <div class="an-segment" role="group" aria-label="变动方向">
      <button type="button" data-dir="add" aria-pressed="${dir === 'add'}">加仓</button>
      <button type="button" data-dir="remove" aria-pressed="${dir === 'remove'}">减仓</button>
    </div>` : '';
  const search = target ? '' : `
    <div class="an-search">
      ${icon('search')}
      <input type="search" name="q" aria-label="${placeholder}" placeholder="${placeholder}"
        maxlength="100" autocomplete="off" value="${esc(q)}"
        ${lookup ? 'role="combobox" aria-controls="analysisOptions" aria-expanded="false" aria-autocomplete="list"' : ''}>
      ${lookup ? '<div id="analysisOptions" role="listbox" aria-label="匹配饰品" hidden></div>' : ''}
    </div>`;
  return `
    ${target ? `<a class="an-back" data-route href="${esc(href({...defaults('warehouses'), date, tag: state.tag}))}">
      ${icon('arrow-left')}全部大商</a>` : ''}
    ${switcher}
    <select name="days" aria-label="统计周期">${periodOptions.map(d =>
      `<option value="${d}" ${days === d ? 'selected' : ''}>${d === 1 ? '单日' : `近 ${d} 天`}</option>`
    ).join('')}</select>
    <label class="an-end-date">
      <input type="date" name="date" aria-label="截止日期" max="${beijingDay()}" value="${date || beijingDay()}">
    </label>
    ${date ? '<button type="button" data-today>回到今日</button>' : ''}
    ${!lookup && !warehouse ? `<label class="an-only-lock">
      <input type="checkbox" name="lock" ${lock ? 'checked' : ''}>仅有黄锁</label>` : ''}
    <select name="tag" aria-label="仓库标签" hidden></select>
    ${search}`;
}

export function itemLink(state, row) {
  return `<a data-route href="${esc(toItem(state, row.item_key))}">${esc(row.name)}</a>`;
}

export function accountLink(state, row) {
  return `<a data-route href="${esc(toWarehouse(state, row.target_id))}" title="${esc(row.steamid)}">
    ${esc(row.label || row.steamid)}</a>`;
}

export function metricList(metrics, firstAction = '') {
  return `<dl class="an-metrics">${metrics.map(([label, value, accent, unit = '件'], index) =>
    `<div><dt>${esc(label)}</dt><dd${accent ? ' class="an-gold"' : ''}>${esc(value)}${
      value === '—' ? '' : `<span class="an-unit">${unit}</span>`}${index === 0 ? firstAction : ''}</dd></div>`
  ).join('')}</dl>`;
}

export function changeMetrics(summary, people = false) {
  const entries = [
    ['黄锁加仓', fmt(summary.add), true], ['减仓', fmt(summary.remove)],
    ['非锁新增', fmt(summary.unlocked_add)], ['解锁', fmt(summary.released)],
    ['净变化', signed(summary.net)]
  ];
  if (people) entries.push(['涉及大商', fmt(summary.participants), false, '仓']);
  return metricList(entries);
}

export function column(state, key, label, title = '') {
  const active = state.sort === key;
  const direction = active && state.order === 'asc' ? 'up' : 'down';
  return `<th scope="col"${active ? ` aria-sort="${direction === 'up' ? 'ascending' : 'descending'}"` : ''}>
    <button type="button" class="an-sort" data-sort="${esc(key)}" title="${esc(title || `按${label}排序`)}">
      <span>${esc(label)}</span>${icon('arrow-' + direction)}
    </button></th>`;
}

export function table(caption, headings, rows, classes = '') {
  if (!rows) return empty('没有匹配的记录');
  return `<div class="an-overflow ${classes}" role="region" aria-label="${esc(caption)}" tabindex="0">
    <table aria-label="${esc(caption)}"><thead><tr>${headings}</tr></thead><tbody>${rows}</tbody></table>
  </div>`;
}

export function pager(data, state) {
  if (data.pages <= 1) return '';
  const {page, pages} = data;
  function entry(number, label, content) {
    const invalid = number < 1 || number > pages;
    const target = invalid ? '' : `data-route href="${esc(href({...state, page: number}))}"`;
    return `<a ${target} ${invalid ? 'aria-disabled="true"' : ''}
      ${page === number ? 'aria-current="page"' : ''} aria-label="${label}">${content}</a>`;
  }
  const numbers = [...new Set([1, page - 1, page, page + 1, pages])].filter(i => i > 0 && i <= pages);
  return `<nav class="an-pager" aria-label="分析分页">
    ${entry(page - 1, '上一页', icon('chevron-left'))}
    ${numbers.map((n, i) =>
      `${n - numbers[i - 1] > 1 ? '<span>…</span>' : ''}${entry(n, `第 ${n} 页`, fmt(n))}`
    ).join('')}
    ${entry(page + 1, '下一页', icon('chevron-right'))}
  </nav>`;
}

export function empty(message) {
  return `<p class="an-state">${esc(message)}</p>`;
}

export function noWarehouses(data, state) {
  if (data.scope !== 'mine' || data.user_id || state.tag) return empty('当前范围没有仓库');
  const app = document.getElementById('dashboard').dataset.app;
  return `<p class="an-state">还没有监控对象<a href="${esc(app)}?view=subscriptions">添加监控</a></p>`;
}

export function failure(error) {
  const message = error instanceof TypeError ? '网络连接失败' : error.message;
  return `<div class="an-state" role="alert">${esc(message)}
    <button type="button" data-retry>重试</button></div>`;
}

export function coverage(data, label = '当日可比') {
  return [label, `${fmt(data.compared[0])} / ${fmt(data.target_count)}`, false, '仓'];
}
