import pandas as pd
import pytest

from src import config
from src.replay import commission, evaluate_bar_exit, shares_for_risk, simulate
from src.state import (
    BotState,
    VirtualPosition,
    compute_net_delta,
    entry_allowed,
    is_friday_close,
    is_friday_no_entry,
    is_s0_entry_window,
)


def _et(*a):
    return pd.Timestamp(*a, tz="America/New_York")


def test_net_delta_hedged_offsetting_positions():
    state = BotState(
        s0=VirtualPosition(side=1, qty=10),
        s1=VirtualPosition(side=-1, qty=4),
    )
    assert compute_net_delta(state, 0) == {"target_net": 6, "current": 0.0, "delta": 6}
    # Exact offset -> flat target.
    flat = BotState(s0=VirtualPosition(side=1, qty=5),
                    s1=VirtualPosition(side=-1, qty=5))
    assert compute_net_delta(flat, 5)["delta"] == -5
    assert compute_net_delta(BotState(), 0)["delta"] == 0


def test_state_roundtrip(tmp_path):
    state = BotState(s0=VirtualPosition(side=-1, qty=3, entry_price=300.0,
                                        sl_price=310.0, tp_price=280.0,
                                        opened_at="2026-12-21T10:00:00-05:00"))
    p = tmp_path / "state.json"
    state.save(p)
    loaded = BotState.load(p)
    assert loaded.s0.signed_qty == -3
    assert loaded.s0.sl_price == 310.0 and loaded.s1.is_flat
    assert BotState.load(tmp_path / "missing.json").s0.is_flat


def test_s0_entry_window_et():
    assert is_s0_entry_window(_et(2026, 12, 14, 2, 59).to_pydatetime()) is False  # Mon
    assert is_s0_entry_window(_et(2026, 12, 14, 3, 0).to_pydatetime()) is True
    assert is_s0_entry_window(_et(2026, 12, 14, 16, 59).to_pydatetime()) is True
    assert is_s0_entry_window(_et(2026, 12, 14, 17, 0).to_pydatetime()) is False
    assert entry_allowed("S1", _et(2026, 12, 14, 2, 59).to_pydatetime()) is True  # S1 all day


def test_friday_cutoffs_et():
    fri_1259 = _et(2026, 12, 18, 12, 59).to_pydatetime()  # Friday
    fri_1300 = _et(2026, 12, 18, 13, 0).to_pydatetime()
    fri_1500 = _et(2026, 12, 18, 15, 0).to_pydatetime()
    assert is_friday_no_entry(fri_1259) is False
    assert is_friday_no_entry(fri_1300) is True
    assert entry_allowed("S0", fri_1300) is False
    assert entry_allowed("S1", fri_1300) is False  # cutoff applies to both
    assert is_friday_close(fri_1300) is False
    assert is_friday_close(fri_1500) is True
    assert config.friday_flatten_due(fri_1500) is True


def test_sl_first_when_bar_hits_both():
    # Long: bar range covers both SL (95) and TP (110) -> stop fills first.
    assert evaluate_bar_exit(1, 95.0, 110.0, high=115.0, low=90.0) == (95.0, "SL")
    # Short mirror.
    assert evaluate_bar_exit(-1, 110.0, 95.0, high=115.0, low=90.0) == (110.0, "SL")
    assert evaluate_bar_exit(1, 95.0, 110.0, high=111.0, low=100.0) == (110.0, "TP")
    assert evaluate_bar_exit(1, 95.0, 110.0, high=105.0, low=100.0) is None


def test_sizing_and_commission():
    assert shares_for_risk(3.0) == 33          # floor(100/3)
    assert shares_for_risk(0.4) == 250
    assert shares_for_risk(150.0) == 1         # min 1 share
    assert shares_for_risk(0) == 0
    assert commission(50) == pytest.approx(1.30)   # minimum binds
    assert commission(200) == pytest.approx(2.00)


def test_simulate_sl_first_and_next_open_fill():
    # Signal long at bar0 (close 100, ATR 10 -> SL dist 34 (S1 mult), TP 2.9x).
    # Entry at bar1 open=101. Bar1 range hits both SL and TP -> SL_FIRST exit at SL.
    df = pd.DataFrame({
        "date": pd.date_range("2026-12-14 09:00", periods=3, freq="h", tz="America/New_York"),
        "open": [100.0, 101.0, 102.0],
        "high": [102.0, 200.0, 103.0],
        "low": [99.0, 0.0, 101.0],
        "close": [100.0, 150.0, 102.0],
    })
    signals = pd.Series([1, 0, 0])
    atr = pd.Series([10.0, 10.0, 10.0])
    trades = simulate(df, "S1", signals, atr, config.S1_SL_MULT, config.S1_TP_MULT)
    assert len(trades) == 1
    t = trades[0]
    assert t["entry_price"] == 101.0                       # next bar open fill
    assert t["exit_reason"] == "SL"                        # SL_FIRST
    assert t["exit_price"] == pytest.approx(100.0 - 34.0)  # from signal-bar close
    assert t["qty"] == shares_for_risk(34.0)
