function normalizeTitle(value) {
  return String(value || '').normalize('NFKC').replace(/\s+/gu, ' ').trim();
}

function plainHeading(value) {
  let text = String(value || '').trim();
  // Only unwrap whole-title Markdown styling. Do not broadly erase literal
  // underscores, punctuation, or any later document headings.
  for (let pass = 0; pass < 4; pass += 1) {
    const wrapped = /^(\*\*|__|~~|\*|_|`)(.+)\1$/.exec(text);
    if (!wrapped) break;
    text = wrapped[2].trim();
  }
  return normalizeTitle(text);
}

export function removeRedundantPublicH1(markdown, title = '') {
  const source = String(markdown || '');
  const wanted = normalizeTitle(title);
  if (!wanted) return source;
  const prefix = '(\\uFEFF?(?:[ \\t]*\\r?\\n)*)';
  const atx = new RegExp(`^${prefix} {0,3}#[ \\t]+([^\\r\\n]*)(?:\\r?\\n|$)`).exec(source);
  if (atx) {
    const heading = atx[2].replace(/[ \t]+#+[ \t]*$/, '');
    return plainHeading(heading) === wanted ? atx[1] + source.slice(atx[0].length) : source;
  }
  const setext = new RegExp(`^${prefix}( {0,3}[^ \\t\\r\\n][^\\r\\n]*)\\r?\\n {0,3}=+[ \\t]*(?:\\r?\\n|$)`).exec(source);
  return setext && plainHeading(setext[2]) === wanted
    ? setext[1] + source.slice(setext[0].length)
    : source;
}

export function installPublicShareRobots(doc = globalThis.document) {
  if (!doc?.head) return () => {};
  const existing = doc.head.querySelector('meta[name="robots" i]');
  const meta = existing || doc.createElement('meta');
  const previous = meta.getAttribute('content');
  meta.setAttribute('content', 'noindex, nofollow, noarchive');
  if (!existing) { meta.setAttribute('name', 'robots'); doc.head.appendChild(meta); }
  return () => {
    if (!existing) meta.remove();
    else if (previous == null) meta.removeAttribute('content');
    else meta.setAttribute('content', previous);
  };
}
