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

  /**
   * 中文模型常把 ATX / 列表 / 表格挤在同一行（##结论**正文、标题|表头|）。
   * marked 按 CommonMark 需要 hash 后空格、表格独占行，否则会留下 ## / | / - 的「格式味」。
   * 标准 markdown 应保持不变（幂等）。
   */
  function normalizeChatMarkdown(md) {
    if (md == null) return '';
    let s = String(md).replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    s = s.replace(/([^\n#])(#{1,6}(?=[^\s#]| ))/g, '$1\n$2');
    s = s.replace(/^(#{1,6})([^\s#])/gm, '$1 $2');
    s = s.replace(/^(#{1,6} .+?)(\|[^\n]+\|)/gm, '$1\n$2');
    s = s.replace(/^(#{1,6} .*?[\u4e00-\u9fff])(\d+\.(?!\d))/gm, '$1\n$2');
    s = s.replace(/^(#{1,6} .*?[^\d\s-])-(?=[\u4e00-\u9fffA-Za-z])/gm, '$1\n-');
    s = s.replace(/^(#{1,6} [^\n*]+?)(\*\*)/gm, '$1\n\n$2');
    s = s.replace(/^-(?=[^\s-])/gm, '- ');
    s = s.replace(/^>(?=[^\s>])/gm, '> ');
    s = s.replace(/^(\d+\.)(?!\d)(?=\S)/gm, '$1 ');
    // GFM：闭定界符前是。！？ 且后面接正文时 ** 无法闭合
    s = s.replace(/\*\*([^*]+?)\*\*/g, function (full, inner) {
      const m = inner.match(/^(.*?)([。，；：、！？,.!?;:…]+)$/);
      if (m && m[1].trim()) return '**' + m[1] + '**' + m[2];
      return full;
    });
    return s;
  }

  function fallbackMarkdown(md) {
    const src = normalizeChatMarkdown(md);
    if (window.dash && typeof window.dash.safeMarkdown === 'function') {
      return window.dash.safeMarkdown(src);
    }
    return esc(src);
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

  let cachedRenderer = null;
  let cachedApi = null;

  function getSafeRenderer(markedApi) {
    if (cachedRenderer && cachedApi === markedApi) return cachedRenderer;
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
    cachedApi = markedApi;
    cachedRenderer = renderer;
    return renderer;
  }

  window.normalizeChatMarkdown = normalizeChatMarkdown;

  window.renderMarkdown = function (md) {
    if (md == null || md === '') return '';
    const src = normalizeChatMarkdown(md);
    const markedApi = getMarkedApi();
    if (!markedApi) {
      if (window.dash && typeof window.dash.safeMarkdown === 'function') {
        return window.dash.safeMarkdown(src);
      }
      return esc(src);
    }
    try {
      return markedApi.parse(src, {
        gfm: true,
        breaks: true,
        renderer: getSafeRenderer(markedApi),
      });
    } catch (e) {
      if (window.dash && typeof window.dash.safeMarkdown === 'function') {
        return window.dash.safeMarkdown(src);
      }
      return esc(src);
    }
  };
})();
