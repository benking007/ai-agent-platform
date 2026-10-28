/**
 * CommonMark attention flanking (micromark / react-markdown):
 * a closer preceded by Unicode punctuation and followed by a letter is not
 * right-flanking, so `**…）**提醒` stays literal. U+200B is Cf, not Zs, and
 * does not repair that closer; a hair space (Zs) after the closer does.
 */

export const CJK_EMPHASIS_BREAK = '\u200A';

const OPEN_CLOSE = [
  { delim: '**', mark: '*' },
  { delim: '__', mark: '_' },
];

function isNonAsciiLetter(ch) {
  return Boolean(ch) && ch.charCodeAt(0) > 127 && /\p{L}/u.test(ch);
}

function isUnicodePunctuation(ch) {
  return Boolean(ch) && /\p{P}|\p{S}/u.test(ch);
}

function isEscaped(text, index) {
  let slashes = 0;
  for (let i = index - 1; i >= 0 && text[i] === '\\'; i -= 1) slashes += 1;
  return slashes % 2 === 1;
}

function isAtLineStart(src, i) {
  if (i === 0) return true;
  if (src[i - 1] === '\n') return true;
  return src[i - 1] === '\r' && src[i] !== '\n';
}

function readFenceMarker(src, i) {
  let k = i;
  let spaces = 0;
  while (spaces < 3 && src[k] === ' ') {
    spaces += 1;
    k += 1;
  }
  const ch = src[k];
  if (ch !== '`' && ch !== '~') return null;
  let length = 0;
  while (src[k + length] === ch) length += 1;
  if (length < 3) return null;
  return { char: ch, length };
}

function lineEnd(src, i) {
  const n = src.indexOf('\n', i);
  return n === -1 ? src.length : n + 1;
}

function readInlineCode(src, i) {
  let ticks = 0;
  while (src[i + ticks] === '`') ticks += 1;
  if (ticks === 0) return null;
  let j = i + ticks;
  while (j < src.length) {
    if (src[j] === '`') {
      let n = 0;
      while (src[j + n] === '`') n += 1;
      if (n === ticks) return { raw: src.slice(i, j + n), end: j + n };
      j += n;
      continue;
    }
    j += 1;
  }
  return null;
}

function findCloser(text, from, delim, mark) {
  for (let j = from; j < text.length; j += 1) {
    if (text[j] === '\n' && text[j + 1] === '\n') return -1;
    if (text[j] === '\r' && text[j + 1] === '\n' && text[j + 2] === '\r') return -1;
    if (isEscaped(text, j)) continue;
    if (text.startsWith(delim, j) && text[j + delim.length] !== mark) return j;
  }
  return -1;
}

function looksLikeEmphasisInner(inner) {
  return inner.length > 0 && !/^\s/.test(inner) && !/\s$/.test(inner);
}

function repairOne(text, delim, mark) {
  let out = '';
  let i = 0;
  while (i < text.length) {
    if (!isEscaped(text, i) && text.startsWith(delim, i) && text[i + delim.length] !== mark) {
      const close = findCloser(text, i + delim.length, delim, mark);
      if (close !== -1) {
        const inner = text.slice(i + delim.length, close);
        if (looksLikeEmphasisInner(inner)) {
          const prev = i > 0 ? text[i - 1] : '';
          const next = text[close + delim.length] || '';
          const innerFirst = inner[0];
          const innerLast = inner[inner.length - 1];
          if (isNonAsciiLetter(prev) && isUnicodePunctuation(innerFirst)) {
            out += CJK_EMPHASIS_BREAK;
          }
          out += delim + inner + delim;
          if (isUnicodePunctuation(innerLast) && isNonAsciiLetter(next)) {
            out += CJK_EMPHASIS_BREAK;
          }
          i = close + delim.length;
          continue;
        }
      }
    }
    out += text[i];
    i += 1;
  }
  return out;
}

function repairPairedEmphasis(text) {
  let next = text;
  for (const { delim, mark } of OPEN_CLOSE) {
    next = repairOne(next, delim, mark);
  }
  return next;
}

export function repairCjkEmphasisFlanking(markdown) {
  if (markdown == null) return '';
  const src = String(markdown);
  if (!src.includes('**') && !src.includes('__')) return src;

  let out = '';
  let buf = '';
  const flush = () => {
    if (!buf) return;
    out += repairPairedEmphasis(buf);
    buf = '';
  };

  let i = 0;
  let fence = null;
  while (i < src.length) {
    if (isAtLineStart(src, i)) {
      const marker = readFenceMarker(src, i);
      if (marker) {
        if (!fence) {
          flush();
          fence = marker;
          out += src.slice(i, lineEnd(src, i));
          i = lineEnd(src, i);
          continue;
        }
        if (marker.char === fence.char && marker.length >= fence.length) {
          fence = null;
          out += src.slice(i, lineEnd(src, i));
          i = lineEnd(src, i);
          continue;
        }
      }
    }

    if (fence) {
      out += src[i];
      i += 1;
      continue;
    }

    if (src[i] === '`') {
      const code = readInlineCode(src, i);
      if (code) {
        flush();
        out += code.raw;
        i = code.end;
        continue;
      }
    }

    buf += src[i];
    i += 1;
  }
  flush();
  return out;
}
