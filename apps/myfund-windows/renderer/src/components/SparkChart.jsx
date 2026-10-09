/**
 * 轻量 SVG 图表：折线 / K 线，不引入第三方依赖。
 * 传入 symbol 时异步拉 /api/kline；不可用时只显示显式传入的序列或降级说明。
 * series: [{ o, h, l, c }] 或 number[]
 */
import { useEffect, useState } from 'react';
import { marketApi, toMarketSymbol } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

export function makeSampleSeries(base = 100, n = 42) {
  const out = [];
  let p = Number(base) || 100;
  for (let i = 0; i < n; i += 1) {
    const drift = Math.sin(i / 4) * 0.012 + ((i % 7) - 3) * 0.0018;
    const o = p;
    const c = Math.max(0.01, p * (1 + drift));
    const h = Math.max(o, c) * (1.004 + (i % 3) * 0.001);
    const l = Math.min(o, c) * (0.996 - (i % 2) * 0.001);
    out.push({ o, h, l, c });
    p = c;
  }
  return out;
}

function toOHLC(series) {
  if (!Array.isArray(series) || series.length === 0) return [];
  return series.map((s) => {
    if (typeof s === 'number') return { o: s, h: s, l: s, c: s };
    return {
      o: Number(s.o ?? s.open),
      h: Number(s.h ?? s.high),
      l: Number(s.l ?? s.low),
      c: Number(s.c ?? s.close),
    };
  }).filter((d) => Number.isFinite(d.o) && Number.isFinite(d.c));
}

export default function SparkChart({
  series = [],
  symbol,
  period = 5,
  type = 'candle',
  height = 220,
  showMa = true,
}) {
  const { t } = useTranslation();
  const [bars, setBars] = useState(() => toOHLC(series));
  const [sample, setSample] = useState(!symbol);
  const [loading, setLoading] = useState(!!symbol);
  const [unavailableNote, setUnavailableNote] = useState('');

  useEffect(() => {
    if (!symbol) {
      const fallback = toOHLC(series.length ? series : makeSampleSeries());
      setBars(fallback);
      setSample(true);
      setLoading(false);
      setUnavailableNote('');
      return undefined;
    }
    let cancelled = false;
    setLoading(true);
    marketApi
      .kline(toMarketSymbol(symbol), period, 80)
      .then((data) => {
        if (cancelled) return;
        const items = toOHLC(data?.items || data?.rows || []);
        if (items.length) {
          setBars(items);
          setSample(false);
          setUnavailableNote('');
        } else {
          setBars(toOHLC(series));
          setSample(false);
          setUnavailableNote(data?.note || data?.reason || t('chart.noSeries'));
        }
      })
      .catch(() => {
        if (cancelled) return;
        setBars(toOHLC(series));
        setSample(false);
        setUnavailableNote(t('chart.noSeries'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // series 仅作失败回退，不列入依赖以免父组件每次 render 重拉
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [symbol, period, t]);

  const data = bars;
  if (!loading && data.length === 0) {
    return <div className="chart-empty">{unavailableNote || t('chart.noSeries')}</div>;
  }

  const w = 640;
  const h = height;
  const pad = { t: 12, r: 12, b: 16, l: 12 };
  const lows = data.map((d) => d.l);
  const highs = data.map((d) => d.h);
  const min = lows.length ? Math.min(...lows) : 0;
  const max = highs.length ? Math.max(...highs) : 1;
  const span = max - min || 1;
  const innerW = w - pad.l - pad.r;
  const innerH = h - pad.t - pad.b;
  const gap = data.length ? innerW / data.length : innerW;
  const x = (i) => pad.l + gap * i + gap / 2;
  const y = (v) => pad.t + ((max - v) / span) * innerH;

  const ma = data.map((_, i) => {
    const from = Math.max(0, i - 4);
    const slice = data.slice(from, i + 1);
    return slice.reduce((s, d) => s + d.c, 0) / slice.length;
  });
  const line = data.map((d, i) => `${i === 0 ? 'M' : 'L'} ${x(i).toFixed(1)} ${y(d.c).toFixed(1)}`).join(' ');
  const maLine = ma.map((v, i) => `${i === 0 ? 'M' : 'L'} ${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(' ');

  return (
    <div className="spark-wrap">
      {sample && <span className="chart-sample-tag">{t('chart.sampleData')}</span>}
      {loading && data.length === 0 ? (
        <div className="chart-empty">{t('chart.loadingKline')}</div>
      ) : (
        <svg className="spark-chart" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img" aria-label={t('chart.priceChart')}>
          {type === 'line' ? (
            <path d={line} fill="none" stroke="var(--up)" strokeWidth="2" />
          ) : (
            data.map((d, i) => {
              const up = d.c >= d.o;
              const color = up ? 'var(--up)' : 'var(--down)';
              const bodyTop = y(Math.max(d.o, d.c));
              const bodyH = Math.max(1.4, Math.abs(y(d.c) - y(d.o)));
              return (
                <g key={i}>
                  <line x1={x(i)} x2={x(i)} y1={y(d.h)} y2={y(d.l)} stroke={color} strokeWidth="1.2" />
                  <rect
                    x={x(i) - Math.max(1.6, gap * 0.28)}
                    y={bodyTop}
                    width={Math.max(3.2, gap * 0.56)}
                    height={bodyH}
                    fill={color}
                  />
                </g>
              );
            })
          )}
          {showMa && maLine && (
            <path d={maLine} fill="none" stroke="#3F3F40" strokeWidth="1.2" strokeDasharray="3 3" opacity="0.7" />
          )}
        </svg>
      )}
    </div>
  );
}
