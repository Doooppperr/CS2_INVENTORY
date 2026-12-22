/* 二级菜单以最近一次父项指针位置和子菜单近侧的两个角判断意图。 */
(() => {
  'use strict';
  const root = document.getElementById('systemMenu');
  if (!root) return;
  const opener = root.querySelector('[aria-controls]');
  const popup = document.getElementById(opener.getAttribute('aria-controls'));
  const rows = Array.from(root.querySelectorAll('.flyout-row'));
  const touch = () => matchMedia('(hover:none), (pointer:coarse)').matches;
  const extend = (button, visible) => button.setAttribute('aria-expanded', String(visible));
  let current = null, anchor = null, opening, closing, changing, pending;
  function expand(row) {
    clearTimeout(changing);
    pending = null;
    current = row;
    rows.forEach(item => {
      item.lastElementChild.hidden = item !== row;
      extend(item.firstElementChild, row === item);
    });
    if (row) {
      const sub = row.lastElementChild;
      sub.classList.remove('flip');
      sub.classList.toggle('flip', sub.getBoundingClientRect().right > innerWidth - 12);
    }
  }
  function open() {
    clearTimeout(opening);
    clearTimeout(closing);
    popup.hidden = false;
    extend(opener, true);
  }
  function close() {
    clearTimeout(opening);
    clearTimeout(closing);
    popup.hidden = true;
    extend(opener, false);
    expand(null);
    anchor = null;
  }
  function aiming(e) {
    if (!anchor || !current) return false;
    const {left, right, top, bottom} = current.lastElementChild.getBoundingClientRect();
    const edge = left > anchor.x ? left : right;
    const fraction = (e.clientX - anchor.x) / (edge - anchor.x);
    if (!(fraction >= 0 && fraction <= 1)) return false;
    return e.clientY >= anchor.y + (top - 8 - anchor.y) * fraction
      && e.clientY <= anchor.y + (bottom + 8 - anchor.y) * fraction;
  }
  root.addEventListener('pointerenter', () => {
    if (touch()) return;
    clearTimeout(closing);
    opening = setTimeout(open, 140);
  });
  root.addEventListener('pointerleave', () => {
    clearTimeout(opening);
    if (!touch()) closing = setTimeout(close, 260);
  });
  popup.addEventListener('pointermove', e => {
    if (touch()) return;
    const row = e.target.closest('.flyout-row');
    if (row === current && current) {
      clearTimeout(changing);
      pending = null;
      if (!current.lastElementChild.contains(e.target)) anchor = {x:e.clientX, y:e.clientY};
      return;
    }
    if (!row) return;
    const hold = aiming(e);
    if (pending === row && hold) return;
    clearTimeout(changing);
    pending = row;
    const position = {x:e.clientX,y:e.clientY};
    changing = setTimeout(() => { expand(row); anchor = position; }, hold ? 420 : 96);
  });
  root.addEventListener('click', e => {
    const link = e.target.closest('a');
    if (link === opener && (touch() || popup.hidden)) {
      e.preventDefault();
      if (popup.hidden) open(); else close();
    } else if (touch() && link?.parentNode.classList.contains('flyout-row')) {
      e.preventDefault();
      expand(current === link.parentNode ? null : link.parentNode);
    }
  });
  root.addEventListener('keydown', e => {
    const row = e.target.closest('.flyout-row');
    if (e.key === 'Escape') {close();opener.focus();}
    else if (e.target === opener && ['ArrowDown',' '].includes(e.key)) {
      e.preventDefault();open();rows[0].firstElementChild.focus();
    } else if (row && e.key === 'ArrowRight') {
      e.preventDefault();expand(row);row.lastElementChild.firstElementChild.focus();
    } else if (row && e.key === 'ArrowLeft') {
      e.preventDefault();expand(null);row.firstElementChild.focus();
    }
  });
  document.addEventListener('pointerdown', e => {if (!root.contains(e.target)) close();});
  root.addEventListener('focusout', e => {if (!root.contains(e.relatedTarget)) close();});
})();
