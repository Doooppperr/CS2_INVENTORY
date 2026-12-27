import {calendar} from './calendar.js';

// 以实际可见列宽翻动，首列保持固定。
export function attachColumns(content, signal) {
  const keys = content.querySelector('.an-scroll-keys');
  if (!keys) return;
  const scroller = keys.closest('.an-overflow');
  const heading = keys.closest('th');
  const left = keys.querySelector('[data-slide="-1"]');
  const right = keys.querySelector('[data-slide="1"]');
  function update() {
    const maximum = scroller.scrollWidth - scroller.clientWidth;
    keys.hidden = maximum <= 1;
    const focus = keys.querySelector(':focus-visible');
    left.disabled = scroller.scrollLeft <= 1;
    right.disabled = scroller.scrollLeft >= maximum - 1;
    if (focus?.disabled && !keys.hidden) {
      const next = focus === left ? right : left;
      next.focus({preventScroll: true});
    }
  }
  keys.addEventListener('click', event => {
    const button = event.target.closest('[data-slide]');
    if (!button || button.disabled) return;
    const remaining = scroller.clientWidth - heading.offsetWidth;
    const x = scroller.scrollLeft;
    const boundary = heading.getBoundingClientRect().right;
    const columns = [...heading.parentNode.cells].slice(1);
    const stops = columns.map(col => x + col.getBoundingClientRect().left - boundary);
    const forward = button.dataset.slide === '1';
    const available = stops.filter(stop => forward ?
      stop > x + 1 && stop <= x + remaining + 1 :
      stop < x - 1 && stop >= x - remaining - 1);
    const target = forward ? available.at(-1) ?? x + remaining : available[0] ?? x - remaining;
    scroller.scrollTo({left: target, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
  }, {signal});
  scroller.addEventListener('scroll', update, {signal, passive: true});
  // 浏览器可能只露出焦点框的一角。只补齐被固定首列或右边缘遮住的部分。
  scroller.addEventListener('focusin', ({target}) => {
    if (!target.matches(':focus-visible') || !target.closest('td, th:not(:first-child)')) return;
    const rect = target.getBoundingClientRect();
    const start = heading.getBoundingClientRect().right + 4;
    const end = scroller.getBoundingClientRect().left + scroller.clientWidth - 4;
    if (rect.left < start) scroller.scrollLeft += rect.left - start;
    else if (rect.right > end) scroller.scrollLeft += rect.right - end;
  }, {signal});
  function measure() {
    // 首列本身也有翻列按钮。对整表设置左滚动内边距会让 Tab 进入首列时跳回起点。
    const pinned = heading.offsetWidth;
    scroller.style.setProperty('--an-free-width', (scroller.clientWidth - pinned) + 'px');
    update();
  }
  const observer = new ResizeObserver(measure);
  observer.observe(scroller);
  observer.observe(heading);
  observer.observe(scroller.querySelector('table'));
  signal.addEventListener('abort', () => observer.disconnect(), {once: true});
  measure();
}

// 同一大商可同时出现在多款饰品的前五名中，用所在行的单品链接区分入口。
const sourceItem = link => link?.closest('.an-positions tr')?.querySelector('.an-name a')?.href;

export function savePosition(content, origin, dialog) {
  const active = origin || document.activeElement;
  const focus = content.contains(active) ? active : null;
  const option = active?.closest('#analysisOptions [role=option]');
  const position = {
    y: scrollY,
    tables: [...content.querySelectorAll('.an-overflow')].map(el => ({top: el.scrollTop, left: el.scrollLeft})),
    month: content.querySelector('.an-month')?.dataset.month,
    focus: focus?.href,
    sourceItem: sourceItem(focus),
    cell: focus?.dataset.detail ? [focus.dataset.detail, focus.dataset.item, focus.dataset.day] : null,
    day: focus?.dataset.calendarDay,
    trend: focus?.classList.contains('an-bar'),
    holdings: focus?.hasAttribute('data-all-holdings'),
    lookup: option ? {q: option.closest('form').elements.q.value, href: option.href} : undefined,
    dialog
  };
  history.replaceState({...history.state, analysisPosition: position}, '');
}

export function restorePosition(content, data, position) {
  if (position.month && data.calendar && data.dates.some(day => day.startsWith(position.month))) {
    const container = content.querySelector('.an-month');
    container.dataset.month = position.month;
    container.innerHTML = calendar(data, position.month);
  }
  content.querySelectorAll('.an-overflow').forEach((table, index) => {
    const saved = position.tables?.[index] ?? position;
    table.scrollTop = saved.top || 0;
    table.scrollLeft = saved.left || 0;
  });
  let target;
  if (position.focus) {
    target = [...content.querySelectorAll('a[href]')].find(link =>
      link.href === position.focus && (!position.sourceItem || sourceItem(link) === position.sourceItem));
  } else if (position.cell) {
    const [mode, key, day] = position.cell;
    target = [...content.querySelectorAll('[data-detail]')].find(({dataset: d}) =>
      d.detail === mode && d.item === key && d.day === day);
  } else if (position.day) {
    const group = position.trend ? '.an-trend' : '.an-month';
    target = [...content.querySelectorAll(group + ' [data-calendar-day]')].find(el =>
      el.dataset.calendarDay === position.day);
  } else if (position.holdings) {
    target = content.querySelector('[data-all-holdings]');
  }
  target?.focus({preventScroll: true});
  scrollTo({top: position.y, behavior: 'instant'});
  return target;
}

// 与库存页的同标签返回协议一致。复制链接、另开标签和禁用存储时仍使用 return_to。
export function followInventory(link) {
  const destination = new URL(link.href);
  try {
    const token = crypto.randomUUID();
    sessionStorage.setItem('cs2:feed-return', token);
    destination.searchParams.set('feed_from', token);
  } catch {
    // 存储不可用时不依赖浏览器历史栈。
  }
  location.assign(destination);
}
