/* 监控范围只决定导航和筛选。权限始终在 API 中重新计算。 */
(() => {
  'use strict';
  const id = key => document.getElementById(key);
  const header = id('workspaceNavigation');
  if (!header) return;
  const app = new URL('app', new URL(header.dataset.home, location.origin));
  const board = new URL(app.pathname + '/dashboard', app);
  const url = new URL(location.href);
  const args = url.searchParams;
  const analysis = url.pathname.replace(/\/$/, '') === board.pathname;
  function choose(user) {
    const memory = 'monitor-scope:' + user.id;
    const isAdmin = user.can_view_inventory_diagnostics;
    let saved = 'all';
    try {saved = localStorage.getItem(memory) || saved;} catch {}
    let value = 'mine';
    if (isAdmin) {
      const byTarget = args.get('view') === 'admin' && args.get('section') === 'targets';
      const personal = ['monitors', 'subscriptions'].includes(args.get('view'));
      const fromLink = analysis ? args.get('user_id') : args.get('subscriber_id');
      value = fromLink || (personal ? 'mine' : byTarget ? 'all' : args.get('scope') || saved);
      if (!/^(all|mine|[1-9]\d*)$/.test(value)) value = 'all';
      if (analysis || personal || byTarget) {
        try { localStorage.setItem(memory, value); } catch {}
      }
    }
    return value;
  }
  function setScope(params, key) {
    params.set('scope', key === 'mine' ? 'mine' : 'all');
    params.delete('user_id');
    if (!['all','mine'].includes(key)) params.set('user_id', key);
  }
  function route(section, key, same = false) {
    if (section === 'analysis') {
      const page = new URL(same ? location.href : board.href);
      setScope(page.searchParams, key);
      if (same) {
        const q = page.searchParams;
        ['a_page','page','focus_account','a_target','a_key','a_detail'].forEach(name=>q.delete(name));
      }
      return page.pathname + page.search;
    }
    const q = new URLSearchParams(key === 'mine' ? {view:'monitors'} : {view:'admin',section:'targets'});
    if (!['all','mine'].includes(key)) q.set('subscriber_id',key);
    if (same) {
      const here = new URLSearchParams(location.search);
      const search = here.get('target_q') || here.get('q');
      if (search) q.set(key === 'mine' ? 'q' : 'target_q', search);
    }
    return app.pathname + '?' + q;
  }
  function init(user) {
    document.dispatchEvent(new CustomEvent('workspace:ready',{detail:{diagnostics:user.can_view_inventory_diagnostics}}));
    const current = choose(user);
    const navLink = section => header.querySelector('[data-workspace="' + section + '"]');
    navLink('query').classList.toggle('hidden', !user.can_query_inventory);
    id('systemMenu').classList.toggle('hidden', user.role !== 'admin');
    if (!user.can_view_inventory_diagnostics) return;
    navLink('dashboard').href = route('analysis', current);
    header.querySelector('.workspace-brand').href = navLink('dashboard').href;
    navLink('monitors').href = route('monitors', current);
    if (!(analysis || ['monitors','subscriptions'].includes(args.get('view')) ||
      (args.get('view') === 'admin' && args.get('section') === 'targets') ||
      /\/monitors\/\d+/.test(url.pathname))) return;
    const choices = id('scopeChoices'), menu = id('customerScope');
    const target = key => route(analysis ? 'analysis' : 'monitors', key, true);
    id('scopeSwitch').hidden = false;
    const byCustomer = !['mine','all'].includes(current);
    header.querySelectorAll('[data-range]').forEach(option => {
      const key = option.dataset.range;
      if (key !== 'user') option.href = target(key);
      if (key === current || (byCustomer && key === 'user')) option.setAttribute('aria-current','true');
    });
    const search = id('scopeFilter');
    function filter() {
      const match = search.value.trim().toLowerCase();
      for (const link of choices.children) link.hidden = !link.textContent.toLowerCase().includes(match);
    }
    search.oninput = filter;
    let loaded = false;
    async function populate() {
      if (loaded) return;
      loaded = true;
      try {
        const r = await fetch(new URL('api/workspace/customers', new URL(header.dataset.home,location.origin)), {cache:'no-store'});
        if (!r.ok) throw Error();
        const data = await r.json();
        choices.replaceChildren();
        for (const person of data.customers) {
          const link = document.createElement('a');
          link.textContent = person.name;
          link.href = target(String(person.id));
          if (String(person.id) === current) {
            id('scopeName').textContent = person.name;
            link.setAttribute('aria-current','true');
          }
          choices.append(link);
        }
        if (!data.customers.length) choices.textContent = '暂无用户';
        filter();
      } catch { choices.textContent = '读取失败，重新打开重试'; loaded = false; }
    }
    if (byCustomer) populate();
    menu.ontoggle = () => { if (menu.open) {populate();search.focus();} };
    document.addEventListener('pointerdown', e => {if (!menu.contains(e.target)) menu.open=false;});
    menu.addEventListener('keydown', e => {
      if (e.key === 'Escape') {menu.open=false;menu.querySelector('summary').focus();}
      if (e.key === 'Enter' && e.target === search) choices.querySelector('a:not([hidden])')?.click();
    });
  }
  window.MonitorScope = { init, choose, route, setScope };
})();
