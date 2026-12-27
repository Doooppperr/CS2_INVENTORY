import {beijingDay, defaults, fromUrl, get, href, range, requestFor} from './route.js';
import {controls, empty, failure, fmt, icon, noWarehouses} from './components.js';
import {matrix, holdings, warehouses} from './lists.js';
import {item, warehouse} from './profiles.js';
import {calendar} from './calendar.js';
import {attachSearch, suggestions} from './search.js';
import {createDialogs} from './dialogs.js';
import {attachColumns, followInventory, restorePosition, savePosition} from './reading.js';

const root = document.getElementById('inventoryAnalysis');
const tools = root.querySelector('#analysisTools');
const content = root.querySelector('#analysisContent');
const notice = root.querySelector('#analysisNotice');
const dialogs = createDialogs(root.querySelector('dialog'));
const renderers = {matrix, holdings, warehouses, item, warehouse};
const tabs = [...root.querySelectorAll('[data-analysis-view]')];
let state, data, request, cleanupSearch, dialogOrigin, tagList = [];
const tagsController = new AbortController();

function syncTabs() {
  for (const tab of tabs) {
    const key = tab.dataset.analysisView;
    const url = new URL(tab.href);
    const scope = new URLSearchParams(location.search);
    for (const name of ['scope', 'user_id']) {
      if (scope.get(name)) url.searchParams.set(name, scope.get(name));
      else url.searchParams.delete(name);
    }
    if (state.tag && key !== 'daily') url.searchParams.set('a_tag', state.tag);
    else url.searchParams.delete('a_tag');
    tab.href = url;
    if (key === state.view) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  }
  const active = tabs.find(tab => tab.getAttribute('aria-current') === 'page');
  const title = active?.getAttribute('aria-label') || (state.view === 'warehouse' ? '仓库分析' : '饰品分析');
  document.title = title + ' · 0CD';
  root.querySelector('#workspaceTitle').textContent = title;
  if (active) active.parentElement.scrollLeft = Math.max(0, active.offsetLeft - active.parentElement.clientWidth / 2);
  // 列表和档案在同一文档里切换，顶部范围链接需要与当前分析视图同步。
  if (window.MonitorScope) {
    for (const link of document.querySelectorAll('#scopeSwitch a[data-range], #scopeChoices a')) {
      const params = new URL(link.href, location.origin).searchParams;
      const key = params.get('user_id') || params.get('scope');
      if (key) link.href = window.MonitorScope.route('analysis', key, true);
    }
  }
}

function syncTags() {
  const select = tools.elements.tag;
  if (!select) return;
  const tags = [...new Set([...tagList, state.tag].filter(Boolean))];
  select.replaceChildren(new Option('全部标签', ''), ...tags.map(name => new Option(name, name)));
  select.value = state.tag;
  select.hidden = !tags.length;
}

function renderTools(lookup) {
  cleanupSearch?.();
  tools.innerHTML = controls(state);
  if (history.state?.analysisParent && (state.target || state.key)) {
    const back = tools.querySelector('.an-back') || document.createElement('a');
    back.className = 'an-back';
    back.href = history.state.analysisParent;
    back.dataset.readingBack = '';
    back.innerHTML = `${icon('arrow-left')}返回`;
    tools.prepend(back);
  }
  syncTags();
  cleanupSearch = attachSearch(tools, state, q => {
    if (state.q !== q) change({q}, {replace: true, keepInput: true});
  }, lookup);
}

async function load(options = {}) {
  request?.abort();
  const active = request = new AbortController();
  dialogs.close();
  dialogOrigin = null;
  state = fromUrl();
  data = null;
  syncTabs();
  if (!options.keepInput) renderTools(options.position?.lookup);
  const discovery = state.view === 'item' && !state.key;
  const [endpoint, params] = discovery
    ? ['holdings', {...range(state), sort: 'locked', locked_only: 1, per_page: 10}]
    : requestFor(state);
  content.setAttribute('aria-busy', 'true');
  content.innerHTML = empty('读取中…');
  notice.textContent = '正在读取分析数据';
  try {
    const payload = await get(endpoint, params, active.signal);
    if (active.signal.aborted) return;
    if (payload.pages != null && state.page > Math.max(1, payload.pages)) {
      change({page: Math.max(1, payload.pages)}, {replace: true});
      return;
    }
    data = payload;
    const render = discovery ? suggestions : renderers[endpoint];
    if (data.target_count === 0) content.innerHTML = noWarehouses(data, state);
    else if (endpoint === 'holdings' && data.holding_warehouses === 0 && !data.rows.length) {
      content.innerHTML = empty('截至所选日期暂无扫描记录');
    } else content.innerHTML = render(data, state);
    notice.textContent = content.querySelector(':scope > .an-state')?.textContent ||
      (data.total == null ? '读取完成' : `共 ${fmt(data.total)} 条记录`);
    attachColumns(content, active.signal);
    const origin = options.position && restorePosition(content, data, options.position);
    if (options.position?.dialog && origin?.matches('[aria-haspopup="dialog"]:enabled')) {
      dialogOrigin = origin;
      dialogs.show(state, data, origin, options.position.dialog);
    }
    if (options.focus) content.querySelector(options.focus)?.focus({preventScroll: true});
  } catch (error) {
    if (active.signal.aborted) return;
    content.innerHTML = failure(error);
    notice.textContent = '';
  } finally {
    if (!active.signal.aborted) content.setAttribute('aria-busy', 'false');
  }
}

function visit(url, options = {}) {
  if (options.replace) history.replaceState({...history.state, analysisPosition: null}, '', url);
  else {
    savePosition(content, options.origin, options.dialog);
    const next = options.drilldown ? {analysisParent: location.pathname + location.search} : {};
    // 浏览器后退仍可逐次撤销日期调整。档案内的“返回”则直接回到打开它的明细。
    if (options.inProfile && history.state?.analysisParent) {
      next.analysisParent = history.state.analysisParent;
      next.analysisSteps = (history.state.analysisSteps || 1) + 1;
    }
    history.pushState(next, '', url);
  }
  if (options.resetScroll && root.getBoundingClientRect().top < 0) {
    root.scrollIntoView({behavior: 'instant', block: 'start'});
  }
  load(options);
}

function change(fields, options = {}) {
  visit(href({...state, page: 1, ...fields}), {inProfile: Boolean(state.target || state.key), ...options});
}

tools.addEventListener('change', event => {
  const field = event.target.name;
  if (field === 'q' || !tools.reportValidity()) return;
  const resetSort = state.view === 'matrix' && state.sort.includes('-') ? {sort: 'total', order: 'desc'} : {};
  const changes = {
    date: {...resetSort, date: event.target.value === beijingDay() ? '' : event.target.value},
    days: {...resetSort, days: +event.target.value},
    lock: {lock: event.target.checked}, tag: {tag: event.target.value}
  };
  if (!Object.hasOwn(changes, field)) return;
  const q = state.view === 'item' ? '' : tools.elements.q?.value.trim() || '';
  change({...changes[field], q});
  tools.elements[field]?.focus({preventScroll: true});
});

root.addEventListener('click', event => {
  const link = event.target.closest('a[href]');
  if (link) {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey || link.target === '_blank') return;
    const steps = history.state?.analysisSteps || 1;
    if ('readingBack' in link.dataset && history.length > steps) {
      event.preventDefault();
      history.go(-steps);
      return;
    }
    if (link.dataset.analysisView === 'daily' || link.hasAttribute('data-feed-link')) {
      savePosition(content, link);
      return;
    }
    if (link.classList.contains('an-open-inventory')) {
      event.preventDefault();
      savePosition(content, link);
      followInventory(link);
      return;
    }
    if (!link.matches('[data-analysis-view], [data-route]')) return;
    event.preventDefault();
    const query = new URL(link.href).searchParams;
    const fromDialog = link.closest('dialog');
    visit(link.href, {
      resetScroll: true,
      drilldown: query.has('a_target') || query.has('a_key'),
      origin: fromDialog ? dialogOrigin : link,
      dialog: fromDialog ? dialogs.position(link) : undefined
    });
    return;
  }
  const button = event.target.closest('button:not(:disabled)');
  if (!button || button.closest('dialog')) return;
  const action = button.dataset;
  if ('retry' in action) load();
  else if (action.dir && action.dir !== state.dir) {
    change({dir: action.dir, q: tools.elements.q.value.trim()});
    tools.querySelector(`[data-dir="${state.dir}"]`).focus({preventScroll: true});
  } else if ('today' in action) {
    const fallback = state.sort.includes('-') ? defaults(state.view).sort : state.sort;
    change({date: '', sort: fallback});
  } else if (action.sort) {
    const order = action.sort === state.sort && state.order === 'desc' ? 'asc' : 'desc';
    const left = content.querySelector('.an-overflow').scrollLeft;
    change({sort: action.sort, order}, {
      focus: `[data-sort="${CSS.escape(action.sort)}"]`, position: {y: scrollY, left, top: 0}
    });
  } else if (button.getAttribute('aria-haspopup') === 'dialog') {
    dialogOrigin = button;
    dialogs.show(state, data, button);
  } else if (action.month) {
    const base = content.querySelector('.an-month');
    const label = button.getAttribute('aria-label');
    base.dataset.month = action.month;
    base.innerHTML = calendar(data, action.month);
    const next = base.querySelector(`[aria-label="${label}"]`);
    (next.disabled ? base.querySelector('button:not(:disabled)') : next)?.focus({preventScroll: true});
  }
});

function readBar(event) {
  const target = event.target.closest('.an-bar');
  if (target) content.querySelector('.an-trend-readout').textContent = target.title;
}
content.addEventListener('pointerover', readBar);
content.addEventListener('focusin', readBar);
history.scrollRestoration = 'manual';
addEventListener('popstate', event => load({position: event.state?.analysisPosition}));
addEventListener('pagehide', () => {
  request?.abort();
  tagsController.abort();
  dialogs.close();
  cleanupSearch?.();
  content.replaceChildren();
  tools.replaceChildren();
  data = null;
});
addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
load({position: history.state?.analysisPosition});
get('tags', {}, tagsController.signal).then(body => {
  tagList = body.tags;
  syncTags();
}).catch(() => {
  // 标签服务不可用时仍可清除当前筛选。
  syncTags();
});
