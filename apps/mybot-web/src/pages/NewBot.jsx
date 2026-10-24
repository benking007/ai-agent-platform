import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { mybotsApi } from '../api.js';

export default function NewBot() {
  const navigate = useNavigate();
  const [name, setName] = useState('');
  const [persona, setPersona] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const bot = await mybotsApi.create({
        name: name.trim(),
        persona: persona.trim(),
        enabled,
      });
      navigate(`/${bot.id}`, { replace: true });
    } catch (err) {
      setError(err.message || '创建失败');
      setBusy(false);
    }
  }

  return (
    <main className="app-shell editor">
      <header className="app-top">
        <button type="button" className="icon-btn" aria-label="返回" onClick={() => navigate(-1)}>
          ←
        </button>
        <span className="mark">新 bot</span>
        <span className="top-spacer" />
      </header>
      <div className="editor-body">
        <form onSubmit={submit}>
          <input
            placeholder="名称"
            value={name}
            onChange={(event) => setName(event.target.value)}
            required
            maxLength={64}
          />
          <textarea
            placeholder="人设"
            value={persona}
            onChange={(event) => setPersona(event.target.value)}
            rows={4}
          />
          <label className="check">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => setEnabled(event.target.checked)}
            />
            启用
          </label>
          {error ? <p className="error">{error}</p> : null}
          <div className="editor-actions">
            <button type="button" onClick={() => navigate(-1)}>取消</button>
            <button type="submit" className="primary" disabled={busy || !name.trim()}>
              创建
            </button>
          </div>
        </form>
      </div>
    </main>
  );
}
