import { useMemo, useState, type PointerEvent } from 'react'

import { useWidth } from '../lib/useWidth'

export type ChartPoint = { t: string; v: number }
export type ChartSeries = { name: string; color: string; points: ChartPoint[]; dashed?: boolean }

export function fmtStamp(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('en-US', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}

function niceStep(rawStep: number): number {
  if (!Number.isFinite(rawStep) || rawStep <= 0) return 1
  const exp = Math.floor(Math.log10(rawStep))
  const mag = 10 ** exp
  const frac = rawStep / mag
  if (frac <= 1) return 1 * mag
  if (frac <= 2) return 2 * mag
  if (frac <= 2.5) return 2.5 * mag
  if (frac <= 5) return 5 * mag
  return 10 * mag
}

function buildNiceScale(minV: number, maxV: number, targetTicks = 4): { lo: number; hi: number; ticks: number[] } {
  const rawMin = Math.min(minV, 0)
  const rawMax = Math.max(maxV, 0)
  const span = rawMax - rawMin || Math.max(1, Math.abs(maxV) || 1)
  const step = niceStep(span / targetTicks)
  const lo = Math.floor(rawMin / step) * step
  const hi = Math.ceil(rawMax / step) * step
  const ticks: number[] = []
  const count = Math.min(12, Math.round((hi - lo) / step))
  for (let i = 0; i <= count; i++) {
    const val = lo + i * step
    ticks.push(Math.abs(val) < step * 1e-6 ? 0 : Number(val.toPrecision(10)))
  }
  return { lo, hi: hi === lo ? lo + step : hi, ticks }
}

type LineChartProps = {
  series: ChartSeries[]
  height?: number
  format: (v: number) => string
  tickFormat?: (v: number) => string
  label: string
}

/** Multi-series time chart in the template palette: hairline grid, rounded ticks, hover readout. */
export function LineChart({ series, height = 300, format, tickFormat, label }: LineChartProps) {
  const [wrap, width] = useWidth<HTMLDivElement>()
  const [hover, setHover] = useState<number | null>(null)
  const points = useMemo(() => series.flatMap((s) => s.points), [series])
  const times = useMemo(
    () => [...new Set(points.map((p) => p.t))].sort((a, b) => +new Date(a) - +new Date(b)),
    [points],
  )
  if (points.length === 0 || times.length === 0) {
    return (
      <div className="grid h-[240px] place-items-center text-[13px] text-muted">
        No data for this view yet.
      </div>
    )
  }

  const tIndex = new Map(times.map((t, i) => [t, i]))
  const values = points.map((p) => p.v)
  const minV = Math.min(...values)
  const maxV = Math.max(...values)
  const { lo, hi, ticks } = buildNiceScale(minV, maxV, 4)
  const fmtTick = tickFormat ?? format
  const L = 66
  const R = 14
  const T = 18
  const B = 26
  const W = Math.max(280, width)
  const plotH = height - T - B
  const x = (i: number) =>
    times.length > 1 ? L + (i / (times.length - 1)) * (W - L - R) : L + (W - L - R) / 2
  const y = (v: number) => T + (1 - (v - lo) / (hi - lo)) * plotH
  const path = (pts: ChartPoint[]) =>
    pts
      .map((p, i) => {
        const idx = tIndex.get(p.t) ?? 0
        return `${i ? 'L' : 'M'}${x(idx).toFixed(1)},${y(p.v).toFixed(1)}`
      })
      .join(' ')

  const onMove = (e: PointerEvent<SVGSVGElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const px = e.clientX - rect.left
    const ratio = Math.min(1, Math.max(0, (px - L) / Math.max(1, W - L - R)))
    setHover(Math.round(ratio * (times.length - 1)))
  }
  const hoverT = hover !== null ? times[hover] : null
  const nearest = (s: ChartSeries, t: string): ChartPoint | null => {
    const target = +new Date(t)
    const first = +new Date(s.points[0]!.t)
    const last = +new Date(s.points[s.points.length - 1]!.t)
    const padMs = 5 * 86400_000
    if (target < first - padMs || target > last + padMs) return null
    let best = s.points[0]!
    let dist = Infinity
    for (const p of s.points) {
      const d = Math.abs(+new Date(p.t) - target)
      if (d < dist) {
        dist = d
        best = p
      }
    }
    return best
  }

  return (
    <div ref={wrap} className="relative w-full min-w-0">
      <svg
        width={W}
        height={height}
        className="block overflow-visible"
        role="img"
        aria-label={label}
        onPointerMove={onMove}
        onPointerLeave={() => setHover(null)}
      >
        {ticks.map((tick) => {
          const isZero = tick === 0
          return (
            <g key={tick}>
              <line
                x1={L}
                x2={W - R}
                y1={y(tick)}
                y2={y(tick)}
                stroke={isZero ? 'var(--rule)' : 'var(--line-soft)'}
                strokeOpacity={isZero ? 0.7 : 1}
                strokeDasharray={isZero ? '4 4' : undefined}
              />
              <text
                x={L - 10}
                y={y(tick) + 4}
                textAnchor="end"
                className={
                  isZero
                    ? 'tnum fill-fg font-mono text-[11px] font-semibold'
                    : 'tnum fill-muted font-mono text-[10.5px]'
                }
              >
                {fmtTick(tick)}
              </text>
              {isZero && (
                <text
                  x={W - R}
                  y={y(tick) - 5}
                  textAnchor="end"
                  className="caps fill-muted font-mono text-[9px] tracking-[0.16em] opacity-80"
                >
                  {fmtTick(0)} baseline
                </text>
              )}
            </g>
          )
        })}
        {[0, Math.floor((times.length - 1) / 2), times.length - 1].map((i) => (
          <text
            key={i}
            x={x(i)}
            y={height - 8}
            textAnchor={i === 0 ? 'start' : i === times.length - 1 ? 'end' : 'middle'}
            className="tnum fill-muted font-mono text-[10.5px]"
          >
            {fmtStamp(times[i]!)}
          </text>
        ))}
        {series.map((s) =>
          s.points.length > 0 ? (
            <path
              key={s.name}
              d={path(s.points)}
              fill="none"
              stroke={s.color}
              strokeWidth={1.8}
              strokeDasharray={s.dashed ? '5 4' : undefined}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
          ) : null,
        )}
        {hover !== null && hoverT && (
          <g pointerEvents="none">
            <line x1={x(hover)} x2={x(hover)} y1={T - 6} y2={height - B} stroke="var(--fg)" strokeOpacity={0.35} />
            {series.map((s) => {
              const exact = s.points.find((p) => p.t === hoverT)
              if (!exact) return null
              return (
                <circle key={s.name} cx={x(hover)} cy={y(exact.v)} r={4} fill="var(--bg)" stroke={s.color} strokeWidth={1.6} />
              )
            })}
          </g>
        )}
      </svg>
      {hover !== null && hoverT && (
        <div
          className="pointer-events-none absolute top-0 z-10 rounded-[6px] border border-line bg-raised px-3 py-2 shadow-pop"
          style={{ left: Math.min(W - 110, Math.max(110, x(hover))), translate: '-50% -70%' }}
        >
          <div className="caps text-[9.5px] tracking-[0.2em] text-muted">{fmtStamp(hoverT)}</div>
          {series.map((s) => {
            if (s.points.length === 0) return null
            const p = nearest(s, hoverT)
            return (
              <div key={s.name} className="tnum mt-0.5 flex items-center gap-2 font-mono text-[12.5px]">
                <span aria-hidden="true" className="size-1.5 rounded-full" style={{ background: s.color }} />
                <span className="text-muted">{s.name}</span>
                <span className="ml-auto pl-3">{p ? format(p.v) : '—'}</span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
