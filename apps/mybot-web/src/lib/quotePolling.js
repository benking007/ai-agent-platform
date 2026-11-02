export const QUOTE_REFRESH_MS = 15_000;

/** Poll only a visible view, with one request at a time and abort on disposal. */
export function startQuotePolling(update, {
  clock = window,
  visibility = document,
  events = window,
  onError = () => {},
} = {}) {
  let controller = null;
  let disposed = false;
  async function refresh() {
    if (disposed || controller || visibility.visibilityState === 'hidden') return;
    const request = new AbortController();
    controller = request;
    try { await update(request.signal); }
    catch (error) { if (!request.signal.aborted) onError(error); }
    finally { if (controller === request) controller = null; }
  }
  const timer = clock.setInterval(refresh, QUOTE_REFRESH_MS);
  events.addEventListener('focus', refresh);
  events.addEventListener('online', refresh);
  visibility.addEventListener('visibilitychange', refresh);
  void refresh();
  return () => {
    disposed = true;
    clock.clearInterval(timer);
    events.removeEventListener('focus', refresh);
    events.removeEventListener('online', refresh);
    visibility.removeEventListener('visibilitychange', refresh);
    controller?.abort();
  };
}
