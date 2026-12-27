import {empty, failure, icon} from './components.js';
import {allHoldings, detail, warehouseDay} from './profiles.js';
import {get, range} from './route.js';

export function createDialogs(dialog) {
  const title = dialog.querySelector('h2');
  const content = dialog.querySelector('#analysisDialogContent');
  let request, retry;

  function open(heading, html) {
    request?.abort();
    retry = undefined;
    title.textContent = heading;
    content.innerHTML = html;
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    title.focus({preventScroll: true});
  }
  function close() {
    request?.abort();
    retry = undefined;
    if (dialog.open) dialog.close();
    content.replaceChildren();
  }
  dialog.addEventListener('cancel', close);
  dialog.querySelector('[data-dismiss]').addEventListener('click', close);
  dialog.addEventListener('click', event => {
    if (event.target.closest('[data-retry]')) retry?.();
    if (event.target !== dialog) return;
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right ||
        event.clientY < box.top || event.clientY > box.bottom) close();
  });

  // 阅读位置随当前历史条目保存，明细与持仓仍从当前账号的响应重建。
  function position(link) {
    const table = content.querySelector('.an-overflow');
    return {href: link.href, q: content.querySelector('input')?.value,
      y: dialog.scrollTop, top: table?.scrollTop, left: table?.scrollLeft};
  }

  function restore(point) {
    if (!point) return;
    const link = [...content.querySelectorAll('a')].find(a => a.href === point.href);
    if (!link) return;
    const table = content.querySelector('.an-overflow');
    if (table) {
      table.scrollTop = point.top || 0;
      table.scrollLeft = point.left || 0;
    }
    dialog.scrollTop = point.y;
    link.focus({preventScroll: true});
  }

  async function drill(state, mode, key, day, point) {
    const headings = {
      day: `${day} 变动明细`, add: `${state.days} 日黄锁加仓排行`,
      remove: `${state.days} 日减仓排行`, holding: '持仓排行'
    };
    open(headings[mode], empty('读取中…'));
    const active = request = new AbortController();
    try {
      const data = await get('detail', {...range(state), mode, item_key: key, day}, active.signal);
      if (active.signal.aborted) return;
      content.innerHTML = detail(data, day ? {...state, date: day} : state, mode);
      restore(point);
    } catch (error) {
      if (active.signal.aborted) return;
      retry = () => drill(state, mode, key, day, point);
      content.innerHTML = failure(error);
    }
  }

  function showHoldings(state, data, point) {
    open('全部持仓', `<div class="an-search">${icon('search')}
      <input type="search" placeholder="搜索持仓饰品" aria-label="搜索持仓饰品" autocomplete="off"></div>
      <div class="an-all-stock">${allHoldings(data.holdings, state, point?.q)}</div>`);
    const input = content.querySelector('input');
    input.value = point?.q || '';
    if (point) restore(point);
    else input.focus();
    input.addEventListener('input', () => {
      content.querySelector('.an-all-stock').innerHTML = allHoldings(data.holdings, state, input.value);
    });
  }

  function show(state, data, button, point) {
    const {detail, item, day, calendarDay} = button.dataset;
    if (detail) return drill(state, detail, item, day, point);
    if (calendarDay) {
      if (data.item) return drill(state, 'day', state.key, calendarDay, point);
      const entry = data.calendar.find(row => row.date === calendarDay);
      if (entry) {
        open(`${calendarDay} 变动明细`, warehouseDay(entry, {...state, date: calendarDay}));
        restore(point);
      }
    } else if (button.hasAttribute('data-all-holdings')) {
      showHoldings(state, data, point);
    }
  }

  return {close, show, position};
}
