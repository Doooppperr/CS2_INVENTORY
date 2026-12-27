// node tests/test_protected_feed_js.js
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    dataset: {}, children: [], options: [], value: '', hidden: false,
    classList: {add() {}}, setAttribute(name, value) { this[name] = value; },
    append(node) { this.children.push(node); },
    replaceChildren(...nodes) { this.innerHTML = ''; this.children = nodes; },
    add(node) { this.options.push(node); }, querySelectorAll() { return this.children; },
    addEventListener() {}, focus() {}
  });
  return elements.get(id);
}
const document = {getElementById: element, createElement: () => element(Symbol())};
const window = {};
const location = {pathname: '/app/dashboard', search: '?a_view=protected&scope=mine'};
const context = vm.createContext({
  window, document, location, history: {}, URLSearchParams, AbortController,
  Option: class { constructor(text, value) { Object.assign(this, {text, value}); } }
});
element('dashboard').dataset.app = '/app';
element('dashboard').dataset.protected = '/api/dashboard/protected-additions';
element('legacyDashboard').dataset.view = 'protected';
element('signalSlot').options = [{value: 'latest'}, {value: '07', textContent: '07:00'}];
const toggles = ['items', 'accounts'].map(mode => {
  const button = element(mode);
  button.dataset.feedView = mode;
  element('signalViews').append(button);
  return button;
});
for (const file of ['item-search.js', 'protected-feed.js']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../src/cs2_inventory/static/', file), 'utf8'), context);
}

const now = '2026-12-26T14:10:00+08:00', before = '2026-12-26T07:10:00+08:00';
const account = (id, label, count, baseline_at = before, scanned_at = now) =>
  ({target_id: id, label, count, baseline_at, scanned_at});
const a = account(1, '北岸', 3), b = account(2, '南岸', 4);
const first = account(3, '首次入库', 999, null), unchanged = account(4, '北岸', 0);
const pending = account(5, '待扫描', 0, null, null);
const feed = {
  date: '2026-12-26', scope: 'mine', slot: 'latest', revision: 1,
  targets: [a, b, first, unchanged, pending],
  items: [
    {name: '红线', market_name: 'AK-47 | Redline', accounts: [a, b, first], count: 1006},
    {name: '红线', market_name: 'AWP | Redline', accounts: [{...a, count: 5}], count: 5},
    {name: '<img src=x>', accounts: [first], count: 999}
  ]
};
let reads = 0;
const api = window.ProtectedFeed;
function syncUrl() {
  const query = new URLSearchParams(location.search);
  api.urlFields(query);
  location.search = '?' + query;
}
function input(id, value) {
  const control = element(id);
  control.value = value;
  if (id === 'signalTarget') control.onchange();
  else control.oninput({});
}
function totals(units, items, owners) {
  assert.deepEqual(['signalUnits', 'signalTypes', 'signalOwners'].map(id => element(id).textContent),
    [units, items, owners].map(String));
}

async function run() {
  api.init({query: new URLSearchParams(location.search), syncUrl, get: async () => { reads++; return feed; }});
  await api.refresh({recent: true});
  totals(12, 2, 2);
  const list = element('signalList');
  assert.doesNotMatch(list.innerHTML, /999|首次入库|<img/);
  assert.match(list.innerHTML, /AK-47/);
  assert.match(list.innerHTML, /AWP/);
  assert.match(list.innerHTML, /#1 · 北岸/);
  assert.match(list.innerHTML, /protected=1/);
  assert.equal(element('date').value, feed.date);
  toggles[1].onclick();
  totals(12, 2, 2);
  assert.equal(toggles[1]['aria-pressed'], 'true');
  assert.match(location.search, /group=accounts/);
  assert.match(list.innerHTML, /data-group-key="1"/);
  input('signalSearch', '南岸 AK47');
  totals(4, 1, 1);
  input('signalSearch', '红线');
  input('signalTarget', '1');
  totals(8, 2, 1);
  assert.match(location.search, /focus_account=1/);
  input('signalTarget', '3');
  totals('—', '—', '—');
  assert.equal(list.innerHTML, '');
  assert.match(element('signalNotice').textContent, /暂无上次记录/);
  input('signalTarget', '4');
  totals(0, 0, 0);
  assert.match(element('signalNotice').textContent, /没有新增/);
  input('signalTarget', '5');
  totals('—', '—', '—');
  assert.match(element('signalNotice').textContent, /扫描结果/);
  element('signalClear').onclick();
  totals(12, 2, 2);
  assert.doesNotMatch(location.search, /focus_account|focus_item/);
  assert.equal(reads, 1);
  console.log('PROTECTED_FEED baseline/zero/pending/groups/search/variants/links/local=PASS');
}
run().catch(error => { console.error(error); process.exitCode = 1; });
