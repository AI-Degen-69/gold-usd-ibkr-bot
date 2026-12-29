"""Signal evaluation on closed bars only (port of QM_Signal_0 / QM_Signal_1).

The caller must pass a frame whose LAST row is the last fully closed H1 bar
(index -1 in the spec; k = n-1 here). Session/Friday gating is deliberately
not applied here, matching the .mq5 split between signal and QM_EntryTimeOK;
see config.entry_window_ok for the ET windows Phase 2 will use.

Returns a dict: signal (+1/-1/0), close, atr, sl_dist, tp_dist (ATR-based,
always computed when ATR is valid so callers can report hypotheticals),
sl/tp prices from the signal-bar close (only when signal != 0), indicators.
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
    streak_steps,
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


def _clean_float(v) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _fmt_signed_usd(v: float) -> str:
    sign = "+" if v > 0 else ("−" if v < 0 else "")
    return f"{sign}${abs(v):.2f}"


def _fmt_signed_pct(v: float) -> str:
    sign = "+" if v > 0 else ("−" if v < 0 else "")
    return f"{sign}{abs(v):.2f}%"


def _cross_usd_detail(met: bool, gap: float | None, prev_gap: float | None, up: bool) -> str:
    if met:
        return "Crossed above on closed bar" if up else "Crossed below on closed bar"
    if gap is None or prev_gap is None:
        return "Insufficient bar history"
    if up:
        if gap > 0:
            return f"Already above ({_fmt_signed_usd(gap)}, no fresh cross)"
        if gap == 0:
            return "At $0.00 (needs > 0)"
        return f"Below by ${abs(gap):.2f} (needs > 0)"
    if gap < 0:
        return f"Already below ({_fmt_signed_usd(gap)}, no fresh cross)"
    if gap == 0:
        return "At $0.00 (needs < 0)"
    return f"Above by ${abs(gap):.2f} (needs < 0)"


def _cross_pct_detail(met: bool, val: float | None, prev_val: float | None, up: bool) -> str:
    if met:
        return "Crossed above 0% on closed bar" if up else "Crossed below 0% on closed bar"
    if val is None or prev_val is None:
        return "Insufficient bar history"
    if up:
        if val > 0:
            return f"Already > 0% ({_fmt_signed_pct(val)}, no fresh cross)"
        return f"At {_fmt_signed_pct(val)} (needs > 0%)"
    if val < 0:
        return f"Already < 0% ({_fmt_signed_pct(val)}, no fresh cross)"
    return f"At {_fmt_signed_pct(val)} (needs < 0%)"


def _streak_detail(rising: bool, count: int, required: int, warmup: bool) -> str:
    if warmup:
        return "Warming up (insufficient bars)"
    verb = "Rising" if rising else "Falling"
    shown = min(count, required)
    if count > required:
        return f"{verb} {shown}/{required} bars ({count} streak)"
    return f"{verb} {shown}/{required} bars"


def diagnose_s0(df: pd.DataFrame) -> dict:
    """Detailed closed-bar diagnostics for S0 matching evaluate_s0 exactly."""
    d = _ohlc(df)
    if len(d) < 2:
        close_val = _clean_float(d["close"].iloc[-1]) if len(d) else None
        return {
            "strategy": "S0", "name": "SMA Trend", "signal": 0,
            "close": close_val, "atr14": None, "atr_valid": False,
            "sl_dist": None, "tp_dist": None,
            "sl_mult": config.S0_SL_MULT, "tp_mult": config.S0_TP_MULT,
            "metrics": [
                {"id": "sma_cross", "kind": "distance", "label": "SMA(13) − SMA(45)",
                 "sublabel": "Low · cross at 0", "value": None, "prev_value": None,
                 "target": 0.0, "unit": "$", "crossed": None,
                 "components": {"SMA13": None, "SMA45": None}},
                {"id": "sma84_streak", "kind": "streak", "label": "SMA(84) Trend",
                 "sublabel": "Low · 2 consecutive bars", "value": None, "prev_value": None,
                 "rising": 0, "falling": 0, "required": 2, "warmup": True},
                {"id": "atr14", "kind": "value", "label": "Wilder ATR(14)",
                 "sublabel": f"SL {config.S0_SL_MULT}× · TP {config.S0_TP_MULT}×SL",
                 "value": None, "valid": False, "sl_dist": None, "tp_dist": None},
            ],
            "long": {
                "met": 0, "total": 2, "ready": False,
                "conditions": [
                    {"id": "cross_up", "label": "SMA(13) crosses above SMA(45)", "met": False,
                     "detail": "Insufficient bar history"},
                    {"id": "sma84_up", "label": "SMA(84) rising 2 bars", "met": False,
                     "progress": "0/2", "detail": "Warming up (insufficient bars)"},
                ],
                "missing": ["SMA(13) crosses above SMA(45)", "SMA(84) rising 2 bars",
                            "ATR(14) warming up"],
            },
            "short": {
                "met": 0, "total": 2, "ready": False,
                "conditions": [
                    {"id": "cross_down", "label": "SMA(13) crosses below SMA(45)", "met": False,
                     "detail": "Insufficient bar history"},
                    {"id": "sma84_down", "label": "SMA(84) falling 2 bars", "met": False,
                     "progress": "0/2", "detail": "Warming up (insufficient bars)"},
                ],
                "missing": ["SMA(13) crosses below SMA(45)", "SMA(84) falling 2 bars",
                            "ATR(14) warming up"],
            },
        }

    low = d["low"].astype(float)
    fast = sma(low, config.S0_SMA_FAST)
    mid = sma(low, config.S0_SMA_MID)
    slow = sma(low, config.S0_SMA_SLOW)
    atr_s = wilder_atr(d["high"], d["low"], d["close"], config.ATR_PERIOD)

    sma13 = _clean_float(fast.iloc[-1])
    sma45 = _clean_float(mid.iloc[-1])
    prev_sma13 = _clean_float(fast.iloc[-2])
    prev_sma45 = _clean_float(mid.iloc[-2])
    sma84 = _clean_float(slow.iloc[-1])
    prev_sma84 = _clean_float(slow.iloc[-2])
    atr14 = _clean_float(atr_s.iloc[-1])
    close_val = _clean_float(d["close"].iloc[-1])

    gap = _clean_float(sma13 - sma45) if (sma13 is not None and sma45 is not None) else None
    prev_gap = (_clean_float(prev_sma13 - prev_sma45)
                if (prev_sma13 is not None and prev_sma45 is not None) else None)
    rising = streak_steps(slow, rising=True)
    falling = streak_steps(slow, rising=False)

    cross_up = crossed_above(fast, mid)
    cross_down = crossed_below(fast, mid)
    sma84_up = is_rising(slow, 2)
    sma84_down = is_falling(slow, 2)
    go_long = cross_up and sma84_up
    go_short = cross_down and sma84_down
    atr_valid = atr14 is not None
    signal = 0
    if go_long != go_short and atr_valid:
        signal = 1 if go_long else -1

    sl_dist = _clean_float(config.S0_SL_MULT * atr14) if atr_valid else None
    tp_dist = _clean_float(config.S0_TP_MULT * sl_dist) if sl_dist is not None else None
    slow_warmup = sma84 is None

    long_conds = [
        {"id": "cross_up", "label": "SMA(13) crosses above SMA(45)", "met": bool(cross_up),
         "detail": _cross_usd_detail(cross_up, gap, prev_gap, up=True)},
        {"id": "sma84_up", "label": "SMA(84) rising 2 bars", "met": bool(sma84_up),
         "progress": f"{min(rising, 2)}/2",
         "detail": _streak_detail(True, rising, 2, slow_warmup)},
    ]
    short_conds = [
        {"id": "cross_down", "label": "SMA(13) crosses below SMA(45)", "met": bool(cross_down),
         "detail": _cross_usd_detail(cross_down, gap, prev_gap, up=False)},
        {"id": "sma84_down", "label": "SMA(84) falling 2 bars", "met": bool(sma84_down),
         "progress": f"{min(falling, 2)}/2",
         "detail": _streak_detail(False, falling, 2, slow_warmup)},
    ]
    long_missing = [c["label"] for c in long_conds if not c["met"]]
    short_missing = [c["label"] for c in short_conds if not c["met"]]
    if not atr_valid:
        long_missing.append("ATR(14) warming up")
        short_missing.append("ATR(14) warming up")

    return {
        "strategy": "S0", "name": "SMA Trend", "signal": int(signal),
        "close": close_val, "atr14": atr14, "atr_valid": atr_valid,
        "sl_dist": sl_dist, "tp_dist": tp_dist,
        "sl_mult": config.S0_SL_MULT, "tp_mult": config.S0_TP_MULT,
        "metrics": [
            {"id": "sma_cross", "kind": "distance", "label": "SMA(13) − SMA(45)",
             "sublabel": "Low · cross at 0", "value": gap, "prev_value": prev_gap,
             "target": 0.0, "unit": "$",
             "crossed": "up" if cross_up else ("down" if cross_down else None),
             "components": {"SMA13": sma13, "SMA45": sma45}},
            {"id": "sma84_streak", "kind": "streak", "label": "SMA(84) Trend",
             "sublabel": "Low · 2 consecutive bars", "value": sma84, "prev_value": prev_sma84,
             "rising": int(rising), "falling": int(falling), "required": 2,
             "warmup": slow_warmup},
            {"id": "atr14", "kind": "value", "label": "Wilder ATR(14)",
             "sublabel": f"SL {config.S0_SL_MULT}× · TP {config.S0_TP_MULT}×SL",
             "value": atr14, "valid": atr_valid, "sl_dist": sl_dist, "tp_dist": tp_dist},
        ],
        "long": {
            "met": sum(1 for c in long_conds if c["met"]), "total": 2,
            "ready": signal == 1, "conditions": long_conds, "missing": long_missing,
        },
        "short": {
            "met": sum(1 for c in short_conds if c["met"]), "total": 2,
            "ready": signal == -1, "conditions": short_conds, "missing": short_missing,
        },
    }


def diagnose_s1(df: pd.DataFrame) -> dict:
    """Detailed closed-bar diagnostics for S1 matching evaluate_s1 exactly."""
    d = _ohlc(df)
    if len(d) < 2:
        close_val = _clean_float(d["close"].iloc[-1]) if len(d) else None
        return {
            "strategy": "S1", "name": "KAMA + ROC", "signal": 0,
            "close": close_val, "atr14": None, "atr_valid": False,
            "sl_dist": None, "tp_dist": None,
            "sl_mult": config.S1_SL_MULT, "tp_mult": config.S1_TP_MULT,
            "metrics": [
                {"id": "kama_streak", "kind": "streak",
                 "label": f"KAMA({config.S1_KAMA_PERIOD},{config.S1_KAMA_FAST},{config.S1_KAMA_SLOW}) Trend",
                 "sublabel": "Close · 3 consecutive bars", "value": None, "prev_value": None,
                 "rising": 0, "falling": 0, "required": 3, "warmup": True},
                {"id": "roc_zero", "kind": "distance",
                 "label": f"ROC({config.S1_ROC_PERIOD}) vs 0%",
                 "sublabel": "Close · cross at 0%", "value": None, "prev_value": None,
                 "target": 0.0, "unit": "%", "crossed": None},
                {"id": "atr14", "kind": "value", "label": "Wilder ATR(14)",
                 "sublabel": f"SL {config.S1_SL_MULT}× · TP {config.S1_TP_MULT}×SL",
                 "value": None, "valid": False, "sl_dist": None, "tp_dist": None},
            ],
            "long": {
                "met": 0, "total": 2, "ready": False,
                "conditions": [
                    {"id": "kama_up", "label": "KAMA rising 3 bars", "met": False,
                     "progress": "0/3", "detail": "Warming up (insufficient bars)"},
                    {"id": "roc_up", "label": "ROC(46) crosses above 0%", "met": False,
                     "detail": "Insufficient bar history"},
                ],
                "missing": ["KAMA rising 3 bars", "ROC(46) crosses above 0%",
                            "ATR(14) warming up"],
            },
            "short": {
                "met": 0, "total": 2, "ready": False,
                "conditions": [
                    {"id": "kama_down", "label": "KAMA falling 3 bars", "met": False,
                     "progress": "0/3", "detail": "Warming up (insufficient bars)"},
                    {"id": "roc_down", "label": "ROC(46) crosses below 0%", "met": False,
                     "detail": "Insufficient bar history"},
                ],
                "missing": ["KAMA falling 3 bars", "ROC(46) crosses below 0%",
                            "ATR(14) warming up"],
            },
        }

    close = d["close"].astype(float)
    kama_s = kama(close, config.S1_KAMA_PERIOD, config.S1_KAMA_FAST, config.S1_KAMA_SLOW)
    roc_s = roc(close, config.S1_ROC_PERIOD)
    atr_s = wilder_atr(d["high"], d["low"], d["close"], config.ATR_PERIOD)
    zero = pd.Series(0.0, index=close.index)

    kama_val = _clean_float(kama_s.iloc[-1])
    prev_kama = _clean_float(kama_s.iloc[-2])
    roc_val = _clean_float(roc_s.iloc[-1])
    prev_roc = _clean_float(roc_s.iloc[-2])
    atr14 = _clean_float(atr_s.iloc[-1])
    close_val = _clean_float(close.iloc[-1])

    rising = streak_steps(kama_s, rising=True)
    falling = streak_steps(kama_s, rising=False)
    kama_up = is_rising(kama_s, 3)
    kama_down = is_falling(kama_s, 3)
    roc_up = crossed_above(roc_s, zero)
    roc_down = crossed_below(roc_s, zero)
    go_long = kama_up and roc_up
    go_short = kama_down and roc_down
    atr_valid = atr14 is not None
    signal = 0
    if go_long != go_short and atr_valid:
        signal = 1 if go_long else -1

    sl_dist = _clean_float(config.S1_SL_MULT * atr14) if atr_valid else None
    tp_dist = _clean_float(config.S1_TP_MULT * sl_dist) if sl_dist is not None else None
    kama_warmup = kama_val is None

    long_conds = [
        {"id": "kama_up", "label": "KAMA rising 3 bars", "met": bool(kama_up),
         "progress": f"{min(rising, 3)}/3",
         "detail": _streak_detail(True, rising, 3, kama_warmup)},
        {"id": "roc_up", "label": "ROC(46) crosses above 0%", "met": bool(roc_up),
         "detail": _cross_pct_detail(roc_up, roc_val, prev_roc, up=True)},
    ]
    short_conds = [
        {"id": "kama_down", "label": "KAMA falling 3 bars", "met": bool(kama_down),
         "progress": f"{min(falling, 3)}/3",
         "detail": _streak_detail(False, falling, 3, kama_warmup)},
        {"id": "roc_down", "label": "ROC(46) crosses below 0%", "met": bool(roc_down),
         "detail": _cross_pct_detail(roc_down, roc_val, prev_roc, up=False)},
    ]
    long_missing = [c["label"] for c in long_conds if not c["met"]]
    short_missing = [c["label"] for c in short_conds if not c["met"]]
    if not atr_valid:
        long_missing.append("ATR(14) warming up")
        short_missing.append("ATR(14) warming up")

    return {
        "strategy": "S1", "name": "KAMA + ROC", "signal": int(signal),
        "close": close_val, "atr14": atr14, "atr_valid": atr_valid,
        "sl_dist": sl_dist, "tp_dist": tp_dist,
        "sl_mult": config.S1_SL_MULT, "tp_mult": config.S1_TP_MULT,
        "metrics": [
            {"id": "kama_streak", "kind": "streak",
             "label": f"KAMA({config.S1_KAMA_PERIOD},{config.S1_KAMA_FAST},{config.S1_KAMA_SLOW}) Trend",
             "sublabel": "Close · 3 consecutive bars", "value": kama_val, "prev_value": prev_kama,
             "rising": int(rising), "falling": int(falling), "required": 3,
             "warmup": kama_warmup},
            {"id": "roc_zero", "kind": "distance",
             "label": f"ROC({config.S1_ROC_PERIOD}) vs 0%",
             "sublabel": "Close · cross at 0%", "value": roc_val, "prev_value": prev_roc,
             "target": 0.0, "unit": "%",
             "crossed": "up" if roc_up else ("down" if roc_down else None)},
            {"id": "atr14", "kind": "value", "label": "Wilder ATR(14)",
             "sublabel": f"SL {config.S1_SL_MULT}× · TP {config.S1_TP_MULT}×SL",
             "value": atr14, "valid": atr_valid, "sl_dist": sl_dist, "tp_dist": tp_dist},
        ],
        "long": {
            "met": sum(1 for c in long_conds if c["met"]), "total": 2,
            "ready": signal == 1, "conditions": long_conds, "missing": long_missing,
        },
        "short": {
            "met": sum(1 for c in short_conds if c["met"]), "total": 2,
            "ready": signal == -1, "conditions": short_conds, "missing": short_missing,
        },
    }
