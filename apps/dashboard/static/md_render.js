/**
 * Unified markdown renderer for dashboard (AI 金融分析师 / docs / modal).
 *
 * Defines window.renderMarkdown(md). Requires /static/vendor/marked.min.js.
 * Falls back to window.dash.safeMarkdown when marked is unavailable.
 *
 * Security: escape raw HTML; whitelist link/image URLs (https? / mailto / # / relative).
 */
(function () {
  'use strict';

  const SAFE_URL_RE = /^(?:https?:|mailto:|\/|#|[^:]+$)/i;
  const ENTITIES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return ENTITIES[c]; });
  }

  function decodeHrefForCheck(url) {
    return String(url)
      .replace(/&colon;/gi, ':')
      .replace(/&#0*58;?/gi, ':')
      .replace(/&#x0*3a;?/gi, ':')
      .replace(/&amp;/gi, '&')
      .replace(/[\u0000-\u0020\u007f\u00ad\u200b-\u200d\ufeff]/g, '');
  }

  function isSafeUrl(url) {
    if (url == null) return false;
    const raw = String(url).trim();
    if (!raw) return false;
    return SAFE_URL_RE.test(decodeHrefForCheck(raw));
  }

  function fallbackMarkdown(md) {
    if (window.dash && typeof window.dash.safeMarkdown === 'function') {
      return window.dash.safeMarkdown(md);
    }
    return esc(md);
  }

  function getMarkedApi() {
    const m = window.marked;
    if (!m) return null;
    if (typeof m.parse === 'function' && typeof m.Renderer === 'function') return m;
    if (typeof m.marked === 'function' && m.marked.Renderer) {
      return { parse: m.marked, Renderer: m.marked.Renderer };
    }
    return null;
  }

  function renderCodeBlock(code, infostring) {
    const lang = String(infostring || '').match(/^\S*/)[0] || '';
    const text = String(code == null ? '' : code).replace(/\n$/, '');
    const langClass = lang ? ' class="language-' + esc(lang) + '"' : '';
    const fallback = '<pre><code' + langClass + '>' + esc(text) + '</code></pre>\n';

    if (typeof window.hljs === 'undefined' || typeof document === 'undefined') {
      return fallback;
    }
    try {
      const pre = document.createElement('pre');
      const el = document.createElement('code');
      if (lang) el.className = 'language-' + lang;
      el.textContent = text;
      pre.appendChild(el);
      if (typeof window.hljs.highlightElement === 'function') {
        window.hljs.highlightElement(el);
      }
      return pre.outerHTML;
    } catch (e) {
      return fallback;
    }
  }

  const markedApi = getMarkedApi();
  if (!markedApi) {
    window.renderMarkdown = fallbackMarkdown;
    return;
  }

  const renderer = new markedApi.Renderer();

  renderer.code = function (code, infostring) {
    return renderCodeBlock(code, infostring);
  };

  renderer.html = function (html) {
    return esc(html);
  };

  renderer.link = function (href, title, text) {
    const url = String(href || '').trim();
    const label = text == null ? '' : String(text);
    if (!isSafeUrl(url)) return label;
    let out = '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer"';
    if (title) out += ' title="' + esc(title) + '"';
    out += '>' + label + '</a>';
    return out;
  };

  renderer.image = function (href, title, text) {
    const url = String(href || '').trim();
    const alt = text == null ? '' : String(text);
    if (!isSafeUrl(url)) return alt;
    let out = '<img src="' + esc(url) + '" alt="' + alt + '"';
    if (title) out += ' title="' + esc(title) + '"';
    out += '>';
    return out;
  };

  window.renderMarkdown = function (md) {
    if (md == null || md === '') return '';
    try {
      return markedApi.parse(String(md), {
        gfm: true,
        breaks: true,
        renderer: renderer,
      });
    } catch (e) {
      return fallbackMarkdown(md);
    }
  };
})();
