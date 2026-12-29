import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src import bot, config
from src.indicators import is_falling, is_rising, streak_steps
from src.state import BotState
from src.strategies import _cross_usd_detail, diagnose_s0, diagnose_s1, evaluate_s0, evaluate_s1


def _frame(closes, highs=None, lows=None, start="2026-01-01"):
    closes = list(closes)
    if highs is None:
        highs = [c + 1.0 for c in closes]
    if lows is None:
        lows = [c - 1.0 for c in closes]
    dates = pd.date_range(start, periods=len(closes), freq="h", tz="UTC")
    return pd.DataFrame({
        "date": dates,
        "open": closes,
        "high": highs,
        "low": lows,
        "close": closes,
    })


def test_streak_steps_basic_and_nan_break():
    s = pd.Series([10.0, 11.0, 12.0, 13.0])
    assert streak_steps(s, rising=True) == 3
    assert streak_steps(s, rising=False) == 0
    assert is_rising(s, 3) is True
    assert is_rising(s, 4) is False

    down = pd.Series([10.0, 11.0, 10.5, 10.0])
    assert streak_steps(down, rising=False) == 2
    assert streak_steps(down, rising=True) == 0
    assert is_falling(down, 2) is True

    # Flat bar breaks monotonicity
    flat = pd.Series([10.0, 11.0, 11.0, 12.0])
    assert streak_steps(flat, rising=True) == 1

    # NaN breaks the streak
    with_nan = pd.Series([1.0, 2.0, np.nan, 4.0, 5.0])
    assert streak_steps(with_nan, rising=True) == 1

    # Short / invalid indices
    assert streak_steps(pd.Series([1.0]), rising=True) == 0
    assert streak_steps(pd.Series([], dtype=float), rising=True) == 0
    assert streak_steps(s, rising=True, index=0) == 0


def test_diagnose_s0_warmup_and_strict_json():
    df = _frame([100.0 + i * 0.1 for i in range(10)])
    diag = diagnose_s0(df)
    ev = evaluate_s0(df)
    assert diag["signal"] == ev["signal"] == 0
    assert diag["atr14"] is None
    assert diag["atr_valid"] is False
    # Strict JSON forbids NaN/Inf
    encoded = json.dumps(diag, allow_nan=False)
    assert '"strategy": "S0"' in encoded


def test_diagnose_s1_warmup_under_470_bars():
    df = _frame([100.0 + i * 0.1 for i in range(200)])
    diag = diagnose_s1(df)
    ev = evaluate_s1(df)
    assert diag["signal"] == ev["signal"] == 0
    kama_metric = next(m for m in diag["metrics"] if m["id"] == "kama_streak")
    assert kama_metric["warmup"] is True
    assert kama_metric["value"] is None
    json.dumps(diag, allow_nan=False)


def _s0_long_frame():
    # Build a synthetic series where SMA(13) crosses above SMA(45) while SMA(84) rises 2+ bars.
    base = [100.0 + i * 0.2 for i in range(120)]
    dip = [base[-1] - (i + 1) * 0.4 for i in range(20)]
    rally = [dip[-1] + (i + 1) * 1.2 for i in range(25)]
    vals = base + dip + rally
    for end in range(120, len(vals) + 1):
        df = _frame(vals[:end])
        if evaluate_s0(df)["signal"] == 1:
            return df
    pytest.fail("Could not construct S0 long signal fixture")


def test_diagnose_s0_parity_long_and_already_above():
    df = _s0_long_frame()
    ev = evaluate_s0(df)
    diag = diagnose_s0(df)
    assert ev["signal"] == 1
    assert diag["signal"] == 1
    assert diag["long"]["ready"] is True
    assert diag["long"]["met"] == 2
    assert diag["long"]["missing"] == []
    cross_metric = next(m for m in diag["metrics"] if m["id"] == "sma_cross")
    assert cross_metric["crossed"] == "up"
    assert cross_metric["value"] > 0

    # Advance one bar further up: SMA13 is already above SMA45, no fresh cross.
    next_close = float(df["close"].iloc[-1]) + 2.0
    extra = _frame(list(df["close"]) + [next_close])
    ev2 = evaluate_s0(extra)
    diag2 = diagnose_s0(extra)
    assert diag2["signal"] == ev2["signal"]
    cross_up_cond = next(c for c in diag2["long"]["conditions"] if c["id"] == "cross_up")
    if not cross_up_cond["met"]:
        assert "Already above" in cross_up_cond["detail"]
    json.dumps(diag2, allow_nan=False)


def test_diagnose_s1_parity_with_evaluate_s1():
    close = [100.0] * 520 + [100.0 - (i + 1) for i in range(5)]
    close += [95.0 + (i + 1) for i in range(30)]
    close = close[:531]
    df = _frame(close)
    ev = evaluate_s1(df)
    diag = diagnose_s1(df)
    assert ev["signal"] == 1
    assert diag["signal"] == 1
    assert diag["long"]["ready"] is True
    assert diag["long"]["met"] == 2
    assert diag["long"]["missing"] == []
    assert diag["short"]["ready"] is False
    kama_metric = next(m for m in diag["metrics"] if m["id"] == "kama_streak")
    assert kama_metric["warmup"] is False
    assert kama_metric["rising"] >= 3
    roc_metric = next(m for m in diag["metrics"] if m["id"] == "roc_zero")
    assert roc_metric["crossed"] == "up"
    json.dumps(diag, allow_nan=False)


def test_run_cycle_writes_snapshot_next_to_audit_and_survives_io_failure(tmp_path, monkeypatch):
    close = [100.0] * 520 + [100.0 - (i + 1) for i in range(5)]
    close += [95.0 + (i + 1) for i in range(30)]
    df = _frame(close[:531])
    audit = tmp_path / "audit.csv"
    monkeypatch.setattr(bot, "AUDIT_PATH", audit)
    monkeypatch.setattr(bot, "fetch_gld_h1", lambda ib, c: df)
    monkeypatch.setattr(bot, "get_quote", lambda ib, c: {
        "bid": 100.0, "ask": 100.2, "last": 100.1, "spread": 0.2,
        "is_delayed": False, "source": "live", "source_tier": "tier1_smart",
        "market_data_type": 1})
    monkeypatch.setattr(bot, "entry_allowed", lambda name, now: False)
    monkeypatch.setattr(bot, "is_friday_close", lambda now: False)
    fake_ib = SimpleNamespace(
        positions=lambda account="": [],
        accountSummary=lambda: [SimpleNamespace(
            account=config.ACCOUNT_ID, tag="TotalCashValue", value="25000.0")],
    )
    state = BotState()
    state.save = lambda *a, **k: None
    row = bot.run_cycle(fake_ib, SimpleNamespace(symbol="GLD"), state,
                        mode="dry-run", kill_path=tmp_path / "nope")
    snap_path = tmp_path / "strategy_snapshot_dry.json"
    assert snap_path.exists()
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap["mode"] == "dry-run"
    assert snap["source"] == "bot_cycle"
    assert snap["cash_usd"] == pytest.approx(25000.0)
    assert snap["strategies"]["S1"]["signal"] == row["s1_signal"]

    # Snapshot write failure must never abort run_cycle.
    logged = []
    monkeypatch.setattr(bot, "write_snapshot",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(bot, "event_log", lambda msg, *a, **k: logged.append(msg))
    row2 = bot.run_cycle(fake_ib, SimpleNamespace(symbol="GLD"), state,
                         mode="dry-run", kill_path=tmp_path / "nope")
    assert row2["bar_time_et"] == row["bar_time_et"]
    assert any("SNAPSHOT_WRITE_FAILED" in m for m in logged)


def test_cross_usd_detail_exact_zero():
    assert _cross_usd_detail(False, 0.0, 0.0, up=True) == "At $0.00 (needs > 0)"
    assert _cross_usd_detail(False, 0.0, 0.0, up=False) == "At $0.00 (needs < 0)"


def test_diagnose_short_parity_s0_and_s1():
    # Mirror the S0 long frame downwards to trigger S0 short.
    long_df = _s0_long_frame()
    s0_short_df = _frame([200.0 - float(c) for c in long_df["close"]])
    assert evaluate_s0(s0_short_df)["signal"] == -1
    d0 = diagnose_s0(s0_short_df)
    assert d0["signal"] == -1
    assert d0["short"]["ready"] is True
    assert d0["short"]["missing"] == []
    assert d0["long"]["ready"] is False

    # Mirror the S1 long frame downwards to trigger S1 short.
    close_up = [100.0] * 520 + [100.0 - (i + 1) for i in range(5)]
    close_up += [95.0 + (i + 1) for i in range(30)]
    s1_short_df = _frame([200.0 - c for c in close_up[:531]])
    assert evaluate_s1(s1_short_df)["signal"] == -1
    d1 = diagnose_s1(s1_short_df)
    assert d1["signal"] == -1
    assert d1["short"]["ready"] is True
    assert d1["short"]["missing"] == []
    assert d1["long"]["ready"] is False
    json.dumps(d0, allow_nan=False)
    json.dumps(d1, allow_nan=False)
