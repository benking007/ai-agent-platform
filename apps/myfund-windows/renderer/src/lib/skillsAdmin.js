export const SKILLS_LIST_WIDTH_KEY = 'myfund.admin.skills.listWidth';
export const SKILLS_LIST_WIDTH_DEFAULT = 280;
export const SKILLS_LIST_WIDTH_MIN = 200;

export function normalizeSkills(payload) {
  if (!Array.isArray(payload?.items)) throw new Error('技能列表响应格式无效');
  return payload.items.map((item) => ({
    name: String(item?.name || ''),
    bytes_total: Number(item?.bytes_total) || 0,
    files: Array.isArray(item?.files)
      ? item.files.map((file) => ({
        file: String(file?.file || ''),
        bytes: Number(file?.bytes) || 0,
      })).filter((file) => file.file)
      : [],
  })).filter((item) => item.name);
}

export function filterSkills(items, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return items;
  return items.filter((item) => {
    if (item.name.toLowerCase().includes(q)) return true;
    return item.files.some((file) => file.file.toLowerCase().includes(q));
  });
}

export function skillFileKey(skill, file) {
  return `${skill}::${file}`;
}

export function utf8Bytes(text) {
  return new TextEncoder().encode(String(text ?? '')).length;
}

export function clampSkillsListWidth(width, containerWidth) {
  const rawMax = Math.floor(Number(containerWidth) * 0.5);
  const max = Number.isFinite(rawMax) && rawMax > 0
    ? Math.max(SKILLS_LIST_WIDTH_MIN, rawMax)
    : Math.max(SKILLS_LIST_WIDTH_MIN, SKILLS_LIST_WIDTH_DEFAULT);
  const n = Number(width);
  if (!Number.isFinite(n)) return Math.min(SKILLS_LIST_WIDTH_DEFAULT, max);
  return Math.min(max, Math.max(SKILLS_LIST_WIDTH_MIN, Math.round(n)));
}

export function skillsListWidthFromDrag({ startWidth, startX, clientX, containerWidth }) {
  return clampSkillsListWidth(
    Number(startWidth) + (Number(clientX) - Number(startX)),
    containerWidth,
  );
}

export function readSkillsListWidthPref(storage, containerWidth) {
  try {
    const value = storage?.getItem?.(SKILLS_LIST_WIDTH_KEY);
    if (value == null || value === '') {
      return clampSkillsListWidth(SKILLS_LIST_WIDTH_DEFAULT, containerWidth);
    }
    return clampSkillsListWidth(value, containerWidth);
  } catch {
    return clampSkillsListWidth(SKILLS_LIST_WIDTH_DEFAULT, containerWidth);
  }
}

export function writeSkillsListWidthPref(storage, width) {
  try {
    storage?.setItem?.(SKILLS_LIST_WIDTH_KEY, String(Math.round(Number(width))));
  } catch {
    /* private mode / disabled storage */
  }
}

export function highlightLanguage(filename) {
  const name = String(filename || '').toLowerCase();
  if (name.endsWith('.py')) return 'python';
  if (name.endsWith('.yml') || name.endsWith('.yaml')) return 'yaml';
  if (name.endsWith('.md') || name.endsWith('.markdown')) return 'markdown';
  if (name.endsWith('.json')) return 'json';
  if (name.endsWith('.js') || name.endsWith('.jsx') || name.endsWith('.mjs') || name.endsWith('.cjs')) {
    return 'javascript';
  }
  return 'plaintext';
}

export function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function wrapToken(cls, text) {
  return `<span class="${cls}">${escapeHtml(text)}</span>`;
}

function highlightByRules(source, rules) {
  const src = String(source ?? '');
  let i = 0;
  let html = '';
  while (i < src.length) {
    let hit = null;
    const sliced = src.slice(i);
    for (const rule of rules) {
      const match = rule.re.exec(sliced);
      if (match && match.index === 0) {
        hit = { cls: rule.cls, text: match[0] };
        break;
      }
    }
    if (hit) {
      html += wrapToken(hit.cls, hit.text);
      i += hit.text.length;
      continue;
    }
    let j = i + 1;
    while (j < src.length) {
      const rest = src.slice(j);
      const next = rules.some((rule) => {
        const match = rule.re.exec(rest);
        return Boolean(match && match.index === 0);
      });
      if (next) break;
      j += 1;
    }
    html += escapeHtml(src.slice(i, j));
    i = j;
  }
  return html;
}

const PYTHON_RULES = [
  { cls: 'hl-comment', re: /^#.*/ },
  { cls: 'hl-string', re: /^'''[\s\S]*?'''|^"""[\s\S]*?"""/ },
  { cls: 'hl-string', re: /^'(?:\\.|[^'\\])*'|^"(?:\\.|[^"\\])*"/ },
  {
    cls: 'hl-keyword',
    re: /^(?:False|None|True|and|as|assert|async|await|break|class|continue|def|del|elif|else|except|finally|for|from|global|if|import|in|is|lambda|nonlocal|not|or|pass|raise|return|try|while|with|yield)\b/,
  },
  { cls: 'hl-number', re: /^\d+(?:\.\d+)?/ },
];

const YAML_RULES = [
  { cls: 'hl-comment', re: /^#.*/ },
  { cls: 'hl-key', re: /^[\w./-]+(?=\s*:)/ },
  { cls: 'hl-string', re: /^'(?:\\.|[^'\\])*'|^"(?:\\.|[^"\\])*"/ },
  { cls: 'hl-keyword', re: /^(?:true|false|null|True|False|Yes|No)\b/ },
  { cls: 'hl-number', re: /^-?\d+(?:\.\d+)?/ },
];

const JS_RULES = [
  { cls: 'hl-comment', re: /^\/\/.*|^\/\*[\s\S]*?\*\// },
  { cls: 'hl-string', re: /^`(?:\\.|[^`\\])*`|^'(?:\\.|[^'\\])*'|^"(?:\\.|[^"\\])*"/ },
  {
    cls: 'hl-keyword',
    re: /^(?:async|await|break|case|catch|class|const|continue|debugger|default|delete|do|else|export|extends|finally|for|function|if|import|in|instanceof|let|new|return|static|super|switch|this|throw|try|typeof|var|void|while|with|yield)\b/,
  },
  { cls: 'hl-number', re: /^\d+(?:\.\d+)?/ },
];

function highlightInlineMarkdown(line) {
  return highlightByRules(line, [
    { cls: 'hl-code', re: /^`[^`]+`/ },
    { cls: 'hl-keyword', re: /^\*\*[^*]+\*\*/ },
    { cls: 'hl-link', re: /^\[[^\]]+]\([^)]+\)/ },
  ]);
}

function highlightMarkdown(source) {
  const text = String(source ?? '');
  const lines = text.split('\n');
  return lines.map((line, index) => {
    let html;
    if (/^#{1,6}\s/.test(line)) html = wrapToken('hl-heading', line);
    else if (/^```/.test(line)) html = wrapToken('hl-code', line);
    else if (/^>\s?/.test(line)) html = wrapToken('hl-comment', line);
    else if (/^[-*+]\s/.test(line) || /^\d+\.\s/.test(line)) {
      const marker = line.match(/^([-*+]|\d+\.)\s/)[0];
      html = wrapToken('hl-keyword', marker) + highlightInlineMarkdown(line.slice(marker.length));
    } else if (/^---+$/.test(line)) html = wrapToken('hl-meta', line);
    else html = highlightInlineMarkdown(line);
    return html + (index < lines.length - 1 ? '\n' : '');
  }).join('');
}

export function highlightSource(content, lang) {
  const source = String(content ?? '');
  if (!source) return '';
  if (lang === 'python') return highlightByRules(source, PYTHON_RULES);
  if (lang === 'yaml') return highlightByRules(source, YAML_RULES);
  if (lang === 'javascript' || lang === 'json') return highlightByRules(source, JS_RULES);
  if (lang === 'markdown') return highlightMarkdown(source);
  return escapeHtml(source);
}
