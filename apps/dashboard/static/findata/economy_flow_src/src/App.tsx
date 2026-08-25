import { useCallback, useEffect, useState } from 'react'
import EconomyGraph from './components/EconomyGraph'
import NodePanel from './components/NodePanel'
import Sidebar from './components/Sidebar'
import type { PageId } from './components/Sidebar'
import ReportPage from './components/report/ReportPage'
import ComparePage from './components/compare/ComparePage'
import { store, loadYear } from './data/store'
import './index.css'

export default function App() {
  const [page, setPage] = useState<PageId>('graph')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [dataVersion, setDataVersion] = useState(0)
  const [years, setYears] = useState<number[]>([])
  const [currentYear, setCurrentYear] = useState<number | null>(null)
  const [loadState, setLoadState] = useState<'loading' | 'ok' | 'fallback' | 'error'>('loading')

  const applyData = useCallback(async (year?: number) => {
    setLoadState('loading')
    const r = await loadYear(year)
    if (r.ok) {
      setCurrentYear(r.year ?? null)
      setYears(store.availableYears.length ? store.availableYears : [])
      setLoadState('ok')
    } else {
      setLoadState(store.loaded ? 'fallback' : 'error')
    }
    setDataVersion((v) => v + 1)
  }, [])

  // 初次加载：最新年度
  useEffect(() => {
    void applyData()
  }, [applyData])

  const onYearChange = (year: number) => {
    void applyData(year)
  }

  const dataBadge =
    loadState === 'loading'
      ? '加载中…'
      : loadState === 'ok'
        ? currentYear != null
          ? `数据快照：${currentYear} 年度/年末`
          : '数据快照：最新年度'
        : loadState === 'fallback'
          ? 'API 不可用，显示内置 2025 快照'
          : '数据加载失败，显示内置 2025 快照'

  return (
    <div className="app">
      <header className="header">
        <div className="header-left">
          <h1 className="title">中国经济资金流动全景</h1>
          <span className="subtitle">财政 · 货币 · 金融 · 实体 —— 资金从哪来、到哪去</span>
        </div>
        <div className="header-right">
          <span className="snapshot">{dataBadge}</span>
          {years.length > 1 && (
            <select
              className="year-select"
              value={currentYear ?? ''}
              onChange={(e) => onYearChange(Number(e.target.value))}
              title="选择年度切片"
            >
              {years.map((y) => (
                <option key={y} value={y}>
                  {y} 年
                </option>
              ))}
            </select>
          )}
          <span className="legend-gap" />
          {Object.entries(store.categoryMeta).map(([k, v]) => (
            <span key={k} className="legend-item">
              <span className="dot" style={{ background: v.color }} />
              {v.label}
            </span>
          ))}
        </div>
      </header>

      <div className="app-body">
        <Sidebar page={page} onNavigate={setPage} />
        <main className="page-area">
          {page === 'graph' ? (
            <>
              <div className="graph-wrap">
                <EconomyGraph key={dataVersion} selectedId={selectedId} onSelect={setSelectedId} />
                <div className="hint">滚轮缩放 · 拖拽画布平移 · 悬停连线查看明细 · 点击节点查看资金流</div>
              </div>
              {selectedId && <NodePanel selectedId={selectedId} onClose={() => setSelectedId(null)} />}
            </>
          ) : page === 'compare' ? (
            <ComparePage />
          ) : (
            <ReportPage />
          )}
        </main>
      </div>

      <footer className="footer">
        {page === 'graph' ? (
          <>
            <span>
              连线越粗、颜色越热 = 年度资金量越大（≥10万亿 红 / ≥3万亿 橙 / ≥1万亿 黄 / &lt;1万亿 蓝）· 箭头为资金流向
            </span>
            <span>
              共 {store.nodes.length} 个主体 · {store.flows.length} 条资金流 · 来源：财政部 / 人民银行 / 统计局
            </span>
          </>
        ) : (
          <>
            <span>金额单位：万亿元 · 蓝 = 流入 / 红 = 流出 · 标注「年末存量」者为余额口径</span>
            <span>来源：财政部 / 人民银行 / 统计局 / 社保基金理事会 / 中投公司年报</span>
          </>
        )}
      </footer>
    </div>
  )
}
