/**
 * Docs page — Markdown 文档预览
 */

let docsCurrentPath = '';

async function loadDocs() {
  await loadDocTree('');
}

async function loadDocTree(subPath) {
  const treeEl = document.getElementById('doc-tree');
  treeEl.innerHTML = '<div class="loading"><span class="spinner"></span>加载目录...</div>';

  try {
    const resp = await fetch(`/api/docs/list?path=${encodeURIComponent(subPath)}`);
    const data = await resp.json();

    // Breadcrumb
    let html = '';
    if (data.path && data.path !== '/') {
      const parts = data.path.split('/');
      html += `<button class="doc-tree-item dir" onclick="loadDocTree('')"><span class="doc-tree-icon">📁</span> .. 根目录</button>`;
    }

    // Directories first, then files
    const dirs = data.files.filter(f => f.type === 'dir');
    const files = data.files.filter(f => f.type === 'file');

    dirs.forEach(d => {
      html += `<button class="doc-tree-item dir" onclick="loadDocTree('${d.path}')">
        <span class="doc-tree-icon">📁</span> ${d.name}
      </button>`;
    });

    files.forEach(f => {
      html += `<button class="doc-tree-item file" onclick="loadDocContent('${f.path}')" data-path="${f.path}">
        <span class="doc-tree-icon">📄</span> ${f.name}
        <span style="margin-left:auto;font-size:10px;color:var(--text-muted)">${formatSize(f.size)}</span>
      </button>`;
    });

    if (!dirs.length && !files.length) {
      html += '<p style="color:var(--text-muted);padding:12px;font-size:13px">目录为空</p>';
    }

    docsCurrentPath = subPath;
    treeEl.innerHTML = html;

    // Highlight active
    document.querySelectorAll('.doc-tree-item.file').forEach(el => {
      el.classList.remove('active');
    });

  } catch (e) {
    treeEl.innerHTML = `<p style="color:var(--danger);padding:12px;font-size:13px">加载失败: ${e.message}</p>`;
  }
}

async function loadDocContent(filePath) {
  const previewEl = document.getElementById('doc-preview');
  previewEl.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  // Highlight active file
  document.querySelectorAll('.doc-tree-item.file').forEach(el => {
    el.classList.toggle('active', el.dataset.path === filePath);
  });

  try {
    const resp = await fetch(`/api/docs/read?path=${encodeURIComponent(filePath)}`);
    if (!resp.ok) {
      const err = await resp.json();
      previewEl.innerHTML = `<div class="doc-preview-empty">⚠ ${err.error || '读取失败'}</div>`;
      return;
    }

    const data = await resp.json();
    
    // Simple markdown to HTML conversion
    let html = renderMarkdown(data.content);

    previewEl.innerHTML = `
      <div style="margin-bottom:12px;padding-bottom:8px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center">
        <span style="font-weight:600;font-size:14px">📄 ${data.name}</span>
        <span style="font-size:11px;color:var(--text-muted)">${formatSize(data.size)}</span>
      </div>
      <div class="md-preview">${html}</div>
    `;
  } catch (e) {
    previewEl.innerHTML = `<div class="doc-preview-empty">⚠ 加载失败: ${e.message}</div>`;
  }
}

// ─── Markdown Renderer (security-hardened) ────────
// SECURITY: previous version only escaped <code> blocks. Inline `<img onerror>`,
// `[x](javascript:alert(1))`, and raw HTML tags all passed through to innerHTML
// — i.e. anyone who could write a markdown file (or anywhere this is reused
// for AGENT.md / SKILL.md preview) had a stored XSS into the operator's panel.
//
// New rules:
//   1. Escape ALL HTML before any markdown transform
//   2. Refuse non-http(s)/mailto/relative URLs in [label](url) and ![alt](url)
//   3. The transforms only emit our own tag set; raw user HTML can't survive
//
// Anything richer (tables here are ad-hoc) keeps working because none of the
// markdown sigils (#, *, [, ], (, ), |, etc.) are HTML-escapable characters.
const _SAFE_URL = /^(?:https?:|mailto:|\/|#|[^:]+$)/i;

function _safeUrl(raw) {
  const u = String(raw || '').trim();
  return _SAFE_URL.test(u) ? u : '';
}

function escapeHtml(str) {
  // Five-char escape; original only handled three, so a `"` in user content
  // could break out of an attribute even after this call.
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function renderMarkdown(md) {
  if (!md) return '';

  // Step 1: escape everything. From here on, we only re-introduce HTML
  // tags via known-safe rewrites below.
  let html = escapeHtml(md);

  // Code blocks (must be first to protect their contents from later passes)
  html = html.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    return `<pre><code>${code.trim()}</code></pre>`;
  });

  // Inline code
  html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');

  // Headers
  html = html.replace(/^#### (.+)$/gm, '<h4>$1</h4>');
  html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
  html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>');
  html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>');

  // Bold / italic
  html = html.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');

  // Images — must come before links since both use ](url)
  html = html.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (m, alt, url) => {
    const safe = _safeUrl(url);
    if (!safe) return alt; // drop the image, keep the alt text
    return `<img src="${safe}" alt="${alt}" loading="lazy">`;
  });

  // Links
  html = html.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (m, label, url) => {
    const safe = _safeUrl(url);
    if (!safe) return label; // drop the href, keep the label
    return `<a href="${safe}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });

  // Horizontal rules
  html = html.replace(/^---$/gm, '<hr>');
  html = html.replace(/^\*\*\*$/gm, '<hr>');

  // Blockquotes (note: input was escaped, so `>` is now `&gt;`)
  html = html.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>');
  html = html.replace(/<\/blockquote>\n<blockquote>/g, '\n');

  // Tables — scan line-by-line so multi-row tables work correctly.
  //
  // The previous regex chain only correctly handled "header + sep + 1 body
  // row". Body rows 2..N stayed as orphan <tr> sitting outside any <table>,
  // and browsers render orphan <tr> as plain text — that's the bug operators
  // saw as "first row renders, rest is just literal pipes". Rewriting this
  // block as a tiny line scanner handles arbitrary row counts and the
  // optional-header (GFM-flexible) case.
  {
    const lines = html.split('\n');
    const out = [];
    const isPipe = (l) => /^\|.*\|\s*$/.test(l);
    const isSep = (l) => {
      // separator row: every cell is just dashes (with optional ':' for align)
      const cells = l.replace(/^\|/, '').replace(/\|\s*$/, '').split('|');
      if (!cells.length) return false;
      return cells.every((c) => /^\s*:?-{3,}:?\s*$/.test(c));
    };
    const splitRow = (l) =>
      l.replace(/^\|/, '').replace(/\|\s*$/, '').split('|').map((c) => c.trim());

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (!isPipe(line.trim())) {
        out.push(line);
        continue;
      }
      // collect a contiguous block of pipe rows
      const block = [];
      while (i < lines.length && isPipe(lines[i].trim())) {
        block.push(lines[i].trim());
        i++;
      }
      i--; // back off one — the outer for-loop will i++ again

      // Decide head/body: GFM requires `header | --- | body…`. If we have a
      // separator at index 1 we treat row 0 as the header; otherwise the
      // whole block is body rows (no <thead>).
      let headRow = null;
      let bodyStart = 0;
      if (block.length >= 2 && isSep(block[1])) {
        headRow = block[0];
        bodyStart = 2;
      }
      let tbl = '<table>';
      if (headRow) {
        tbl += '<thead><tr>' +
          splitRow(headRow).map((c) => `<th>${c}</th>`).join('') +
          '</tr></thead>';
      }
      tbl += '<tbody>';
      for (let j = bodyStart; j < block.length; j++) {
        if (isSep(block[j])) continue; // tolerate stray sep rows
        tbl += '<tr>' +
          splitRow(block[j]).map((c) => `<td>${c}</td>`).join('') +
          '</tr>';
      }
      tbl += '</tbody></table>';
      out.push(tbl);
    }
    html = out.join('\n');
  }

  // Lists
  html = html.replace(/^(\s*)[-*] (.+)$/gm, '<li>$2</li>');
  html = html.replace(/((?:<li>.*<\/li>\n?)+)/g, '<ul>$1</ul>');
  html = html.replace(/^\d+\. (.+)$/gm, '<li>$1</li>');

  // Paragraphs (non-empty lines not already wrapped)
  html = html.replace(/^(?!<[a-z/!])(.+)$/gm, '<p>$1</p>');
  html = html.replace(/<p>\s*<\/p>/g, '');

  return html;
}

function formatSize(bytes) {
  if (!bytes) return '0 B';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}
