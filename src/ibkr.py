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


def _poll_ticker(ib: IB, ticker, seconds: int = 5):
    for _ in range(seconds):
        if _num(ticker.bid) is not None and _num(ticker.ask) is not None:
            break
        ib.sleep(1)
    return ticker


def get_quote(ib: IB, contract, wait_sec: int = 5) -> dict:
    """Brief streaming quote (snapshot=False), falling back to delayed fields.

    Tries live bid/ask first; if they never arrive, switches the API to delayed
    market data (type 3), re-subscribes streaming, and reads delayedBid/
    delayedAsk/delayedLast (then marketPrice()). Always cancels the subscription.
    Returns bid/ask/last/spread (None when unavailable), is_delayed, source.
    """
    ticker = ib.reqMktData(contract, "", False, False)
    _poll_ticker(ib, ticker, wait_sec)
    bid, ask = _num(ticker.bid), _num(ticker.ask)
    source = "live"
    if bid is None or ask is None:
        ib.cancelMktData(contract)
        ib.reqMarketDataType(3)
        ticker = ib.reqMktData(contract, "", False, False)
        _poll_ticker(ib, ticker, wait_sec)
        bid = bid if bid is not None else _num(getattr(ticker, "delayedBid", None))
        ask = ask if ask is not None else _num(getattr(ticker, "delayedAsk", None))
        source = "delayed"
    last = _num(ticker.last)
    if last is None:
        last = _num(getattr(ticker, "delayedLast", None))
    if last is None:
        try:
            last = _num(ticker.marketPrice())
        except Exception:
            last = None
    is_delayed = source == "delayed" or getattr(ticker, "marketDataType", None) in (3, 4)
    spread = (ask - bid) if (bid is not None and ask is not None) else None
    try:
        ib.cancelMktData(contract)
    except Exception:
        pass
    return {"bid": bid, "ask": ask, "last": last, "spread": spread,
            "is_delayed": bool(is_delayed), "source": source,
            "market_data_type": getattr(ticker, "marketDataType", None)}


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
