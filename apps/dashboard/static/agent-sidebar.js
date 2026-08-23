/**
 * AI 金融分析师右侧栏：可拖拽宽度 + SSE 对话 + markdown / 工具卡片。
 * 依赖 common.js 的 window.dash（esc / safeMarkdown）。
 */
(function () {
  'use strict';

  const MIN_W = 320;
  const MAX_W = 720;
  const DEFAULT_W = 420;
  const HISTORY_N = 20;
  const WIDTH_KEY = 'agent-sidebar-width';
  const LS_LAST = 'agent-chat:last-session';
  const LS_LIST = 'agent-chat:sessions';
  const LS_DRAFT_PREFIX = 'agent-chat:draft:';
  const DEFAULT_TITLE = '新会话';
  const TITLE_MAX = 20;
  const STATUS_TEXT = {
    idle: '就绪',
    thinking: '思考中',
    streaming: '生成中',
    error: '出错',
  };

  const state = {
    status: 'idle',
    sending: false,
    messages: [],
    abort: null,
    userAbort: false,
    lastUserText: '',
    modelCfg: null,
    providers: [],
    sessions: {},
    sessionList: [],
    activeId: null,
    sessionLoadToken: 0,
    sessionsCollapsed: true,
    bc: null,
  };

  function currentMessages() {
    const id = state.activeId;
    if (!id) {
      state.messages = [];
      return state.messages;
    }
    if (!state.sessions[id]) state.sessions[id] = [];
    state.messages = state.sessions[id];
    return state.messages;
  }

  function setActiveId(id) {
    state.activeId = id || null;
    currentMessages();
    saveLastSession(state.activeId);
  }

  function isConfigured(cfg) {
    return !!(cfg && cfg.configured === true);
  }

  function composerPlaceholder(configured) {
    if (!configured) return '请先配置大模型后再发送';
    if (state.sending) return '正在分析，请稍候…';
    return '输入问题，Enter 换行，Shift+Enter 发送';
  }

  function isNetworkErr(err, fromFetch) {
    if (!err) return !!fromFetch;
    const name = err.name || '';
    const msg = String(err.message || '');
    if (!msg) return !!fromFetch;
    if (name === 'NetworkError') return true;
    if (name === 'TypeError' && /fetch|network|Load failed/i.test(msg)) return true;
    return /Failed to fetch|NetworkError|network error|ERR_NETWORK|Load failed|ECONNRESET|ECONNREFUSED/i.test(msg);
  }

  function formatModelBar(cfg) {
    if (!isConfigured(cfg)) return '未配置大模型';
    const label = cfg.label || cfg.provider || '已配置';
    const model = cfg.model || '';
    return '当前：' + label + (model ? ' · ' + model : '');
  }

  function renderModelBar(cfg) {
    if (cfg) state.modelCfg = cfg;
    const bar = document.getElementById('agent-model-bar');
    if (bar) bar.textContent = formatModelBar(state.modelCfg);
    setComposerEnabled(true);
  }

  function setComposerEnabled(ok) {
    const configured = isConfigured(state.modelCfg);
    const sendBtn = document.getElementById('agent-send');
    const input = document.getElementById('agent-input');
    if (sendBtn) {
      if (state.sending) {
        sendBtn.disabled = false;
        sendBtn.textContent = '停止';
        sendBtn.classList.add('is-stop');
      } else {
        sendBtn.disabled = !(Boolean(ok) && configured);
        sendBtn.textContent = '发送';
        sendBtn.classList.remove('is-stop');
      }
    }
    if (input) {
      input.disabled = !configured;
      input.placeholder = composerPlaceholder(configured);
    }
  }

  function applyModelMeta(meta) {
    if (!meta || typeof meta !== 'object') return;
    if (!meta.model && !meta.provider) return;
    renderModelBar({
      ...(state.modelCfg || {}),
      configured: true,
      model: meta.model || (state.modelCfg && state.modelCfg.model) || '',
      label: meta.provider || (state.modelCfg && state.modelCfg.label) || '',
      source: 'config',
    });
  }

  function setModalMsg(kind, text) {
    const err = document.getElementById('agent-model-error');
    const ok = document.getElementById('agent-model-ok');
    if (err) {
      err.hidden = kind !== 'error';
      err.textContent = kind === 'error' ? (text || '') : '';
    }
    if (ok) {
      ok.hidden = kind !== 'ok';
      ok.textContent = kind === 'ok' ? (text || '已保存') : '';
    }
  }

  function getProvider(key) {
    return (state.providers || []).find((p) => p.key === key) || null;
  }

  function fillProviderSelect(providers, selected) {
    const sel = document.getElementById('agent-model-provider');
    const empty = document.getElementById('agent-model-empty');
    if (!sel) return;
    sel.innerHTML = '';
    const list = Array.isArray(providers) ? providers : [];
    if (empty) empty.hidden = list.length > 0;
    if (!list.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = '未读取到供应商预设';
      sel.appendChild(opt);
      sel.disabled = true;
      applyProviderUI('', '');
      return;
    }
    sel.disabled = false;
    const pick = selected && list.some((p) => p.key === selected) ? selected : list[0].key;
    list.forEach((p) => {
      const opt = document.createElement('option');
      opt.value = p.key || '';
      opt.textContent = p.label || p.key || '';
      if (p.key === pick) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  function fillModelSelect(models, selected) {
    const sel = document.getElementById('agent-model-select');
    if (!sel) return;
    sel.innerHTML = '';
    const list = Array.isArray(models) ? models : [];
    if (!list.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = '该供应商暂无预设模型';
      sel.appendChild(opt);
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    list.forEach((m) => {
      const name = typeof m === 'string' ? m : (m.model || m.name || '');
      const opt = document.createElement('option');
      opt.value = name;
      opt.textContent = name;
      if (selected && name === selected) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  function applyProviderUI(providerKey, selectedModel) {
    const p = getProvider(providerKey);
    const presetWrap = document.getElementById('agent-model-preset-wrap');
    const customWrap = document.getElementById('agent-model-custom-wrap');
    const isCustom = !p || p.key === 'custom';
    if (presetWrap) presetWrap.hidden = isCustom;
    if (customWrap) customWrap.hidden = !isCustom;
    if (!isCustom && p) fillModelSelect(p.models || [], selectedModel);
  }

  function renderModalCurrent(cfg) {
    const el = document.getElementById('agent-model-current');
    if (!el) return;
    if (!isConfigured(cfg)) {
      el.textContent = '当前：未配置大模型（对话前需先保存供应商、模型与 API key）';
      return;
    }
    const src = cfg.label || cfg.provider || '已配置';
    const model = cfg.model || '';
    el.textContent = '当前生效：' + src + (model ? ' · ' + model : '') + '；API key 已设置';
  }

  async function fetchJson(url, options) {
    const resp = await fetch(url, Object.assign({ credentials: 'same-origin' }, options || {}));
    let data = {};
    try { data = await resp.json(); } catch (e) { data = {}; }
    if (!resp.ok) {
      const err = new Error((data && data.error) || ('请求失败 HTTP ' + resp.status));
      err.status = resp.status;
      err.code = data && data.code;
      throw err;
    }
    return data;
  }

  function lsGet(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw == null ? fallback : raw;
    } catch (e) {
      return fallback;
    }
  }

  function lsSet(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* ignore quota */ }
  }

  function lsDel(key) {
    try { localStorage.removeItem(key); } catch (e) { /* ignore */ }
  }

  function saveLastSession(id) {
    if (id) lsSet(LS_LAST, id);
    else lsDel(LS_LAST);
  }

  function cacheSessionList() {
    try { lsSet(LS_LIST, JSON.stringify(state.sessionList || [])); } catch (e) { /* ignore */ }
  }

  function draftKey(sid) {
    return LS_DRAFT_PREFIX + sid;
  }

  function writeDraft(sid) {
    if (!sid) return;
    const msgs = state.sessions[sid] || state.messages || [];
    const last = msgs[msgs.length - 1];
    if (!last || last.role !== 'assistant') return;
    lsSet(draftKey(sid), JSON.stringify({
      content: last.content || '',
      incomplete: true,
      ts: Date.now(),
    }));
  }

  function clearDraft(sid) {
    if (sid) lsDel(draftKey(sid));
  }

  function applyDraft(sid, messages) {
    const raw = lsGet(draftKey(sid), '');
    if (!raw) return messages;
    let draft;
    try { draft = JSON.parse(raw); } catch (e) { return messages; }
    if (!draft || draft.done || !draft.incomplete) return messages;
    const text = draft.content || '';
    if (!text) return messages;
    const last = messages[messages.length - 1];
    if (last && last.role === 'assistant') {
      if (text.length > (last.content || '').length) last.content = text;
      last.incomplete = true;
    } else {
      messages.push({ role: 'assistant', content: text, incomplete: true, ts: draft.ts || Date.now() });
    }
    return messages;
  }

  function formatSessionTime(ms) {
    const n = Number(ms);
    if (!n) return '';
    const d = new Date(n);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const pad = (x) => (x < 10 ? '0' + x : '' + x);
    if (d.toDateString() === now.toDateString()) {
      return pad(d.getHours()) + ':' + pad(d.getMinutes());
    }
    return (d.getMonth() + 1) + '/' + d.getDate();
  }

  function autoTitleFrom(text) {
    const s = String(text || '').replace(/\s+/g, ' ').trim();
    return s ? s.slice(0, TITLE_MAX) : DEFAULT_TITLE;
  }

  function upsertSessionListItem(sess) {
    if (!sess || !sess.id) return;
    const next = (state.sessionList || []).filter((s) => s.id !== sess.id);
    next.unshift(sess);
    next.sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
    state.sessionList = next;
    cacheSessionList();
  }

  function broadcast(type, payload) {
    try {
      if (state.bc) state.bc.postMessage(Object.assign({ type: type }, payload || {}));
    } catch (e) { /* ignore */ }
  }

  function renderSessionList() {
    const box = document.getElementById('agent-session-list');
    const toggle = document.getElementById('agent-session-toggle');
    if (!box) return;
    if (state.sessionsCollapsed) box.classList.add('collapsed');
    else box.classList.remove('collapsed');
    if (toggle) toggle.setAttribute('aria-expanded', state.sessionsCollapsed ? 'false' : 'true');
    const list = state.sessionList || [];
    if (!list.length) {
      box.innerHTML = '<div class="agent-session-empty">暂无会话。点击「新建会话」或直接提问。</div>';
      return;
    }
    box.innerHTML = list.map((s) => {
      const active = s.id === state.activeId ? ' active' : '';
      const count = Number(s.message_count || 0);
      const time = formatSessionTime(s.updated_at);
      return (
        '<div class="agent-session-item' + active + '" data-session-id="' + esc(s.id) + '">' +
        '<div class="agent-session-item-main">' +
        '<div class="agent-session-item-title">' + esc(s.title || DEFAULT_TITLE) + '</div>' +
        '<div class="agent-session-item-meta">' + (count ? count + ' 条' : '空') + (time ? ' · ' + esc(time) : '') + '</div>' +
        '</div>' +
        '<button type="button" class="agent-session-item-del" data-session-del="' + esc(s.id) + '" title="删除" aria-label="删除">×</button>' +
        '</div>'
      );
    }).join('');
    box.querySelectorAll('[data-session-id]').forEach((el) => {
      el.addEventListener('click', (e) => {
        if (e.target && e.target.getAttribute && e.target.getAttribute('data-session-del')) return;
        const id = el.getAttribute('data-session-id');
        if (id) openSession(id);
      });
    });
    box.querySelectorAll('[data-session-del]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = btn.getAttribute('data-session-del');
        if (id) deleteSession(id);
      });
    });
  }

  async function loadSessions() {
    try {
      const data = await fetchJson('/api/agent/sessions');
      state.sessionList = Array.isArray(data) ? data : [];
      cacheSessionList();
      renderSessionList();
      return state.sessionList;
    } catch (err) {
      const cached = lsGet(LS_LIST, '');
      if (cached) {
        try {
          const parsed = JSON.parse(cached);
          if (Array.isArray(parsed)) state.sessionList = parsed;
        } catch (e) { /* ignore */ }
      }
      renderSessionList();
      return state.sessionList;
    }
  }

  async function openSession(id) {
    if (!id || id === state.activeId) return;
    if (state.sending && state.abort) abortInFlight('session');
    const token = ++state.sessionLoadToken;
    setActiveId(id);
    renderSessionList();
    try {
      const data = await fetchJson('/api/agent/sessions/' + encodeURIComponent(id));
      if (token !== state.sessionLoadToken) return;
      const msgs = Array.isArray(data.messages) ? data.messages : [];
      applyDraft(id, msgs);
      state.sessions[id] = msgs;
      if (data.session) upsertSessionListItem(data.session);
      currentMessages();
      renderSessionList();
      renderChat();
      broadcast('session_switched', { id: id });
    } catch (err) {
      if (token !== state.sessionLoadToken) return;
      console.error(err);
      state.sessions[id] = state.sessions[id] || [];
      currentMessages();
      renderChat();
    }
  }

  async function createSession() {
    const data = await fetchJson('/api/agent/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const id = data && data.id;
    if (!id) throw new Error('新建会话失败');
    state.sessions[id] = [];
    upsertSessionListItem(data);
    setActiveId(id);
    clearDraft(id);
    renderSessionList();
    renderChat();
    broadcast('session_created', { id: id });
    const input = document.getElementById('agent-input');
    if (input && !input.disabled) input.focus();
    return data;
  }

  async function deleteSession(id) {
    if (!id) return;
    if (!window.confirm('删除该会话？此操作不可恢复。')) return;
    try {
      await fetchJson('/api/agent/sessions/' + encodeURIComponent(id), { method: 'DELETE' });
    } catch (err) {
      console.error(err);
      return;
    }
    delete state.sessions[id];
    clearDraft(id);
    state.sessionList = (state.sessionList || []).filter((s) => s.id !== id);
    cacheSessionList();
    broadcast('session_deleted', { id: id });
    if (state.activeId === id) {
      const next = state.sessionList[0];
      if (next) await openSession(next.id);
      else {
        setActiveId(null);
        state.messages = [];
        renderChat();
      }
    }
    renderSessionList();
  }

  async function ensureActiveSession() {
    if (state.activeId) return state.activeId;
    const created = await createSession();
    return created.id;
  }

  async function maybeAutoTitle(userText) {
    const sid = state.activeId;
    if (!sid) return;
    const item = (state.sessionList || []).find((s) => s.id === sid);
    if (item && item.title && item.title !== DEFAULT_TITLE) return;
    const title = autoTitleFrom(userText);
    if (!title || title === DEFAULT_TITLE) return;
    try {
      const data = await fetchJson('/api/agent/sessions/' + encodeURIComponent(sid), {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: title }),
      });
      if (data && data.session) upsertSessionListItem(data.session);
      renderSessionList();
    } catch (e) { /* ignore */ }
  }

  async function restoreOnLoad() {
    const lastId = lsGet(LS_LAST, '') || '';
    const token = ++state.sessionLoadToken;
    let list = [];
    let detail = null;
    try {
      const tasks = [fetchJson('/api/agent/sessions')];
      if (lastId) {
        tasks.push(fetchJson('/api/agent/sessions/' + encodeURIComponent(lastId)).catch(() => null));
      } else {
        tasks.push(Promise.resolve(null));
      }
      const pair = await Promise.all(tasks);
      if (token !== state.sessionLoadToken) return;
      list = Array.isArray(pair[0]) ? pair[0] : [];
      detail = pair[1];
    } catch (err) {
      const cached = lsGet(LS_LIST, '');
      try { list = cached ? JSON.parse(cached) : []; } catch (e) { list = []; }
      if (!Array.isArray(list)) list = [];
    }
    state.sessionList = list;
    cacheSessionList();
    const ids = new Set(list.map((s) => s.id));
    let pick = lastId && ids.has(lastId) ? lastId : (list[0] && list[0].id) || null;
    if (pick && detail && detail.session && detail.session.id === pick) {
      const msgs = Array.isArray(detail.messages) ? detail.messages : [];
      applyDraft(pick, msgs);
      state.sessions[pick] = msgs;
      setActiveId(pick);
    } else if (pick) {
      setActiveId(pick);
      try {
        const data = await fetchJson('/api/agent/sessions/' + encodeURIComponent(pick));
        if (token !== state.sessionLoadToken) return;
        const msgs = Array.isArray(data.messages) ? data.messages : [];
        applyDraft(pick, msgs);
        state.sessions[pick] = msgs;
        currentMessages();
      } catch (e) {
        state.sessions[pick] = state.sessions[pick] || [];
        currentMessages();
      }
    } else {
      setActiveId(null);
      state.messages = [];
    }
    renderSessionList();
    renderChat();
  }

  function bindSessionUi() {
    const neu = document.getElementById('agent-session-new');
    const toggle = document.getElementById('agent-session-toggle');
    if (neu) {
      neu.addEventListener('click', () => {
        createSession().catch((err) => console.error(err));
      });
    }
    if (toggle) {
      toggle.addEventListener('click', () => {
        state.sessionsCollapsed = !state.sessionsCollapsed;
        renderSessionList();
      });
    }
    try {
      state.bc = new BroadcastChannel('agent-sessions');
      state.bc.addEventListener('message', (ev) => {
        const msg = ev && ev.data;
        if (!msg || !msg.type) return;
        loadSessions();
      });
    } catch (e) {
      state.bc = null;
    }
    window.addEventListener('storage', (e) => {
      if (!e || (e.key !== LS_LAST && e.key !== LS_LIST)) return;
      loadSessions();
    });
  }

  async function loadProviders() {
    const data = await fetchJson('/api/agent/providers');
    state.providers = Array.isArray(data.providers) ? data.providers : [];
    return state.providers;
  }

  async function loadConfig() {
    const cfg = await fetchJson('/api/agent/config');
    renderModelBar(cfg);
    return cfg;
  }

  async function ensureConfigured(openIfMissing) {
    try {
      const cfg = await loadConfig();
      const ok = isConfigured(cfg);
      setComposerEnabled(true);
      if (!ok && openIfMissing !== false) await openModelModal();
      return ok;
    } catch (err) {
      err.configCheckFailed = true;
      setComposerEnabled(isConfigured(state.modelCfg));
      throw err;
    }
  }

  async function openModelModal() {
    const modal = document.getElementById('agent-model-modal');
    const keyInput = document.getElementById('agent-model-key');
    if (keyInput) keyInput.value = '';
    setModalMsg('', '');
    try {
      const [providers, cfg] = await Promise.all([loadProviders(), loadConfig()]);
      const providerKey = (cfg && cfg.provider) || (providers[0] && providers[0].key) || '';
      fillProviderSelect(providers, providerKey);
      applyProviderUI(providerKey, cfg && cfg.model);
      if (providerKey === 'custom') {
        const modelInput = document.getElementById('agent-model-custom-model');
        const baseInput = document.getElementById('agent-model-base-url');
        if (modelInput) modelInput.value = (cfg && cfg.model) || '';
        if (baseInput) baseInput.value = (cfg && cfg.base_url) || '';
      }
      renderModalCurrent(cfg);
    } catch (err) {
      fillProviderSelect([], '');
      renderModalCurrent(state.modelCfg);
      setModalMsg('error', (err && err.message) || '读取配置失败');
    }
    if (modal) modal.hidden = false;
  }

  function closeModelModal() {
    const modal = document.getElementById('agent-model-modal');
    const keyInput = document.getElementById('agent-model-key');
    if (modal) modal.hidden = true;
    if (keyInput) keyInput.value = '';
    setModalMsg('', '');
  }

  async function saveModelConfig() {
    const providerSel = document.getElementById('agent-model-provider');
    const modelSel = document.getElementById('agent-model-select');
    const customModel = document.getElementById('agent-model-custom-model');
    const baseInput = document.getElementById('agent-model-base-url');
    const keyInput = document.getElementById('agent-model-key');
    const saveBtn = document.getElementById('agent-model-save');
    const provider = providerSel ? String(providerSel.value || '').trim() : '';
    if (!provider) {
      setModalMsg('error', '请选择供应商');
      return;
    }
    const isCustom = provider === 'custom';
    const model = isCustom
      ? (customModel ? String(customModel.value || '').trim() : '')
      : (modelSel ? String(modelSel.value || '').trim() : '');
    const apiKey = keyInput ? String(keyInput.value || '').trim() : '';
    if (!model) {
      setModalMsg('error', isCustom ? '请填写模型名' : '请选择模型');
      return;
    }
    if (!apiKey) {
      setModalMsg('error', '请填写 API key（必填，独立存储）');
      return;
    }
    const payload = { provider: provider, model: model, api_key: apiKey };
    if (isCustom) {
      payload.base_url = baseInput ? String(baseInput.value || '').trim() : '';
      if (!payload.base_url) {
        setModalMsg('error', '自定义供应商必须填写 API Base URL');
        return;
      }
    }
    if (saveBtn) saveBtn.disabled = true;
    setModalMsg('', '');
    try {
      const cfg = await fetchJson('/api/agent/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (keyInput) keyInput.value = '';
      renderModelBar(cfg);
      renderModalCurrent(cfg);
      setComposerEnabled(isConfigured(cfg));
      closeModelModal();
    } catch (err) {
      setModalMsg('error', (err && err.message) || '保存失败');
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  }

  function bindModelConfig() {
    const openers = [
      document.getElementById('agent-model-cfg-btn'),
      document.getElementById('agent-model-cfg-fab'),
      document.getElementById('agent-model-bar'),
    ];
    openers.forEach((btn) => {
      if (btn) btn.addEventListener('click', () => openModelModal());
    });
    const bar = document.getElementById('agent-model-bar');
    if (bar) {
      bar.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          openModelModal();
        }
      });
    }
    const providerSel = document.getElementById('agent-model-provider');
    if (providerSel) {
      providerSel.addEventListener('change', () => {
        applyProviderUI(providerSel.value, '');
      });
    }
    const closeBtn = document.getElementById('agent-model-modal-close');
    const cancelBtn = document.getElementById('agent-model-cancel');
    const saveBtn = document.getElementById('agent-model-save');
    const modal = document.getElementById('agent-model-modal');
    if (closeBtn) closeBtn.addEventListener('click', closeModelModal);
    if (cancelBtn) cancelBtn.addEventListener('click', closeModelModal);
    if (saveBtn) saveBtn.addEventListener('click', () => saveModelConfig());
    if (modal) {
      modal.addEventListener('click', (e) => {
        if (e.target === modal) closeModelModal();
      });
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && modal && !modal.hidden) closeModelModal();
    });
  }

  function esc(s) {
    if (window.dash && typeof window.dash.esc === 'function') return window.dash.esc(s);
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    })[c]);
  }

  function renderMarkdownTables(html) {
    const lines = html.split('\n');
    const out = [];
    const isPipe = (line) => /^\|.*\|\s*$/.test(line.trim());
    const isSep = (line) => {
      const cells = line.replace(/^\|/, '').replace(/\|\s*$/, '').split('|');
      return cells.length > 0 && cells.every((cell) => /^\s*:?-{3,}:?\s*$/.test(cell));
    };
    const splitRow = (line) =>
      line.replace(/^\|/, '').replace(/\|\s*$/, '').split('|').map((cell) => cell.trim());
    for (let i = 0; i < lines.length; i++) {
      if (!isPipe(lines[i])) {
        out.push(lines[i]);
        continue;
      }
      const block = [];
      while (i < lines.length && isPipe(lines[i])) {
        block.push(lines[i].trim());
        i++;
      }
      i--;
      let headRow = null;
      let bodyStart = 0;
      if (block.length >= 2 && isSep(block[1])) {
        headRow = block[0];
        bodyStart = 2;
      }
      let table = '<div class="md-table-wrap"><table>';
      if (headRow) {
        table += '<thead><tr>' + splitRow(headRow).map((c) => `<th>${c}</th>`).join('') + '</tr></thead>';
      }
      table += '<tbody>';
      for (let j = bodyStart; j < block.length; j++) {
        if (isSep(block[j])) continue;
        table += '<tr>' + splitRow(block[j]).map((c) => `<td>${c}</td>`).join('') + '</tr>';
      }
      table += '</tbody></table></div>';
      out.push(table);
    }
    return out.join('\n');
  }

  function looksLikeRawPipeTable(html) {
    const s = String(html || '');
    if (s.indexOf('<table') >= 0) return false;
    return /\|[-:]{3,}\|/.test(s) || /(^|\n)\s*\|.+\|\s*(\n|$)/.test(s);
  }

  function renderMd(md) {
    if (md == null) return '';
    if (typeof window.renderMarkdown === 'function') {
      try {
        const html = window.renderMarkdown(md);
        return looksLikeRawPipeTable(html) ? renderMarkdownTables(html) : html;
      } catch (e) { /* fall through */ }
    }
    const src = (typeof window.normalizeChatMarkdown === 'function')
      ? window.normalizeChatMarkdown(md)
      : String(md);
    const base = (window.dash && typeof window.dash.safeMarkdown === 'function')
      ? window.dash.safeMarkdown(src)
      : esc(src).replace(/\n/g, '<br>');
    return renderMarkdownTables(base);
  }

  function clampWidth(w) {
    const n = Number(w);
    if (!Number.isFinite(n)) return DEFAULT_W;
    return Math.min(MAX_W, Math.max(MIN_W, Math.round(n)));
  }

  function applyWidth(w) {
    const width = clampWidth(w);
    document.documentElement.style.setProperty('--agent-sidebar-w', width + 'px');
    const el = document.getElementById('agent-sidebar');
    if (el) el.style.width = width + 'px';
    try { localStorage.setItem(WIDTH_KEY, String(width)); } catch (e) { /* ignore */ }
    return width;
  }

  const COLLAPSED_KEY = 'agent-sidebar-collapsed';

  function setCollapsed(collapsed) {
    document.body.classList.toggle('agent-collapsed', !!collapsed);
    const btn = document.getElementById('agent-sidebar-collapse-btn');
    const fab = document.getElementById('agent-sidebar-open-fab');
    if (btn) {
      btn.textContent = collapsed ? '«' : '»';
      btn.title = collapsed ? '展开' : '收起';
    }
    if (fab) fab.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    try {
      localStorage.setItem(COLLAPSED_KEY, collapsed ? '1' : '0');
    } catch (e) { /* ignore */ }
  }

  function bindCollapse() {
    const collapseBtn = document.getElementById('agent-sidebar-collapse-btn');
    if (collapseBtn) {
      collapseBtn.addEventListener('click', () => setCollapsed(true));
    }
    const fab = document.getElementById('agent-sidebar-open-fab');
    if (fab) {
      fab.addEventListener('click', () => setCollapsed(false));
    }
    // 恢复上次收起状态
    let collapsed = false;
    try { collapsed = localStorage.getItem(COLLAPSED_KEY) === '1'; } catch (e) {}
    if (collapsed) setCollapsed(true);
  }

  function initResize(sidebar) {    const handle = sidebar.querySelector('.agent-resize-handle');
    if (!handle) return;
    let dragging = false;
    handle.addEventListener('mousedown', (e) => {
      e.preventDefault();
      dragging = true;
      sidebar.classList.add('resizing');
      document.body.style.cursor = 'ew-resize';
      document.body.style.userSelect = 'none';
    });
    window.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      applyWidth(window.innerWidth - e.clientX);
    });
    window.addEventListener('mouseup', () => {
      if (!dragging) return;
      dragging = false;
      sidebar.classList.remove('resizing');
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
    });
  }

  function abortInFlight(reason) {
    if (reason === 'user' || reason === 'session') state.userAbort = true;
    if (state.abort) {
      try { state.abort.abort(); } catch (e) { /* ignore */ }
    }
  }

  function setStatus(kind, text) {
    state.status = kind;
    const dot = document.getElementById('agent-status-dot');
    const label = document.getElementById('agent-status-text');
    if (dot) {
      dot.className = 'agent-status-dot ' + kind;
    }
    if (label) label.textContent = text || STATUS_TEXT[kind] || kind;
  }

  function historyForRequest() {
    return state.messages
      .filter((m) => {
        if (m.role === 'user' || m.role === 'tool') return true;
        if (m.role === 'assistant') {
          return Boolean((m.content || '').trim() || (m.tool_calls && m.tool_calls.length));
        }
        return false;
      })
      .slice(-HISTORY_N)
      .map((m) => {
        const item = {
          role: m.role,
          content: m.content || m.result_summary || '',
        };
        if (m.role === 'tool') {
          const tid = m.tool_call_id || m.id;
          if (tid) item.tool_call_id = tid;
          if (m.name) item.name = m.name;
        }
        if (m.role === 'assistant' && m.tool_calls && m.tool_calls.length) {
          item.tool_calls = m.tool_calls;
        }
        return item;
      });
  }

  function scrollChat() {
    const box = document.getElementById('agent-chat');
    if (box) box.scrollTop = box.scrollHeight;
  }

  function renderChat() {
    const box = document.getElementById('agent-chat');
    if (!box) return;
    currentMessages();
    if (!state.activeId && !(state.sessionList || []).length) {
      box.innerHTML = '<div class="agent-empty">还没有会话。点击「新建会话」或直接提问开始。</div>';
      return;
    }
    if (!state.messages.length) {
      box.innerHTML = '<div class="agent-empty">问一句自然语言即可查本机金融数据，例如「最近一期 CPI」或「300308 前瞻 PE」。一切以数据为准，查不到会明说。</div>';
      return;
    }
    const parts = [];
    for (const m of state.messages) {
      if (m.role === 'assistant' && !(m.content || '').trim() && m.tool_calls && m.tool_calls.length) {
        continue;
      }
      if (m.role === 'tool') {
        const st = m.status || 'done';
        const args = esc(JSON.stringify(m.args || {}, null, 2));
        const summary = esc(m.result_summary || m.content || '');
        parts.push(
          `<details class="agent-tool-card" data-status="${esc(st)}" ${st === 'start' ? 'open' : ''}>` +
          `<summary><span class="agent-tool-name">${esc(m.name || 'tool')}</span>` +
          `<span class="agent-tool-badge">${esc(st)}</span></summary>` +
          `<div class="agent-tool-body"><div>参数</div><pre>${args}</pre>` +
          (summary ? `<div style="margin-top:8px">结果摘要</div><pre>${summary}</pre>` : '') +
          `</div></details>`
        );
        continue;
      }
      const who = m.role === 'user' ? '你' : (m.role === 'error' ? '错误' : '分析师');
      const cls = m.role === 'user' ? 'user' : (m.role === 'error' ? 'error assistant' : 'assistant');
      const body = m.role === 'assistant' || m.role === 'error' ? renderMd(m.content || '') : esc(m.content || '').replace(/\n/g, '<br>');
      let extra = '';
      if (m.role === 'error' && m.retryable && state.lastUserText) {
        extra = '<div class="agent-retry"><button type="button" class="btn btn-sm" data-agent-retry="1">重试上一问</button></div>';
      }
      parts.push(
        `<div class="agent-msg ${cls}"><div class="agent-msg-meta">${who}</div>` +
        `<div class="agent-msg-body">${body}</div>${extra}</div>`
      );
    }
    const incomplete = state.messages.some((m) => m.incomplete);
    const hint = incomplete
      ? '<div class="agent-draft-hint">上次回答可能未完整，可重试</div>'
      : '';
    box.innerHTML = hint + parts.join('');
    const retry = box.querySelector('[data-agent-retry]');
    if (retry) retry.addEventListener('click', () => sendMessage(state.lastUserText));
    scrollChat();
  }

  function upsertAssistantDelta(text) {
    const last = state.messages[state.messages.length - 1];
    if (last && last.role === 'assistant' && last.streaming) {
      last.content = (last.content || '') + text;
    } else {
      state.messages.push({ role: 'assistant', content: text, streaming: true, ts: Date.now() });
    }
  }

  function ensureAssistantToolCalls(ev) {
    const id = ev.id || ev.name;
    const tc = {
      id: id,
      type: 'function',
      function: {
        name: ev.name || '',
        arguments: JSON.stringify(ev.args || {}),
      },
    };
    let i = state.messages.length - 1;
    while (i >= 0 && state.messages[i].role === 'tool') i -= 1;
    const prev = i >= 0 ? state.messages[i] : null;
    if (prev && prev.role === 'assistant' && prev.tool_calls) {
      if (!prev.tool_calls.some((c) => c.id === id)) prev.tool_calls.push(tc);
      return;
    }
    state.messages.push({
      role: 'assistant',
      content: '',
      tool_calls: [tc],
      ts: Date.now(),
    });
  }

  function upsertTool(ev) {
    const id = ev.id || ev.name;
    let card = state.messages.find((m) => m.role === 'tool' && (m.id === id || m.tool_call_id === id || (m.name === ev.name && m.status === 'start')));
    if (!card) {
      ensureAssistantToolCalls(ev);
      card = {
        role: 'tool',
        id: id,
        tool_call_id: id,
        name: ev.name,
        args: ev.args || {},
        status: ev.status || 'start',
        result_summary: '',
        content: '',
        ts: Date.now(),
      };
      state.messages.push(card);
    }
    card.status = ev.status || card.status;
    card.tool_call_id = card.tool_call_id || id;
    if (ev.args) card.args = ev.args;
    if (ev.result_summary) {
      card.result_summary = ev.result_summary;
      card.content = ev.result_summary;
    }
  }

  function parseSseBuffer(buffer, onEvent) {
    let buf = String(buffer || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    let sep;
    while ((sep = buf.indexOf('\n\n')) >= 0) {
      const raw = buf.slice(0, sep);
      buf = buf.slice(sep + 2);
      let event = 'message';
      const dataLines = [];
      raw.split('\n').forEach((line) => {
        if (line.startsWith('event:')) event = line.slice(6).trim();
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
      });
      if (!dataLines.length) continue;
      let payload = {};
      try { payload = JSON.parse(dataLines.join('\n')); } catch (e) { payload = { raw: dataLines.join('\n') }; }
      onEvent(event, payload);
    }
    return buf;
  }

  async function sendMessage(text) {
    const input = document.getElementById('agent-input');
    const msg = String(text || '').trim();
    if (!msg || state.sending) return;
    state.sending = true;
    state.userAbort = false;
    setComposerEnabled(true);
    let reader = null;
    const ctrl = new AbortController();
    state.abort = ctrl;
    let ready = false;
    try {
      ready = await ensureConfigured(true);
    } catch (err) {
      console.error(err);
      state.messages.push({
        role: 'error',
        content: isNetworkErr(err, true)
          ? '网络连接中断，请重试；已收到的回答保留在会话中'
          : ((err && err.message) ? err.message : '网络错误'),
        retryable: true,
        ts: Date.now(),
      });
      setStatus('error', '出错');
      renderChat();
      return;
    } finally {
      if (!ready) {
        state.sending = false;
        if (state.abort === ctrl) state.abort = null;
        setComposerEnabled(true);
      }
    }
    if (!ready) return;
    try {
      await ensureActiveSession();
    } catch (err) {
      console.error(err);
      state.messages.push({
        role: 'error',
        content: '无法创建会话，请重试',
        retryable: true,
        ts: Date.now(),
      });
      setStatus('error', '出错');
      renderChat();
      state.sending = false;
      if (state.abort === ctrl) state.abort = null;
      setComposerEnabled(true);
      return;
    }
    state.lastUserText = msg;
    if (input) input.value = '';
    setComposerEnabled(true);
    currentMessages();
    state.messages.push({ role: 'user', content: msg, ts: Date.now() });
    renderChat();
    setStatus('thinking', '思考中');

    const history = historyForRequest().slice(0, -1);
    const sessionId = state.activeId;
    let gotDelta = false;
    let gotError = false;
    const emptyReplyMsg = '模型未返回内容，请重试';
    function pushEmptyReply() {
      if (gotError) return;
      gotError = true;
      state.messages.push({
        role: 'error',
        content: emptyReplyMsg,
        retryable: true,
        ts: Date.now(),
      });
      setStatus('error', '出错');
    }
    try {
      const resp = await fetch('/api/agent/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ message: msg, history, session_id: sessionId }),
        signal: ctrl.signal,
      });
      const ct = resp.headers.get('content-type') || '';
      if (!resp.ok && !ct.includes('text/event-stream')) {
        let errText = '请求失败 HTTP ' + resp.status;
        let code = '';
        try {
          const j = await resp.json();
          if (j && j.error) errText = j.error;
          if (j && j.code) code = j.code;
        } catch (e) { /* ignore */ }
        if (resp.status === 428 || code === 'llm_not_configured') {
          await ensureConfigured(true);
        }
        state.messages.push({ role: 'error', content: errText, retryable: true, ts: Date.now() });
        setStatus('error', '出错');
        return;
      }
      if (!resp.body) {
        state.messages.push({ role: 'error', content: '响应为空', retryable: true, ts: Date.now() });
        setStatus('error', '出错');
        return;
      }
      reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      let streamClosed = false;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        buf = parseSseBuffer(buf, (event, data) => {
          if (event === 'status') {
            const st = data.state || 'thinking';
            setStatus(st, data.text || STATUS_TEXT[st]);
            if (data.model) applyModelMeta(data.model);
          } else if (event === 'delta') {
            if (String(data.text || '').trim()) gotDelta = true;
            setStatus('streaming', '生成中');
            upsertAssistantDelta(data.text || '');
            writeDraft(sessionId);
            renderChat();
          } else if (event === 'tool') {
            upsertTool(data);
            renderChat();
          } else if (event === 'error') {
            gotError = true;
            const last = state.messages[state.messages.length - 1];
            if (last && last.role === 'assistant' && last.streaming && !last.content) {
              state.messages.pop();
            }
            if (data.code === 'llm_not_configured') {
              ensureConfigured(true);
            }
            let errContent = data.message || '分析失败';
            if (data.code === 'server_error' && data.detail) {
              errContent = errContent + '（' + data.detail + '）';
            }
            state.messages.push({
              role: 'error',
              content: errContent,
              retryable: true,
              ts: Date.now(),
            });
            setStatus('error', '出错');
            renderChat();
          } else if (event === 'done') {
            const last = state.messages[state.messages.length - 1];
            if (last && last.role === 'assistant') last.streaming = false;
            if (data.model) applyModelMeta(data.model);
            clearDraft(sessionId);
            const disconnected = data.code === 'client_disconnected' || data.ok === false;
            if (disconnected) {
              if (state.userAbort) {
                setStatus('idle', '已取消');
              } else if (!gotError) {
                gotError = true;
                state.messages.push({
                  role: 'error',
                  content: data.note || '连接已中断，可重试；已收到的回答保留在会话中',
                  retryable: true,
                  ts: Date.now(),
                });
                setStatus('error', '已中断');
              }
            } else if (!gotDelta && !gotError) {
              pushEmptyReply();
            } else if (!gotError) {
              setStatus('idle', '就绪');
              maybeAutoTitle(msg);
              loadSessions();
            }
            renderChat();
            streamClosed = true;
          }
        });
        if (streamClosed) {
          try { await reader.cancel(); } catch (e) { /* ignore */ }
          break;
        }
      }
      if (!gotDelta && !gotError) {
        pushEmptyReply();
      } else if (gotDelta) {
        const last = state.messages[state.messages.length - 1];
        if (last && last.role === 'assistant') last.streaming = false;
        if (state.status !== 'error') setStatus('idle', '就绪');
      }
    } catch (err) {
      console.error(err);
      if (err && err.name === 'AbortError') {
        const last = state.messages[state.messages.length - 1];
        if (last && last.role === 'assistant') {
          last.streaming = false;
          last.incomplete = true;
        }
        if (state.userAbort) {
          setStatus('idle', '已取消');
        } else {
          state.messages.push({
            role: 'error',
            content: '连接已中断，可重试；已收到的回答保留在会话中',
            retryable: true,
            ts: Date.now(),
          });
          setStatus('error', '已中断');
        }
      } else {
        state.messages.push({
          role: 'error',
          content: isNetworkErr(err, true)
            ? '网络连接中断，请重试；已收到的回答保留在会话中'
            : ((err && err.message) ? err.message : '请求失败'),
          retryable: true,
          ts: Date.now(),
        });
        setStatus('error', '出错');
      }
    } finally {
      if (reader && typeof reader.cancel === 'function') {
        try { reader.cancel().catch(function () {}); } catch (e) { /* ignore */ }
      }
      try { ctrl.abort(); } catch (e) { /* ignore */ }
      state.sending = false;
      state.abort = null;
      setComposerEnabled(true);
      if (input && !input.disabled) input.focus();
      renderChat();
    }
  }

  function bindComposer() {
    const input = document.getElementById('agent-input');
    const sendBtn = document.getElementById('agent-send');
    if (sendBtn) {
      sendBtn.addEventListener('click', () => {
        if (state.sending) {
          abortInFlight('user');
          return;
        }
        sendMessage(input && input.value);
      });
    }
    if (input) {
      input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && e.shiftKey) {
          e.preventDefault();
          sendMessage(input.value);
        }
      });
    }
  }

  function init() {
    const sidebar = document.getElementById('agent-sidebar');
    if (!sidebar) return;
    let saved = DEFAULT_W;
    try { saved = clampWidth(localStorage.getItem(WIDTH_KEY) || DEFAULT_W); } catch (e) { saved = DEFAULT_W; }
    applyWidth(saved);
    initResize(sidebar);
    bindComposer();
    bindModelConfig();
    bindSessionUi();
    setStatus('idle', '就绪');
    renderSessionList();
    renderChat();
    bindCollapse();
    restoreOnLoad();
    window.addEventListener('pagehide', (ev) => {
      // 保留监听（生命周期钉扎）；真卸载由浏览器回收 fetch，此处绝不 abort
      void (ev && ev.persisted);
    });
    document.addEventListener('visibilitychange', () => {
      // 切标签 / 进后台不得 abort——这是「中途已取消」的主因
      if (document.visibilityState === 'hidden' && state.sending) {
        const label = document.getElementById('agent-status-text');
        if (label && state.status !== 'error' && state.status !== 'idle') {
          label.textContent = state.status === 'streaming' ? '后台生成中' : '后台分析中';
        }
      }
    });
    ensureConfigured(true).catch(() => setComposerEnabled(isConfigured(state.modelCfg)));
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  // 对外最小桥接：供 ask-agent.js 使用（不改动既有发送/多会话/SSE 逻辑）
  window.AgentComposer = {
    hasActiveSession: () => !!state.activeId,
    ensureSession: () => ensureActiveSession(),
    inject: (text) => {
      const input = document.getElementById('agent-input');
      if (!input) return false;
      input.value = String(text || '');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      if (!input.disabled) {
        input.focus();
        const n = input.value.length;
        try { input.setSelectionRange(n, n); } catch (e) {}
      }
      return true;
    },
    send: (text) => sendMessage(text),
    // 收起/展开（供 ask-agent.js「问问分析师」自动展开等）
    setCollapsed: (collapsed) => setCollapsed(collapsed),
    expand: () => setCollapsed(false),
    isCollapsed: () => document.body.classList.contains('agent-collapsed'),
  };
})();
