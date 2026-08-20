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
    lastUserText: '',
    modelCfg: null,
    providers: [],
  };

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
    const canSend = Boolean(ok) && configured && !state.sending;
    if (sendBtn) sendBtn.disabled = !canSend;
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

  function renderMd(md) {
    if (md == null) return '';
    if (typeof window.renderMarkdown === 'function') {
      try { return window.renderMarkdown(md); } catch (e) { /* fall through */ }
    }
    const base = (window.dash && typeof window.dash.safeMarkdown === 'function')
      ? window.dash.safeMarkdown(md)
      : esc(md).replace(/\n/g, '<br>');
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

  function initResize(sidebar) {
    const handle = sidebar.querySelector('.agent-resize-handle');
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
    box.innerHTML = parts.join('');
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
    const sendBtn = document.getElementById('agent-send');
    const msg = String(text || '').trim();
    if (!msg || state.sending) return;
    state.sending = true;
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
    state.lastUserText = msg;
    if (input) input.value = '';
    if (sendBtn) sendBtn.disabled = true;
    state.messages.push({ role: 'user', content: msg, ts: Date.now() });
    renderChat();
    setStatus('thinking', '思考中');

    const history = historyForRequest().slice(0, -1);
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
        body: JSON.stringify({ message: msg, history }),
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
            if (!gotDelta && !gotError) {
              pushEmptyReply();
            } else if (!gotError) {
              setStatus('idle', '就绪');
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
        setStatus('idle', '已取消');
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
    if (sendBtn) sendBtn.addEventListener('click', () => sendMessage(input && input.value));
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
    setStatus('idle', '就绪');
    renderChat();
    function abortInFlight() {
      if (state.abort) {
        try { state.abort.abort(); } catch (e) { /* ignore */ }
      }
    }
    window.addEventListener('pagehide', abortInFlight);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') abortInFlight();
    });
    ensureConfigured(true).catch(() => setComposerEnabled(isConfigured(state.modelCfg)));
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
