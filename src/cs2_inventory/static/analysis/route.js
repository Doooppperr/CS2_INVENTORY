const sortable = {
  matrix: ['total', 'holding', 'locked', 'holders'],
  holdings: ['holding', 'locked', 'holders', 'ratio', 'net'],
  warehouses: ['holding', 'locked', 'types', 'add', 'remove', 'net', 'updated_at'],
  item: ['holding']
};

const datePattern = /^\d{4}-\d{2}-\d{2}$/;
export const periodOptions = [1, 3, 7, 8, 14, 30, 60, 90];

export function beijingDay(time = Date.now()) {
  return new Date(time + 8 * 3600000).toISOString().slice(0, 10);
}

export function relativeDay(day, delta) {
  return new Date(Date.parse(day) + delta * 86400000).toISOString().slice(0, 10);
}

function validDate(value) {
  const timestamp = Date.parse(value);
  return datePattern.test(value) && !Number.isNaN(timestamp)
    && new Date(timestamp).toISOString().slice(0, 10) === value && value <= beijingDay();
}

export function defaults(view, target = '') {
  return {
    view, target, key: '', dir: 'add', sort: sortable[view][0], order: 'desc', q: '', page: 1,
    days: view === 'item' ? 90 : target ? 30 : 8,
    date: '', lock: false, tag: ''
  };
}

export function fromUrl(source = location.href) {
  const query = new URL(source).searchParams;
  const read = name => query.get('a_' + name) || '';
  const view = Object.hasOwn(sortable, read('view')) ? read('view') : 'matrix';
  const target = view === 'warehouses' && /^[1-9]\d*$/.test(read('target')) ? read('target') : '';
  const state = defaults(view, target);
  state.tag = read('tag');
  if (view === 'item') state.key = read('key');
  if (view === 'matrix' && read('dir') === 'remove') state.dir = 'remove';
  if (view === 'matrix' || view === 'holdings') state.lock = read('lock') === '1';
  if (validDate(read('date'))) state.date = read('date');
  if (periodOptions.includes(+read('days'))) state.days = +read('days');
  const end = state.date || beijingDay();
  const daySort = view === 'matrix' && validDate(read('sort'))
    && read('sort') <= end && read('sort') >= relativeDay(end, 1 - state.days);
  if (sortable[view].includes(read('sort')) || daySort) {
    state.sort = read('sort');
    if (read('order') === 'asc') state.order = 'asc';
  }
  if (!target && view !== 'item') {
    state.q = read('q').trim().slice(0, 100);
    state.page = Math.max(1, Math.min(1000000, parseInt(read('page'), 10) || 1));
  }
  return state;
}

// 只转发监控范围，绝不把分轮明细筛选或一位用户的库存数据存到本地。
function scopeParams() {
  const query = new URLSearchParams(location.search);
  const scope = new URLSearchParams();
  for (const key of ['scope', 'user_id']) {
    if (query.get(key)) scope.set(key, query.get(key));
  }
  return scope;
}

export function href(state) {
  const query = scopeParams();
  query.set('a_view', state.view);
  const base = defaults(state.view, state.target);
  if (state.target) query.set('a_target', state.target);
  for (const [key, value] of Object.entries(state)) {
    if (value !== base[key]) query.set('a_' + key, value === true ? '1' : value);
  }
  return location.pathname + '?' + query.toString();
}

export function toFeed(state, row) {
  const query = scopeParams();
  query.set('a_view', 'protected');
  if (state.target) {
    query.set('group', 'accounts');
    query.set('focus_account', state.target);
  } else {
    query.set('focus_item', row.name);
  }
  return location.pathname + '?' + query;
}

export function toItem(state, key) {
  return href({...defaults('item'), key, date: state.date, tag: state.tag,
    days: state.view === 'item' ? state.days : 90});
}

export function toWarehouse(state, id) {
  return href({...defaults('warehouses', String(id)), date: state.date, tag: state.tag});
}

export function range(state) {
  return {days: state.days, date: state.date, tag: state.tag};
}

export function listQuery(state) {
  const fields = {
    ...range(state), q: state.q, sort: state.sort, order: state.order, page: state.page, per_page: 50
  };
  if (state.lock) fields.locked_only = 1;
  if (state.view === 'matrix') fields.direction = state.dir;
  return fields;
}

export function requestFor(state) {
  if (state.target) return ['warehouse', {...range(state), target_id: state.target}];
  if (state.key) return ['item', {...range(state), item_key: state.key}];
  return [state.view, listQuery(state)];
}

export async function get(endpoint, params, signal) {
  const home = new URL(document.getElementById('inventoryAnalysis').dataset.home, location.origin);
  const api = new URL(endpoint === 'tags' ? 'api/warehouse/tags' : 'api/analysis/' + endpoint, home);
  const query = scopeParams();
  for (const [name, value] of Object.entries(params)) {
    if (value !== '' && value != null) query.set(name, value);
  }
  api.search = query;
  const response = await fetch(api, {credentials: 'same-origin', cache: 'no-store', signal});
  if (response.status === 401) {
    home.searchParams.set('auth', 'login');
    home.searchParams.set('next', location.pathname + location.search);
    location.replace(home);
    throw new Error('请重新登录');
  }
  if (!response.headers.get('content-type')?.includes('application/json')) {
    throw new Error('暂时无法读取分析数据');
  }
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `读取失败（${response.status}）`);
  return body;
}
