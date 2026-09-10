import { useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import { useTranslation } from '../lib/i18n.js';
import '../styles/positions.css';

const TABS = [
  { id: 'stock', labelKey: 'positions.tabStock' },
  { id: 'fund', labelKey: 'positions.tabFund' },
  { id: 'gold', labelKey: 'positions.tabGold' },
];

const SUMMARY_ITEMS = [
  { id: 'assets', labelKey: 'positions.totalAssets' },
  { id: 'profit', labelKey: 'positions.totalProfit' },
  { id: 'today', labelKey: 'positions.todayProfit' },
];

export default function Positions() {
  const { t } = useTranslation();
  const [activeTab, setActiveTab] = useState('stock');

  return (
    <AppShell>
      <div className="positions-page page-wrap">
        <div className="dashboard-header">
          <div>
            <h1 className="page-title">{t('positions.title')}</h1>
            <p className="page-sub">{t('positions.subtitle')}</p>
          </div>
        </div>

        <section className="positions-summary" aria-label={t('positions.totalAssets')}>
          {SUMMARY_ITEMS.map((item) => (
            <div className="positions-summary-item" key={item.id}>
              <span>{t(item.labelKey)}</span>
              <strong>--</strong>
            </div>
          ))}
        </section>

        <div className="tabs" role="tablist" aria-label={t('positions.title')}>
          {TABS.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              className={`positions-tab${activeTab === tab.id ? ' is-active' : ''}`}
              onClick={() => setActiveTab(tab.id)}
            >
              {t(tab.labelKey)}
            </button>
          ))}
        </div>

        <section className="positions-list list-card">
          <div className="empty-state">
            <div className="empty-title">{t('positions.emptyTitle')}</div>
            <p>{t('positions.emptyHint')}</p>
          </div>
        </section>

        <button
          type="button"
          className="positions-add-button"
          aria-label={t('positions.add')}
          title={t('positions.add')}
        >
          +
        </button>
      </div>
    </AppShell>
  );
}
