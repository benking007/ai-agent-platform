/**
 * System Dashboard — common helpers
 *
 * Loaded BEFORE every other page script. Centralizes:
 *   - HTML escape (esc / escAttr) — used for any operator-controlled value
 *     that ends up in innerHTML
 *   - safeMarkdown — minimal markdown renderer that escapes HTML first and
 *     refuses dangerous links (javascript:, data:, vbscript:)
 *   - toast / formatSec / formatBytes — used to be re-defined per page
 *
 * Anything attached to `window.dash.*` is the public surface; anything that
 * starts with `_` is internal.
 */
(function () {
  'use strict';

  // ── HTML escape ────────────────────────────────────────────
  // Single trusted definition. Replaces the ad-hoc `_esc` and `escapeHtml`
  // that lived in bgjob.js / docs.js / memory.js / subtasks.js etc.
  const ENTITIES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ENTITIES[c]);
  }

  // For `attr="${escAttr(x)}"` — same as esc; kept distinct so callers
  // self-document where the value will land.
  const escAttr = esc;

  // ── DOM helpers (avoid innerHTML for user data) ────────────
  function setText(el, text) {
    if (typeof el === 'string') el = document.getElementById(el);
    if (!el) return;
    el.textContent = text == null ? '' : String(text);
  }

  // Build a DOM element with attrs, dataset, listeners, children. Use this
  // instead of string-concatenated onclick="..." to avoid quote-escape XSS.
  function el(tag, opts, ...children) {
    const node = document.createElement(tag);
    if (opts) {
      for (const [k, v] of Object.entries(opts)) {
        if (v == null) continue;
        if (k === 'class') node.className = v;
        else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
        else if (k === 'dataset' && typeof v === 'object') Object.assign(node.dataset, v);
        else if (k === 'text') node.textContent = v;
        else if (k === 'html') node.innerHTML = v; // caller's responsibility
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (typeof v === 'boolean') { if (v) node.setAttribute(k, k); }
        else node.setAttribute(k, v);
      }
    }
    for (const c of children.flat()) {
      if (c == null) continue;
      node.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  // Replace contents of `parent` with `nodes` (plural-safe). Avoids the
  // common "el.innerHTML = '<table>...' + many unsanitized fields + '...</table>'"
  // pattern that's the root cause of most XSS in this codebase.
  function replaceChildren(parent, nodes) {
    if (typeof parent === 'string') parent = document.getElementById(parent);
    if (!parent) return;
    parent.replaceChildren(...(Array.isArray(nodes) ? nodes : [nodes]));
  }

  // ── Markdown ──────────────────────────────────────────────
  // Minimal renderer that escapes ALL HTML first, then converts a small set
  // of markdown idioms to safe HTML. Pulled out of docs.js where the prior
  // implementation only escaped code blocks and let `<img onerror>`,
  // `[x](javascript:alert(1))`, raw `<script>` etc. through.
  const SAFE_URL_RE = /^(?:https?:|mailto:|\/|#|[^:]+$)/i;
  function safeMarkdown(md) {
    if (md == null) return '';
    let s = esc(md);
    // Code blocks (must run before inline code)
    s = s.replace(/```([\s\S]*?)```/g, (_, body) =>
      '<pre><code>' + body.replace(/^[a-zA-Z0-9_-]*\n/, '') + '</code></pre>'
    );
    // Inline code
    s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    // Headings
    s = s.replace(/^(#{1,6})\s+(.+)$/gm, (_, hashes, text) => {
      const n = hashes.length;
      return `<h${n}>${text}</h${n}>`;
    });
    // Bold / italic (already-escaped, so the inner content is text)
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    // Links — drop javascript:/data:/vbscript: schemes outright
    s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (m, label, url) => {
      url = url.trim();
      if (!SAFE_URL_RE.test(url)) return label; // strip the link, keep the label
      return `<a href="${url}" rel="noopener noreferrer" target="_blank">${label}</a>`;
    });
    // Blockquote
    s = s.replace(/^&gt;\s+(.+)$/gm, '<blockquote>$1</blockquote>');
    // Lists (very rough — bgjob.js's prior renderMarkdown has subtle bugs; we
    // keep it minimal here)
    s = s.replace(/^([-*])\s+(.+)$/gm, '<li>$2</li>');
    s = s.replace(/(<li>.*<\/li>\n?)+/g, (m) => '<ul>' + m + '</ul>');
    // Paragraphs from blank-line groups (keep existing block-tag lines intact)
    s = s.split(/\n{2,}/).map((para) => {
      if (/^\s*<(h\d|pre|ul|ol|blockquote|li|p)/.test(para)) return para;
      return '<p>' + para.replace(/\n/g, '<br>') + '</p>';
    }).join('\n');
    return s;
  }

  // ── Toast ─────────────────────────────────────────────────
  // Single global implementation; previous code had three (bgjob.js,
  // memory.js, raw alert()). They styled differently and conflicted in DOM.
  function toast(msg, opts) {
    const o = opts || {};
    const ms = o.ms || 4000;
    let t = document.getElementById('dash-toast');
    if (t) t.remove();
    t = document.createElement('div');
    t.id = 'dash-toast';
    t.textContent = msg;
    t.style.cssText =
      'position:fixed;top:16px;right:16px;background:var(--surface,#1a1a1d);' +
      'border:1px solid var(--border,#2a2a2e);color:var(--text,#eee);' +
      'padding:10px 16px;border-radius:8px;z-index:9999;font-size:14px;' +
      'box-shadow:0 4px 12px rgba(0,0,0,0.25);max-width:480px;' +
      'opacity:0;transition:opacity .2s';
    document.body.appendChild(t);
    requestAnimationFrame(() => { t.style.opacity = '1'; });
    setTimeout(() => {
      t.style.opacity = '0';
      setTimeout(() => t.remove(), 250);
    }, ms);
  }

  // ── Format helpers ────────────────────────────────────────
  function formatSec(s) {
    const sec = parseInt(s, 10);
    if (!isFinite(sec)) return '-';
    if (sec < 60) return sec + 's';
    if (sec < 3600) return Math.floor(sec / 60) + 'm' + (sec % 60) + 's';
    return Math.floor(sec / 3600) + 'h' + Math.floor((sec % 3600) / 60) + 'm';
  }

  function formatBytes(b) {
    b = Number(b);
    if (!isFinite(b) || b <= 0) return '0B';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
    return b.toFixed(i ? 1 : 0) + u[i];
  }

  // ── Copy-to-clipboard with fallbacks ──────────────────────
  async function copyText(text, sourceBtn) {
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch {
      // Fallback for non-secure contexts
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
      document.body.appendChild(ta);
      ta.select();
      try { ok = document.execCommand('copy'); } catch {}
      ta.remove();
    }
    if (sourceBtn && ok) {
      const original = sourceBtn.innerHTML;
      sourceBtn.innerHTML = '✅';
      setTimeout(() => { sourceBtn.innerHTML = original; }, 1200);
    }
    return ok;
  }

  // ── Markdown / 文本 Modal ─────────────────────────────────
  // Reports / sessions / data files 之前用 <details> 内联展开看 markdown，问题：
  //   1. 受父容器 max-height 限制，长文档要双层滚动
  //   2. 容器宽度窄，markdown 表格被横向裁切看不全
  //   3. 图片 / pre 代码块也挤
  // 改成全屏覆盖式 modal：内容区域 90vw × 85vh，表格用专门的横向滚动 wrapper。
  // 通过 `mode` 字段切换"渲染为 markdown"vs"等宽 pre 文本"两种展现。
  //
  // 安全：content 走 renderMarkdown（在 docs.js 里定义，已 escape HTML +
  // 拦 javascript:/data: URL）。如果 renderMarkdown 不可用（脚本顺序问题），
  // 回落到 dash.safeMarkdown。两者行为接近。
  function _renderMd(s) {
    try {
      if (typeof window.renderMarkdown === 'function') return window.renderMarkdown(s || '');
    } catch (e) { /* fall through */ }
    return safeMarkdown(s || '');
  }

  let _mdModalKeyHandler = null;
  function closeMarkdownModal() {
    const m = document.getElementById('dash-md-modal');
    if (m) m.remove();
    if (_mdModalKeyHandler) {
      document.removeEventListener('keydown', _mdModalKeyHandler);
      _mdModalKeyHandler = null;
    }
  }

  // openMarkdownModal({ title, subtitle, content, mode: 'md' | 'text', footer })
  //   title:    顶部主标题（已 escape 后注入；传 string）
  //   subtitle: 顶部副信息（如"245.3KB · 2026-05-08 14:30"）
  //   content:  正文文本（markdown 或纯文本，按 mode 渲染）
  //   mode:     'md'（默认，markdown 渲染）/ 'text'（pre+wrap 等宽显示，给 JSON / log 用）
  //   footer:   可选 HTML，弹窗底部（已信任，调用方负责 escape）
  function openMarkdownModal(opts) {
    closeMarkdownModal(); // 单实例
    const o = opts || {};
    const title = esc(o.title || '');
    const subtitle = esc(o.subtitle || '');
    const mode = o.mode === 'text' ? 'text' : 'md';
    const bodyHtml = mode === 'text'
      ? `<pre class="md-modal-pre">${esc(o.content || '')}</pre>`
      : `<div class="md-preview md-modal-md">${_renderMd(o.content || '')}</div>`;

    const overlay = document.createElement('div');
    overlay.id = 'dash-md-modal';
    overlay.className = 'modal-overlay';
    overlay.innerHTML = `
      <div class="modal-content md-modal-content">
        <div class="md-modal-header">
          <div class="md-modal-titles">
            <h3 class="md-modal-title">${title}</h3>
            ${subtitle ? `<div class="md-modal-subtitle">${subtitle}</div>` : ''}
          </div>
          <button class="modal-close" type="button" aria-label="关闭">✕</button>
        </div>
        <div class="md-modal-body">${bodyHtml}</div>
        ${o.footer ? `<div class="md-modal-footer">${o.footer}</div>` : ''}
      </div>`;

    // 关闭：背景点击（不冒泡到 content）/ ✕ 按钮 / ESC
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay) closeMarkdownModal();
    });
    overlay.querySelector('.modal-close').addEventListener('click', closeMarkdownModal);
    _mdModalKeyHandler = (e) => { if (e.key === 'Escape') closeMarkdownModal(); };
    document.addEventListener('keydown', _mdModalKeyHandler);

    document.body.appendChild(overlay);

    // 表格 wrapper：markdown 渲染出的 <table> 外面包一层可横滚的容器，
    // 这样窄屏 / 长字段表格不再被裁掉，鼠标滑轮按住 shift 也能横滚。
    if (mode === 'md') {
      overlay.querySelectorAll('.md-modal-md table').forEach((t) => {
        if (t.parentElement && t.parentElement.classList.contains('md-table-wrap')) return;
        const wrap = document.createElement('div');
        wrap.className = 'md-table-wrap';
        t.parentNode.insertBefore(wrap, t);
        wrap.appendChild(t);
      });
    }
  }

  // ── Public ────────────────────────────────────────────────
  window.dash = {
    esc, escAttr,
    setText, el, replaceChildren,
    safeMarkdown,
    toast,
    formatSec, formatBytes,
    copyText,
    openMarkdownModal, closeMarkdownModal,
  };
  window.dashOpenMarkdownModal = openMarkdownModal;
  window.dashCloseMarkdownModal = closeMarkdownModal;

  // Backwards-compat aliases — pages still use these names. The lowest-risk
  // way to roll out common.js is to leave them defined globally so existing
  // page code keeps working, and migrate file-by-file later.
  window._esc = esc;
  window._formatSec = formatSec;
  window._formatBytes = formatBytes;
  window._toast = toast;
})();
