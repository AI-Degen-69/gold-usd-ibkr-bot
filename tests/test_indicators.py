import numpy as np
import pandas as pd
import pytest

from src import config
from src.config import entry_window_ok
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
from src.strategies import evaluate_s0, evaluate_s1


def test_sma_hand_calculated():
    out = sma(pd.Series([1.0, 2, 3, 4, 5, 6]), 3)
    assert np.isnan(out.iloc[0]) and np.isnan(out.iloc[1])
    assert out.iloc[2:].tolist() == pytest.approx([2.0, 3.0, 4.0, 5.0])


def test_wilder_atr_seed_and_recurrence():
    # TR = [2, 2, 4, 1] by construction (see bar TR comments inline below).
    h = pd.Series([10.0, 11, 13, 12])
    l = pd.Series([8.0, 9, 9, 11])
    c = pd.Series([9.0, 10, 12, 11.5])
    out = wilder_atr(h, l, c, period=3)
    assert np.isnan(out.iloc[0]) and np.isnan(out.iloc[1])
    assert out.iloc[2] == pytest.approx((2 + 2 + 4) / 3)  # simple-mean seed
    assert out.iloc[3] == pytest.approx(((2 + 2 + 4) / 3 * 2 + 1) / 3)


def test_wilder_atr_constant_range():
    n = 20
    close = pd.Series(np.arange(n, dtype=float) + 100)
    out = wilder_atr(close + 1, close - 1, close, period=14)
    assert np.isnan(out.iloc[12])
    assert out.iloc[13:].tolist() == pytest.approx([2.0] * 7)


def test_kama_masks_first_period_times_10_bars():
    close = pd.Series(np.full(80, 100.0))
    out = kama(close, period=3, fast=5, slow=29)  # mask = 30 bars
    assert out.iloc[:30].isna().all()
    # Constant series: ER=0 each bar, KAMA stays at the constant.
    assert out.iloc[30:].tolist() == pytest.approx([100.0] * 50)


def test_kama_linear_series_recurrence():
    c = [100.0 + i for i in range(60)]
    out = kama(pd.Series(c), period=3, fast=5, slow=29)
    # Independent restatement of QM_IKAMA for a linear ramp (ER=1, sc=fsc=1/3).
    prev, expected = c[2], {}
    for i in range(3, 60):
        sc = 2.0 / 6.0
        prev = sc * sc * (c[i] - prev) + prev
        expected[i] = prev
    assert out.iloc[30] == pytest.approx(expected[30])
    assert out.iloc[-1] == pytest.approx(expected[59])
    assert out.iloc[30:].is_monotonic_increasing


def test_kama_insufficient_data_is_all_nan():
    assert kama(pd.Series([1.0, 2, 3]), period=47).isna().all()


def test_roc_hand_calculated():
    out = roc(pd.Series([100.0, 100, 110, 121]), period=2)
    assert np.isnan(out.iloc[0]) and np.isnan(out.iloc[1])
    assert out.iloc[2] == pytest.approx(10.0)
    assert out.iloc[3] == pytest.approx(21.0)


def test_roc_zero_denominator_is_zero_like_mq5():
    out = roc(pd.Series([0.0, 5.0, 10.0]), period=1)
    assert out.iloc[1] == 0.0  # QM_IROC: denominator 0 -> 0.0, not inf/NaN


def test_crosses():
    a = pd.Series([1.0, 2, 3])
    b = pd.Series([2.0, 2, 2])
    assert crossed_above(a, b) is True   # 3>2 and prev 2<=2
    assert crossed_below(a, b) is False
    assert crossed_below(pd.Series([1.0, 3, 2]), pd.Series([2.0, 2, 2.5])) is True


def test_cross_with_nan_is_false():
    a = pd.Series([np.nan, 3.0])
    b = pd.Series([2.0, 2.0])
    assert crossed_above(a, b) is False


def test_rising_falling_n_bars():
    up = pd.Series([1.0, 2, 3, 4])
    assert is_rising(up, 2) is True    # 4>3>2
    assert is_rising(up, 3) is True
    assert is_falling(up, 2) is False
    assert is_falling(pd.Series([4.0, 3, 2, 1]), 3) is True
    assert is_rising(pd.Series([1.0, 2, 2, 4]), 2) is False  # flat step breaks strict
    assert is_rising(pd.Series([np.nan, 1.0, 2.0]), 2) is False


def _s0_frame():
    # 120 flat, 10-bar dip to 90, then +1/bar rise; signal at this truncation.
    low = [100.0] * 120 + [100.0 - (i + 1) for i in range(10)]
    low += [90.0 + (i + 1) for i in range(80)]
    low = low[:145]  # last index 144, verified trigger point
    return pd.DataFrame({
        "open": [x + 1 for x in low], "high": [x + 2 for x in low],
        "low": low, "close": [x + 1.5 for x in low],
    })


def test_s0_long_trigger_and_distances():
    r = evaluate_s0(_s0_frame())
    assert r["signal"] == 1
    assert r["close"] == pytest.approx(106.5)
    assert r["sl_dist"] == pytest.approx(config.S0_SL_MULT * r["atr"])
    assert r["tp_dist"] == pytest.approx(config.S0_TP_MULT * r["sl_dist"])
    assert r["sl"] == pytest.approx(r["close"] - r["sl_dist"])
    assert r["tp"] == pytest.approx(r["close"] + r["tp_dist"])


def test_s1_long_trigger_and_distances():
    # 520 flat at 100, 5-bar dip to 95, then +1/bar; ROC(46) crosses 0 at idx 530.
    close = [100.0] * 520 + [100.0 - (i + 1) for i in range(5)]
    close += [95.0 + (i + 1) for i in range(30)]
    close = close[:531]
    df = pd.DataFrame({
        "open": close, "high": [c + 1 for c in close],
        "low": [c - 1 for c in close], "close": close,
    })
    r = evaluate_s1(df)
    assert r["signal"] == 1
    assert r["indicators"]["ROC"] == pytest.approx(1.0)
    assert r["sl_dist"] == pytest.approx(config.S1_SL_MULT * r["atr"])
    assert r["tp_dist"] == pytest.approx(config.S1_TP_MULT * r["sl_dist"])
    assert r["sl"] == pytest.approx(r["close"] - r["sl_dist"])
    assert r["tp"] == pytest.approx(r["close"] + r["tp_dist"])


def test_flat_series_no_signal_either_strategy():
    df = pd.DataFrame({
        "open": [100.0] * 600, "high": [101.0] * 600,
        "low": [99.0] * 600, "close": [100.0] * 600,
    })
    assert evaluate_s0(df)["signal"] == 0
    assert evaluate_s1(df)["signal"] == 0
    # Hypothetical distances are still reportable from ATR.
    assert evaluate_s0(df)["sl_dist"] > 0


def test_et_session_windows():
    from datetime import datetime
    fri_1259 = datetime(2026, 12, 18, 12, 59, tzinfo=config.ET)  # Friday
    fri_1300 = datetime(2026, 12, 18, 13, 0, tzinfo=config.ET)
    mon_0259 = datetime(2026, 12, 14, 2, 59, tzinfo=config.ET)
    mon_0300 = datetime(2026, 12, 14, 3, 0, tzinfo=config.ET)
    mon_1700 = datetime(2026, 12, 14, 17, 0, tzinfo=config.ET)
    assert entry_window_ok("S0", fri_1259) is True
    assert entry_window_ok("S0", fri_1300) is False  # Friday cutoff
    assert entry_window_ok("S1", fri_1300) is False  # cutoff applies to both
    assert entry_window_ok("S1", mon_0259) is True   # S1 all day
    assert entry_window_ok("S0", mon_0259) is False
    assert entry_window_ok("S0", mon_0300) is True
    assert entry_window_ok("S0", mon_1700) is False  # window end exclusive
    assert config.friday_flatten_due(datetime(2026, 12, 18, 15, 0, tzinfo=config.ET)) is True
    assert config.friday_flatten_due(fri_1300) is False
