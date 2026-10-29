import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import IconPicker from '../../components/IconPicker.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { compactIcon, resolveIcon } from '../../lib/botIcon.js';
import ManageScaffold from './ManageScaffold.jsx';

export default function BotEdit() {
  const { t } = useTranslation();
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [name, setName] = useState('');
  const [persona, setPersona] = useState('');
  const [icon, setIcon] = useState(null);
  const [enabled, setEnabled] = useState(true);
  const [expertMounted, setExpertMounted] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [drawerOpen, setDrawerOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    Promise.all([mybotsApi.list(), mybotsApi.get(botId)])
      .then(([listData, botData]) => {
        if (cancelled) return;
        setBots(listData.bots || []);
        setName(botData.name || '');
        setPersona(botData.persona || '');
        setIcon(resolveIcon(botData));
        setEnabled(Boolean(botData.enabled));
        setExpertMounted(botData.expert_mounted !== false);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || t('manage.loadFailed'));
      });
    return () => {
      cancelled = true;
    };
  }, [botId]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  async function submit(event) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      const body = {
        name: name.trim(),
        persona: persona.trim(),
        enabled,
        expert_mounted: expertMounted,
        icon: compactIcon(icon),
      };
      await mybotsApi.update(botId, body);
      navigate(`/${botId}/manage`, { replace: true });
    } catch (err) {
      setError(err.message || t('bot.saveFailed'));
      setBusy(false);
    }
  }

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title={t('bot.edit')}
      backTo={`/${botId}/manage`}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <form className="manage-edit-form" onSubmit={submit}>
        <IconPicker value={icon} name={name} onChange={setIcon} />
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder={t('bot.name')}
          maxLength={64}
          required
        />
        <textarea
          value={persona}
          onChange={(event) => setPersona(event.target.value)}
          placeholder={t('bot.persona')}
          rows={4}
        />
        <label className="manage-toggle">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
          />
          <span>{t('bot.enabled')}</span>
        </label>
        <label className="manage-toggle">
          <input
            type="checkbox"
            checked={expertMounted}
            onChange={(event) => setExpertMounted(event.target.checked)}
          />
          <span>{t('bot.expertMount')}</span>
        </label>
        {error ? <p className="error">{error}</p> : null}
        <div className="editor-actions">
          <button type="button" onClick={() => navigate(`/${botId}/manage`)}>{t('bot.cancel')}</button>
          <button type="submit" className="primary" disabled={busy || !name.trim()}>
            {t('bot.save')}
          </button>
        </div>
      </form>
    </ManageScaffold>
  );
}
