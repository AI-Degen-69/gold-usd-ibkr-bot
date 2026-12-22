"""Signal evaluation on closed bars only (port of QM_Signal_0 / QM_Signal_1).

The caller must pass a frame whose LAST row is the last fully closed H1 bar
(index -1 in the spec; k = n-1 here). Session/Friday gating is deliberately
not applied here, matching the .mq5 split between signal and QM_EntryTimeOK;
see config.entry_window_ok for the ET windows Phase 2 will use.

Returns a dict: signal (+1/-1/0), close, atr, sl_dist, tp_dist (ATR-based,
always computed when ATR is valid so callers can report hypotheticals),
sl/tp prices from the signal-bar close (only when signal != 0), indicators.
"""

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


def _ohlc(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d.columns = [str(c).lower() for c in d.columns]
    missing = {"high", "low", "close"} - set(d.columns)
    if missing:
        raise ValueError(f"missing bars columns: {sorted(missing)}")
    return d


def _result(signal, close, atr, indicators, sl_mult, tp_mult):
    sl_dist = tp_dist = np.nan
    sl = tp = None
    if atr is not None and not pd.isna(atr):
        sl_dist = sl_mult * float(atr)
        tp_dist = tp_mult * sl_dist
        if signal != 0 and sl_dist > 0:
            sl = float(close) - signal * sl_dist
            tp = float(close) + signal * tp_dist
    return {
        "signal": int(signal),
        "close": float(close) if np.isscalar(close) else np.nan,
        "atr": float(atr) if atr is not None else np.nan,
        "sl_dist": float(sl_dist),
        "tp_dist": float(tp_dist),
        "sl": sl,
        "tp": tp,
        "indicators": indicators,
    }


def evaluate_s0(df: pd.DataFrame) -> dict:
    """S0 (_091125): SMA(13,Low) x SMA(45,Low) + SMA(84,Low) rising/falling 2 bars."""
    d = _ohlc(df)
    if len(d) < 2:
        return _result(0, [], None, {}, config.S0_SL_MULT, config.S0_TP_MULT)
    low = d["low"].astype(float)
    fast = sma(low, config.S0_SMA_FAST)
    mid = sma(low, config.S0_SMA_MID)
    slow = sma(low, config.S0_SMA_SLOW)
    atr = wilder_atr(d["high"], d["low"], d["close"], config.ATR_PERIOD)
    indicators = {
        "SMA13": float(fast.iloc[-1]),
        "SMA45": float(mid.iloc[-1]),
        "SMA84": float(slow.iloc[-1]),
        "ATR14": float(atr.iloc[-1]),
    }
    go_long = crossed_above(fast, mid) and is_rising(slow, 2)
    go_short = crossed_below(fast, mid) and is_falling(slow, 2)
    signal = 0
    if go_long != go_short and not pd.isna(indicators["ATR14"]):
        signal = 1 if go_long else -1
    return _result(signal, d["close"].iloc[-1], indicators["ATR14"],
                   indicators, config.S0_SL_MULT, config.S0_TP_MULT)


def evaluate_s1(df: pd.DataFrame) -> dict:
    """S1 (_092356_5): KAMA(47,5,29) rising/falling 3 bars + ROC(46) x 0."""
    d = _ohlc(df)
    if len(d) < 2:
        return _result(0, [], None, {}, config.S1_SL_MULT, config.S1_TP_MULT)
    close = d["close"].astype(float)
    kama_s = kama(close, config.S1_KAMA_PERIOD, config.S1_KAMA_FAST, config.S1_KAMA_SLOW)
    roc_s = roc(close, config.S1_ROC_PERIOD)
    atr = wilder_atr(d["high"], d["low"], d["close"], config.ATR_PERIOD)
    zero = pd.Series(0.0, index=close.index)
    indicators = {
        "KAMA": float(kama_s.iloc[-1]),
        "ROC": float(roc_s.iloc[-1]),
        "ATR14": float(atr.iloc[-1]),
    }
    go_long = is_rising(kama_s, 3) and crossed_above(roc_s, zero)
    go_short = is_falling(kama_s, 3) and crossed_below(roc_s, zero)
    signal = 0
    if go_long != go_short and not pd.isna(indicators["ATR14"]):
        signal = 1 if go_long else -1
    return _result(signal, d["close"].iloc[-1], indicators["ATR14"],
                   indicators, config.S1_SL_MULT, config.S1_TP_MULT)
