/* 鼠标离开父项后，保留通向子菜单近侧两角的移动通道。 */
(() => {
  'use strict';
  const root = document.getElementById('systemMenu');
  if (!root) return;
  const trigger = root.querySelector('[aria-controls]');
  const popup = document.getElementById(trigger.getAttribute('aria-controls'));
  const rows = Array.from(popup.querySelectorAll('.flyout-row'));
  const entries = () => [...popup.querySelectorAll(':scope > a:not([hidden]), .flyout-row > a')];
  const narrow = matchMedia('(max-width:720px)');
  const hover = e => e.pointerType === 'mouse' && !narrow.matches;
  const expanded = (button, visible) => button.setAttribute('aria-expanded', String(visible));
  const point = event => ({x: event.clientX, y: event.clientY});
  let current = null, anchor = null, opening, closing, changing, pending;

  function cancelSwitch() {
    clearTimeout(changing);
    pending = null;
  }
  function expand(row, start = null) {
    cancelSwitch();
    current = row;
    anchor = start;
    rows.forEach(item => {
      item.lastElementChild.hidden = item !== row;
      expanded(item.firstElementChild, row === item);
    });
    if (!row || narrow.matches) return;
    const sub = row.lastElementChild;
    sub.classList.remove('flip');
    sub.classList.toggle('flip', sub.getBoundingClientRect().right > innerWidth - 12);
  }
  function fitMenu() {
    if (popup.hidden || !narrow.matches) return;
    const room = innerHeight - popup.getBoundingClientRect().top - 16;
    popup.style.setProperty('--menu-room', Math.max(44, 4 * Math.floor(room / 4)) + 'px');
  }
  window.addEventListener('resize', fitMenu);
  function open() {
    clearTimeout(opening);
    clearTimeout(closing);
    for (const id of ['accountMenu','customerScope']) {
      const menu = document.getElementById(id);
      if (menu) menu.open = false;
    }
    popup.hidden = false;
    fitMenu();
    expanded(trigger, true);
  }
  function close() {
    clearTimeout(opening);
    clearTimeout(closing);
    popup.hidden = true;
    expanded(trigger, false);
    expand(null);
  }
  function aiming({x, y}) {
    if (!anchor || !current) return false;
    const {left, right, top, bottom} = current.lastElementChild.getBoundingClientRect();
    const edge = left > anchor.x ? left : right;
    const fraction = (x - anchor.x) / (edge - anchor.x);
    if (!(fraction > 0 && fraction <= 1)) return false;
    return y >= anchor.y + (top - anchor.y) * fraction &&
           y <= anchor.y + (bottom - anchor.y) * fraction;
  }
  root.addEventListener('pointerenter', e => {
    if (!hover(e)) return;
    clearTimeout(closing);
    if (popup.hidden) opening = setTimeout(open, 144);
  });
  root.addEventListener('pointerleave', e => {
    clearTimeout(opening);
    cancelSwitch();
    if (hover(e)) closing = setTimeout(close, 280);
  });
  popup.addEventListener('pointermove', e => {
    if (!hover(e)) return;
    const row = e.target.closest('.flyout-row');
    const position = point(e);
    if ((!row && e.target.parentNode !== popup) || row === current) {
      cancelSwitch();
      if (current && row && !row.lastElementChild.contains(e.target)) anchor = position;
      return;
    }
    // 在三角内移动时持续延后切换。停在另一父项，或反向离开通道时正常切换。
    const hold = aiming(position);
    if (!hold && pending?.row === row && !pending.hold) {
      pending.start = position;
      return;
    }
    cancelSwitch();
    pending = {row, start: position, hold};
    changing = setTimeout(() => expand(row, pending.start), hold ? 440 : 96);
  });
  root.addEventListener('click', e => {
    const link = e.target.closest('a');
    if (!link || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if (link === trigger) {
      e.preventDefault();
      if (popup.hidden) open(); else close();
    } else if (link.parentNode.classList.contains('flyout-row')) {
      e.preventDefault();
      expand(current === link.parentNode ? null : link.parentNode);
    }
  });
  root.addEventListener('keydown', e => {
    const row = e.target.closest('.flyout-row');
    const triggerKey = e.target === trigger && ['ArrowDown','ArrowUp',' ','Enter'].includes(e.key);
    if (e.key === 'Escape') {
      e.preventDefault();
      if (row && current) { expand(null); row.firstElementChild.focus(); }
      else { close(); trigger.focus(); }
    } else if (triggerKey) {
      e.preventDefault(); open();
      entries().at(e.key === 'ArrowUp' ? -1 : 0).focus();
    } else if (row && ['ArrowRight',' '].includes(e.key) && e.target === row.firstElementChild) {
      e.preventDefault(); expand(row); row.lastElementChild.firstElementChild.focus();
    } else if (row && e.key === 'ArrowLeft') {
      e.preventDefault(); expand(null); row.firstElementChild.focus();
    } else if ((row || e.target.parentNode === popup) && ['ArrowUp','ArrowDown'].includes(e.key)) {
      e.preventDefault();
      const top = !row || e.target === row.firstElementChild;
      const children = top ? entries() : Array.from(row.lastElementChild.children);
      if (top) expand(null);
      const offset = e.key === 'ArrowDown' ? 1 : -1;
      children[(children.indexOf(e.target) + offset + children.length) % children.length].focus();
    }
  });
  document.addEventListener('pointerdown', e => { if (!root.contains(e.target)) close(); });
  root.addEventListener('focusout', e => { if (e.relatedTarget && !root.contains(e.relatedTarget)) close(); });
  narrow.addEventListener('change', close);
})();
