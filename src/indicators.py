"""Indicator math ported 1:1 from reference/XAUUSD_H1_P1_SMA_KAMA_v1.mq5.

Warmup/edge rules mirror QM_SMA, QM_ATR+QM_Wilder, QM_IKAMA+QM_IHead,
QM_IROC+QM_IHead and QM_Check. Inputs may be list-like or pandas Series;
outputs are pandas Series aligned to the input index, NaN where the .mq5
holds EMPTY_VALUE.
"""

import numpy as np
import pandas as pd


def _series(x) -> pd.Series:
    if isinstance(x, pd.Series):
        return pd.to_numeric(x, errors="coerce").astype(float)
    return pd.Series(np.asarray(x, dtype=float))


def sma(series, period: int) -> pd.Series:
    s = _series(series)
    if period < 1:
        return pd.Series(np.nan, index=s.index, dtype=float)
    return s.rolling(period, min_periods=period).mean()


def wilder_atr(high, low, close, period: int = 14) -> pd.Series:
    h, l, c = _series(high), _series(low), _series(close)
    n = len(c)
    out = pd.Series(np.nan, index=c.index, dtype=float)
    if n < 1 or period < 1:
        return out
    hv, lv, cv = h.to_numpy(), l.to_numpy(), c.to_numpy()
    tr = np.full(n, np.nan)
    tr[0] = hv[0] - lv[0]
    for i in range(1, n):
        tr[i] = max(hv[i] - lv[i], abs(hv[i] - cv[i - 1]), abs(lv[i] - cv[i - 1]))
    # QM_Wilder: skip leading NA, seed = simple mean of first `period` values,
    # first valid at s+period-1, then (prev*(p-1)+x)/p. NaN inside propagates.
    s = 0
    while s < n and np.isnan(tr[s]):
        s += 1
    if s + period > n:
        return out
    prev = float(np.mean(tr[s:s + period]))
    vals = out.to_numpy(copy=True)
    vals[s + period - 1] = prev
    for i in range(s + period, n):
        prev = (prev * (period - 1) + tr[i]) / period
        vals[i] = prev
    return pd.Series(vals, index=c.index)


def kama(close, period: int = 47, fast: int = 5, slow: int = 29) -> pd.Series:
    c = _series(close)
    n = len(c)
    out = np.full(n, np.nan)
    if n <= period:
        return pd.Series(out, index=c.index)
    cv = c.to_numpy()
    fsc = 2.0 / (fast + 1.0)
    ssc = 2.0 / (slow + 1.0)
    prev = cv[period - 1]
    out[period - 1] = prev
    for i in range(period, n):
        noise = 0.0
        for d in range(period):
            noise += abs(cv[i - d] - cv[i - d - 1])
        er = abs(cv[i] - cv[i - period]) / noise if noise != 0 else 0.0
        sc = er * (fsc - ssc) + ssc
        prev = sc * sc * (cv[i] - prev) + prev
        out[i] = prev
    # QM_IHead(out, n, period*10) at the call site: first 470 bars are NA.
    out[: period * 10] = np.nan
    return pd.Series(out, index=c.index)


def roc(close, period: int = 46) -> pd.Series:
    c = _series(close)
    cv = c.to_numpy()
    out = np.full(len(c), np.nan)
    for i in range(period, len(c)):
        prev = cv[i - period]
        out[i] = 0.0 if prev == 0 else (cv[i] - prev) / prev * 100.0
    return pd.Series(out, index=c.index)


def _at(s: pd.Series, idx: int):
    return float(s.iloc[idx]) if -len(s) <= idx < len(s) else np.nan


def crossed_above(a, b, index: int = -1) -> bool:
    """QM_Cond op2: a>b now and a<=b previously. NaN anywhere -> False."""
    a, b = _series(a), _series(b)
    k = index if index >= 0 else len(a) + index
    if k < 1 or k >= len(a) or k >= len(b):
        return False
    vals = (a.iloc[k], b.iloc[k], a.iloc[k - 1], b.iloc[k - 1])
    if any(np.isnan(v) for v in vals):
        return False
    return bool(vals[0] > vals[1] and vals[2] <= vals[3])


def crossed_below(a, b, index: int = -1) -> bool:
    """QM_Cond op3: a<b now and a>=b previously. NaN anywhere -> False."""
    a, b = _series(a), _series(b)
    k = index if index >= 0 else len(a) + index
    if k < 1 or k >= len(a) or k >= len(b):
        return False
    vals = (a.iloc[k], b.iloc[k], a.iloc[k - 1], b.iloc[k - 1])
    if any(np.isnan(v) for v in vals):
        return False
    return bool(vals[0] < vals[1] and vals[2] >= vals[3])


def _strict_steps(s: pd.Series, index: int, steps: int, rising: bool) -> bool:
    """QM_Check op4/5: strictly monotonic over `steps` consecutive moves,
    ending at `index` (default last bar). NaN anywhere -> False."""
    k = index if index >= 0 else len(s) + index
    if k - steps < 0 or k >= len(s):
        return False
    for j in range(steps):
        cur, prev = float(s.iloc[k - j]), float(s.iloc[k - j - 1])
        if np.isnan(cur) or np.isnan(prev):
            return False
        if rising and not cur > prev:
            return False
        if not rising and not cur < prev:
            return False
    return True


def is_rising(series, bars: int, index: int = -1) -> bool:
    return _strict_steps(_series(series), index, bars, True)


def is_falling(series, bars: int, index: int = -1) -> bool:
    return _strict_steps(_series(series), index, bars, False)


def streak_steps(series, rising: bool = True, index: int = -1) -> int:
    """Count consecutive strictly monotonic steps ending at `index`.

    NaN breaks the streak. Mathematically:
    is_rising(s, n) == (streak_steps(s, True) >= n) and
    is_falling(s, n) == (streak_steps(s, False) >= n).
    """
    s = _series(series)
    k = index if index >= 0 else len(s) + index
    if k < 1 or k >= len(s):
        return 0
    count = 0
    j = 0
    while k - j - 1 >= 0:
        cur, prev = float(s.iloc[k - j]), float(s.iloc[k - j - 1])
        if np.isnan(cur) or np.isnan(prev):
            break
        if rising and cur > prev:
            count += 1
        elif not rising and cur < prev:
            count += 1
        else:
            break
        j += 1
    return count
