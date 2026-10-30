import { useEffect, useRef, useState } from 'react';
import { useNavigate, useOutletContext, useParams } from 'react-router-dom';
import { mybotsApi } from '../../api.js';
import IconPicker from '../../components/IconPicker.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { compactIcon, resolveIcon } from '../../lib/botIcon.js';
import ManageScaffold from './ManageScaffold.jsx';

export default function BotEdit() {
  const { t } = useTranslation();
  const { id: botId } = useParams();
  const navigate = useNavigate();
  const { bots, updateBot } = useOutletContext();
  const cachedBot = bots.find((item) => String(item.id) === String(botId));
  const [name, setName] = useState(cachedBot?.name || '');
  const [persona, setPersona] = useState(cachedBot?.persona || '');
  const [icon, setIcon] = useState(() => cachedBot ? resolveIcon(cachedBot) : null);
  const [enabled, setEnabled] = useState(cachedBot?.enabled !== false);
  const [expertMounted, setExpertMounted] = useState(cachedBot?.expert_mounted !== false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const dirtyRef = useRef(false);

  useEffect(() => {
    let cancelled = false;
    dirtyRef.current = false;
    mybotsApi.get(botId)
      .then((botData) => {
        if (cancelled || dirtyRef.current) return;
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
      const saved = await mybotsApi.update(botId, body);
      updateBot({ ...body, ...saved, id: botId });
      navigate(`/${botId}/manage`, { replace: true });
    } catch (err) {
      setError(err.message || t('bot.saveFailed'));
      setBusy(false);
    }
  }

  return (
    <ManageScaffold
      title={t('bot.edit')}
      backTo={`/${botId}/manage`}
    >
      <form className="manage-edit-form" onSubmit={submit} onChangeCapture={() => { dirtyRef.current = true; }}>
        <IconPicker value={icon} name={name} onChange={(next) => { dirtyRef.current = true; setIcon(next); }} />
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
