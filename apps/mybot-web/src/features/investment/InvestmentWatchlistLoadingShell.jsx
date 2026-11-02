import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import './styles.css';

/** First paint while WatchlistDialog chunk loads — matches FeatureDialog layout and 880px width. */
export default function InvestmentWatchlistLoadingShell({ title, onClose }) {
  const { t } = useTranslation();
  return (
    <FeatureDialog title={title || t('invest.watchlist')} onClose={onClose} className="investment-watchlist-dialog">
      <div className="investment-watchlist-controls" aria-hidden="true">
        <div className="investment-watchlist-toolbar">
          <div className="investment-tabs">{['stocks', 'funds'].map((tab) => <button type="button" key={tab} disabled aria-selected={tab === 'stocks'}>{t(`invest.${tab}`)}</button>)}</div>
          <span className="investment-group" />
        </div>
        <div className="investment-search"><input disabled placeholder={t('invest.searchStocks')} /></div>
      </div>
      <div className="investment-table-wrap"><table className="investment-table"><thead><tr><th>{t('invest.name')}</th><th>{t('invest.price')}</th><th>{t('invest.change')}</th><th /></tr></thead><tbody><tr><td colSpan={4}><div className="investment-table-skeleton" role="status" aria-label={t('manage.loading')} /></td></tr></tbody></table></div>
      <p className="investment-quote-note">{t('invest.quoteNote')}</p>
    </FeatureDialog>
  );
}
