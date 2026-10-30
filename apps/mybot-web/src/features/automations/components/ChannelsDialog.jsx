import { useCallback } from 'react';
import FeatureDialog from './FeatureDialog.jsx';
import ChannelSettings from './ChannelSettings.jsx';
import { useTranslation } from '../lib/i18n.js';
export default function ChannelsDialog({ onClose, onChanged }) {
  const { t } = useTranslation();
  const changed = useCallback(() => onChanged?.(), [onChanged]);
  return <FeatureDialog title={t('settings.notifications')} onClose={onClose} wide>
    <p className="feature-hint">{t('integration.channelScope')}</p>
    <ChannelSettings onChanged={changed} />
  </FeatureDialog>;
}
