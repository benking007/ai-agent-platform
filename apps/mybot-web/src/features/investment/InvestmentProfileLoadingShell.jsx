import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import './styles.css';

/** First paint while PreferencesDialog chunk loads — matches FeatureDialog layout and 680px width. */
export default function InvestmentProfileLoadingShell({ title, onClose }) {
  const { t } = useTranslation();
  return (
    <FeatureDialog
      title={title || t('invest.preferences')}
      onClose={onClose}
      className="investment-profile-dialog"
      actions={(
        <>
          <button type="button" className="btn-secondary" disabled>{t('invest.cancel')}</button>
          <button type="button" className="btn-primary" disabled>{t('invest.save')}</button>
        </>
      )}
    >
      <p className="investment-intro">{t('invest.profileIntro')}</p>
      <div className="feature-skeleton" role="status" aria-label={t('manage.loading')} />
    </FeatureDialog>
  );
}
