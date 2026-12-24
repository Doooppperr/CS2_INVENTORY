/* node tests/test_comparison_js.js */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function element(tag) {
  if (tag === 'option') return {tag, disabled: false};
  return {
    tag, dataset: {}, children: [], disabled: false, selectedIndex: 0,
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    setAttribute(key, value) { this[key] = value; },
    get firstChild() { return this.children[0]; },
    get options() { return this.children; },
    get value() { return this.options[this.selectedIndex]?.value; },
    set value(value) { this.selectedIndex = this.options.findIndex(x => x.value === value); },
  };
}

const context = {window: {}, document: {createElement: element}};
const source = path.join(__dirname, '../src/cs2_inventory/static/warehouse/comparison.js');
vm.runInNewContext(fs.readFileSync(source, 'utf8'), context);
const {mount} = context.window.InventoryComparison;
const root = element('div');
function find(tag, node = root) {
  if (node.tag === tag) return [node];
  return (node.children || []).flatMap(child => find(tag, child));
}
function change(select, ref) {
  select.value = ref;
  select.onchange();
}

const rows = [
  ['a:3', '2027-01-01T00:01:59'],
  ['s:3', '2027-01-01T00:01:05'],
  ['a:2', '2026-12-31T23:55:00'],
  ['s:2', '2026-12-31T21:00:00'],
  ['a:1', '2026-12-30T12:30:00'],
  ['s:1', '2026-12-25T07:00:00'],
].map(([ref, time], i) => ({
  ref, scanned_at: time + '+08:00', source: ref.startsWith('a:') ? 'extra' : 'regular', total_items: i,
}));
const calls = [];
const compare = (...pair) => calls.push(pair);
const destroy = mount(root, rows, compare);
const [from, to] = find('select');
const [one, three, seven] = find('button');
assert.deepEqual(calls, [['s:3', 'a:3']]);
assert.deepEqual([from.value, to.value], calls[0]);
assert.deepEqual(from.options.map(x => x.value), rows.map(x => x.ref));
assert.match(to.options[0].textContent, /2027-01-01 00:01:59.*加扫/);
assert.match(from.options[1].textContent, /00:01:05.*常规/);
assert.ok(from.options[0].disabled && to.options[1].disabled);
assert.ok(find('button').every(button => button['aria-pressed'] === 'false'));

// 北京时间跨年，前一天有两条取最晚一条，缺少的日期不得借用更早或更晚的记录。
assert.deepEqual(find('button').map(button => button.dataset.days), ['1', '3', '7']);
assert.equal(three.disabled, true);
assert.match(three.title, /2026-12-29/);
three.onclick();
assert.equal(calls.length, 1);
one.onclick();
assert.deepEqual(calls.at(-1), ['a:2', 'a:3']);
assert.equal(one['aria-pressed'], 'true');
assert.equal(to.options[1].disabled, false);
assert.equal(to.options[2].disabled, true);
one.onclick();
assert.equal(calls.length, 2);

// 两端都可以跨过另一端，界面和回调同步按时间排序，不发送同一快照或空选择。
change(to, 's:2');
assert.deepEqual(calls.at(-1), ['s:2', 'a:2']);
assert.deepEqual([from.value, to.value], calls.at(-1));
assert.equal(one['aria-pressed'], 'false');
change(from, 's:3');
assert.deepEqual(calls.at(-1), ['a:2', 's:3']);
change(from, 's:3');
change(to, 'unknown');
assert.equal(calls.length, 4);
assert.deepEqual([from.value, to.value], calls.at(-1));
seven.onclick();
assert.deepEqual(calls.at(-1), ['s:1', 'a:3']);
assert.equal(seven['aria-pressed'], 'true');

// 重挂载后，旧回调和旧销毁函数不影响新组件。
const fallback = mount(root, rows.slice(4), compare);
destroy();
one.onclick();
change(from, 's:2');
assert.equal(calls.length, 6);
assert.deepEqual(calls.at(-1), ['s:1', 'a:1']);
assert.equal(find('select').length, 2);
fallback();
assert.equal(root.children.length, 0);

for (const count of [0, 1]) {
  const clear = mount(root, rows.slice(0, count), compare);
  assert.match(root.firstChild.textContent, /快照/);
  assert.equal(find('select').length, 0);
  assert.equal(calls.length, 6);
  clear();
}
console.log('COMPARISON defaults/extra/order/shortcuts/beijing/empty/remount=PASS');
