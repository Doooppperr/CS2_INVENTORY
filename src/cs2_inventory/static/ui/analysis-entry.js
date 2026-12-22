(() => {
  'use strict';
  const shell = document.getElementById('dashboard');
  if (!shell) return;
  async function start() {
    const res = await fetch(shell.dataset.bootstrap, {cache:'no-store'});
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
  }
  window.analysisReady = start().catch(() => {
    const error = document.getElementById('entryError');
    error.hidden = false;
    error.onclick = () => location.reload();
  });
})();
