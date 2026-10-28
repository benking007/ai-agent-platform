import { useEffect, useState } from 'react';
import { channelsApi } from '../api/client.js';
import { configuredNotifyOptions, normalizeChannelList } from '../lib/channelUtils.js';
import { useTranslation } from '../lib/i18n.js';

export default function NotifyChannelSelect({
  id,
  value,
  disabled,
  onChange,
}) {
  const { t } = useTranslation();
  const [options, setOptions] = useState([]);

  useEffect(() => {
    let cancelled = false;
    channelsApi.list()
      .then((data) => {
        if (!cancelled) {
          setOptions(configuredNotifyOptions(normalizeChannelList(data)).map((option) => ({
            ...option,
            label: t(`settings.platform.${option.value}`),
          })));
        }
      })
      .catch(() => {
        if (!cancelled) setOptions([]);
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  return (
    <div className="field-block">
      <label className="field-label" htmlFor={id}>{t('settings.notificationChannel')}</label>
      <div className="select-wrap">
        <select
          id={id}
          className="input select-input"
          value={value || ''}
          disabled={disabled}
          onChange={(e) => onChange?.(e.target.value)}
        >
          <option value="">{t('automations.notifyNotConfiguredOption')}</option>
          <option value="mybot">{t('settings.platform.mybot')}</option>
          {options.filter((opt) => opt.value !== 'mybot').map((opt) => (
            <option key={opt.value} value={opt.value}>{opt.label}</option>
          ))}
        </select>
      </div>
    </div>
  );
}
