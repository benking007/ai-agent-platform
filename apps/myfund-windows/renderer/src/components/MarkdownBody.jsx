import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  chartLanguageOf,
  inferTableChartFromChildren,
  parseChartSpec,
} from '../lib/markdownChart.js';
import { useTranslation } from '../lib/i18n.js';
import MarkdownChart from './MarkdownChart.jsx';

function codeText(children) {
  return String(children ?? '').replace(/\n$/, '');
}

function MarkdownPre({ children, ...props }) {
  const list = Array.isArray(children) ? children : [children];
  const codeEl = list.find((node) => node && typeof node === 'object' && node.props);
  const language = chartLanguageOf(codeEl?.props?.className);
  if (language === 'chart') {
    const parsed = parseChartSpec(codeText(codeEl.props.children));
    if (parsed.ok) return <MarkdownChart spec={parsed.spec} />;
  }
  return <pre {...props}>{children}</pre>;
}

function MarkdownTable({ children, ...props }) {
  const { t } = useTranslation();
  const inferred = inferTableChartFromChildren(children);
  const [mode, setMode] = useState('table');

  if (!inferred.ok) {
    return <table {...props}>{children}</table>;
  }

  return (
    <div className="md-table-chart" data-testid="md-table-chart">
      <div className="md-table-chart-toolbar" role="group" data-testid="md-table-chart-toggle">
        <button
          type="button"
          className={`md-table-chart-btn${mode === 'table' ? ' is-on' : ''}`}
          aria-pressed={mode === 'table'}
          onClick={() => setMode('table')}
        >
          {t('common.tableView')}
        </button>
        <button
          type="button"
          className={`md-table-chart-btn${mode === 'chart' ? ' is-on' : ''}`}
          aria-pressed={mode === 'chart'}
          onClick={() => setMode('chart')}
        >
          {t('common.chartView')}
        </button>
      </div>
      {mode === 'chart' ? (
        <MarkdownChart spec={inferred.spec} />
      ) : (
        <table {...props}>{children}</table>
      )}
    </div>
  );
}

const markdownComponents = {
  pre: MarkdownPre,
  table: MarkdownTable,
};

export default function MarkdownBody({ children }) {
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
      {children ?? ''}
    </ReactMarkdown>
  );
}
