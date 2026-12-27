/* node --test tests/test_warehouse_scans_js.js */
const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function fixture({items = [], previousTemplate = false} = {}) {
  const fields = {};
  const get = id => {
    if (previousTemplate && ['warehouseResultReset','warehouseResultScroll'].includes(id)) return null;
    return fields[id] ??= {
      dataset:{}, value:'', addEventListener(){}, showModal(){}, focus(){},
      add(option){this.value = option.value;},
      replaceChildren(){this.innerHTML = '';},
    };
  };
  const context = {
    window:{}, document:{getElementById:get, querySelectorAll:()=>[]}, AbortController,
    Option:class {constructor(label, value){this.value = value;}},
  };
  for (const file of ['item-search.js', 'warehouse/scans.js']) {
    const src = path.join(__dirname, '../src/cs2_inventory/static', file);
    vm.runInNewContext(fs.readFileSync(src, 'utf8'), context);
  }
  const run = {id:42, status:'success', finished_at:'2026-12-27T21:15:00+08:00'};
  const plan = {target_id:7, mode:'default', times:[], latest:run};
  const api = async url => {
    if (url.endsWith('?target_ids=7')) return {plans:[plan]};
    if (url.endsWith('/7/results?limit=100')) return {results:[run]};
    assert.equal(url, 'api/admin/scan-plans/7/results/42');
    return {run, items};
  };
  const scans = context.window.WarehouseScans.bind({api, esc:value=>value});
  return {scans, fields, run, plan, row:{id:7,name:'主仓'}};
}

test('加扫先匹配同一资产，再按名称和黄锁状态汇总；清除同时复原两个条件', async () => {
  const item = {name:'AK-47 | 红线', is_trade_protected:true};
  const {scans, fields, row} = fixture({items:[
    {...item, amount:2, market_name:'Redline (Field-Tested)'},
    {...item, amount:3, market_name:'Redline (Minimal Wear)'},
    {...item, amount:9, is_trade_protected:false},
  ]});
  await scans.history(row);
  const {warehouseResultLocked:only, warehouseResultQuery:q, warehouseResultSummary:summary,
    warehouseResultList:list, warehouseResultReset:reset} = fields;
  assert.equal(summary.textContent, '14 件 · 黄锁 5 件');
  only.checked = true;
  only.onchange();
  assert.equal(summary.textContent, '黄锁 5 件');
  q.value = 'ＡＫ４７ fieldtested';
  q.oninput();
  assert.equal(summary.textContent, '黄锁 2 件');
  q.value = 'minimal fieldtested';
  q.oninput();
  assert.equal(summary.textContent, '没有匹配的饰品');
  assert.equal(list.innerHTML, '');
  assert.equal(reset.hidden, false);
  reset.onclick();
  assert.equal(reset.hidden, true);
  assert.equal(only.checked, false);
  assert.equal(q.value, '');
  assert.equal(summary.textContent, '14 件 · 黄锁 5 件');
});

test('旧页面缺少新按钮时仍能打开加扫，识别只有普通物品的记录', async () => {
  const {scans, fields, row} = fixture({previousTemplate:true, items:[{name:'手套武器箱'}]});
  await scans.history(row);
  fields.warehouseResultLocked.checked = true;
  fields.warehouseResultLocked.onchange();
  assert.equal(fields.warehouseResultSummary.textContent, '本次加扫无黄锁');
});

test('库存已显示同次加扫时间时只显示记录入口，其余时间和失败状态仍可读', async () => {
  const {scans, run, row} = fixture();
  const link = {setAttribute(name,value){this[name] = value;}};
  const trigger = {toggleAttribute(){}};
  const time = {dateTime:run.finished_at};
  const node = {isConnected:true, closest:()=>({querySelector:()=>time}),
    querySelector:selector=>selector === '[data-action=results]' ? link : trigger};
  const refresh = () => scans.hydrate({querySelectorAll:()=>[node]}, [row]);
  await refresh();
  assert.equal(link.textContent, '查看加扫记录');
  assert.match(link['aria-label'], /主仓.*21:15.*成功/);
  time.dateTime = '2026-12-28T07:00:00+08:00';
  await refresh();
  assert.equal(link.textContent, '加扫 12-27 21:15');
  run.status = 'failed';
  await refresh();
  assert.equal(link.textContent, '加扫失败 12-27 21:15');
});
