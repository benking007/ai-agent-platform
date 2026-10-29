import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { mybotsApi, setToken } from '../api.js';
import { useBotActivity } from '../components/BotActivityProvider.jsx';
import BotRail from '../components/BotRail.jsx';
import IconPicker from '../components/IconPicker.jsx';
import { compactIcon, ICON_COLORS, ICON_SHAPES } from '../lib/botIcon.js';
import { useTranslation } from '../components/PreferencesProvider.jsx';

function randomIcon() {
  const shape = ICON_SHAPES[Math.floor(Math.random() * ICON_SHAPES.length)].id;
  const color = ICON_COLORS[Math.floor(Math.random() * ICON_COLORS.length)];
  return { shape, color };
}

export default function NewBot() {
  const { t } = useTranslation();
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
      setError(err.message || t('bot.creatingFailed'));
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
            aria-label={t('chat.sessionList')}
            onClick={() => setDrawerOpen(true)}
          >
            ☰
          </button>
          <div className="editor-body">
            <form onSubmit={submit}>
              <h1 className="editor-title">{t('bot.newTitle')}</h1>
              <IconPicker value={icon} name={name} onChange={setIcon} />
              <input
                placeholder={t('bot.name')}
                value={name}
                onChange={(event) => setName(event.target.value)}
                required
                maxLength={64}
              />
              <textarea
                placeholder={t('bot.persona')}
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
                {t('bot.enabled')}
              </label>
              {error ? <p className="error">{error}</p> : null}
              <div className="editor-actions">
                <button type="button" onClick={() => navigate(-1)}>{t('bot.cancel')}</button>
                <button type="submit" className="primary" disabled={busy || !name.trim()}>
                  {t('bot.create')}
                </button>
              </div>
            </form>
          </div>
        </div>
      </div>
    </div>
  );
}
