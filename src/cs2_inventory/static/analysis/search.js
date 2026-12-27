import {empty, esc, fmt, itemLink, locked, table} from './components.js';
import {get, range, toItem} from './route.js';

export function suggestions(data, state) {
  if (!data.rows.length) return empty('暂无黄锁持仓');
  return `<section class="an-suggest">
    <h2>黄锁前十</h2>${table('黄锁前十', '<th scope="col">饰品</th><th scope="col">黄锁（件）</th>',
      data.rows.map(row =>
        `<tr><th scope="row">${itemLink(state, row)}</th><td>${locked(row.locked)}</td></tr>`
      ).join(''), 'an-compact')}</section>`;
}

// 选项只在当前输入框存活期间有效，避免慢请求覆盖后续输入。
export function attachSearch(form, state, submitSearch, lookup) {
  const input = form.elements.q;
  if (!input) return () => {};
  const list = form.querySelector('[role="listbox"]');
  let timer, request, cursor = -1;
  const interactions = new AbortController();
  const {signal} = interactions;
  function cancel() {
    clearTimeout(timer);
    request?.abort();
  }
  function dismiss() {
    cancel();
    if (!list) return;
    list.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    cursor = -1;
  }
  function show(content) {
    list.innerHTML = content;
    list.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    input.removeAttribute('aria-activedescendant');
    cursor = -1;
  }
  function select(options, index) {
    cursor = index;
    options.forEach((option, i) => option.setAttribute('aria-selected', String(i === cursor)));
    input.setAttribute('aria-activedescendant', options[cursor].id);
    options[cursor].scrollIntoView({block: 'nearest'});
  }
  async function suggest(q, previous) {
    const pending = request = new AbortController();
    try {
      const data = await get('holdings', {...range(state), q, per_page: 15}, pending.signal);
      if (pending.signal.aborted || document.activeElement !== input) return;
      show(data.rows.map((item, index) =>
        `<a data-route tabindex="-1" id="analysisOption${index}" role="option" aria-selected="false"
          href="${esc(toItem(state, item.item_key))}">
          <span>${esc(item.name)}</span><span>黄锁 ${fmt(item.locked)}</span></a>`
      ).join('') || empty('没有匹配的饰品'));
      if (previous) {
        const options = [...list.querySelectorAll('[role="option"]')];
        const found = options.findIndex(option => option.href === previous);
        if (found >= 0) select(options, found);
      }
    } catch (error) {
      if (!pending.signal.aborted) show(empty('读取失败，请重新搜索'));
    }
  }
  function changed(event) {
    dismiss();
    if (event.isComposing) return;
    const value = input.value.trim();
    if (list && !value) return;
    timer = setTimeout(() => list ? suggest(value) : submitSearch(value), 300);
  }
  input.addEventListener('input', changed, {signal});
  input.addEventListener('compositionend', changed, {signal});
  form.addEventListener('submit', event => {
    event.preventDefault();
    cancel();
    const value = input.value.trim();
    if (!list) submitSearch(value);
    else if (!list.hidden && list.querySelector('[role="option"]')) {
      list.querySelectorAll('[role="option"]')[Math.max(cursor, 0)].click();
    } else if (value) suggest(value);
  }, {signal});
  if (list) {
    if (lookup?.q) {
      input.value = lookup.q;
      input.focus({preventScroll: true});
      suggest(input.value.trim(), lookup.href);
    }
    input.addEventListener('focus', changed, {signal});
    input.addEventListener('blur', event => {
      if (!list.contains(event.relatedTarget)) dismiss();
    }, {signal});
    list.addEventListener('mousedown', event => event.preventDefault(), {signal});
    input.addEventListener('keydown', event => {
      if (event.isComposing) return;
      if (event.key === 'Escape' && !list.hidden) {
        event.preventDefault();
        dismiss();
        return;
      }
      if (list.hidden || !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
      const options = list.querySelectorAll('[role="option"]');
      if (!options.length) return;
      event.preventDefault();
      const last = options.length - 1;
      select(options, event.key === 'ArrowDown' ? Math.min(last, cursor + 1) : cursor < 0 ? last : Math.max(0, cursor - 1));
    }, {signal});
  }
  return () => { dismiss(); interactions.abort(); };
}
