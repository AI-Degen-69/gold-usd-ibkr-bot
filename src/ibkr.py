"""Shared read-only IBKR helpers: connection, GLD contract, quote, H1 bars.

Read-only by construction: nothing here calls placeOrder/cancelOrder/modifyOrder.
Error 2188 (historical data delayed 900s) is expected while no real-time API
subscription is active; bars still arrive, just lagging 15 minutes.
"""

import math
import time
from datetime import datetime, time as dt_time, timedelta, timezone

import pandas as pd
from ib_async import IB, Stock, util

from src import config


def connect_ib(readonly: bool = True, client_id: int | None = None) -> IB:
    """Connect to TWS. Default clientId is config.CLIENT_ID (50, the live bot).
    On-demand tools (dashboard preflight/flatten) pass client_id=51."""
    ib = IB()
    ib.RequestTimeout = 10.0  # bound qualifyContracts; default 0 waits forever
    ib.connect(config.TWS_HOST, config.TWS_PORT,
               clientId=config.CLIENT_ID if client_id is None else client_id,
               readonly=readonly, timeout=10)
    return ib


def gld_contract(ib: IB) -> Stock:
    contract = Stock(config.SYMBOL, config.EXCHANGE, config.CURRENCY)
    ib.qualifyContracts(contract)
    return contract


def _num(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(f) else f


RTH_START = dt_time(9, 30)
RTH_END = dt_time(16, 0)
SMART_FALLBACK_SEC = 3.0
MAX_TICK_AGE_SEC = 120.0


def _price(v):
    f = _num(v)
    return f if f is not None and f > 0 and math.isfinite(f) else None


def stream_exchange(now_et: datetime) -> str:
    """SMART during RTH (09:30-16:00 ET), ARCA otherwise."""
    if now_et.tzinfo is None:
        now_et = now_et.replace(tzinfo=config.ET)
    t = now_et.astimezone(config.ET).time()
    return "SMART" if RTH_START <= t < RTH_END else "ARCA"


class PositionStream:
    """Single persistent streaming ticker for intrabar SL/TP monitoring.

    Subscribes only while a strategy position is open and never calls
    reqHistoricalData. Falls back from SMART to ARCA after 3s without a
    valid bid/ask during RTH.
    """

    def __init__(self, ib, contract, clock=time.monotonic):
        self.ib = ib
        self.contract = contract
        self.ticker = None
        self.exchange = None
        self._sub_contract = None
        self._sub_at = None
        self._fallback = False
        self._clock = clock

    @property
    def active(self) -> bool:
        return self.ticker is not None

    def _arca_contract(self):
        arca = Stock(config.SYMBOL, "ARCA", config.CURRENCY)
        try:
            qualified = self.ib.qualifyContracts(arca)
            if (qualified and all(q is not None for q in qualified)
                    and getattr(arca, "conId", None)):
                return arca
        except Exception:
            pass
        return None

    def _subscribe(self, exchange: str) -> bool:
        self.cancel()
        c = self.contract if exchange == "SMART" else self._arca_contract()
        if c is None:
            return False
        try:
            self.ticker = self.ib.reqMktData(c, "", snapshot=False,
                                             regulatorySnapshot=False)
        except Exception:
            self.ticker = None
            return False
        self.exchange = exchange
        self._sub_contract = c
        self._sub_at = self._clock()
        return True

    def cancel(self) -> None:
        if self._sub_contract is not None and self.ticker is not None:
            try:
                self.ib.cancelMktData(self._sub_contract)
            except Exception:
                pass
        self.ticker = None
        self.exchange = None
        self._sub_contract = None
        self._sub_at = None

    def bind(self, ib, contract) -> None:
        """Cancel the old stream and attach to a new connection/contract."""
        self.cancel()
        self.ib = ib
        self.contract = contract
        self._fallback = False

    def sync(self, has_position: bool, now_et: datetime | None = None) -> None:
        if not has_position:
            self.cancel()
            self._fallback = False
            return
        now_et = now_et or datetime.now(config.ET)
        want = stream_exchange(now_et)
        if want == "ARCA":
            self._fallback = False
            if self.ticker is None or self.exchange != "ARCA":
                self._subscribe("ARCA")
            return
        if self._fallback:
            if self.ticker is None:
                self._subscribe("ARCA")
            return
        if self.ticker is None or self.exchange != "SMART":
            self._subscribe("SMART")
            return
        if self._sub_at is not None and self._clock() - self._sub_at >= SMART_FALLBACK_SEC:
            q = self.quote()
            if not (q and _valid_pair(q.get("bid"), q.get("ask"))):
                self._fallback = True
                self._subscribe("ARCA")

    def quote(self) -> dict | None:
        """Current live streaming quote, or None if invalid/delayed/stale."""
        if self.ticker is None:
            return None
        t = self.ticker
        mdt = getattr(t, "marketDataType", None)
        if mdt in (2, 3, 4) or getattr(t, "halted", False):
            return None
        ts = getattr(t, "time", None)
        if isinstance(ts, datetime):
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - ts.astimezone(timezone.utc)).total_seconds()
            if age > MAX_TICK_AGE_SEC or age < -5:
                return None
        bid = _price(getattr(t, "bid", None))
        ask = _price(getattr(t, "ask", None))
        last = _price(getattr(t, "last", None))
        if bid is not None and ask is not None and not _valid_pair(bid, ask):
            bid = ask = None
        if bid is None and ask is None and last is None:
            return None
        spread = (ask - bid) if _valid_pair(bid, ask) else None
        return {"bid": bid, "ask": ask, "last": last, "spread": spread,
                "is_delayed": False, "source": "live",
                "source_tier": f"stream_{self.exchange.lower()}",
                "market_data_type": mdt}


def _valid_pair(bid, ask) -> bool:
    return bid is not None and ask is not None and bid > 0 and ask >= bid


def _stream_quote(ib: IB, contract, timeout: float = 3.0) -> dict:
    """One short streaming subscription; always cancels in finally."""
    ticker = ib.reqMktData(contract, "", snapshot=False, regulatorySnapshot=False)
    try:
        elapsed = 0.0
        while True:
            if _valid_pair(_num(ticker.bid), _num(ticker.ask)):
                break
            if elapsed >= timeout - 1e-9:
                break
            step = min(0.2, timeout - elapsed)
            ib.sleep(step)
            elapsed += step
        bid, ask = _num(ticker.bid), _num(ticker.ask)
        delayed = False
        if not _valid_pair(bid, ask):
            dbid = _num(getattr(ticker, "delayedBid", None))
            dask = _num(getattr(ticker, "delayedAsk", None))
            if _valid_pair(dbid, dask):
                bid, ask, delayed = dbid, dask, True
        if getattr(ticker, "marketDataType", None) in (3, 4):
            delayed = True
        if not _valid_pair(bid, ask):
            bid, ask = None, None
        last = _num(ticker.last)
        if last is None:
            last = _num(getattr(ticker, "delayedLast", None))
        if last is None:
            try:
                last = _num(ticker.marketPrice())
            except Exception:
                last = None
        return {"bid": bid, "ask": ask, "last": last, "is_delayed": delayed,
                "market_data_type": getattr(ticker, "marketDataType", None)}
    finally:
        try:
            ib.cancelMktData(contract)
        except Exception:
            pass


def _bid_ask_bar_quote(ib: IB, contract, max_age_sec: float = 60.0,
                       now: datetime | None = None) -> dict | None:
    """Latest fresh BID_ASK bar: bid from low/open, ask from high/close."""
    try:
        bars = ib.reqHistoricalData(
            contract, endDateTime="", durationStr="120 S",
            barSizeSetting="5 secs", whatToShow="BID_ASK", useRTH=False,
            formatDate=1, keepUpToDate=False, timeout=15)
    except Exception:
        return None
    if not bars:
        return None
    bar = bars[-1]
    ts = getattr(bar, "date", None)
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return None
    if not isinstance(ts, datetime):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    ref = now or datetime.now(timezone.utc)
    age = (ref - ts.astimezone(timezone.utc)).total_seconds()
    if age > max_age_sec or age < -5:
        return None
    bid = _num(getattr(bar, "low", None))
    if not (bid is not None and bid > 0):
        bid = _num(getattr(bar, "open", None))
    ask = _num(getattr(bar, "high", None))
    if not (ask is not None and ask > 0):
        ask = _num(getattr(bar, "close", None))
    if not _valid_pair(bid, ask):
        return None
    return {"bid": bid, "ask": ask}


def get_quote(ib: IB, contract, wait_sec: float = 3.0) -> dict:
    """Live quote with 3 tiers: SMART stream -> ARCA stream -> BID_ASK bar.

    Each streaming tier polls up to 3s and always cancels its subscription.
    Never fabricates prices: when all tiers fail, bid/ask/spread are None.
    Returns bid/ask/last/spread/is_delayed/source/source_tier/market_data_type.
    """
    timeout = max(0.0, min(float(wait_sec), 3.0))
    quote, tier = None, "none"

    t1 = _stream_quote(ib, contract, timeout)
    if _valid_pair(t1["bid"], t1["ask"]):
        quote, tier = t1, "tier1_smart"
    else:
        arca = Stock(config.SYMBOL, "ARCA", config.CURRENCY)
        can_stream = True
        if callable(getattr(ib, "qualifyContracts", None)):
            try:
                qualified = ib.qualifyContracts(arca)
                can_stream = (bool(qualified) and all(q is not None for q in qualified)
                              and bool(getattr(arca, "conId", None)))
            except Exception:
                can_stream = False
        t2 = _stream_quote(ib, arca, timeout) if can_stream else {
            "bid": None, "ask": None, "last": None,
            "is_delayed": False, "market_data_type": None}
        if _valid_pair(t2["bid"], t2["ask"]):
            quote, tier = dict(t2), "tier2_arca"
            if quote["last"] is None:
                quote["last"] = t1["last"]
        else:
            last = t1["last"] if t1["last"] is not None else t2["last"]
            mdt = t2["market_data_type"] if t2["market_data_type"] is not None \
                else t1["market_data_type"]
            delayed = bool(t1["is_delayed"] or t2["is_delayed"] or mdt in (3, 4))
            bar = _bid_ask_bar_quote(ib, contract)
            if bar is not None:
                quote, tier = {"bid": bar["bid"], "ask": bar["ask"], "last": last,
                               "is_delayed": delayed, "market_data_type": mdt}, "tier3_bid_ask"
            else:
                quote = {"bid": None, "ask": None, "last": last,
                         "is_delayed": delayed, "market_data_type": mdt}

    bid, ask = quote["bid"], quote["ask"]
    spread = (ask - bid) if _valid_pair(bid, ask) else None
    if tier in ("tier1_smart", "tier2_arca"):
        source = "delayed" if quote["is_delayed"] else "live"
    else:
        source = "bid_ask" if tier == "tier3_bid_ask" else "unavailable"
    return {"bid": bid, "ask": ask, "last": quote["last"], "spread": spread,
            "is_delayed": bool(quote["is_delayed"]), "source": source,
            "source_tier": tier, "market_data_type": quote["market_data_type"]}


def fetch_gld_h1(ib: IB, contract=None, duration: str = "90 D") -> pd.DataFrame:
    """Closed 1-hour TRADES bars (useRTH=False); drops the forming bar."""
    contract = contract or gld_contract(ib)
    bars = ib.reqHistoricalData(
        contract, endDateTime="", durationStr=duration,
        barSizeSetting="1 hour", whatToShow="TRADES", useRTH=False,
        formatDate=1, keepUpToDate=False, timeout=60)
    df = util.pandasDf(bars)
    if df.empty:
        return df
    dates = pd.to_datetime(df["date"])
    if dates.dt.tz is None:  # IB naive timestamps are UTC (verified Phase 1)
        dates = dates.dt.tz_localize("UTC")
    df = df.assign(date=dates)
    last_start = df["date"].iloc[-1].to_pydatetime()
    if last_start + timedelta(hours=1) > datetime.now(timezone.utc):
        df = df.iloc[:-1]
    return df.reset_index(drop=True)
