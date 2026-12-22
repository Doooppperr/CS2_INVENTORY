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

  async function drill(state, mode, key, day = '') {
    const headings = {
      day: `${day} 变动明细`, add: `${state.days} 日新进黄锁排行`,
      remove: `${state.days} 日减仓排行`, holding: '持仓排行'
    };
    open(headings[mode], empty('读取中…'));
    const active = request = new AbortController();
    try {
      const data = await get('detail', {...range(state), mode, item_key: key, day}, active.signal);
      if (!active.signal.aborted) content.innerHTML = detail(data, state, mode);
    } catch (error) {
      if (active.signal.aborted) return;
      retry = () => drill(state, mode, key, day);
      content.innerHTML = failure(error);
    }
  }

  function showDay(state, data, date) {
    if (data.item) {
      drill(state, 'day', state.key, date);
      return;
    }
    const day = data.calendar.find(row => row.date === date);
    if (day) open(`${date} 变动明细`, warehouseDay(day, state));
  }

  function showHoldings(state, data) {
    open('全部持仓', `<div class="an-search">${icon('search')}
      <input type="search" placeholder="搜索持仓饰品" aria-label="搜索持仓饰品" autocomplete="off"></div>
      <div class="an-all-stock">${allHoldings(data.holdings, state)}</div>`);
    const input = content.querySelector('input');
    input.focus();
    input.addEventListener('input', () => {
      content.querySelector('.an-all-stock').innerHTML = allHoldings(data.holdings, state, input.value);
    });
  }

  return {close, drill, showDay, showHoldings};
}
