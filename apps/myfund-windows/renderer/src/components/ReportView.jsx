import SparkChart, { makeSampleSeries } from './SparkChart.jsx';
import { useTranslation } from '../lib/i18n.js';

function splitSections(text, t) {
  const raw = String(text || '').trim();
  if (!raw) return [];
  const parts = raw.split(/\n{2,}/).filter(Boolean);
  if (parts.length >= 2) {
    return parts.slice(0, 6).map((p, i) => {
      const lines = p.split('\n');
      const title = lines[0].replace(/^[#*\d.\s]+/, '').slice(0, 24) || `段落 ${i + 1}`;
      const body = lines.length > 1 ? lines.slice(1).join('\n') : p;
      return { title, body };
    });
  }
  return [
    { title: t('report.whatHappened'), body: raw },
    { title: t('report.whatToWatch'), body: t('report.whatToWatchBody') },
  ];
}

export default function ReportView({ title, content, symbol }) {
  const { t } = useTranslation();
  const sections = splitSections(content, t);
  const series = makeSampleSeries(100, 28);

  return (
    <article className="report-view">
      <header className="report-head">
        <div>
          <h2 className="report-title">{title || t('report.title')}</h2>
          {symbol && <div className="page-sub">{symbol}</div>}
        </div>
        <span className="status-badge">{t('report.completed')}</span>
      </header>

      {sections.map((s) => (
        <section key={s.title} className="report-section">
          <h3 className="report-h">{s.title}</h3>
          <p className="report-p">{s.body}</p>
        </section>
      ))}

      <section className="report-section">
        <h3 className="report-h">{t('report.supportingData')}</h3>
        <div className="chart-card compact">
          <SparkChart symbol={symbol} series={series} type="line" height={140} />
        </div>
      </section>

      <p className="report-disclaimer">
        {t('report.disclaimer')}
      </p>
    </article>
  );
}
