/** Minimal text/event-stream parser, same framing as mybot-web's consumeSseBuffer. */

export type SseEvent = { id: number; event: string; data: Record<string, unknown> };

export function consumeSse(buffer: string): { events: SseEvent[]; rest: string } {
  const normalized = buffer.replace(/\r\n/g, '\n');
  const blocks = normalized.split('\n\n');
  const rest = blocks.pop() ?? '';
  const events: SseEvent[] = [];
  for (const block of blocks) {
    let id = 0;
    let event = 'message';
    const data: string[] = [];
    for (const line of block.split('\n')) {
      if (!line || line.startsWith(':')) continue;
      const colon = line.indexOf(':');
      const field = colon < 0 ? line : line.slice(0, colon);
      const value = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '');
      if (field === 'id') id = Number(value) || 0;
      else if (field === 'event') event = value || 'message';
      else if (field === 'data') data.push(value);
    }
    if (!data.length) continue;
    try {
      const parsed = JSON.parse(data.join('\n'));
      if (parsed && typeof parsed === 'object') {
        const seq = Number((parsed as Record<string, unknown>).seq) || id;
        events.push({ id: seq, event, data: parsed as Record<string, unknown> });
      }
    } catch {
      // A malformed frame is skipped; the next resume replays from the last good id.
    }
  }
  return { events, rest };
}
