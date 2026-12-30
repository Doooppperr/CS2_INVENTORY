const T={private:"已私密",partial:"待核验",login:'\u767b\u5f55',ready:'\u5c31\u7eea',queued:'\u6392\u961f\u4e2d',running:'\u626b\u63cf\u4e2d',failed:'\u5931\u8d25',pending:'\u7b49\u5f85\u626b\u63cf',unknown:'\u672a\u77e5'};
const adminSections=['overview','users','targets','qq'];
const params=new URLSearchParams(location.search),positiveInt=(value,fallback=1)=>{const parsed=Number.parseInt(value,10);return Number.isInteger(parsed)&&parsed>0?parsed:fallback},validAdminSection=value=>adminSections.includes(value)?value:'overview';
const queryRecordId=value=>Number.isSafeInteger(Number(value)) && Number(value)>0?Number(value):0;
const state={historyJob:queryRecordId(params.get('job')),historyFocus:queryRecordId(params.get('focus_job')),csrf:'',user:null,page:positiveInt(params.get('page')),pages:1,currentView:'monitors',currentTarget:null,detail:null,comparison:null,detailSource:['admin','dashboard'].includes(params.get('source'))?params.get('source'):'monitors',queryHistoryPage:positiveInt(params.get('query_page')),adminSection:validAdminSection(params.get('section')),adminUserPage:positiveInt(params.get('user_page')),adminUserPages:1,adminUserQuery:params.get('user_q')||'',adminUserState:params.get('user_state')||'',adminUserTask:['create','codes'].includes(params.get('user_task'))?params.get('user_task'):'list',adminTargetPage:positiveInt(params.get('target_page')),adminTargetPages:1,adminTargetQuery:params.get('target_q')||'',adminOrder:['recent_scan','subscribers'].includes(params.get('order'))?params.get('order'):'newest',adminFailedBatch:params.get('failed_batch'),adminSubscriber:params.get('subscriber_id')??params.get('user_id'),resetUserId:null,remarkTargetId:null};
const $=id=>document.getElementById(id),esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const detailMatch=location.pathname.match(/\/(?:app\/)?monitors\/(\d+)\/?$/);let basePath=location.pathname.replace(/(?:app\/)?monitors\/\d+\/?$/,'').replace(/app\/?$/,'');if(!basePath.endsWith('/'))basePath+='/';const appUrl=path=>basePath+String(path).replace(/^\//,''),consoleUrl=path=>{const value=String(path||'').replace(/^\//,'');return appUrl(value.startsWith('?')?`app${value}`:`app/${value}`)};
async function api(path,options={}){options.headers={...(options.headers||{}),'X-CSRF-Token':state.csrf};if(options.body&&!options.headers['Content-Type'])options.headers['Content-Type']='application/json';const r=await fetch(appUrl(path),options);const d=await r.json().catch(()=>({error:'\u54cd\u5e94\u683c\u5f0f\u9519\u8bef'}));if(!r.ok)throw Object.assign(new Error(d.error||`\u8bf7\u6c42\u5931\u8d25 ${r.status}`),{status:r.status});return d}
function fmt(v){return v?new Date(v).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'--'}function statusText(s){return T[s]||s||T.unknown}function toast(text,ok=true){const e=$('toast');e.textContent=text;e.className=`toast ${ok?'ok':'bad'}`;clearTimeout(toast.timer);toast.timer=setTimeout(()=>e.classList.add('hidden'),3200)}function msg(text,ok=false){$('message').className=ok?'success':'error';$('message').textContent=text||''}async function busy(b,text,fn){const old=b.textContent;b.disabled=true;b.textContent=text;try{return await fn()}finally{b.disabled=false;b.textContent=old}}
function rootStateUrl(view=state.currentView){const next=new URLSearchParams();next.set('view',view);if(['monitors','subscriptions'].includes(view)){next.set('page',String(state.page));warehouse.fields(next,false);const q=$('monitorSearch').value;if(q)next.set('q',q);}else if(view==='queryHistory'){return historyUrl(state.queryHistoryPage,state.historyJob,state.historyFocus);}else if(view==='admin'){next.set('section',state.adminSection);if(state.adminSection==='users'){if(state.adminUserTask!=='list')next.set('user_task',state.adminUserTask);if(state.adminUserTask==='codes')codeHistory.urlFields(next);if(state.adminUserQuery)next.set('user_q',state.adminUserQuery);if(state.adminUserState)next.set('user_state',state.adminUserState);next.set('user_page',String(state.adminUserPage))}if(state.adminSection==='targets'){next.set('target_page',String(state.adminTargetPage));targetScopeFields(next);if(state.adminTargetQuery)next.set('target_q',state.adminTargetQuery)}}return consoleUrl(`?${next}`)}function syncRootUrl(){
 if(detailMatch)return;
 const anchor=state.currentView==='admin'&&state.adminSection==='overview'&&location.hash==='#diskUsage'?'#diskUsage':'';
 const url=rootStateUrl()+anchor,saved=history.state?.inventoryList;
 history.replaceState({...history.state,inventoryList:saved?.url===url?saved:null},'',url);
 window.MonitorScope?.refreshWarehouseLinks();
}
// 每个历史条目独立保存位置；详情返回凭据仅在当前标签页内有效。
const listReturnPrefix='cs2-inventory-list-return:';
let listRestoreCancelled=false;
function readListReturn(token){
 if(!/^[a-z0-9-]{1,80}$/i.test(token||''))return null;
 try{return JSON.parse(sessionStorage.getItem(listReturnPrefix+token));}catch{return null;}
}
const pendingListRestore=detailMatch?null:(readListReturn(params.get('restore'))||history.state?.inventoryList);
if(pendingListRestore&&'scrollRestoration' in history)history.scrollRestoration='manual';
for(const event of ['wheel','touchstart','pointerdown','keydown']){
 addEventListener(event,()=>{listRestoreCancelled=true;},{once:true,passive:true});
}
function validListReturn(saved){
 if(!saved||saved.userId!==state.user?.id||!Number.isFinite(saved.y)||saved.y<0||
    !Number.isFinite(saved.x)||saved.x<0||!Number.isFinite(saved.at)||Date.now()-saved.at>30*60*1000)return false;
 try{const url=new URL(saved.url,location.origin);return url.origin===location.origin&&url.pathname===consoleUrl('').replace(/\/$/,'');}catch{return false;}
}
function rememberWarehouse(focusTarget,focusLink,growth){
 syncRootUrl();
 const toggle=$(state.currentView==='admin'?'adminTargetFiltersToggle':'monitorFiltersToggle');
 const filtersOpen=toggle.getAttribute('aria-expanded')==='true';
 const saved={url:rootStateUrl(),focusTarget,focusLink,growth,filtersOpen,x:window.scrollX,y:window.scrollY,userId:state.user.id,at:Date.now()};
 history.replaceState({...history.state,inventoryList:saved},'',saved.url);
 return saved;
}
$('monitorList').addEventListener('click',event=>{
 const link=event.target.closest('a.card-round');
 if(!link||event.defaultPrevented||event.button||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
 rememberWarehouse(Number(link.closest('article').dataset.target),'round');
});
function navigateToInventory(path,focusTarget,growth){
 const focusLink=document.activeElement?.id==='monitorLockedLink'?'summary':
    new URL(consoleUrl(path),location.origin).searchParams.get('protected')==='1'?'locked':
    document.activeElement?.classList.contains('stock-open')?'stock':'name';
 const saved=rememberWarehouse(focusTarget,focusLink,growth);
 const token=Date.now().toString(36)+'-'+Math.random().toString(36).slice(2);
 try{
  // 清理过期凭据，避免长期使用后占满 sessionStorage。
  for(let i=sessionStorage.length-1;i>=0;i--){const key=sessionStorage.key(i);if(key?.startsWith(listReturnPrefix)){
   let old;try{old=JSON.parse(sessionStorage.getItem(key));}catch{}
   if(!old||!Number.isFinite(old.at)||Date.now()-old.at>30*60*1000)sessionStorage.removeItem(key);
  }}
  sessionStorage.setItem(listReturnPrefix+token,JSON.stringify(saved));
  path+='&return='+encodeURIComponent(token);
 }catch{/* 存储被禁用时仍允许打开详情，浏览器后退使用 history.state。 */}
 location.href=consoleUrl(path);
}
// 只有从本站看板实际点进本标签页，才返回上一历史条目；复制链接、另开标签走普通看板链接。
const feedFrom=params.get('feed_from');
if(detailMatch && feedFrom && history.length>1 && document.referrer){
 try{
  const parent=new URL(document.referrer);
  if(parent.origin===location.origin && parent.pathname===consoleUrl('dashboard') && sessionStorage.getItem('cs2:feed-return')===feedFrom){
   history.replaceState({...history.state,feedFrom},'');sessionStorage.removeItem('cs2:feed-return');
  }
 }catch{}
}
function dashboardReturnUrl(){
 const back=window.WorkspaceNavigation.destination(params.get('return_to'),basePath);
 const url=new URL(back,location.origin);
 return url.pathname===consoleUrl('dashboard')?url:new URL(consoleUrl('dashboard'),location.origin);
}
function detailOrigin(){
 if(state.detailSource==='dashboard'){
  return dashboardReturnUrl().searchParams.get('a_view')==='protected'
    ? {section:'protected',label:'返回黄锁动态'} : {section:'dashboard',label:'返回饰品分析'};
 }
 if(state.detailSource==='admin'){
  const filtered=state.adminSubscriber!==null||state.adminFailedBatch!==null;
  return {section:'monitors',label:filtered?'返回仓库列表':'返回全部监控'};
 }
 return {section:'monitors',label:state.user.can_view_inventory_diagnostics?'返回仓库':'返回我的监控'};
}
function returnFromInventory(){
 if(state.detailSource==='dashboard'){
  if(feedFrom && history.state?.feedFrom===feedFrom && history.length>1){history.back();return;}
  location.href=dashboardReturnUrl().href;return;
 }
 const token=params.get('return'),saved=readListReturn(token);
 if(validListReturn(saved)){
  // 确认上一个历史条目就是来时的列表，避免“返回”之后浏览器后退又打开同一详情。
  const nav=window.navigation, prior=nav?.entries()[nav.currentEntry?.index-1];
  if(prior?.url===new URL(saved.url,location.origin).href){history.back();return;}
  location.href=saved.url+'&restore='+encodeURIComponent(token);return;
 }
 if(state.detailSource==='admin'){state.adminSection='targets';location.href=rootStateUrl('admin');}
 else location.href=rootStateUrl('monitors');
}
async function restoreListPosition(){
 const saved=pendingListRestore;
 if(validListReturn(saved)&&saved.url===rootStateUrl()){
  if(!listRestoreCancelled&&saved.filtersOpen){
   $(state.currentView==='admin'?'adminTargetFiltersToggle':'monitorFiltersToggle').setAttribute('aria-expanded','true');
  }
  // 必须等列表和布局完成；加载期间用户已滚动时不抢夺位置。
  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  let link=Number.isSafeInteger(saved.focusTarget)?document.querySelector('.target-open[data-id="'+saved.focusTarget+'"],.card-open[data-id="'+saved.focusTarget+'"]'):null;
  if(!listRestoreCancelled&&link&&saved.growth)link=await AdminTargetGrowth.resume(link.closest('article'),saved.growth)||link;
  else if(link&&saved.focusLink==='summary'&&$('monitorLockedLink')?.hasAttribute('href'))link=$('monitorLockedLink');
  else if(link&&saved.focusLink==='round')link=link.closest('article').querySelector('.card-round')||link;
  else if(link&&['locked','stock'].includes(saved.focusLink))link=link.closest('article').querySelector('.'+saved.focusLink+'-open')||link;
  if(!listRestoreCancelled){link?.focus({preventScroll:true});window.scrollTo({left:saved.x,top:saved.y,behavior:'instant'});history.replaceState({...history.state,inventoryList:saved},'',saved.url);}
 }
 if('scrollRestoration' in history)history.scrollRestoration='auto';
}
addEventListener('pageshow',event=>{if(event.persisted&&'scrollRestoration' in history)history.scrollRestoration='auto';});
function adminHeading(){
 const title={overview:'运行概况',targets:'全部监控',qq:'QQ 群通知',users:{list:'客户与权益',create:'创建客户',codes:'续期码管理'}[state.adminUserTask]}[state.adminSection];
 $('workspaceTitle').classList.add('detail-sr-title');
 $('workspaceTitle').textContent=title;document.title=title+' · 管理后台 · 0CD';
}
function showAdminSection(section){
 const privileged=state.user.can_view_inventory_diagnostics;
 $('adminQqTab').hidden=!privileged;
 state.adminSection=section==='qq'&&!privileged?'overview':validAdminSection(section);
 if(state.currentView==='admin')adminHeading();
 for(const name of adminSections){
  const active=name===state.adminSection, prefix='admin'+name[0].toUpperCase()+name.slice(1);
  $(prefix+'Page').classList.toggle('hidden',!active);
  const tab=$(prefix+'Tab');
  tab.classList.toggle('active',active);tab.classList.toggle('ghost',!active);
  if(active)tab.setAttribute('aria-current','page');else tab.removeAttribute('aria-current');
 }
}
function showView(v){
 state.currentView=v;
 $('entitlementPanel').classList.toggle('hidden',!['monitors','subscriptions'].includes(v));
 for(const [name,id] of [['monitors','monitorView'],['subscriptions','monitorView'],['admin','adminView'],['detail','detailView'],['query','queryView'],['queryHistory','queryHistoryView']]){
  if(name==='subscriptions')continue;
  $(id).classList.toggle('hidden',name==='monitors'?!['monitors','subscriptions'].includes(v):v!==name);
 }
 warehouse.showAdd(v==='subscriptions');
 $('inventoryHeading').textContent=v==='subscriptions'?'订阅列表':'库存概览';
 const inAdmin=['admin','query','queryHistory'].includes(v)||(v==='detail'&&state.detailSource==='admin');
 $('mainTabs').classList.add('hidden');
 $('adminNav').classList.toggle('hidden',!inAdmin||v==='detail');
 const isQuery=['query','queryHistory'].includes(v);
 const isTarget=v==='admin'&&state.adminSection==='targets';
 $('adminNav').dataset.mode=isQuery?'query':isTarget?'warehouse':'system';
 const origin=v==='detail'?detailOrigin():null;
 window.WorkspaceNavigation.activate(origin?.section||(isQuery?'query':isTarget?'monitors':inAdmin?'admin':'monitors'));
 $('workspaceTitle').classList.toggle('detail-sr-title',['detail','monitors','subscriptions','query','queryHistory'].includes(v));
 $('workspaceTitle').textContent=v==='detail'?'库存详情':inAdmin?'管理后台':'我的监控';
 if(v==='query')$('workspaceTitle').textContent='实时库存查询';
 if(v==='queryHistory')$('workspaceTitle').textContent='查询历史';
 document.title=$('workspaceTitle').textContent+' · 0CD';
 if(origin)$('backDetail').querySelector('span').textContent=origin.label;
 for(const [id,view] of [['monitorTab','monitors'],['subscriptionsTab','subscriptions'],['queryTab','query'],['queryHistoryTab','queryHistory']]){
  const active=v===view;$(id).classList.toggle('active',active);$(id).classList.toggle('ghost',!active);
  if(active)$(id).setAttribute('aria-current','page');else $(id).removeAttribute('aria-current');
 }
 for(const id of ['queryTab','queryHistoryTab'])$(id).classList.toggle('hidden',!state.user?.can_query_inventory);
 document.querySelector('.nav-divider').classList.toggle('hidden',!state.user?.can_query_inventory);
 if(v==='admin')showAdminSection(state.adminSection);
}
async function rootView(v){
 if(!['monitors','subscriptions','admin','query','queryHistory'].includes(v))v='monitors';
 if(v==='admin'&&state.user?.role!=='admin')v='monitors';
 if(['query','queryHistory'].includes(v)&&!state.user?.can_query_inventory)v='monitors';
 showView(v);syncRootUrl();
 if(v==='admin')await loadAdmin();else if(v==='queryHistory')await loadQueryHistory();else if(v==='query')adminInstant.resume();else await loadMonitors();
}
function renderEntitlement(e){if(!e)return;const names={admin:'\u7ba1\u7406\u5458',internal:'\u5185\u90e8\u2014\u6c38\u4e45',monthly:'\u6708\u5ea6',annual:'\u5e74\u5ea6',permanent:'\u6c38\u4e45'};let title=names[e.plan]||names[e.status]||names[e.kind]||e.status,text='';$('entitlementPanel').classList.toggle('readonly-banner',e.status==='grace');if(e.status==='grace'){text=`\u5df2\u4e8e ${fmt(e.expires_at)} \u5230\u671f \u6570\u636e\u5df2\u51bb\u7ed3 \u8bf7\u5728 ${fmt(e.grace_ends_at)} \u524d\u4f7f\u7528\u9080\u8bf7\u7801\u7eed\u671f`}else if(e.status==='expired'){text='\u76d1\u63a7\u6570\u636e\u5df2\u6e05\u7406 \u4f7f\u7528\u9080\u8bf7\u7801\u53ef\u91cd\u65b0\u5f00\u59cb'}else{text=e.monitor_limit==null?`\u5df2\u7528 ${e.monitor_count} / \u65e0\u9650`:`\u5df2\u7528 ${e.monitor_count} / ${e.monitor_limit}${e.expires_at?` \u6709\u6548\u81f3 ${fmt(e.expires_at)}`:''}`}$('entitlementTitle').innerHTML=`<span class="plan-badge">${esc(title)}</span>`;$('entitlementText').textContent=text;$('addMonitor').disabled=!e.can_add_monitor;$('steamid').disabled=!e.can_add_monitor;if(!e.can_add_monitor&&e.add_block_reason)msg(e.add_block_reason);$('activationCard').classList.toggle('hidden',['admin','internal','active_permanent'].includes(e.status));if(['grace','expired'].includes(e.status))$('activationCard').open=true}
async function boot(){
 const d=await api('api/bootstrap');
 state.csrf=d.csrf_token;
 state.user=d.user;
 $('maintenance').classList.toggle('hidden',!d.maintenance);
 $('maintenance').textContent=d.maintenance_message;
 if(!state.user){location.href=appUrl(`?auth=login&next=${encodeURIComponent(location.pathname+location.search)}`);return;}
 // 根据上次监控范围在当前页面初始化，避免重复加载页面和登录态。
 if(!detailMatch&&!params.has('view')&&location.hash!=='#admin'){
  const entry=new URL(window.MonitorScope.route('monitors', window.MonitorScope.choose(state.user)),location.origin);
  for(const [key,value] of entry.searchParams)params.set(key,value);
  state.adminSection=validAdminSection(params.get('section'));
  state.adminSubscriber=params.get('subscriber_id');
  history.replaceState(history.state,'',entry);
 }
 $('app').classList.remove('hidden');
 window.WorkspaceNavigation.init({user:state.user,csrf:state.csrf,active:'monitors'});
 renderEntitlement(state.user.entitlement);
 $('monitorSearch').value=params.get('q')||'';
 if(detailMatch){showView('detail');await openDetail(Number(detailMatch[1]));return;}
 const requested=params.get('view')||(location.hash==='#admin'?'admin':'monitors');
 await rootView(requested);
 await restoreListPosition();
}
function monitorEmptyState(entitlement){
 const filtered=Boolean($('monitorSearch').value.trim());
 const title=filtered?'没有找到匹配的监控对象':'还没有监控对象';
 const action=filtered?'清除搜索':(entitlement?.can_add_monitor?'添加第一个监控':'');
 return '<div class="empty monitor-empty"><strong>'+title+'</strong>'+(action?'<button id="monitorEmptyAction" type="button" class="ghost">'+action+'</button>':'')+'</div>';
}
const monitorClock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
function monitorTime(value){return value?monitorClock.format(new Date(value)):'—';}
function cardTime(value){return value?`<time class="meta" datetime="${esc(value)}" title="${esc(fmt(value))}">${esc(monitorTime(value))}</time>`:'';}

function refreshWarehouses() {
 if (state.currentView === 'admin') return loadAdmin();
 if (state.currentView === 'detail') return;
 return loadMonitors();
}
const warehouse = WarehouseList.bind({
 api, state, esc, fmt, cardTime, consoleUrl, appUrl, params, toast,
 pathFor: (id, admin) => admin ? targetDetailPath(id) : monitorDetailPath(id),
 adminLink: (id, href, name) => `<a class="outline-primary target-open" href="${href}" data-id="${id}" aria-label="查看${name}的库存">${name}</a>`,
 navigate: navigateToInventory, refresh: refreshWarehouses, remark: openRemark,
 resetPage(admin) {
  if (admin) state.adminTargetPage=1;
  else state.page=1;
  refreshWarehouses().catch(error=>toast(error.message,false));
 }
});
let monitorRead=0, addedMonitor, displayedMonitorQuery;
const isPersonalList=()=>['monitors','subscriptions'].includes(state.currentView);
const followFirstScan=WarehouseRounds.trackInitial({
 read: api,
 active: isPersonalList,
 update(id, status) {
  const label=WarehouseRounds.initialLabel(status);
  const current=$('monitorList').querySelector(`[data-target="${Number(id)}"] [data-initial-status]`);
  if(label&&current)current.textContent=label;
  if(addedMonitor?.id===id) {
   if(status==='unavailable')addedMonitor=null;
   else addedMonitor.initial_scan_status=status;
   renderFirstScan();
  }
 },
 async refresh(){
  await loadMonitors(true);
  // 首扫期间换了搜索条件，或置顶仓库已排满首页时，仅为添加结果补取该仓的轻量数据。
  const row=addedMonitor;
  if(!row||!isPersonalList()||!['completed','failed'].includes(row.initial_scan_status)
      ||state.monitors?.some(m=>m.id===row.id))return;
  const data=await api('api/monitors?'+new URLSearchParams({q:row.steamid}),{cache:'no-store'});
  if(row!==addedMonitor||!isPersonalList())return;
  addedMonitor=data.items.find(m=>m.id===row.id)||null;
  renderFirstScan();
 }
});
function renderFirstScan(){
 const node=$('firstScanUpdates');
 if(!addedMonitor || state.monitors?.[0]?.id===addedMonitor.id){node.replaceChildren();return;}
 const row=addedMonitor, completed=row.initial_scan_status==='completed';
 const n=completed?null:row.inventory_sections?.protected?.total_items;
 const name=row.remark||row.persona_name||row.steamid;
 const active=completed?'':WarehouseRounds.scanNotice(row);
 const label=active || (n!=null?`黄锁 ${n.toLocaleString('zh-CN')} 件`:completed?'首扫完成':'已添加');
 const path=monitorDetailPath(row.id)+(n>0?'&protected=1':'');
 const link=document.createElement('a'), close=document.createElement('button');
 link.href=consoleUrl(path);
 link.textContent=`${name} · ${label}`;
 link.onclick=e=>{
  if(e.button||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
  e.preventDefault();
  navigateToInventory(path,row.id);
 };
 close.type='button';
 close.className='ghost';
 close.setAttribute('aria-label','关闭添加结果');
 close.innerHTML=`<svg class="ui-icon" aria-hidden="true"><use href="${esc(appUrl('static/ui/reicon.svg'))}#x"></use></svg>`;
 close.onclick=()=>{addedMonitor=null;renderFirstScan();$('warehouseAdd').focus();};
 const focus=node.contains(document.activeElement)?document.activeElement.tagName:null;
 node.replaceChildren(link,close);
 if(focus)(focus==='A'?link:close).focus({preventScroll:true});
}
$('monitorRetry').onclick=async event=>{
 const retry=event.currentTarget,keyboard=event.detail===0;
 await loadMonitors();
 if(!keyboard||![document.body,retry].includes(document.activeElement))return;
 const first=$('monitorList').querySelector('.card-open,.monitor-empty button');
 const fallback=$('monitorView').classList.contains('is-new')?$('steamid'):$('monitorSearch');
 (retry.hidden?first||fallback:retry).focus();
};

function changingMonitors(){
 displayedMonitorQuery=null;
 warehouse.changingScope(false);
}
async function loadMonitors(background=false){
 const serial=++monitorRead,term=$('monitorSearch').value;
 const query = new URLSearchParams({page: state.page, q: term});
 warehouse.fields(query, false);
 query.set('include_protected_summary','1');
 if(displayedMonitorQuery!==query.toString())changingMonitors();
 const current=()=>serial===monitorRead && term===$('monitorSearch').value && isPersonalList();
 const list=$('monitorList'), retry=$('monitorRetry');
 list.setAttribute('aria-busy','true');
 let d;
 try{
  d=await api(`api/monitors?${query}`);
 }catch(error){
  if(!current())return;
  if(!displayedMonitorQuery){
   list.hidden=true;
   $('pageLabel').parentElement.hidden=true;
  }
  $('monitorMatches').hidden=false;
  $('monitorMatches').textContent='仓库读取失败';
  retry.hidden=false;
  if(background)throw error;
  return;
 }finally{
  if(serial===monitorRead)list.setAttribute('aria-busy','false');
 }
 if(!current())return;
 retry.hidden=true;
 query.set('page',d.page);
 displayedMonitorQuery=query.toString();
 state.page=d.page;state.pages=Math.max(1,d.pages);state.monitors=d.items;state.user.entitlement=d.entitlement;renderEntitlement(d.entitlement);syncRootUrl();
 $('myCount').textContent=d.entitlement.monitor_count??d.total;
 $('monitorMatches').hidden=!term.trim()&&!query.has('tag')&&!query.has('warehouse_filter');
 $('monitorMatches').textContent=`匹配 ${d.total} 个`;
 $('lastScan').parentElement.hidden=!d.latest_scan_at;
 $('lastScan').textContent=monitorTime(d.latest_scan_at);$('lastScan').title=fmt(d.latest_scan_at);
 $('pageLabel').parentElement.hidden=state.pages<=1;
 $('pageLabel').textContent=`${state.page} / ${state.pages}`;$('prev').disabled=state.page<=1;$('next').disabled=state.page>=state.pages;
 warehouse.render(d, false, monitorEmptyState(d.entitlement));
 for(const row of d.items)followFirstScan(row.initial_job_id,row);
 if(addedMonitor){
  const latest=d.items.find(row=>row.id===addedMonitor.id);
  if(latest){
   const active=addedMonitor.initial_scan_status;
   const pending=latest.updating&&['queued','running'].includes(active);
   addedMonitor={...latest,initial_scan_status:latest.initial_scan_status||(pending?active:null)};
  }else if(d.total<d.per_page&&!term&&!query.has('tag')&&!query.has('warehouse_filter')){
   addedMonitor=null;
  }
  renderFirstScan();
 }
 const emptyAction=$('monitorEmptyAction');
 if(emptyAction)emptyAction.onclick=async()=>{
  if($('monitorSearch').value.trim()){$('monitorSearch').value='';state.page=1;await loadMonitors();$('monitorSearch').focus();}
  else warehouse.showAdd(true);
 };
 return list;
}
function scheduleDetailPoll(id){
  clearTimeout(state.detailPoll);
  if(document.hidden||!state.detail?.monitor?.updating)return;
  state.detailPoll=setTimeout(()=>{
    if(state.currentView==='detail'&&state.currentTarget===id&&!document.hidden)openDetail(id);
  },3000);
}
// 只把所选轮次的引用保留在当前浏览记录；刷新时仍按当前登录身份重新取数。
function rememberInventoryRound(ref){
 const warehouseRound=ref?{user:state.user.id,target:state.currentTarget,ref}:null;
 history.replaceState({...history.state,warehouseRound},'');
}
async function readInventoryRound(id,ref){
 const data=await api(`api/monitors/${id}/snapshots/${encodeURIComponent(ref)}`);
 return data.snapshot;
}
async function openDetail(id){
  const first=state.currentTarget!==id, retrying=document.activeElement===$('retryDetail');
  clearTimeout(state.detailPoll);
  if(first){$('detailTitle').textContent='当前库存';$('detailFeedback').hidden=false;$('detailNotice').textContent='正在读取库存…';}
  $('retryDetail').disabled=true;
  let d;
  const context = new URLSearchParams();
  if (state.detailSource === 'admin' || state.detailSource === 'dashboard') {
    context.set('source', state.detailSource);
    if (state.adminSubscriber !== null) context.set('subscriber_id', state.adminSubscriber);
  }
  try{d=await api(`api/monitors/${id}${context.size ? '?' + context : ''}`);}
  catch(error){
    const removed=error.status===404;
    if(first||removed){$('detailData').hidden=true;$('deleteMonitor').classList.add('hidden');$('detailTitle').textContent=removed?'监控对象不可用':'库存尚未载入';$('detailMeta').textContent='';}
    const missing=state.detailSource==='admin'?(state.adminSubscriber!==null?'此对象已不在该客户的监控中。':'此监控对象不存在或已移除。'):'当前账号没有订阅此对象。';
    $('detailFeedback').hidden=false;$('detailNotice').textContent=removed?missing:first?'这次没有读到库存，请重试。':'这次没有读到最新库存，仍显示上次结果。';
    $('retryDetail').hidden=removed;
    if(!first&&!removed)scheduleDetailPoll(id);
    return;
  }finally{$('retryDetail').disabled=false;}
  const saved=history.state?.warehouseRound;
  let restored=null,restoreFailed=false;
  if(first&&saved?.user===state.user.id&&saved.target===id){
    $('detailNotice').textContent='正在读取历史库存…';
    try{restored=await readInventoryRound(id,saved.ref);}
    catch{
      restoreFailed=true;
      rememberInventoryRound(null);
      $('detailNotice').textContent='未能读取这条历史记录，现显示当前库存。';
    }
  }
  state.currentTarget=id;state.detail=d;$('detailData').hidden=false;$('detailFeedback').hidden=!restoreFailed;$('retryDetail').hidden=true;
  $('deleteMonitor').classList.toggle('hidden',state.detailSource!=='monitors');const m=d.monitor;warehouse.addDetailControls(m);
  $('detailTitle').textContent=m.remark||m.persona_name||m.label||m.steamid;document.title=$('detailTitle').textContent+' · 库存详情 · 0CD';
  $('detailMeta').textContent=[m.remark&&m.persona_name!==m.remark?m.persona_name:null,m.steamid!==$('detailTitle').textContent?m.steamid:null].filter(Boolean).join(' · ');
  const show=!!state.user.can_view_inventory_diagnostics;$('detailQuality').classList.toggle('hidden',!show);
  $('detailQuality').innerHTML=show?`<details><summary>扫描诊断</summary><p>${esc(d.monitor.scan_label||statusText(d.monitor.scan_status))} · ${esc(d.monitor.last_error||'')}</p><pre style="white-space:pre-wrap">${esc(JSON.stringify(d.diagnostics||{},null,2))}</pre></details>`:'';
  if(first){
    inventoryLimit=inventoryPageSize;
    state.historicalDetail=restored;
    $('itemSearch').value=params.get('item')||'';
    $('protectedOnly').checked=params.get('protected')==='1';
    const sort=params.get('sort');
    itemSort=['count','name'].includes(sort)?sort:'default';
  }
  const progress=WarehouseRounds.scanNotice(m);
  $('detailProgress').textContent=progress;
  $('detailProgress').hidden=!progress||Boolean(state.historicalDetail);
  renderDetailSummary();
  if(!$('detailChanges').classList.contains('hidden'))mountComparison();
  else if(!$('detailHistory').classList.contains('hidden'))renderHistory();
  else renderItems();
  if(retrying)$('detailTitle').focus();
  scheduleDetailPoll(id);
}
// 区分当前合并库存和单次历史记录；摘要、列表和时间使用同一份来源。
let snapshotRead=0;
function renderDetailSummary(){
 if($('detailData').getAttribute('aria-busy')==='true')return;
 const inventory=$('detailInventoryTab').getAttribute('aria-pressed')==='true';
 const snap=inventory?state.historicalDetail:null,d=snap||state.detail;
 if(!d)return;
 const protectedCount=d.inventory_sections?.protected?.total_items ??
   (snap && !snap.inventory_sections && snap.total_items!=null && Array.isArray(snap.items) ? snap.items.reduce((n,x)=>n+(x.is_trade_protected?x.count:0),0) : null);
 $('detailTotal').textContent=d.total_items??'—';
 $('detailTypes').textContent=(snap?snap.item_types:d.item_types??(d.last_complete_snapshot_id?d.snapshot?.item_types:null))??'—';
 $('detailProtected').textContent=protectedCount??'—';
 const rounds=state.detail.timeline||[];
 WarehouseRounds.render(rounds,snap,showSavedRound,inventory);
 $('detailTimeLabel').textContent=!$('inventoryRound').hidden?'库存时间':snap?'快照记录时间':'完整库存更新时间';
 $('detailTime').textContent=fmt(snap?snap.scanned_at:d.last_complete_snapshot_at);
 $('historicalContext').hidden=!snap;
 $('detailProgress').hidden=Boolean(snap)||!$('detailProgress').textContent;
 $('historicalDate').textContent=snap?fmt(snap.scanned_at):'';
 if(snap)$('historicalDate').dateTime=snap.scanned_at;
}
const inventoryPageSize=40;
let inventoryLimit=inventoryPageSize,itemSort='default';
function renderItems(reveal=false){
 const q=$('itemSearch').value.trim(),only=$('protectedOnly').checked;
 const data=state.historicalDetail||state.detail;
 if(!data)return;
 // 只看黄锁时，默认顺序就是按名称排列。切回完整库存时保留原来的排序偏好。
 const sort=only&&itemSort==='default'?'name':itemSort;
 $('itemSort').querySelector('[value="default"]').hidden=only;
 $('itemSort').value=sort;
 const {groups,count,shown,units}=WarehouseRounds.visibleInventory(data,{
  matches:window.InventoryItemSearch.compile(q),only,sort,limit:inventoryLimit
 });
 const scanning=!state.historicalDetail&&data.monitor?.updating;
 const known=groups.some(g=>g.known);
 const head={inventory:'饰品',protected:'黄锁',other:'其他可见物品'};
 const suffix=only?'黄锁':'数量';
 $('itemRows').innerHTML=!known&&!count&&!scanning?'<div class="empty">暂无扫描记录</div>':groups.map(group=>{
  if(!group.items.length&&!group.known&&scanning)return '';
  if(!group.items.length&&q&&count)return '';
  const split=group.id==='inventory'&&!only;
  const protectedOnly=only||group.id==='protected';
  const columns=split?' is-combined':'';
  const stamp=group.updated?cardTime(group.updated):'';
  const label=group.id==='inventory'?suffix:'数量';
  const empty=!group.known?'暂无扫描记录':q?'没有找到匹配物品':protectedOnly?'暂无黄锁物品':'暂无库存物品';
  return `<section class="inventory-group${columns}">
   <div class="item-columns item-heading">
    <h4>${head[group.id]}${stamp}</h4>
    ${split?'<span class="locked-qty">黄锁</span>':''}<span>${label}</span>
   </div>
   ${group.items.length?group.items.map((item,i)=>{
    const units=only?item.locked:item.total;
    const locked=split?`<span class="locked-qty" aria-label="黄锁 ${item.locked} 件">${item.locked.toLocaleString('zh-CN')}</span>`:'';
    return `<div tabindex="-1" ${reveal&&i===inventoryLimit-inventoryPageSize?'data-new-item':''}
     class="item-columns item-row ${item.locked?'protected-item':''}">
     <span class="item-name">${esc(item.name)}</span>${locked}
     <span class="qty${protectedOnly?' locked-qty':''}">${units.toLocaleString('zh-CN')} 件</span>
    </div>`;
   }).join(''):`<div class="empty">${empty}</div>`}
  </section>`;
 }).join('');
 const total=only||groups.length===1?`${count} 款 · ${units.toLocaleString('zh-CN')} 件`:`${count} 项`;
 $('itemResultMeta').textContent=known||count?`${total}${shown<count?` · 已显示 ${shown} 项`:''}`:'';
 $('itemMore').hidden=shown>=count;
 $('clearItemFilters').hidden=!q;
 if(reveal)$('itemRows').querySelector('[data-new-item]')?.focus();
}
let comparisonRequest, comparisonSignature, unmountComparison;
function mountComparison(){
  const rows=state.detail.timeline||[];
  const signature=state.currentTarget+'|'+rows.map(r=>r.ref).join('|');
  if(comparisonSignature===signature)return;
  comparisonSignature=signature;
  comparisonRequest?.abort();
  unmountComparison?.();
  $('compareContent').replaceChildren();
  unmountComparison=InventoryComparison.mount($('comparisonPicker'),rows,loadComparison);
}
async function loadComparison(from,to){
  comparisonRequest?.abort();
  const request=comparisonRequest=new AbortController();
  const target=state.currentTarget, query=new URLSearchParams({from,to});
  $('compareContent').innerHTML='<p class="meta">正在读取变化记录…</p>';
  try{
    const data=await api(`api/monitors/${target}/compare?${query}`, {signal:request.signal});
    if(request.signal.aborted || state.currentTarget!==target)return;
    state.comparison=data;
    renderComparison();
  }catch(e){
    if(request.signal.aborted || state.currentTarget!==target)return;
    $('compareContent').innerHTML=`<p class="error">${esc(e.message)}</p><button type="button" class="ghost" id="comparisonRetry">重新读取变化记录</button>`;
    $('comparisonRetry').onclick=()=>loadComparison(from,to);
  }
}
function renderComparison(){
  const d=state.comparison,f=d?.diff,show=!!state.user.can_view_inventory_diagnostics;
  if(!d?.baseline||!d.current||!f){$('compareContent').textContent='没有可对比的完整库存';return;}
  const totals = [['黄锁',x=>x.inventory_sections?.protected?.total_items],['库存',x=>x.total_items]]
    .filter(([,read])=>read(d.baseline)!=null && read(d.current)!=null)
    .map(([label,read])=>{
      const a=read(d.baseline), b=read(d.current), difference=b-a;
      const delta=difference?`<em>${difference>0?'+':''}${difference}</em>`:'';
      return `<span>${label} <b>${a} → ${b} 件</b>${delta}</span>`;
    }).join('');
  const rows=WarehouseRounds.changes(f);
  const diagnostic=show?`<details><summary>对比诊断</summary><p>${esc(f.comparison_note||'')}</p>${[...(f.unconfirmed||[]).map(x=>({...x,label:'本轮未确认'})),...(f.pending||[]).map(x=>({...x,label:'待核实观察'})),...(f.historical_closed||[]).map(x=>({...x,label:'历史观察结束'}))].map(x=>`<p>${x.label} · ${esc(x.name)} · ${x.count} 件</p>`).join('')}</details>`:'';
  $('compareContent').innerHTML=`<div class="meta comparison-totals">${totals}</div><div class="items">${rows.length?rows.map(x=>`<div class="item-row diff-row"><span class="diff-badge">${x.l}</span><span>${esc(x.name)}</span><span class="qty">${esc(x.v)}</span></div>`).join(''):'<div class="empty">库存数量没有变化</div>'}</div>${diagnostic}`;
}

const listGeneration={user:0,target:0};
function adminDraft(kind,q){
 listGeneration[kind]++;
 if(kind==='target')warehouse.changingScope(true);
 adminTools.listState(kind,'loading',q,1);
}
async function loadAdminTable(kind){
 const user=kind==='user',section=user?'users':'targets',key=user?'adminUser':'adminTarget';
 const query=state[key+'Query'],page=state[key+'Page'],generation=++listGeneration[kind];
 const current=()=>generation===listGeneration[kind]&&state.adminSection===section&&state.currentView==='admin'&&(!user||state.adminUserTask==='list');
 if(!user)warehouse.changingScope(true);
 adminTools.listState(kind,'loading',query,page);
 const params=new URLSearchParams({page});if(query)params.set('q',query);if(user){params.set('compact','1');if(state.adminUserState)params.set('user_state',state.adminUserState);}if(!user){targetScopeFields(params);params.set('include_protected_summary','1');showTargetScope();}
 try{
   const data=await api(`api/admin/${section}?${params}`);if(!current())return;
   state[key+'Page']=data.page;state[key+'Pages']=Math.max(1,data.pages);
   syncRootUrl();(user?renderUsers:renderTargets)(data);adminTools.listState(kind,'loaded',query,data.page);
   if(!user)return $('adminTargets');
 }catch(error){if(current()){
   adminTools.listState(kind,'error',query,page);
   if(!user&&[400,404].includes(error.status)&&(state.adminFailedBatch!==null||state.adminSubscriber!==null)){
    $('adminTargetStatus').textContent=error.message;$('adminTargetRetry').hidden=true;
   }
 }}
}
const adminTools=AdminWorkspace.bind({
 initial:state.adminTargetQuery,userInitial:state.adminUserQuery,onDraft:adminDraft,onRetry:kind=>loadAdminTable(kind),
 onSearch:q=>{state.adminTargetQuery=q;state.adminTargetPage=1;loadAdmin().catch(e=>toast(e.message,false))},
 onUserSearch:q=>{state.adminUserQuery=q;state.adminUserPage=1;loadAdmin().catch(e=>toast(e.message,false))},
 onTask:task=>{if(task!==state.adminUserTask){state.adminUserTask=task;loadAdmin().catch(e=>toast(e.message,false))}}
});
async function loadAdmin(){showAdminSection(state.adminSection);syncRootUrl();if(state.adminSection==='overview')return AdminOverview.load({read:()=>api('api/admin/status'),privileged:state.user.can_view_inventory_diagnostics,active:()=>state.currentView==='admin'&&state.adminSection==='overview'});
 if(state.adminSection==='qq')return AdminQQ.load({api,esc,fmt,toast});
 if(state.adminSection==='users'){const task=state.adminUserTask;adminTools.showTask(task);if(task==='create')return;
 if(task==='codes')return codeHistory.load();
 return loadAdminTable('user')}
if(state.adminSection==='targets')return loadAdminTable('target')}
$('adminUserState').value=state.adminUserState;
$('adminUserState').onchange=()=>{
 state.adminUserState=$('adminUserState').value;state.adminUserPage=1;state.adminUserQuery=$('adminUserSearch').value.trim();adminTools.setUserSearch(state.adminUserQuery);loadAdminTable('user');
};
function renderUsers(d){
 const counts=d.state_counts;
 if(counts){const labels={'':'全部状态',expiring:'7天内到期',grace:'宽限期',expired:'已到期'};for(const option of $('adminUserState').options){option.textContent=labels[option.value]+' · '+counts[option.value||'all'];}}
 const root=$('users'),list=d.items,meaning={active:'使用中',active_permanent:'永久有效',grace:'宽限期',expired:'已到期',admin:'管理员',internal:'内部账号'},plans={monthly:'月度',annual:'年度',permanent:'永久'};
 $('adminUserStatus').textContent=d.total?`共 ${d.total} 个账号`:state.adminUserQuery||state.adminUserState?'没有符合条件的账号':'还没有账号';
 $('userPageLabel').textContent=`${state.adminUserPage} / ${state.adminUserPages}`;$('userPrev').disabled=state.adminUserPage<=1;$('userNext').disabled=state.adminUserPage>=state.adminUserPages;
 if(!list.length){root.replaceChildren();return;}
 root.innerHTML=`<table class="data-table customer-directory"><thead><tr><th>账号</th><th>权益状态</th><th>监控与限额</th><th>管理操作</th></tr></thead><tbody>${list.map(x=>{
  const e=x.entitlement||{},customer=e.kind==='customer'&&x.role!=='admin',limit=e.monitor_limit??'不限',name=esc(x.username);
  const date=e.status==='grace'?e.grace_ends_at:e.expires_at;
  const when=customer&&date?`<small>${e.status==='grace'?'宽限至':e.status==='expired'?'到期于':'有效至'} ${esc(fmt(date))}</small>`:'';
  const stateText=meaning[e.status]||'未设置';
  return `<tr data-customer="${x.id}"><td><strong>${name}</strong><small>${x.role==='admin'?'管理员':customer?'客户':'内部账号'}${x.id===state.user.id?' · 当前账号':''}</small></td>
  <td><span class="entitlement-tag" data-status="${esc(e.status)}">${stateText}</span>${customer&&plans[e.plan]?` <span>${plans[e.plan]}</span>`:''}${when}</td>
  <td><a class="customer-monitors" href="${esc(consoleUrl('?view=admin&section=targets&subscriber_id='+x.id))}" aria-label="查看 ${name} 的 ${x.monitor_count} 个监控">${x.monitor_count} 个监控</a>${customer?`<span class="limit-summary"> / 限额 <b>${limit}</b></span><details class="limit-editor"><summary aria-label="修改 ${name} 的监控限额">修改限额</summary><form class="customer-limit-form"><label for="limit-${x.id}">${name} 的新限额</label><input id="limit-${x.id}" class="user-limit" type="number" inputmode="numeric" min="0" max="10000" step="1" value="${e.monitor_limit??''}" required><button type="submit" class="limit-save">保存限额</button></form></details><span class="limit-result" role="status"></span>`:''}</td>
  <td><details class="customer-tools"><summary aria-label="管理账号 ${name}">管理账号</summary><div class="actions"><button type="button" class="ghost user-reset" data-id="${x.id}" data-name="${name}" aria-label="重置 ${name} 的密码">重置密码</button>${x.id===state.user.id?'':`<button type="button" class="danger user-delete" data-id="${x.id}" data-name="${name}" aria-label="删除账号 ${name}">删除账号</button>`}</div></details><span class="customer-action-result" role="status"></span></td></tr>`;
 }).join('')}</tbody></table>`;AdminWorkspace.labelRows(root);
 const lookup=new Map(list.map(x=>[String(x.id),x]));
 for(const row of root.querySelectorAll('tr[data-customer]')){
  const x=lookup.get(row.dataset.customer),del=row.querySelector('.user-delete'),reset=row.querySelector('.user-reset');
  reset.onclick=()=>openPassword(x.id,x.username);
  if(del)del.onclick=()=>{if(confirm(`永久删除账号 ${x.username}？共享目标保留，无主目标和快照将一并删除。`))busy(del,'删除中…',async()=>{try{const result=await api(`api/admin/users/${x.id}`,{method:'DELETE'});toast(`账号已删除，清理 ${result.deleted_targets} 个无主目标`);await loadAdmin()}catch(e){toast(e.message,false)}});};
  const form=row.querySelector('.customer-limit-form');if(!form)continue;
  const field=form.querySelector('input'),editor=form.closest('details'),msg=row.querySelector('.limit-result'),save=form.querySelector('button');
  field.oninput=()=>{msg.textContent='';};
  form.onsubmit=e=>{e.preventDefault();if(save.disabled)return;return busy(save,'保存中…',async()=>{
   const amount=field.valueAsNumber;field.readOnly=true;
   try{await adminPatch(x.id,{monitor_limit:amount});row.querySelector('.limit-summary b').textContent=amount;msg.textContent=`限额已更新为 ${amount}`;editor.open=false;editor.querySelector('summary').focus();}
   catch(err){msg.textContent=err.message;field.focus();}finally{field.readOnly=false;}
  });};
 }
}
function targetScopeFields(query){
 warehouse.fields(query,true);
 if(state.adminOrder!=='newest')query.set('order',state.adminOrder);
 if(state.adminFailedBatch!==null)query.set('failed_batch',state.adminFailedBatch);
 if(state.adminSubscriber!==null)query.set('subscriber_id',state.adminSubscriber);
}
let targetScopeInfo,targetOrderTimeField='last_success_at';
function showTargetScope(scope=targetScopeInfo){
 const node=$('adminTargetScope'),values=[
  ['failed_batch',state.adminFailedBatch,'本轮失败',scope?.failed_batch?.label],
  ['subscriber_id',state.adminSubscriber,'订阅客户',scope?.subscriber?.username]
 ].filter(([,value])=>value!==null);
 node.hidden=!values.length;
 node.innerHTML=values.map(([key,value,title,label])=>{
  const href=new URL(rootStateUrl('admin'),location.origin);href.searchParams.delete(key);href.searchParams.set('target_page','1');
  return `<span class="scope-chip">${title} · ${esc(label||'#'+value)}<a data-clear-target-scope="${key}" aria-label="清除${title}筛选" href="${esc(href.pathname+href.search)}">清除筛选</a></span>`;
 }).join('');
}
$('adminTargetOrder').value=state.adminOrder;
$('adminTargetOrder').onchange=()=>{
 const order=$('adminTargetOrder').value;if(order===state.adminOrder)return;
 const old=rootStateUrl('admin');
 state.adminOrder=order;state.adminTargetQuery=$('adminTargetSearch').value.trim();
 adminTools.setTargetSearch(state.adminTargetQuery);state.adminTargetPage=1;
 const next=rootStateUrl('admin');if(next!==old)history.pushState({},'',next);
 loadAdminTable('target');
};
function monitorDetailPath(id){
 const list=new URL(rootStateUrl('monitors'),location.origin).searchParams;
 list.delete('view');list.set('source','monitors');
 return `monitors/${id}?${list}`;
}
function targetDetailPath(id){
 const list=new URL(rootStateUrl('admin'),location.origin).searchParams;
 list.delete('view');list.set('source','admin');
 return `monitors/${id}?${list}`;
}
function renderTargets(d){
 targetScopeInfo=d.scope;showTargetScope();targetOrderTimeField=d.order_time_field||(state.user.can_view_inventory_diagnostics?'last_scan_at':'last_success_at');
 $('adminTargetOrder').querySelector('[value="recent_scan"]').textContent=targetOrderTimeField==='last_scan_at'?'最近扫描':'最近成功扫描';
 const root=$('adminTargets');$('adminTargetStatus').textContent=d.total?`共 ${d.total} 个目标`:state.adminTargetQuery?'没有匹配的目标':state.adminFailedBatch!==null||state.adminSubscriber!==null?'此范围内没有监控目标':'还没有监控目标';
 $('targetPageLabel').parentElement.hidden=state.adminTargetPages<=1;$('targetPageLabel').textContent=`${state.adminTargetPage} / ${state.adminTargetPages}`;$('targetPrev').disabled=state.adminTargetPage<=1;$('targetNext').disabled=state.adminTargetPage>=state.adminTargetPages;
 warehouse.render(d,true);
}
const codeHistory=AdminCodeHistory.bind({params,read:api,sync:syncRootUrl,esc,fmt,
 active:()=>state.currentView==='admin'&&state.adminSection==='users'&&state.adminUserTask==='codes',
 currentCode:()=>$('issuedCodePanel').dataset.codeId,clearCode:()=>adminTools.showCode('')});

const adminPatch=(id,data)=>api(`api/admin/users/${id}`,{method:'PATCH',body:JSON.stringify(data)});function openPassword(id,name){state.resetUserId=id;$('passwordDialogUser').textContent=`\u7528\u6237\uff1a${name}`;$('adminNewPassword').value='';$('passwordDialog').showModal();$('adminNewPassword').focus()}function openRemark(id,steamid,remark){state.remarkTargetId=id;$('remarkTarget').textContent=`SteamID: ${steamid}`;$('remarkInput').value=remark||'';$('remarkDialog').showModal();$('remarkInput').focus()}
function steamProfileId(value){
 const text=value.trim();
 if(/^7656119\d{10}$/.test(text))return text;
 const match=/^https?:\/\/(?:www\.)?steamcommunity\.com\/profiles\/(7656119\d{10})\/?(?:[?#].*)?$/i.exec(text);
 return match?.[1]||'';
}
$('subscriptionTools').onsubmit=async event=>{
 event.preventDefault();const field=$('steamid'),button=$('addMonitor');
 if(button.disabled)return;
 const steamid=steamProfileId(field.value);
 if(!steamid){msg('请填入 17 位 SteamID64，或含 /profiles/ 的个人主页链接');field.focus();return;}
 await busy(button,'正在添加…',async()=>{try{
  const d=await api('api/monitors',{method:'POST',body:JSON.stringify({steamid})});
  field.value='';state.page=1;$('monitorSearch').value='';warehouse.resetFilters();warehouse.showAdd(false);
  msg('');
  addedMonitor={...d.monitor,initial_scan_status:d.monitor.initial_scan_status||(d.job_id?'queued':null)};
  renderFirstScan();
  followFirstScan(d.job_id||d.monitor.initial_job_id,d.monitor);
  await loadMonitors();
  $('firstScanUpdates').querySelector('a')?.focus({preventScroll:true});
 }catch(e){msg(e.message)}});
 button.disabled=field.disabled;
};
async function turnWarehousePage(step){
 const admin=state.currentView==='admin';
 const key=admin?'adminTargetPage':'page',next=state[key]+step;
 if(next<1||next>(admin?state.adminTargetPages:state.pages))return;
 state[key]=next;
 syncRootUrl();
 // 仅成功完成的本次翻页返回列表。等待时已转去搜索等操作则保留其焦点。
 const list=await refreshWarehouses();
 const first=list?.querySelector('.card-open,.target-open');
 const active=document.activeElement;
 if(!first||!(active===document.body||active===$('adminTargetStatus')||active.closest('.pager')))return;
 const nav=$('workspaceNavigation');
 const offset=getComputedStyle(nav).position==='sticky'?nav.offsetHeight:0;
 first.focus({preventScroll:true});
 scrollBy({top:list.getBoundingClientRect().top-offset,behavior:'instant'});
}
$('prev').onclick=$('targetPrev').onclick=()=>turnWarehousePage(-1);
$('next').onclick=$('targetNext').onclick=()=>turnWarehousePage(1);
$('backDetail').onclick=returnFromInventory;$('deleteMonitor').onclick=()=>{if(state.currentTarget&&confirm('\u53d6\u6d88\u6b64\u76d1\u63a7\uff1f'))busy($('deleteMonitor'),'...',async()=>{try{await api(`api/monitors/${state.currentTarget}`,{method:'DELETE'});location.href=rootStateUrl('monitors')}catch(e){toast(e.message,false)}})};function resetInventoryList(){
 inventoryLimit=inventoryPageSize;
 renderItems();
 const url=new URL(location.href);
 const filters={item:$('itemSearch').value.trim(),protected:$('protectedOnly').checked?'1':'',sort:itemSort};
 for(const [key,value] of Object.entries(filters)){
  if(!value||(key==='sort'&&value==='default'))url.searchParams.delete(key);
  else url.searchParams.set(key,value);
 }
 history.replaceState(history.state,'',url);
}
$('itemSearch').oninput=resetInventoryList;$('protectedOnly').onchange=resetInventoryList;
$('itemSort').onchange=()=>{itemSort=$('itemSort').value;resetInventoryList();};
$('itemMore').onclick=()=>{inventoryLimit+=inventoryPageSize;renderItems(true);};
$('clearItemFilters').onclick=()=>{$('itemSearch').value='';resetInventoryList();$('itemSearch').focus();};
$('userPrev').onclick=async()=>{if(state.adminUserPage>1){state.adminUserPage--;syncRootUrl();await loadAdmin()}};$('userNext').onclick=async()=>{if(state.adminUserPage<state.adminUserPages){state.adminUserPage++;syncRootUrl();await loadAdmin()}};$('createUserForm').onsubmit=async e=>{e.preventDefault();await busy($('createUser'),'...',async()=>{try{await api('api/admin/users',{method:'POST',body:JSON.stringify({username:$('newUsername').value.trim(),password:$('newPassword').value,plan:$('newPlan').value,monitor_limit:Number($('newLimit').value)})});state.adminUserQuery=$('newUsername').value.trim();state.adminUserState=$('adminUserState').value='';state.adminUserPage=1;state.adminUserTask='list';adminTools.setUserSearch(state.adminUserQuery);$('newUsername').value='';$('newPassword').value='';toast('\u5ba2\u6237\u8d26\u6237\u5df2\u521b\u5efa');await loadAdmin()}catch(x){toast(x.message,false)}})};$('passwordCancel').onclick=()=>$('passwordDialog').close();$('passwordResetForm').onsubmit=async e=>{e.preventDefault();await busy($('passwordConfirm'),'...',async()=>{try{await adminPatch(state.resetUserId,{new_password:$('adminNewPassword').value});const row=$('users').querySelector(`tr[data-customer="${state.resetUserId}"]`);if(row)row.querySelector('.customer-action-result').textContent='密码已重置';$('passwordDialog').close();toast('密码已重置');}catch(x){toast(x.message,false)}})};$('remarkCancel').onclick=()=>$('remarkDialog').close();$('remarkForm').onsubmit=async e=>{e.preventDefault();await busy($('remarkSave'),'...',async()=>{try{await api(`api/monitors/${state.remarkTargetId}`,{method:'PATCH',body:JSON.stringify({remark:$('remarkInput').value})});$('remarkDialog').close();toast('\u5907\u6ce8\u5df2\u66f4\u65b0');await refreshWarehouses()}catch(x){toast(x.message,false)}})};{
 const form=$('redeemCodeForm'),field=$('activationCode'),button=$('redeemCode'),feedback=$('activationFeedback'),receipt=$('activationReceipt');
 field.oninput=()=>{field.removeAttribute('aria-invalid');feedback.textContent='';receipt.textContent='';};
 form.onsubmit=async event=>{
  event.preventDefault();
  if(button.disabled)return;
  if(!field.value.trim()){field.value='';field.reportValidity();return;}
  feedback.textContent=receipt.textContent='';field.removeAttribute('aria-invalid');
  form.setAttribute('aria-busy','true');field.readOnly=true;
  let result;
  try{
   result=await busy(button,'兑换中…',()=>api('api/activation/redeem',{method:'POST',body:JSON.stringify({code:field.value.trim()})}));
  }catch(error){
   feedback.textContent=error.message;field.setAttribute('aria-invalid','true');
   if(form.contains(document.activeElement)||document.activeElement===document.body)field.focus();
   return;
  }finally{field.readOnly=false;form.removeAttribute('aria-busy');}
  const moveFocus=form.contains(document.activeElement)||document.activeElement===document.body;
  state.user=result.user;field.value='';msg('');renderEntitlement(result.user.entitlement);$('activationCard').open=false;
  receipt.textContent=`已兑换：${$('entitlementTitle').textContent}套餐，监控额度 ${result.user.entitlement.monitor_limit} 个`;
  if(moveFocus)receipt.focus();
  if(['monitors','subscriptions'].includes(state.currentView))loadMonitors().catch(error=>msg(error.message));
 };
}
$('createCodeForm').onsubmit=e=>{e.preventDefault();return busy($('createCode'),'...',async()=>{try{const d=await api('api/admin/activation-codes',{method:'POST',body:JSON.stringify({plan:$('codePlan').value,monitor_limit:Number($('codeLimit').value)})});if(state.currentView!=='admin'||state.adminSection!=='users'||state.adminUserTask!=='codes')return;$('issuedCodePanel').dataset.codeId=String(d.item.id);adminTools.showCode(d.code);toast('\u7eed\u671f\u9080\u8bf7\u7801\u5df2\u751f\u6210');await loadAdmin()}catch(e){toast(e.message,false)}})};
function searchMonitors(event){
 clearTimeout(state.searchTimer);
 if(event.isComposing)return;
 changingMonitors();
 state.searchTimer=setTimeout(()=>{state.page=1;loadMonitors().catch(e=>toast(e.message,false));},220);
}
$('monitorSearch').oninput=searchMonitors;
$('monitorSearch').oncompositionend=searchMonitors;
$('steamid').oninput=()=>msg('');
const adminInstant = AdminInstantQuery.bind({
 api,esc,user:()=>state.user?.id,active:()=>state.currentView==='query',
 sectionsMarkup:querySectionsMarkup,recordUrl:id=>historyUrl(1,id),targetUrl:id=>consoleUrl(`monitors/${id}?source=admin`),
 rate:Number(document.body.dataset.creditRate)
});
function querySectionsMarkup(sections){return AdminInstantQuery.sectionsMarkup(sections,esc,fmt);}
function clearHistoryFocus(){state.historyFocus=0;history.replaceState({...history.state,queryFocus:0},'',location.href);}
function historyUrl(page,job=0,focus=0){
 const next=new URLSearchParams({view:'queryHistory',query_page:String(page)});
 if(job)next.set('job',String(job));else if(focus)next.set('focus_job',String(focus));
 return consoleUrl('?'+next);
}
function readHistoryRecord(focusTitle=true){
 const id=state.historyJob,title=$('queryRecordTitle'),meta=$('queryRecordMeta'),status=$('queryRecordStatus'),retry=$('queryRecordRetry'),body=$('queryRecordBody');
 $('queryHistoryList').hidden=true;$('queryRecordPanel').hidden=false;
 $('queryRecordBack').href=historyUrl(state.queryHistoryPage,0,id);retry.hidden=true;
 if(focusTitle){
  if(!body.hasChildNodes()){title.textContent='查询结果';meta.textContent='';}
  status.textContent='正在读取查询结果…';
 }
 const focusIfIdle=()=>{if(focusTitle && (document.activeElement===document.body || document.activeElement===retry))title.focus();};
 return api(`api/admin/queries/${id}`).then(d=>{
  title.textContent=d.alias||d.steamid;document.title=title.textContent+' · 查询记录 · 0CD';
  const active=['queued','running'].includes(d.status);
  const label=({completed:'已完成',cancelled:'已取消'})[d.status]||statusText(d.status);
  meta.textContent=[title.textContent!==d.steamid&&d.steamid,!active&&label,fmt(d.finished_at||d.created_at)].filter(Boolean).join(' · ');
  status.textContent=active?label:'';
  let html=d.inventory_sections?querySectionsMarkup(d.inventory_sections):'';
  if(d.target_id)html+=`<p><a href="${consoleUrl(`monitors/${d.target_id}?source=admin`)}">查看当前库存 →</a></p>`;
  if(!d.inventory_sections&&!d.target_id&&!active&&!d.error)status.textContent='这条记录没有保留物品明细';
  if(d.diagnostics||d.error)html+=`<details data-part="diagnostics"><summary>查询诊断</summary><pre>${esc(JSON.stringify({...d.diagnostics,error:d.error},null,2))}</pre></details>`;
  AdminInstantQuery.updateSections(body,html);
  focusIfIdle();if(active)setTimeout(()=>readHistoryRecord(false),2500);
 }).catch(error=>{
  const ended=[401,403,404,410].includes(error.status);
  if(ended){
   title.textContent='查询结果';document.title='查询记录 · 0CD';
   meta.textContent='';body.replaceChildren();
  }
  status.textContent=ended?error.message:'查询记录暂时未能读取';
  retry.hidden=ended;focusIfIdle();
 });
}
$('queryRecordRetry').onclick=()=>readHistoryRecord();
let historyListRead=0;
async function loadQueryHistory(){
 if(state.historyJob)return readHistoryRecord();
 const generation=++historyListRead,requested=state.queryHistoryPage||1;
 const current=()=>generation===historyListRead&&state.currentView==='queryHistory'&&!state.historyJob;
 const rows=$('queryHistoryRows'),status=$('historyListStatus'),retry=$('historyListRetry'),prev=$('queryHistoryPrev'),next=$('queryHistoryNext');
 const fromControl=[prev,next,retry].includes(document.activeElement);
 $('queryHistoryList').hidden=false;$('queryRecordPanel').hidden=true;document.title='查询历史 · 0CD';syncRootUrl();
 if(fromControl)status.focus();
 rows.replaceChildren();rows.setAttribute('aria-busy','true');prev.disabled=next.disabled=true;retry.hidden=true;
 status.textContent='正在读取第 '+requested+' 页…';$('queryHistoryPage').textContent='第 '+requested+' 页';
 let d;
 try{d=await api(`api/admin/queries?page=${requested}`);}
 catch{
  if(!current())return;
  rows.setAttribute('aria-busy','false');status.textContent='第 '+requested+' 页查询历史读取失败。';retry.hidden=false;
  if(fromControl&&document.activeElement===status)retry.focus();return;
 }
 if(!current())return;
 rows.setAttribute('aria-busy','false');state.queryHistoryPage=d.page;state.queryHistoryPages=Math.max(1,d.pages);syncRootUrl();
 status.textContent=d.total?'共 '+d.total+' 条查询记录':'';
 $('queryHistoryPage').textContent=`${d.page} / ${state.queryHistoryPages}`;prev.disabled=d.page<=1;next.disabled=d.page>=state.queryHistoryPages;
 $('queryHistoryRows').innerHTML=d.items.length?d.items.map(x=>`<div class="history-row"><div><b>${esc(x.alias||x.steamid)}</b><p>${x.alias?esc(x.steamid)+' · ':''}${fmt(x.created_at)}</p><small>${esc(x.status==='completed'?'已完成':statusText(x.status))}</small></div><a class="query-history-open" data-id="${x.id}" href="${esc(historyUrl(d.page,x.id))}" aria-label="${esc('查看 '+(x.alias||x.steamid)+' 的结果')}">查看结果</a></div>`).join(''):'<div class="empty">暂无查询记录</div>';
 for(const link of rows.querySelectorAll('.query-history-open')){
  link.onclick=event=>{if(!event.metaKey&&!event.ctrlKey&&!event.shiftKey&&!event.altKey){history.replaceState({...history.state,queryFocus:Number(link.dataset.id)},'',location.href);}};
 }
 const focus=state.historyFocus||history.state?.queryFocus;
 if(focus && (document.activeElement===document.body||document.activeElement===status))(rows.querySelector(`[data-id="${Number(focus)}"]`)||$('queryHistoryHeading')).focus();
 else if(fromControl&&document.activeElement===status)(rows.querySelector('a')||$('queryHistoryHeading')).focus();
}
$('historyListRetry').onclick=()=>loadQueryHistory();
$('queryHistoryPrev').onclick=()=>{clearHistoryFocus();state.queryHistoryPage=Math.max(1,state.queryHistoryPage-1);loadQueryHistory().catch(e=>toast(e.message,false))};
$('queryHistoryNext').onclick=()=>{clearHistoryFocus();state.queryHistoryPage=Math.min(state.queryHistoryPages,state.queryHistoryPage+1);loadQueryHistory().catch(e=>toast(e.message,false))};
async function showSavedRound(ref){
  if(!ref){detailTab('inventory',null);return true;}
  const serial=++snapshotRead,target=state.currentTarget;
  // 下拉框已切到新时间。读取完成前，不能把上一个轮次的数量和物品配给新时间。
  const switching=!$('detailInventory').classList.contains('hidden');
  if(switching){
    $('detailData').setAttribute('aria-busy','true');
    $('detailTimeLabel').textContent='正在读取…';
    for(const id of ['detailProtected','detailTotal','detailTypes'])$(id).textContent='—';
  }
  try{
    const snapshot=await readInventoryRound(target,ref);
    if(serial!==snapshotRead || target!==state.currentTarget || state.currentView!=='detail')return false;
    detailTab('inventory',snapshot);
    return true;
  }catch(error){
    if(serial===snapshotRead){
      if(switching){
        $('detailData').removeAttribute('aria-busy');
        renderDetailSummary();
      }
      toast(error.message,false);
    }
    return false;
  }
}
function detailTab(tab,snapshot=state.historicalDetail){
 snapshotRead++;
 $('detailData').removeAttribute('aria-busy');
 if(state.historicalDetail!==snapshot){
  inventoryLimit=inventoryPageSize;
  state.historicalDetail=snapshot;
  rememberInventoryRound(snapshot?.ref??snapshot?.id);
  if($('retryDetail').hidden)$('detailFeedback').hidden=true;
 }
 for(const [key,id] of [['inventory','detailInventory'],['changes','detailChanges'],['history','detailHistory']])$(id).classList.toggle('hidden',tab!==key);
 for(const [key,id] of [['inventory','detailInventoryTab'],['changes','detailChangesTab'],['history','detailHistoryTab']]){const active=tab===key;$(id).classList.toggle('ghost',!active);$(id).setAttribute('aria-pressed',String(active));}
 renderDetailSummary();
 if(tab==='changes')mountComparison();
 if(tab==='history')renderHistory();
 else if(tab==='inventory')renderItems();
}
function renderHistory(){
 const rows=state.detail?.history||[];
 $('detailHistory').innerHTML=rows.length?rows.map(row=>{
   const n=row.inventory_sections?.protected?.total_items;
   const source=WarehouseRounds.sourceLabel(row);
   const locked=n==null?'':`<span class="history-locked">黄锁 ${n} 件</span>`;
   const total=row.total_items==null?'部分库存':`库存 ${row.total_items} 件`;
   return `<div class="history-row">
     <div><b>${fmt(row.scanned_at)} · ${source}</b>
     <p class="meta">${locked}<span>${total}</span></p></div>
     <button type="button" class="ghost snapshot-open" data-id="${esc(row.ref??row.id)}">查看记录</button>
   </div>`;
 }).join(''):'<div class="empty">暂无库存历史</div>';
 $('detailHistory').querySelectorAll('button').forEach(b=>b.onclick=async()=>{
  b.setAttribute('aria-busy','true');b.textContent='正在读取…';
  try{if(await showSavedRound(b.dataset.id))$('currentInventory').focus();}
  finally{b.removeAttribute('aria-busy');b.textContent='查看记录';}
 });
}
if(detailMatch){
 WarehouseRounds.watch(state,api,openDetail);
 document.addEventListener('visibilitychange',()=>{
  if(!document.hidden&&state.currentView==='detail'&&state.detail?.monitor?.updating)openDetail(state.currentTarget);
 });
}
$('retryDetail').onclick=()=>openDetail(Number(detailMatch[1]));
$('currentInventory').onclick=()=>{detailTab('inventory',null);$('detailInventoryTab').focus();};
$('detailInventoryTab').onclick=()=>detailTab('inventory');$('detailChangesTab').onclick=()=>detailTab('changes');$('detailHistoryTab').onclick=()=>detailTab('history');
addEventListener('popstate',()=>location.reload());
boot().catch(e=>toast(e.message,false));

// 重绘后的列表也能回到同一客户/监控对象的按钮。
$('passwordDialog').addEventListener('close',()=>{
 $('adminNewPassword').value='';
 document.querySelector('.user-reset[data-id="'+state.resetUserId+'"]')?.focus();
});
$('remarkDialog').addEventListener('close',()=>{
 document.querySelector('.remark-edit[data-id="'+state.remarkTargetId+'"]')?.focus();
});
