import { useMemo, useState, type PointerEvent } from 'react'

import { useWidth } from '../lib/useWidth'

export type ChartPoint = { t: string; v: number }
export type ChartSeries = { name: string; color: string; points: ChartPoint[] }

export function fmtStamp(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('en-US', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}

type LineChartProps = {
  series: ChartSeries[]
  height?: number
  format: (v: number) => string
  label: string
}

/** Multi-series time chart in the template palette: hairline grid, hover readout. */
export function LineChart({ series, height = 300, format, label }: LineChartProps) {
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
  const span = maxV - minV || Math.max(1, Math.abs(maxV) || 1)
  const lo = minV - span * 0.1
  const hi = maxV + span * 0.1
  const L = 58
  const R = 12
  const T = 18
  const B = 26
  const W = Math.max(280, width)
  const plotH = height - T - B
  const x = (i: number) =>
    times.length > 1 ? L + (i / (times.length - 1)) * (W - L - R) : L + (W - L - R) / 2
  const y = (v: number) => T + (1 - (v - lo) / (hi - lo)) * plotH
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => lo + f * (hi - lo))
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
  const nearest = (s: ChartSeries, t: string) => {
    const target = +new Date(t)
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
        {ticks.map((tick) => (
          <g key={tick}>
            <line x1={L} x2={W - R} y1={y(tick)} y2={y(tick)} stroke="var(--line-soft)" />
            <text x={L - 8} y={y(tick) + 4} textAnchor="end" className="tnum fill-muted font-mono text-[10.5px]">
              {format(tick)}
            </text>
          </g>
        ))}
        {lo < 0 && hi > 0 && (
          <line x1={L} x2={W - R} y1={y(0)} y2={y(0)} stroke="var(--line)" strokeDasharray="3 4" />
        )}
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
              strokeWidth={1.6}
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
                <span className="ml-auto pl-3">{format(p.v)}</span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
