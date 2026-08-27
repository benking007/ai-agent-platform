const ESCAPE = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };

export function escapeHtml(text) {
  return String(text).replace(/[&<>"]/g, (ch) => ESCAPE[ch]);
}

function span(cls, text) {
  return `<span class="${cls}">${escapeHtml(text)}</span>`;
}

const PY_KEYWORDS = new Set([
  'def',
  'class',
  'import',
  'from',
  'return',
  'if',
  'else',
  'for',
  'while',
  'with',
  'async',
  'await',
  'try',
  'except',
  'None',
  'True',
  'False',
  'and',
  'or',
  'not',
  'in',
  'is',
  'raise',
  'lambda',
  'global',
  'nonlocal',
  'yield',
  'break',
  'continue',
  'elif',
  'pass',
]);

function isWordChar(ch) {
  return /[A-Za-z0-9_]/.test(ch || '');
}

function highlightPython(code) {
  const src = String(code);
  const n = src.length;
  let i = 0;
  const out = [];

  while (i < n) {
    if (src.startsWith('"""', i) || src.startsWith("'''", i)) {
      const q = src.slice(i, i + 3);
      const end = src.indexOf(q, i + 3);
      if (end === -1) {
        out.push(span('tok-str', src.slice(i)));
        break;
      }
      out.push(span('tok-str', src.slice(i, end + 3)));
      i = end + 3;
      continue;
    }

    if (src[i] === '#') {
      let j = src.indexOf('\n', i);
      if (j === -1) j = n;
      out.push(span('tok-com', src.slice(i, j)));
      i = j;
      continue;
    }

    if (src[i] === '"' || src[i] === "'") {
      const q = src[i];
      let j = i + 1;
      while (j < n) {
        if (src[j] === '\\') {
          j += 2;
          continue;
        }
        if (src[j] === q) {
          j += 1;
          break;
        }
        j += 1;
      }
      out.push(span('tok-str', src.slice(i, j)));
      i = j;
      continue;
    }

    if (src[i] === '@' && /[A-Za-z_]/.test(src[i + 1] || '')) {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_.]/.test(src[j])) j += 1;
      out.push(span('tok-dec', src.slice(i, j)));
      i = j;
      continue;
    }

    if (/\d/.test(src[i]) && !isWordChar(src[i - 1])) {
      let j = i;
      while (j < n && /[\d_]/.test(src[j])) j += 1;
      if (src[j] === '.' && /\d/.test(src[j + 1] || '')) {
        j += 1;
        while (j < n && /[\d_]/.test(src[j])) j += 1;
      }
      if (src[j] === 'e' || src[j] === 'E') {
        let k = j + 1;
        if (src[k] === '+' || src[k] === '-') k += 1;
        if (/\d/.test(src[k] || '')) {
          j = k;
          while (j < n && /\d/.test(src[j])) j += 1;
        }
      }
      out.push(span('tok-num', src.slice(i, j)));
      i = j;
      continue;
    }

    if (/[A-Za-z_]/.test(src[i])) {
      let j = i + 1;
      while (j < n && isWordChar(src[j])) j += 1;
      const word = src.slice(i, j);
      let k = j;
      while (k < n && (src[k] === ' ' || src[k] === '\t')) k += 1;
      if (PY_KEYWORDS.has(word)) out.push(span('tok-kw', word));
      else if (src[k] === '(') out.push(span('tok-fn', word));
      else out.push(escapeHtml(word));
      i = j;
      continue;
    }

    if (/[{}[\](),.:;=+\-*/%<>!|&^~]/.test(src[i])) {
      out.push(span('tok-pun', src[i]));
      i += 1;
      continue;
    }

    out.push(escapeHtml(src[i]));
    i += 1;
  }
  return out.join('');
}

function highlightJson(code) {
  const src = String(code);
  const n = src.length;
  let i = 0;
  const out = [];

  while (i < n) {
    if (src[i] === '"') {
      let j = i + 1;
      while (j < n) {
        if (src[j] === '\\') {
          j += 2;
          continue;
        }
        if (src[j] === '"') {
          j += 1;
          break;
        }
        j += 1;
      }
      const token = src.slice(i, j);
      let k = j;
      while (k < n && /\s/.test(src[k])) k += 1;
      out.push(span(src[k] === ':' ? 'tok-key' : 'tok-str', token));
      i = j;
      continue;
    }

    if (src[i] === '-' || /\d/.test(src[i])) {
      if (src[i] === '-' && !/\d/.test(src[i + 1] || '')) {
        out.push(span('tok-pun', src[i]));
        i += 1;
        continue;
      }
      let j = i + 1;
      while (j < n && /[\d.eE+-]/.test(src[j])) j += 1;
      out.push(span('tok-num', src.slice(i, j)));
      i = j;
      continue;
    }

    if (src.startsWith('true', i) && !isWordChar(src[i + 4])) {
      out.push(span('tok-kw', 'true'));
      i += 4;
      continue;
    }
    if (src.startsWith('false', i) && !isWordChar(src[i + 5])) {
      out.push(span('tok-kw', 'false'));
      i += 5;
      continue;
    }
    if (src.startsWith('null', i) && !isWordChar(src[i + 4])) {
      out.push(span('tok-kw', 'null'));
      i += 4;
      continue;
    }

    if (/[{}[\]:,]/.test(src[i])) {
      out.push(span('tok-pun', src[i]));
      i += 1;
      continue;
    }

    out.push(escapeHtml(src[i]));
    i += 1;
  }
  return out.join('');
}

function highlightMdInline(text) {
  const re = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0;
  const out = [];
  let m = re.exec(text);
  while (m) {
    if (m.index > last) out.push(escapeHtml(text.slice(last, m.index)));
    out.push(span(m[0].startsWith('**') ? 'tok-md-b' : 'tok-md-c', m[0]));
    last = m.index + m[0].length;
    m = re.exec(text);
  }
  if (last < text.length) out.push(escapeHtml(text.slice(last)));
  return out.join('');
}

function highlightMarkdown(code) {
  const src = String(code);
  const lines = src.split('\n');
  return lines
    .map((line, idx) => {
      const nl = idx < lines.length - 1 ? '\n' : '';
      if (/^#{1,6}\s/.test(line) || /^#{1,6}$/.test(line)) {
        return span('tok-md-h', line) + nl;
      }
      if (/^\s*```/.test(line)) {
        return span('tok-md-c', line) + nl;
      }
      const list = /^(\s*(?:[-*+]|\d+\.)\s+)(.*)$/.exec(line);
      if (list) {
        return span('tok-md-li', list[1]) + highlightMdInline(list[2]) + nl;
      }
      return highlightMdInline(line) + nl;
    })
    .join('');
}

export function langFromPath(path) {
  const ext = String(path || '').split('.').pop()?.toLowerCase() || '';
  if (ext === 'py' || ext === 'python') return 'py';
  if (ext === 'json') return 'json';
  if (ext === 'md' || ext === 'markdown') return 'md';
  return 'txt';
}

export function highlightCode(code, lang) {
  const src = code == null ? '' : String(code);
  const kind = String(lang || '').toLowerCase().replace(/^\./, '');
  if (kind === 'py' || kind === 'python') return highlightPython(src);
  if (kind === 'json') return highlightJson(src);
  if (kind === 'md' || kind === 'markdown') return highlightMarkdown(src);
  return escapeHtml(src);
}
