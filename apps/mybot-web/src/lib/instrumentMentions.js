import { instrumentTarget } from './instrumentDetail.js';

const SKIP = new Set(['heading', 'strong', 'emphasis', 'code', 'inlineCode', 'link', 'linkReference', 'definition', 'html', 'image', 'imageReference']);

export function validProductTarget(value) {
  const target = instrumentTarget(value);
  if (!target || !/^[A-Za-z0-9.:-]{1,32}$/.test(target.symbol)) return null;
  return target;
}

export function cleanProductMatches(value) {
  const matches = [];
  const seen = new Set();
  for (const match of Array.isArray(value) ? value : []) {
    if (typeof match?.text !== 'string' || !match.text || match.text.length > 160 || seen.has(match.text)) continue;
    const targets = (Array.isArray(match.targets) ? match.targets : []).map(validProductTarget).filter(Boolean).slice(0, 8);
    if (!targets.length) continue;
    matches.push({ text: match.text, targets }); seen.add(match.text);
  }
  return matches.slice(0, 250);
}

export function splitProductMentions(value, matches) {
  const text = String(value || '');
  const sorted = matches.map((m, index) => ({ ...m, index })).sort((a, b) => b.text.length - a.text.length);
  const parts = [];
  const urls = [...text.matchAll(/https?:\/\/[^\s<>()]+/gi)].map((m) => [m.index, m.index + m[0].length]);
  let cursor = 0, plain = 0;
  while (cursor < text.length) {
    const url = urls.find(([start, end]) => start <= cursor && cursor < end);
    if (url) { cursor = url[1]; continue; }
    const hit = sorted.find((m) => {
      if (!text.startsWith(m.text, cursor)) return false;
      const before = text[cursor - 1] || '', after = text[cursor + m.text.length] || '';
      return !(/^[A-Za-z0-9$]/.test(m.text) && /[A-Za-z0-9_.@/]/.test(before)) && !(/[A-Za-z0-9]$/.test(m.text) && /[A-Za-z0-9_.@/]/.test(after));
    });
    if (!hit) { cursor += 1; continue; }
    if (plain < cursor) parts.push({ type: 'text', value: text.slice(plain, cursor) });
    parts.push({ type: 'product', value: hit.text, matchIndex: hit.index, targets: hit.targets });
    cursor += hit.text.length; plain = cursor;
  }
  if (plain < text.length) parts.push({ type: 'text', value: text.slice(plain) });
  return parts.length ? parts : [{ type: 'text', value: text }];
}

/** Annotate body text only; headings, emphasis, existing links and code stay intact. */
export function remarkInstrumentMentions(matches) {
  return () => (tree) => {
    function rewrite(node) {
      if (!node || SKIP.has(node.type) || !Array.isArray(node.children)) return;
      node.children = node.children.flatMap((child) => {
        if (child.type === 'inlineCode' && matches.some((m) => m.text === child.value)) {
          const index = matches.findIndex((m) => m.text === child.value);
          return [{ type: 'link', url: `#instrument-${index}`, data: { hProperties: { 'data-instrument-mention': String(index) } }, children: [{ type: 'text', value: child.value }] }];
        }
        if (child.type !== 'text') { rewrite(child); return [child]; }
        return splitProductMentions(child.value, matches).map((part) => part.type === 'product'
          ? { type: 'link', url: `#instrument-${part.matchIndex}`, data: { hProperties: { 'data-instrument-mention': String(part.matchIndex) } }, children: [{ type: 'text', value: part.value }] }
          : { type: 'text', value: part.value });
      });
    }
    rewrite(tree);
  };
}
