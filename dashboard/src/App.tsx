import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { Activity, ChevronLeft, ChevronRight, OctagonAlert, Play, Square, TriangleAlert } from 'lucide-react'

import { DataTable, type Column } from './components/DataTable'
import { Kpi } from './components/Kpi'
import { LineChart, fmtStamp, type ChartSeries } from './components/LineChart'
import { MarketClock } from './components/MarketClock'
import { Overlay } from './components/Overlay'
import { Panel } from './components/Panel'
import { Pill } from './components/Pill'
import { Spinner } from './components/Spinner'
import { StrategyConditions } from './components/StrategyConditions'
import { TextTabs } from './components/TextTabs'
import { ToastProvider, useToast } from './components/Toast'
import {
  ApiError,
  getJSON,
  postJSON,
  type Analytics,
  type Check,
  type FlattenPreview,
  type FlattenResult,
  type Logs,
  type Position,
  type Status,
} from './lib/api'
import { cx } from './lib/cx'

const signedUsd = (n: number) => `${n > 0 ? '+' : n < 0 ? '−' : ''}$${Math.abs(n).toFixed(2)}`
const usd = (n: number) => `${n < 0 ? '−' : ''}$${Math.abs(n).toFixed(2)}`
const moneyValue = (n: number) => `${n < 0 ? '−' : ''}$${Math.abs(n).toFixed(2)}`
const px = (v: number | string | null | undefined, digits = 2) => {
  const n = typeof v === 'number' ? v : v === null || v === undefined || v === '' ? NaN : Number(v)
  return Number.isFinite(n) ? n.toFixed(digits) : '—'
}
const usdPx = (v: number | string | null | undefined, digits = 2) => {
  const s = px(v, digits)
  return s === '—' ? s : `$${s}`
}
const tickUsd = (n: number) => {
  if (Math.abs(n) < 1e-9) return '$0'
  const abs = Math.abs(n)
  const str = Number.isInteger(abs) ? abs.toFixed(0) : abs.toFixed(2).replace(/\.?0+$/, '')
  return `${n < 0 ? '−' : ''}$${str}`
}
const tickPct = (n: number) => {
  if (Math.abs(n) < 1e-9) return '0%'
  const str = Number.isInteger(n) ? n.toFixed(0) : n.toFixed(1)
  return `${n > 0 ? '+' : ''}${str}%`
}
const pctStr = (v: number | null | undefined) =>
  v === null || v === undefined || !Number.isFinite(v) ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(2)}%`
const replayPeriod = (start?: string, end?: string) => {
  if (!start || !end) return null
  const ms = new Date(end).getTime() - new Date(start).getTime()
  if (!Number.isFinite(ms) || ms <= 0) return null
  const days = ms / 86_400_000
  if (days >= 60) return `${Math.round(days / 30.44)} month`
  if (days >= 14) return `${Math.round(days / 7)} week`
  return `${Math.max(1, Math.round(days))} day`
}
const clock = (iso: string | null | undefined) => (iso ? iso.replace('T', ' ').slice(0, 19) : '—')
const timeOnly = (iso: string | null | undefined) => {
  const c = clock(iso)
  return c === '—' ? c : c.slice(11, 19)
}
/** HH:MM:SS in Israel time, no date. */
const israelTime = (iso: string | null | undefined) => {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleTimeString('en-GB', {
    timeZone: 'Asia/Jerusalem',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  })
}
/** ET calendar day for audit pagination (timestamp_et is already ET). */
const auditDayOf = (r: Record<string, string>) => (r.timestamp_et || r.bar_time_et || '').slice(0, 10)
/** HH:MM in the browser's local timezone (e.g. 21:40 IST), for the alive check. */
const localHM = (iso: string | null | undefined) => {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime())
    ? '—'
    : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
}
const pfStr = (pack: { profit_factor: number | null; profit_factor_inf: boolean }) =>
  pack.profit_factor_inf ? '∞' : pack.profit_factor === null ? '—' : pack.profit_factor.toFixed(2)
/** Backend slippage is adverse-signed (positive = worse); flip to trader view. */
const traderSlip = (v: number | string | null | undefined) => {
  const n = typeof v === 'number' ? v : v === null || v === undefined || v === '' ? NaN : Number(v)
  return Number.isFinite(n) ? -n : null
}
const slipText = (friendly: number) =>
  `${friendly > 0 ? '+' : friendly < 0 ? '−' : ''}$${Math.abs(friendly).toFixed(2)}`
const slipTone = (friendly: number) => (friendly > 0 ? 'text-emerald-400' : friendly < 0 ? 'text-risk' : undefined)
const formatNoop = (value: string | null | undefined) => {
  if (!value) return '—'
  const cleaned = value
    .replace(/\bnoop[\s_]*\(?\s*same[\s_]*bar\s*\)?/gi, 'Same bar')
    .replace(/\bnoop\b/gi, '—')
  return cleaned.trim() || '—'
}
const orderText = (order: string | null | undefined) => (!order ? '—' : formatNoop(order))
const fillStatus = (status: string | null | undefined) => {
  const s = status?.trim() ?? ''
  if (!s) return '—'
  const lower = s.toLowerCase()
  if (lower === 'true') return 'Filled'
  if (lower === 'false') return 'Failed'
  return formatNoop(s)
}

const RETURN_BASE_USD = 10_000
const SERIES_COLORS = {
  combined: '#f59e0b',
  s0: '#38bdf8',
  s1: '#34d399',
  live: '#fb7185',
  gld: '#eab308',
  spy: '#a78bfa',
} as const

type ChartView = 'Simulation' | '% Return' | 'Benchmarks' | 'Live'
type LogTab = 'Fills' | 'Audit' | 'Daemon log'

function StatusPill({ mode, pid }: { mode: Status['mode']; pid?: number | null }) {
  const label = mode === 'live' ? 'LIVE' : mode === 'dry-run' ? 'DRY-RUN' : 'STOPPED'
  const tone =
    mode === 'live'
      ? 'border-emerald-400/70 bg-emerald-400/15 text-emerald-300 font-semibold'
      : mode === 'dry-run'
        ? 'border-sky-400/50 bg-sky-400/10 text-sky-300 font-medium'
        : 'border-line bg-panel text-muted'
  const dot = mode === 'live' ? 'animate-pulse-line bg-emerald-400' : mode === 'dry-run' ? 'bg-sky-400' : 'bg-faint'
  return (
    <span className={cx('caps tnum inline-flex h-8 items-center gap-2 rounded-full border px-3.5 text-[11px] tracking-[0.18em]', tone)}>
      <span aria-hidden="true" className={cx('size-2 rounded-full', dot)} />
      {label}
      {mode !== 'stopped' && pid ? <span className="opacity-75">· PID: {pid}</span> : null}
    </span>
  )
}

function DayPager({ days, selected, onChange }: { days: string[]; selected: string; onChange: (day: string) => void }) {
  const index = days.indexOf(selected)
  return (
    <div className="caps tnum mb-4 flex flex-wrap items-center justify-between gap-3 text-[12px] text-muted">
      <button
        type="button"
        disabled={index <= 0}
        onClick={() => onChange(days[index - 1] ?? selected)}
        className="inline-flex min-h-8 cursor-pointer items-center gap-1 rounded-[3px] border border-line px-2.5 transition-colors hover:text-fg disabled:cursor-not-allowed disabled:opacity-40"
      >
        <ChevronLeft className="size-3.5" strokeWidth={1.75} aria-hidden="true" />
        Newer
      </button>
      <span>DATE: {selected || '—'}</span>
      <button
        type="button"
        disabled={index < 0 || index >= days.length - 1}
        onClick={() => onChange(days[index + 1] ?? selected)}
        className="inline-flex min-h-8 cursor-pointer items-center gap-1 rounded-[3px] border border-line px-2.5 transition-colors hover:text-fg disabled:cursor-not-allowed disabled:opacity-40"
      >
        Older
        <ChevronRight className="size-3.5" strokeWidth={1.75} aria-hidden="true" />
      </button>
    </div>
  )
}

function PositionCell({ p }: { p: Position }) {
  return (
    <span
      className={cx(
        'caps inline-flex items-center gap-2 text-[12px]',
        p.side === 'SHORT' ? 'text-risk' : p.side === 'FLAT' ? 'text-muted' : 'text-fg',
      )}
    >
      <span
        aria-hidden="true"
        className={cx('size-1.5 rounded-full', p.side === 'SHORT' ? 'bg-risk' : p.side === 'FLAT' ? 'bg-faint' : 'bg-fg')}
      />
      {p.side}
    </span>
  )
}

function Dashboard() {
  const toast = useToast()
  const [status, setStatus] = useState<Status | null>(null)
  const [analytics, setAnalytics] = useState<Analytics | null>(null)
  const [logs, setLogs] = useState<Logs | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [preflight, setPreflight] = useState<{ failing: string[]; checks: Check[] } | null>(null)
  const [flattenOpen, setFlattenOpen] = useState(false)
  const [flattenPreview, setFlattenPreview] = useState<FlattenPreview | null>(null)
  const [flattenLoading, setFlattenLoading] = useState(false)
  const [flattenConfirm, setFlattenConfirm] = useState('')
  const [flattenResult, setFlattenResult] = useState<FlattenResult | null>(null)
  const [logTab, setLogTab] = useState<LogTab>('Fills')
  const [fillsDay, setFillsDay] = useState<string | null>(null)
  const [auditDay, setAuditDay] = useState<string | null>(null)
  const [chartView, setChartView] = useState<ChartView>('Simulation')
  const firstLoad = useRef(true)

  const refreshStatus = useCallback(async () => {
    try {
      setStatus(await getJSON<Status>('/api/status'))
    } catch {
      /* keep last known status; backend may be restarting */
    }
  }, [])
  const refreshSlow = useCallback(async () => {
    try {
      const [a, l] = await Promise.all([getJSON<Analytics>('/api/analytics'), getJSON<Logs>('/api/logs')])
      setAnalytics(a)
      setLogs(l)
    } catch {
      /* keep last known data */
    }
  }, [])
  const refreshAll = useCallback(async () => {
    await Promise.all([refreshStatus(), refreshSlow()])
  }, [refreshStatus, refreshSlow])

  useEffect(() => {
    void refreshAll().then(() => {
      firstLoad.current = false
    })
    const fast = window.setInterval(() => void refreshStatus(), 5000)
    const slow = window.setInterval(() => void refreshSlow(), 15000)
    return () => {
      window.clearInterval(fast)
      window.clearInterval(slow)
    }
  }, [refreshAll, refreshStatus, refreshSlow])

  const startBot = async (mode: 'live' | 'dry-run') => {
    setBusy(mode === 'live' ? 'start-live' : 'start-dry')
    try {
      const res = await postJSON<{ pid: number; mode: string; log: string }>('/api/bot/start', { mode })
      toast.show({ tone: 'success', title: `Bot started (${mode})`, body: `PID ${res.pid} · log ${res.log}` })
      await refreshAll()
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const detail = err.detail as { message?: string; failing?: string[]; checks?: Check[] }
        if (detail.checks && detail.checks.length > 0) {
          setPreflight({ failing: detail.failing ?? [], checks: detail.checks })
        }
        toast.show({
          tone: 'error',
          title: detail.message ?? err.message,
          body: detail.failing?.length ? `Failing gates: ${detail.failing.join(', ')}` : undefined,
        })
      } else {
        toast.show({ tone: 'error', title: 'Could not start bot', body: err instanceof Error ? err.message : String(err) })
      }
    } finally {
      setBusy(null)
    }
  }

  const stopBot = async () => {
    setBusy('stop')
    try {
      const res = await postJSON<{ stopped: boolean; message: string }>('/api/bot/stop')
      toast.show({ tone: res.stopped ? 'success' : 'info', title: res.message })
      await refreshAll()
    } catch (err) {
      toast.show({ tone: 'error', title: 'Stop failed', body: err instanceof Error ? err.message : String(err) })
    } finally {
      setBusy(null)
    }
  }

  const toggleKillSwitch = async () => {
    const next = !(status?.kill_switch ?? false)
    setBusy('kill')
    try {
      await postJSON('/api/bot/kill-switch', { enabled: next })
      toast.show({
        tone: next ? 'info' : 'success',
        title: next ? 'KILL_SWITCH enabled' : 'KILL_SWITCH removed',
        body: next ? 'New entries are blocked. Exits still work.' : 'New entries are allowed again.',
      })
      await refreshAll()
    } catch (err) {
      toast.show({ tone: 'error', title: 'Kill-switch failed', body: err instanceof Error ? err.message : String(err) })
    } finally {
      setBusy(null)
    }
  }

  const refreshDiagnostics = async () => {
    setBusy('refresh-diag')
    try {
      const res = await postJSON<{ ok: boolean; error?: string }>('/api/strategy-diagnostics/refresh')
      if (res.ok) {
        toast.show({ tone: 'success', title: 'Strategy snapshot refreshed', body: 'Updated from closed H1 bars (read-only clientId 51).' })
      } else {
        toast.show({ tone: 'error', title: 'Refresh failed', body: res.error ?? 'Could not refresh snapshot.' })
      }
      await refreshStatus()
    } catch (err) {
      toast.show({ tone: 'error', title: 'Refresh failed', body: err instanceof Error ? err.message : String(err) })
    } finally {
      setBusy(null)
    }
  }

  const openFlatten = async () => {
    setFlattenOpen(true)
    setFlattenPreview(null)
    setFlattenConfirm('')
    setFlattenResult(null)
    setFlattenLoading(true)
    try {
      setFlattenPreview(await getJSON<FlattenPreview>('/api/bot/flatten-preview'))
    } catch (err) {
      setFlattenPreview({ ok: false, error: err instanceof Error ? err.message : String(err) })
    } finally {
      setFlattenLoading(false)
    }
  }

  const runFlatten = async () => {
    if (flattenConfirm !== 'FLATTEN_GLD') return
    setBusy('flatten')
    try {
      const res = await postJSON<FlattenResult>('/api/bot/flatten', { confirm: flattenConfirm })
      setFlattenResult(res)
      toast.show({
        tone: res.ok ? 'success' : 'error',
        title: res.ok ? `Flatten ${res.status ?? 'complete'}` : 'Flatten failed',
        body: res.ok ? 'GLD only on U3314869.' : 'Read the script output in the dialog.',
      })
      await refreshAll()
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      setFlattenResult({ ok: false, error: msg, output: '' })
      toast.show({ tone: 'error', title: 'Flatten failed', body: msg })
    } finally {
      setBusy(null)
    }
  }

  const live = analytics?.live
  const sim = analytics?.simulation
  const bench = analytics?.benchmarks
  const simPeriod = replayPeriod(bench?.gld.start, bench?.gld.end)
  const combined = sim && sim.available ? sim.strategies.Combined : null
  const s0 = status?.positions.S0
  const s1 = status?.positions.S1

  const kpiNet = live?.net_pnl ?? 0
  const kpiRealized = live?.realized_pnl ?? 0
  const kpiUnrealized = live?.unrealized_pnl ?? 0
  const feesIncomplete = live?.commission_complete === false
  const kpiTarget = status?.target_net ?? 0
  const ibkrNow = status?.latest_audit?.current_ibkr_qty ?? null

  const markPrice = useMemo(() => {
    const auditClose = Number(status?.latest_audit?.close)
    if (Number.isFinite(auditClose) && auditClose > 0) return auditClose
    if (live?.last_price !== null && live?.last_price !== undefined && Number.isFinite(live.last_price)) {
      return live.last_price
    }
    return null
  }, [status?.latest_audit?.close, live?.last_price])

  const chartSeries = useMemo<ChartSeries[]>(() => {
    if (chartView === 'Simulation' && sim && sim.available) {
      const colors = {
        Combined: SERIES_COLORS.combined,
        S0: SERIES_COLORS.s0,
        S1: SERIES_COLORS.s1,
      } as const
      return (['Combined', 'S0', 'S1'] as const).map((name) => ({
        name,
        color: colors[name],
        points: sim.strategies[name].equity_curve.map((p) => ({ t: p.t, v: p.equity })),
      }))
    }
    if (chartView === '% Return') {
      const out: ChartSeries[] = []
      if (live && live.equity_curve.length > 0) {
        out.push({
          name: 'Live',
          color: SERIES_COLORS.live,
          points: live.equity_curve.map((p) => ({ t: p.t, v: (p.equity / RETURN_BASE_USD) * 100 })),
        })
      }
      if (sim && sim.available) {
        out.push({
          name: 'Sim. · Combined',
          color: SERIES_COLORS.combined,
          points: sim.strategies.Combined.equity_curve.map((p) => ({ t: p.t, v: (p.equity / RETURN_BASE_USD) * 100 })),
        })
      }
      if (bench?.gld.available) {
        out.push({
          name: 'GLD',
          color: SERIES_COLORS.gld,
          dashed: true,
          points: (bench.gld.series ?? []).map(([t, v]) => ({ t, v })),
        })
      }
      if (bench?.spy.available) {
        out.push({
          name: 'SPY',
          color: SERIES_COLORS.spy,
          dashed: true,
          points: (bench.spy.series ?? []).map(([t, v]) => ({ t, v })),
        })
      }
      return out
    }
    if (chartView === 'Benchmarks' && bench) {
      return [
        { name: 'GLD buy & hold', color: SERIES_COLORS.gld, points: (bench.gld.series ?? []).map(([t, v]) => ({ t, v })) },
        { name: 'SPY buy & hold', color: SERIES_COLORS.spy, points: (bench.spy.series ?? []).map(([t, v]) => ({ t, v })) },
      ]
    }
    if (chartView === 'Live' && live) {
      const out: ChartSeries[] = [
        { name: 'Live equity', color: SERIES_COLORS.live, points: live.equity_curve.map((p) => ({ t: p.t, v: p.equity })) },
      ]
      if (sim && sim.available && sim.live_window?.strategies.Combined?.length) {
        out.push({
          name: 'Sim. (live window)',
          color: SERIES_COLORS.combined,
          dashed: true,
          points: sim.live_window.strategies.Combined.map((p) => ({ t: p.t, v: p.equity })),
        })
      }
      return out
    }
    return []
  }, [chartView, sim, bench, live])

  const isPctChart = chartView === 'Benchmarks' || chartView === '% Return'
  const chartFormat = isPctChart ? (v: number) => `${v > 0 ? '+' : ''}${v.toFixed(2)}%` : usd
  const chartTickFormat = isPctChart ? tickPct : tickUsd

  const positionColumns: Column<{ name: string } & Position>[] = [
    { key: 'name', label: 'Strategy', width: '80px', cell: (r) => <span className="font-mono text-[13px]">{r.name}</span> },
    { key: 'side', label: 'Side', width: '100px', cell: (r) => <PositionCell p={r} /> },
    { key: 'qty', label: 'Qty.', align: 'right', width: '60px', cell: (r) => r.qty || '—' },
    {
      key: 'avg_cost',
      label: 'Avg cost',
      title: 'Live fill cost when matched (includes entry commission), else strategy entry',
      align: 'right',
      width: '1fr',
      cell: (r) => usdPx(r.avg_cost ?? r.entry_price),
    },
    { key: 'sl', label: 'Stop loss', align: 'right', width: '1fr', cell: (r) => usdPx(r.sl_price) },
    { key: 'tp', label: 'Take profit', align: 'right', width: '1fr', cell: (r) => usdPx(r.tp_price) },
    {
      key: 'unrealized',
      label: 'Unrealized P&L',
      align: 'right',
      width: 'minmax(128px,1fr)',
      cell: (r) => {
        let pnl = r.unrealized_pnl
        if (pnl === null || pnl === undefined) {
          if (!r.qty || !r.side_int || r.entry_price === null || markPrice === null) return '—'
          pnl = (markPrice - r.entry_price) * r.qty * r.side_int
        }
        return <span className={cx(pnl < 0 && 'text-risk')}>{signedUsd(pnl)}</span>
      },
    },
  ]

  const fillColumns: Column<Record<string, string>>[] = [
    {
      key: 'timestamp_et',
      label: 'Time (IL)',
      width: 'minmax(120px,1.15fr)',
      sort: (r) => r.timestamp_et ?? '',
      cell: (r) => <span className="text-[12.5px]">{israelTime(r.timestamp_et)}</span>,
    },
    {
      key: 'side',
      label: 'Side',
      width: 'minmax(70px,0.65fr)',
      cell: (r) => {
        const n = Number(r.delta)
        if (!r.delta || !Number.isFinite(n) || n === 0) return '—'
        return <span className={cx('caps text-[12px]', n < 0 ? 'text-risk' : 'text-emerald-400')}>{n < 0 ? 'SELL' : 'BUY'}</span>
      },
    },
    {
      key: 'qty',
      label: 'Qty.',
      align: 'right',
      width: 'minmax(65px,0.55fr)',
      cell: (r) => {
        const n = Number(r.delta)
        return r.delta && Number.isFinite(n) ? Math.abs(Math.round(n)) : '—'
      },
    },
    {
      key: 'signal_bar_close',
      label: 'Signal Px',
      align: 'right',
      width: 'minmax(100px,0.9fr)',
      cell: (r) => usdPx(r.signal_bar_close),
    },
    {
      key: 'limit_price',
      label: 'Limit Px',
      align: 'right',
      width: 'minmax(100px,0.9fr)',
      cell: (r) => usdPx(r.limit_price),
    },
    {
      key: 'slippage_vs_close',
      label: 'Slip',
      title: 'Slip vs Signal Px (trader view: + improvement, − adverse)',
      align: 'right',
      width: 'minmax(84px,0.75fr)',
      cell: (r) => {
        const s = traderSlip(r.slippage_vs_close)
        return s === null ? '—' : <span className={slipTone(s)}>{slipText(s)}</span>
      },
    },
    { key: 'fill_price', label: 'Fill Px', align: 'right', width: 'minmax(100px,0.9fr)', cell: (r) => usdPx(r.fill_price) },
    { key: 'commission', label: 'Comm.', align: 'right', width: 'minmax(76px,0.7fr)', cell: (r) => usdPx(r.commission) },
    { key: 'status', label: 'Status', width: 'minmax(110px,1fr)', cell: (r) => fillStatus(r.status) },
    { key: 'mode', label: 'Mode', width: 'minmax(70px,0.7fr)', cell: (r) => <span className="caps text-[12px]">{r.mode || '—'}</span> },
  ]

  const auditColumns: Column<Record<string, string>>[] = [
    {
      key: 'timestamp_et',
      label: 'Time (IL)',
      width: '110px',
      sort: (r) => r.timestamp_et ?? '',
      cell: (r) => <span className="text-[12.5px]">{israelTime(r.timestamp_et)}</span>,
    },
    {
      key: 'bar_time_et',
      label: 'Bar (ET)',
      width: '110px',
      sort: (r) => r.bar_time_et ?? '',
      cell: (r) => <span className="text-[12.5px]">{timeOnly(r.bar_time_et)}</span>,
    },
    { key: 'close', label: 'Close', align: 'right', width: '84px', cell: (r) => usdPx(r.close) },
    { key: 'bid', label: 'Bid', align: 'right', width: '84px', cell: (r) => usdPx(r.bid) },
    { key: 'ask', label: 'Ask', align: 'right', width: '84px', cell: (r) => usdPx(r.ask) },
    { key: 'spread', label: 'Spread', align: 'right', width: '80px', cell: (r) => usdPx(r.spread, 2) },
    { key: 's0_signal', label: 'S0 sig.', align: 'right', width: '64px', cell: (r) => r.s0_signal ?? '—' },
    { key: 's1_signal', label: 'S1 sig.', align: 'right', width: '64px', cell: (r) => r.s1_signal ?? '—' },
    { key: 'target_net', label: 'Position', align: 'right', width: '68px', cell: (r) => r.target_net ?? '—' },
    { key: 'hypothetical_order', label: 'Order', width: 'minmax(180px,1fr)', cell: (r) => <span className="text-[12.5px] text-muted">{orderText(r.hypothetical_order)}</span> },
    { key: 'mode', label: 'Mode', width: '80px', cell: (r) => <span className="caps text-[12px]">{r.mode || '—'}</span> },
  ]

  const fillsDays = useMemo(
    () => Array.from(new Set((logs?.fills ?? []).map(auditDayOf).filter(Boolean))).sort().reverse(),
    [logs?.fills],
  )
  const selectedFillsDay = fillsDay && fillsDays.includes(fillsDay) ? fillsDay : (fillsDays[0] ?? '')
  const fillsDayRows = useMemo(
    () => (logs?.fills ?? []).filter((r) => auditDayOf(r) === selectedFillsDay),
    [logs?.fills, selectedFillsDay],
  )
  const auditDays = useMemo(
    () => Array.from(new Set((logs?.audit ?? []).map(auditDayOf).filter(Boolean))).sort().reverse(),
    [logs?.audit],
  )
  const selectedAuditDay = auditDay && auditDays.includes(auditDay) ? auditDay : (auditDays[0] ?? '')
  const auditDayRows = useMemo(
    () => (logs?.audit ?? []).filter((r) => auditDayOf(r) === selectedAuditDay),
    [logs?.audit, selectedAuditDay],
  )

  const latestAudit = status?.latest_audit
  const gldBid = usdPx(latestAudit?.bid)
  const gldAsk = usdPx(latestAudit?.ask)
  const gldSpread = usdPx(latestAudit?.spread, 2)

  return (
    <div className="flex min-h-dvh flex-col bg-bg text-fg">
      <a
        href="#main"
        className="caps pointer-events-none fixed top-3 left-3 z-[70] inline-flex min-h-10 -translate-y-16 items-center rounded-full bg-fg px-4 py-2.5 text-[11px] text-bg opacity-0 transition-[translate,opacity] focus-visible:pointer-events-auto focus-visible:translate-y-0 focus-visible:opacity-100"
      >
        Skip to content
      </a>
      <div className="mx-auto w-full max-w-[1304px] flex-1 px-4 pt-4 sm:px-8 sm:pt-5">
        <header className="flex animate-rise flex-wrap items-center justify-between gap-x-6 gap-y-4">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-6 gap-y-1.5">
            <h1 className="flex items-center gap-3 font-serif text-[30px] leading-none font-normal tracking-[-0.012em] sm:text-[34px]">
              <Activity className="size-[25px] translate-y-px" strokeWidth={1.6} aria-hidden="true" />
              GOLD-USD IBKR Bot
            </h1>
          </div>
          <div className="flex flex-wrap items-center gap-2.5">
            <StatusPill mode={status?.mode ?? 'stopped'} pid={status?.pid} />
            <MarketClock variant="inline" />
          </div>
        </header>

        {/* Live telemetry bar */}
        <section
          aria-label="Bot telemetry"
          className="caps tnum mt-4 flex animate-rise flex-wrap items-center gap-x-6 gap-y-2 border-t border-line pt-3 text-[11px] text-muted [animation-delay:40ms]"
        >
          <span
            title={
              status?.liveness
                ? `Last check ${clock(status.liveness.timestamp)} (${status.liveness.kind}) · Last H1 bar ${clock(status?.last_processed_bar_time)} · Cycle heartbeat ${clock(status?.heartbeat)}`
                : `Last H1 bar ${clock(status?.last_processed_bar_time)}`
            }
          >
            Alive check: <span className="text-fg">{localHM(status?.liveness?.timestamp)}</span>{' '}
            <span aria-hidden="true" className="text-faint">
              ·
            </span>{' '}
            {status?.running && status?.liveness?.connected === false ? (
              <span className="text-risk">TWS: reconnecting</span>
            ) : status?.running && status?.liveness ? (
              <>
                <span aria-hidden="true" className="mr-1 inline-block size-1.5 rounded-full bg-emerald-400 align-middle" />
                TWS: OK
              </>
            ) : (
              <span className="text-faint">TWS: —</span>
            )}
          </span>
          <span>
            BID: <span className="text-fg">{gldBid}</span> / ASK: <span className="text-fg">{gldAsk}</span>{' '}
            <span className="text-faint">·</span> SPREAD: <span className="text-fg">{gldSpread}</span>
          </span>
        </section>

        <main id="main" className="pb-16">
          {/* Control bar */}
          <section
            aria-label="Bot controls"
            className="mt-3 flex animate-rise flex-wrap items-center gap-2.5 border-y border-line py-4 [animation-delay:60ms]"
          >
            <Pill
              variant="solid"
              icon={<Play strokeWidth={1.75} />}
              disabled={busy !== null || (status?.running ?? false)}
              loading={busy === 'start-live'}
              onClick={() => void startBot('live')}
            >
              Start Live (Preflight Gated)
            </Pill>
            <Pill
              variant="outline"
              icon={<Play strokeWidth={1.75} />}
              disabled={busy !== null || (status?.running ?? false)}
              loading={busy === 'start-dry'}
              onClick={() => void startBot('dry-run')}
            >
              Start Dry-Run
            </Pill>
            <Pill
              variant={status?.running && busy === null ? 'danger' : 'ghost'}
              icon={<Square strokeWidth={1.75} />}
              disabled={busy !== null || !(status?.running ?? false)}
              loading={busy === 'stop'}
              onClick={() => void stopBot()}
            >
              Stop Bot
            </Pill>
            <Pill
              variant={status?.kill_switch ? 'solid' : 'outline'}
              icon={<OctagonAlert strokeWidth={1.75} />}
              disabled={busy !== null}
              loading={busy === 'kill'}
              onClick={() => void toggleKillSwitch()}
            >
              {status?.kill_switch ? 'Resume Entries (KILL_SWITCH)' : 'Pause Entries (KILL_SWITCH)'}
            </Pill>
            <Pill
              variant="danger"
              icon={<TriangleAlert strokeWidth={1.75} />}
              disabled={busy !== null}
              onClick={() => void openFlatten()}
            >
              Flatten GLD Only
            </Pill>
          </section>

          {/* KPI strip */}
          <section
            aria-label="Key metrics"
            className="grid grid-cols-2 border-b-2 border-rule sm:grid-cols-5 [&>*]:border-line [&>*:nth-child(odd)]:border-r sm:[&>*:not(:last-child)]:border-r"
          >
            <Kpi
              className="border-b border-line sm:border-b-0"
              label="Net live P&L"
              value={kpiNet}
              format={moneyValue}
              note={`FILLS: ${live?.fill_count ?? 0} · COMM: ${usd(live?.commissions ?? 0)}${feesIncomplete ? ' (PARTIAL)' : ''}`}
              alert={kpiNet < 0}
              delay={80}
            />
            <Kpi
              className="border-b border-line sm:border-b-0"
              label="Realized P&L"
              value={kpiRealized}
              format={moneyValue}
              note={`CLOSED: ${live?.closed_trades ?? 0}${feesIncomplete ? ' · FEES INCOMPLETE' : ''}`}
              alert={kpiRealized < 0}
              delay={140}
            />
            <Kpi
              className="border-b border-line sm:border-b-0"
              label="Unrealized P&L"
              value={kpiUnrealized}
              format={moneyValue}
              note={live && live.open_qty ? `OPEN: ${live.open_qty} @ ${usdPx(live.avg_cost)}${feesIncomplete ? ' (EST.)' : ''}` : 'FLAT'}
              alert={kpiUnrealized < 0}
              delay={200}
            />
            <Kpi
              label="Position"
              value={kpiTarget}
              format={(n) => `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(Math.round(n))}`}
              note={`IBKR: ${ibkrNow === null || ibkrNow === undefined ? '—' : ibkrNow}`}
              alert={ibkrNow !== null && ibkrNow !== undefined && Number(ibkrNow) !== kpiTarget}
              delay={260}
            />
            <Kpi
              label="Sim. baseline · Combined"
              value={combined?.summary.net_pnl ?? 0}
              format={moneyValue}
              note={combined ? `TRADES: ${combined.summary.trades} · PF: ${pfStr(combined.summary)}` : 'NO REPLAY DATA'}
              alert={(combined?.summary.net_pnl ?? 0) < 0}
              delay={320}
            />
          </section>

          {/* Central chart panel */}
          <div className="mt-8 sm:mt-10">
            <Panel
              id="performance"
              title="Performance"
              meta={
                chartView === 'Benchmarks' && bench?.gld.available
                  ? `${bench.gld.start ? fmtStamp(bench.gld.start) : ''} → ${bench.gld.end ? fmtStamp(bench.gld.end) : ''}`
                  : chartView === '% Return'
                    ? `normalized % return ($${(RETURN_BASE_USD / 1000).toFixed(0)}k base)`
                    : chartView === 'Live'
                      ? `live fills only${feesIncomplete ? ' · fees incomplete' : ''}`
                      : sim && sim.available
                        ? `${sim.bars} H1 bars`
                        : ''
              }
              actions={
                <TextTabs
                  label="Chart view"
                  options={['Simulation', '% Return', 'Benchmarks', 'Live'] as const}
                  value={chartView}
                  onChange={setChartView}
                />
              }
            >
              <div className="mt-6">
                <LineChart
                  series={chartSeries}
                  format={chartFormat}
                  tickFormat={chartTickFormat}
                  label={`${chartView} chart`}
                />
              </div>
              <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1.5">
                {chartSeries.map((s) => (
                  <span key={s.name} className="caps inline-flex items-center gap-2 text-[12px] text-muted">
                    <span
                      aria-hidden="true"
                      className={cx('h-[2px] w-3.5 rounded-full', s.dashed && 'border-b border-dashed bg-transparent')}
                      style={s.dashed ? { borderColor: s.color } : { background: s.color }}
                    />
                    {s.name}
                  </span>
                ))}
                {(chartView === 'Benchmarks' || chartView === '% Return') && (
                  <span className="caps tnum ml-auto text-[12px] text-muted">
                    GLD: {pctStr(bench?.gld.pct_return)} · SPY: {bench?.spy.available ? pctStr(bench?.spy.pct_return) : 'offline'}
                  </span>
                )}
              </div>
              {chartView === 'Live' && live && live.fill_count > 0 && (
                <p className="caps tnum mt-4 border-t border-line pt-3 text-[12px] text-muted">
                  EXECUTION: AVG. SLIP:{' '}
                  {live.avg_slippage === null ? (
                    '—'
                  ) : (
                    <span className={slipTone(-live.avg_slippage)}>{slipText(-live.avg_slippage)}</span>
                  )}{' '}
                  <span className="text-faint">·</span> AVG. SPREAD:{' '}
                  {live.avg_spread === null ? '—' : `$${live.avg_spread.toFixed(2)}`}{' '}
                  <span className="text-faint">·</span> IBKR COMM.: {usd(live.commissions)}
                  {feesIncomplete ? ' (INCOMPLETE)' : ''}
                </p>
              )}

              <div className="mt-8 grid gap-x-10 gap-y-6 border-t border-line pt-6 lg:grid-cols-2">
                <div>
                  <h3 className="caps text-[12px] text-muted">
                    {sim && sim.available && simPeriod
                      ? `Simulation · ${simPeriod} replay on 1H GLD`
                      : 'Simulation · replay on GLD H1'}
                  </h3>
                  {sim && sim.available ? (
                    <div className="mt-3 grid grid-cols-[80px_repeat(5,1fr)] gap-x-3 gap-y-2 font-mono text-[13px]">
                      <span className="caps text-[11.5px] text-muted">Strat.</span>
                      <span className="caps text-right text-[11.5px] text-muted">Trades</span>
                      <span className="caps text-right text-[11.5px] text-muted">Win</span>
                      <span className="caps text-right text-[11.5px] text-muted">PF</span>
                      <span className="caps text-right text-[11.5px] text-muted">Max DD</span>
                      <span className="caps text-right text-[11.5px] text-muted">Net</span>
                      {(['S0', 'S1', 'Combined'] as const).map((name) => {
                        const sum = sim.strategies[name].summary
                        return (
                          <div key={name} className="contents tnum border-t border-line-soft pt-2">
                            <span className="pt-2 text-[12px]">{name}</span>
                            <span className="pt-2 text-right">{sum.trades}</span>
                            <span className="pt-2 text-right">{(sum.win_rate * 100).toFixed(1)}%</span>
                            <span className="pt-2 text-right">{pfStr(sum)}</span>
                            <span className="pt-2 text-right">{usd(sum.max_dd)}</span>
                            <span className={cx('pt-2 text-right', sum.net_pnl < 0 && 'text-risk')}>{signedUsd(sum.net_pnl)}</span>
                          </div>
                        )
                      })}
                    </div>
                  ) : (
                    <p className="mt-3 text-[13px] text-muted">Replay data is not available.</p>
                  )}
                </div>
                <div>
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <h3 className="caps text-[12px] text-muted">Market benchmarks · buy &amp; hold</h3>
                    {bench?.gld.available && bench.gld.start && bench.gld.end && (
                      <span className="caps tnum text-[11.5px] text-muted">
                        {bench.gld.start.slice(0, 10)} → {bench.gld.end.slice(0, 10)}
                      </span>
                    )}
                  </div>
                  <div className="mt-3 grid grid-cols-[120px_1fr_1fr] gap-x-3 gap-y-2 font-mono text-[13px]">
                    <span className="caps text-[11.5px] text-muted">Symbol</span>
                    <span className="caps text-right text-[11.5px] text-muted">Return</span>
                    <span className="caps text-right text-[11.5px] text-muted">Source</span>
                    <span>S&amp;P 500 · SPY</span>
                    <span className={cx('tnum text-right', (bench?.spy.pct_return ?? 0) < 0 && 'text-risk')}>
                      {bench?.spy.available ? pctStr(bench.spy.pct_return) : 'unavailable'}
                    </span>
                    <span className="text-right text-[12px] text-muted">{bench?.spy.available ? (bench.spy.from_cache ? 'cache' : 'yahoo') : 'offline'}</span>
                    <span>Gold · GLD</span>
                    <span className={cx('tnum text-right', (bench?.gld.pct_return ?? 0) < 0 && 'text-risk')}>
                      {bench?.gld.available ? pctStr(bench.gld.pct_return) : 'unavailable'}
                    </span>
                    <span className="text-right text-[12px] text-muted">H1 cache</span>
                  </div>
                </div>
              </div>
            </Panel>
          </div>

          {/* Positions */}
          <div className="mt-8 sm:mt-10">
            <Panel
              id="positions"
              title="Open positions"
              meta={`NET POSITION: ${kpiTarget > 0 ? '+' : ''}${kpiTarget}`}
            >
              <div className="mt-6">
                <DataTable
                  label="Open positions"
                  columns={positionColumns}
                  rows={
                    s0 && s1
                      ? [
                          { name: 'S0', ...s0 },
                          { name: 'S1', ...s1 },
                        ]
                      : []
                  }
                  rowKey={(r) => r.name}
                  minWidth={580}
                  enterDelay={0}
                />
              </div>
            </Panel>
          </div>

          {/* Strategy conditions */}
          <div className="mt-8 sm:mt-10">
            <StrategyConditions
              diagnostics={status?.diagnostics}
              refreshing={busy === 'refresh-diag'}
              onRefresh={() => void refreshDiagnostics()}
            />
          </div>

          {/* Activity */}
          <div className="mt-8 sm:mt-10">
            <Panel
              id="activity"
              title="Activity"
              meta={logTab === 'Daemon log' ? logs?.daemon.file ?? 'no log' : logTab === 'Fills' ? `Showing ${fillsDayRows.length} / ${logs?.fills.length ?? 0} Rows` : `Showing ${auditDayRows.length} / ${logs?.audit.length ?? 0} Rows`}
            >
              <div className="mt-4">
                <TextTabs variant="caps" label="Activity view" options={['Fills', 'Audit', 'Daemon log'] as const} value={logTab} onChange={setLogTab} />
              </div>
              <div className="mt-5">
                {logTab === 'Fills' && (
                  <>
                    <DayPager days={fillsDays} selected={selectedFillsDay} onChange={setFillsDay} />
                    <DataTable
                      label="Fills, selected ET day"
                      columns={fillColumns}
                      rows={fillsDayRows}
                      defaultSort={{ key: 'timestamp_et', dir: -1 }}
                      rowKey={(r) => `${r.timestamp_et}-${r.delta}-${r.fill_price}`}
                      minWidth={1080}
                      enterDelay={0}
                      empty={<p className="py-8 text-center font-mono text-[13px] text-muted">No fills logged yet.</p>}
                    />
                  </>
                )}
                {logTab === 'Audit' && (
                  <>
                    <DayPager days={auditDays} selected={selectedAuditDay} onChange={setAuditDay} />
                    <DataTable
                      label="Audit log, selected ET day"
                      columns={auditColumns}
                      rows={auditDayRows}
                      defaultSort={{ key: 'timestamp_et', dir: -1 }}
                      rowKey={(r) => `${r.timestamp_et}-${r.bar_time_et}`}
                      minWidth={1180}
                      enterDelay={0}
                      empty={<p className="py-8 text-center font-mono text-[13px] text-muted">No audit rows yet.</p>}
                    />
                  </>
                )}
                {logTab === 'Daemon log' && (
                  <pre className="scroll-thin max-h-[380px] overflow-auto rounded-[3px] border border-line-soft bg-bg/60 p-4 font-mono text-[12px] leading-relaxed whitespace-pre-wrap text-muted">
                    {logs?.daemon.lines.length ? logs.daemon.lines.join('\n') : 'No daemon log output yet.'}
                  </pre>
                )}
              </div>
            </Panel>
          </div>

          <footer className="caps mt-12 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-5 text-[11.5px] text-faint">
            <span>Localhost only · 127.0.0.1:8765</span>
            <span>GLD / U3314869 · on-demand IBKR calls use clientId 51</span>
          </footer>
        </main>
      </div>

      <MarketClock variant="gutter" />

      {/* Preflight modal */}
      <Overlay open={preflight !== null} onClose={() => setPreflight(null)} label="Preflight result" kind="modal">
        <div className="p-6 sm:p-8">
          <h2 className="font-serif text-[24px] leading-none">Live preflight failed</h2>
          <p className="mt-2 text-[13px] text-muted">Fix the failing gates. The live bot did not start.</p>
          <ul className="mt-5 space-y-2.5">
            {preflight?.checks.map((c) => (
              <li key={c.name} className="border-t border-line pt-2.5 font-mono text-[12.5px]">
                <div className="flex items-center gap-2">
                  <span className={cx('caps text-[11.5px]', c.ok ? 'text-muted' : 'text-risk')}>{c.ok ? 'PASS' : 'FAIL'}</span>
                  <span>{c.name}</span>
                </div>
                <div className="mt-1 break-words text-muted">{c.detail}</div>
              </li>
            ))}
          </ul>
          {preflight?.failing && preflight.failing.length > 0 && (
            <p className="caps mt-5 text-[12px] text-risk">Failing: {preflight.failing.join(', ')}</p>
          )}
          <div className="mt-6 flex justify-end">
            <Pill variant="solid" onClick={() => setPreflight(null)}>
              Close
            </Pill>
          </div>
        </div>
      </Overlay>

      {/* Flatten modal */}
      <Overlay open={flattenOpen} onClose={() => setFlattenOpen(false)} label="Flatten GLD only" kind="modal">
        <div className="p-6 sm:p-8">
          <h2 className="font-serif text-[24px] leading-none">Flatten GLD only</h2>
          <p className="mt-2 text-[13px] text-muted">
            Sends a guarded marketable limit for GLD on account U3314869 only. No other symbol is touched.
          </p>

          <div className="mt-5 rounded-[3px] border border-line bg-bg/40 p-4 font-mono text-[13px]">
            {flattenLoading ? (
              <span className="inline-flex items-center gap-2 text-muted">
                <Spinner label="Loading preview" /> Reading GLD position on U3314869…
              </span>
            ) : flattenPreview ? (
              flattenPreview.ok ? (
                <div className="grid grid-cols-[130px_1fr] gap-y-2">
                  <span className="caps text-[11.5px] text-muted">GLD position</span>
                  <span className="tnum">{flattenPreview.position_qty ?? '—'} shares</span>
                  <span className="caps text-[11.5px] text-muted">Planned action</span>
                  <span className={cx(flattenPreview.shares ? 'text-risk' : '')}>{flattenPreview.plan ?? 'No order needed'}</span>
                  {flattenPreview.quote && (
                    <>
                      <span className="caps text-[11.5px] text-muted">Quote</span>
                      <span className="tnum text-muted">
                        BID: {usdPx(flattenPreview.quote.bid)} / ASK: {usdPx(flattenPreview.quote.ask)}
                        {flattenPreview.quote.is_delayed ? ' · delayed' : ''}
                      </span>
                    </>
                  )}
                </div>
              ) : (
                <span className="text-risk">Preview failed: {flattenPreview.error ?? 'unknown error'}</span>
              )
            ) : null}
          </div>

          {flattenPreview && !flattenPreview.already_flat && (
            <>
              <label className="caps mt-5 block text-[12px] text-muted" htmlFor="flatten-confirm">
                Type FLATTEN_GLD to confirm
              </label>
              <input
                id="flatten-confirm"
                value={flattenConfirm}
                onChange={(e) => setFlattenConfirm(e.target.value)}
                autoComplete="off"
                spellCheck={false}
                placeholder="FLATTEN_GLD"
                className="mt-2 h-11 w-full rounded-[3px] border border-line bg-bg px-3 font-mono text-[14px] tracking-[0.08em] text-fg outline-none placeholder:text-faint focus-visible:border-risk"
              />
            </>
          )}

          {flattenResult && (
            <div className="mt-5">
              <p className={cx('caps text-[12px]', flattenResult.ok ? 'text-fg' : 'text-risk')}>
                {flattenResult.ok ? `Flatten result: ${flattenResult.status ?? 'done'}` : `Flatten failed${flattenResult.error ? `: ${flattenResult.error}` : ''}`}
              </p>
              {flattenResult.output && (
                <pre className="scroll-thin mt-2 max-h-[180px] overflow-auto rounded-[3px] border border-line-soft bg-bg/60 p-3 font-mono text-[11.5px] whitespace-pre-wrap text-muted">
                  {flattenResult.output}
                </pre>
              )}
            </div>
          )}

          <div className="mt-6 flex flex-wrap items-center justify-end gap-2.5">
            <Pill variant="ghost" onClick={() => setFlattenOpen(false)}>
              Cancel
            </Pill>
            <Pill
              variant="danger"
              loading={busy === 'flatten'}
              disabled={busy !== null || !flattenPreview?.ok || !flattenPreview.shares || flattenConfirm !== 'FLATTEN_GLD'}
              onClick={() => void runFlatten()}
            >
              Flatten GLD Only
            </Pill>
          </div>
        </div>
      </Overlay>
    </div>
  )
}

export function App() {
  return (
    <ToastProvider>
      <Dashboard />
    </ToastProvider>
  )
}
