import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { buildMicroSrcDoc, createMicroQuota, MICRO_RESPONSE_LIMIT, microRequestTimeout, microSession, validateMicroRequest } from '../../lib/microSandbox.js';

export default function MicroSandbox({ runtime, loadData, copy, onEscape }) {
  const frame = useRef(null);
  const loadCount = useRef(0);
  const callback = useRef(loadData);
  callback.current = loadData;
  const escapeCallback = useRef(onEscape);
  escapeCallback.current = onEscape;
  const [ready, setReady] = useState(false);
  const [failure, setFailure] = useState('');
  const [navigated, setNavigated] = useState(false);
  const session = useMemo(() => microSession(), [runtime]);
  const permissions = Array.isArray(runtime?.manifest?.permissions) ? runtime.manifest.permissions : [];
  const source = useMemo(() => {
    try { return buildMicroSrcDoc(runtime.html, { session, permissions }); } catch { return ''; }
  }, [runtime, session]);
  useLayoutEffect(() => {
    let alive = true;
    const controllers = new Set();
    const quota = createMicroQuota();
    const seen = new Set();
    loadCount.current = 0;
    setReady(false); setNavigated(false); setFailure(source ? '' : copy.unavailable);
    const timeout = setTimeout(() => { if (alive) setFailure(copy.runtimeTimeout); }, 8000);
    function respond(id, payload) {
      if (alive) frame.current?.contentWindow?.postMessage({ type: 'invstbot:response', session, id, ...payload }, '*');
    }
    async function message(event) {
      if (!alive || event.source !== frame.current?.contentWindow || event.data?.session !== session) return;
      if (event.data.type === 'invstbot:ready') { clearTimeout(timeout); setReady(true); return; }
      if (event.data.type === 'invstbot:error') { setFailure(copy.runtimeError); return; }
      if (event.data.type === 'invstbot:escape') { escapeCallback.current?.(); return; }
      if (event.data.type !== 'invstbot:request') return;
      const validated = validateMicroRequest(event, frame.current?.contentWindow, session, permissions);
      if (!validated) {
        if (typeof event.data.id === 'string' && event.data.id.length <= 64) respond(event.data.id, { ok: false, error: 'Data request is not permitted.' });
        return;
      }
      if (seen.has(validated.id)) return;
      const release = quota.enter();
      if (!release) { respond(validated.id, { ok: false, error: 'Too many requests. Please try again shortly.' }); return; }
      // Bound duplicate tracking even if a hostile frame keeps inventing IDs.
      if (seen.size >= 100) seen.clear();
      seen.add(validated.id);
      const controller = new AbortController();
      controllers.add(controller);
      const deadline = setTimeout(() => controller.abort(), microRequestTimeout(event.data.method));
      try {
        const result = await callback.current({ method: validated.method, params: validated.params }, { signal: controller.signal });
        const data = Object.hasOwn(result || {}, 'data') ? result.data : result;
        if (JSON.stringify(data).length > MICRO_RESPONSE_LIMIT) throw new Error('Response is too large.');
        respond(validated.id, { ok: true, data });
      } catch {
        // API exceptions can contain implementation details. The app only sees
        // a neutral message and no host headers, tokens or backend URLs.
        respond(validated.id, { ok: false, error: 'Data is unavailable. Please try again.' });
      } finally { clearTimeout(deadline); controllers.delete(controller); release(); }
    }
    window.addEventListener('message', message);
    return () => { alive = false; clearTimeout(timeout); controllers.forEach((controller) => controller.abort()); window.removeEventListener('message', message); };
  }, [runtime, session, source]);
  return <div className="micro-sandbox-wrap">
    {!ready && !failure ? <div className="micro-runtime-loading" role="status"><span className="micro-spinner" />{copy.running}</div> : null}
    {failure ? <p className="micro-runtime-warning" role="alert">{failure}</p> : null}
    {source && !navigated ? <iframe ref={frame} className="micro-sandbox" title={runtime.title || copy.title} srcDoc={source} sandbox="allow-scripts" tabIndex={0} referrerPolicy="no-referrer" onLoad={() => { loadCount.current += 1; if (loadCount.current > 1) { setNavigated(true); setFailure(copy.runtimeError); } }} allow="camera 'none'; microphone 'none'; geolocation 'none'; clipboard-read 'none'; clipboard-write 'none'" /> : null}
  </div>;
}
