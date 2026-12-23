from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src import ibkr


class FakeTicker:
    def __init__(self, bid=None, ask=None, last=None, delayedBid=None, delayedAsk=None,
                 delayedLast=None, marketDataType=None, visible_after=0):
        self.raw = {"bid": bid, "ask": ask, "last": last,
                    "delayedBid": delayedBid, "delayedAsk": delayedAsk,
                    "delayedLast": delayedLast}
        self.marketDataType = marketDataType
        self.visible_after = visible_after
        self.polls = 0

    def _get(self, name):
        return self.raw[name] if self.polls >= self.visible_after else None

    bid = property(lambda self: self._get("bid"))
    ask = property(lambda self: self._get("ask"))
    last = property(lambda self: self._get("last"))
    delayedBid = property(lambda self: self._get("delayedBid"))
    delayedAsk = property(lambda self: self._get("delayedAsk"))
    delayedLast = property(lambda self: self._get("delayedLast"))

    def marketPrice(self):
        return None


class FakeIB:
    def __init__(self, smart_ticker=None, arca_ticker=None, bars=None, qualify_ok=True):
        self.qualify_ok = qualify_ok
        self.tickers = {
            "SMART": smart_ticker or FakeTicker(),
            "ARCA": arca_ticker or FakeTicker(),
        }
        self.bars = bars or []
        self.requests = []
        self.cancels = []
        self.sleeps = []
        self.hist_requests = []

    def qualifyContracts(self, *contracts):
        if not self.qualify_ok:
            return [None for _ in contracts]
        for c in contracts:
            if not getattr(c, "conId", 0):
                c.conId = 51529211
        return list(contracts)

    def reqMktData(self, contract, genericTickList="", snapshot=False,
                   regulatorySnapshot=False):
        self.requests.append(contract.exchange)
        return self.tickers[contract.exchange]

    def cancelMktData(self, contract):
        self.cancels.append(contract.exchange)
        return True

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        for t in self.tickers.values():
            t.polls += 1

    def reqHistoricalData(self, contract, **kwargs):
        self.hist_requests.append(kwargs)
        return self.bars


def _contract():
    return SimpleNamespace(symbol="GLD", exchange="SMART")


def test_tier1_smart_streaming_quote_and_cancel():
    tick = FakeTicker(bid=330.95, ask=331.05, last=331.0,
                      marketDataType=1, visible_after=2)
    ib = FakeIB(smart_ticker=tick)
    q = ibkr.get_quote(ib, _contract(), wait_sec=3)
    assert q["bid"] == 330.95 and q["ask"] == 331.05
    assert q["spread"] == pytest.approx(0.10)
    assert q["source_tier"] == "tier1_smart"
    assert q["is_delayed"] is False and q["source"] == "live"
    assert ib.requests == ["SMART"]
    assert ib.cancels == ["SMART"]
    assert ib.hist_requests == []
    assert ib.sleeps == [0.2, 0.2]


def test_tier2_arca_fallback_when_smart_empty():
    arca = FakeTicker(bid=330.95, ask=331.05, last=331.0,
                      marketDataType=1, visible_after=1)
    ib = FakeIB(arca_ticker=arca)
    q = ibkr.get_quote(ib, _contract(), wait_sec=3)
    assert q["source_tier"] == "tier2_arca"
    assert q["bid"] == 330.95 and q["ask"] == 331.05
    assert q["spread"] == pytest.approx(0.10)
    assert q["is_delayed"] is False
    assert ib.requests == ["SMART", "ARCA"]
    assert ib.cancels == ["SMART", "ARCA"]
    assert ib.hist_requests == []


def test_tier3_bid_ask_bar_fallback():
    ts = datetime.now(timezone.utc) - timedelta(seconds=10)
    bar = SimpleNamespace(date=ts, open=330.90, high=331.20, low=330.80, close=331.10)
    ib = FakeIB(bars=[bar])
    q = ibkr.get_quote(ib, _contract(), wait_sec=3)
    assert q["source_tier"] == "tier3_bid_ask"
    assert q["bid"] == 330.80 and q["ask"] == 331.20  # low=bid, high=ask
    assert q["spread"] == pytest.approx(0.40)
    assert q["is_delayed"] is False
    assert ib.cancels == ["SMART", "ARCA"]
    assert len(ib.hist_requests) == 1
    h = ib.hist_requests[0]
    assert h["durationStr"] == "120 S"
    assert h["barSizeSetting"] == "5 secs"
    assert h["whatToShow"] == "BID_ASK"
    assert h["useRTH"] is False


def test_all_tiers_fail_returns_none_and_never_fabricates():
    ib = FakeIB()
    q = ibkr.get_quote(ib, _contract(), wait_sec=3)
    assert q["bid"] is None and q["ask"] is None and q["spread"] is None
    assert q["source_tier"] == "none" and q["is_delayed"] is False
    assert ib.cancels == ["SMART", "ARCA"]
    # Each streaming tier polls 15 x 0.2s = 3.0s max.
    assert len(ib.sleeps) == 30
    assert all(s == pytest.approx(0.2) for s in ib.sleeps)


def test_tier3_rejects_stale_or_invalid_bars():
    stale = datetime.now(timezone.utc) - timedelta(minutes=5)
    ib = FakeIB(bars=[SimpleNamespace(date=stale, open=100, high=101, low=99, close=100)])
    q = ibkr.get_quote(ib, _contract(), wait_sec=0)
    assert q["bid"] is None and q["ask"] is None and q["source_tier"] == "none"

    fresh = datetime.now(timezone.utc)
    ib = FakeIB(bars=[SimpleNamespace(date=fresh, open=0, high=0, low=0, close=0)])
    q = ibkr.get_quote(ib, _contract(), wait_sec=0)
    assert q["bid"] is None and q["ask"] is None

    ib = FakeIB(bars=[SimpleNamespace(date=fresh, open=101, high=100, low=101, close=100)])
    q = ibkr.get_quote(ib, _contract(), wait_sec=0)
    assert q["bid"] is None and q["ask"] is None  # bid > ask rejected


def test_cancel_mktdata_called_on_exception():
    class BoomIB(FakeIB):
        def sleep(self, seconds):
            raise RuntimeError("socket died")

    ib = BoomIB()
    with pytest.raises(RuntimeError):
        ibkr.get_quote(ib, _contract(), wait_sec=3)
    assert ib.cancels == ["SMART"]


def test_tier2_skipped_when_arca_qualification_fails():
    ts = datetime.now(timezone.utc) - timedelta(seconds=5)
    bar = SimpleNamespace(date=ts, open=330.90, high=331.20, low=330.80, close=331.10)
    ib = FakeIB(bars=[bar], qualify_ok=False)
    q = ibkr.get_quote(ib, _contract(), wait_sec=1)
    assert q["source_tier"] == "tier3_bid_ask"
    assert q["bid"] == 330.80 and q["ask"] == 331.20
    assert ib.requests == ["SMART"]
    assert ib.cancels == ["SMART"]


def test_tier2_keeps_smart_last_when_arca_has_none():
    smart = FakeTicker(last=331.0, marketDataType=1)
    arca = FakeTicker(bid=330.95, ask=331.05, last=None, marketDataType=1, visible_after=1)
    ib = FakeIB(smart_ticker=smart, arca_ticker=arca)
    q = ibkr.get_quote(ib, _contract(), wait_sec=3)
    assert q["source_tier"] == "tier2_arca" and q["last"] == 331.0


def test_crossed_streaming_pair_rejected_and_falls_through():
    crossed = FakeTicker(bid=331.1, ask=331.0, last=331.0, marketDataType=1)
    arca = FakeTicker(bid=330.95, ask=331.05, last=331.0, marketDataType=1, visible_after=1)
    ib = FakeIB(smart_ticker=crossed, arca_ticker=arca)
    q = ibkr.get_quote(ib, _contract(), wait_sec=3)
    assert q["source_tier"] == "tier2_arca"
    assert q["bid"] == 330.95 and q["ask"] == 331.05

    ib = FakeIB(smart_ticker=crossed, arca_ticker=crossed)
    q = ibkr.get_quote(ib, _contract(), wait_sec=0)
    assert q["bid"] is None and q["ask"] is None and q["source_tier"] == "none"


def test_delayed_quote_detection_preserved():
    tick = FakeTicker(delayedBid=330.0, delayedAsk=330.2, delayedLast=330.1,
                      marketDataType=3)
    ib = FakeIB(smart_ticker=tick)
    q = ibkr.get_quote(ib, _contract(), wait_sec=1)
    assert q["bid"] == 330.0 and q["ask"] == 330.2
    assert q["is_delayed"] is True and q["source"] == "delayed"
    assert q["source_tier"] == "tier1_smart"
    assert ib.cancels == ["SMART"]
