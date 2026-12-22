"""Historical parity replay (SL_FIRST) shared by replay script and tests.

Rules (.mq5 QM_Signal_0/1 + dispatch): signal on closed bar k, fill at next
bar k+1 open, SL/TP measured from close[k], close-and-reverse on opposite
signal, session/Friday rules in ET. If one bar hits both SL and TP, the
stop fills first (SL_FIRST). Sizing: $100 risk, floor(100/sl_dist) shares
(min 1); commission max($1.30, $0.01*shares) per side.
"""

import math

import numpy as np
import pandas as pd

from src import config
from src.indicators import (
    crossed_above,
    crossed_below,
    is_falling,
    is_rising,
    kama,
    roc,
    sma,
    wilder_atr,
)
from src.state import entry_allowed

RISK_USD = 100.0
MIN_COMMISSION = 1.30
COMMISSION_PER_SHARE = 0.01


def shares_for_risk(sl_dist: float, risk: float = RISK_USD) -> int:
    if sl_dist is None or (isinstance(sl_dist, float) and math.isnan(sl_dist)) or sl_dist <= 0:
        return 0
    return max(1, math.floor(risk / sl_dist))


def commission(shares: int) -> float:
    return max(MIN_COMMISSION, COMMISSION_PER_SHARE * shares)


def evaluate_bar_exit(side: int, sl_price: float, tp_price: float,
                      high: float, low: float):
    """SL_FIRST intrabar exit. Returns (price, reason) or None."""
    if side > 0:
        hit_sl, hit_tp = low <= sl_price, high >= tp_price
    else:
        hit_sl, hit_tp = high >= sl_price, low <= tp_price
    if hit_sl:  # checked first: both-hit bars fill the stop
        return sl_price, "SL"
    if hit_tp:
        return tp_price, "TP"
    return None


def _et_times(df: pd.DataFrame) -> pd.Series:
    dates = pd.to_datetime(df["date"])
    if dates.dt.tz is None:
        dates = dates.dt.tz_localize("UTC")
    return dates.dt.tz_convert(config.ET)


def signal_series(df: pd.DataFrame, strategy: str):
    """Vectorized per-bar signals + ATR (computed once, not per-bar slices)."""
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    atr = wilder_atr(df["high"], df["low"], df["close"], config.ATR_PERIOD)
    signals = pd.Series(0, index=df.index, dtype=int)
    if strategy == "S0":
        fast = sma(low, config.S0_SMA_FAST)
        mid = sma(low, config.S0_SMA_MID)
        slow = sma(low, config.S0_SMA_SLOW)
        for k in range(1, len(df)):
            if pd.isna(atr.iloc[k]):
                continue
            if crossed_above(fast, mid, index=k) and is_rising(slow, 2, index=k):
                signals.iloc[k] = 1
            elif crossed_below(fast, mid, index=k) and is_falling(slow, 2, index=k):
                signals.iloc[k] = -1
    else:
        kama_s = kama(close, config.S1_KAMA_PERIOD, config.S1_KAMA_FAST, config.S1_KAMA_SLOW)
        roc_s = roc(close, config.S1_ROC_PERIOD)
        zero = pd.Series(0.0, index=close.index)
        for k in range(1, len(df)):
            if pd.isna(atr.iloc[k]):
                continue
            if is_rising(kama_s, 3, index=k) and crossed_above(roc_s, zero, index=k):
                signals.iloc[k] = 1
            elif is_falling(kama_s, 3, index=k) and crossed_below(roc_s, zero, index=k):
                signals.iloc[k] = -1
    return signals, atr


def _trade(strategy, side, qty, entry_i, entry_price, exit_i, exit_price, reason,
           times, signal_close, sl_price, tp_price):
    gross = side * (exit_price - entry_price) * qty
    comm = 2 * commission(qty)
    return {
        "strategy": strategy, "side": side, "qty": qty,
        "entry_time": times.iloc[entry_i], "entry_price": entry_price,
        "exit_time": times.iloc[exit_i], "exit_price": exit_price,
        "exit_reason": reason, "signal_close": signal_close,
        "sl_price": sl_price, "tp_price": tp_price,
        "bars_held": exit_i - entry_i,
        "gross_pnl": gross, "commission": comm, "net_pnl": gross - comm,
    }


def simulate(df: pd.DataFrame, strategy: str, signals: pd.Series, atr: pd.Series,
             sl_mult: float, tp_mult: float, warmup_from: int = 0) -> list[dict]:
    """Bar-by-bar simulation. Entry fill at open[i] of the bar after signal k=i-1."""
    times = _et_times(df)
    opens = df["open"].astype(float).to_numpy()
    highs = df["high"].astype(float).to_numpy()
    lows = df["low"].astype(float).to_numpy()
    closes = df["close"].astype(float).to_numpy()
    sig = signals.to_numpy()
    atrv = atr.to_numpy()
    trades = []
    pos = None  # dict(side, qty, entry_i, entry_price, sl, tp, signal_close)

    def close_pos(i, price, reason):
        nonlocal pos
        trades.append(_trade(strategy, pos["side"], pos["qty"], pos["entry_i"],
                             pos["entry_price"], i, price, reason, times,
                             pos["signal_close"], pos["sl"], pos["tp"]))
        pos = None

    for i in range(len(df)):
        t_i = times.iloc[i].to_pydatetime()
        # Friday flatten at the first bar opening at/after 15:00 ET Friday.
        if pos is not None and config.friday_flatten_due(t_i):
            close_pos(i, opens[i], "FRIDAY_FLATTEN")
        # Signal from previous closed bar -> fill at this bar's open.
        if i >= 1 and sig[i - 1] != 0 and i - 1 >= warmup_from:
            s = int(sig[i - 1])
            if pos is not None and s == -pos["side"]:
                close_pos(i, opens[i], "OPPOSITE")
            if pos is None and entry_allowed(strategy, t_i) and not pd.isna(atrv[i - 1]):
                sl_dist = sl_mult * atrv[i - 1]
                qty = shares_for_risk(sl_dist)
                if qty > 0:
                    tp_dist = tp_mult * sl_dist
                    ref = closes[i - 1]
                    pos = {"side": s, "qty": qty, "entry_i": i,
                           "entry_price": opens[i],
                           "sl": ref - s * sl_dist, "tp": ref + s * tp_dist,
                           "signal_close": ref}
        # Intrabar SL/TP for any open position (including the entry bar).
        if pos is not None:
            hit = evaluate_bar_exit(pos["side"], pos["sl"], pos["tp"], highs[i], lows[i])
            if hit:
                close_pos(i, hit[0], hit[1])
    if pos is not None:
        close_pos(len(df) - 1, closes[-1], "EOD")
    return trades


def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "net_pnl": 0.0,
                "profit_factor": 0.0, "max_dd": 0.0}
    nets = np.array([t["net_pnl"] for t in trades], dtype=float)
    wins = int((nets > 0).sum())
    gross_wins = float(nets[nets > 0].sum())
    gross_losses = float(-nets[nets < 0].sum())
    equity = np.cumsum(nets)
    peak = np.maximum.accumulate(equity)
    max_dd = float(np.max(peak - equity)) if len(equity) else 0.0
    return {
        "trades": len(trades), "wins": wins,
        "win_rate": wins / len(trades),
        "net_pnl": float(nets.sum()),
        "profit_factor": gross_wins / gross_losses if gross_losses > 0 else float("inf"),
        "max_dd": max_dd,
    }
