import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import './styles.css';

/** First paint while WatchlistDialog chunk loads — matches FeatureDialog layout and 880px width. */
export default function InvestmentWatchlistLoadingShell({ title, onClose }) {
  const { t } = useTranslation();
  return (
    <FeatureDialog title={title || t('invest.watchlist')} onClose={onClose} className="investment-watchlist-dialog">
      <div className="investment-watchlist-toolbar" aria-hidden="true">
        <div className="investment-tabs" />
        <span className="investment-group" />
      </div>
      <div className="feature-skeleton" role="status" aria-label={t('manage.loading')} />
    </FeatureDialog>
  );
}
