import { useState } from 'react';

export function Block({ title, hint, children }) {
  return (
    <section className="admin-block">
      <header>
        <h2>{title}</h2>
        {hint ? <p>{hint}</p> : null}
      </header>
      {children}
    </section>
  );
}

export function Status({ error, ok }) {
  if (error) return <p className="admin-error" role="alert">{error}</p>;
  if (ok) return <p className="admin-ok" role="status">{ok}</p>;
  return null;
}

export function JsonView({ value }) {
  return <pre className="admin-json">{JSON.stringify(value ?? null, null, 2)}</pre>;
}

export function Editor({ value, onChange, rows = 14 }) {
  return (
    <textarea className="admin-editor" rows={rows} value={value} onChange={(event) => onChange(event.target.value)} spellCheck="false" />
  );
}

export function useBusy() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [ok, setOk] = useState('');
  async function run(action, done) {
    setBusy(true);
    setError('');
    setOk('');
    try {
      const result = await action();
      if (done) setOk(done);
      return result;
    } catch (err) {
      setError(err?.message || '保存失败');
      return null;
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, ok, setError, setOk, run };
}
