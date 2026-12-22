from types import SimpleNamespace

import pandas as pd
import pytest

from src import bot
from src.execution import plan_flatten, reconcile_positions
from src.preflight import make_checks, verdict
from src.state import BotState, VirtualPosition


def test_kill_switch_file_detection(tmp_path):
    p = tmp_path / "KILL_SWITCH"
    assert bot.kill_switch_active(p) is False
    p.write_text("stop\n")
    assert bot.kill_switch_active(p) is True


def test_kill_switch_blocks_entries_allows_exits():
    assert bot.entries_blocked(True, False) is True   # plain kill-switch: no entries
    assert bot.exits_allowed(True, False) is True     # exits/flatten still allowed
    assert bot.entries_blocked(True, True) is True
    assert bot.exits_allowed(True, True) is False     # --halt-all stops everything
    assert bot.entries_blocked(False, False) is False


def _signal_frame_s1():
    # S1 long trigger construction from Phase 1 tests (signal at last row).
    close = [100.0] * 520 + [100.0 - (i + 1) for i in range(5)]
    close += [95.0 + (i + 1) for i in range(30)]
    close = close[:531]
    dates = pd.date_range("2026-01-01", periods=len(close), freq="h", tz="UTC")
    return pd.DataFrame({"date": dates, "open": close,
                         "high": [c + 1 for c in close], "low": [c - 1 for c in close],
                         "close": close})


def test_run_cycle_kill_switch_blocks_virtual_entry(tmp_path, monkeypatch):
    kill = tmp_path / "KILL_SWITCH"
    kill.write_text("stop\n")
    audit = tmp_path / "audit.csv"
    monkeypatch.setattr(bot, "AUDIT_PATH", audit)
    monkeypatch.setattr(bot, "fetch_gld_h1", lambda ib, c: _signal_frame_s1())
    monkeypatch.setattr(bot, "get_quote", lambda ib, c: {
        "bid": 100.0, "ask": 100.2, "last": 100.1, "spread": 0.2,
        "is_delayed": False, "source": "live", "market_data_type": 1})
    monkeypatch.setattr(bot, "entry_allowed", lambda name, now: True)
    monkeypatch.setattr(bot, "is_friday_close", lambda now: False)
    fake_ib = SimpleNamespace(positions=lambda account="": [],
                              accountSummary=lambda: [])
    state = BotState()
    state.save = lambda *a, **k: None
    row = bot.run_cycle(fake_ib, SimpleNamespace(symbol="GLD"), state,
                        mode="dry-run", kill_path=kill)
    assert "KILL_SWITCH_ACTIVE" in row["notes"]
    assert state.s1.is_flat  # entry refused
    assert audit.exists() and "KILL_SWITCH_ACTIVE" in audit.read_text()


def test_run_cycle_without_kill_switch_entry_opens(tmp_path, monkeypatch):
    audit = tmp_path / "audit.csv"
    monkeypatch.setattr(bot, "AUDIT_PATH", audit)
    monkeypatch.setattr(bot, "fetch_gld_h1", lambda ib, c: _signal_frame_s1())
    monkeypatch.setattr(bot, "get_quote", lambda ib, c: {
        "bid": 100.0, "ask": 100.2, "last": 100.1, "spread": 0.2,
        "is_delayed": False, "source": "live", "market_data_type": 1})
    monkeypatch.setattr(bot, "entry_allowed", lambda name, now: True)
    monkeypatch.setattr(bot, "is_friday_close", lambda now: False)
    fake_ib = SimpleNamespace(positions=lambda account="": [],
                              accountSummary=lambda: [])
    state = BotState()
    state.save = lambda *a, **k: None
    bot.run_cycle(fake_ib, SimpleNamespace(symbol="GLD"), state, mode="dry-run",
                  kill_path=tmp_path / "nope")
    assert state.s1.side == 1 and 0 < state.s1.qty <= 5  # capped by max_per_strat


def test_plan_flatten_zero_and_nonzero():
    assert plan_flatten(0) == {"position": 0.0, "delta": 0.0, "action": None, "shares": 0}
    assert plan_flatten(7)["delta"] == -7 and plan_flatten(7)["action"] == "SELL"
    assert plan_flatten(-4)["delta"] == 4 and plan_flatten(-4)["action"] == "BUY"
    assert plan_flatten(-4)["shares"] == 4


def test_reconnect_backoff_sequence_and_cap():
    assert [bot.backoff_delay(i) for i in range(6)] == [5, 15, 30, 60, 60, 60]


def test_post_reconnect_reconciliation_and_event_log(tmp_path):
    # After a reconnect the daemon re-reconciles: mismatch -> not ok (entries halted).
    assert reconcile_positions(0, 0)["ok"] is True
    assert reconcile_positions(3, 0)["ok"] is False
    log = tmp_path / "events.log"
    bot.event_log("RECONNECT attempt=1 reconciled_ok=True", path=log)
    assert "RECONNECT" in log.read_text()


GREEN_QUOTE = {"bid": 329.0, "ask": 329.2, "spread": 0.2, "is_delayed": False}


def test_preflight_verdict_all_green():
    checks = make_checks(cash_usd=44000.0, had_error_321=False, quote=GREEN_QUOTE,
                         had_error_2188=False, ibkr_qty=0, target_net=0)
    v = verdict(checks)
    assert v["ready"] is True and v["failing"] == []


def test_preflight_verdict_fails_delayed_quote():
    q = dict(GREEN_QUOTE, is_delayed=True)
    checks = make_checks(cash_usd=44000.0, had_error_321=False, quote=q,
                         had_error_2188=False, ibkr_qty=0, target_net=0)
    v = verdict(checks)
    assert v["ready"] is False and "3_realtime_quote" in v["failing"]


def test_preflight_verdict_fails_error_2188_and_321_and_cash_and_recon():
    checks = make_checks(cash_usd=100.0, had_error_321=True, quote=GREEN_QUOTE,
                         had_error_2188=True, ibkr_qty=4, target_net=0)
    v = verdict(checks)
    assert v["ready"] is False
    assert v["failing"] == ["1_tws_connected_cash_buffer", "2_write_access_no_error_321",
                            "4_historical_no_error_2188", "5_position_reconciliation"]
