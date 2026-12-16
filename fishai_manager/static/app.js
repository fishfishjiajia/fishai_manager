/* FishAI Manager front end (vanilla JS, no build step). */
(function () {
  'use strict';

  const TOKEN = document.querySelector('meta[name="cm-token"]').content;
  const main = document.getElementById('main');
  const sidebar = document.getElementById('sidebar');
  const CHUNK = 200;

  // ================================================================ helpers

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'html') el.innerHTML = v;
        else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
        else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
        else if (v === true) el.setAttribute(k, '');
        else el.setAttribute(k, v);
      }
    }
    addKids(el, kids);
    return el;
  }
  function addKids(el, kids) {
    for (const k of kids) {
      if (k == null || k === false || k === '') continue;
      if (Array.isArray(k)) addKids(el, k);
      else el.appendChild(k instanceof Node ? k : document.createTextNode(String(k)));
    }
  }
  const $ = (sel, root) => (root || document).querySelector(sel);
  // Like el.replaceChildren(), but flattens arrays and skips null/false children.
  function fill(el, ...kids) {
    el.replaceChildren();
    addKids(el, kids);
    return el;
  }

  function qs(params) {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(params || {})) if (v != null && v !== '' && v !== false) p.set(k, v);
    const s = p.toString();
    return s ? '?' + s : '';
  }

  async function request(method, path, body) {
    const opts = { method, headers: {} };
    if (method === 'POST') {
      opts.headers['Content-Type'] = 'application/json';
      opts.headers['X-CM-Token'] = TOKEN;
      const payload = Object.assign({}, body || {});
      if (state.source && !payload.source) payload.source = state.source;
      opts.body = JSON.stringify(payload);
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch (e) {
      throw new Error('无法连接服务，它可能已经停止运行');
    }
    let data = null;
    try { data = await res.json(); } catch (e) { /* non-JSON */ }
    if (!res.ok) throw new Error((data && data.error) || ('HTTP ' + res.status));
    return data;
  }
  const get = (path, params) => {
    const p = Object.assign({}, params || {});
    if (state.source && !('source' in p)) p.source = state.source;
    return request('GET', path + qs(p));
  };
  const post = (path, body) => request('POST', path, body);

  function fmtSize(n) {
    if (n == null) return '';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(n < 10 ? 1 : 0) : n) + ' ' + units[i];
  }
  function fmtNum(n) {
    if (n == null) return '';
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
    return String(n);
  }
  const pad = n => String(n).padStart(2, '0');
  function fmtTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d)) return iso;
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  function relTime(iso) {
    const s = (Date.now() - new Date(iso)) / 1000;
    if (isNaN(s)) return '';
    if (s < 60) return '刚刚';
    if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
    if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
    if (s < 86400 * 30) return Math.floor(s / 86400) + ' 天前';
    return fmtTime(iso).slice(0, 10);
  }
  const ageDays = iso => (Date.now() - new Date(iso)) / 86400000;
  function basename(p) {
    const parts = String(p || '').split(/[\\/]/).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : String(p || '');
  }
  const cmp = (a, b) => (a || '') < (b || '') ? -1 : (a || '') > (b || '') ? 1 : 0;

  function toast(msg, type) {
    const el = h('div', { class: 'toast ' + (type || '') }, msg);
    $('#toasts').appendChild(el);
    setTimeout(() => el.remove(), type === 'error' ? 7000 : 2800);
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        toast('已复制到剪贴板');
        return;
      }
    } catch (e) { /* fall back */ }
    const ta = h('textarea', { style: { position: 'fixed', top: '0', opacity: '0' } });
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    ta.remove();
    toast(ok ? '已复制到剪贴板' : '复制失败，请手动选择复制', ok ? '' : 'error');
  }

  // ---------------------------------------------------------------- modals

  function modal({ title, body, buttons, wide }) {
    return new Promise(resolve => {
      const overlay = h('div', { class: 'overlay' });
      const valueOf = b => (typeof b.value === 'function' ? b.value() : b.value);
      const close = v => {
        overlay.remove();
        document.removeEventListener('keydown', onKey, true);
        resolve(v);
      };
      const onKey = e => {
        if (e.key === 'Escape') { e.stopPropagation(); close(null); return; }
        if (e.key === 'Enter' && !e.isComposing && e.target.tagName === 'INPUT' && e.target.type === 'text') {
          const def = buttons.find(b => b.primary);
          if (def) { e.preventDefault(); close(valueOf(def)); }
        }
      };
      const btns = buttons.map(b => h('button', { class: 'btn ' + (b.class || ''), onclick: () => close(valueOf(b)) }, b.label));
      overlay.appendChild(h('div', { class: 'modal' + (wide ? ' wide' : ''), role: 'dialog' },
        h('h2', null, title), h('div', { class: 'mbody' }, body), h('div', { class: 'mfoot' }, btns)));
      overlay.addEventListener('mousedown', e => { if (e.target === overlay) close(null); });
      document.addEventListener('keydown', onKey, true);
      document.body.appendChild(overlay);
      const input = overlay.querySelector('input[type=text]');
      if (input) { input.focus(); input.select(); } else btns[btns.length - 1].focus();
    });
  }

  function promptModal(title, opts) {
    const listId = 'dl-' + Math.random().toString(36).slice(2);
    const input = h('input', { type: 'text', value: opts.value || '', placeholder: opts.placeholder || '',
      list: opts.suggestions && opts.suggestions.length ? listId : null, maxlength: opts.maxlength || null });
    const body = [
      opts.label && h('div', { class: 'muted small', style: { marginBottom: '6px' } }, opts.label),
      input,
      opts.suggestions && h('datalist', { id: listId }, opts.suggestions.map(s => h('option', { value: s }))),
      opts.hint && h('div', { class: 'muted small', style: { marginTop: '8px', whiteSpace: 'pre-wrap' } }, opts.hint),
    ];
    return modal({ title, body, buttons: [
      { label: '取消', value: null },
      { label: opts.ok || '确定', class: 'primary', primary: true, value: () => input.value },
    ] });
  }

  function confirmModal(title, body, ok, danger) {
    return modal({ title, body, buttons: [
      { label: '取消', value: null },
      { label: ok || '确定', class: danger ? 'danger solid' : 'primary', value: true },
    ] });
  }

  // ================================================================ state

  const state = {
    source: localStorage.getItem('cm-source') || null,
    overview: null,
    sessions: [],
    sessionsKey: null,
    selected: new Set(),
    lastClicked: null,
    filters: { text: '', tag: '', age: '', empty: false, sort: 'updated' },
    view: Object.assign({ thinking: true, tools: true, meta: false },
      JSON.parse(localStorage.getItem('cm-view') || '{}')),
    fileDirty: false,
  };
  const isAgy = () => (state.overview && state.overview.source === 'agy') || state.source === 'agy';
  const assistantName = () => (state.overview && state.overview.assistant_name) || (isAgy() ? 'AGY' : 'Claude');
  const cliName = () => (state.overview && state.overview.cli_name) || (isAgy() ? 'agy' : 'claude');
  const sourceLabel = () => (state.overview && state.overview.source_label) || (isAgy() ? 'Antigravity (AGY)' : 'Claude Code');
  const skey = s => s.project + '/' + s.id;
  const projectInfo = name => (state.overview && state.overview.projects.find(p => p.name === name)) || null;
  const projectPath = name => { const p = projectInfo(name); return p ? p.path : name; };
  const sessionHref = (s, params) =>
    `#/session/${encodeURIComponent(s.project)}/${encodeURIComponent(s.id)}` + qs(params);
  const knownTags = () => [...new Set(state.sessions.map(s => s.tag).filter(Boolean))].sort();

  function renderSourceSwitch() {
    const box = $('#source-switch');
    const ov = state.overview;
    if (!box || !ov || !ov.sources || ov.sources.length <= 1) {
      if (box) fill(box);
      return;
    }
    fill(box, ov.sources.map(src => h('button', {
      type: 'button',
      role: 'tab',
      'aria-selected': String(src.id === ov.source),
      class: 'source-btn' + (src.id === ov.source ? ' active' : ''),
      title: src.root + (src.exists ? '' : '（目录不存在）'),
      onclick: () => switchSource(src.id),
    }, src.id === 'agy' ? 'AGY' : src.label, !src.exists && h('span', { class: 'miss' }, '·未找到'))));
  }

  async function switchSource(nextId) {
    if (!nextId || (state.overview && state.overview.source === nextId)) return;
    if (state.fileDirty) {
      if (!confirm('当前文件有未保存的修改，确定切换数据源？')) return;
      state.fileDirty = false;
    }
    state.source = nextId;
    localStorage.setItem('cm-source', nextId);
    state.selected.clear();
    state.sessions = [];
    state.sessionsKey = null;
    try {
      await loadOverview();
      if (!state.overview.exists) toast(`${sourceLabel()} 目录不存在：${state.overview.root_dir || state.overview.claude_dir}`, 'error');
      const r = parseRoute();
      if (r.name === 'session' || (r.name === 'sessions' && r.project) || r.name === 'files') {
        const target = r.name === 'files' ? '#/files' : '#/sessions';
        if (location.hash === target) router();
        else location.hash = target;
      } else if (r.name === 'search' && r.params.project) {
        location.hash = '#/search' + qs({ q: r.params.q, deep: r.params.deep });
      } else {
        router();
      }
    } catch (e) {
      toast(e.message, 'error');
    }
  }

  async function loadOverview() {
    let ov;
    try {
      ov = await get('/api/overview');
    } catch (e) {
      if (state.source) {
        state.source = null;
        localStorage.removeItem('cm-source');
        ov = await get('/api/overview');
      } else {
        throw e;
      }
    }
    state.overview = ov;
    state.source = ov.source || 'claude';
    document.body.dataset.source = state.source;
    document.title = `FishAI Manager · ${sourceLabel()}`;
    const dir = ov.root_dir || ov.claude_dir;
    $('#data-dir').textContent = dir;
    $('#data-dir').title = `${sourceLabel()} 目录: ${dir}`;
    renderSourceSwitch();
    renderSidebar();
  }

  // ================================================================ routing

  function parseRoute() {
    const raw = location.hash.replace(/^#\/?/, '');
    const qi = raw.indexOf('?');
    const pathPart = qi >= 0 ? raw.slice(0, qi) : raw;
    const params = Object.fromEntries(new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : ''));
    const parts = pathPart.split('/').map(p => { try { return decodeURIComponent(p); } catch (e) { return p; } });
    const name = parts[0] || 'sessions';
    if (name === 'sessions') return { name, project: parts[1] || null, params };
    if (name === 'session') return { name, project: parts[1], id: parts[2], params };
    return { name, params };
  }

  let renderSeq = 0;
  async function router() {
    const seq = ++renderSeq;
    const r = parseRoute();
    renderSidebar();
    $('#top-search-input').value = r.name === 'search' ? (r.params.q || '') : '';
    main.scrollTop = 0;
    const views = { sessions: viewSessions, session: viewSession, search: viewSearch,
      files: viewFiles, mcp: viewMcp, skills: viewSkills, storage: viewStorage, trash: viewTrash };
    const view = views[r.name];
    if (!view) { location.hash = '#/sessions'; return; }
    try {
      await view(r, seq);
    } catch (e) {
      if (seq === renderSeq) fill(main, h('div', { class: 'empty' }, '出错了：' + e.message));
    }
  }
  const stale = seq => seq !== renderSeq;
  const loading = () => fill(main, h('div', { class: 'loading' }, '加载中…'));

  function renderSidebar() {
    const ov = state.overview;
    if (!ov) return;
    const r = parseRoute();
    const total = ov.projects.reduce((a, p) => a + p.sessions, 0);
    const item = (href, label, count, active, opts) => h('a', {
      class: 'nav-item' + (active ? ' active' : ''), href, title: opts && opts.title,
    }, opts && opts.dot ? h('span', { class: 'dot', title: '有正在运行的会话' }) : null,
    h('span', { class: 'label' }, label), count != null ? h('span', { class: 'count' }, count) : null);
    fill(sidebar,
      item('#/sessions', '全部会话', total, r.name === 'sessions' && !r.project),
      item('#/search', '全文搜索', null, r.name === 'search'),
      item('#/files', '配置与记忆', null, r.name === 'files'),
      item('#/mcp', 'MCP 管理', null, r.name === 'mcp'),
      item('#/skills', 'Skills 管理', null, r.name === 'skills'),
      item('#/storage', '存储与清理', null, r.name === 'storage'),
      item('#/trash', '回收站', null, r.name === 'trash'),
      h('div', { class: 'nav-section' }, '项目'),
      ov.projects.length ? ov.projects.map(p => h('div', {
        class: 'nav-row' + ((r.name === 'sessions' || r.name === 'session') && r.project === p.name ? ' active' : ''),
      },
        item('#/sessions/' + encodeURIComponent(p.name), basename(p.path),
          p.sessions, (r.name === 'sessions' || r.name === 'session') && r.project === p.name,
          { title: p.path, dot: p.running > 0 }),
        h('button', {
          type: 'button',
          class: 'nav-del',
          title: '删除项目：' + p.path,
          'aria-label': '删除项目 ' + basename(p.path),
          onclick: e => { e.preventDefault(); e.stopPropagation(); doDeleteProject(p); },
        }, '×'))) : h('div', { class: 'muted small', style: { padding: '4px 10px' } }, '暂无项目'),
    );
  }

  // ================================================================ session actions

  async function doRename(s, after) {
    const hint = isAgy()
      ? '将更新 annotations/<id>.pbtxt 中的 title 字段，与 Antigravity (agy) 兼容。'
      : '以 custom-title 记录追加到会话文件，与 CLI 的 /rename 相同，claude --resume 列表中可见。';
    const title = await promptModal('重命名会话', {
      value: s.custom_title || s.title, maxlength: 200,
      hint: hint + (s.running ? '\n⚠ 该会话正在运行，CLI 之后可能写回它自己的标题。' : ''),
    });
    if (title == null) return;
    try {
      await post('/api/session/rename', { project: s.project, id: s.id, title });
      toast('已重命名');
      after();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function doTag(items, after) {
    const current = items.length === 1 ? items[0].tag || '' : '';
    const tag = await promptModal(items.length > 1 ? `为 ${items.length} 个会话设置标签` : '设置标签', {
      value: current, placeholder: isAgy() ? '多个标签可用逗号分隔，留空清除' : '留空表示清除标签',
      suggestions: knownTags(), maxlength: 60,
      hint: isAgy()
        ? '标签写入 annotations/<id>.pbtxt 的 tags 字段，可用于在列表中按标签筛选。'
        : '标签以 tag 记录追加到会话文件，与 CLI 兼容。可用于在列表中按标签筛选。',
    });
    if (tag == null) return;
    try {
      const res = await post('/api/session/tag', { items: items.map(s => ({ project: s.project, id: s.id })), tag });
      const bad = res.results.filter(x => !x.ok);
      if (bad.length) toast('部分失败：\n' + bad.map(x => x.id + ': ' + x.error).join('\n'), 'error');
      else toast(tag.trim() ? '已设置标签 #' + tag.trim() : '已清除标签');
      after();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function doDelete(items, after) {
    const running = items.filter(s => s.running);
    const perm = h('input', { type: 'checkbox' });
    const relatedDesc = isAgy()
      ? 'conversations/*.db、brain/<id>、annotations、presence 等'
      : '子代理记录、工具输出、文件历史快照、session-env 等';
    const body = [
      h('div', null, `以下 ${items.length} 个会话将连同关联数据（${relatedDesc}）一起移到回收站，可随时恢复：`),
      h('ul', { class: 'items' }, items.slice(0, 60).map(s => h('li', null, s.title || s.id,
        h('span', { class: 'muted small' }, '  ' + fmtSize(s.size)))),
      items.length > 60 && h('li', { class: 'muted' }, `…以及另外 ${items.length - 60} 个`)),
      running.length > 0 && h('div', { class: 'info-box warn' }, `其中 ${running.length} 个会话正在运行，将被跳过。`),
      h('label', { class: 'check small' }, perm, '永久删除（不经过回收站，无法恢复）'),
    ];
    const ok = await confirmModal('删除会话', body, '删除', true);
    if (!ok) return;
    try {
      const res = await post('/api/sessions/delete', {
        items: items.map(s => ({ project: s.project, id: s.id })), permanent: perm.checked,
      });
      const good = res.results.filter(x => x.ok);
      const bad = res.results.filter(x => !x.ok);
      good.forEach(x => state.selected.delete(x.project + '/' + x.id));
      if (good.length) toast(`已${perm.checked ? '永久删除' : '移到回收站'} ${good.length} 个会话`);
      if (bad.length) toast('以下会话未删除：\n' + bad.map(x => x.id.slice(0, 8) + ': ' + x.error).join('\n'), 'error');
      await loadOverview();
      after();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function doDeleteProject(proj) {
    if (!proj) return;
    if (proj.running > 0) {
      await modal({
        title: '无法删除项目',
        body: [
          h('div', null, `项目「${basename(proj.path)}」当前有 ${proj.running} 个正在运行的会话，请先退出相关 ${sourceLabel()} 进程后再删除。`),
          h('div', { class: 'muted small mono', style: { marginTop: '6px', wordBreak: 'break-all' } }, proj.path),
        ],
        buttons: [{ label: '关闭', class: 'primary', value: null }],
      });
      return;
    }
    const perm = h('input', { type: 'checkbox' });
    const summary = isAgy()
      ? `将删除该项目在 AGY 中的全部 ${proj.sessions} 个会话及其子代理与关联数据（共 ${fmtSize(proj.size)}），移到回收站后可随时恢复。`
      : `将删除该项目在 .claude 中的全部记录（${proj.sessions} 个会话` +
        (proj.memory_files ? `、${proj.memory_files} 个项目记忆文件` : '') +
        `，共 ${fmtSize(proj.size)}），移到回收站后可随时恢复。`;
    const body = [
      h('div', { style: { fontWeight: '600', marginBottom: '4px' } }, basename(proj.path)),
      h('div', { class: 'muted small mono', style: { marginBottom: '10px', wordBreak: 'break-all' } }, proj.path),
      h('div', { style: { marginBottom: '8px' } }, summary),
      h('div', { class: 'info-box', style: { marginBottom: '10px' } }, '仅删除 CLI 会话/记忆数据，不会影响磁盘上的项目源代码目录。'),
      h('label', { class: 'check small' }, perm, '永久删除（不经过回收站，无法恢复）'),
    ];
    const ok = await confirmModal('删除项目', body, '删除项目', true);
    if (!ok) return;
    try {
      await post('/api/project/delete', { project: proj.name, permanent: perm.checked });
      const prefix = proj.name + '/';
      for (const k of [...state.selected]) if (k.startsWith(prefix)) state.selected.delete(k);
      toast(`已${perm.checked ? '永久删除' : '移到回收站'}项目「${basename(proj.path)}」`);
      await loadOverview();
      const r = parseRoute();
      if ((r.name === 'sessions' || r.name === 'session') && r.project === proj.name) {
        location.hash = '#/sessions';
      } else {
        router();
      }
    } catch (e) { toast(e.message, 'error'); }
  }

  function showResume(s) {
    const cli = cliName();
    const rows = (s.resume || []).map(c => h('div', { class: 'cmd-row' },
      h('span', { class: 'muted small', style: { width: '80px' } }, c.label),
      h('code', null, c.command),
      h('button', { class: 'btn small', onclick: () => copyText(c.command) }, '复制')));
    const plain = `${cli} --resume ${s.id}`;
    if (!rows.some(r => r.querySelector('code').textContent === plain)) {
      rows.push(h('div', { class: 'cmd-row' }, h('span', { class: 'muted small', style: { width: '80px' } }, '已在目录中'),
        h('code', null, plain), h('button', { class: 'btn small', onclick: () => copyText(plain) }, '复制')));
    }
    const runningInfo = s.running
      ? (s.running.pid ? ` (pid ${s.running.pid})` : (s.running.status ? ` (${s.running.status})` : ''))
      : '';
    return modal({ title: '在终端中恢复此会话', wide: true, body: [
      h('div', { class: 'muted small', style: { marginBottom: '6px' } },
        isAgy() ? '在终端中执行以下命令恢复 Antigravity (agy) 会话：' : 'Claude Code 按工作目录查找会话，请在会话原来的目录中执行：'),
      rows,
      s.running && h('div', { class: 'info-box warn', style: { marginTop: '10px' } },
        `该会话正在另一个 ${sourceLabel()} 进程中运行${runningInfo}。`),
    ], buttons: [{ label: '关闭', value: null }] });
  }

  async function showArtifact(s, name) {
    try {
      const data = await get('/api/artifact', { project: s.project, id: s.id, name });
      const dl = '/api/artifact' + qs({ source: state.source, project: s.project, id: s.id, name, download: '1' });
      const isMd = name.toLowerCase().endsWith('.md');
      await modal({
        title: 'Artifact · ' + name,
        wide: true,
        body: isMd ? h('div', { class: 'md', html: Markdown.render(data.content) }) : h('pre', { class: 'out' }, data.content),
        buttons: [
          { label: '复制内容', value: () => { copyText(data.content); return null; } },
          { label: '下载原文件', value: () => { window.open(dl, '_blank'); return null; } },
          { label: '关闭', class: 'primary', value: null },
        ],
      });
    } catch (e) { toast(e.message, 'error'); }
  }

  async function showRaw(ctx, uuid) {
    try {
      const rec = await get('/api/record', { project: ctx.project, id: ctx.id, agent: ctx.agent, uuid });
      const text = JSON.stringify(rec, null, 2);
      await modal({ title: '原始记录 ' + uuid, wide: true,
        body: h('pre', { class: 'out' }, text),
        buttons: [{ label: '复制 JSON', value: () => { copyText(text); return null; } },
          { label: '关闭', class: 'primary', value: null }] });
    } catch (e) { toast(e.message, 'error'); }
  }

  // ================================================================ view: session list

  async function viewSessions(r, seq) {
    loading();
    const data = await get('/api/sessions', { project: r.project });
    if (stale(seq)) return;
    state.sessions = data.sessions;
    const key = r.project || '';
    if (state.sessionsKey !== key) { state.selected.clear(); state.sessionsKey = key; }
    const existing = new Set(state.sessions.map(skey));
    for (const k of [...state.selected]) if (!existing.has(k)) state.selected.delete(k);
    if (r.params.filter === 'empty') Object.assign(state.filters, { empty: true, age: '' });
    if (r.params.age) Object.assign(state.filters, { age: r.params.age, empty: false });
    renderSessionsPage(r);
  }

  function filterSessions() {
    const f = state.filters;
    const t = f.text.trim().toLowerCase();
    const list = state.sessions.filter(s => {
      if (t) {
        const hay = [s.title, s.first_prompt, s.last_prompt, s.id, s.tag, s.cwd, s.git_branch].join('\n').toLowerCase();
        if (!hay.includes(t)) return false;
      }
      if (f.tag === '__none') { if (s.tag) return false; } else if (f.tag && s.tag !== f.tag) return false;
      if (f.age && ageDays(s.updated) < +f.age) return false;
      if (f.empty && s.prompts > 0) return false;
      return true;
    });
    const sorters = {
      updated: (a, b) => cmp(b.updated, a.updated),
      updated_asc: (a, b) => cmp(a.updated, b.updated),
      created: (a, b) => cmp(b.created, a.created),
      size: (a, b) => b.size - a.size,
      messages: (a, b) => b.messages - a.messages,
      title: (a, b) => (a.title || '').localeCompare(b.title || '', 'zh'),
    };
    return list.sort(sorters[f.sort] || sorters.updated);
  }

  function renderSessionsPage(r) {
    const proj = r.project ? projectInfo(r.project) : null;
    const all = state.sessions;
    const f = state.filters;
    const reload = () => router();
    const tableBox = h('div');
    const bulkBox = h('div');

    const select = (value, options, onchange, title) => {
      const el = h('select', { title, onchange: e => onchange(e.target.value) },
        options.map(([v, label]) => h('option', { value: v }, label)));
      el.value = value;
      return el;
    };
    const tags = knownTags();
    if (f.tag && f.tag !== '__none' && !tags.includes(f.tag)) f.tag = '';
    const filterInput = h('input', { type: 'search', class: 'filter', placeholder: '筛选标题 / 提问 / ID / 标签…',
      value: f.text, oninput: e => { f.text = e.target.value; renderList(); } });
    const emptyCb = h('input', { type: 'checkbox', checked: f.empty,
      onchange: e => { f.empty = e.target.checked; renderList(); } });

    const totalSize = all.reduce((a, s) => a + s.size, 0);
    fill(main,
      h('div', { class: 'page-head' },
        h('div', { class: 'grow' },
          h('h1', null, proj ? basename(proj.path) : '全部会话'),
          h('div', { class: 'sub' }, (proj ? proj.path + ' · ' : `${state.overview.projects.length} 个项目 · `) +
            `${all.length} 个会话 · ${fmtSize(totalSize)}`)),
        h('div', { class: 'actions' },
          proj && h('button', { class: 'btn danger', onclick: () => doDeleteProject(proj) }, '删除项目'),
          h('button', { class: 'btn', onclick: reload }, '刷新'))),
      h('div', { class: 'toolbar' },
        filterInput,
        select(f.tag, [['', '全部标签'], ['__none', '无标签'], ...tags.map(t => [t, '#' + t])],
          v => { f.tag = v; renderList(); }, '按标签筛选'),
        select(f.age, [['', '任意时间'], ['7', '7 天以上未更新'], ['30', '30 天以上未更新'], ['90', '90 天以上未更新']],
          v => { f.age = v; renderList(); }, '按最后更新时间筛选'),
        h('label', { class: 'check' }, emptyCb, '仅空会话'),
        select(f.sort, [['updated', '最近更新'], ['updated_asc', '最早更新'], ['created', '最近创建'],
          ['size', '文件大小'], ['messages', '消息数'], ['title', '标题']], v => { f.sort = v; renderList(); }, '排序')),
      bulkBox, tableBox);

    function renderList() {
      const list = filterSessions();
      const selectedItems = all.filter(s => state.selected.has(skey(s)));
      fill(bulkBox, selectedItems.length ? h('div', { class: 'bulkbar' },
        h('span', { class: 'grow' }, `已选择 ${selectedItems.length} 个会话（${fmtSize(selectedItems.reduce((a, s) => a + s.size, 0))}）`),
        h('button', { class: 'btn', onclick: () => doTag(selectedItems, reload) }, '设置标签'),
        h('button', { class: 'btn danger', onclick: () => doDelete(selectedItems, reload) }, '删除'),
        h('button', { class: 'btn ghost', onclick: () => { state.selected.clear(); renderList(); } }, '取消选择')) : null);

      if (!list.length) {
        fill(tableBox, h('div', { class: 'empty' }, all.length ? '没有符合筛选条件的会话' : '这里还没有会话'));
        return;
      }
      const allSel = list.every(s => state.selected.has(skey(s)));
      const head = h('tr', null,
        h('th', { class: 'cb' }, h('input', { type: 'checkbox', checked: allSel, title: '全选当前列表',
          onchange: e => { list.forEach(s => e.target.checked ? state.selected.add(skey(s)) : state.selected.delete(skey(s))); renderList(); } })),
        h('th', null, `会话（${list.length}）`),
        !r.project && h('th', { class: 'col-project' }, '项目'),
        h('th', { class: 'num', title: '用户提问数 / 消息总数' }, '提问/消息'),
        h('th', { class: 'num col-size' }, '大小'),
        h('th', null, '更新时间'),
        h('th', null, ''));
      const rows = list.map((s, idx) => {
        const k = skey(s);
        const sel = state.selected.has(k);
        const onCheck = e => {
          if (e.shiftKey && state.lastClicked != null) {
            const [a, b] = [Math.min(state.lastClicked, idx), Math.max(state.lastClicked, idx)];
            for (let i = a; i <= b; i++) e.target.checked ? state.selected.add(skey(list[i])) : state.selected.delete(skey(list[i]));
          } else {
            e.target.checked ? state.selected.add(k) : state.selected.delete(k);
          }
          state.lastClicked = idx;
          renderList();
        };
        const showPrompt = s.first_prompt && s.first_prompt.replace(/\s+/g, ' ').slice(0, 120) !== s.title;
        return h('tr', { class: sel ? 'selected' : '' },
          h('td', { class: 'cb' }, h('input', { type: 'checkbox', checked: sel, onclick: onCheck })),
          h('td', null,
            h('a', { class: 's-title', href: sessionHref(s) }, s.title || '(无内容)'),
            s.tag && h('span', { class: 'chip' }, '#' + s.tag),
            s.running && h('span', { class: 'chip run', title: s.running.pid ? ('pid ' + s.running.pid) : (s.running.status || '运行中') }, '运行中'),
            s.prompts === 0 && h('span', { class: 'chip gray' }, '空会话'),
            s.subagents > 0 && h('span', { class: 'chip gray', title: '子代理数' }, s.subagents + ' 子代理'),
            showPrompt && h('div', { class: 's-sub' }, s.first_prompt),
            h('div', { class: 's-id' }, s.id + (s.git_branch && s.git_branch !== 'HEAD' ? ' · ' + s.git_branch : ''))),
          !r.project && h('td', { class: 'col-project small', title: s.cwd || projectPath(s.project) },
            basename(projectPath(s.project))),
          h('td', { class: 'num' }, `${s.prompts} / ${s.messages}`),
          h('td', { class: 'num col-size' }, fmtSize(s.size)),
          h('td', { class: 'nowrap', title: `更新：${fmtTime(s.updated)}\n创建：${fmtTime(s.created)}` }, relTime(s.updated)),
          h('td', null, h('div', { class: 'row-actions' },
            h('button', { class: 'btn small', onclick: () => doRename(s, reload) }, '重命名'),
            h('button', { class: 'btn small', onclick: () => doTag([s], reload) }, '标签'),
            h('button', { class: 'btn small', onclick: () => showResume(s) }, '恢复'),
            h('button', { class: 'btn small danger', onclick: () => doDelete([s], reload) }, '删除'))));
      });
      fill(tableBox, h('table', { class: 'table' }, h('thead', null, head), h('tbody', null, rows)));
    }
    renderList();
  }

  // ================================================================ view: session detail

  async function viewSession(r, seq) {
    loading();
    const agent = r.params.agent || null;
    const data = await get('/api/session', { project: r.project, id: r.id, agent });
    if (stale(seq)) return;
    const s = data.session;
    const msgs = data.messages;
    const sub = agent ? s.subagent_list.find(a => a.id === agent) : null;
    const subByTool = {};
    s.subagent_list.forEach(a => { if (a.tool_use_id) subByTool[a.tool_use_id] = a; });
    const ctx = { project: s.project, id: s.id, agent, subByTool,
      subagents: s.subagent_list || [],
      agentHref: id => sessionHref(s, { agent: id }) };
    const reload = () => router();
    const afterDelete = () => { location.hash = '#/sessions/' + encodeURIComponent(s.project); };
    const exportHref = fmt => '/api/export' + qs({ source: state.source, project: s.project, id: s.id, agent, format: fmt });
    const relatedSize = s.related.reduce((a, x) => a + x.size, 0);
    const canDownloadJsonl = s.has_transcript !== false;

    const actions = agent ? [
      h('a', { class: 'btn', href: exportHref('md'), download: '' }, '导出 Markdown'),
      canDownloadJsonl && h('a', { class: 'btn', href: exportHref('jsonl'), download: '' }, '下载 JSONL'),
    ] : [
      h('button', { class: 'btn', onclick: () => doRename(s, reload) }, '重命名'),
      h('button', { class: 'btn', onclick: () => doTag([s], reload) }, '标签'),
      h('button', { class: 'btn primary', onclick: () => showResume(s) }, '恢复会话'),
      h('a', { class: 'btn', href: exportHref('md'), download: '' }, '导出 Markdown'),
      canDownloadJsonl && h('a', { class: 'btn', href: exportHref('jsonl'), download: '' }, '下载 JSONL'),
      h('button', { class: 'btn danger', onclick: () => doDelete([s], afterDelete) }, '删除'),
    ];
    const kv = (k, v) => v || v === 0 ? h('div', null, h('div', { class: 'k' }, k), h('div', { class: 'v' }, v)) : null;
    const hasTokens = (s.input_tokens || 0) + (s.cache_read_tokens || 0) + (s.output_tokens || 0) > 0;
    const tokenSummary = hasTokens
      ? `输入 ${fmtNum(s.input_tokens)} · 缓存 ${fmtNum(s.cache_read_tokens)} · 输出 ${fmtNum(s.output_tokens)}`
      : null;
    const meta = h('div', { class: 'meta-grid' },
      kv('会话 ID', h('span', { class: 'mono small' }, s.id)),
      kv('工作目录', s.cwd || projectPath(s.project)),
      kv('Git 分支', s.git_branch),
      kv('创建时间', fmtTime(s.created)),
      kv('最后更新', fmtTime(s.updated) + '（' + relTime(s.updated) + '）'),
      kv('提问 / 消息 / 工具调用', `${s.prompts} / ${s.messages} / ${s.tool_calls}`),
      kv('模型', (s.models || []).join(', ')),
      kv('Token 统计', tokenSummary),
      kv('费用 (cost-state)', s.cost != null ? '$' + s.cost.toFixed(2) : null),
      kv('会话文件 / 总占用(含关联数据)', `${fmtSize(s.size)} / ${fmtSize(relatedSize)}`),
      kv('压缩次数', s.compactions || null),
      kv('CLI 版本', s.version));

    const subPanel = !agent && s.subagent_list.length ? h('details', { class: 'panel' },
      h('summary', { style: { cursor: 'pointer' } }, h('b', null, `子代理对话（${s.subagent_list.length}）`)),
      h('div', { class: 'sub-list', style: { marginTop: '8px' } }, s.subagent_list.map(a =>
        h('a', { href: ctx.agentHref(a.id) }, (a.description || a.id) + '  ',
          h('span', { class: 'muted small' }, (a.agent_type || '') + ' · ' + fmtSize(a.size)))))) : null;

    const artPanel = !agent && s.artifacts && s.artifacts.length ? h('details', { class: 'panel' },
      h('summary', { style: { cursor: 'pointer' } }, h('b', null, `Artifacts（${s.artifacts.length}）`)),
      h('div', { class: 'sub-list', style: { marginTop: '8px' } }, s.artifacts.map(a =>
        h('div', { class: 'artifact-row' },
          h('button', { class: 'link grow', style: { textAlign: 'left', fontSize: '13px' }, onclick: () => showArtifact(s, a.name) }, a.name),
          h('span', { class: 'muted small nowrap' }, fmtSize(a.size)))))) : null;

    const conv = h('div', { class: 'conv' });
    const applyView = () => {
      conv.classList.toggle('hide-thinking', !state.view.thinking);
      conv.classList.toggle('hide-tools', !state.view.tools);
      conv.classList.toggle('hide-meta', !state.view.meta);
      localStorage.setItem('cm-view', JSON.stringify(state.view));
    };
    const viewCbs = {};
    const toggle = (key, label) => {
      viewCbs[key] = h('input', { type: 'checkbox', checked: state.view[key],
        onchange: e => { state.view[key] = e.target.checked; applyView(); } });
      return h('label', { class: 'check' }, viewCbs[key], label);
    };
    const expandAll = open => conv.querySelectorAll('details.tool, details.thinking').forEach(d => { d.open = open; });

    fill(main,
      h('div', { class: 'small', style: { marginBottom: '8px' } }, agent
        ? h('a', { href: sessionHref(s) }, '← 返回主会话：' + s.title)
        : h('a', { href: '#/sessions/' + encodeURIComponent(s.project) }, '← ' + basename(projectPath(s.project)) + ' 的会话列表')),
      h('div', { class: 'page-head' },
        h('div', { class: 'grow' },
          h('h1', null, agent ? '子代理：' + ((sub && sub.description) || agent) : (s.title || '(无内容)'),
            !agent && s.tag && h('span', { class: 'chip' }, '#' + s.tag),
            s.running && h('span', { class: 'chip run' }, s.running.pid ? ('运行中 · pid ' + s.running.pid) : '运行中')),
          s.custom_title && s.ai_title && !agent && h('div', { class: 'sub' }, 'AI 标题：' + s.ai_title)),
        h('div', { class: 'actions' }, actions)),
      agent ? null : meta,
      subPanel,
      artPanel,
      h('div', { class: 'view-opts' },
        toggle('thinking', '思考过程'), toggle('tools', '工具调用'), toggle('meta', '元信息/系统消息'),
        h('button', { class: 'link', onclick: () => expandAll(true) }, '展开全部'),
        h('button', { class: 'link', onclick: () => expandAll(false) }, '折叠全部'),
        h('span', null, `共 ${msgs.length} 条`)),
      conv);
    applyView();

    let rendered = 0;
    const moreBox = h('div', { class: 'more' });
    main.appendChild(moreBox);
    const renderUpTo = n => {
      const frag = document.createDocumentFragment();
      for (; rendered < Math.min(n, msgs.length); rendered++) {
        frag.appendChild(renderMessage(msgs[rendered], msgs[rendered - 1], ctx));
      }
      conv.appendChild(frag);
      fill(moreBox, ...(rendered < msgs.length ? [
        h('button', { class: 'btn', onclick: () => renderUpTo(rendered + CHUNK) }, `显示更多（剩余 ${msgs.length - rendered} 条）`),
        h('button', { class: 'btn', onclick: () => renderUpTo(msgs.length) }, '全部显示'),
      ] : msgs.length ? [h('span', { class: 'muted small' }, '— 已到末尾 —')] : [h('span', { class: 'muted' }, '此会话没有可显示的消息')]));
    };
    renderUpTo(CHUNK);

    const hl = r.params.hl;
    if (hl) {
      const idx = msgs.findIndex(m => (m.uuids || []).includes(hl) ||
        (m.blocks || []).some(b => b.t === 'tool' && b.result && b.result.uuid === hl));
      if (idx >= 0) {
        renderUpTo(Math.max(idx + 1, CHUNK));
        const el = conv.children[idx];
        el.classList.add('hl');
        const mark = r.params.q ? markFirst(el, r.params.q) : null;
        if (!mark) {
          el.querySelectorAll('details').forEach(d => { if (d.dataset.ruuid === hl) d.open = true; });
        }
        const target = mark || el;
        if (target.offsetParent === null) {  // hidden by a view toggle: show everything
          Object.keys(viewCbs).forEach(k => { state.view[k] = true; viewCbs[k].checked = true; });
          applyView();
        }
        requestAnimationFrame(() => target.scrollIntoView({ block: mark ? 'center' : 'start' }));
      }
    }
  }

  // Wrap the first occurrence of q inside root in <mark>, opening collapsed blocks around it.
  function markFirst(root, q) {
    const needle = q.toLowerCase();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (node.parentElement.closest('.msg-head, summary')) continue;
      const i = node.nodeValue.toLowerCase().indexOf(needle);
      if (i < 0) continue;
      const range = document.createRange();
      range.setStart(node, i);
      range.setEnd(node, i + needle.length);
      const mark = document.createElement('mark');
      range.surroundContents(mark);
      for (let p = mark.parentElement; p && p !== root; p = p.parentElement) {
        if (p.tagName === 'DETAILS') p.open = true;
      }
      return mark;
    }
    return null;
  }

  function renderMessage(m, prev, ctx) {
    if (m.kind === 'divider') return h('div', { class: 'divider' + (m.meta ? ' is-meta' : '') }, m.text);
    if (m.kind === 'note') return h('div', { class: 'note ' + (m.level || '') + (m.meta ? ' is-meta' : '') }, m.text);
    const isA = m.kind === 'assistant';
    const cls = ['msg', 'msg-' + m.kind];
    if (m.meta) cls.push('is-meta');
    if (m.sidechain) cls.push('is-side');
    if (m.error) cls.push('err');
    if (isA) {
      if (m.blocks.some(b => b.t === 'tool')) cls.push('x-tool');
      if (m.blocks.some(b => b.t === 'thinking')) cls.push('x-think');
      if (m.blocks.some(b => b.t !== 'tool' && b.t !== 'thinking')) cls.push('x-text');
      if (prev && prev.kind === 'assistant') cls.push('cont');
    }
    const who = { user: '用户', assistant: assistantName(), summary: '压缩摘要', system: '本地命令' }[m.kind] || m.kind;
    const head = h('div', { class: 'msg-head' },
      h('span', { class: 'who' }, who + (m.meta ? '（元信息）' : '') + (m.sidechain ? '（侧链）' : '')),
      isA && m.model && h('span', null, m.model),
      m.ts && h('span', { title: m.ts }, fmtTime(m.ts)),
      m.uuid && h('button', { class: 'link raw', onclick: () => showRaw(ctx, m.uuid) }, '原始记录'));
    const blocks = m.blocks.map(b => renderBlock(b, m, ctx));
    const body = m.kind === 'summary'
      ? h('div', { class: 'msg-body' }, h('details', { class: 'summary-box' },
        h('summary', null, '上下文压缩后生成的摘要（点击展开）'), h('div', { class: 'tbody' }, blocks)))
      : h('div', { class: 'msg-body' }, blocks);
    return h('div', { class: cls.join(' ') }, head, body);
  }

  function renderBlock(b, m, ctx) {
    switch (b.t) {
      case 'text':
        return m.kind === 'assistant' || m.kind === 'summary'
          ? h('div', { class: 'md', html: Markdown.render(b.text) })
          : h('div', { class: 'plain' }, b.text);
      case 'thinking':
        return h('details', { class: 'thinking' }, h('summary', null, '思考过程'), h('div', { class: 'tbody' }, b.text));
      case 'command': return h('div', { class: 'cmd' }, b.text);
      case 'output': return h('pre', { class: 'out' }, b.text);
      case 'note': return h('div', { class: 'note-inline' }, b.text);
      case 'image': return h('div', { class: 'placeholder' }, '[图片]');
      case 'tool': return renderTool(b, ctx);
      default: return h('div', { class: 'placeholder' }, '[' + b.t + ']');
    }
  }

  function renderTool(b, ctx) {
    const r = b.result;
    const stat = !r ? h('span', { class: 'tstat none', title: '没有对应的结果' }, '…')
      : r.error ? h('span', { class: 'tstat bad' }, '✗ 出错') : h('span', { class: 'tstat ok' }, '✓');
    const sub = ctx.subByTool[b.id] ||
      (r && r.text && (ctx.subagents || []).find(a => r.text.includes(a.id)));
    return h('details', { class: 'tool', 'data-ruuid': r && r.uuid },
      h('summary', null, h('span', { class: 'tname' }, b.name), h('span', { class: 'tsum' }, b.summary), stat),
      h('div', { class: 'tbody' },
        sub && h('div', { class: 'tlabel' }, h('a', { href: ctx.agentHref(sub.id) },
          '→ 查看子代理对话' + (sub.description ? '：' + sub.description : ''))),
        h('div', { class: 'tlabel' }, '输入', b.input_truncated && h('span', null, '（已截断）')),
        h('pre', { class: 'out' }, b.input),
        r && h('div', { class: 'tlabel' }, '输出', r.truncated && h('span', null, '（已截断）',
          h('button', { class: 'link', onclick: () => showRaw(ctx, r.uuid) }, '查看完整内容'))),
        r && h('pre', { class: 'out' + (r.error ? ' error' : '') }, r.text || '(空)')));
  }

  // ================================================================ view: search

  function highlight(text, q) {
    const out = [];
    const low = text.toLowerCase();
    const needle = q.toLowerCase();
    let i = 0;
    while (needle) {
      const j = low.indexOf(needle, i);
      if (j < 0) break;
      out.push(text.slice(i, j), h('mark', null, text.slice(j, j + needle.length)));
      i = j + needle.length;
    }
    out.push(text.slice(i));
    return out;
  }

  async function viewSearch(r, seq) {
    const q = r.params.q || '';
    const deep = r.params.deep === '1';
    const project = r.params.project || '';
    const input = h('input', { type: 'search', value: q, placeholder: '输入关键词…', style: { width: '340px' } });
    const deepCb = h('input', { type: 'checkbox', checked: deep });
    const projSel = h('select', null, h('option', { value: '' }, '全部项目'),
      state.overview.projects.map(p => h('option', { value: p.name }, basename(p.path))));
    projSel.value = project;
    const form = h('form', { class: 'toolbar', onsubmit: e => {
      e.preventDefault();
      location.hash = '#/search' + qs({ q: input.value.trim(), project: projSel.value, deep: deepCb.checked ? '1' : '' });
    } }, input, projSel, h('label', { class: 'check' }, deepCb, '同时搜索思考过程与工具输入/输出'),
    h('button', { class: 'btn primary', type: 'submit' }, '搜索'));
    const results = h('div');
    fill(main, h('div', { class: 'page-head' }, h('div', { class: 'grow' }, h('h1', null, '全文搜索'),
      h('div', { class: 'sub' }, '在所有会话的对话内容中搜索（不区分大小写）'))), form, results);
    if (!q) { input.focus(); return; }
    fill(results, h('div', { class: 'loading' }, '搜索中…'));
    const data = await get('/api/search', { q, project, deep: deep ? '1' : '' });
    if (stale(seq)) return;
    if (!data.results.length) { fill(results, h('div', { class: 'empty' }, '没有找到匹配的会话')); return; }
    const roles = { user: '用户', assistant: assistantName(), thinking: '思考', tool: '工具' };
    fill(results,
      h('div', { class: 'muted small', style: { marginBottom: '10px' } },
        `${data.results.length} 个会话匹配` + (data.truncated ? '（结果过多，只显示前 100 个）' : '')),
      data.results.map(res => h('div', { class: 'result' },
        h('div', null, h('a', { class: 's-title', href: sessionHref(res) }, highlight(res.title || res.id, q)),
          res.tag && h('span', { class: 'chip' }, '#' + res.tag)),
        h('div', { class: 'muted small' }, `${basename(projectPath(res.project))} · ${relTime(res.updated)} · ${res.count} 处匹配`),
        res.hits.map(hit => h('a', { class: 'hit', href: sessionHref(res, { hl: hit.uuid, q }) },
          h('span', { class: 'role' }, (roles[hit.role] || hit.role) + (hit.sidechain ? '·侧链' : '')),
          highlight(hit.snippet, q))),
        res.count > res.hits.length && h('div', { class: 'muted small', style: { marginTop: '4px' } },
          `…还有 ${res.count - res.hits.length} 处`))));
  }

  // ================================================================ view: files

  async function viewFiles(r, seq) {
    loading();
    const [data, settings] = await Promise.all([get('/api/files'), get('/api/settings')]);
    if (stale(seq)) return;
    let files = data.files;
    let settingsData = settings;
    const path = r.params.path || (files[0] && files[0].path);
    const settingsBox = h('div', { class: 'panel settings-card' });
    const list = h('div', { class: 'file-list' });
    const editor = h('div', { class: 'editor' });
    let reloadEditor = null;

    function renderFileList() {
      const groups = {};
      files.forEach(f => { (groups[f.group] = groups[f.group] || []).push(f); });
      fill(list, Object.entries(groups).map(([g, fs]) => [
        h('div', { class: 'group' }, g),
        fs.map(f => h('a', { class: 'nav-item' + (f.path === path ? ' active' : ''), href: '#/files' + qs({ path: f.path }), title: f.path },
          h('span', { class: 'label' }, f.name), h('span', { class: 'count' }, f.exists === false ? '未创建' : fmtSize(f.size)))),
      ]));
    }

    async function refreshFiles() {
      const latest = await get('/api/files');
      if (stale(seq)) return;
      files = latest.files;
      renderFileList();
    }

    function optBadge(opt) {
      if (!opt.supported) return h('span', { class: 'chip gray' }, '暂不支持');
      if (!opt.config_key) return null;
      const valText = typeof opt.current_value === 'boolean'
        ? (opt.current_value ? 'true' : 'false')
        : String(opt.current_value || '');
      const text = opt.explicit ? `${opt.config_key} = ${valText}` : `${opt.config_key}（默认 ${valText}）`;
      const cls = opt.danger && opt.enabled ? 'chip warn mono' : (opt.enabled ? 'chip mono' : 'chip gray mono');
      return h('span', { class: cls }, text);
    }

    function renderSettings() {
      const sp = settingsData.settings_path;
      const head = h('div', { class: 'settings-head' },
        h('h3', null, '常用配置开关'),
        h('a', { class: 'link mono', href: '#/files' + qs({ path: sp }), title: '在下方编辑器打开配置文件' },
          sp + (settingsData.exists ? '' : '（尚未创建）')));
      const errBox = settingsData.error
        ? h('div', { class: 'info-box warn', style: { marginBottom: '10px' } },
          `配置文件 ${sp} 解析失败（${settingsData.error}），请先在下方编辑器修复后再使用快捷开关。`)
        : null;
      const grid = h('div', { class: 'settings-grid' }, (settingsData.options || []).map(opt => {
        const disabled = !opt.supported || !!settingsData.error;
        const cb = h('input', { type: 'checkbox', checked: !!opt.enabled, disabled });
        cb.addEventListener('change', async () => {
          const next = cb.checked;
          if (path === sp && state.fileDirty) {
            const ok = await confirmModal('覆盖未保存修改',
              `当前编辑器中的 ${sp} 有未保存修改，切换开关会更新磁盘文件并重新加载，确定继续？`, '继续', true);
            if (!ok) { cb.checked = !next; return; }
          }
          cb.disabled = true;
          try {
            settingsData = await post('/api/settings', { key: opt.key, enabled: next });
            if (stale(seq)) return;
            toast((next ? '已开启 ' : '已关闭 ') + opt.label);
            renderSettings();
            await refreshFiles();
            if (path === sp && reloadEditor) await reloadEditor();
          } catch (e) {
            cb.checked = !next;
            cb.disabled = disabled;
            toast(e.message, 'error');
          }
        });
        const itemCls = 'setting-item' + (!opt.supported ? ' is-disabled' : '') + (opt.danger && opt.enabled ? ' is-danger' : '');
        const swCls = 'switch' + (opt.danger ? ' danger' : '');
        return h('div', { class: itemCls },
          h('div', { class: 'setting-meta' },
            h('div', { class: 'setting-title' }, h('span', { class: 'name' }, opt.label), optBadge(opt)),
            h('div', { class: 'setting-desc' }, opt.description)),
          h('label', { class: swCls, title: disabled ? (opt.supported ? '配置文件有误' : '当前数据源不支持') : opt.label },
            cb, h('span', { class: 'slider' })));
      }));
      fill(settingsBox, head, errBox, grid);
    }

    renderSettings();
    renderFileList();
    fill(main,
      h('div', { class: 'page-head' }, h('div', { class: 'grow' }, h('h1', null, '配置与记忆'),
        h('div', { class: 'sub' }, isAgy()
          ? '直接编辑 AGY 目录中的 GEMINI.md、settings.json、mcp_config.json、规则与 Skills 等文件'
          : '直接编辑 .claude 目录中的 CLAUDE.md、settings.json、项目记忆（memory）等文件'))),
      settingsBox,
      files.length ? h('div', { class: 'files' }, list, editor) : h('div', { class: 'empty' }, '没有可编辑的文件'));
    if (!path) return;

    async function loadEditor() {
      fill(editor, h('div', { class: 'loading' }, '加载中…'));
      const file = await get('/api/file', { path });
      if (stale(seq)) return;
      let original = file.content;
      let exists = file.exists !== false;
      const dirty = h('span', { class: 'dirty' });
      const mtimeEl = h('span', { class: 'muted small' }, file.mtime ? ('修改于 ' + fmtTime(file.mtime)) : '尚未创建，保存后自动生成');
      const ta = h('textarea', {
        spellcheck: 'false',
        placeholder: !exists ? '文件尚未创建，输入内容并按 Ctrl+S 保存即可自动创建…' : null,
      });
      ta.value = file.content;
      const setDirty = () => {
        state.fileDirty = ta.value !== original;
        dirty.textContent = state.fileDirty ? '● 未保存' : '';
      };
      const save = async () => {
        try {
          const wasNew = !exists;
          await post('/api/file/save', { path, content: ta.value });
          original = ta.value;
          exists = true;
          setDirty();
          toast(wasNew ? '已创建并保存' : '已保存');
          if (path === settingsData.settings_path) {
            settingsData = await get('/api/settings');
            if (!stale(seq)) renderSettings();
          }
          await refreshFiles();
          const latestFile = await get('/api/file', { path });
          if (!stale(seq) && latestFile.mtime) mtimeEl.textContent = '修改于 ' + fmtTime(latestFile.mtime);
        } catch (e) { toast(e.message, 'error'); }
      };
      ta.addEventListener('input', setDirty);
      ta.addEventListener('keydown', e => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); save(); }
        if (e.key === 'Tab' && !e.shiftKey) {
          e.preventDefault();
          ta.setRangeText('  ', ta.selectionStart, ta.selectionEnd, 'end');
          setDirty();
        }
      });
      const del = file.deletable && h('button', { class: 'btn danger', onclick: async () => {
        if (!await confirmModal('删除文件', `将 ${path} 移到回收站？`, '删除', true)) return;
        try {
          await post('/api/file/delete', { path });
          state.fileDirty = false;
          toast('已移到回收站');
          location.hash = '#/files';
        } catch (e) { toast(e.message, 'error'); }
      } }, '删除');
      fill(editor,
        h('div', { class: 'bar' }, h('span', { class: 'path' }, path), dirty,
          mtimeEl,
          del, h('button', { class: 'btn primary', onclick: save }, '保存 (Ctrl+S)')),
        path.endsWith('.json') && h('div', { class: 'muted small' }, '保存前会校验 JSON 格式。注意：此文件可能包含 API 密钥等敏感信息。'),
        ta);
      setDirty();
    }

    reloadEditor = loadEditor;
    await loadEditor();
  }

  // ================================================================ view: mcp

  function parseKvLines(text, sep) {
    const out = {};
    for (const raw of String(text || '').split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) continue;
      const idx = line.indexOf(sep);
      if (idx <= 0) throw new Error(`格式无效（应使用 ${sep} 分隔）：${line}`);
      const k = line.slice(0, idx).trim();
      const v = line.slice(idx + 1).trim();
      if (!k) throw new Error(`键名不能为空：${line}`);
      out[k] = v;
    }
    return out;
  }

  function formatKvLines(obj, sep) {
    return Object.entries(obj || {}).map(([k, v]) => `${k}${sep}${v}`).join('\n');
  }

  function openMcpModal(server, onSaved) {
    const isEdit = !!server;
    const cfg = (server && server.config) || { transport: 'stdio', command: '', args: [], env: {}, url: '', headers: {} };
    const nameInput = h('input', { type: 'text', value: (server && server.name) || '', placeholder: '例如 github、filesystem' });
    const transportSel = h('select', null,
      h('option', { value: 'stdio' }, 'Stdio（本地命令/进程）'),
      h('option', { value: 'http' }, 'Streamable HTTP（远程服务）'),
      h('option', { value: 'sse' }, 'SSE（仅 Claude Code）'),
      h('option', { value: 'ws' }, 'WebSocket（仅 Claude Code）'));
    transportSel.value = cfg.transport || 'stdio';

    const cmdInput = h('input', { type: 'text', value: cfg.command || '', placeholder: '例如 npx、uvx、node、python' });
    const argsInput = h('textarea', { rows: 3, spellcheck: 'false', placeholder: '每行一个参数，例如：\n-y\n@modelcontextprotocol/server-filesystem' });
    argsInput.value = (cfg.args || []).join('\n');
    const envInput = h('textarea', { rows: 3, spellcheck: 'false', placeholder: '每行一个环境变量，格式 KEY=VALUE' });
    envInput.value = formatKvLines(cfg.env, '=');

    const urlInput = h('input', { type: 'text', value: cfg.url || '', placeholder: 'https://mcp.example.com/mcp' });
    const headersInput = h('textarea', { rows: 3, spellcheck: 'false', placeholder: '每行一个请求头，格式 Key: Value' });
    headersInput.value = formatKvLines(cfg.headers, ': ');

    const stdioFields = h('div', { class: 'form-stack' },
      h('div', { class: 'field' }, h('label', null, '命令 (command)'), cmdInput),
      h('div', { class: 'field' }, h('label', null, '参数 (args，每行一项)'), argsInput),
      h('div', { class: 'field' }, h('label', null, '环境变量 (env，每行 KEY=VALUE)'), envInput));
    const remoteFields = h('div', { class: 'form-stack' },
      h('div', { class: 'field' }, h('label', null, '服务地址 (url)'), urlInput),
      h('div', { class: 'field' }, h('label', null, '请求头 (headers，每行 Key: Value)'), headersInput));

    const cbClaude = h('input', { type: 'checkbox', checked: isEdit ? server.targets.claude.enabled : true });
    const cbAgy = h('input', { type: 'checkbox', checked: isEdit ? server.targets.agy.enabled : true });
    const agyNote = h('span', { class: 'muted small' });

    const syncTransportUI = () => {
      const t = transportSel.value;
      const isStdio = t === 'stdio';
      stdioFields.style.display = isStdio ? '' : 'none';
      remoteFields.style.display = isStdio ? 'none' : '';
      const agyOk = t === 'stdio' || t === 'http';
      cbAgy.disabled = !agyOk;
      if (!agyOk) cbAgy.checked = false;
      agyNote.textContent = agyOk ? '' : '（AGY 仅支持 stdio 与 Streamable HTTP）';
    };
    transportSel.addEventListener('change', syncTransportUI);
    syncTransportUI();

    const errEl = h('div', { class: 'info-box warn', style: { display: 'none', marginTop: '8px', marginBottom: '0' } });
    const overlay = h('div', { class: 'overlay' });
    const close = () => {
      overlay.remove();
      document.removeEventListener('keydown', onKey, true);
    };
    const onKey = e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
    const saveBtn = h('button', { class: 'btn primary', onclick: async () => {
      errEl.style.display = 'none';
      try {
        const t = transportSel.value;
        const payload = {
          name: nameInput.value.trim(),
          original_name: isEdit ? server.name : null,
          transport: t,
          targets: { claude: cbClaude.checked, agy: cbAgy.checked },
        };
        if (t === 'stdio') {
          payload.command = cmdInput.value.trim();
          payload.args = argsInput.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
          payload.env = parseKvLines(envInput.value, '=');
        } else {
          payload.url = urlInput.value.trim();
          payload.headers = parseKvLines(headersInput.value, ':');
        }
        saveBtn.disabled = true;
        const latest = await post('/api/mcp/save', payload);
        close();
        toast(isEdit ? `已保存 MCP「${payload.name}」` : `已添加 MCP「${payload.name}」`);
        onSaved(latest);
      } catch (e) {
        saveBtn.disabled = false;
        errEl.textContent = e.message;
        errEl.style.display = '';
      }
    } }, '保存');

    overlay.appendChild(h('div', { class: 'modal wide', role: 'dialog' },
      h('h2', null, isEdit ? `编辑 MCP · ${server.name}` : '添加 MCP 服务器'),
      h('div', { class: 'mbody form-stack' },
        isEdit && server.conflict && h('div', { class: 'info-box warn', style: { marginBottom: '4px' } },
          '该服务器在 Claude Code 与 AGY 中的配置存在差异，保存后将按当前表单内容统一同步到已勾选的 CLI。'),
        h('div', { class: 'form-row' },
          h('div', { class: 'field grow' }, h('label', null, '服务器名称'), nameInput),
          h('div', { class: 'field', style: { width: '240px' } }, h('label', null, '传输协议'), transportSel)),
        stdioFields,
        remoteFields,
        h('div', { class: 'field' },
          h('label', null, '启用到 CLI'),
          h('div', { class: 'actions', style: { gap: '16px' } },
            h('label', { class: 'check' }, cbClaude, 'Claude Code'),
            h('label', { class: 'check' }, cbAgy, 'Antigravity (AGY)', agyNote))),
        errEl),
      h('div', { class: 'mfoot' },
        h('button', { class: 'btn', onclick: close }, '取消'),
        saveBtn)));
    overlay.addEventListener('mousedown', e => { if (e.target === overlay) close(); });
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(overlay);
    nameInput.focus();
  }

  async function deleteMcpFlow(server, onDeleted) {
    const cbs = [];
    const addTarget = (id, label, present) => {
      if (!present) return null;
      const cb = h('input', { type: 'checkbox', checked: true });
      cbs.push([id, cb]);
      return h('label', { class: 'check' }, cb, label);
    };
    const rows = [
      addTarget('claude', '从 Claude Code (~/.claude.json) 删除', server.targets.claude.present),
      addTarget('agy', '从 Antigravity (mcp_config.json) 删除', server.targets.agy.present),
      addTarget('registry', '从本地 MCP 仓库删除记录', server.in_registry),
    ].filter(Boolean);
    const ok = await confirmModal('删除 MCP 服务器', [
      h('div', { style: { marginBottom: '8px' } }, `确定删除「${server.name}」？`),
      h('div', { class: 'form-stack', style: { gap: '6px' } }, rows),
    ], '删除', true);
    if (!ok) return;
    const targets = cbs.filter(([, cb]) => cb.checked).map(([id]) => id);
    if (!targets.length) { toast('未选择任何删除目标', 'error'); return; }
    try {
      const latest = await post('/api/mcp/delete', { name: server.name, targets });
      toast(`已删除 MCP「${server.name}」`);
      onDeleted(latest);
    } catch (e) { toast(e.message, 'error'); }
  }

  async function promoteLocalMcpFlow(item, onDone) {
    const agyOk = item.config.transport === 'stdio' || item.config.transport === 'http';
    const cbClaude = h('input', { type: 'checkbox', checked: true });
    const cbAgy = h('input', { type: 'checkbox', checked: agyOk, disabled: !agyOk });
    const cbRemove = h('input', { type: 'checkbox', checked: false });
    const ok = await confirmModal('转为全局 MCP', [
      h('div', { style: { marginBottom: '8px' } }, `将项目级 MCP「${item.name}」同步到全局配置：`),
      h('div', { class: 'muted small mono', style: { marginBottom: '10px', wordBreak: 'break-all' } }, item.project_path),
      h('div', { class: 'form-stack', style: { gap: '6px' } },
        h('label', { class: 'check' }, cbClaude, '启用到 Claude Code 全局'),
        h('label', { class: 'check' }, cbAgy, '同时启用到 Antigravity (AGY)' + (agyOk ? '' : '（不支持此协议）')),
        h('label', { class: 'check' }, cbRemove, '转换后删除原项目级配置')),
    ], '确认转换');
    if (!ok) return;
    try {
      const latest = await post('/api/mcp/promote', {
        name: item.name,
        project_path: item.project_path,
        enable_claude: cbClaude.checked,
        enable_agy: cbAgy.checked,
        remove_local: cbRemove.checked,
      });
      toast(`已将「${item.name}」转为全局 MCP`);
      onDone(latest);
    } catch (e) { toast(e.message, 'error'); }
  }

  async function viewMcp(r, seq) {
    loading();
    let mcpData = await get('/api/mcp');
    if (stale(seq)) return;
    let filterText = '';

    const summaryBox = h('div');
    const errorBox = h('div');
    const globalBox = h('div');
    const localBox = h('div');
    const filterInput = h('input', {
      type: 'search', class: 'filter', placeholder: '筛选 MCP 名称 / 命令 / URL…',
      oninput: e => { filterText = e.target.value; renderTables(); },
    });

    const reload = async () => {
      try {
        mcpData = await get('/api/mcp');
        if (stale(seq)) return;
        renderAll();
        toast('已重新扫描 MCP 配置');
      } catch (e) { toast(e.message, 'error'); }
    };

    const setData = next => {
      mcpData = next;
      renderAll();
    };

    function renderSwitch(server, targetKey, label) {
      const info = server.targets[targetKey];
      if (!info.supported) {
        return h('span', { class: 'chip gray', title: 'AGY 仅支持 stdio 与 Streamable HTTP' }, '不支持');
      }
      const disabled = !info.available;
      const cb = h('input', { type: 'checkbox', checked: !!info.enabled, disabled });
      cb.addEventListener('change', async () => {
        const next = cb.checked;
        cb.disabled = true;
        try {
          const latest = await post('/api/mcp/toggle', { name: server.name, target: targetKey, enabled: next });
          if (stale(seq)) return;
          toast(`${label}：已${next ? '开启' : '关闭'} ${server.name}`);
          setData(latest);
        } catch (e) {
          cb.checked = !next;
          cb.disabled = disabled;
          toast(e.message, 'error');
        }
      });
      return h('label', { class: 'switch', title: `${label}：${info.enabled ? '已启用' : '未启用'}` },
        cb, h('span', { class: 'slider' }));
    }

    function renderAll() {
      const errs = Object.entries(mcpData.errors || {}).filter(([, msg]) => msg);
      fill(errorBox, errs.map(([k, msg]) =>
        h('div', { class: 'info-box warn' }, `读取 ${k} MCP 配置失败：${msg}`)));

      const all = mcpData.servers || [];
      const cOn = all.filter(s => s.targets.claude.enabled).length;
      const aOn = all.filter(s => s.targets.agy.enabled).length;
      const stat = (big, k) => h('div', null, h('div', { class: 'big' }, big), h('div', { class: 'k' }, k));
      fill(summaryBox, h('div', { class: 'panel' },
        h('div', { class: 'kv' },
          stat(all.length, '全局 MCP 总数'),
          stat(cOn, 'Claude Code 已启用'),
          stat(aOn, 'AGY 已启用'),
          (mcpData.local_servers || []).length > 0 && stat(mcpData.local_servers.length, 'Claude 项目级 MCP')),
        h('div', { class: 'mcp-paths muted small mono' },
          mcpData.paths.claude && h('div', null, 'Claude Code: ' + mcpData.paths.claude + (mcpData.exists.claude ? '' : '（尚未创建）')),
          mcpData.paths.agy && h('div', null, 'AGY:         ' + mcpData.paths.agy + (mcpData.exists.agy ? '' : '（尚未创建）')))));
      renderTables();
    }

    function renderTables() {
      const needle = filterText.trim().toLowerCase();
      const all = mcpData.servers || [];
      const list = needle
        ? all.filter(s => [s.name, s.summary, s.config.transport].join('\n').toLowerCase().includes(needle))
        : all;

      if (!list.length) {
        fill(globalBox, h('div', { class: 'empty' }, all.length ? '没有匹配的 MCP 服务器' : '暂未扫描到全局 MCP 服务器，可点击右上角「添加 MCP」创建'));
      } else {
        const rows = list.map(s => {
          const envCount = Object.keys(s.config.env || {}).length;
          const hdrCount = Object.keys(s.config.headers || {}).length;
          return h('tr', null,
            h('td', null,
              h('div', { class: 'mcp-name' },
                h('span', { class: 's-title' }, s.name),
                h('span', { class: 'chip gray mono' }, s.config.transport),
                s.conflict && h('span', { class: 'chip warn', title: 'Claude Code 与 AGY 中的配置不一致，点击编辑可统一同步' }, '配置不一致')),
              !s.targets.claude.enabled && !s.targets.agy.enabled && h('div', { class: 'muted small' }, '当前未在任何 CLI 启用')),
            h('td', null,
              h('div', { class: 'mcp-target mono small', title: s.summary }, s.summary || '(未设置)'),
              (envCount > 0 || hdrCount > 0) && h('div', { class: 'mcp-extras' },
                envCount > 0 && h('span', { class: 'chip gray' }, `${envCount} 个环境变量`),
                hdrCount > 0 && h('span', { class: 'chip gray' }, `${hdrCount} 个 Header`))),
            h('td', { class: 'mcp-col-sw' }, renderSwitch(s, 'claude', 'Claude Code')),
            h('td', { class: 'mcp-col-sw' }, renderSwitch(s, 'agy', 'AGY')),
            h('td', null, h('div', { class: 'actions', style: { justifyContent: 'flex-end', flexWrap: 'nowrap' } },
              h('button', { class: 'btn small', onclick: () => openMcpModal(s, setData) }, '编辑'),
              h('button', { class: 'btn small danger', onclick: () => deleteMcpFlow(s, setData) }, '删除'))));
        });
        fill(globalBox, h('table', { class: 'table' },
          h('thead', null, h('tr', null,
            h('th', null, `全局 MCP 服务器（${list.length}）`),
            h('th', null, '命令 / 地址'),
            h('th', { class: 'mcp-col-sw' }, 'Claude Code'),
            h('th', { class: 'mcp-col-sw' }, 'AGY'),
            h('th', null, ''))),
          h('tbody', null, rows)));
      }

      const locals = (mcpData.local_servers || []).filter(item => !needle ||
        [item.name, item.project_path, item.summary].join('\n').toLowerCase().includes(needle));
      if (!locals.length) {
        fill(localBox);
      } else {
        fill(localBox, h('div', { class: 'panel', style: { marginTop: '16px' } },
          h('h3', null, `Claude Code 项目级 MCP（${locals.length}）`),
          h('div', { class: 'muted small', style: { marginBottom: '10px' } },
            '扫描自 ~/.claude.json 中各项目作用域下的 mcpServers，可一键转为全局配置以跨 CLI 共享。'),
          h('table', { class: 'table' },
            h('thead', null, h('tr', null,
              h('th', null, '名称'), h('th', null, '所属项目'), h('th', null, '命令 / 地址'), h('th', null, ''))),
            h('tbody', null, locals.map(item => h('tr', null,
              h('td', null, h('span', { class: 's-title' }, item.name),
                h('span', { class: 'chip gray mono' }, item.config.transport)),
              h('td', { class: 'small mono', title: item.project_path }, item.project_path),
              h('td', { class: 'small mono mcp-target', title: item.summary }, item.summary || '(未设置)'),
              h('td', null, h('div', { class: 'actions', style: { justifyContent: 'flex-end', flexWrap: 'nowrap' } },
                h('button', { class: 'btn small', onclick: () => promoteLocalMcpFlow(item, setData) }, '转为全局'),
                h('button', { class: 'btn small danger', onclick: async () => {
                  const ok = await confirmModal('删除项目级 MCP',
                    `从项目「${item.project_path}」的 Claude Code 配置中删除「${item.name}」？`, '删除', true);
                  if (!ok) return;
                  try {
                    const latest = await post('/api/mcp/delete', {
                      name: item.name, scope: 'claude_local', project_path: item.project_path,
                    });
                    toast(`已删除项目级 MCP「${item.name}」`);
                    setData(latest);
                  } catch (e) { toast(e.message, 'error'); }
                } }, '删除')))))))));
      }
    }

    fill(main,
      h('div', { class: 'page-head' },
        h('div', { class: 'grow' },
          h('h1', null, 'MCP 管理'),
          h('div', { class: 'sub' }, '自动扫描 Claude Code 与 Antigravity (AGY) 已配置的 MCP 服务器，统一管理开关、同步与删除')),
        h('div', { class: 'actions' },
          h('button', { class: 'btn primary', onclick: () => openMcpModal(null, setData) }, '+ 添加 MCP'),
          h('button', { class: 'btn', onclick: reload }, '重新扫描'))),
      errorBox,
      summaryBox,
      h('div', { class: 'toolbar' }, filterInput),
      globalBox,
      localBox);
    renderAll();
  }

  // ================================================================ view: skills

  function buildSkillTemplate(name, desc) {
    const slug = (name || 'my-skill').trim();
    const d = (desc || '描述此 Skill 的功能及何时触发使用').trim();
    return `---\nname: ${slug}\ndescription: ${d}\n---\n\n# ${slug}\n\n在此编写具体的操作步骤、约定与验证方式。\n`;
  }

  async function openSkillModal(skill, onSaved) {
    const isEdit = !!skill;
    let detail = null;
    if (isEdit) {
      try {
        detail = await get('/api/skill', { name: skill.name });
      } catch (e) {
        toast(e.message, 'error');
        return;
      }
    }

    const nameInput = h('input', { type: 'text', value: isEdit ? detail.name : '', placeholder: '例如 code-review、release-check' });
    const descInput = !isEdit ? h('input', { type: 'text', placeholder: '简短描述该 Skill 的用途和触发条件（自动写入 frontmatter）' }) : null;
    const contentInput = h('textarea', {
      rows: 15, spellcheck: 'false', class: 'skill-editor',
      placeholder: '请输入包含 YAML frontmatter 的 SKILL.md 内容…',
    });
    contentInput.value = isEdit ? detail.content : buildSkillTemplate('', '');

    let manualContent = isEdit;
    if (!isEdit) {
      const syncTpl = () => { if (!manualContent) contentInput.value = buildSkillTemplate(nameInput.value, descInput.value); };
      nameInput.addEventListener('input', syncTpl);
      descInput.addEventListener('input', syncTpl);
      contentInput.addEventListener('input', () => { manualContent = true; });
    }

    const cbClaude = h('input', { type: 'checkbox', checked: isEdit ? detail.targets.claude.enabled : true });
    const cbAgy = h('input', { type: 'checkbox', checked: isEdit ? detail.targets.agy.enabled : true });
    const errEl = h('div', { class: 'info-box warn', style: { display: 'none', marginTop: '8px', marginBottom: '0' } });

    const overlay = h('div', { class: 'overlay' });
    const close = () => {
      overlay.remove();
      document.removeEventListener('keydown', onKey, true);
    };
    const onKey = e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
    const doSave = async () => {
      errEl.style.display = 'none';
      const payload = {
        name: nameInput.value.trim(),
        original_name: isEdit ? detail.name : null,
        content: contentInput.value,
        targets: { claude: cbClaude.checked, agy: cbAgy.checked },
      };
      saveBtn.disabled = true;
      try {
        const latest = await post('/api/skills/save', payload);
        close();
        toast(isEdit ? `已保存 Skill「${payload.name}」` : `已创建 Skill「${payload.name}」`);
        onSaved(latest);
      } catch (e) {
        saveBtn.disabled = false;
        errEl.textContent = e.message;
        errEl.style.display = '';
      }
    };
    const saveBtn = h('button', { class: 'btn primary', onclick: doSave }, '保存 (Ctrl+S)');
    contentInput.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); doSave(); }
      if (e.key === 'Tab' && !e.shiftKey) {
        e.preventDefault();
        contentInput.setRangeText('  ', contentInput.selectionStart, contentInput.selectionEnd, 'end');
      }
    });

    const extraList = isEdit && detail.extra_files && detail.extra_files.length
      ? h('details', { class: 'small muted' },
        h('summary', { style: { cursor: 'pointer' } }, `包含 ${detail.extra_files.length} 个附属文件（保存或同步时自动保留）`),
        h('div', { class: 'mono', style: { marginTop: '4px' } }, detail.extra_files.map(f => h('div', null, f))))
      : null;

    overlay.appendChild(h('div', { class: 'modal wide', role: 'dialog' },
      h('h2', null, isEdit ? `编辑 Skill · ${detail.name}` : '新建 Skill'),
      h('div', { class: 'mbody form-stack' },
        isEdit && detail.conflict && h('div', { class: 'info-box warn', style: { marginBottom: '4px' } },
          '该 Skill 在 Claude Code 与 AGY 中的内容存在差异，保存后将按当前内容统一同步到已勾选的 CLI。'),
        h('div', { class: 'field' }, h('label', null, 'Skill 名称（目录名，推荐小写字母与连字符）'), nameInput),
        descInput && h('div', { class: 'field' }, h('label', null, '简介 (description)'), descInput),
        h('div', { class: 'field' }, h('label', null, 'SKILL.md 内容'), contentInput),
        extraList,
        h('div', { class: 'field' },
          h('label', null, '启用到 CLI'),
          h('div', { class: 'actions', style: { gap: '16px' } },
            h('label', { class: 'check' }, cbClaude, 'Claude Code'),
            h('label', { class: 'check' }, cbAgy, 'Antigravity (AGY)'))),
        errEl),
      h('div', { class: 'mfoot' },
        h('button', { class: 'btn', onclick: close }, '取消'),
        saveBtn)));
    overlay.addEventListener('mousedown', e => { if (e.target === overlay) close(); });
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(overlay);
    (isEdit ? contentInput : nameInput).focus();
  }

  async function deleteSkillFlow(skill, onDeleted) {
    const cbs = [];
    const addTarget = (id, label, present) => {
      if (!present) return null;
      const cb = h('input', { type: 'checkbox', checked: true });
      cbs.push([id, cb]);
      return h('label', { class: 'check' }, cb, label);
    };
    const rows = [
      addTarget('claude', '从 Claude Code (~/.claude/skills) 删除', skill.targets.claude.present),
      addTarget('agy', '从 Antigravity (~/.gemini/config/skills) 删除', skill.targets.agy.in_config),
      addTarget('agents', '从共享目录 (~/.agents/skills) 删除', skill.targets.agy.in_agents),
      addTarget('registry', '从本地 Skill 仓库删除备份', skill.in_registry),
    ].filter(Boolean);
    const ok = await confirmModal('删除 Skill', [
      h('div', { style: { marginBottom: '8px' } }, `确定删除 Skill「${skill.name}」？`),
      skill.extra_files && skill.extra_files.length > 0 && h('div', { class: 'muted small', style: { marginBottom: '8px' } },
        `该 Skill 目录包含 ${skill.extra_files.length} 个附属文件，将一并移除（符号链接仅解除链接，不删除源文件）。`),
      h('div', { class: 'form-stack', style: { gap: '6px' } }, rows),
    ], '删除', true);
    if (!ok) return;
    const targets = cbs.filter(([, cb]) => cb.checked).map(([id]) => id);
    if (!targets.length) { toast('未选择任何删除目标', 'error'); return; }
    try {
      const latest = await post('/api/skills/delete', { name: skill.name, targets });
      toast(`已删除 Skill「${skill.name}」`);
      onDeleted(latest);
    } catch (e) { toast(e.message, 'error'); }
  }

  async function viewSkills(r, seq) {
    loading();
    let skillData = await get('/api/skills');
    if (stale(seq)) return;
    let filterText = '';

    const summaryBox = h('div');
    const tableBox = h('div');
    const filterInput = h('input', {
      type: 'search', class: 'filter', placeholder: '筛选 Skill 名称 / 简介…',
      oninput: e => { filterText = e.target.value; renderTable(); },
    });

    const setData = next => {
      skillData = next;
      renderAll();
    };

    const reload = async () => {
      try {
        skillData = await get('/api/skills');
        if (stale(seq)) return;
        renderAll();
        toast('已重新扫描 Skills 目录');
      } catch (e) { toast(e.message, 'error'); }
    };

    function renderSwitch(skill, targetKey, label) {
      const info = skill.targets[targetKey];
      const disabled = !info.available;
      const cb = h('input', { type: 'checkbox', checked: !!info.enabled, disabled });
      cb.addEventListener('change', async () => {
        const next = cb.checked;
        cb.disabled = true;
        try {
          const latest = await post('/api/skills/toggle', { name: skill.name, target: targetKey, enabled: next });
          if (stale(seq)) return;
          toast(`${label}：已${next ? '开启' : '关闭'} ${skill.name}`);
          setData(latest);
        } catch (e) {
          cb.checked = !next;
          cb.disabled = disabled;
          toast(e.message, 'error');
        }
      });
      const extraHint = targetKey === 'agy' && info.in_agents && !info.in_config ? '（来自 ~/.agents/skills）' : '';
      return h('label', { class: 'switch', title: `${label}：${info.enabled ? '已启用' : '未启用'}${extraHint}` },
        cb, h('span', { class: 'slider' }));
    }

    function renderAll() {
      const all = skillData.skills || [];
      const cOn = all.filter(s => s.targets.claude.enabled).length;
      const aOn = all.filter(s => s.targets.agy.enabled).length;
      const stat = (big, k) => h('div', null, h('div', { class: 'big' }, big), h('div', { class: 'k' }, k));
      fill(summaryBox, h('div', { class: 'panel' },
        h('div', { class: 'kv' },
          stat(all.length, '全局 Skill 总数'),
          stat(cOn, 'Claude Code 已启用'),
          stat(aOn, 'AGY 已启用')),
        h('div', { class: 'mcp-paths muted small mono' },
          skillData.paths.claude && h('div', null, 'Claude Code: ' + skillData.paths.claude + (skillData.exists.claude ? '' : '（尚未创建）')),
          skillData.paths.agy && h('div', null, 'AGY:         ' + skillData.paths.agy + (skillData.exists.agy ? '' : '（尚未创建）')),
          skillData.paths.agents && skillData.exists.agents && h('div', null, 'Shared:      ' + skillData.paths.agents))));
      renderTable();
    }

    function renderTable() {
      const needle = filterText.trim().toLowerCase();
      const all = skillData.skills || [];
      const list = needle
        ? all.filter(s => [s.name, s.title, s.description].join('\n').toLowerCase().includes(needle))
        : all;

      if (!list.length) {
        fill(tableBox, h('div', { class: 'empty' }, all.length ? '没有匹配的 Skill' : '暂未扫描到 Skill，可点击右上角「新建 Skill」创建'));
        return;
      }
      const rows = list.map(s => {
        const isLink = s.targets.claude.is_symlink || s.targets.agy.is_symlink;
        return h('tr', null,
          h('td', null,
            h('div', { class: 'mcp-name' },
              h('span', { class: 's-title mono' }, s.name),
              s.conflict && h('span', { class: 'chip warn', title: 'Claude Code 与 AGY 中的 Skill 内容不一致，点击编辑可统一同步' }, '内容不一致'),
              s.extra_files && s.extra_files.length > 0 && h('span', { class: 'chip gray', title: s.extra_files.join('\n') }, `${s.extra_files.length} 个附属文件`),
              isLink && h('span', { class: 'chip gray' }, '符号链接')),
            !s.targets.claude.enabled && !s.targets.agy.enabled && h('div', { class: 'muted small' }, '当前未在任何 CLI 启用')),
          h('td', null,
            h('div', { class: 'skill-desc', title: s.description || '' }, s.description || h('span', { class: 'muted' }, '（未填写 description）')),
            h('div', { class: 'muted small', style: { marginTop: '2px' } },
              fmtSize(s.size) + (s.mtime ? ' · 更新于 ' + relTime(s.mtime) : ''))),
          h('td', { class: 'mcp-col-sw' }, renderSwitch(s, 'claude', 'Claude Code')),
          h('td', { class: 'mcp-col-sw' }, renderSwitch(s, 'agy', 'AGY')),
          h('td', null, h('div', { class: 'actions', style: { justifyContent: 'flex-end', flexWrap: 'nowrap' } },
            h('button', { class: 'btn small', onclick: () => openSkillModal(s, setData) }, '编辑'),
            h('button', { class: 'btn small danger', onclick: () => deleteSkillFlow(s, setData) }, '删除'))));
      });
      fill(tableBox, h('table', { class: 'table' },
        h('thead', null, h('tr', null,
          h('th', null, `全局 Skills（${list.length}）`),
          h('th', null, '简介 / 大小'),
          h('th', { class: 'mcp-col-sw' }, 'Claude Code'),
          h('th', { class: 'mcp-col-sw' }, 'AGY'),
          h('th', null, ''))),
        h('tbody', null, rows)));
    }

    fill(main,
      h('div', { class: 'page-head' },
        h('div', { class: 'grow' },
          h('h1', null, 'Skills 管理'),
          h('div', { class: 'sub' }, '自动扫描 Claude Code 与 Antigravity (AGY) 的 Skills，统一管理开关、内容编辑与跨 CLI 同步')),
        h('div', { class: 'actions' },
          h('button', { class: 'btn primary', onclick: () => openSkillModal(null, setData) }, '+ 新建 Skill'),
          h('button', { class: 'btn', onclick: reload }, '重新扫描'))),
      summaryBox,
      h('div', { class: 'toolbar' }, filterInput),
      tableBox);
    renderAll();
  }

  // ================================================================ view: storage

  async function viewStorage(r, seq) {
    loading();
    const [rep, sess] = await Promise.all([get('/api/storage'), get('/api/sessions')]);
    if (stale(seq)) return;
    const sessions = sess.sessions;
    const empties = sessions.filter(s => s.prompts === 0);
    const old30 = sessions.filter(s => ageDays(s.updated) >= 30);
    const max = Math.max(1, ...rep.usage.map(u => u.size));
    const period = rep.cleanup_period_days;
    const stat = (big, k, link) => h('div', null, h('div', { class: 'big' }, link ? h('a', { href: link }, big) : big), h('div', { class: 'k' }, k));

    const cleanOrphans = async () => {
      const ok = await confirmModal('清理孤立数据', `将 ${rep.orphans.length} 项（${fmtSize(rep.orphan_size)}）已无对应会话的数据移到回收站？`, '清理');
      if (!ok) return;
      try {
        const res = await post('/api/orphans/clean', {});
        toast(`已清理 ${res.cleaned} 项`);
        router();
      } catch (e) { toast(e.message, 'error'); }
    };

    const infoBanner = isAgy()
      ? h('div', { class: 'info-box' },
        '提示：Antigravity CLI 支持使用 ', h('code', null, 'agy conversations compact'),
        ' 压缩空闲会话以释放磁盘空间（会保留 .db.bak 备份，可在下方孤立数据中清理），或使用 ',
        h('code', null, 'agy conversations clean'), ' 按时间/体积批量清理。')
      : h('div', { class: 'info-box' + (period == null || period < 60 ? ' warn' : '') },
        period == null
          ? ['Claude Code 默认会在启动时自动删除 30 天未活动的会话记录（settings.json 中的 cleanupPeriodDays 未设置）。如需长期保留，可在 ',
            h('a', { href: '#/files?path=settings.json' }, '配置与记忆'), ' 中添加 "cleanupPeriodDays": 3650。']
          : `settings.json 中 cleanupPeriodDays = ${period}：Claude Code 会自动删除 ${period} 天未活动的会话记录。`);

    fill(main,
      h('div', { class: 'page-head' }, h('div', { class: 'grow' }, h('h1', null, '存储与清理'),
        h('div', { class: 'sub' }, state.overview.root_dir || state.overview.claude_dir))),
      h('div', { class: 'panel' }, h('div', { class: 'kv' },
        stat(fmtSize(rep.total), `${sourceLabel()} 目录总大小`),
        stat(sessions.length, '会话总数', '#/sessions'),
        stat(empties.length, '空会话（无提问）', empties.length ? '#/sessions?filter=empty' : null),
        stat(old30.length, '30 天以上未更新', old30.length ? '#/sessions?age=30' : null),
        stat(fmtSize(rep.trash_size), `回收站（${rep.trash_count} 项）`, '#/trash'))),
      infoBanner,
      h('div', { class: 'panel' }, h('h3', null, '空间占用'),
        rep.usage.map(u => h('div', { class: 'bar-row' },
          h('span', { class: 'name', title: u.name }, u.name + (u.dir ? '/' : '')),
          h('div', { class: 'bar-track' }, h('div', { class: 'bar-fill', style: { width: (100 * u.size / max).toFixed(1) + '%' } })),
          h('span', { class: 'num small' }, fmtSize(u.size))))),
      h('div', { class: 'panel' },
        h('div', { class: 'actions', style: { justifyContent: 'space-between' } },
          h('h3', { style: { margin: 0 } }, `孤立数据（${rep.orphans.length} 项，${fmtSize(rep.orphan_size)}）`),
          rep.orphans.length ? h('button', { class: 'btn', onclick: cleanOrphans }, '全部移到回收站') : null),
        h('div', { class: 'muted small', style: { margin: '6px 0' } },
          isAgy()
            ? '会话已不存在、但仍残留的 annotations / presence / 空 brain 目录，以及 compact 生成的 .db.bak 备份。最近 1 小时内修改过的不会列出。'
            : '会话文件已不存在、但仍残留的 file-history / session-env / 子代理目录等。最近 1 小时内修改过的不会列出。'),
        rep.orphans.length ? h('table', { class: 'table', style: { marginTop: '8px' } },
          h('tbody', null, rep.orphans.map(o => h('tr', null,
            h('td', { class: 'mono small' }, o.rel), h('td', { class: 'small muted' }, o.reason),
            h('td', { class: 'num small' }, fmtSize(o.size)))))) : h('div', { class: 'muted' }, '没有孤立数据 👍')));
  }

  // ================================================================ view: trash

  async function viewTrash(r, seq) {
    loading();
    const data = await get('/api/trash');
    if (stale(seq)) return;
    const entries = data.entries;
    const kinds = { session: '会话', project: '项目', orphans: '孤立数据', file: '文件' };
    const restore = async e => {
      try {
        const res = await post('/api/trash/restore', { id: e.id });
        if (res.problems.length) toast('部分未恢复：\n' + res.problems.join('\n'), 'error');
        else toast('已恢复：' + e.label);
        await loadOverview();
        router();
      } catch (err) { toast(err.message, 'error'); }
    };
    const purge = async e => {
      const ok = await confirmModal(e ? '永久删除' : '清空回收站',
        e ? `永久删除「${e.label}」？此操作无法撤销。` : `永久删除回收站中的全部 ${entries.length} 项？此操作无法撤销。`, '永久删除', true);
      if (!ok) return;
      try {
        await post('/api/trash/purge', e ? { id: e.id } : { all: true });
        toast('已永久删除');
        router();
      } catch (err) { toast(err.message, 'error'); }
    };
    fill(main,
      h('div', { class: 'page-head' },
        h('div', { class: 'grow' }, h('h1', null, '回收站'), h('div', { class: 'sub' }, data.trash_dir)),
        entries.length ? h('div', { class: 'actions' }, h('button', { class: 'btn danger', onclick: () => purge(null) }, '清空回收站')) : null),
      entries.length ? h('table', { class: 'table' },
        h('thead', null, h('tr', null, h('th', null, '删除时间'), h('th', null, '类型'), h('th', null, '内容'),
          h('th', { class: 'num' }, '大小'), h('th', null, ''))),
        h('tbody', null, entries.map(e => h('tr', null,
          h('td', { class: 'nowrap small' }, (e.deleted_at || '').replace('T', ' ')),
          h('td', { class: 'nowrap' }, kinds[e.kind] || e.kind),
          h('td', null,
            h('div', { class: 's-title' }, e.label),
            e.info && (e.info.cwd || (e.info.path && e.info.path !== e.label)) && h('div', { class: 's-sub' }, e.info.cwd || e.info.path),
            e.kind === 'project' && e.info && h('div', { class: 's-sub' },
              `${e.info.sessions || 0} 个会话` + (e.info.memory_files ? ` · ${e.info.memory_files} 个记忆文件` : '')),
            e.foreign && h('span', { class: 'chip warn' }, '来自其他数据目录'),
            h('details', { class: 'small muted' }, h('summary', { style: { cursor: 'pointer' } }, `${e.items.length} 个文件/目录`),
              e.items.map(i => h('div', { class: 'mono' }, i.orig + '  (' + fmtSize(i.size) + ')')))),
          h('td', { class: 'num small' }, fmtSize(e.size)),
          h('td', null, h('div', { class: 'actions', style: { justifyContent: 'flex-end' } },
            h('button', { class: 'btn small', onclick: () => restore(e), disabled: e.foreign }, '恢复'),
            h('button', { class: 'btn small danger', onclick: () => purge(e) }, '永久删除')))))))
        : h('div', { class: 'empty' }, '回收站是空的'));
  }

  // ================================================================ boot

  let lastHash = location.hash;
  let skipHash = false;
  window.addEventListener('hashchange', () => {
    if (skipHash) { skipHash = false; return; }
    if (state.fileDirty) {
      if (!confirm('当前文件有未保存的修改，确定离开？')) {
        skipHash = true;
        location.hash = lastHash;
        return;
      }
      state.fileDirty = false;
    }
    lastHash = location.hash;
    router();
  });
  window.addEventListener('beforeunload', e => {
    if (state.fileDirty) { e.preventDefault(); e.returnValue = ''; }
  });
  $('#top-search').addEventListener('submit', e => {
    e.preventDefault();
    const q = $('#top-search-input').value.trim();
    if (q) location.hash = '#/search' + qs({ q });
  });
  $('#refresh-btn').addEventListener('click', async () => {
    try { await loadOverview(); router(); toast('已重新扫描'); } catch (e) { toast(e.message, 'error'); }
  });
  document.addEventListener('keydown', e => {
    if (e.key === '/' && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName) && !$('.overlay')) {
      e.preventDefault();
      $('#top-search-input').focus();
    }
  });

  (async function init() {
    try {
      await loadOverview();
    } catch (e) {
      fill(main, h('div', { class: 'empty' }, '无法加载：' + e.message));
      return;
    }
    if (!state.overview.exists) toast(`${sourceLabel()} 目录不存在：${state.overview.root_dir || state.overview.claude_dir}`, 'error');
    if (!location.hash || location.hash === '#') location.hash = '#/sessions';
    else router();
  })();
})();
