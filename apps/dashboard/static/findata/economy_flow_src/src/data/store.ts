/** 运行时数据 store：App 挂载时从 fin-data API 拉取年度切片并注入，
 *  组件统一从本 store 读取（而非直接 import 静态数据），支持年份切换。
 *  API 不可用时回退到静态快照（src/data/*.ts，2025 年度）。
 */

import { NODES, CATEGORY_META } from './nodes'
import { FLOWS, DIRECTIVES, MAX_AMOUNT } from './flows'
import { REPORT_INTRO, SUBJECT_REPORTS, RESIDENT_PAIN, PATIENT_CAPITAL } from './report'

export interface EconomyFlowPayload {
  meta?: Record<string, unknown>
  nodes?: typeof NODES
  categoryMeta?: typeof CATEGORY_META
  flows?: typeof FLOWS
  directives?: typeof DIRECTIVES
  reports?: {
    intro?: string
    subjects?: typeof SUBJECT_REPORTS
    residentPain?: typeof RESIDENT_PAIN
    patientCapital?: typeof PATIENT_CAPITAL
  }
}

interface StoreState {
  loaded: boolean
  loading: boolean
  error: string | null
  year: number | null
  availableYears: number[]
  meta: Record<string, unknown>
  nodes: typeof NODES
  categoryMeta: typeof CATEGORY_META
  flows: typeof FLOWS
  directives: typeof DIRECTIVES
  reports: {
    intro: string
    subjects: typeof SUBJECT_REPORTS
    residentPain: typeof RESIDENT_PAIN
    patientCapital: typeof PATIENT_CAPITAL
  }
  maxAmount: number
}

export const store: StoreState = {
  loaded: false,
  loading: false,
  error: null,
  year: null,
  availableYears: [],
  meta: {},
  nodes: NODES,
  categoryMeta: CATEGORY_META,
  flows: FLOWS,
  directives: DIRECTIVES,
  reports: {
    intro: REPORT_INTRO,
    subjects: SUBJECT_REPORTS,
    residentPain: RESIDENT_PAIN,
    patientCapital: PATIENT_CAPITAL,
  },
  maxAmount: MAX_AMOUNT,
}

function applyPayload(p: EconomyFlowPayload, year: number, availableYears: number[]) {
  if (Array.isArray(p.nodes) && p.nodes.length > 0) store.nodes = p.nodes
  if (p.categoryMeta && typeof p.categoryMeta === 'object') store.categoryMeta = p.categoryMeta
  if (Array.isArray(p.flows)) {
    store.flows = p.flows
    store.maxAmount = p.flows.reduce((m, f) => Math.max(m, f.amount ?? 0), 0)
  }
  if (Array.isArray(p.directives)) store.directives = p.directives
  if (p.reports) {
    if (typeof p.reports.intro === 'string') store.reports.intro = p.reports.intro
    if (Array.isArray(p.reports.subjects)) store.reports.subjects = p.reports.subjects
    if (p.reports.residentPain) store.reports.residentPain = p.reports.residentPain
    if (p.reports.patientCapital) store.reports.patientCapital = p.reports.patientCapital
  }
  if (p.meta) store.meta = p.meta
  store.year = year
  store.availableYears = availableYears
  store.loaded = true
  store.error = null
}

/** 从 fin-data 拉取指定年度切片；year 为空用最新。dashboard 部署时走 /api/findata 反代。 */
export async function loadYear(year?: number): Promise<{ ok: boolean; year?: number; error?: string }> {
  store.loading = true
  store.error = null
  try {
    const q = year != null ? `?year=${year}` : ''
    // 生产（dashboard iframe）：/api/findata/* 反代到 fin-data :8000
    // 开发（vite dev）：尝试直连 localhost:8000
    const urls = [
      `/api/findata/api/v1/composite/macro-economy-flow${q}`,
      `http://127.0.0.1:8000/api/v1/composite/macro-economy-flow${q}`,
    ]
    let resp: Response | null = null
    let lastErr: unknown = null
    for (const u of urls) {
      try {
        const r = await fetch(u, { headers: { Accept: 'application/json' } })
        if (r.ok) {
          resp = r
          break
        }
        lastErr = new Error(`HTTP ${r.status}`)
      } catch (e) {
        lastErr = e
      }
    }
    if (!resp) throw lastErr ?? new Error('fetch failed')
    const data = await resp.json()
    if (data?.success === false) throw new Error(data.error || 'api error')
    const y = Number(data.year ?? year ?? new Date().getFullYear())
    applyPayload(data as EconomyFlowPayload, y, Array.isArray(data.availableYears) ? data.availableYears : [])
    store.loading = false
    return { ok: true, year: y }
  } catch (e) {
    store.loading = false
    store.error = e instanceof Error ? e.message : String(e)
    // 回退：保持静态快照数据（store 初始值），标记未加载
    store.loaded = false
    return { ok: false, error: store.error }
  }
}

// ─── 跨年对比 ────────────────────────────────────────────────

export interface CompareFlowDiff {
  source?: string
  target?: string
  label?: string
  amountA: number
  amountB: number
  delta: number
  deltaPct: number | null
  onlyIn: 'A' | 'B' | 'both'
  noteA?: string
  noteB?: string
}

export interface CompareStatDiff {
  node?: string
  nodeName?: string
  label: string
  valueA?: string
  valueB?: string
}

export interface CompareResult {
  success: boolean
  yearA?: number
  yearB?: number
  flowDiffCount?: number
  flowDiffs?: CompareFlowDiff[]
  statDiffCount?: number
  statDiffs?: CompareStatDiff[]
  error?: string
}

export async function loadCompare(
  fromYear: number,
  toYear: number,
): Promise<{ ok: boolean; data?: CompareResult; error?: string }> {
  try {
    const q = `?from_year=${fromYear}&to_year=${toYear}`
    const urls = [
      `/api/findata/api/v1/composite/macro-economy-flow/compare${q}`,
      `http://127.0.0.1:8000/api/v1/composite/macro-economy-flow/compare${q}`,
    ]
    let resp: Response | null = null
    let lastErr: unknown = null
    for (const u of urls) {
      try {
        const r = await fetch(u, { headers: { Accept: 'application/json' } })
        if (r.ok) {
          resp = r
          break
        }
        lastErr = new Error(`HTTP ${r.status}`)
      } catch (e) {
        lastErr = e
      }
    }
    if (!resp) throw lastErr ?? new Error('fetch failed')
    const data = (await resp.json()) as CompareResult
    if (data?.success === false) throw new Error(data.error || 'api error')
    return { ok: true, data }
  } catch (e) {
    return { ok: false, error: e instanceof Error ? e.message : String(e) }
  }
}
