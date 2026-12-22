(() => {
  'use strict';
  async function load() {
    const root = document.getElementById('adminOverviewPage');
    if (!root || document.getElementById('diskUsage')) return;

    const url = new URL('api/workspace/storage', new URL(document.getElementById('workspaceNavigation').dataset.home,location.origin));
    const response = await fetch(url, {cache:'no-store'});
    if (!response.ok) return;
    const d = await response.json(), format = n => n >= 2**30 ? (n / 2**30).toFixed(1) + ' GB' : Math.round(n / 2**20) + ' MB';
    const view = document.createElement('section');
    view.id = 'diskUsage';
    const title = document.createElement('h2');
    title.textContent = '数据存储';
    const list = document.createElement('dl');
    for (const [key,value] of [['可用空间',format(d.free)+' / '+format(d.total)],['业务数据库',format(d.database)],['发布备份 · '+d.backups+' 份',format(d.backup_bytes)],['快照保留',d.retention+' 天'],['历史记录',d.history_days+' 天'],['最早记录',d.history_start || '—']]) {
      const group = document.createElement('div'), name = document.createElement('dt'), number = document.createElement('dd');
      name.textContent = key;
      number.textContent = value;
      group.append(name,number);
      list.append(group);
    }
    view.append(title,list);
    if (location.hash === '#diskUsage') root.prepend(view);
    else root.append(view);
  }
  const requested = new URLSearchParams(location.search);
  if (requested.get('view') === 'admin' && (requested.get('section') || 'overview') === 'overview') {
    document.addEventListener('workspace:ready', e => {
      if (e.detail.diagnostics) load().catch(() => {});
    }, {once:true});
  }
})();
