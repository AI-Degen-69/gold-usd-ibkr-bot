"""Phase 1 read-only live probe. Never places/modifies/cancels orders.

Connects to local TWS (127.0.0.1:7496, clientId=50, readonly=True), reports
U3314869 account values + GLD position, GLD bid/ask snapshot, then pulls
90D of H1 TRADES bars (useRTH=False), drops the forming bar, and evaluates
S0/S1 on closed bars.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from ib_async import IB, Stock, util

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config
from src.strategies import evaluate_s0, evaluate_s1

ET = config.ET


def fmt(v):
    return "n/a" if v is None or (isinstance(v, float) and pd.isna(v)) else f"{v:.4f}"


def num(v):
    """Ticker fields arrive as None or NaN before data flows; normalize both."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(f) else f


def main() -> int:
    ib = IB()
    errors = []

    INFO_CODES = {2104, 2106, 2107, 2108, 2158}  # farm OK / connection-state notices

    def on_error(*args):
        # ib_async 3.1 errorEvent emits (reqId, errorCode, errorString, contract);
        # older builds insert errorTime. Pick the int code / str message positionally robustly.
        ints = [a for a in args if isinstance(a, int)]
        strs = [a for a in args if isinstance(a, str)]
        code = ints[-1] if ints else "?"
        msg = strs[-1] if strs else str(args)
        errors.append((code, msg))
        if code not in INFO_CODES:
            print(f"IBKR_ERROR code={code} msg={msg!r}")

    ib.errorEvent += on_error
    print(f"Connecting host={config.TWS_HOST} port={config.TWS_PORT} "
          f"clientId={config.CLIENT_ID} account={config.ACCOUNT_ID} readonly=True")
    try:
        ib.connect(config.TWS_HOST, config.TWS_PORT,
                   clientId=config.CLIENT_ID, readonly=True, timeout=10)
    except Exception as exc:  # TWS not running / wrong port: report, do not guess
        print(f"CONNECT_FAILED: {type(exc).__name__}: {exc}")
        print("Hint: start TWS, enable API socket on 7496, and confirm no other "
              "client is using clientId 50.")
        return 1

    try:
        _sv = getattr(ib, "serverVersion", "n/a")
        print(f"Connected. Server version={_sv() if callable(_sv) else _sv}")
        print(f"Managed accounts: {ib.managedAccounts()}")

        acct = {a.tag: a.value for a in ib.accountSummary()
                if getattr(a, "account", "") == config.ACCOUNT_ID}
        print(f"Account {config.ACCOUNT_ID} NetLiquidation={acct.get('NetLiquidation', 'n/a')} "
              f"TotalCashValue={acct.get('TotalCashValue', 'n/a')} (USD)")

        gld_pos = [p for p in ib.positions(account=config.ACCOUNT_ID)
                   if p.contract.symbol == "GLD"]
        if gld_pos:
            for p in gld_pos:
                print(f"GLD position account={p.account} qty={p.position} "
                      f"avgCost={p.avgCost}")
        else:
            print("GLD position: none")

        contract = Stock(config.SYMBOL, config.EXCHANGE, config.CURRENCY)
        ib.qualifyContracts(contract)
        print(f"Contract: {contract}")

        ticker = ib.reqMktData(contract, "", False, False)
        ib.sleep(5)
        if num(ticker.bid) is None and num(ticker.ask) is None:
            # No real-time snapshot (common without a live-data subscription):
            # retry once on delayed data (type 3) so the probe still reports a spread.
            print("No live bid/ask after 5s; retrying snapshot with delayed market data (type=3)")
            ib.cancelMktData(contract)
            ib.reqMarketDataType(3)
            ticker = ib.reqMktData(contract, "", False, False)
            ib.sleep(5)
        bid, ask = num(ticker.bid), num(ticker.ask)
        spread = (ask - bid) if (bid is not None and ask is not None) else None
        print(f"GLD snapshot bid={fmt(bid)} ask={fmt(ask)} "
              f"spread={fmt(spread)} last={fmt(num(ticker.last))}")
        mdt = getattr(ticker, "marketDataType", None)
        print(f"Market-data type reported by ticker: {mdt!r} "
              f"(1=real-time live, 2=frozen, 3=delayed, 4=delayed-frozen; "
              f"None = not reported by this snapshot)")

        bars = ib.reqHistoricalData(
            contract, endDateTime="", durationStr="90 D",
            barSizeSetting="1 hour", whatToShow="TRADES", useRTH=False,
            formatDate=1, keepUpToDate=False, timeout=60)
        df = util.pandasDf(bars)  # util.df() needs polars in ib_async 3.x; pandasDf avoids the dep
        print(f"H1 bars received: {len(df)}")
        if df.empty:
            print("No bars returned; cannot evaluate signals.")
            return 1

        dates = pd.to_datetime(df["date"])
        # IB naive timestamps are treated as UTC here; label ET conversions accordingly.
        if dates.dt.tz is None:
            print("Note: bar timestamps arrived tz-naive; treated as UTC for ET display.")
            dates_utc = dates.dt.tz_localize("UTC")
        else:
            dates_utc = dates.dt.tz_convert("UTC")
        df = df.assign(_ts=dates_utc)

        now_utc = datetime.now(timezone.utc)
        last_start = df["_ts"].iloc[-1].to_pydatetime()
        if last_start + timedelta(hours=1) > now_utc:
            print(f"Dropped forming H1 bar at {last_start.astimezone(ET)} ET (incomplete)")
            df = df.iloc[:-1]
        df = df.drop(columns=[col for col in df.columns if col == "_ts"])

        et_times = pd.to_datetime(df["date"]).dt.tz_localize("UTC").dt.tz_convert(ET) \
            if pd.to_datetime(df["date"]).dt.tz is None else \
            pd.to_datetime(df["date"]).dt.tz_convert(ET)
        first_et, last_et = et_times.iloc[0], et_times.iloc[-1]
        hours = et_times.dt.hour
        overnight = int(((hours < 4) | (hours >= 20)).sum())
        per_day = et_times.dt.date.value_counts()
        print(f"Closed H1 bars after drop: {len(df)}")
        print(f"Earliest bar (ET): {first_et}  Latest closed bar (ET): {last_et}")
        print(f"Last closed bar close: {float(df['close'].iloc[-1]):.4f}")
        print(f"Overnight/extended bars (ET hour <04 or >=20): {overnight} "
              f"of {len(df)}; max bars in one ET day: {int(per_day.max())}")

        for name, fn in (("S0", evaluate_s0), ("S1", evaluate_s1)):
            r = fn(df)
            ind = " ".join(f"{k}={fmt(v)}" for k, v in r["indicators"].items())
            print(f"{name} signal={r['signal']:+d} {ind} "
                  f"sl_dist={fmt(r['sl_dist'])} tp_dist={fmt(r['tp_dist'])} "
                  f"sl={fmt(r['sl']) if r['sl'] is not None else 'n/a'} "
                  f"tp={fmt(r['tp']) if r['tp'] is not None else 'n/a'} "
                  f"(sl/tp prices only when signal != 0)")

        if errors:
            print(f"IBKR errors seen ({len(errors)}, deduped): "
                  f"{sorted(set(errors))}")
        else:
            print("IBKR errors seen: none (no 354/10089-style market-data errors)")
        return 0
    finally:
        ib.disconnect()
        print("Disconnected cleanly.")


if __name__ == "__main__":
    raise SystemExit(main())
