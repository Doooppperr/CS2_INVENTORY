/* 只有提交表单才创建查询。预览、筛选、重试和恢复页面均不新建任务。 */
(() => {
  'use strict';
  const idRe = /^7656119\d{10}$/;
  const urlRe = /^https?:\/\/(?:www\.)?steamcommunity\.com\/profiles\/(7656119\d{10})\/?(?:[?#][^\s]*)?$/i;
  const states = {queued:'等待扫描', running:'正在更新库存', completed:'已完成', succeeded:'已完成', failed:'查询失败', cancelled:'已取消'};
  const $ = id => document.getElementById(id);

  function draft(text) {
    const items = new Map(), errors = [];
    let duplicates = 0, start = 0;
    text.split('\n').forEach((raw, i) => {
      const line = raw.trim(), row = {number:i+1, start, end:start+raw.length};
      start += raw.length + 1;
      if (!line) return;
      const match = /^([^\s,，]+)(?:[\s,，]+(.*))?$/u.exec(line);
      const token = match?.[1] || '', alias = (match?.[2] || '').trim();
      const id = idRe.test(token) ? token : urlRe.exec(token)?.[1];
      if (!id) errors.push({...row, reason:'请输入有效的 SteamID64 或数字主页链接'});
      else if ([...alias].length > 50) errors.push({...row, reason:'备注超过 50 个字符'});
      else if (items.has(id)) duplicates++;
      else items.set(id, {steamid:id, alias, number:row.number});
    });
    return {items:[...items.values()], errors, duplicates};
  }

  // 历史和实时结果按同一分区展示。缺失的数量保留为未知，每个分区保留自己的时间。
  function sectionsMarkup(sections, esc, fmt) {
    return [['protected','黄锁'], ['other','其他可见物品']].map(([key,title]) => {
      const section = sections[key] || {};
      const number = section.total_items;
      const value = Number.isInteger(number) ? `${number.toLocaleString('zh-CN')} 件` : '—';
      const updated = section.updated_at ? `<time>${esc(fmt(section.updated_at))}</time>` : '';
      const label = `<span>${title} <b>${value}</b></span>${updated}`;
      const rows = (section.items || []).map(item =>
        `<div class="item-row"><span>${esc(item.name)}</span><span>${esc(item.count)} 件</span></div>`
      );
      if (!rows.length) return `<div class="query-part" data-part="${key}">${label}</div>`;
      return `<details data-part="${key}" ${key === 'protected' ? 'open' : ''}>
        <summary class="query-part">${label}${$('adminChevron').innerHTML}</summary>${rows.join('')}</details>`;
    }).join('');
  }

  // 扫描时第二个分区可能稍后才返回。保留已经操作过的展开项和键盘焦点。
  function updateSections(body, html) {
    const activeLink = body.querySelector('a:focus')?.href;
    const prev = new Map([...body.querySelectorAll('details')].map(node => [
      node.dataset.part, {open:node.open, focused:node.querySelector('summary') === document.activeElement}
    ]));
    body.innerHTML = html;
    for (const next of body.querySelectorAll('details')) {
      const before = prev.get(next.dataset.part);
      if (!before) continue;
      next.open = before.open;
      if (before.focused) next.querySelector('summary').focus({preventScroll:true});
    }
    if (activeLink) [...body.querySelectorAll('a')].find(a => a.href === activeLink)?.focus({preventScroll:true});
  }

  function create(tag, text) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    return node;
  }

  function bind({api,user,active,esc,sectionsMarkup,recordUrl,targetUrl,rate}) {
    const field = $('adminSteamid'), button = $('adminQuery'), status = $('instantStatus');
    const clear = $('instantClear'), preview = $('instantPreview'), errors = $('instantProblems');
    const locked = $('instantLocked'), title = $('instantResultsTitle');
    const edit = $('instantEdit'), form = $('instantQueryForm');
    let posting = false, submitted = '', version = 0, cleared = null;

    function paintDraft() {
      const parsed = draft(field.value), n = parsed.items.length;
      const over = n > 20, bad = over || !!parsed.errors.length;
      field.setAttribute('aria-invalid', String(bad));
      errors.hidden = !bad;
      errors.replaceChildren();
      if (over) errors.append(create('p', `共 ${n} 个不同目标，每批最多 20 个`));
      if (parsed.errors.length) {
        const list = create('ul');
        for (const row of parsed.errors.slice(0, 5)) {
          const li = create('li'), fix = create('button', `第 ${row.number} 行 · ${row.reason}`);
          fix.type = 'button';
          fix.className = 'instant-row-fix';
          fix.onclick = () => {field.focus(); field.setSelectionRange(row.start, row.end);};
          li.append(fix);
          list.append(li);
        }
        errors.append(list);
        if (parsed.errors.length > 5) errors.append(create('p', `另有 ${parsed.errors.length-5} 行需要修改`));
      }
      const estimate = n ? `${n} 个有效目标 · 基础 ${n*2} 次请求 / ${n*2*rate} credits` : '';
      const duplicates = parsed.duplicates ? ` · 已合并 ${parsed.duplicates} 行重复目标` : '';
      $('queryEstimate').textContent = submitted === field.value ? '' : estimate + duplicates;
      clear.hidden = !field.value && !cleared;
      clear.textContent = cleared ? '撤销' : '清空';
      clear.setAttribute('aria-label', cleared ? '撤销清空' : '清空');
      clear.disabled = posting;
      preview.hidden = !n;
      $('instantPreviewLabel').textContent = over ? `预览前 20 个目标（共 ${n} 个）` : `预览 ${n} 个目标`;
      $('instantPreviewList').replaceChildren(...parsed.items.slice(0,20).map(x => {
        const li = create('li', x.steamid);
        if (x.alias) li.append(create('small',x.alias));
        return li;
      }));
      button.disabled = posting || !n || bad || submitted === field.value;
      return parsed;
    }

    const container = $('adminQueryResult');
    // 返回时重新读任务，历史条目只记入口位置、筛选和展开的分区，不保存库存与备注。
    container.addEventListener('click', event => {
      const link = event.target.closest('.instant-result-actions a');
      const saved = history.state?.instantResults;
      if (!link || saved?.owner !== user() || event.defaultPrevented ||
          event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const reading = {
        only:locked.getAttribute('aria-pressed') === 'true',
        link:[...container.querySelectorAll('a')].indexOf(link),
        top:link.getBoundingClientRect().top,
        parts:[...container.children].map(card => Object.fromEntries(
          [...card.querySelectorAll('details')].map(el => [el.dataset.part, el.open])
        ))
      };
      history.replaceState({...history.state, instantResults:{...saved,reading}}, '', location.href);
    });

    function showCards(entries, {restore=false, focus=false, reading=null}={}) {
      const batch = ++version, initialReads = [];
      container.replaceChildren();
      $('instantResults').hidden = false;
      edit.hidden = false;
      edit.lastChild.textContent = restore ? '新查询' : '修改查询';
      form.hidden = true;
      locked.setAttribute('aria-pressed','false');
      const cards = new Map();

      function filterResults() {
        let accounts = 0, units = 0, observed = 0;
        for (const n of cards.values()) {
          if (!Number.isInteger(n)) continue;
          observed++;
          if (n > 0) accounts++;
          units += n;
        }
        let only = locked.getAttribute('aria-pressed') === 'true';
        if (!accounts && only) {
          only = false;
          locked.setAttribute('aria-pressed','false');
        }
        locked.hidden = entries.length < 2 || !accounts || (accounts === entries.length && !only);
        for (const [card,n] of cards) card.hidden = only && !(n > 0);
        const coverage = observed === entries.length ? `${entries.length} 个账号` : `${observed}/${entries.length} 个账号有数据`;
        title.textContent = observed ? `黄锁 ${units.toLocaleString('zh-CN')} 件 · ${only ? accounts+' 个账号' : coverage}`
          : `本批结果 · ${entries.length} 个账号`;
      }
      locked.onclick = () => {
        locked.setAttribute('aria-pressed', String(locked.getAttribute('aria-pressed') !== 'true'));
        filterResults();
      };
      for (const entry of entries) {
        const card = create('article'), head = create('header'), info = create('p');
        const heading = create('h4', entry.alias || entry.steamid || `查询记录 #${entry.job_id}`);
        const summary = create('p', '正在读取结果…'), body = create('div'), actions = create('div');
        const retry = create('button','重新读取结果');
        card.className = 'query-result';
        info.className = 'meta';
        summary.setAttribute('role','status');
        body.className = 'query-body';
        actions.className = 'instant-result-actions';
        retry.hidden = true;
        retry.type = 'button';
        retry.className = 'ghost';
        actions.append(retry);
        if (!entry.reused) {
          const historyLink = create('a','查看本条历史记录');
          historyLink.href = recordUrl(entry.job_id);
          actions.append(historyLink);
        }
        if (entry.target_id) {
          const stock = create('a','查看当前库存');
          stock.href = targetUrl(entry.target_id);
          actions.append(stock);
        }
        info.textContent = [entry.alias ? entry.steamid : '',entry.reused ? '复用已有任务' : ''].filter(Boolean).join(' · ');
        heading.tabIndex = -1;
        head.append(heading,info,summary);
        card.append(head,body,actions);
        container.append(card);
        cards.set(card, null);
        let markup = null;
        const yours = () => batch === version && active() && card.isConnected;

        async function read() {
          if (!yours()) return;
          const fromRetry = document.activeElement === retry;
          retry.disabled = true;
          try {
            const data = await api(`api/jobs/${entry.job_id}`);
            if (!yours()) return;
            if (!entry.alias && !entry.steamid && data.result?.query_alias) heading.textContent = data.result.query_alias;
            const ongoing = data.status === 'queued' || data.status === 'running';
            let result = data.result;
            if (result?.target_id && !result.inventory_sections && data.status === 'completed') {
              result = await api(`api/monitors/${result.target_id}`);
              if (!yours()) return;
              if (restore && entry.reused) heading.textContent = result.target?.steamid || heading.textContent;
            }
            const sections = result?.inventory_sections;
            let html = sections ? sectionsMarkup(sections) : '';
            if (!ongoing && data.error) html += `<p>${esc(data.error)}</p>`;
            if (!ongoing && !sections && !data.error) html += '<p>本条记录没有物品明细</p>';
            const diag = data.result?.diagnostics || data.result?.quality;
            if (!ongoing && diag) html += `<details data-part="diagnostics"><summary>查询诊断</summary><pre>${esc(JSON.stringify(diag,null,2))}</pre></details>`;
            if (html !== markup) {
              updateSections(body,html);
              markup = html;
            }
            cards.set(card, sections?.protected?.total_items);
            filterResults();
            summary.textContent = states[data.status] || data.status;
            retry.hidden = true;
            if (fromRetry && (document.activeElement === document.body || document.activeElement === retry)) (card.hidden ? title : heading).focus();
            if (ongoing) setTimeout(read,2500);
          } catch (error) {
            if (!yours()) return;
            const ended = [401,403,404,410].includes(error.status);
            summary.textContent = ended ? error.message : '暂时无法读取结果';
            retry.hidden = ended;
            if (ended) {
              cards.set(card,null);
              body.replaceChildren();
              filterResults();
            }
          } finally {retry.disabled = false;}
        }
        if (restore && !entry.reused) {
          initialReads.push(api(`api/admin/queries/${entry.job_id}`).then(meta => {
            if (!yours()) return;
            heading.textContent = meta.alias || meta.steamid;
            info.textContent = meta.alias ? meta.steamid : '';
          }).catch(() => { /* 独立任务结果仍能正常读取。 */ }));
        }
        retry.onclick = read;
        initialReads.push(read());
      }
      filterResults();
      if (restore) status.textContent = '已恢复本批结果';
      if (focus) title.focus();
      if (reading) {
        // 先等各账号的第一次读取结束再定位，避免慢响应把用户已选中的新位置拉回。
        const moved = new AbortController();
        for (const type of ['pointerdown','keydown','wheel','touchstart']) {
          window.addEventListener(type, () => moved.abort(), {signal:moved.signal, passive:true});
        }
        Promise.all(initialReads).then(() => requestAnimationFrame(() => {
          if (moved.signal.aborted) return;
          moved.abort();
          if (batch !== version || !active()) return;
          locked.setAttribute('aria-pressed', String(reading.only));
          filterResults();
          [...container.children].forEach((card,i) => {
            for (const el of card.querySelectorAll('details')) {
              el.open = reading.parts[i]?.[el.dataset.part] ?? el.open;
            }
          });
          const link = container.querySelectorAll('a')[reading.link];
          if (!link?.getClientRects().length) {title.focus(); return;}
          link.focus({preventScroll:true});
          window.scrollBy({top:link.getBoundingClientRect().top - reading.top, behavior:'instant'});
        }));
      }
    }

    field.addEventListener('input', () => {
      cleared = null;
      submitted = '';
      if (!posting) status.textContent = '';
      paintDraft();
    });
    clear.onclick = () => {
      // 只在当前表单里保留上次清空的草稿，继续输入就丢弃。
      const undo = cleared;
      cleared = undo ? null : {text:field.value, start:field.selectionStart, end:field.selectionEnd, preview:preview.open};
      field.value = undo?.text || '';
      preview.open = !!undo?.preview;
      submitted = status.textContent = '';
      paintDraft();
      field.focus();
      if (undo) field.setSelectionRange(undo.start, undo.end);
    };
    edit.onclick = () => {
      form.hidden = false;
      edit.hidden = true;
      status.textContent = submitted = '';
      paintDraft();
      field.focus();
      field.select();
    };
    field.addEventListener('keydown', e => {
      if (cleared && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey && !e.altKey && !e.isComposing) {
        e.preventDefault();
        clear.click();
        return;
      }
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.isComposing) {
        e.preventDefault();
        if (!e.repeat && !button.disabled) $('instantQueryForm').requestSubmit();
      }
    });
    $('instantQueryForm').onsubmit = async event => {
      event.preventDefault();
      const parsed = paintDraft();
      if (button.disabled) return;
      posting = true;
      field.readOnly = clear.disabled = button.disabled = true;
      button.textContent = '正在提交…';
      status.textContent = '';
      try {
        const items = parsed.items.map(({steamid,alias}) => ({steamid,alias}));
        const data = await api('api/admin/queries',{method:'POST',body:JSON.stringify({items})});
        submitted = field.value;
        preview.open = false;
        const reused = data.items.filter(x => x.reused).length;
        const text = [`新建 ${data.items.length-reused} 个任务`];
        if (reused) text.push(`复用 ${reused} 个`);
        if (data.estimated_requests) text.push(`基础 ${data.estimated_requests} 次请求 / ${data.estimated_requests*data.credits_per_request} credits`);
        status.textContent = text.join(' · ');
        // 浏览器只保存该页的任务编号，不保存账号名和备注。
        const saved = data.items.map(({job_id,target_id,reused}) => ({job_id,target_id,reused}));
        history.replaceState({...history.state,instantResults:{owner:user(),entries:saved}},'',location.href);
        showCards(data.items,{focus:[document.body,field,button].includes(document.activeElement)});
      } catch (error) {
        status.textContent = error.status && error.status < 500 ? error.message : '提交结果未确认，请先查看查询历史';
      } finally {
        posting = field.readOnly = false;
        button.textContent = '开始查询';
        paintDraft();
      }
    };
    paintDraft();
    return {resume() {
      const state = history.state?.instantResults;
      if (state?.owner !== user() || !state?.entries?.length) return;
      if (state.reading) history.replaceState({...history.state,instantResults:{...state,reading:null}},'',location.href);
      showCards(state.entries,{restore:true,reading:state.reading});
    }};
  }
  window.AdminInstantQuery = {draft,bind,sectionsMarkup,updateSections};
})();
