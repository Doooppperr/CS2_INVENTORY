(() => {
  'use strict';
  const shell = document.getElementById('dashboard');
  if (!shell) return;
  async function start() {
    const res = await fetch(shell.dataset.bootstrap, {cache:'no-store'});
    if (!res.ok) throw new Error('无法读取登录状态');
    const auth = await res.json();
    if (!auth.user) {
      location.replace(shell.dataset.home + '?auth=login&next=' + encodeURIComponent(location.pathname + location.search));
      return;
    }
    const params = new URLSearchParams(location.search);
    const scope = MonitorScope.choose(auth.user);
    if (!auth.user.can_view_inventory_diagnostics || !params.has('scope')) {
      MonitorScope.setScope(params, scope);
      history.replaceState(history.state, '', '?' + params + location.hash);
    }
    WorkspaceNavigation.init({user:auth.user,csrf:auth.csrf_token,active:'dashboard'});
    await import('../analysis/index.js');
  }
  start().catch(() => {
    const content = document.getElementById('analysisContent');
    content.replaceChildren();
    content.setAttribute('aria-busy', 'false');
    const error = document.getElementById('entryError');
    error.hidden = false;
    error.onclick = () => location.reload();
  });
})();
