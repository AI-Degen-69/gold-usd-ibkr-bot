from types import SimpleNamespace

import pytest

from src import config
from src.execution import (
    build_marketable_limit_order,
    check_pretrade_guards,
    execute_delta,
    reconcile_positions,
)

GOOD_QUOTE = dict(bid=329.0, ask=329.2, spread=0.2, is_delayed=False,
                  cash_total_usd=44000.0)


def guards(**kw):
    base = dict(symbol="GLD", account="U3314869", target_net=3, is_entry=True,
                action="BUY", estimated_cost=990.0, **GOOD_QUOTE)
    base.update(kw)
    return check_pretrade_guards(**base)


def test_marketable_limit_price_math():
    buy = build_marketable_limit_order("BUY", 5, bid=100.0, ask=100.10, account="U3314869")
    assert float(buy.lmtPrice) == 100.15  # ask + 0.05, rounded to cents
    assert buy.action == "BUY" and buy.totalQuantity == 5
    assert buy.tif == "DAY" and buy.outsideRth is True
    assert buy.orderRef == "xau-ibkr-bot" and buy.account == "U3314869"

    sell = build_marketable_limit_order("SELL", 2, bid=100.10, ask=100.20, account="U3314869")
    assert float(sell.lmtPrice) == 100.05  # bid - 0.05

    buy2 = build_marketable_limit_order("BUY", 1, bid=None, ask=100.006, account="U3314869")
    assert float(buy2.lmtPrice) == 100.06  # rounding: 100.006+0.05=100.056 -> 100.06


def test_marketable_limit_rejects_bad_inputs():
    with pytest.raises(ValueError):
        build_marketable_limit_order("BUY", 1, bid=1.0, ask=1.1, account="U21335661")
    with pytest.raises(ValueError):
        build_marketable_limit_order("BUY", 0, bid=1.0, ask=1.1, account="U3314869")
    with pytest.raises(ValueError):
        build_marketable_limit_order("BUY", 1, bid=1.0, ask=None, account="U3314869")
    with pytest.raises(ValueError):
        build_marketable_limit_order("SELL", 1, bid=None, ask=1.1, account="U3314869")


def test_guard_allows_clean_entry():
    r = guards()
    assert r.ok is True and r.reasons == []


def test_guard_blocks_delayed_and_missing_quote_on_entry():
    assert guards(is_delayed=True).ok is False
    r = guards(bid=None, ask=None, spread=None)
    assert r.ok is False and any("missing bid/ask" in x for x in r.reasons)
    r = guards(bid=float("nan"), ask=float("nan"), spread=float("nan"))
    assert r.ok is False


def test_guard_blocks_wide_spread_on_entry():
    r = guards(spread=0.46)
    assert r.ok is False and any("spread" in x for x in r.reasons)
    assert guards(spread=0.45).ok is True  # at cap is allowed


def test_guard_blocks_tier3_bid_ask_bar_on_entry_only():
    r = guards(source_tier="tier3_bid_ask")
    assert r.ok is False and any("BID_ASK" in x for x in r.reasons)
    r = guards(is_entry=False, source_tier="tier3_bid_ask", is_delayed=True, bid=None, ask=None, spread=None)
    assert r.ok is True


def test_guard_exits_permitted_with_wide_spread_and_delayed_quote():
    # Exits / Friday flatten: quote-quality checks skipped entirely.
    r = guards(is_entry=False, is_delayed=True, bid=None, ask=None, spread=9.99)
    assert r.ok is True


def test_guard_max_total_net_shares():
    assert guards(target_net=11).ok is False
    assert guards(target_net=-10).ok is True
    assert guards(target_net=10, max_total_net_shares=10).ok is True


def test_guard_cash_buffer_margin_debt():
    # Cash 5400, buy cost 500 -> remaining 4900 < 5000 buffer: refuse.
    r = guards(cash_total_usd=5400.0, estimated_cost=500.0)
    assert r.ok is False and any("margin-debt" in x for x in r.reasons)
    # Remaining exactly at buffer is allowed.
    assert guards(cash_total_usd=5500.0, estimated_cost=500.0).ok is True
    # Sells are not cash-buffer checked.
    assert guards(action="SELL", cash_total_usd=100.0, estimated_cost=500.0).ok is True
    # Missing cash blocks buys.
    assert guards(cash_total_usd=None).ok is False


def test_guard_wrong_account_and_symbol():
    assert guards(account="U21335661").ok is False
    assert guards(symbol="SPY").ok is False
    # Account/symbol locks apply to exits too.
    assert guards(is_entry=False, symbol="SPY").ok is False
    assert guards(is_entry=False, account="U21335661").ok is False


def test_reconciliation_mismatch_halts():
    assert reconcile_positions(0, 0)["ok"] is True
    r = reconcile_positions(0, 5)
    assert r["ok"] is False and "CRITICAL" in r["message"]
    assert reconcile_positions(-3, 5)["ok"] is False


class FakeWhatIfIB:
    def __init__(self):
        self.orders = []

    def whatIfOrder(self, contract, order):
        self.orders.append((contract, order))
        return SimpleNamespace(status="Submitted", commission=1.30,
                               initMarginChange=340.0, maintMarginChange=340.0,
                               equityWithLoanChange=-340.0, orderId=999)


def test_execute_delta_what_if_preview():
    ib = FakeWhatIfIB()
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 329.0, "ask": 329.2, "last": 329.1}
    t = execute_delta(ib, contract, 3, quote, mode="what_if", signal_bar_close=329.0)
    assert t["mode"] == "what_if" and t["action"] == "BUY" and t["qty"] == 3
    assert t["limit_price"] == 329.25 and t["commission"] == 1.30
    assert t["init_margin_change"] == 340.0
    assert float(ib.orders[0][1].lmtPrice) == 329.25


def test_execute_delta_what_if_sell_preview_slippage_adverse_signed():
    ib = FakeWhatIfIB()
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 100.0, "ask": 100.1, "last": 100.0}
    t = execute_delta(ib, contract, -1, quote, mode="what_if", signal_bar_close=100.0)
    # SELL limit 99.95 below signal 100 is adverse (positive), same as live rows.
    assert t["action"] == "SELL" and t["limit_price"] == 99.95
    assert t["slippage_vs_signal_close"] == pytest.approx(0.05)


def test_execute_delta_marks_missing_commission_incomplete():
    ib = FakeLiveIB(filled=True, commission_delay=20)
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 329.0, "ask": 329.2, "last": 329.1}
    t = execute_delta(ib, contract, 2, quote, mode="live", signal_bar_close=328.5)
    assert t["status"] == "Filled" and t["filled_qty"] == 2
    assert t["commission"] is None
    assert t["commission_complete"] is False


def test_execute_delta_refreshes_status_after_async_wait():
    class LateFillIB:
        def __init__(self):
            self.calls = 0

        def placeOrder(self, contract, order):
            order.orderId = 7
            execution = SimpleNamespace(price=order.lmtPrice, shares=2)
            self.trade = SimpleNamespace(
                order=order,
                fills=[SimpleNamespace(execution=execution, commissionReport=None)],
                orderStatus=SimpleNamespace(status="Submitted", filled=0.0,
                                            avgFillPrice=0.0),
            )
            return self.trade

        def cancelOrder(self, order):
            pass

        def sleep(self, _):
            self.calls += 1
            if self.calls == 3:
                self.trade.orderStatus.status = "Filled"
                self.trade.orderStatus.filled = 2.0
                self.trade.orderStatus.avgFillPrice = self.trade.order.lmtPrice
                execution = SimpleNamespace(price=self.trade.order.lmtPrice, shares=2)
                self.trade.fills = [SimpleNamespace(
                    execution=execution,
                    commissionReport=SimpleNamespace(commissionAndFees=1.30))]

    ib = LateFillIB()
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 329.0, "ask": 329.2, "last": 329.1}
    t = execute_delta(ib, contract, 2, quote, mode="live",
                      signal_bar_close=328.5, wait_sec=1)
    assert t["status"] == "Filled" and t["filled_qty"] == 2
    assert t["commission"] == pytest.approx(1.30)
    assert t["commission_complete"] is True


def test_execute_delta_what_if_exit_fallback_ref():
    ib = FakeWhatIfIB()
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": None, "ask": None, "last": 328.0}
    t = execute_delta(ib, contract, -2, quote, mode="what_if", signal_bar_close=329.0)
    assert t["action"] == "SELL" and t["limit_price"] == 327.95


class FakeLiveIB:
    def __init__(self, filled=True, commission_delay=0):
        self.cancelled = []
        self.placed = []
        self._filled = filled
        self.commission_delay = commission_delay

    def placeOrder(self, contract, order):
        self.placed.append(order)
        order.orderId = 42
        if self._filled:
            status, filled_qty, avg = "Filled", float(order.totalQuantity), order.lmtPrice
            self._exec = SimpleNamespace(price=order.lmtPrice, shares=filled_qty)
            self._report = SimpleNamespace(commissionAndFees=1.30)
            self._pending = self.commission_delay
            fills = ([SimpleNamespace(execution=self._exec, commissionReport=None)]
                     if self.commission_delay else self._make_fills())
        else:
            status, filled_qty, avg, fills = "Submitted", 0.0, 0.0, []
        self.trade = SimpleNamespace(order=order, fills=fills,
                                     orderStatus=SimpleNamespace(status=status, filled=filled_qty,
                                                                 avgFillPrice=avg))
        return self.trade

    def _make_fills(self):
        return [SimpleNamespace(execution=self._exec, commissionReport=self._report)]

    def cancelOrder(self, order):
        self.cancelled.append(order)

    def sleep(self, _):
        if getattr(self, "_pending", 0):
            self._pending -= 1
            if self._pending == 0:
                self.trade.fills = self._make_fills()


def test_execute_delta_live_fill_telemetry_fake():
    ib = FakeLiveIB(filled=True)
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 329.0, "ask": 329.2, "last": 329.1}
    t = execute_delta(ib, contract, 2, quote, mode="live", signal_bar_close=328.5)
    assert t["status"] == "Filled" and t["filled_qty"] == 2
    assert t["avg_fill_price"] == pytest.approx(329.25)
    assert t["commission"] == pytest.approx(1.30)
    assert t["slippage_vs_signal_close"] == pytest.approx(329.25 - 328.5)
    assert ib.cancelled == []


def test_execute_delta_waits_for_async_commission_report_fake():
    ib = FakeLiveIB(filled=True, commission_delay=3)
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 331.87, "ask": 332.0, "last": 331.97}
    t = execute_delta(ib, contract, -5, quote, mode="live", signal_bar_close=331.36)
    assert t["status"] == "Filled" and t["filled_qty"] == 5
    assert t["avg_fill_price"] == pytest.approx(331.82)
    assert t["commission"] == pytest.approx(1.30)


def test_execute_delta_live_sld_5_gld_golden_fill():
    ib = FakeLiveIB(filled=True)
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 331.87, "ask": 332.0, "last": 331.97}
    # Simulate the real SLD 5 GLD @ 331.97 fill vs the 331.36 signal close.
    orig_place = ib.placeOrder

    def place(contract_, order):
        trade = orig_place(contract_, order)
        ib._exec.price = 331.97
        trade.fills = [SimpleNamespace(execution=ib._exec, commissionReport=ib._report)]
        return trade
    ib.placeOrder = place
    t = execute_delta(ib, contract, -5, quote, mode="live", signal_bar_close=331.36)
    assert t["action"] == "SELL" and t["filled_qty"] == 5
    assert t["avg_fill_price"] == pytest.approx(331.97)
    assert t["commission"] == pytest.approx(1.30)
    assert t["slippage_vs_signal_close"] == pytest.approx(-0.61)


def test_execute_delta_live_cancels_unfilled_remainder_fake():
    ib = FakeLiveIB(filled=False)
    contract = SimpleNamespace(symbol="GLD")
    quote = {"bid": 329.0, "ask": 329.2, "last": 329.1}
    t = execute_delta(ib, contract, 2, quote, mode="live", signal_bar_close=328.5, wait_sec=2)
    assert len(ib.cancelled) == 1 and t["filled_qty"] == 0


def test_execute_delta_rejects_wrong_symbol():
    ib = FakeWhatIfIB()
    with pytest.raises(ValueError):
        execute_delta(ib, SimpleNamespace(symbol="SPY"), 1,
                      {"bid": 1.0, "ask": 1.1, "last": 1.0}, mode="what_if")


def test_config_caps():
    assert config.MAX_SHARES_PER_STRATEGY == 5
    assert config.MAX_TOTAL_NET_SHARES == 10
    assert config.RISK_USD_PER_TRADE == 50.0
    assert config.CASH_BUFFER_USD == 5000.0
    assert config.MAX_SPREAD_USD == 0.45
