import { useEffect, useState } from 'react';
import { channelsApi } from '../api/client.js';
import { configuredNotifyOptions, normalizeChannelList } from '../lib/channelUtils.js';

export default function NotifyChannelSelect({
  id,
  value,
  disabled,
  onChange,
}) {
  const [options, setOptions] = useState([]);

  useEffect(() => {
    let cancelled = false;
    channelsApi.list()
      .then((data) => {
        if (!cancelled) setOptions(configuredNotifyOptions(normalizeChannelList(data)));
      })
      .catch(() => {
        if (!cancelled) setOptions([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="field-block">
      <label className="field-label" htmlFor={id}>通知渠道</label>
      <div className="select-wrap">
        <select
          id={id}
          className="input select-input"
          value={value || ''}
          disabled={disabled}
          onChange={(e) => onChange?.(e.target.value)}
        >
          <option value="">默认</option>
          {options.map((opt) => (
            <option key={opt.value} value={opt.value}>{opt.label}</option>
          ))}
        </select>
      </div>
    </div>
  );
}
