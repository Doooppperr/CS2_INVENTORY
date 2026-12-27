/* 库存数据仅保存在当前页面内存；主题沿用监控页的非敏感偏好。 */
(() => {
  'use strict';
  const $ = id => document.getElementById(id), root = $('dashboard');
  const view = $('legacyDashboard').dataset.view;
  const daily = view === 'daily';
  const feed = window.ProtectedFeed;
  const feedFields = ['slot','group','focus_item','focus_account'];
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt = value => value ? new Date(value).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false}) : '—';
  function monitorUrl(id,item){
    const params=new URLSearchParams({source:'dashboard',return_to:location.pathname+location.search});
    const customer=new URLSearchParams(location.search).get('user_id');
    if(diagnostics && customer)params.set('subscriber_id',customer);
    if(item)params.set('item',item);
    return `${root.dataset.app.replace(/\/$/,'')}/monitors/${encodeURIComponent(id)}?${params}`;
  }
  let page=1, pages=1, generation=0, loading=false, diagnostics=false, ready=false, overviewRequest=null;
  const checkInterval=5*60*1000;
  const enteredRoute=location.pathname+location.search;
  let rankReading=history.state?.rankReading, dailyReading=history.state?.dailyReading, readerMoved=false, readerId, shownOverview, dateLoad;
  if(rankReading||dailyReading){
    history.scrollRestoration='manual';
    for(const name of ['wheel','touchstart','pointerdown','keydown'])addEventListener(name,()=>{readerMoved=true;},{once:true,passive:true});
  }
  function followInventory(event,link,progress){
    if(event.defaultPrevented||event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||link.target==='_blank')return;
    const token=Date.now().toString(36)+'-'+Math.random().toString(36).slice(2),dest=new URL(link.href);
    history.replaceState({...history.state,...progress},'');
    dest.searchParams.set('return_to',location.pathname+location.search);
    try{sessionStorage.setItem('cs2:feed-return',token);dest.searchParams.set('feed_from',token);}catch{}
    event.preventDefault();location.assign(dest);
  }
  document.querySelector('.ranking-grid')?.addEventListener('click',event=>{
    const link=event.target.closest('.rank-account a');
    if(!link||!shownOverview)return;
    const {scope,days,end_date,updated_at}=shownOverview, list=link.closest('.ranking-list'),row=link.closest('.rank-item');
    followInventory(event,link,{rankReading:{user:readerId,scope,days,end_date,updated_at,list:list.parentElement.id,
      rank:Number(row.dataset.rank),target:link.dataset.target,expanded:[...list.children].flatMap((r,i)=>r.querySelector('details[open]')?[i]:[]),
      offset:link.getBoundingClientRect().top}});
  });
  function restoreRank(){
    const saved=rankReading;rankReading=null;
    if(!saved)return;
    const data=shownOverview;
    if(!data||readerMoved||enteredRoute!==location.pathname+location.search||saved.user!==readerId||saved.scope!==data.scope||saved.days!==data.days||saved.end_date!==data.end_date||saved.updated_at!==data.updated_at){history.scrollRestoration='auto';return;}
    const rows=$(saved.list).querySelectorAll('.rank-item'),link=[...(rows[saved.rank]?.querySelectorAll('.rank-account a')||[])].find(a=>a.dataset.target===saved.target);
    for(const i of saved.expanded){const extra=rows[i]?.querySelector('details');if(extra)extra.open=true;}
    restorePosition(link,saved.offset);
  }
  function restorePosition(link,offset){
    requestAnimationFrame(()=>requestAnimationFrame(()=>{
      if(link&&!readerMoved){link.focus({preventScroll:true});scrollBy({top:link.getBoundingClientRect().top-offset,behavior:'instant'});}
      history.scrollRestoration='auto';
    }));
  }
  // 只在同一份日报中恢复展开位置，不把搜索词、账号名或库存明细写进历史状态。
  let reportKey;
  $('dailyDetails')?.addEventListener('click',event=>{
    const link=event.target.closest('.account-detail a, .account-quality a');
    if(!link||!reportKey)return;
    const rows=[...$('rows').children],row=link.closest('.change-item');
    followInventory(event,link,{dailyReading:{user:readerId,reportKey,target:link.dataset.target,
      index:rows.indexOf(row),open:rows.flatMap((item,i)=>item.open?[i]:[]),
      quality:document.querySelector('.quality-panel').open,accounts:$('accountQuality').open,
      scroll:$('accountStatuses').scrollTop,offset:link.getBoundingClientRect().top}});
  });
  async function restoreDaily(){
    const saved=dailyReading;
    if(!saved)return;
    dailyReading=null;
    // 趋势和排行会改变上方高度，等它们填好后再恢复入口。
    await dateLoad;
    if(readerMoved||enteredRoute!==location.pathname+location.search||saved.user!==readerId||saved.reportKey!==reportKey){
      history.scrollRestoration='auto';return;
    }
    const rows=$('rows').children,group=saved.index===-1?$('accountStatuses'):rows[saved.index];
    const link=group&&[...group.querySelectorAll('a')].find(a=>a.dataset.target===saved.target);
    if(!link){history.scrollRestoration='auto';return;}
    for(const index of saved.open)if(rows[index])rows[index].open=true;
    document.querySelector('.quality-panel').open=saved.quality;
    $('accountQuality').open=saved.accounts;
    $('accountStatuses').scrollTop=saved.scroll;
    restorePosition(link,saved.offset);
  }
  let following=false,lastCheck=0,checking=false,ticker;
  const stateNames={ready:'校验通过',partial:'待核验',private:'已私密',failed:'扫描失败',pending:'待扫描 / 扫描中',missing:'没有早间记录'};
  const clearDaily = () => {
    reportKey=null;
    for(const id of ['rows','stats','qualityReasons','accountStatuses'])$(id).replaceChildren();
    $('quality').textContent='';$('page').textContent='—';
    for(const id of ['countSignals','countReappeared','countPending'])$(id).textContent='—';
  };
  async function get(url, options={}) {
    const response=await fetch(url,{cache:'no-store',credentials:'same-origin',...options});
    if(response.status===401){
      location.replace(root.dataset.home+'?auth=login&next='+encodeURIComponent(location.pathname+location.search));
      throw new Error('请重新登录');
    }
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||`请求失败 ${response.status}`);
    return data;
  }
  function withCustomer(values){
    const customer=new URLSearchParams(location.search).get('user_id');
    if(diagnostics && customer)values.set('user_id',customer);
    return values;
  }
  function parameters(){const values=new URLSearchParams(new FormData($('filters')));values.set('page',String(page));return withCustomer(values);}
  function syncUrl(){
    const day=$('date');$('dayBack').disabled=!day.value||day.value<=day.min;$('dayForward').disabled=!day.value||day.value>=day.max;
    feed?.syncSlot();
    const values=parameters(), defaults={section:'signals',sort:'accounts',direction:'all',q:'',min_accounts:'2',min_per_account:'1',min_single:'2',match:'any',days:'7',page:'1'};
    for(const [key,value] of Object.entries(defaults))if(values.get(key)===value)values.delete(key);
    if(following)values.delete('date');
    if(feed)feed.urlFields(values);
    else {
      // 旧版将两份报表放在同一页，保留旧收藏链接中的黄锁条件供顶部入口使用。
      const previous=new URLSearchParams(location.search);
      for(const field of feedFields)if(previous.has(field))values.set(field,previous.get(field));
    }
    if($('dailyDetails')?.open)values.set('details','1');
    values.set('a_view',view);
    // 同一条历史记录可多次往返库存。只在筛选条件变化时清除原来的阅读位置。
    const search='?'+values;
    if(location.search!==search)history.replaceState(null,'',search);
    for(const link of document.querySelectorAll('[data-analysis-view], [data-workspace="protected"]')){
      const key=link.dataset.analysisView||'protected';
      if(key==='protected'&&!daily)continue;
      const next=new URLSearchParams({a_view:key});
      const fields=['scope','user_id'];
      if(key==='daily')fields.push('date');
      if(key==='protected')fields.push('date',...feedFields);
      for(const field of fields)if(values.has(field))next.set(field,values.get(field));
      link.search=next.toString();
    }
    // 顶栏范围切换应保留当前所选的日期、轮次和搜索词。
    for(const link of document.querySelectorAll('#scopeSwitch a[data-range], #scopeChoices a')){
      const params=new URL(link.href,location.origin).searchParams;
      const key=params.get('user_id')||params.get('scope');
      if(key)link.href=window.MonitorScope.route('analysis',key,true);
    }
  }
  async function loadOverview(){
    overviewRequest?.abort();
    const {signal}=overviewRequest=new AbortController();
    const query=new URLSearchParams({date:$('date').value,scope:$('scope').value,days:$('overviewDays').value});
    withCustomer(query);shownOverview=null;$('error').textContent='';$('overviewRetry').hidden=true;
    window.InventoryOverview.clear();
    try {
      const data=await get(`${root.dataset.overview}?${query}`,{signal});
      if(!signal.aborted){shownOverview=data;window.InventoryOverview.render(data,monitorUrl);}
    }catch(error){if(!signal.aborted){$('error').textContent=`趋势读取失败：${error.message}`;$('overviewRetry').hidden=false;}}
  }
  function setFollowing(value){
    following=value;
    const button=$('followLatest'), label=value?'刷新最新':'查看最新';
    button.dataset.following=String(value);
    button.querySelector('span').textContent=label;
    button.title=label;
    button.setAttribute('aria-label',label);
  }
  function updateDateRange(){
    const today=new Date().toLocaleDateString('en-CA',{timeZone:'Asia/Shanghai'});
    const min=new Date(`${today}T00:00:00+08:00`);min.setUTCDate(min.getUTCDate()-7);
    $('date').max=today;$('date').min=min.toLocaleDateString('en-CA',{timeZone:'Asia/Shanghai'});
    return today;
  }
  async function readLatest(background=false){
    const today=updateDateRange();
    lastCheck=Date.now();
    if(feed)return feed.refresh({recent:true,background});
    $('date').value=today;
    changeDate();
  }
  let reportRevision;
  async function checkForNewScan(){
    if(!ready||!following||document.hidden||checking||Date.now()-lastCheck<checkInterval||
      $('protectedFeed')?.getAttribute('aria-busy')==='true')return;
    lastCheck=Date.now();checking=true;
    const scope=$('scope').value;
    try{
      const current=await get(root.dataset.revision+'?'+withCustomer(new URLSearchParams({scope})));
      if(!following||scope!==$('scope').value)return;
      if(current.revision!==(feed?feed.revision:reportRevision))await readLatest(true);
      reportRevision=current.revision;
    }catch{/* 后台检查失败保留当前结果；可以手动刷新。 */}
    finally{checking=false;}
  }
  $('followLatest').onclick=()=>{
    setFollowing(true);
    if(feed){$('signalSlot').value='latest';syncUrl();}
    readLatest();
  };
  document.addEventListener('visibilitychange',checkForNewScan);
  function changeDate(){
    page=1;syncUrl();
    if(feed)return feed.refresh();
    dateLoad=loadOverview();
    if($('dailyDetails').open)load();else{generation++;clearDaily();}
  }
  function syncSection(){
    const disabled=$('section').value!=='signals';
    $('signalFilters').disabled=disabled;$('direction').disabled=disabled;
    $('advancedFilters').classList.toggle('hidden',disabled);
    updateFilterCount();
    document.querySelectorAll('[data-section]').forEach(button=>{
      const active=button.dataset.section===$('section').value;
      button.classList.toggle('active',active);button.classList.toggle('ghost',!active);button.setAttribute('aria-pressed',String(active));
    });
  }
  function switchSection(section){$('section').value=section;syncSection();page=1;load();}
  async function load(){
    const serial=++generation,values=parameters();loading=true;$('dailyRetry').hidden=true;syncUrl();
    $('apply').disabled=true;$('prev').disabled=true;$('next').disabled=true;
    clearDaily();$('title').textContent='正在读取日报…';$('reportStatus').textContent='正在读取';$('dailyDetails').setAttribute('aria-busy','true');
    try{
      const data=await get(`${root.dataset.api}?${values}`);
      if(serial!==generation)return;
      if(page>data.pages){page=data.pages;await load();return;}
      const s=data.summary;
      $('stats').innerHTML=[['已产出记录',`${s.observed} / ${s.targets}`],['有效对比账号',s.comparable],['已私密',s.private],['异常 / 不完整',`${s.failed} / ${s.partial}`],['待扫描 / 缺失',`${s.pending} / ${s.missing}`]].map(([label,value])=>`<div class="stat"><span>${label}</span><b>${esc(value)}</b></div>`).join('');
      if(!diagnostics)$('stats').innerHTML=[['监控账号',s.targets],['已有记录',s.observed]].map(([label,value])=>`<div class="stat"><span>${label}</span><b>${value??'—'}</b></div>`).join('');
      const names={signals:'有效库存变动',reappeared:'再次出现',pending:'待核实观察'};
      const statuses={generating:'生成中',complete:'对比数据完整',partial:'部分账号可对比',no_comparable:'暂无完整对比'};
      $('reportStatus').textContent=statuses[data.status];$('reportStatus').className=`status ${data.status==='complete'?'ready':''}`;
      $('title').textContent=`${data.date} · ${names[data.section]}（${data.total} 项）`;
      $('quality').textContent=`${data.baseline_date} → ${data.date} · ${s.baseline_only} 个账号首次建立对比记录`;
      $('qualityReasons').innerHTML=(data.quality_summary||[]).map(r=>`<span class="quality-chip">${esc(r.message)} · ${r.accounts} 个账号</span>`).join('');
      $('accountStatuses').innerHTML=(data.account_statuses||[]).map(a=>`<article class="account-quality"><a data-target="${esc(a.target_id)}" href="${esc(monitorUrl(a.target_id))}">${esc(a.label)}</a><span class="status ${esc(a.status)}">${esc(stateNames[a.status]||a.status)}</span><p class="meta">${esc(a.reasons.join('；')||(a.comparable?'前后两日校验通过，可参与正式排行':'仅建立基线'))}</p><p class="meta">本次 ${fmt(a.scanned_at)} · 基线 ${fmt(a.baseline_at)}</p></article>`).join('')||'<p class="meta">当前范围内没有监控账号。</p>';
      $('countSignals').textContent=data.section_counts.signals;$('countReappeared').textContent=data.section_counts.reappeared;$('countPending').textContent=data.section_counts.pending;
      $('rows').innerHTML=data.items.length?window.InventoryDetails.render(data.items,data.section,root.dataset.app,$('inventoryAnalysis').dataset.sprite,monitorUrl):`<div class="empty-state">${data.status==='no_comparable'&&data.section==='signals'?'暂无完整对比':'没有符合条件的变化'}</div>`;
      if($('showPending'))$('showPending').onclick=()=>switchSection('pending');
      if(!diagnostics){
        $('reportStatus').textContent='';$('quality').textContent='';$('qualityReasons').replaceChildren();$('accountStatuses').replaceChildren();
      }
      pages=data.pages;$('page').textContent=`${page} / ${pages}`;
      const updated=(data.account_statuses||[]).reduce((last,a)=>a.scanned_at>last?a.scanned_at:last,'');
      reportKey=[data.date,data.section,page,data.total,updated].join('|');
      restoreDaily();
    }catch(error){if(serial===generation){clearDaily();pages=1;$('dailyRetry').hidden=false;$('title').textContent=`日报读取失败：${error.message}`;$('reportStatus').textContent='读取失败';}}
    finally{if(serial===generation){loading=false;$('dailyDetails').setAttribute('aria-busy','false');$('apply').disabled=false;$('prev').disabled=page<=1;$('next').disabled=page>=pages;}}
  }
  function initReports(){
    $('overviewRetry').onclick=loadOverview;
    $('dailyRetry').onclick=load;
    $('dailyDetails').ontoggle=()=>{if(!ready)return;syncUrl();if($('dailyDetails').open)load();};
    function jump(id){
      const section=$(id),isDaily=id==='dailyDetails',dest=isDaily?section.querySelector('summary'):section;
      if(isDaily)section.open=true;
      if(!isDaily)dest.tabIndex=-1;
      dest.focus({preventScroll:true});dest.scrollIntoView({block:'start',behavior:'instant'});
    }
    $('trendOpenDay').onclick=()=>{
      const day=$('trendOpenDay').dataset.date,changed=day!==$('date').value;
      if(changed){$('date').value=day;$('date').dispatchEvent(new Event('change'));}
      jump('dailyDetails');
      if(changed){
        // 上方异步排行回填会推走明细；只在读者仍停于此处时校正一次。
        const guard=new AbortController(),summary=$('dailyDetails').querySelector('summary');
        for(const name of ['wheel','touchstart','pointerdown','keydown'])addEventListener(name,()=>guard.abort(),{once:true,passive:true,signal:guard.signal});
        dateLoad.then(()=>requestAnimationFrame(()=>{
          if(!guard.signal.aborted&&document.activeElement===summary&&$('date').value===day)summary.scrollIntoView({block:'start',behavior:'instant'});
          guard.abort();
        }));
      }
    };
  }
  let searchTimer;
  function updateFilterCount(){const form=$('filters'),count=['peers','single'].filter(name=>form.elements.namedItem(name).checked).length;$('filterCount').textContent=count;$('filterCount').classList.toggle('hidden',!count);}
  function bindFilters(){
    function applyFilters(){clearTimeout(searchTimer);if(!$('filters').reportValidity())return;page=1;syncSection();load();}
    $('filters').addEventListener('submit',event=>{event.preventDefault();if(!$('filters').reportValidity())return;$('advancedFilters').open=false;applyFilters();});
    $('filters').elements.namedItem('q').addEventListener('input',event=>{if(event.isComposing)return;clearTimeout(searchTimer);searchTimer=setTimeout(applyFilters,300);});
    $('filters').elements.namedItem('q').addEventListener('compositionend',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(applyFilters,300);});
    for(const name of ['sort','direction'])$('filters').elements.namedItem(name).addEventListener('change',applyFilters);
    $('signalFilters').addEventListener('change',updateFilterCount);
    document.addEventListener('click',event=>{if(!$('advancedFilters').contains(event.target))$('advancedFilters').open=false;});
    $('advancedFilters').addEventListener('keydown',event=>{if(event.key==='Escape'){$('advancedFilters').open=false;$('advancedFilters').querySelector('summary').focus();}});
    $('prev').onclick=()=>{if(!loading&&page>1){page--;load();}};$('next').onclick=()=>{if(!loading&&page<pages){page++;load();}};
    $('section').onchange=()=>switchSection($('section').value);
    $('overviewDays').onchange=()=>{syncUrl();loadOverview();};
    document.querySelectorAll('[data-section]').forEach(button=>button.onclick=()=>switchSection(button.dataset.section));
    $('resetFilters').onclick=()=>{const date=$('date').value,scope=$('scope').value,days=$('overviewDays').value;clearTimeout(searchTimer);$('filters').reset();$('advancedFilters').open=false;$('date').value=date;$('scope').value=scope;$('overviewDays').value=days;syncSection();page=1;load();};
  }
  for(const [id,step] of [['dayBack',-1],['dayForward',1]])$(id).onclick=()=>{
    const day=$('date');if(step<0)day.stepDown();else day.stepUp();
    day.dispatchEvent(new Event('change'));
  };
  $('date').onchange=()=>{if($('date').reportValidity()){setFollowing(false);changeDate();}};
  addEventListener('pagehide',()=>{clearTimeout(searchTimer);clearInterval(ticker);ready=false;generation++;overviewRequest?.abort();if(daily){clearDaily();window.InventoryOverview.clear();}feed?.clear();});
  addEventListener('pageshow',event=>{if(event.persisted)location.reload();});
  async function boot(){
    try{
      const auth=await get(root.dataset.bootstrap);
      if(!auth.user){location.replace(`${root.dataset.home}?auth=login&next=${encodeURIComponent(location.pathname+location.search)}`);return;}
      const query=new URLSearchParams(location.search);
      diagnostics=!!auth.user.can_view_inventory_diagnostics;
      const scope=window.MonitorScope.choose(auth.user);
      window.MonitorScope.setScope(query,scope);
      history.replaceState(history.state,'','?'+query);
      window.WorkspaceNavigation.init({user:auth.user,csrf:auth.csrf_token,active:'dashboard'});
      if(daily){
        initReports();
        bindFilters();
        document.querySelector('.quality-panel').classList.toggle('hidden',!diagnostics);
        document.querySelector('[data-section="pending"]').classList.toggle('hidden',!diagnostics);
        const pending=document.querySelector('#section option[value="pending"]');
        if(diagnostics)pending.disabled=pending.hidden=false;
        else pending.remove();
      }else $('filters').onsubmit=event=>event.preventDefault();
      $('date').value=updateDateRange();
      for(const element of $('filters').elements){
        if(!element.name||!query.has(element.name))continue;
        const value=query.get(element.name);
        if(element.type==='checkbox')element.checked=value==='1';
        else if(element.tagName!=='SELECT'||[...element.options].some(option=>option.value===value))element.value=value;
      }
      if(daily){
        syncSection();
        page=Math.max(1,parseInt(query.get('page'),10)||1);
      }
      readerId=auth.user.id;
      const recent=!query.has('date')&&(!feed||!['07','14','21'].includes(query.get('slot')));
      setFollowing(recent);lastCheck=Date.now();
      if(feed){
        feed.init({get,syncUrl,query,userId:readerId,navigate:followInventory,
          pinDate:()=>setFollowing(false),retry:()=>following?readLatest():feed.refresh()});
      }else{
        $('dailyDetails').open=query.get('details')==='1'||(!query.has('details')&&
          (query.has('peers')||query.has('single')||!!query.get('q')||page>1||$('section').value!=='signals'));
      }
      ready=true;$('followLatest').disabled=false;
      ticker=setInterval(checkForNewScan,checkInterval);
      syncUrl();
      if(feed)await feed.refresh({recent});
      else{dateLoad=loadOverview();await dateLoad;restoreRank();}
    }catch(error){
      if(daily)clearDaily();
      const notice=daily?$('error'):$('signalNotice');
      notice.textContent=error.message;
      notice.hidden=false;
      $('entryError').hidden=false;
      $('entryError').onclick=()=>location.reload();
    }
  }
  boot();
})();
