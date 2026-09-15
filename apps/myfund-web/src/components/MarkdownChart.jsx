import { useEffect, useRef } from 'react';
import {
  buildChartOption,
  readMarkdownChartPalette,
} from '../lib/markdownChart.js';
import { useTranslation } from '../lib/i18n.js';

function readPalette() {
  if (typeof document === 'undefined') return {};
  return readMarkdownChartPalette(getComputedStyle(document.documentElement));
}

export default function MarkdownChart({ spec }) {
  const { t, theme } = useTranslation();
  const canvasRef = useRef(null);

  useEffect(() => {
    const el = canvasRef.current;
    if (!el || !spec) return undefined;

    let cancelled = false;
    let chart;
    let observer;
    let resizeTimer;

    const applyOption = () => {
      if (!chart || cancelled) return;
      try {
        chart.setOption(buildChartOption(spec, readPalette()), { notMerge: true });
      } catch {
        // Chart render must never take down the markdown page.
      }
    };

    const resize = () => {
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => {
        try {
          chart?.resize();
        } catch {
          // ignore
        }
      }, 80);
    };

    import('../lib/markdownChartEngine.js')
      .then(({ createMarkdownChart }) => {
        if (cancelled || !canvasRef.current) return;
        try {
          chart = createMarkdownChart(canvasRef.current);
          applyOption();
          if (typeof ResizeObserver !== 'undefined') {
            observer = new ResizeObserver(resize);
            observer.observe(canvasRef.current);
          } else {
            window.addEventListener('resize', resize);
          }
        } catch {
          // ignore init failures
        }
      })
      .catch(() => {});

    const onTheme = () => applyOption();
    if (typeof window !== 'undefined') {
      window.addEventListener('myfund-theme-change', onTheme);
    }

    return () => {
      cancelled = true;
      window.clearTimeout(resizeTimer);
      observer?.disconnect();
      if (typeof window !== 'undefined') {
        window.removeEventListener('resize', resize);
        window.removeEventListener('myfund-theme-change', onTheme);
      }
      try {
        chart?.dispose();
      } catch {
        // ignore
      }
    };
  }, [spec, theme]);

  if (!spec) return null;

  return (
    <figure className="md-chart" data-testid="md-chart">
      <div ref={canvasRef} className="md-chart-canvas" role="img" aria-label={spec.title || spec.type} />
      {spec.source ? (
        <figcaption className="md-chart-source">{t('common.chartSource', { source: spec.source })}</figcaption>
      ) : null}
      {spec.note ? <p className="md-chart-note">{spec.note}</p> : null}
    </figure>
  );
}
