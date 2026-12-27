/* 明细使用同一刻度比较增减；待核实记录不绘制有效变动条。 */
(() => {
  'use strict';
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const signed=value=>`${value>0?'+':''}${value}`;
  const fmt=value=>value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'—';
  function render(items,section,app,sprite='',monitorUrl){
    const back=typeof location==='undefined'?app.replace(/\/$/,'')+'/dashboard':location.pathname+location.search;
    monitorUrl??=((id,name)=>`${app.replace(/\/$/,'')}/monitors/${encodeURIComponent(id)}?source=dashboard&item=${encodeURIComponent(name)}&return_to=${encodeURIComponent(back)}`);
    const pending=section==='pending',maximum=Math.max(1,...items.flatMap(item=>[item.increase,item.decrease]));
    const account=(a,item)=>`<div class="account-detail"><a data-target="${esc(a.target_id)}" href="${esc(monitorUrl(a.target_id,item.name))}">${esc(a.label)}</a><strong>${a.before} → ${a.after}</strong><p>首次发现 ${a.first_seen} · 再次出现 ${a.reappeared}</p>${a.verified===false?`<p>${esc(a.reason)}</p>`:''}<p class="muted">${fmt(a.baseline_at)} → ${fmt(a.scanned_at)}</p></div>`;
    const owners=item=>{const returned=item.accounts.reduce((sum,a)=>sum+(a.reappeared||0),0);return `${item.accounts.length} 个账号${returned?' · 再次出现 '+returned+' 件':''}`;};
    return items.map(item=>`<details class="change-item"><summary><span class="change-name">${esc(item.name)}<small>${owners(item)}</small></span><span class="change-bars">${pending?'<span class="muted">待核实</span>':[['up',item.increase,'+'],['down',item.decrease,'−']].map(([direction,count,sign])=>`<span class="change-bar"><span class="change-direction">${direction==='up'?'新加仓':'减仓'}</span><span class="change-track" aria-hidden="true"><i class="change-fill-${direction}" style="width:${100*count/maximum}%"></i></span><b class="rank-${direction}">${sign}${count}</b></span>`).join('')}</span><span class="change-net"><small>${pending?'观测净变化':'库存净变'}</small><b>${signed(item.net)}</b></span><svg class="ui-icon change-chevron" aria-hidden="true"><use href="${esc(sprite)}#chevron-down"/></svg></summary><div class="change-expanded"><p class="change-detail-meta">${pending?'待核实观察':`${item.account_count} 个账号增加 · 单账号最大增加 +${item.max_increase}`}</p><div class="change-accounts">${item.accounts.map(a=>account(a,item)).join('')}</div></div></details>`).join('');
  }
  window.InventoryDetails={render};
})();
