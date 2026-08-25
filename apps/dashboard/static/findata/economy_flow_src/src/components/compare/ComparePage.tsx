/** 跨年对比页：资金流金额变化 + 节点 stats 变化（调用 /macro-economy-flow/compare）。 */

import { useEffect, useMemo, useState } from 'react'
import { store, loadCompare, type CompareResult } from '../../data/store'
import { fmtWanYi } from '../../data/helpers'

function nodeName(id?: string): string {
  if (!id) return ''
  return store.nodes.find((n) => n.id === id)?.name ?? id
}

function fmtAmount(v?: number): string {
  if (v == null) return '—'
  return fmtWanYi(v)
}

function DeltaBadge({ delta, pct }: { delta: number; pct: number | null }) {
  const up = delta > 0
  const color = up ? '#3fae6a' : '#d05353'
  return (
    <span
      style={{
        color,
        fontWeight: 700,
        whiteSpace: 'nowrap',
      }}
    >
      {up ? '↑' : '↓'} {fmtAmount(Math.abs(delta))}
      {pct != null ? ` (${up ? '+' : ''}${pct}%)` : ''}
    </span>
  )
}

export default function ComparePage() {
  const years = store.availableYears.length > 0 ? store.availableYears : []
  const [fromYear, setFromYear] = useState<number | null>(years.length > 1 ? years[1] : null)
  const [toYear, setToYear] = useState<number | null>(years.length > 0 ? years[0] : null)
  const [result, setResult] = useState<CompareResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const canCompare = years.length >= 2 && fromYear != null && toYear != null && fromYear !== toYear

  useEffect(() => {
    if (years.length >= 2) {
      setFromYear(years[1])
      setToYear(years[0])
    }
  }, [years.join(',')])

  const runCompare = async () => {
    if (!canCompare) return
    setLoading(true)
    setError(null)
    const r = await loadCompare(fromYear!, toYear!)
    if (r.ok && r.data) {
      setResult(r.data)
    } else {
      setError(r.error ?? '对比失败')
    }
    setLoading(false)
  }

  useEffect(() => {
    if (canCompare) void runCompare()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fromYear, toYear, years.length])

  const flowDiffs = useMemo(
    () => (result?.flowDiffs ?? []).filter((d) => d.delta !== 0 || d.onlyIn !== 'both'),
    [result],
  )
  const statDiffs = result?.statDiffs ?? []

  return (
    <div className="report-page">
      <div className="report-content">
        <div className="report-intro">
          <div className="report-title">跨年资金流对比</div>
          <div className="report-sub">对比两个年度切片的资金流金额与关键指标变化</div>
        </div>

        <div className="compare-controls" style={{ display: 'flex', gap: 12, alignItems: 'center', margin: '16px 0', flexWrap: 'wrap' }}>
          <label style={{ color: '#9aa4b5', fontSize: 13 }}>
            基准年度
            <select
              className="year-select"
              style={{ marginLeft: 6 }}
              value={fromYear ?? ''}
              onChange={(e) => setFromYear(Number(e.target.value))}
            >
              {years.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </label>
          <span style={{ color: '#5c6575' }}>→</span>
          <label style={{ color: '#9aa4b5', fontSize: 13 }}>
            对比年度
            <select
              className="year-select"
              style={{ marginLeft: 6 }}
              value={toYear ?? ''}
              onChange={(e) => setToYear(Number(e.target.value))}
            >
              {years.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </label>
          {years.length < 2 && (
            <span style={{ color: '#d05353', fontSize: 12 }}>仅一个年度切片，需至少两个年份才能对比（cron 每年 1 月自动生成）</span>
          )}
        </div>

        {loading && <p className="narrative">加载对比数据…</p>}
        {error && <p className="narrative" style={{ color: '#d05353' }}>{error}</p>}

        {result && !loading && (
          <>
            <section className="subject-card">
              <header className="card-header">
                <div>
                  <span className="cat-chip" style={{ color: '#4d9de0', borderColor: '#4d9de0' }}>资金流</span>
                  <div className="card-name">
                    {fromYear} → {toYear} 资金流金额变化（{flowDiffs.length} 条）
                  </div>
                </div>
              </header>
              {flowDiffs.length === 0 ? (
                <p className="narrative">两个年度切片资金流金额一致，无变化。</p>
              ) : (
                <div className="flow-list">
                  {flowDiffs.map((d, i) => (
                    <div key={`${d.source}-${d.target}-${d.label}-${i}`} className="flow-row">
                      <span className={`flow-arrow ${d.delta >= 0 ? 'arrow-in' : 'arrow-out'}`}>
                        {d.delta >= 0 ? '↑' : '↓'}
                      </span>
                      <div className="flow-body">
                        <div className="flow-head">
                          <span className="flow-name">
                            {d.onlyIn === 'B' ? '（新增）' : d.onlyIn === 'A' ? '（移除）' : ''}
                            {d.label ?? ''} · {nodeName(d.source)} → {nodeName(d.target)}
                          </span>
                          <DeltaBadge delta={d.delta} pct={d.deltaPct} />
                        </div>
                        <div className="flow-detail">
                          {fmtAmount(d.amountA)} → {fmtAmount(d.amountB)}
                          {d.noteA ? ` · ${d.noteA}` : ''}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="subject-card">
              <header className="card-header">
                <div>
                  <span className="cat-chip" style={{ color: '#e0b34e', borderColor: '#e0b34e' }}>指标</span>
                  <div className="card-name">
                    {fromYear} → {toYear} 关键指标变化（{statDiffs.length} 条）
                  </div>
                </div>
              </header>
              {statDiffs.length === 0 ? (
                <p className="narrative">两个年度切片关键指标一致，无变化。</p>
              ) : (
                <div className="flow-list">
                  {statDiffs.map((s, i) => (
                    <div key={`${s.node}-${s.label}-${i}`} className="flow-row">
                      <div className="flow-body">
                        <div className="flow-head">
                          <span className="flow-name">{s.nodeName ?? s.node} · {s.label}</span>
                        </div>
                        <div className="flow-detail">
                          {fromYear}: {s.valueA ?? '—'} → {toYear}: {s.valueB ?? '—'}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </div>
  )
}
