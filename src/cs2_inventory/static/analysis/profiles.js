import {calendar} from './calendar.js';
import {
  accountLink, changeMetrics, empty, esc, fmt, itemLink, locked, metricList,
  signed, table, timestamp
} from './components.js';
import {toFeed, toItem} from './route.js';

function feedLink(state, row) {
  return `<a data-feed-link href="${esc(toFeed(state, row))}">最新黄锁动态</a>`;
}

const itemHeading = '<th scope="col">饰品</th>';
const accountHeading = '<th scope="col">大商</th>';
const stockHeadings = '<th scope="col">持仓</th><th scope="col">黄锁</th>';
const changeHeadings = `<th scope="col">黄锁加仓</th><th scope="col">减仓</th>
  <th scope="col">非锁新增</th><th scope="col">解锁</th><th scope="col">净变化</th>`;

const changeCells = row => `<td>${locked(row.add)}</td><td>${fmt(row.remove)}</td>
  <td>${fmt(row.unlocked_add)}</td><td>${fmt(row.released)}</td><td>${signed(row.net)}</td>`;
const stockCells = row => `<td>${fmt(row.holding)}</td><td>${locked(row.locked)}</td>`;

function stockTable(rows, state, type) {
  const items = type === 'items';
  return table(items ? '持仓饰品' : '大商持仓', (items ? itemHeading : accountHeading) + stockHeadings,
    rows.map(row => `<tr><th scope="row">${items ? itemLink(state, row) : accountLink(state, row)}</th>
      ${stockCells(row)}</tr>`).join(''), 'an-compact');
}

function variants(data, state) {
  if (data.variants.length < 2) return '';
  return `<nav class="an-variants" aria-label="切换磨损">${data.variants.map(variant =>
    `<a data-route href="${esc(toItem(state, variant.item_key))}"
      ${state.key === variant.item_key ? 'aria-current="page"' : ''}>${esc(variant.wear || variant.name)}</a>`
  ).join('')}</nav>`;
}

function itemTrend(data) {
  const history = [...data.calendar].reverse();
  const peak = history.reduce((max, day) => Math.max(max, day.add, day.remove), 1);
  const bars = history.map(row => {
    const label = row.add == null ? `${row.date} 无对比数据`
      : `${row.date} 黄锁加仓 ${fmt(row.add)} · 减仓 ${fmt(row.remove)} · 净变化 ${signed(row.net)}`;
    const activity = row.add + row.remove + row.unlocked_add + row.released;
    return `<button type="button" class="an-bar${row.add == null ? ' an-unknown' : ''}"
      data-calendar-day="${esc(row.date)}" aria-label="${esc(label)}" title="${esc(label)}"
      ${activity ? 'aria-haspopup="dialog"' : 'disabled'}>
      <span style="height:${row.add / peak * 48}%"></span>
      <span style="height:${row.remove / peak * 48}%"></span>
    </button>`;
  }).join('');
  return `<section class="an-trend" aria-label="加减仓趋势">
    <div class="an-trend-key"><span class="an-gold">黄锁加仓</span><span>减仓</span></div>
    <div class="an-trend-bars">${bars}</div>
    <div class="an-trend-axis"><span>${esc(history[0].date)}</span><span>${esc(data.dates[0])}</span></div>
    <output class="an-trend-readout"></output>
  </section>`;
}

export function item(data, state) {
  const row = data.item;
  return `<div class="an-profile-head"><h2>${esc(row.name)}</h2>${variants(data, state)}${feedLink(state, row)}</div>
    ${metricList([
      ['持仓', fmt(row.holding)], ['黄锁', fmt(row.locked), true], ['持有大商', fmt(row.holders), false, '仓'],
      ['黄锁加仓', fmt(data.summary.add), true], ['减仓', fmt(data.summary.remove)],
      ['非锁新增', fmt(data.summary.unlocked_add)], ['解锁', fmt(data.summary.released)],
      ['净变化', signed(data.summary.net)], ['参与大商', fmt(data.summary.participants), false, '仓']
    ])}
    <div class="an-split an-item-split">
      ${itemTrend(data)}
      <section><div class="an-section-title"><h2>持仓前十</h2></div>
        ${stockTable(data.top, state, 'accounts')}</section>
    </div>
    <section class="an-month">${calendar(data)}</section>`;
}

export function warehouse(data, state) {
  const row = data.warehouse;
  const home = new URL(document.getElementById('inventoryAnalysis').dataset.home, location.origin);
  const inventory = new URL('app/monitors/' + encodeURIComponent(row.target_id), home);
  inventory.searchParams.set('source', 'dashboard');
  inventory.searchParams.set('return_to', location.pathname + location.search);
  const user = new URLSearchParams(location.search).get('user_id');
  if (user) inventory.searchParams.set('subscriber_id', user);
  const active = table('活跃饰品', itemHeading + '<th scope="col">黄锁加仓</th><th scope="col">减仓</th><th scope="col">净变化</th>',
    data.active.map(entry => `<tr><th scope="row">${itemLink(state, entry)}</th>
      <td>${locked(entry.add)}</td><td>${fmt(entry.remove)}</td><td>${signed(entry.net)}</td></tr>`).join(''),
    'an-compact');
  const available = row.holding == null || row.locked == null ? null : row.holding - row.locked;
  return `<div class="an-profile-head"><h2>${esc(row.label || row.steamid)}</h2>
      ${row.updated_at ? `<time datetime="${esc(row.updated_at)}">更新于 ${timestamp(row.updated_at)}</time>` : ''}
      ${feedLink(state, row)}
      <a class="an-open-inventory" href="${esc(inventory.href)}">查看库存</a>
    </div>
    ${metricList([
      ['持仓', fmt(row.holding)], ['款数', fmt(row.types), false, '款'], ['黄锁', fmt(row.locked), true],
      ['非黄锁', fmt(available)], ['黄锁加仓', fmt(data.summary.add), true],
      ['减仓', fmt(data.summary.remove)], ['净变化', signed(data.summary.net)]
    ])}
    <div class="an-split">
      <section><div class="an-section-title"><h2>持仓前五</h2>
        ${data.holdings.length > 5 ?
          `<button type="button" data-all-holdings aria-haspopup="dialog">全部 ${fmt(data.holdings.length)} 款</button>` : ''}
        </div>${stockTable(data.holdings.slice(0, 5), state, 'items')}</section>
      <section><div class="an-section-title"><h2>活跃饰品</h2></div>${active}</section>
    </div>
    <section class="an-month">${calendar(data)}</section>`;
}

export function warehouseDay(day, state) {
  return changeMetrics(day) + table('当日饰品变化', itemHeading + changeHeadings,
    day.items.map(row => `<tr><th scope="row">${itemLink(state, row)}</th>${changeCells(row)}</tr>`).join(''));
}

export function allHoldings(rows, state, search = '') {
  const words = search.trim().toLowerCase().split(/\s+/);
  const selected = rows.filter(row => words.every(word => row.name.toLowerCase().includes(word)));
  return selected.length ? stockTable(selected, state, 'items') : empty('没有匹配的饰品');
}

export function detail(data, state, mode) {
  const holding = mode === 'holding';
  const summary = holding ? metricList([
    ['持仓', fmt(data.item.holding)], ['黄锁', fmt(data.item.locked), true], ['持有大商', fmt(data.item.holders), false, '仓']
  ]) : changeMetrics(data.summary, true);
  return `<div class="an-profile-head">${itemLink(state, data.item)}</div>${summary}
    ${table(holding ? '持仓排名' : '大商变化明细', accountHeading + (holding ? stockHeadings : changeHeadings),
      data.rows.map(row => `<tr><th scope="row">${accountLink(state, row)}</th>
        ${holding ? stockCells(row) : changeCells(row)}</tr>`).join(''))}`;
}
