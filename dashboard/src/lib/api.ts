// Typed fetch helpers for the local FastAPI backend (/api -> 127.0.0.1:8765).

export type Position = {
  side: 'LONG' | 'SHORT' | 'FLAT'
  side_int: number
  qty: number
  entry_price: number | null
  avg_cost: number | null
  sl_price: number | null
  tp_price: number | null
  opened_at: string | null
  unrealized_pnl: number | null
  target_net: number
}

export type EntryGate = {
  id: string
  label: string
  ok: boolean | null
  detail: string
}

export type DiagnosticCondition = {
  id: string
  label: string
  met: boolean
  detail: string
  progress?: string
}

export type DirectionReadiness = {
  met: number
  total: number
  ready: boolean
  conditions: DiagnosticCondition[]
  missing: string[]
}

export type DiagnosticMetric =
  | {
      id: string
      kind: 'distance'
      label: string
      sublabel: string
      value: number | null
      prev_value: number | null
      target: number
      unit: '$' | '%'
      crossed?: 'up' | 'down' | null
      components?: Record<string, number | null>
    }
  | {
      id: string
      kind: 'streak'
      label: string
      sublabel: string
      value: number | null
      prev_value: number | null
      rising: number
      falling: number
      required: number
      warmup?: boolean
    }
  | {
      id: string
      kind: 'value'
      label: string
      sublabel: string
      value: number | null
      valid: boolean
      sl_dist: number | null
      tp_dist: number | null
    }

export type StrategyDiagnosticCard = {
  strategy: 'S0' | 'S1'
  name?: string
  signal?: number
  close?: number | null
  atr14?: number | null
  atr_valid?: boolean
  sl_dist?: number | null
  tp_dist?: number | null
  sl_mult?: number
  tp_mult?: number
  metrics?: DiagnosticMetric[]
  long?: DirectionReadiness
  short?: DirectionReadiness
  position_side: 'LONG' | 'SHORT' | 'FLAT'
  position_qty: number
  gates: EntryGate[]
  all_gates_ok: boolean
  blocking_gates: string[]
  unknown_gates?: string[]
}

export type StrategyDiagnostics = {
  available: boolean
  snapshot_file: string
  bar_time_et: string | null
  captured_at_et: string | null
  source: string | null
  bars_count: number | null
  stale: boolean
  evaluated_at_et: string
  strategies: {
    S0: StrategyDiagnosticCard
    S1: StrategyDiagnosticCard
  }
}

export type Status = {
  running: boolean
  pid: number | null
  mode: 'live' | 'dry-run' | 'stopped'
  kill_switch: boolean
  heartbeat: string | null
  liveness: { timestamp: string; kind: 'liveness' | 'heartbeat'; connected: boolean | null } | null
  state_source: string
  positions: { S0: Position; S1: Position }
  target_net: number
  last_processed_bar_time: string | null
  latest_audit: Record<string, string | null> | null
  diagnostics?: StrategyDiagnostics
  server_time: string
}

export type Check = { name: string; ok: boolean; detail: string }
export type PreflightResult = { ready: boolean; checks: Check[]; failing: string[]; output?: string }

export type FlattenPreview = {
  ok: boolean
  error?: string
  account?: string
  position_qty?: number | null
  action?: string | null
  shares?: number
  already_flat?: boolean
  plan?: string | null
  quote?: { bid: number | null; ask: number | null; last: number | null; spread: number | null; is_delayed: boolean } | null
  output?: string
}

export type FlattenResult = {
  ok: boolean
  kill_switch?: boolean
  error?: string
  status?: string | null
  output?: string
}

export type EquityPoint = { t: string; equity: number; realized?: number; unrealized?: number }
export type StrategyPack = {
  summary: {
    trades: number
    wins: number
    win_rate: number
    net_pnl: number
    profit_factor: number | null
    profit_factor_inf: boolean
    max_dd: number
  }
  equity_curve: EquityPoint[]
  trades: Record<string, string | number>[]
}

export type Analytics = {
  generated_at: string
  live: {
    fill_count: number
    closed_trades: number
    realized_pnl: number
    unrealized_pnl: number
    net_pnl: number
    commissions: number
    commission_complete: boolean
    avg_slippage: number | null
    avg_spread: number | null
    open_qty: number
    avg_cost: number | null
    last_price: number | null
    equity_curve: EquityPoint[]
    fills: Record<string, string | number | null>[]
  }
  simulation:
    | { available: false; error?: string }
    | {
        available: true
        bars: number
        strategies: Record<'S0' | 'S1' | 'Combined', StrategyPack>
        live_window: { start: string; strategies: Record<string, EquityPoint[]> } | null
      }
  benchmarks: {
    gld: {
      symbol: string
      available: boolean
      error?: string
      pct_return?: number
      start?: string
      end?: string
      series?: [string, number][]
    }
    spy: {
      symbol: string
      available: boolean
      error?: string
      pct_return?: number
      start?: string
      end?: string
      from_cache?: boolean
      series?: [string, number][]
    }
  }
}

export type Logs = {
  audit: Record<string, string>[]
  fills: Record<string, string>[]
  daemon: { file: string | null; lines: string[] }
}

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(status: number, detail: unknown) {
    const msg =
      typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && 'message' in detail
          ? String((detail as { message: unknown }).message)
          : `HTTP ${status}`
    super(msg)
    this.status = status
    this.detail = detail
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  const text = await res.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = text
  }
  if (!res.ok) {
    const detail =
      data && typeof data === 'object' && 'detail' in data ? (data as { detail: unknown }).detail : data
    throw new ApiError(res.status, detail)
  }
  return data as T
}

export const getJSON = <T,>(url: string) => request<T>(url)

export const postJSON = <T,>(url: string, body: unknown = {}) =>
  request<T>(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
