import { consumeSse, type SseEvent } from './sse.ts';

/**
 * Follows one run's SSE stream until `done`, resuming with `after=<last seq>`
 * after a drop or a stall. Weak mobile networks are the normal case here, so a
 * dropped connection is retried with backoff instead of surfacing an error.
 */

export type StreamResponse = {
  ok: boolean;
  status: number;
  text(): Promise<string>;
  body: { getReader(): { read(): Promise<{ done: boolean; value?: Uint8Array }>; cancel(): Promise<void> } } | null;
};

export type StreamFetch = (url: string, init: { headers: Record<string, string>; signal: AbortSignal }) => Promise<StreamResponse>;

export type FollowOptions = {
  fetchImpl: StreamFetch;
  urlFor: (after: number) => string;
  headers: () => Promise<Record<string, string>> | Record<string, string>;
  onEvent: (event: SseEvent) => void;
  signal?: AbortSignal;
  after?: number;
  idleMs?: number;
  maxRetries?: number;
  sleep?: (ms: number) => Promise<void>;
};

export type FollowResult = 'done' | 'aborted' | 'gave_up' | 'rejected';

export const STREAM_IDLE_MS = 45_000;
export const STREAM_RETRIES = 6;

const defaultSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export function backoffMs(attempt: number): number {
  return Math.min(15_000, 1_000 * 2 ** Math.max(0, attempt - 1));
}

export async function followRun(options: FollowOptions): Promise<FollowResult> {
  const { fetchImpl, urlFor, onEvent, signal } = options;
  const idleMs = options.idleMs ?? STREAM_IDLE_MS;
  const maxRetries = options.maxRetries ?? STREAM_RETRIES;
  const sleep = options.sleep ?? defaultSleep;
  let after = options.after ?? 0;
  let failures = 0;

  while (!signal?.aborted) {
    const local = new AbortController();
    const follow = () => local.abort();
    signal?.addEventListener('abort', follow, { once: true });
    let timer: ReturnType<typeof setTimeout> | null = null;
    const bump = () => {
      if (timer) clearTimeout(timer);
      if (idleMs > 0) timer = setTimeout(() => local.abort(), idleMs);
    };
    let finished = false;
    let progressed = false;
    try {
      bump();
      const headers = { ...(await options.headers()), Accept: 'text/event-stream' } as Record<string, string>;
      if (after) headers['Last-Event-ID'] = String(after);
      const response = await fetchImpl(urlFor(after), { headers, signal: local.signal });
      if (!response.ok) {
        // 4xx means the run is gone or not ours; retrying cannot help.
        if (response.status >= 400 && response.status < 500) return 'rejected';
        throw new Error(`stream ${response.status}`);
      }
      if (!response.body) throw new Error('stream unsupported');
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (!finished) {
        const { done, value } = await reader.read();
        if (done) break;
        bump();
        buffer += decoder.decode(value, { stream: true });
        const consumed = consumeSse(buffer);
        buffer = consumed.rest;
        for (const event of consumed.events) {
          if (event.id) after = Math.max(after, event.id);
          progressed = true;
          onEvent(event);
          if (event.event === 'done' || event.data.kind === 'done') finished = true;
        }
      }
      if (finished) {
        reader.cancel().catch(() => {});
        return 'done';
      }
    } catch {
      if (signal?.aborted) return 'aborted';
    } finally {
      if (timer) clearTimeout(timer);
      signal?.removeEventListener('abort', follow);
    }
    if (signal?.aborted) return 'aborted';
    failures = progressed ? 1 : failures + 1;
    if (failures > maxRetries) return 'gave_up';
    await sleep(backoffMs(failures));
  }
  return 'aborted';
}
