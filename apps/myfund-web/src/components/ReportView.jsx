import SparkChart, { makeSampleSeries } from './SparkChart.jsx';

function splitSections(text) {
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
    { title: '发生了什么', body: raw },
    { title: '今天观察什么', body: '结合盘面与事件，关注量价是否延续、以及是否出现与逻辑相悖的信号。' },
  ];
}

export default function ReportView({ title = '诊断报告', content, symbol }) {
  const sections = splitSections(content);
  const series = makeSampleSeries(100, 28);

  return (
    <article className="report-view">
      <header className="report-head">
        <div>
          <h2 className="report-title">{title}</h2>
          {symbol && <div className="page-sub">{symbol}</div>}
        </div>
        <span className="status-badge">已完成</span>
      </header>

      {sections.map((s) => (
        <section key={s.title} className="report-section">
          <h3 className="report-h">{s.title}</h3>
          <p className="report-p">{s.body}</p>
        </section>
      ))}

      <section className="report-section">
        <h3 className="report-h">支撑数据</h3>
        <div className="chart-card compact">
          <SparkChart symbol={symbol} series={series} type="line" height={140} />
        </div>
      </section>

      <p className="report-disclaimer">
        本解读只说明发生了什么、为何重要、今天观察什么，不构成买卖建议。
      </p>
    </article>
  );
}
