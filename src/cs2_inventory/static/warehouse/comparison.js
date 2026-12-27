(() => {
  'use strict';

  // 列表按扫描时间从新到旧排列。直接使用接口给出的北京时间，不随浏览器时区偏移。
  function mount(root, rows, onChange) {
    const range = document.createElement('div');
    range.className = 'comparison-range';
    root.replaceChildren(range);
    const destroy = () => {
      if (root.firstChild === range) root.replaceChildren();
    };

    if (rows.length < 2) {
      range.textContent = rows.length ? '只有一次快照，暂时无法对比。' : '还没有可对比的快照。';
      return destroy;
    }

    function field(id, caption, description) {
      const label = document.createElement('label');
      const select = document.createElement('select');
      select.id = id;
      select.setAttribute('aria-label', description + '（北京时间）');
      label.append(caption, select);
      range.append(label);
      return select;
    }

    const from = field('compareFrom', '从', '起始快照');
    const to = field('compareTo', '到', '结束快照');
    const labels = new Map();
    for (const row of rows) {
      const time = row.scanned_at.slice(0, 19).replace('T', ' ');
      const source = row.scan_source === 'initial' ? '首扫' : row.source === 'extra' ? '加扫'
        : row.scan_source === 'scheduled' ? '定时' : '常规';
      const name = time + ' · ' + source;
      const count = (labels.get(name) || 0) + 1;
      labels.set(name, count);
      for (const select of [from, to]) {
        const option = document.createElement('option');
        option.value = row.ref;
        option.textContent = count === 1 ? name : name + ' (' + count + ')';
        option.title = row.total_items + ' 件';
        select.append(option);
      }
    }

    const shortcuts = document.createElement('div');
    shortcuts.id = 'compareSwitch';
    shortcuts.className = 'compare-switch';
    shortcuts.setAttribute('role', 'group');
    shortcuts.setAttribute('aria-label', '与最新快照对比');
    root.append(shortcuts);

    // 快捷按钮沿用北京自然日规则，只取目标日期的最后一次快照。
    const latestDay = Date.parse(rows[0].scanned_at.slice(0, 10));
    const presets = [1, 3, 7].map(days => {
      const day = new Date(latestDay - days * 86400000).toISOString().slice(0, 10);
      const index = rows.findIndex(row => row.scanned_at.startsWith(day));
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.days = String(days);
      button.textContent = days + ' 天';
      button.disabled = index < 0;
      button.title = index < 0 ? day + ' 没有可对比的快照' : '对比 ' + day + ' 的最后一次快照与最新快照';
      button.onclick = () => choose(index, 0);
      shortcuts.append(button);
      return {button, index};
    });

    let start = -1, end = -1;
    function choose(a, b) {
      if (root.firstChild !== range) return;
      // 允许从任一端跨过另一端，始终按时间先后展示和提交。
      const earlier = Math.max(a, b), later = Math.min(a, b);
      if (later < 0 || earlier === later || (start === earlier && end === later)) {
        from.selectedIndex = start;
        to.selectedIndex = end;
        return;
      }
      if (start >= 0) {
        from.options[end].disabled = false;
        to.options[start].disabled = false;
      }
      start = from.selectedIndex = earlier;
      end = to.selectedIndex = later;
      from.options[end].disabled = true;
      to.options[start].disabled = true;
      for (const {button, index} of presets) {
        button.setAttribute('aria-pressed', String(index === start && end === 0));
      }
      onChange(rows[start].ref, rows[end].ref);
    }

    from.onchange = to.onchange = () => choose(from.selectedIndex, to.selectedIndex);
    choose(1, 0);
    return destroy;
  }

  window.InventoryComparison = {mount};
})();
