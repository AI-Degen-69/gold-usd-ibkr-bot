import test from 'node:test'
import assert from 'node:assert/strict'

import { getMarketClockInfo } from '../src/lib/marketClock.ts'

const at = (iso) => getMarketClockInfo(new Date(iso))

test('regular Wednesday session boundaries in America/New_York', () => {
  assert.equal(at('2026-12-23T08:59:00Z').session, 'overnight')
  assert.equal(at('2026-12-23T09:00:00Z').session, 'premarket')
  assert.equal(at('2026-12-23T09:00:00Z').clock.hh, '04')
  assert.equal(at('2026-12-23T14:29:00Z').session, 'premarket')
  assert.equal(at('2026-12-23T14:30:00Z').session, 'rth')
  assert.equal(at('2026-12-23T20:59:00Z').session, 'rth')
  assert.equal(at('2026-12-23T21:00:00Z').session, 'afterhours')
  assert.equal(at('2026-12-24T00:59:00Z').session, 'afterhours')
  assert.equal(at('2026-12-24T01:00:00Z').session, 'overnight')
})

test('session colors and countdowns match the active session', () => {
  const premarket = at('2026-12-23T13:00:00Z') // 08:00 ET
  assert.equal(premarket.session, 'premarket')
  assert.equal(premarket.color, '#F59E0B')
  assert.equal(premarket.countdown, 'Regular Market in 1h 30m')

  const rth = at('2026-12-23T15:00:00Z') // 10:00 ET
  assert.equal(rth.session, 'rth')
  assert.equal(rth.color, '#FACC15')
  assert.equal(rth.countdown, 'After-Hours in 6h 0m')

  const afterhours = at('2026-12-23T22:00:00Z') // 17:00 ET
  assert.equal(afterhours.session, 'afterhours')
  assert.equal(afterhours.color, '#818CF8')
  assert.equal(afterhours.countdown, 'Overnight in 3h 0m')

  const overnight = at('2026-12-24T02:00:00Z') // 21:00 ET Wed
  assert.equal(overnight.session, 'overnight')
  assert.equal(overnight.color, '#64748B')
  assert.equal(overnight.countdown, 'Pre-Market in 7h 0m')

  const closed = at('2026-12-19T15:00:00Z') // Saturday
  assert.equal(closed.session, 'closed')
  assert.equal(closed.color, '#52525B')
})

test('Dec 24 2026 early close: 13:00 ET RTH close, 17:00 ET after-hours close', () => {
  const before = at('2026-12-24T17:59:00Z') // 12:59 ET
  assert.equal(before.session, 'rth')
  assert.equal(before.note, 'Early Close · 13:00 ET')

  const atClose = at('2026-12-24T18:00:00Z') // 13:00 ET
  assert.equal(atClose.session, 'afterhours')
  assert.equal(atClose.note, 'Early Close · 13:00 ET')
  assert.equal(atClose.countdown, 'Market Closed in 4h 0m')

  const beforeAhClose = at('2026-12-24T21:59:00Z') // 16:59 ET
  assert.equal(beforeAhClose.session, 'afterhours')

  const closed = at('2026-12-24T22:00:00Z') // 17:00 ET
  assert.equal(closed.session, 'closed')
  assert.equal(closed.note, 'Early Close · 13:00 ET')
  assert.equal(closed.countdown, 'Overnight in 3d 3h')
})

test('Dec 25 2026 Christmas holiday stays closed all day', () => {
  for (const iso of ['2026-12-25T05:00:00Z', '2026-12-25T15:00:00Z', '2026-12-26T01:00:00Z']) {
    const info = at(iso)
    assert.equal(info.session, 'closed')
    assert.equal(info.note, 'Holiday · Christmas Day')
  }
  const info = at('2026-12-25T15:00:00Z') // 10:00 ET
  assert.equal(info.countdown, 'Overnight in 2d 10h')
})

test('weekend closes Friday 20:00 ET and reopens Sunday 20:00 ET', () => {
  assert.equal(at('2026-12-19T01:30:00Z').session, 'closed') // Fri 20:30 ET
  assert.equal(at('2026-12-20T23:59:00Z').session, 'closed') // Sun 19:59 ET
  assert.equal(at('2026-12-21T01:00:00Z').session, 'overnight') // Sun 20:00 ET
  assert.equal(at('2026-12-21T08:59:00Z').session, 'overnight') // Mon 03:59 ET
})

test('holiday closures skip the overnight session before the holiday', () => {
  const beforeHoliday = at('2026-11-26T02:00:00Z') // Wed 21:00 ET, Thanksgiving next day
  assert.equal(beforeHoliday.session, 'closed')

  const thanksgiving = at('2026-11-26T15:00:00Z') // 10:00 ET
  assert.equal(thanksgiving.session, 'closed')
  assert.equal(thanksgiving.note, 'Holiday · Thanksgiving Day')

  assert.equal(at('2026-11-27T15:00:00Z').session, 'rth') // Fri 10:00 ET
  assert.equal(at('2026-11-27T15:00:00Z').note, 'Early Close · 13:00 ET')
  assert.equal(at('2026-11-27T18:01:00Z').session, 'afterhours') // 13:01 ET
})

test('2027 holidays and early close', () => {
  const early = at('2027-11-26T18:30:00Z') // 13:30 ET
  assert.equal(early.session, 'afterhours')
  assert.equal(early.note, 'Early Close · 13:00 ET')

  const christmasObserved = at('2027-12-24T15:00:00Z') // 10:00 ET
  assert.equal(christmasObserved.session, 'closed')
  assert.equal(christmasObserved.note, 'Holiday · Christmas Day')

  const newYear = at('2027-01-01T15:00:00Z') // 10:00 ET
  assert.equal(newYear.session, 'closed')
  assert.equal(newYear.note, "Holiday · New Year's Day")
})

test('Intl handles EST/EDT DST changes and 24h midnight formatting', () => {
  const summer = at('2026-07-01T14:00:00Z') // 10:00 EDT
  assert.equal(summer.session, 'rth')
  assert.equal(summer.clock.hh, '10')
  assert.equal(summer.countdown, 'After-Hours in 6h 0m')

  const winter = at('2027-01-06T15:00:00Z') // 10:00 EST
  assert.equal(winter.session, 'rth')
  assert.equal(winter.clock.hh, '10')
  assert.equal(winter.countdown, 'After-Hours in 6h 0m')

  const midnight = at('2026-12-24T05:00:00Z') // 00:00 ET
  assert.equal(midnight.session, 'overnight')
  assert.deepEqual(midnight.clock, { hh: '00', mm: '00', ss: '00' })

  const dh = getMarketClockInfo(new Date('2026-07-01T14:00:00Z'))
  assert.equal(dh.note, null)
})
