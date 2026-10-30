import { useContext, useEffect, useState } from 'react';
import { channelsApi } from '../api/client.js';
import { configuredNotifyOptions, normalizeChannelList } from '../lib/channelUtils.js';
import { useTranslation } from '../lib/i18n.js';
import { FeatureActions } from './FeatureActions.jsx';
import ErrorNotice from '../../../components/ErrorNotice.jsx';

export default function NotifyChannelSelect({ id, value, disabled, onChange }) {
  const { t } = useTranslation();
  const { channelRevision, onManageChannels } = useContext(FeatureActions);
  const [options, setOptions] = useState([]);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    channelsApi.list().then((data) => {
      if (cancelled) return;
      setOptions(configuredNotifyOptions(normalizeChannelList(data)));
      setError(null);
    }).catch((err) => { if (!cancelled) setError(err); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [channelRevision, attempt]);
  const unavailable = value && value !== 'mybot' && !options.some((option) => option.value === value);
  return <div className="field-block">
    <label className="field-label" htmlFor={id}>{t('settings.notificationChannel')}</label>
    <select id={id} className="input" value={value || ''} disabled={disabled || loading} onChange={(event) => onChange?.(event.target.value)}>
      <option value="">{t('automations.notifyNotConfiguredOption')}</option>
      <option value="mybot">{t('settings.platform.mybot')}</option>
      {unavailable ? <option value={value} disabled>{t(`settings.platform.${value}`)} · {t('integration.channelUnavailable')}</option> : null}
      {options.filter((option) => option.value !== 'mybot').map((option) => <option key={option.value} value={option.value}>{t(`settings.platform.${option.value}`)}</option>)}
    </select>
    {error ? <ErrorNotice error={error} pending={loading} onRetry={() => setAttempt((n) => n + 1)} /> : null}
    {onManageChannels ? <button type="button" className="feature-text-button" onClick={onManageChannels} disabled={disabled}>{t('integration.manageChannels')}</button> : null}
  </div>;
}
