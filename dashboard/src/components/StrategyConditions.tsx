import { Check, Minus, RefreshCw, X } from 'lucide-react'

import type {
  DiagnosticMetric,
  DirectionReadiness,
  EntryGate,
  StrategyDiagnosticCard,
  StrategyDiagnostics,
} from '../lib/api'
import { cx } from '../lib/cx'
import { Badge, BADGE_TONES, type BadgeTone } from './Badge'
import { Panel } from './Panel'
import { Pill } from './Pill'

type StrategyConditionsProps = {
  diagnostics?: StrategyDiagnostics
  refreshing: boolean
  onRefresh: () => void
}

const fmtSigned = (v: number | null | undefined, unit: '$' | '%', digits = 2) => {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  const sign = v > 0 ? '+' : v < 0 ? '−' : ''
  const abs = Math.abs(v).toFixed(digits)
  return unit === '$' ? `${sign}$${abs}` : `${sign}${abs}%`
}

const fmtPrice = (v: number | null | undefined, digits = 2) => {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  return `$${v.toFixed(digits)}`
}

const barStamp = (iso: string | null | undefined) => {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.replace('T', ' ').slice(0, 16)
  const local = d.toLocaleTimeString('en-GB', {
    timeZone: 'Asia/Jerusalem',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  })
  const et = iso.replace('T', ' ').slice(0, 16)
  return `${et} ET (${local} IL)`
}

function positionLabel(card: StrategyDiagnosticCard) {
  if (card.position_side === 'FLAT' || card.position_qty === 0) return 'FLAT'
  return `${card.position_side} ${card.position_qty}`
}

function actionRole(dir: 'LONG' | 'SHORT', positionSide: StrategyDiagnosticCard['position_side']) {
  if (positionSide === 'FLAT') return 'ENTRY' as const
  if (positionSide === dir) return 'IN POSITION' as const
  return 'REVERSAL' as const
}

function DirectionRow({
  dir,
  data,
  positionSide,
  allGatesOk,
  blockingGates,
  unknownGates,
}: {
  dir: 'LONG' | 'SHORT'
  data?: DirectionReadiness
  positionSide: StrategyDiagnosticCard['position_side']
  allGatesOk: boolean
  blockingGates: string[]
  unknownGates: string[]
}) {
  const role = actionRole(dir, positionSide)
  const met = data?.met ?? 0
  const total = data?.total ?? 2
  const ready = data?.ready ?? false
  const missing = data?.missing ?? []

  const firstUnmet = data?.conditions.find((c) => !c.met)
  let statusLine = 'Waiting for snapshot'
  if (data) {
    if (ready && allGatesOk) {
      statusLine = 'All indicator & gate conditions met'
    } else if (ready && blockingGates.length > 0) {
      statusLine = `Signal ready · Blocked by ${blockingGates.join(', ')}`
    } else if (ready && unknownGates.length > 0) {
      statusLine = `Signal ready · Unverified gates: ${unknownGates.join(', ')}`
    } else if (missing.length === 1 && firstUnmet) {
      statusLine = `Missing: ${firstUnmet.label} — ${firstUnmet.detail}`
    } else if (missing.length > 0) {
      statusLine = `Missing: ${missing.join(' · ')}`
    }
  }

  return (
    <div
      className={cx(
        'flex flex-col gap-1.5 rounded-[3px] border px-3.5 py-2.5 transition-colors',
        ready
          ? 'border-emerald-400/50 bg-emerald-400/[0.06]'
          : role === 'REVERSAL'
            ? 'border-line bg-bg/55'
            : 'border-line-soft bg-bg/35',
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <div className="flex items-center gap-2">
          <span
            aria-hidden="true"
            className={cx(
              'inline-flex size-4 items-center justify-center rounded-full border',
              ready
                ? 'border-emerald-400/70 bg-emerald-400/15 text-emerald-300'
                : 'border-line text-muted',
            )}
          >
            {ready ? <Check className="size-2.5" strokeWidth={2.5} /> : <Minus className="size-2.5" strokeWidth={2} />}
          </span>
          <span className={cx('caps text-[11.5px] font-medium', dir === 'LONG' ? 'text-emerald-300' : 'text-risk')}>
            {dir}
          </span>
          <Badge
            tone={role === 'REVERSAL' ? 'warning' : role === 'IN POSITION' ? 'neutral' : 'muted'}
          >
            {role}
          </Badge>
        </div>
        <span
          className={cx(
            'tnum font-mono text-[12px] font-medium',
            ready ? 'text-emerald-300' : met > 0 ? 'text-fg' : 'text-muted',
          )}
        >
          {met}/{total}
        </span>
      </div>
      <p className="font-mono text-[11.5px] leading-snug text-muted">{statusLine}</p>
    </div>
  )
}

function StreakTrack({
  direction,
  count,
  required,
  warmup,
}: {
  direction: 'up' | 'down'
  count: number
  required: number
  warmup?: boolean
}) {
  const filled = warmup ? 0 : Math.min(count, required)
  const met = !warmup && count >= required
  const isUp = direction === 'up'
  return (
    <div className="flex items-center gap-2">
      <span
        className={cx(
          'tnum w-[56px] shrink-0 font-mono text-[11.5px]',
          met ? (isUp ? 'text-emerald-300' : 'text-risk') : 'text-muted',
        )}
      >
        {isUp ? '↑' : '↓'} {filled}/{required}
      </span>
      <div
        className="flex flex-1 items-center gap-1"
        role="img"
        aria-label={`${isUp ? 'Rising' : 'Falling'} ${filled} of ${required} consecutive bars`}
      >
        {Array.from({ length: required }).map((_, idx) => (
          <span
            key={idx}
            className={cx(
              'h-1.5 flex-1 rounded-full transition-colors',
              idx < filled ? (isUp ? 'bg-emerald-400' : 'bg-risk') : 'bg-line',
            )}
          />
        ))}
      </div>
      {!warmup && count > required ? (
        <span className="tnum shrink-0 font-mono text-[10.5px] text-faint">({count})</span>
      ) : null}
    </div>
  )
}

function MetricRow({ metric }: { metric: DiagnosticMetric }) {
  if (metric.kind === 'distance') {
    const val = metric.value
    const badge: { text: string; tone: BadgeTone } =
      metric.crossed === 'up'
        ? { text: 'CROSSED ↑', tone: 'positive' }
        : metric.crossed === 'down'
          ? { text: 'CROSSED ↓', tone: 'negative' }
          : val === null
            ? { text: 'WARMUP', tone: 'muted' }
            : val > metric.target
              ? { text: metric.unit === '$' ? 'ABOVE 0' : 'ABOVE 0%', tone: 'positive' }
              : val < metric.target
                ? { text: metric.unit === '$' ? 'BELOW 0' : 'BELOW 0%', tone: 'negative' }
                : { text: 'AT 0', tone: 'neutral' }
    return (
      <div className="grid grid-cols-1 gap-x-4 gap-y-2 border-t border-line-soft py-3 sm:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0">
          <div className="font-mono text-[12.5px] text-fg">{metric.label}</div>
          <div className="mt-0.5 font-mono text-[11px] text-faint">{metric.sublabel}</div>
          {metric.components ? (
            <div className="tnum mt-1 font-mono text-[11px] text-muted">
              {Object.entries(metric.components)
                .map(([k, v]) => `${k}: ${fmtPrice(v)}`)
                .join(' · ')}
            </div>
          ) : null}
        </div>
        <div className="flex flex-col items-start gap-1 sm:items-end">
          <div className="flex items-center gap-2">
            <span className="tnum font-mono text-[14px] font-medium text-fg">{fmtSigned(val, metric.unit)}</span>
            <Badge tone={badge.tone}>{badge.text}</Badge>
          </div>
          <span className="tnum font-mono text-[11px] text-muted">
            Prev: {fmtSigned(metric.prev_value, metric.unit)} · Target: {metric.unit === '$' ? '$0.00' : '0.00%'}
          </span>
        </div>
      </div>
    )
  }

  if (metric.kind === 'streak') {
    return (
      <div className="grid grid-cols-1 gap-x-4 gap-y-2 border-t border-line-soft py-3 sm:grid-cols-[minmax(0,1fr)_minmax(150px,190px)]">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[12.5px] text-fg">{metric.label}</span>
            {metric.warmup ? <Badge tone="muted">WARMUP</Badge> : null}
          </div>
          <div className="mt-0.5 font-mono text-[11px] text-faint">{metric.sublabel}</div>
          <div className="tnum mt-1 font-mono text-[11px] text-muted">
            Now: {fmtPrice(metric.value)} · Prev: {fmtPrice(metric.prev_value)}
          </div>
        </div>
        <div className="flex flex-col justify-center gap-1.5">
          <StreakTrack direction="up" count={metric.rising} required={metric.required} warmup={metric.warmup} />
          <StreakTrack direction="down" count={metric.falling} required={metric.required} warmup={metric.warmup} />
        </div>
      </div>
    )
  }

  return (
    <div className="grid grid-cols-1 gap-x-4 gap-y-2 border-t border-line-soft py-3 sm:grid-cols-[minmax(0,1fr)_auto]">
      <div className="min-w-0">
        <div className="font-mono text-[12.5px] text-fg">{metric.label}</div>
        <div className="mt-0.5 font-mono text-[11px] text-faint">{metric.sublabel}</div>
      </div>
      <div className="flex flex-col items-start gap-1 sm:items-end">
        <div className="flex items-center gap-2">
          <span className="tnum font-mono text-[14px] font-medium text-fg">{fmtPrice(metric.value)}</span>
          <Badge tone={metric.valid ? 'positive' : 'muted'}>
            {metric.valid ? 'VALID' : 'WARMUP'}
          </Badge>
        </div>
        <span className="tnum font-mono text-[11px] text-muted">
          SL: ±{fmtPrice(metric.sl_dist)} · TP: ±{fmtPrice(metric.tp_dist)}
        </span>
      </div>
    </div>
  )
}

function GateChip({ gate }: { gate: EntryGate }) {
  const Icon = gate.ok === true ? Check : gate.ok === false ? X : Minus
  const tone: BadgeTone = gate.ok === true ? 'positive' : gate.ok === false ? 'negative' : 'muted'
  return (
    <span
      title={`${gate.label}: ${gate.detail}`}
      className={cx(
        'tnum inline-flex h-[26px] w-full min-w-0 items-center justify-start gap-1.5 rounded-full border px-2.5 font-mono text-[10.5px] leading-none',
        BADGE_TONES[tone].surface,
      )}
    >
      <Icon className="size-3 shrink-0" strokeWidth={2.2} aria-hidden="true" />
      <span className="shrink-0 font-medium">{gate.label}:</span>
      <span className="truncate opacity-85">{gate.detail}</span>
    </span>
  )
}

function WindowPill({ strategy, gate }: { strategy: 'S0' | 'S1'; gate?: EntryGate }) {
  if (!gate) return null
  const active = gate.ok === true
  const isWeekend = gate.detail === 'Weekend'
  const label = active ? gate.detail : isWeekend ? 'WEEKEND' : 'SLEEPING'
  const title =
    strategy === 'S1'
      ? 'All GLD session hours Mon–Fri (Friday cutoff 13:00 ET; closed weekends)'
      : 'Active Mon–Fri 03:00–17:00 ET (Friday cutoff 13:00 ET; closed weekends)'
  return (
    <Badge tone={active ? 'positive' : 'negative'} dot title={title}>
      {label}
    </Badge>
  )
}

function StrategyCard({
  card,
  available,
  subgridCol,
}: {
  card: StrategyDiagnosticCard
  available: boolean
  subgridCol?: 1 | 2
}) {
  const title = card.strategy === 'S0' ? 'S0 · SMA Trend' : 'S1 · KAMA + ROC'
  const posText = positionLabel(card)
  const signalText =
    card.signal === 1 ? 'SIGNAL: LONG' : card.signal === -1 ? 'SIGNAL: SHORT' : 'SIGNAL: NONE'
  const windowGate = card.gates.find((g) => g.id === 'window')
  const footerGates = card.gates.filter((g) => g.id !== 'window')
  const unknownGates = card.unknown_gates ?? []
  const gateSummary = card.all_gates_ok
    ? '· all clear'
    : card.blocking_gates.length > 0
      ? `· blocked: ${card.blocking_gates.join(', ')}`
      : `· unverified: ${unknownGates.join(', ')}`
  const metrics = available && card.metrics ? card.metrics : []
  const useSubgrid = subgridCol !== undefined && metrics.length === 3

  return (
    <article
      className={cx(
        'rounded-[3px] border border-line bg-bg/40 p-4 sm:p-5',
        useSubgrid
          ? cx(
              'grid gap-y-0 lg:row-start-1 lg:row-span-7 lg:grid-rows-subgrid',
              subgridCol === 1 ? 'lg:col-start-1' : 'lg:col-start-2',
            )
          : 'flex flex-col justify-between gap-4',
      )}
    >
      <header
        className={cx(
          'flex flex-col gap-1.5',
          useSubgrid && 'self-start pb-4',
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
          <h3 className="font-serif text-[20px] leading-none font-normal text-fg">{title}</h3>
          <div className="flex flex-wrap items-center gap-1.5">
            <WindowPill strategy={card.strategy} gate={windowGate} />
            <Badge
              tone={
                card.position_side === 'SHORT'
                  ? 'negative'
                  : card.position_side === 'LONG'
                    ? 'positive'
                    : 'neutral'
              }
            >
              {posText}
            </Badge>
            {available ? (
              <Badge
                tone={
                  card.signal === 1 ? 'positive' : card.signal === -1 ? 'negative' : 'muted'
                }
              >
                {signalText}
              </Badge>
            ) : null}
          </div>
        </div>
        {available && card.close !== null && card.close !== undefined ? (
          <p className="tnum font-mono text-[11px] text-muted">
            Last H1 close: {fmtPrice(card.close)}
          </p>
        ) : null}
      </header>

      {useSubgrid ? (
        <>
          <div className="grid grid-rows-2 gap-2 pb-4">
            <DirectionRow
              dir="LONG"
              data={card.long}
              positionSide={card.position_side}
              allGatesOk={card.all_gates_ok}
              blockingGates={card.blocking_gates}
              unknownGates={unknownGates}
            />
            <DirectionRow
              dir="SHORT"
              data={card.short}
              positionSide={card.position_side}
              allGatesOk={card.all_gates_ok}
              blockingGates={card.blocking_gates}
              unknownGates={unknownGates}
            />
          </div>
          <div className="caps self-end pb-1.5 text-[10px] text-muted">
            Indicator parameters (closed H1 bar)
          </div>
          {metrics.map((m) => (
            <MetricRow key={m.id} metric={m} />
          ))}
        </>
      ) : (
        <div className="flex flex-1 flex-col gap-4">
          <div className="flex flex-col gap-2">
            <DirectionRow
              dir="LONG"
              data={available ? card.long : undefined}
              positionSide={card.position_side}
              allGatesOk={card.all_gates_ok}
              blockingGates={card.blocking_gates}
              unknownGates={unknownGates}
            />
            <DirectionRow
              dir="SHORT"
              data={available ? card.short : undefined}
              positionSide={card.position_side}
              allGatesOk={card.all_gates_ok}
              blockingGates={card.blocking_gates}
              unknownGates={unknownGates}
            />
          </div>

          {metrics.length > 0 ? (
            <div className="flex flex-col">
              <div className="caps pb-1 text-[10px] text-muted">Indicator parameters (closed H1 bar)</div>
              {metrics.map((m) => (
                <MetricRow key={m.id} metric={m} />
              ))}
            </div>
          ) : (
            <p className="border-t border-line-soft pt-3 font-mono text-[12px] text-muted">
              No closed-bar snapshot yet. Click Refresh or wait for the next hourly bot cycle.
            </p>
          )}
        </div>
      )}

      <footer className={cx('border-t border-line-soft pt-3', useSubgrid && 'mt-1 self-start')}>
        <div className="caps mb-2 text-[10px] text-muted">
          Entry gates {gateSummary}
        </div>
        <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
          {footerGates.map((gate) => (
            <GateChip key={gate.id} gate={gate} />
          ))}
        </div>
      </footer>
    </article>
  )
}

export function StrategyConditions({ diagnostics, refreshing, onRefresh }: StrategyConditionsProps) {
  const available = diagnostics?.available ?? false
  const canSubgrid =
    available &&
    (diagnostics?.strategies.S0.metrics?.length ?? 0) === 3 &&
    (diagnostics?.strategies.S1.metrics?.length ?? 0) === 3
  const metaText = diagnostics?.bar_time_et
    ? `Closed H1 bar: ${barStamp(diagnostics.bar_time_et)}${diagnostics.stale ? ' · STALE' : ''}`
    : 'No closed-bar snapshot yet'

  return (
    <Panel
      id="strategy-conditions"
      title="Strategy conditions"
      meta={metaText}
      actions={
        <Pill
          variant="outline"
          size="sm"
          icon={<RefreshCw strokeWidth={1.75} />}
          loading={refreshing}
          onClick={onRefresh}
        >
          Refresh
        </Pill>
      }
    >
      {diagnostics?.stale ? (
        <p className="mt-4 rounded-[3px] border border-amber-400/40 bg-amber-400/[0.06] px-3 py-2 font-mono text-[11.5px] text-amber-300">
          Snapshot is behind the latest processed H1 bar. Click Refresh to pull the latest closed bar via read-only IBKR client.
        </p>
      ) : null}
      <div className={cx('mt-6 grid gap-x-5 gap-y-5 lg:grid-cols-2', canSubgrid && 'lg:gap-y-0')}>
        {diagnostics ? (
          <>
            <StrategyCard
              card={diagnostics.strategies.S0}
              available={available}
              subgridCol={canSubgrid ? 1 : undefined}
            />
            <StrategyCard
              card={diagnostics.strategies.S1}
              available={available}
              subgridCol={canSubgrid ? 2 : undefined}
            />
          </>
        ) : (
          <p className="font-mono text-[12.5px] text-muted">Loading strategy diagnostics…</p>
        )}
      </div>
    </Panel>
  )
}
