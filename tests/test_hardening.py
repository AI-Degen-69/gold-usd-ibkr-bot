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


def test_preflight_verdict_fails_tier3_bid_ask_quote():
    q = dict(GREEN_QUOTE, source_tier="tier3_bid_ask")
    checks = make_checks(cash_usd=44000.0, had_error_321=False, quote=q,
                         had_error_2188=False, ibkr_qty=0, target_net=0)
    v = verdict(checks)
    assert v["ready"] is False and "3_realtime_quote" in v["failing"]


def test_run_cycle_blocks_tier3_bid_ask_entry(tmp_path, monkeypatch):
    fake_ib = _patch_cycle_env(monkeypatch, tmp_path)
    monkeypatch.setattr(bot, "get_quote", lambda ib, c: {
        "bid": 100.0, "ask": 100.2, "last": 100.1, "spread": 0.2,
        "is_delayed": False, "source": "bid_ask", "source_tier": "tier3_bid_ask",
        "market_data_type": None})
    state = BotState()
    state.save = lambda *a, **k: None
    row = bot.run_cycle(fake_ib, SimpleNamespace(symbol="GLD"), state, mode="dry-run",
                        kill_path=tmp_path / "nope")
    assert "dry-run guard preview" in row["notes"]
    assert "BID_ASK" in row["notes"]


def _patch_cycle_env(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "AUDIT_PATH", tmp_path / "audit.csv")
    monkeypatch.setattr(bot, "fetch_gld_h1", lambda ib, c: _signal_frame_s1())
    monkeypatch.setattr(bot, "get_quote", lambda ib, c: {
        "bid": 100.0, "ask": 100.2, "last": 100.1, "spread": 0.2,
        "is_delayed": False, "source": "live", "market_data_type": 1})
    monkeypatch.setattr(bot, "entry_allowed", lambda name, now: True)
    monkeypatch.setattr(bot, "is_friday_close", lambda now: False)
    return SimpleNamespace(positions=lambda account="": [],
                           accountSummary=lambda: [])


def test_dry_run_state_isolation_and_cycle2_no_halt(tmp_path, monkeypatch):
    import json as _json
    fake_ib = _patch_cycle_env(monkeypatch, tmp_path)
    live_state = tmp_path / "state.json"
    sentinel = '{"s0": {"side": 0}, "note": "live-untouched"}'
    live_state.write_text(sentinel)
    dry_state = tmp_path / "state_dry.json"
    state = BotState.load(dry_state)  # missing file -> flat
    contract = SimpleNamespace(symbol="GLD")
    row1 = bot.run_cycle(fake_ib, contract, state, mode="dry-run",
                         kill_path=tmp_path / "nope", state_path=dry_state)
    assert state.s1.side == 1 and state.s1.qty > 0
    # Dry state written; live state untouched.
    assert dry_state.exists()
    assert _json.loads(dry_state.read_text())["s1"]["side"] == 1
    assert live_state.read_text() == sentinel
    # Cycle 2: IBKR still 0 vs virtual long -> RECON_DRY_MODE informational, NOT a halt.
    row2 = bot.run_cycle(fake_ib, contract, state, mode="dry-run",
                         kill_path=tmp_path / "nope", state_path=dry_state)
    assert "RECON_DRY_MODE" in row2["notes"]
    assert "CRITICAL" not in row2["notes"]
    assert state.s1.side == 1  # position carried, not halted/cleared


def test_live_state_and_critical_recon_halt(tmp_path, monkeypatch):
    fake_ib = _patch_cycle_env(monkeypatch, tmp_path)
    live_state = tmp_path / "state.json"
    # Pre-existing live virtual long 5 on S0; IBKR reports 0 -> mismatch must halt in --live.
    state = BotState(s0=VirtualPosition(side=1, qty=5, entry_price=100.0,
                                        sl_price=90.0, tp_price=130.0))
    row = bot.run_cycle(fake_ib, SimpleNamespace(symbol="GLD"), state, mode="live",
                        kill_path=tmp_path / "nope", state_path=live_state)
    assert "CRITICAL" in row["notes"]
    assert "HALTED" in row["hypothetical_order"]
    assert state.s1.is_flat  # new S1 entry blocked by the halt
    assert live_state.exists()  # live mode writes state.json


def test_check_live_ready_exit_codes(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "check_live_ready", "scripts/check_live_ready.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.exit_code(True) == 0 and mod.exit_code(False) == 1

    class FakeEvent:
        def __iadd__(self, other):
            return self

    class FakeIB:
        def __init__(self):
            self.errorEvent = FakeEvent()
        def connect(self, *a, **k): pass
        def managedAccounts(self): return ["U3314869"]
        def disconnect(self): pass

    green = [{"name": "1_x", "ok": True, "detail": ""}]
    red = [{"name": "3_realtime_quote", "ok": False, "detail": "delayed"}]
    contract = SimpleNamespace(symbol="GLD")
    monkeypatch.setattr(mod, "IB", FakeIB)
    monkeypatch.setattr(mod, "gld_contract", lambda ib: contract)
    monkeypatch.setattr(mod, "BotState", SimpleNamespace(load=lambda p=None: BotState()))
    monkeypatch.setattr(mod, "collect_checks", lambda *a: green)
    assert mod.main() == 0
    monkeypatch.setattr(mod, "collect_checks", lambda *a: red)
    assert mod.main() == 1


def _et_dt(h, m, s):
    return pd.Timestamp(2026, 12, 22, h, m, s, tz="America/New_York").to_pydatetime()


def test_next_wake_examples_from_audit():
    # The exact drift cases from the soak audit.
    assert bot.next_wake(_et_dt(15, 17, 25), 915) == _et_dt(16, 15, 15)
    assert bot.sleep_seconds(_et_dt(15, 17, 25), 915) == 3470
    assert bot.next_wake(_et_dt(15, 0, 18), 10) == _et_dt(16, 0, 10)
    assert bot.sleep_seconds(_et_dt(15, 0, 18), 10) == 3592


def test_next_wake_zero_cumulative_drift():
    # Consecutive cycles (each finishing ~10s after its wake) stay anchored
    # at :15:15 / :00:10 forever — no +15min/hour drift.
    now = _et_dt(15, 17, 25)
    for _ in range(5):
        wake = bot.next_wake(now, 915)
        assert (wake.minute, wake.second) == (15, 15)
        assert (wake - wake.replace(minute=0, second=0, microsecond=0)).total_seconds() == 915
        now = wake + pd.Timedelta(seconds=10).to_pytimedelta()
    now = _et_dt(15, 0, 18)
    for _ in range(5):
        wake = bot.next_wake(now, 10)
        assert (wake.minute, wake.second) == (0, 10)
        now = wake + pd.Timedelta(seconds=10).to_pytimedelta()


def test_next_wake_boundary_floor():
    # 1s before the anchored wake: floor pushes to the next hour, never busy-loops.
    assert bot.sleep_seconds(_et_dt(16, 15, 14), 915) >= 5
    assert bot.next_wake(_et_dt(16, 15, 14), 915) == _et_dt(17, 15, 15)


def test_liveness_checkpoints_before_h1_wake_without_drift():
    # :30/:40/:50/:55 before the :00:10 wake; wake itself never shifts.
    now = _et_dt(15, 0, 18)
    wake = bot.next_wake(now, 10)
    assert wake == _et_dt(16, 0, 10)
    assert bot.next_liveness_checkpoints(now, wake) == [
        _et_dt(15, 30, 0), _et_dt(15, 40, 0), _et_dt(15, 50, 0), _et_dt(15, 55, 0)]
    assert bot.next_wake(now, 10) == wake
    # 915s offset: checkpoints stop at the wake, next hour's :30 is past it.
    now = _et_dt(15, 17, 25)
    wake = bot.next_wake(now, 915)
    assert bot.next_liveness_checkpoints(now, wake) == [
        _et_dt(15, 30, 0), _et_dt(15, 40, 0), _et_dt(15, 50, 0), _et_dt(15, 55, 0)]
    # Strictly between: past checkpoints and exact-now are excluded.
    assert bot.next_liveness_checkpoints(_et_dt(15, 32, 0), _et_dt(16, 0, 10)) == [
        _et_dt(15, 40, 0), _et_dt(15, 50, 0), _et_dt(15, 55, 0)]
    assert bot.next_liveness_checkpoints(_et_dt(15, 30, 0), _et_dt(16, 0, 10))[0] == _et_dt(15, 40, 0)
    assert bot.next_liveness_checkpoints(_et_dt(15, 56, 0), _et_dt(16, 0, 10)) == []


def test_liveness_checkpoint_never_trades_and_reconnects(monkeypatch):
    logged = []
    monkeypatch.setattr(bot, "event_log", logged.append)
    monkeypatch.setattr(bot, "run_cycle",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not trade")))
    wake = _et_dt(16, 0, 10)
    ok_ib = SimpleNamespace(isConnected=lambda: True)
    ib, contract = bot.liveness_checkpoint(ok_ib, "live", wake)
    assert ib is ok_ib and contract is None
    assert logged[-1].startswith("LIVENESS ok mode=live connected=True next_cycle=")
    # Disconnected: one clean reconnect, reported connected=False on failure-free path.
    dead = SimpleNamespace(isConnected=lambda: False, disconnect=lambda: None)
    fresh = SimpleNamespace(isConnected=lambda: True)
    seen_timeouts = []
    monkeypatch.setattr(bot, "connect_ib", lambda readonly=True: fresh)
    monkeypatch.setattr(bot, "gld_contract",
                        lambda ib_: seen_timeouts.append(ib_.RequestTimeout) or "GLD")
    ib, contract = bot.liveness_checkpoint(dead, "dry-run", wake, readonly=True)
    assert ib is fresh and contract == "GLD"
    assert "connected=True" in logged[-1]
    assert seen_timeouts and 0 < seen_timeouts[0] <= 30  # qualification is bounded
    # Qualification failure: replacement connection is closed, not leaked.
    closed = []
    orphan = SimpleNamespace(isConnected=lambda: True, disconnect=lambda: closed.append(True))
    monkeypatch.setattr(bot, "connect_ib", lambda readonly=True: orphan)
    monkeypatch.setattr(bot, "gld_contract",
                        lambda ib_: (_ for _ in ()).throw(TimeoutError("qualify hung")))
    ib, contract = bot.liveness_checkpoint(dead, "dry-run", wake, readonly=True)
    assert ib is dead and contract is None and closed == [True]
    assert "connected=False" in logged[-1]


def test_duplicate_bar_noop_same_bar(tmp_path, monkeypatch):
    fake_ib = _patch_cycle_env(monkeypatch, tmp_path)
    dry_state = tmp_path / "state_dry.json"
    state = BotState.load(dry_state)
    contract = SimpleNamespace(symbol="GLD")
    bot.run_cycle(fake_ib, contract, state, mode="dry-run",
                  kill_path=tmp_path / "nope", state_path=dry_state)
    assert state.s1.side == 1 and state.last_processed_bar_time is not None
    qty_after_cycle1 = state.s1.qty
    row2 = bot.run_cycle(fake_ib, contract, state, mode="dry-run",
                         kill_path=tmp_path / "nope", state_path=dry_state)
    assert "NOOP_SAME_BAR" in row2["notes"]
    assert row2["hypothetical_order"] == "NOOP_SAME_BAR"
    assert state.s1.side == 1 and state.s1.qty == qty_after_cycle1  # no re-trigger
    # Persisted across reload.
    assert BotState.load(dry_state).last_processed_bar_time == state.last_processed_bar_time


def test_preflight_verdict_fails_error_2188_and_321_and_cash_and_recon():
    checks = make_checks(cash_usd=100.0, had_error_321=True, quote=GREEN_QUOTE,
                         had_error_2188=True, ibkr_qty=4, target_net=0)
    v = verdict(checks)
    assert v["ready"] is False
    assert v["failing"] == ["1_tws_connected_cash_buffer", "2_write_access_no_error_321",
                            "4_historical_no_error_2188", "5_position_reconciliation"]
