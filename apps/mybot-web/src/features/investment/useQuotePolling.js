import { useEffect, useRef } from 'react';
import { startQuotePolling } from '../../lib/quotePolling.js';

export default function useQuotePolling(enabled, key, update) {
  const latest = useRef(update);
  latest.current = update;
  useEffect(() => {
    if (!enabled) return undefined;
    return startQuotePolling((signal) => latest.current(signal));
  }, [enabled, key]);
}
