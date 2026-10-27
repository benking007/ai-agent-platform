import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { mybotsApi, setToken } from '../api.js';
import { useBotActivity } from '../components/BotActivityProvider.jsx';
import BotRail from '../components/BotRail.jsx';
import IconPicker from '../components/IconPicker.jsx';
import { compactIcon, ICON_COLORS, ICON_SHAPES } from '../lib/botIcon.js';

function randomIcon() {
  const shape = ICON_SHAPES[Math.floor(Math.random() * ICON_SHAPES.length)].id;
  const color = ICON_COLORS[Math.floor(Math.random() * ICON_COLORS.length)];
  return { shape, color };
}

export default function NewBot() {
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [name, setName] = useState('');
  const [persona, setPersona] = useState('');
  const [icon, setIcon] = useState(randomIcon);
  const [enabled, setEnabled] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const { markFocused } = useBotActivity();

  useEffect(() => {
    markFocused(null);
  }, [markFocused]);

  useEffect(() => {
    mybotsApi.list()
      .then((data) => setBots(data.bots || []))
      .catch(() => {});
  }, []);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const bot = await mybotsApi.create({
        name: name.trim(),
        persona: persona.trim(),
        enabled,
        icon: compactIcon(icon),
      });
      navigate(`/${bot.id}`, { replace: true });
    } catch (err) {
      setError(err.message || '创建失败');
      setBusy(false);
    }
  }

  return (
    <div className="app-shell chat-shell editor">
      <div className="chat-body">
        <BotRail
          bots={bots}
          creating
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          onLogout={logout}
        />
        <div className="chat-main editor-main">
          <button
            type="button"
            className="rail-toggle"
            aria-label="会话列表"
            onClick={() => setDrawerOpen(true)}
          >
            ☰
          </button>
          <div className="editor-body">
            <form onSubmit={submit}>
              <h1 className="editor-title">新 bot</h1>
              <IconPicker value={icon} name={name} onChange={setIcon} />
              <input
                placeholder="名称"
                value={name}
                onChange={(event) => setName(event.target.value)}
                required
                maxLength={64}
              />
              <textarea
                placeholder="人设 / 简介"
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
        </div>
      </div>
    </div>
  );
}
