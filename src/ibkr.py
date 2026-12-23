"""Shared read-only IBKR helpers: connection, GLD contract, quote, H1 bars.

Read-only by construction: nothing here calls placeOrder/cancelOrder/modifyOrder.
Error 2188 (historical data delayed 900s) is expected while no real-time API
subscription is active; bars still arrive, just lagging 15 minutes.
"""

from datetime import datetime, timedelta, timezone

import pandas as pd
from ib_async import IB, Stock, util

from src import config


def connect_ib(readonly: bool = True, client_id: int | None = None) -> IB:
    """Connect to TWS. Default clientId is config.CLIENT_ID (50, the live bot).
    On-demand tools (dashboard preflight/flatten) pass client_id=51."""
    ib = IB()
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
