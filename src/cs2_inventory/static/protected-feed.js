/* 轮次改变才取新记录；搜索、按账号筛选和展开明细都在当前页完成。 */
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const currentLink = byId('signalCurrent');
  const esc = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = value => value == null ? '—' : value.toLocaleString('zh-CN');
  const stamp = value => new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(value));
  const batchSize = byId('legacyDashboard').dataset.view === 'protected' ? 12 : 6;
  const icon = name => '<svg class="ui-icon" aria-hidden="true"><use href="' +
    esc(byId('inventoryAnalysis').dataset.sprite) + '#' + name + '"/></svg>';
  let data, request, search, target, limit, base, read, sync, view, reader, followInventory;
  let latestDay, accountDays, accountError;
  let targetLabels=new Map(),sameNames=new Set();
  const marketKey=item=>item.market_name||item.name;
  function repeated(rows){
    const seen=new Set(),duplicates=new Set();
    for(const key of rows){if(seen.has(key))duplicates.add(key);else seen.add(key);}
    return duplicates;
  }
  const accountLabel=a=>targetLabels.get(String(a.target_id))||a.label;
  const variant=item=>sameNames.has(item.name)&&item.market_name?item.market_name:'';
  // 阅读进度仅属于当前历史条目；不保存饰品/账号名称、查询词或库存响应。
  let reading=history.state?.feedReading, moved=false;
  const readingRoute=location.pathname+location.search;
  if(reading){
    history.scrollRestoration='manual';
    for(const event of ['wheel','touchstart','pointerdown','keydown'])addEventListener(event,()=>{moved=true;},{once:true,passive:true});
  }
  const inventoryActions='li a, .signal-direct';
  function saveReading(event){
    const action=event.target.closest(inventoryActions+', #signalCurrent');
    if(!action || !data)return;
    const rows=[...byId('signalList').children], row=action.closest('details');
    // 单条记录的数量按钮与展开后的链接共用同一地址，返回时仍聚焦原入口。
    const link=action.matches('.signal-direct')?row.querySelector('li a'):action;
    const saved={user:reader,day:data.date,slot:data.slot,revision:data.revision,limit,
      open:rows.flatMap((d,i)=>d.open?[i]:[]),index:rows.indexOf(row),branch:row?[...row.querySelectorAll(inventoryActions)].indexOf(action):-1,
      offset:action.getBoundingClientRect().top,y:scrollY};
    followInventory(event,link,{feedReading:saved});
  }
  function restoreReading(saved){
    const rows=byId('signalList').children;
    for(const i of saved.open)if(rows[i])rows[i].open=true;
    const link=saved.index===-1?currentLink:rows[saved.index]?.querySelectorAll(inventoryActions)[saved.branch];
    requestAnimationFrame(()=>requestAnimationFrame(()=>{
      if(!moved){
        if(link){link.focus({preventScroll:true});scrollBy({top:link.getBoundingClientRect().top-saved.offset,behavior:'instant'});}
        else scrollTo({top:saved.y,behavior:'instant'});
      }
      history.scrollRestoration='auto';
    }));
  }
  function openKeys(){return new Set([...byId('signalList').querySelectorAll('details[open]')].map(d=>d.dataset.groupKey));}
  function reopen(keys){for(const d of byId('signalList').children)d.open=keys.has(d.dataset.groupKey);}
  function liveFocus(){
    const el=document.activeElement,group=el.closest('#signalList details');
    if(!group)return null;
    const direct=el.matches('.signal-direct'),action=direct?group.querySelector('li a'):el;
    return {view,group:group.dataset.groupKey,branch:action.dataset.branchKey??null,direct};
  }
  function restoreLiveFocus(point){
    const row=[...byId('signalList').children].find(el=>el.dataset.groupKey===point.group);
    if(!row||point.view!==view||document.activeElement!==document.body)return;
    const branch=[...row.querySelectorAll('a')].find(a=>a.dataset.branchKey===point.branch);
    // 后台换轮后，原来的单条归属可能已改变；此时只聚焦分组标题。
    const action=branch && point.direct ? row.querySelector('.signal-direct') : branch;
    (action||row.querySelector('summary')).focus({preventScroll:true});
  }
  function urlFields(params) {
    if(view==='accounts')params.set('group','accounts');else params.delete('group');
    for (const [k,v] of [['slot',byId('signalSlot').value],['focus_item',search],['focus_account',target]]) {
      if (v && (k !== 'slot' || v !== 'latest')) params.set(k,v); else params.delete(k);
    }
  }
  function notice(message='') {
    byId('signalNotice').textContent = message;
    byId('signalNotice').hidden = !message;
  }
  function clear() {
    request?.abort();
    data = latestDay = accountDays = accountError = null;
    if(byId('signalChosen'))byId('signalChosen').textContent='';
    byId('protectedFeed').dataset.empty='false';
    byId('signalUnitsLabel').textContent='新增黄锁';
    if(currentLink){currentLink.hidden=true;currentLink.href='';}
    for (const id of ['signalUnits','signalTypes','signalOwners']) byId(id).textContent = '—';
    for (const id of ['signalStamp','signalCoverage','signalList','signalResult']) byId(id).replaceChildren();
    for (const id of ['signalMore','signalClear','signalManage','signalRetry','signalPrevious']) byId(id).hidden = true;
    notice();
  }
  function monitorLink(a,name) {
    const params = new URLSearchParams({source:'dashboard', return_to:location.pathname+location.search, protected:'1'});
    if(name)params.set('item',name);
    const customer=new URLSearchParams(location.search).get('user_id');
    if(customer)params.set('subscriber_id',customer);
    return `${base.replace(/\/$/,'')}/monitors/${encodeURIComponent(a.target_id)}?${params}`;
  }
  function groupRow(key,label,preview,count,entries) {
    const single=entries.length===1;
    const amount=`<strong class="signal-count">+${num(count)}</strong>`;
    const {account,item}=entries[0];
    const action=single
      ? `<button type="button" class="signal-direct" title="查看库存" aria-label="查看${esc(accountLabel(account))}的${esc(item.name)}黄锁库存，新增 ${num(count)} 件">${amount}${icon('arrow-right')}</button>`
      : amount+icon('chevron-down');
    const branches=entries.map(({item,account})=>branch(item,account,single)).join('');
    const hint=preview?`<small>${esc(preview)}</small>`:'';
    return `<details class="signal-item${single?' signal-single':''}" data-group-key="${esc(key)}"><summary><span class="signal-name"><b>${esc(label)}${single?icon('chevron-down'):''}</b>${hint}</span>${action}</summary><ul>${branches}</ul></details>`;
  }
  function branch(item,a,single) {
    const byOwner=view==='accounts'&&!target,key=byOwner?marketKey(item):a.target_id;
    const times=`${stamp(a.baseline_at)} → ${stamp(a.scanned_at)}`;
    const meta=[byOwner&&variant(item),times].filter(Boolean).join(' · ');
    const detail=single?`<small>${times}</small>`
      : `<div><strong>${esc(byOwner?item.name:accountLabel(a))}</strong><small>${esc(meta)}</small></div><b>+${num(a.count)}</b>`;
    return `<li>${detail}<a data-branch-key="${esc(key)}" href="${esc(monitorLink(a,item.name))}">查看库存${icon('arrow-right')}</a></li>`;
  }
  function itemRow(item) {
    const labels=target?'':item.accounts.length===1?accountLabel(item.accounts[0]):
      item.accounts.slice(0,2).map(a=>`${accountLabel(a)} +${num(a.count)}`).join(' · ') + (item.accounts.length>2?` 等 ${num(item.accounts.length)} 个账号`:'');
    return groupRow(marketKey(item),item.name,[variant(item),labels].filter(Boolean).join(' · '),item.count,item.accounts.map(account=>({item,account})));
  }
  function byAccount(items) {
    const groups=new Map();
    for(const item of items)for(const account of item.accounts){
      const id=account.target_id;
      if(!groups.has(id))groups.set(id,{id,label:accountLabel(account),count:0,entries:[]});
      const group=groups.get(id);
      group.count+=account.count;group.entries.push({item,account});
    }
    return [...groups.values()].sort((a,b)=>b.count-a.count || a.label.localeCompare(b.label,'zh-CN') || a.id-b.id);
  }
  function accountRow(group) {
    const entries=group.entries.sort((a,b)=>b.account.count-a.account.count || a.item.name.localeCompare(b.item.name,'zh-CN'));
    const first=entries[0];
    const preview=entries.length===1?[first.item.name,variant(first.item)].filter(Boolean).join(' · ')
      :`${num(entries.length)} 种 · ${first.item.name} +${num(first.account.count)}`;
    return groupRow(group.id,group.label,preview,group.count,entries);
  }
  // 只计算同一账号有前后两次扫描的新增项。首次库存即使带有数量也不参与汇总。
  function selection(items,scope,term) {
    const comparable=new Set(scope.filter(a=>a.scanned_at&&a.baseline_at).map(a=>a.target_id));
    const matches=window.InventoryItemSearch.compile(term);
    const filtered=[];
    let hasChanges=false;
    for(const item of items){
      const accounts=item.accounts.filter(a=>{
        if(!comparable.has(a.target_id)||!a.scanned_at||!a.baseline_at||!(a.count>0))return false;
        hasChanges=true;
        return matches(item.name,item.market_name,accountLabel(a));
      });
      if(accounts.length)filtered.push({...item,accounts,count:accounts.reduce((sum,a)=>sum+a.count,0)});
    }
    filtered.sort((a,b)=>b.count-a.count||b.accounts.length-a.accounts.length||a.name.localeCompare(b.name,'zh-CN'));
    return {filtered,hasChanges,compared:comparable.size};
  }
  function paint() {
    if (!data) return;
    const {items,targets}=data;
    const scope = target ? targets.filter(a=>String(a.target_id)===target) : targets;
    const observed = scope.filter(a=>a.scanned_at);
    const term=search.trim();
    const {filtered,hasChanges,compared}=selection(items,scope,term);
    const units=filtered.reduce((sum,i)=>sum+i.count,0);
    const owners=new Set(filtered.flatMap(i=>i.accounts.map(a=>a.target_id))).size;
    const updated=observed.reduce((latest,a)=>a.scanned_at>latest?a.scanned_at:latest,'');
    // 已明确选中一个仓库时直接列物品，取消筛选后恢复原来的跨仓分组。
    const grouping=view==='accounts'&&!target, rows=grouping?byAccount(filtered):filtered;
    byId('signalViews').hidden=!!target;
    // 只有已扫描且归属唯一的仓库能直达。无基准不代表有新增，也不一定是首扫。
    const current=currentLink && scope.length===1 && observed.length===1 && !compared ? observed[0] : null;
    if(currentLink){
      currentLink.hidden=!current;
      currentLink.href=current?monitorLink(current):'';
    }
    byId('signalUnitsLabel').textContent=current?accountLabel(current):
      target?(term?'本账号匹配':'本账号新增'):(term?'匹配黄锁':'新增黄锁');
    byId('signalTypesLabel').textContent='饰品';
    byId('signalList').innerHTML=rows.slice(0,limit).map(grouping?accountRow:itemRow).join('');
    byId('signalUnits').textContent=num(compared ? units : null);
    byId('signalTypes').textContent=num(compared ? filtered.length : null);
    byId('signalOwners').textContent=num(compared ? owners : null);
    byId('signalCoverage').textContent=scope.length>1 ? `已对比 ${compared} / ${scope.length} 个账号` : '';
    const chosen=byId('signalChosen');
    if(chosen)chosen.textContent=target && scope.length ? accountLabel(scope[0]) : '';
    byId('protectedFeed').dataset.single=String(scope.length===1);
    byId('protectedFeed').dataset.empty=String(!scope.length);
    byId('signalStamp').textContent=updated?`更新于 ${stamp(updated)}`:'';
    byId('signalMore').hidden=rows.length<=limit;
    const unit=grouping?'个账号':'种';
    byId('signalMore').textContent=`再看 ${Math.min(batchSize,Math.max(0,rows.length-limit))} ${unit} · 共 ${rows.length} ${unit}`;
    const singleWithoutComparison=targets.length===1 && scope.length===1 && !compared;
    byId('signalTools').hidden=!term && (singleWithoutComparison || (!targets.length && !target));
    byId('signalResult').textContent=compared?`新增 ${num(units)} 件，${num(filtered.length)} 款饰品，${num(owners)} 个账号`:'';
    byId('signalClear').hidden=!(term || target);
    const customer=new URLSearchParams(location.search).has('user_id');
    byId('signalManage').hidden=!!targets.length || data.scope!=='mine' || customer;
    byId('signalPrevious').hidden=!scope.length || !!observed.length || byId('date').value<=byId('date').min;
    if (accountError && latestDay && missingFromDay(latestDay)) {
      notice(`该账号最近一轮读取失败：${accountError.message}`);
      byId('signalRetry').hidden=false;
    }
    else if (target && !scope.length) notice('该账号不在当前监控范围。');
    else if (!scope.length) notice(customer?'该用户还没有监控对象。':'还没有监控对象。');
    else if (!observed.length) notice(target?'该账号本轮暂无可用的扫描结果。':'所选轮次暂无可用的扫描结果。');
    else if (!compared) notice(current?'暂无上次记录，无法对比。':'本轮暂无可对比记录。');
    else if (!hasChanges) notice(target?'该账号本轮没有新增黄锁。':'本轮没有新增黄锁。');
    else if (!filtered.length) notice('没有匹配的黄锁动态。');
    else notice();
  }
  // “最近一天”是整个范围的日期。跨日加扫或个人首扫之后，其他仓库可能还停留在昨晚。
  // 仅在所选仓库当天没有记录时读取各仓最近一轮。绝不把不同日期的数量相加。
  function missingFromDay(day) {
    return target && day.summary?.observed_accounts && day.targets.some(a=>String(a.target_id)===target&&!a.scanned_at);
  }
  function useLatest() {
    data=latestDay;
    if(accountDays && missingFromDay(latestDay)){
      const row=accountDays.targets.find(a=>String(a.target_id)===target);
      const date=row?.scanned_at?.slice(0,10);
      if(date && date>=byId('date').min && date<=latestDay.date){
        data={...accountDays,date};
      }
    }
    byId('date').value=data.date;
    sameNames=repeated(data.items.map(item=>item.name));
    sync();
  }
  function changeTarget(){
    limit=batchSize;
    if(latestDay){
      accountError=null;
      byId('signalRetry').hidden=true;
      if(!accountDays && missingFromDay(latestDay)){
        sync();return refresh({recent:true,knownDay:latestDay});
      }
      useLatest();
    }else sync();
    paint();
  }
  async function refresh({recent=false,background=false,knownDay=null}={}) {
    if(background && data)request?.abort();else clear();
    request = new AbortController();
    const {signal} = request, query = new URLSearchParams({date:recent?'recent':byId('date').value,scope:byId('scope').value,slot:byId('signalSlot').value});
    byId('protectedFeed').setAttribute('aria-busy','true');if(!background)notice('正在读取本轮记录…');
    try {
      const customer=new URLSearchParams(location.search).get('user_id');
      if (customer) query.set('user_id', customer);
      const load=()=>read(`${byId('dashboard').dataset.protected}?${query}`, {signal});
      const result=knownDay || await load();
      if (signal.aborted) return;
      let others,failedAccount;
      if(recent && missingFromDay(result)){
        query.delete('date');
        try{others=await load();}
        catch(error){
          // 当前日已读成功。保留账号选择和清除筛选，用户可以直接回到当天汇总。
          if(background && missingFromDay(result))throw error;
          failedAccount=error;
        }
        if(signal.aborted)return;
      }
      const expanded=background?openKeys():null;
      // 在实际替换前取当前焦点，慢请求期间读者已选择的另一个控件优先。
      const focus=background&&data?.scope===result.scope?liveFocus():null;
      if(recent){latestDay=result;accountDays=others;accountError=failedAccount;useLatest();}
      else{data=result;latestDay=accountDays=null;sameNames=repeated(data.items.map(item=>item.name));}
      const saved=reading && readingRoute===location.pathname+location.search && reading.user===reader && reading.day===data.date && reading.slot===data.slot && reading.revision===data.revision ? reading : null;
      if(reading&&!saved)history.scrollRestoration='auto';
      reading=null;
      if(!background)limit=saved?saved.limit:batchSize;
      byId('signalRetry').hidden=true;
      const select=byId('signalTarget');
      select.replaceChildren(new Option('全部账号',''));
      const accounts=[...result.targets].sort((a,b)=>a.label.localeCompare(b.label,'zh-CN'));
      const sameAccounts=repeated(accounts.map(a=>a.label));
      targetLabels=new Map(accounts.map(a=>[String(a.target_id),sameAccounts.has(a.label)?`#${a.target_id} · ${a.label}`:a.label]));
      accounts.forEach(a=>select.add(new Option(accountLabel(a),String(a.target_id))));
      if (target && !accounts.some(a=>String(a.target_id)===target)) {
        const unavailable=new Option('不在当前范围的账号',target);
        unavailable.disabled=true;select.add(unavailable);
      }
      select.value=target;paint();
      if(expanded?.size)reopen(expanded);
      if(focus)restoreLiveFocus(focus);
      if(saved)restoreReading(saved);
      return true;
    } catch (error) {
      if (signal.aborted) return;
      notice(`新增记录读取失败：${error.message}`);byId('signalRetry').hidden=false;
    } finally {
      if (!signal.aborted) byId('protectedFeed').setAttribute('aria-busy','false');
    }
  }
  function syncSlot(){
    const value=byId('signalSlot').value;
    for(const button of byId('slotRail').children)button.setAttribute('aria-pressed',String(button.dataset.slotChoice===value));
  }
  function init({get,syncUrl,query,pinDate,retry,userId,navigate}) {
    reader=userId;followInventory=navigate;byId('signalList').addEventListener('click',saveReading);
    currentLink?.addEventListener('click',saveReading);
    read=get;sync=syncUrl;limit=batchSize;base=byId('dashboard').dataset.app;
    const slot=byId('signalSlot'), input=byId('signalSearch'), select=byId('signalTarget');
    view=query.get('group')==='accounts'?'accounts':'items';
    const toggles=byId('signalViews').querySelectorAll('[data-feed-view]');
    const markView=()=>toggles.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.feedView===view)));
    markView();
    toggles.forEach(b=>b.onclick=()=>{if(b.dataset.feedView!==view){view=b.dataset.feedView;limit=batchSize;markView();sync();paint();}});
    slot.value=['07','14','21'].includes(query.get('slot'))?query.get('slot'):'latest';
    search=input.value=query.get('focus_item')||'';target=query.get('focus_account')||'';
    const rail=byId('slotRail');rail.replaceChildren();
    for(const option of slot.options){
      const button=document.createElement('button');button.type='button';
      button.dataset.slotChoice=option.value;button.textContent=option.textContent;
      button.onclick=()=>{
        if(slot.value!==option.value){slot.value=option.value;slot.dispatchEvent(new Event('change'));}
      };rail.append(button);
    }
    byId('slotControl').classList.add('enhanced');syncSlot();
    slot.onchange=()=>{pinDate();sync();refresh();};
    input.oninput=event=>{
      if(event.isComposing||search===input.value)return;
      search=input.value;limit=batchSize;sync();paint();
    };
    input.addEventListener('compositionend',input.oninput);
    select.onchange=()=>{target=select.value;changeTarget();};
    byId('signalClear').onclick=()=>{
      search=input.value='';target=select.value='';changeTarget();
      if(!byId('signalTools').hidden)input.focus();
      else (currentLink&&!currentLink.hidden?currentLink:byId('followLatest')).focus();
    };
    byId('signalMore').onclick=()=>{const previous=limit,expanded=openKeys();limit+=batchSize;paint();reopen(expanded);byId('signalList').children[previous]?.querySelector('summary').focus();};
    byId('signalPrevious').onclick=()=>{const date=byId('date');date.stepDown();date.dispatchEvent(new Event('change'));};
    byId('signalRetry').onclick=retry;
  }
  window.ProtectedFeed={init,syncSlot,refresh,clear,urlFields,get revision(){return data?.revision;}};
})();
