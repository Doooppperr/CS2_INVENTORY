import {calendar} from './calendar.js';

// 以实际可见列宽翻动，首列保持固定。触摸滚动和键盘仍走浏览器原生行为。
export function attachColumns(content, signal) {
  const keys = content.querySelector('.an-scroll-keys');
  if (!keys) return;
  const scroller = keys.closest('.an-overflow');
  const left = keys.querySelector('[data-slide="-1"]');
  const right = keys.querySelector('[data-slide="1"]');
  function update() {
    const maximum = scroller.scrollWidth - scroller.clientWidth;
    keys.hidden = maximum <= 1;
    left.disabled = scroller.scrollLeft <= 1;
    right.disabled = scroller.scrollLeft >= maximum - 1;
  }
  keys.addEventListener('click', event => {
    const button = event.target.closest('[data-slide]');
    if (!button || button.disabled) return;
    const heading = keys.closest('th');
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
  const observer = new ResizeObserver(update);
  observer.observe(scroller);
  observer.observe(scroller.querySelector('table'));
  signal.addEventListener('abort', () => observer.disconnect(), {once: true});
  update();
}

export function savePosition(content, origin) {
  const active = origin || document.activeElement;
  const focus = content.contains(active) ? active : null;
  const position = {
    y: scrollY,
    tables: [...content.querySelectorAll('.an-overflow')].map(el => ({top: el.scrollTop, left: el.scrollLeft})),
    month: content.querySelector('.an-month')?.dataset.month,
    focus: focus?.href,
    cell: focus?.dataset.detail ? [focus.dataset.detail, focus.dataset.item, focus.dataset.day] : null,
    day: focus?.dataset.calendarDay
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
    target = [...content.querySelectorAll('a[href]')].find(link => link.href === position.focus);
  } else if (position.cell) {
    const [mode, key, day] = position.cell;
    target = [...content.querySelectorAll('[data-detail]')].find(({dataset: d}) =>
      d.detail === mode && d.item === key && d.day === day);
  } else if (position.day) {
    target = [...content.querySelectorAll('.an-month [data-calendar-day]')].find(el =>
      el.dataset.calendarDay === position.day);
  }
  target?.focus({preventScroll: true});
  scrollTo({top: position.y, behavior: 'instant'});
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
