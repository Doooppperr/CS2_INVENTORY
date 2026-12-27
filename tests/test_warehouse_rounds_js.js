/* node --test tests/test_warehouse_rounds_js.js */
const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function fixture() {
  const events = new Map(), timers = new Map();
  const on = (key, fn) => events.set(key, fn);
  const env = {
    document: {hidden:false, getElementById:()=>({}), addEventListener:on},
    window: {addEventListener:on},
    setTimeout(fn, delay) {timers.set(fn,delay);return fn;},
    clearTimeout(fn) {timers.delete(fn);},
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../src/cs2_inventory/static/warehouse/rounds.js'),'utf8'), env);
  return {
    ...env.window.WarehouseRounds, timers,
    visibility(hidden) {env.document.hidden=hidden;events.get('visibilitychange')();},
    async tick() {
      assert.equal(timers.size,1);
      const fn=timers.keys().next().value;
      timers.clear();
      await fn();
    },
  };
}

test('首扫只读本人任务，暂停后台页，去重并合并完成刷新', async () => {
  const f=fixture(), requests=[], updates=[];
  let completed=false, refreshes=0;
  const follow=f.trackInitial({
    read:async path=>{requests.push(path);return {status:completed?'completed':'running'};},
    active:()=>true,
    update:(id,status)=>updates.push([id,status]),
    refresh:async()=>refreshes++,
  });
  follow(91,{id:7});
  follow(91,{id:7});
  follow(92,{id:8});
  follow(null,{id:9});
  f.visibility(true);
  assert.equal(f.timers.size,0);
  f.visibility(false);
  await f.tick();
  assert.deepEqual(updates,[[7,'running'],[8,'running']]);
  assert.deepEqual(requests,['api/jobs/91','api/jobs/92']);
  assert.equal(refreshes,0);
  completed=true;
  await f.tick();
  assert.equal(refreshes,1);
  assert.equal(f.timers.size,0);
  assert.equal(updates.length,4);
});

test('临时断网后重读任务，结束后只重试列表，不重复提交',async()=>{
  const f=fixture();
  let attempts=0, refreshes=0, state;
  const follow=f.trackInitial({
    active:()=>true,
    read:async()=>{ if(!attempts++)throw new Error('offline');return {status:'failed'}; },
    refresh:async()=>{ if(!refreshes++)throw new Error('offline'); },
    update:(_,status)=>{state=status;},
  });
  follow(1,{id:7});
  await f.tick();
  assert.equal(refreshes,0);
  await f.tick();
  assert.equal(state,'failed');
  assert.equal(refreshes,1);
  await f.tick();
  assert.equal(attempts,2);
  assert.equal(refreshes,2);
  assert.equal(f.timers.size,0);
});

test('切回仓库后继续跟进同一首扫，重复渲染只保留一次读取',async()=>{
  const f=fixture();
  let active=true, reads=0, refreshes=0;
  const follow=f.trackInitial({
    active:()=>active, read:async()=>{reads++;return {status:'completed'};},
    update:()=>{}, refresh:async()=>refreshes++,
  });
  follow(71,{id:7});
  active=false;
  await f.tick();
  assert.equal(reads,0);
  active=true;
  follow(71,{id:7});
  follow(71,{id:7});
  await f.tick();
  assert.equal(reads,1);
  assert.equal(refreshes,1);
  assert.equal(f.timers.size,0);
});

test('同仓退订再添加，旧任务晚到的回应不能改写本次首扫',async()=>{
  const f=fixture(), updates=[];
  let finish, refreshes=0;
  const follow=f.trackInitial({
    active:()=>true, read:path=>path==='api/jobs/81'
      ?new Promise(resolve=>{finish=resolve;}):Promise.resolve({status:'completed'}),
    update:(id,status)=>updates.push([id,status]),refresh:async()=>refreshes++,
  });
  follow(81,{id:8});
  const first=f.tick();
  follow(82,{id:8});
  finish({status:'cancelled'});
  await first;
  assert.deepEqual(updates,[]);
  assert.equal(refreshes,0);
  await f.tick();
  assert.deepEqual(updates,[[8,'completed']]);
  assert.equal(refreshes,1);
  assert.equal(f.timers.size,0);
});

test('历史来源、无观测、首扫状态互相独立',()=>{
  const f=fixture();
  assert.equal(f.sourceLabel({source:'regular',scan_source:'initial'}),'首扫');
  assert.equal(f.sourceLabel({source:'regular',scan_source:'scheduled'}),'定时');
  assert.equal(f.sourceLabel({source:'extra'}),'加扫');
  assert.equal(f.initialLabel('queued'),'首扫排队中');
  assert.equal(f.initialLabel('completed'),'');
  assert.equal(f.scanNotice({initial_scan_status:'queued',scan_status:'private'}),'首扫排队中');
  assert.equal(f.scanNotice({initial_scan_status:'failed',scan_status:'private'}),'库存未公开');
  assert.equal(f.scanNotice({initial_scan_status:'failed',scan_status:'failed'}),'首扫失败');
  assert.equal(f.scanNotice({scan_status:'failed',last_error:'raw'}),'本轮扫描失败');
  assert.equal(f.scanNotice({inventory_notice:'failed'}),'本轮扫描失败');
  assert.equal(f.scanNotice({inventory_notice:'private',initial_scan_status:'failed'}),'库存未公开');
  assert.equal(f.scanNotice({inventory_notice:'unrecognized'}),'');
  assert.equal(f.scanNotice({scan_status:'partial'}),'');
  const view=f.visibleInventory({inventory_sections:{protected:{total_items:null,items:[]}}},
    {only:true,matches:()=>true,limit:40});
  assert.equal(view.groups[0].known,false);
});

test('同轮按名称合并，黄锁筛选不计入同名普通物品，排序检索覆盖展示上限以外的库存',()=>{
  const f=fixture();
  const item=(name,count,protectedItem=false)=>({name,count,is_trade_protected:protectedItem});
  const data={sections_same_complete_round:true,inventory_sections:{
    protected:{items:[item('红线',5,true),item('水灵',2,true)],total_items:7},
    other:{items:[item('红线',9),item('箱子',20)],total_items:29},
  }};
  const rows=opts=>f.visibleInventory(data,{only:false,sort:'default',matches:()=>true,limit:40,...opts});
  const full=rows();
  assert.equal(full.count,3);
  assert.equal(full.groups[0].items.at(-1).name,'箱子');
  const locked=rows({only:true,sort:'count',limit:1});
  assert.equal(locked.count,2);
  assert.equal(locked.shown,1);
  assert.equal(locked.groups[0].items[0].locked,5);
  assert.equal(locked.groups[0].items[0].total,14);
  assert.equal(rows({sort:'count',limit:1}).groups[0].items[0].name,'箱子');
  assert.equal(rows({matches:name=>name==='水灵',limit:1}).groups[0].items[0].locked,2);
  data.sections_same_complete_round=false;
  assert.equal(rows().groups.length,2);
  assert.equal(rows({only:true}).groups.length,1);
});

test('移除和数量下降只显示一次',()=>{
  const f=fixture();
  const diff=f.changes({removed:[{name:'红线',count:2}],changed:[{name:'红线',before:3,after:1}]});
  assert.equal(diff.length,1);
  assert.equal(diff[0].v,'3 → 1 件');
});
