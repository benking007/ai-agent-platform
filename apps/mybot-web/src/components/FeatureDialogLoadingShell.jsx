import FeatureDialog from '../features/automations/components/FeatureDialog.jsx';
import { useTranslation } from './PreferencesProvider.jsx';

import '../features/investment/styles.css';
import '../features/skills/styles.css';

/** Lazy-load placeholder sized like the real FeatureDialog (overlay className; avoid wide unless real dialog uses wide). */
export default function FeatureDialogLoadingShell({ title, onClose, className = '', wide = false, themeStyle }) {
  const { t } = useTranslation();
  return (
    <FeatureDialog title={title} onClose={onClose} style={themeStyle} className={className} wide={wide}>
      <div className="feature-skeleton" role="status" aria-label={t('manage.loading')} />
    </FeatureDialog>
  );
}

export function featureDialogShell({ className = '', wide = false } = {}) {
  return function ConfiguredFeatureDialogShell(props) {
    return <FeatureDialogLoadingShell {...props} className={className} wide={wide} />;
  };
}
