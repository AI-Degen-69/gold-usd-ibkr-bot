import { useEffect, useId, useState, type CSSProperties } from 'react'

import { Moon, MoonStar, PowerOff, Sun, Sunrise } from 'lucide-react'

import { getMarketClockInfo, type MarketSession } from '../lib/marketClock'

const SESSION_ICON = {
  premarket: Sunrise,
  rth: Sun,
  afterhours: Moon,
  overnight: MoonStar,
  closed: PowerOff,
} as const satisfies Record<MarketSession, typeof Sunrise>

type MarketClockProps = {
  /** "gutter" floats in the right empty gutter; "inline" is the narrow-screen header badge. */
  variant: 'gutter' | 'inline'
}

export function MarketClock({ variant }: MarketClockProps) {
  const [now, setNow] = useState(() => new Date())
  const tipId = useId()

  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 1000)
    return () => window.clearInterval(id)
  }, [])

  const info = getMarketClockInfo(now)
  const Icon = SESSION_ICON[info.session]

  return (
    <div
      className={`market-clock market-clock-${variant}`}
      style={{ '--mc-accent': info.color } as CSSProperties}
      tabIndex={0}
      role="group"
      aria-label={`US Market Clock · ${info.clock.hh}:${info.clock.mm} New York · ${info.sessionLabel}`}
      aria-describedby={tipId}
    >
      <Icon className="mc-icon" strokeWidth={1.5} style={{ color: info.color }} aria-hidden="true" />
      <div className="mc-time font-mono leading-none tracking-[-0.02em]" aria-hidden="true">
        <span className="mc-main tnum">
          {info.clock.hh}:{info.clock.mm}
        </span>
        <span className="mc-sec tnum">:{info.clock.ss}</span>
      </div>
      <div id={tipId} role="tooltip" className="market-clock-tip">
        <div className="flex items-center gap-2">
          <span aria-hidden="true" className="inline-block size-1.5 shrink-0 rounded-full" style={{ background: info.color }} />
          <span className="text-[12px] font-medium text-fg">{info.sessionLabel}</span>
        </div>
        {info.note && <div className="mt-1 text-[11px] text-muted">{info.note}</div>}
        <div className="mt-1 text-[11px] text-muted">{info.countdown}</div>
      </div>
    </div>
  )
}
