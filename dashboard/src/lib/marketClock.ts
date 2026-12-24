export type MarketSession = 'premarket' | 'rth' | 'afterhours' | 'overnight' | 'closed'

export const SESSION_META: Record<MarketSession, { label: string; color: string }> = {
  premarket: { label: 'Pre-Market', color: '#F59E0B' },
  rth: { label: 'Regular Market', color: '#FACC15' },
  afterhours: { label: 'After-Hours', color: '#818CF8' },
  overnight: { label: 'Overnight', color: '#64748B' },
  closed: { label: 'Market Closed', color: '#52525B' },
}

const NY_TZ = 'America/New_York'
const nyFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: NY_TZ,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
})

export type NyParts = {
  year: number
  month: number
  day: number
  hour: number
  minute: number
  second: number
}

type NyDate = Pick<NyParts, 'year' | 'month' | 'day'>
type Transition = { at: number; session: MarketSession }

// shortcut: NYSE calendar table covers 2026–2027, extend it for later years.
const HOLIDAYS: Record<string, string> = {
  '2026-01-01': "New Year's Day",
  '2026-01-19': 'Martin Luther King Jr. Day',
  '2026-02-16': "Washington's Birthday",
  '2026-04-03': 'Good Friday',
  '2026-05-25': 'Memorial Day',
  '2026-06-19': 'Juneteenth',
  '2026-07-03': 'Independence Day',
  '2026-09-07': 'Labor Day',
  '2026-11-26': 'Thanksgiving Day',
  '2026-12-25': 'Christmas Day',
  '2027-01-01': "New Year's Day",
  '2027-01-18': 'Martin Luther King Jr. Day',
  '2027-02-15': "Washington's Birthday",
  '2027-03-26': 'Good Friday',
  '2027-05-31': 'Memorial Day',
  '2027-06-18': 'Juneteenth',
  '2027-07-05': 'Independence Day',
  '2027-09-06': 'Labor Day',
  '2027-11-25': 'Thanksgiving Day',
  '2027-12-24': 'Christmas Day',
}

const EARLY_CLOSES = new Set(['2026-11-27', '2026-12-24', '2027-11-26'])

function readParts(date: Date): NyParts {
  const values: Record<string, number> = {}
  for (const part of nyFormatter.formatToParts(date)) {
    if (part.type !== 'literal') values[part.type] = Number(part.value)
  }
  return {
    year: values.year ?? 0,
    month: values.month ?? 0,
    day: values.day ?? 0,
    hour: values.hour ?? 0,
    minute: values.minute ?? 0,
    second: values.second ?? 0,
  }
}

/** NY wall-clock parts for an instant, resolved by Intl with DST handled. */
export function getNyParts(date: Date): NyParts {
  return readParts(date)
}

function pad(n: number): string {
  return String(n).padStart(2, '0')
}

function dateKey(d: NyDate): string {
  return `${d.year}-${pad(d.month)}-${pad(d.day)}`
}

function addDays(d: NyDate, days: number): NyDate {
  const t = new Date(Date.UTC(d.year, d.month - 1, d.day + days))
  return { year: t.getUTCFullYear(), month: t.getUTCMonth() + 1, day: t.getUTCDate() }
}

function weekday(d: NyDate): number {
  return new Date(Date.UTC(d.year, d.month - 1, d.day)).getUTCDay()
}

function isTradingDay(d: NyDate): boolean {
  const wd = weekday(d)
  return wd >= 1 && wd <= 5 && !HOLIDAYS[dateKey(d)]
}

/** Convert an NY wall-clock time to an epoch millisecond instant. */
function wallEpoch(d: NyDate, hour: number, minute: number): number {
  const target = Date.UTC(d.year, d.month - 1, d.day, hour, minute, 0)
  let ts = target
  for (let i = 0; i < 2; i++) {
    const p = readParts(new Date(ts))
    const actual = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second)
    const diff = target - actual
    if (diff === 0) break
    ts += diff
  }
  return ts
}

function transitionsForDate(d: NyDate): Transition[] {
  const key = dateKey(d)
  const holiday = HOLIDAYS[key]
  const early = EARLY_CLOSES.has(key)
  const wd = weekday(d)
  const trading = wd >= 1 && wd <= 5 && !holiday
  const out: Transition[] = []

  if (!trading) {
    // Sunday evening opens overnight trading when Monday is a trading day.
    if (wd === 0 && isTradingDay(addDays(d, 1))) {
      out.push({ at: wallEpoch(d, 20, 0), session: 'overnight' })
    }
    return out
  }

  out.push({ at: wallEpoch(d, 4, 0), session: 'premarket' })
  out.push({ at: wallEpoch(d, 9, 30), session: 'rth' })
  if (early) {
    out.push({ at: wallEpoch(d, 13, 0), session: 'afterhours' })
    out.push({ at: wallEpoch(d, 17, 0), session: 'closed' })
  } else {
    out.push({ at: wallEpoch(d, 16, 0), session: 'afterhours' })
  }

  const eveningOvernight = isTradingDay(addDays(d, 1))
  if (eveningOvernight) {
    out.push({ at: wallEpoch(d, 20, 0), session: 'overnight' })
  } else if (!early) {
    out.push({ at: wallEpoch(d, 20, 0), session: 'closed' })
  }
  return out
}

export function formatCountdown(ms: number): string {
  if (ms <= 0) return '0m'
  const totalMin = Math.ceil(ms / 60_000)
  const days = Math.floor(totalMin / 1440)
  const hours = Math.floor((totalMin % 1440) / 60)
  const mins = totalMin % 60
  if (days > 0) return `${days}d ${hours}h`
  if (hours > 0) return `${hours}h ${mins}m`
  return `${mins}m`
}

export type MarketClockInfo = {
  session: MarketSession
  sessionLabel: string
  color: string
  clock: { hh: string; mm: string; ss: string }
  note: string | null
  countdown: string
  nextSession: MarketSession
  nextAt: number
}

export function getMarketClockInfo(now: Date = new Date()): MarketClockInfo {
  const parts = readParts(now)
  const today: NyDate = { year: parts.year, month: parts.month, day: parts.day }
  const nowMs = now.getTime()

  const transitions: Transition[] = []
  for (let offset = -7; offset <= 14; offset++) {
    transitions.push(...transitionsForDate(addDays(today, offset)))
  }
  transitions.sort((a, b) => a.at - b.at)

  let current: MarketSession = 'closed'
  let next: Transition | null = null
  for (const t of transitions) {
    if (t.at <= nowMs) current = t.session
    else {
      next = t
      break
    }
  }

  const meta = SESSION_META[current]
  const nextSession = next?.session ?? 'closed'
  const countdown = `${SESSION_META[nextSession].label} in ${formatCountdown((next?.at ?? nowMs) - nowMs)}`
  const key = dateKey(today)
  const holiday = HOLIDAYS[key]
  const note = holiday ? `Holiday · ${holiday}` : EARLY_CLOSES.has(key) ? 'Early Close · 13:00 ET' : null

  return {
    session: current,
    sessionLabel: meta.label,
    color: meta.color,
    clock: {
      hh: pad(parts.hour),
      mm: pad(parts.minute),
      ss: pad(parts.second),
    },
    note,
    countdown,
    nextSession,
    nextAt: next?.at ?? nowMs,
  }
}
