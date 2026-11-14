import { useEffect, useState } from 'react';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { mybotsApi } from '../../api.js';

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** 例行任务的入站 webhook。secret 只在新建 / 轮换的那次响应里出现。 */
export default function RoutineWebhookPanel({ botId, taskId }) {
  const { t } = useTranslation();
  const [hook, setHook] = useState(null);
  const [secret, setSecret] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState('');

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    mybotsApi.routineWebhook(botId, taskId)
      .then((data) => { if (!cancelled) setHook(data?.webhook || null); })
      .catch((err) => { if (!cancelled) setError(err); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [botId, taskId]);

  async function run(action) {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const issue = () => run(async () => {
    const data = await mybotsApi.issueRoutineWebhook(botId, taskId);
    setHook(data?.webhook || null);
    setSecret(data?.webhook?.secret || '');
  });
  const toggle = () => run(async () => {
    const data = await mybotsApi.updateRoutineWebhook(botId, taskId, { enabled: !hook?.enabled });
    setHook(data?.webhook || null);
  });
  const remove = () => run(async () => {
    if (!window.confirm(t('routine.webhookConfirmDelete'))) return;
    await mybotsApi.deleteRoutineWebhook(botId, taskId);
    setHook(null);
    setSecret('');
  });
  const copy = async (key, text) => {
    if (await copyText(text)) setCopied(key);
  };

  if (loading) return <p className="manage-muted">{t('manage.loading')}</p>;
  return (
    <div className="routine-webhook">
      {error ? <ErrorNotice error={error} /> : null}
      <p className="manage-muted">{t('routine.webhookHint')}</p>
      {hook ? (
        <>
          <div className="routine-webhook-field">
            <span>{t('routine.webhookUrl')}</span>
            <code>{hook.url}</code>
            <button type="button" onClick={() => copy('url', hook.url)}>
              {copied === 'url' ? t('routine.copied') : t('routine.copy')}
            </button>
          </div>
          {secret ? (
            <div className="routine-webhook-field routine-webhook-secret">
              <span>{t('routine.webhookSecret')}</span>
              <code>{secret}</code>
              <button type="button" onClick={() => copy('secret', secret)}>
                {copied === 'secret' ? t('routine.copied') : t('routine.copy')}
              </button>
              <p className="manage-muted">{t('routine.webhookSecretOnce')}</p>
            </div>
          ) : null}
          <p className="manage-muted">{t('routine.webhookSigning')}</p>
          <div className="routine-webhook-actions">
            <button type="button" disabled={busy} onClick={toggle}>
              {hook.enabled ? t('routine.webhookDisable') : t('routine.webhookEnable')}
            </button>
            <button type="button" disabled={busy} onClick={issue}>{t('routine.webhookRotate')}</button>
            <button type="button" disabled={busy} onClick={remove}>{t('routine.webhookDelete')}</button>
          </div>
        </>
      ) : (
        <div className="routine-webhook-actions">
          <button type="button" disabled={busy} onClick={issue}>{t('routine.webhookCreate')}</button>
        </div>
      )}
    </div>
  );
}
