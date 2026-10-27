export function formatReaderShareText(reader) {
  const title = String(reader?.title || '').trim();
  const body = String(reader?.markdown || '').trim();
  if (title && body) return `# ${title}\n\n${body}`;
  return title || body;
}
