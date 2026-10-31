/** A plain, bounded title for the last assistant message; never show transport
 * comments or a report's embedded Page metadata in the navigation rail. */
export function railReplyTitle(value) {
  const source = typeof value === 'string' ? value.slice(0, 12000) : '';
  const clean = source.replace(/<!--[\s\S]*?(?:-->|$)/g, '').replace(/```[\s\S]*?(?:```|$)/g, '');
  const line = clean.split(/\r?\n/).map((part) => part.trim()).find(Boolean) || '';
  return Array.from(line.replace(/^\s*(?:#{1,6}\s*|>\s*|[-*+]\s+|\d+[.)]\s+)/, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/[*_`~]/g, '').replace(/\s+/g, ' ').trim()).slice(0, 300).join('');
}
