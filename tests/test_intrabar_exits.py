from datetime import datetime
from types import SimpleNamespace

from src import bot, config, ibkr
from src.state import BotState, VirtualPosition


class FakeTicker:
    def __init__(self, bid=None, ask=None, last=None, marketDataType=1, time=None):
        self.bid = bid
        self.ask = ask
        self.last = last
        self.marketDataType = marketDataType
        self.time = time
        self.halted = False


class FakeIB:
    def __init__(self, ticker=None, positions_qty=0.0):
        self.ticker = ticker or FakeTicker()
        self.requests = []
        self.cancels = []
        self.hist_requests = []
        self.disconnects = 0
        self.positions_qty = positions_qty
        self._connected = True

    def isConnected(self):
        return self._connected

    def qualifyContracts(self, *contracts):
        for c in contracts:
            c.conId = 51529211
        return list(contracts)

    def reqMktData(self, contract, genericTickList="", snapshot=False,
                   regulatorySnapshot=False):
        self.requests.append(contract.exchange)
        return self.ticker

    def cancelMktData(self, contract):
        self.cancels.append(contract.exchange)
        return True

    def reqHistoricalData(self, contract, **kwargs):
        self.hist_requests.append(kwargs)
        raise AssertionError("intrabar polling must not call reqHistoricalData")

    def positions(self, account=""):
        return [SimpleNamespace(position=self.positions_qty,
                                contract=SimpleNamespace(symbol="GLD"))]

    def disconnect(self):
        self.disconnects += 1


def _contract():
    return SimpleNamespace(symbol="GLD", exchange="SMART")


def _et(h, m, s=0):
    return datetime(2026, 12, 22, h, m, s, tzinfo=config.ET)


def _state_long():
    return BotState(s1=VirtualPosition(side=1, qty=5, entry_price=100.0,
                                       sl_price=95.0, tp_price=110.0))


def test_position_stream_subscribes_only_when_open_and_cancels_flat():
    ib = FakeIB(FakeTicker(bid=100.0, ask=100.1, last=100.0))
    stream = ibkr.PositionStream(ib, _contract(), clock=lambda: 0.0)
    stream.sync(False, now_et=_et(10, 0))
    assert ib.requests == [] and not stream.active
    stream.sync(True, now_et=_et(10, 0))
    assert ib.requests == ["SMART"] and stream.active
    stream.sync(False, now_et=_et(10, 1))
    assert ib.cancels == ["SMART"] and not stream.active


def test_position_stream_uses_arca_outside_rth_and_smart_fallback():
    clock = [0.0]
    ib = FakeIB(FakeTicker(bid=None, ask=None))
    stream = ibkr.PositionStream(ib, _contract(), clock=lambda: clock[0])
    stream.sync(True, now_et=_et(8, 0))
    assert ib.requests == ["ARCA"]
    stream.sync(False)

    ib2 = FakeIB(FakeTicker(bid=None, ask=None))
    stream2 = ibkr.PositionStream(ib2, _contract(), clock=lambda: clock[0])
    stream2.sync(True, now_et=_et(10, 0))
    assert ib2.requests == ["SMART"]
    clock[0] = 3.0
    stream2.sync(True, now_et=_et(10, 0))
    assert ib2.requests == ["SMART", "ARCA"] and ib2.cancels == ["SMART"]


def test_position_stream_ignores_delayed_and_stale_ticks():
    ib = FakeIB(FakeTicker(bid=100.0, ask=100.1, last=100.0, marketDataType=3))
    stream = ibkr.PositionStream(ib, _contract())
    stream.sync(True, now_et=_et(10, 0))
    assert stream.quote() is None
    stream.ticker = FakeTicker(bid=float("nan"), ask=-1.0, last=0.0, marketDataType=1)
    assert stream.quote() is None
    stream.ticker = FakeTicker(bid=100.0, ask=100.1, last=100.0, marketDataType=2)
    assert stream.quote() is None


def test_intrabar_long_sl_tp_and_sl_first_priority():
    assert bot.evaluate_intrabar_exit(1, 95.0, 110.0, bid=94.9, ask=95.0) == (
        94.9, "INTRABAR_SL")
    assert bot.evaluate_intrabar_exit(1, 95.0, 110.0, bid=110.1, ask=110.2) == (
        110.1, "INTRABAR_TP")
    # Bid unavailable -> last fallback.
    assert bot.evaluate_intrabar_exit(1, 95.0, 110.0, bid=None, ask=None,
                                      last=94.5) == (94.5, "INTRABAR_SL")
    # Inverted boundaries make both true: SL wins.
    assert bot.evaluate_intrabar_exit(1, 105.0, 100.0, bid=102.0, ask=102.1) == (
        102.0, "INTRABAR_SL")


def test_intrabar_short_sl_tp_and_sl_first_priority():
    assert bot.evaluate_intrabar_exit(-1, 105.0, 95.0, bid=104.9, ask=105.1) == (
        105.1, "INTRABAR_SL")
    assert bot.evaluate_intrabar_exit(-1, 105.0, 95.0, bid=94.8, ask=94.9) == (
        94.9, "INTRABAR_TP")
    assert bot.evaluate_intrabar_exit(-1, 105.0, 95.0, bid=None, ask=None,
                                      last=105.5) == (105.5, "INTRABAR_SL")
    assert bot.evaluate_intrabar_exit(-1, 95.0, 100.0, bid=97.0, ask=97.1) == (
        97.1, "INTRABAR_SL")


def test_intrabar_blocked_spread_keeps_state_then_retries(tmp_path, monkeypatch):
    state_path = tmp_path / "state_dry.json"
    fills = tmp_path / "fills.csv"
    events = []
    monkeypatch.setattr(bot, "FILLS_PATH", fills)
    monkeypatch.setattr(bot, "event_log", events.append)
    state = _state_long()
    state.save(state_path)
    ib = FakeIB(positions_qty=5.0)
    contract = SimpleNamespace(symbol="GLD")

    wide = {"bid": 94.0, "ask": 94.6, "last": 94.2, "spread": 0.6,
            "is_delayed": False, "source": "live", "source_tier": "stream_smart"}
    assert bot.handle_intrabar_exits(ib, contract, state, wide, mode="live",
                                     state_path=state_path) == []
    assert state.s1.side == 1 and state.s1.qty == 5
    assert BotState.load(state_path).s1.side == 1
    assert any("INTRABAR_BLOCKED" in e for e in events)

    calls = []
    def fake_execute(ib_, contract_, delta, quote, **kwargs):
        calls.append((delta, kwargs.get("mode")))
        return {"status": "Filled", "filled_qty": abs(delta), "avg_fill_price": 94.0,
                "limit_price": 93.95, "commission": 1.3, "commission_complete": True,
                "slippage_vs_signal_close": 0.2}
    monkeypatch.setattr(bot, "execute_delta", fake_execute)
    tight = dict(wide, ask=94.1, spread=0.1)
    out = bot.handle_intrabar_exits(ib, contract, state, tight, mode="live",
                                    state_path=state_path)
    assert out and "INTRABAR_SL" in out[0]
    assert state.s1.is_flat and BotState.load(state_path).s1.is_flat
    assert calls == [(-5, "live")]
    assert fills.exists() and "INTRABAR_SL" in fills.read_text()


def test_intrabar_unfilled_order_rolls_back_state(tmp_path, monkeypatch):
    state_path = tmp_path / "state_dry.json"
    monkeypatch.setattr(bot, "FILLS_PATH", tmp_path / "fills.csv")
    monkeypatch.setattr(bot, "event_log", lambda msg: None)
    state = _state_long()
    state.save(state_path)
    ib = FakeIB(positions_qty=5.0)
    monkeypatch.setattr(bot, "execute_delta", lambda *a, **k: {
        "status": "Cancelled", "filled_qty": 0})
    q = {"bid": 94.0, "ask": 94.1, "last": 94.0, "spread": 0.1,
         "is_delayed": False, "source": "live", "source_tier": "stream_smart"}
    assert bot.handle_intrabar_exits(ib, SimpleNamespace(symbol="GLD"), state, q,
                                     mode="live", state_path=state_path) == []
    assert state.s1.side == 1 and state.s1.qty == 5
    assert BotState.load(state_path).s1.side == 1


def test_sleep_loop_polls_open_position_never_history_and_reconnects(tmp_path, monkeypatch):
    now = [datetime(2026, 12, 22, 15, 0, 18, tzinfo=config.ET)]
    monkeypatch.setattr(bot, "datetime",
                        SimpleNamespace(now=lambda tz=None: now[0].astimezone(tz) if tz else now[0]))
    sleeps = []
    def fake_sleep(seconds, ib=None):
        sleeps.append(seconds)
        from datetime import timedelta
        now[0] = now[0] + timedelta(seconds=seconds)
    monkeypatch.setattr(bot, "_sleep", fake_sleep)
    events = []
    monkeypatch.setattr(bot, "event_log", events.append)

    old = FakeIB(FakeTicker(bid=100.0, ask=100.1, last=100.0), positions_qty=5.0)
    fresh = FakeIB(FakeTicker(bid=100.0, ask=100.1, last=100.0), positions_qty=5.0)
    def is_connected():
        return now[0] < _et(15, 30)
    old.isConnected = is_connected
    fresh.RequestTimeout = 0
    contract = _contract()
    new_contract = SimpleNamespace(symbol="GLD", exchange="SMART")
    monkeypatch.setattr(bot, "connect_ib", lambda readonly=True: fresh)
    monkeypatch.setattr(bot, "gld_contract", lambda ib_: new_contract)

    liveness_times = []
    orig_lc = bot.liveness_checkpoint
    def lc(*a, **k):
        liveness_times.append(now[0])
        return orig_lc(*a, **k)
    monkeypatch.setattr(bot, "liveness_checkpoint", lc)
    # Avoid writing fills/events during polls.
    monkeypatch.setattr(bot, "handle_intrabar_exits", lambda *a, **k: [])

    state = _state_long()
    state_path = tmp_path / "state_dry.json"
    ib_out, contract_out = bot.sleep_until_next_cycle(
        10, ib=old, mode="live", readonly=False, state=state,
        contract=contract, state_path=state_path, sl_poll_sec=30)
    assert ib_out is fresh and contract_out is new_contract
    assert liveness_times == [_et(15, 30), _et(15, 40), _et(15, 50), _et(15, 55)]
    assert now[0] == _et(16, 0, 10)
    assert old.requests[0] == "SMART" and old.cancels
    assert fresh.requests and fresh.requests[0] == "SMART"
    assert old.hist_requests == [] and fresh.hist_requests == []
    assert len([s for s in sleeps if s > 0]) > 50

def test_intrabar_partial_fill_keeps_remaining_position_and_records_fill(tmp_path, monkeypatch):
    state_path = tmp_path / "state_dry.json"
    fills = tmp_path / "fills.csv"
    monkeypatch.setattr(bot, "FILLS_PATH", fills)
    events = []
    monkeypatch.setattr(bot, "event_log", events.append)
    state = _state_long()
    state.save(state_path)
    ib = FakeIB(positions_qty=5.0)
    calls = []
    def fake_execute(ib_, contract_, delta, quote, **kwargs):
        calls.append(delta)
        return {"status": "Cancelled", "filled_qty": 2, "avg_fill_price": 94.2,
                "limit_price": 93.95, "commission": 1.3, "commission_complete": True,
                "slippage_vs_signal_close": 0.2}
    monkeypatch.setattr(bot, "execute_delta", fake_execute)
    q = {"bid": 94.0, "ask": 94.1, "last": 94.0, "spread": 0.1,
         "is_delayed": False, "source": "live", "source_tier": "stream_smart"}
    assert bot.handle_intrabar_exits(ib, SimpleNamespace(symbol="GLD"), state, q,
                                     mode="live", state_path=state_path) == []
    assert calls == [-5]
    assert state.s1.side == 1 and state.s1.qty == 3
    persisted = BotState.load(state_path)
    assert persisted.s1.side == 1 and persisted.s1.qty == 3
    assert fills.exists()
    text = fills.read_text()
    assert "intrabar partial exit" in text and "Cancelled" in text and "94.2" in text
    assert any("partial exit" in e and "2/5" in e for e in events)


def test_intrabar_fill_log_failure_does_not_stop_handler(tmp_path, monkeypatch):
    state_path = tmp_path / "state_dry.json"
    monkeypatch.setattr(bot, "FILLS_PATH", tmp_path / "fills.csv")
    events = []
    monkeypatch.setattr(bot, "event_log", events.append)
    monkeypatch.setattr(bot, "_append_csv",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("read-only")))
    state = _state_long()
    state.save(state_path)
    ib = FakeIB(positions_qty=5.0)
    monkeypatch.setattr(bot, "execute_delta", lambda *a, **k: {
        "status": "Filled", "filled_qty": 5, "avg_fill_price": 94.0,
        "limit_price": 93.95, "commission": 1.3, "commission_complete": True,
        "slippage_vs_signal_close": 0.2})
    q = {"bid": 94.0, "ask": 94.1, "last": 94.0, "spread": 0.1,
         "is_delayed": False, "source": "live", "source_tier": "stream_smart"}
    out = bot.handle_intrabar_exits(ib, SimpleNamespace(symbol="GLD"), state, q,
                                    mode="live", state_path=state_path)
    assert out and "INTRABAR_SL" in out[0]
    assert state.s1.is_flat and BotState.load(state_path).s1.is_flat
    assert any("FILL_LOG_FAILED" in e and "read-only" in e for e in events)


def test_intrabar_halt_all_blocks_exit_but_plain_kill_switch_allows_it(tmp_path, monkeypatch):
    state_path = tmp_path / "state_dry.json"
    kill_path = tmp_path / "KILL_SWITCH"
    kill_path.write_text("enabled\n")
    monkeypatch.setattr(bot, "FILLS_PATH", tmp_path / "fills.csv")
    events = []
    monkeypatch.setattr(bot, "event_log", events.append)
    state = _state_long()
    state.save(state_path)
    ib = FakeIB(positions_qty=5.0)
    monkeypatch.setattr(bot, "execute_delta",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not trade")))
    q = {"bid": 94.0, "ask": 94.1, "last": 94.0, "spread": 0.1,
         "is_delayed": False, "source": "live", "source_tier": "stream_smart"}
    assert bot.handle_intrabar_exits(ib, SimpleNamespace(symbol="GLD"), state, q,
                                     mode="live", state_path=state_path,
                                     halt_all=True, kill_path=kill_path) == []
    assert state.s1.side == 1 and state.s1.qty == 5
    assert any("INTRABAR_BLOCKED halt_all" in e for e in events)

    monkeypatch.setattr(bot, "execute_delta", lambda *a, **k: {
        "status": "Filled", "filled_qty": 5, "avg_fill_price": 94.0})
    out = bot.handle_intrabar_exits(ib, SimpleNamespace(symbol="GLD"), state, q,
                                    mode="live", state_path=state_path,
                                    halt_all=False, kill_path=kill_path)
    assert out and "INTRABAR_SL" in out[0] and state.s1.is_flat


def test_intrabar_adopts_external_flatten_and_skips_open_order_retry(tmp_path, monkeypatch):
    state_path = tmp_path / "state_dry.json"
    monkeypatch.setattr(bot, "FILLS_PATH", tmp_path / "fills.csv")
    events = []
    monkeypatch.setattr(bot, "event_log", events.append)
    monkeypatch.setattr(bot, "execute_delta",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not trade")))
    state = _state_long()
    state.save(state_path)
    BotState().save(state_path)  # operator flatten cleared persisted state
    ib = FakeIB(positions_qty=0.0)
    q = {"bid": 94.0, "ask": 94.1, "last": 94.0, "spread": 0.1,
         "is_delayed": False, "source": "live", "source_tier": "stream_smart"}
    assert bot.handle_intrabar_exits(ib, SimpleNamespace(symbol="GLD"), state, q,
                                     mode="live", state_path=state_path) == []
    assert state.s1.is_flat
    assert any("STATE_DISK_SYNC" in e for e in events)

    state = _state_long()
    state.save(state_path)
    ib.openOrders = lambda: [SimpleNamespace(contract=SimpleNamespace(symbol="GLD"))]
    assert bot.handle_intrabar_exits(ib, SimpleNamespace(symbol="GLD"), state, q,
                                     mode="live", state_path=state_path) == []
    assert state.s1.side == 1 and state.s1.qty == 5
    assert any("unresolved open GLD order" in e for e in events)


def test_connect_ib_sets_bounded_request_timeout(monkeypatch):
    seen = {}
    class StubIB:
        def __init__(self):
            self.RequestTimeout = 0
        def connect(self, *a, **k):
            seen["timeout"] = self.RequestTimeout
    monkeypatch.setattr(ibkr, "IB", StubIB)
    ib = ibkr.connect_ib()
    assert ib.RequestTimeout == 10.0 and seen["timeout"] == 10.0


def test_fill_status_normalizes_booleans():
    assert bot._fill_status(True) == "Filled"
    assert bot._fill_status(False) == "Failed"
    assert bot._fill_status("True") == "Filled"
    assert bot._fill_status("False") == "Failed"
    assert bot._fill_status("Cancelled") == "Cancelled"
