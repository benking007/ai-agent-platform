/**
 * 左侧工作台框选 → 「问问分析师」浮动按钮 → 注入右侧 AI 输入框。
 * 全程纯文本，禁止 innerHTML 拼接选中文本。
 */
(function () {
  'use strict';

  var BTN_W = 128;
  var BTN_H = 36;
  var OFFSET = 12;
  var DEBOUNCE = 120;
  var MAX = 4000;
  var SCOPE_ID = 'dashboard-page-container';
  var MODAL_IDS = [
    'skill-modal',
    'skill-modal-overlay',
    'alerts-panel',
    'alerts-overlay',
    'agent-model-modal',
  ];

  var currentText = '';
  var btn = null;
  var debounceTimer = null;
  var lastPointer = null;
  var lastPointerAt = 0;

  function makeButton() {
    if (window.dash && typeof window.dash.el === 'function') {
      btn = window.dash.el('button', {
        class: 'ask-agent-fab',
        type: 'button',
        text: '问问分析师',
        onclick: onAsk,
      });
    } else {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ask-agent-fab';
      btn.textContent = '问问分析师';
      btn.addEventListener('click', onAsk);
    }
    btn.hidden = true;
    document.body.appendChild(btn);
  }

  function ensureButton() {
    if (!btn) makeButton();
    return btn;
  }

  function hide() {
    if (btn) btn.hidden = true;
  }

  function elementOf(node) {
    if (!node) return null;
    return node.nodeType === 1 ? node : node.parentElement;
  }

  function isExempt(node) {
    for (var n = elementOf(node); n && n.nodeType === 1; n = n.parentElement) {
      if (n.id === 'agent-sidebar' || n.id === 'sidebar') return true;
      var tag = n.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
      if (n.isContentEditable) return true;
      if (tag === 'PRE' || tag === 'CODE') return true;
      if (MODAL_IDS.indexOf(n.id) !== -1) return true;
    }
    return false;
  }

  function inScope(node) {
    var container = document.getElementById(SCOPE_ID);
    return !!(container && node && container.contains(node));
  }

  function placeButton(x, y) {
    ensureButton();
    var vw = window.innerWidth;
    var vh = window.innerHeight;
    var left = x + OFFSET;
    var top = y + OFFSET;
    if (left + BTN_W > vw - 8) left = x - BTN_W - OFFSET;
    if (top + BTN_H > vh - 8) top = y - BTN_H - OFFSET;
    left = Math.max(8, Math.min(left, vw - BTN_W - 8));
    top = Math.max(8, Math.min(top, vh - BTN_H - 8));
    btn.style.left = left + 'px';
    btn.style.top = top + 'px';
    btn.hidden = false;
  }

  function evaluate() {
    var sel = document.getSelection();
    if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return hide();
    var raw = sel.toString();
    var trimmed = raw.trim();
    if (trimmed.length < 2) return hide();

    var range = sel.getRangeAt(0);
    var ancestor = range.commonAncestorContainer;
    if (!inScope(ancestor)) return hide();
    if (isExempt(ancestor)) return hide();

    currentText = trimmed;
    var x;
    var y;
    if (lastPointer && Date.now() - lastPointerAt < 400) {
      x = lastPointer.x;
      y = lastPointer.y;
    } else {
      var rect = range.getBoundingClientRect();
      x = rect.right;
      y = rect.bottom;
    }
    placeButton(x, y);
  }

  function scheduleEvaluate() {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(evaluate, DEBOUNCE);
  }

  function truncate(text) {
    if (text.length <= MAX) return text;
    return text.slice(0, MAX) + '\n…（已截断）';
  }

  function fallbackInject(text) {
    var input = document.getElementById('agent-input');
    if (!input) return false;
    input.value = text;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    if (!input.disabled) {
      input.focus();
      var n = input.value.length;
      try { input.setSelectionRange(n, n); } catch (e) {}
    }
    return true;
  }

  function modelConfigured() {
    var input = document.getElementById('agent-input');
    return !!(input && !input.disabled);
  }

  async function onAsk() {
    var text = currentText;
    hide();
    var sel = document.getSelection();
    if (sel) sel.removeAllRanges();
    if (!text) return;

    // 若右侧 AI 金融分析师处于收起态，先自动展开（不挤占中间内容 → 悬浮可收起）
    try {
      if (window.AgentComposer && typeof window.AgentComposer.expand === 'function') {
        window.AgentComposer.expand();
      }
    } catch (err) {
      if (window.console) console.warn('[ask-agent] expand failed:', err);
    }

    var finalText = truncate(text);

    if (window.AgentComposer && typeof window.AgentComposer.inject === 'function') {
      try {
        if (typeof window.AgentComposer.ensureSession === 'function') {
          await window.AgentComposer.ensureSession();
        }
      } catch (err) {
        if (window.dash && typeof window.dash.toast === 'function') {
          window.dash.toast('会话创建失败：' + ((err && err.message) || '请重试'));
        }
        return;
      }
      window.AgentComposer.inject(finalText);
    } else {
      fallbackInject(finalText);
    }

    if (modelConfigured() && window.dash && typeof window.dash.toast === 'function') {
      window.dash.toast('已填入 AI 分析师输入框');
    }
  }

  function onMouseUp(e) {
    if (btn && btn.contains(e.target)) return;
    lastPointer = { x: e.clientX, y: e.clientY };
    lastPointerAt = Date.now();
    scheduleEvaluate();
  }

  function onMouseDown(e) {
    if (btn && !btn.contains(e.target)) hide();
  }

  function onKeyDown(e) {
    if (e.key === 'Escape') {
      hide();
      var sel = document.getSelection();
      if (sel) sel.removeAllRanges();
    }
  }

  function bind() {
    ensureButton();
    document.addEventListener('mouseup', onMouseUp);
    document.addEventListener('selectionchange', scheduleEvaluate);
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('scroll', hide, true);
    window.addEventListener('hashchange', hide);

    if (typeof window.switchPage === 'function') {
      var _switchPage = window.switchPage;
      window.switchPage = function () {
        hide();
        return _switchPage.apply(this, arguments);
      };
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }
})();
