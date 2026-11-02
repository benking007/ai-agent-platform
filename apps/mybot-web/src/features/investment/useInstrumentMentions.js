import { useEffect, useState } from 'react';
import { request } from '../../api.js';
import { cleanProductMatches } from '../../lib/instrumentMentions.js';

const cache = new Map();
let queue = [], timer;
function lookup(text) {
  const hit = cache.get(text);
  if (hit && Date.now() - hit.at < (hit.pending ? 1500 : 600000)) return hit.promise;
  const entry = { at: Date.now(), pending: true };
  entry.promise = new Promise((resolve) => { queue.push({ text, resolve, entry }); });
  cache.set(text, entry);
  if (cache.size > 100) cache.delete(cache.keys().next().value);
  timer ??= setTimeout(flush, 40);
  return entry.promise;
}
async function flush() {
  timer = undefined;
  let count = 0, batch = [];
  while (queue.length && batch.length < 40 && count + queue[0].text.length <= 100000) {
    const item = queue.shift(); batch.push(item); count += item.text.length;
  }
  if (queue.length) timer = setTimeout(flush, 40);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12000);
  try {
    const data = await request('/api/instruments/mentions', { method: 'POST', body: { texts: batch.map((item) => item.text) }, signal: controller.signal });
    batch.forEach((item, index) => {
      item.entry.pending = Boolean(data.pending);
      item.resolve({ matches: cleanProductMatches(data.results?.[index]?.matches), pending: Boolean(data.pending) });
    });
  } catch {
    batch.forEach((item) => { cache.delete(item.text); item.resolve({ matches: [], pending: false }); });
  } finally { clearTimeout(timeout); }
}

export default function useInstrumentMentions(text, enabled) {
  const [result, setResult] = useState({ text: '', matches: [] });
  useEffect(() => {
    if (!enabled || !text) return undefined;
    let cancelled = false, timerId;
    const value = String(text).slice(0, 80000);
    async function load(attempt = 0) {
      const next = await lookup(value);
      if (cancelled) return;
      setResult({ text, matches: next.matches });
      if (next.pending && attempt < 6) timerId = setTimeout(() => { void load(attempt + 1); }, 2000);
    }
    timerId = setTimeout(() => { void load(); }, 350);
    return () => { cancelled = true; clearTimeout(timerId); };
  }, [text, enabled]);
  return enabled && result.text === text ? result.matches : [];
}
