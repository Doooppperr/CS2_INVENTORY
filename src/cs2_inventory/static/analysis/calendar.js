import {beijingDay} from './route.js';
import {esc, fmt, icon, signed} from './components.js';

function calendarDay(row, date, day, inventory, today) {
  const classes = ['an-date'];
  if (date === today) classes.push('an-current');
  if (!row || row.net == null) {
    return `<span class="${classes.join(' ')} an-outside" title="${date} · 无对比数据">
      <span>${day}</span><span>—</span></span>`;
  }
  const activity = row.add + row.remove + row.unlocked_add + row.released;
  if (activity > 0) classes.push('an-active-day');
  const label = `${date}，净变化 ${signed(row.net)}，新进黄锁 ${fmt(row.add)}，减仓 ${fmt(row.remove)}，`
    + `非锁新增 ${fmt(row.unlocked_add)}，解锁 ${fmt(row.released)}`;
  const items = inventory ? row.items?.slice(0, 3).map(item =>
    `<span class="an-calendar-item"><span>${esc(item.name)}</span><span>${signed(item.net)}</span></span>`
  ).join('') : '';
  const details = activity ? `
    <span class="an-day-counts">
      ${row.add ? `<span class="an-gold">锁 +${fmt(row.add)}</span>` : ''}
      ${row.remove ? `<span>减 ${fmt(row.remove)}</span>` : ''}
      ${row.unlocked_add ? `<span>增 ${fmt(row.unlocked_add)}</span>` : ''}
      ${row.released ? `<span>解锁 ${fmt(row.released)}</span>` : ''}
    </span>${items || ''}` : '';
  return `<button type="button" class="${classes.join(' ')}" data-calendar-day="${date}"
    aria-label="${label}" title="${label}" ${activity ? 'aria-haspopup="dialog"' : 'disabled'}>
    <span class="an-day">${day}</span><span class="an-net">${signed(row.net)}</span>${details}
  </button>`;
}

export function calendar(data, month = data.dates[0].slice(0, 7)) {
  const months = [...new Set(data.dates.map(day => day.slice(0, 7)))];
  const index = months.indexOf(month);
  const [year, number] = month.split('-').map(Number);
  const first = (new Date(Date.UTC(year, number - 1, 1)).getUTCDay() + 6) % 7;
  const length = new Date(Date.UTC(year, number, 0)).getUTCDate();
  const rows = new Map(data.calendar.map(row => [row.date, row]));
  const today = beijingDay();
  function turn(next, caption, arrow) {
    return `<button type="button" class="an-icon-btn" data-month="${next || ''}" aria-label="${caption}"
      ${next ? '' : 'disabled'}>${icon('chevron-' + arrow)}</button>`;
  }
  return `<div class="an-section-title"><h2>操作月历</h2>
    <div class="an-month-nav">
      ${turn(months[index + 1], '上月', 'left')}
      <span role="status">${year} 年 ${number} 月</span>
      ${turn(months[index - 1], '下月', 'right')}
    </div></div>
    <div class="an-calendar">
      ${[...'一二三四五六日'].map(day => `<span class="an-weekday">${day}</span>`).join('')}
      ${'<span aria-hidden="true"></span>'.repeat(first)}
      ${Array.from({length}, (_, i) => {
        const date = `${month}-${String(i + 1).padStart(2, '0')}`;
        return calendarDay(rows.get(date), date, i + 1, Boolean(data.warehouse), today);
      }).join('')}
    </div>`;
}
