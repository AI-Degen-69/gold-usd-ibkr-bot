"""Phase 3A --what-if verification (preview only; submits NO live order).

Connects with readonly=False (required for whatIfOrder), tries real-time
market data (type 1) then delayed (type 3), reports which is active, then
previews BUY 1 GLD marketable limit at last/close + $0.05 on U3314869.
If TWS Read-Only API is enabled in TWS settings, whatIfOrder is rejected
and that is reported cleanly instead of crashing.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config
from src.execution import build_marketable_limit_order
from src.ibkr import _num, fetch_gld_h1, gld_contract, get_quote
from ib_async import IB


def main() -> int:
    ib = IB()
    errors = []

    def on_error(*args):
        ints = [a for a in args if isinstance(a, int)]
        strs = [a for a in args if isinstance(a, str)]
        code, msg = (ints[-1] if ints else "?"), (strs[-1] if strs else str(args))
        errors.append((code, msg))
        print(f"IBKR_ERROR code={code} msg={msg!r}")

    ib.errorEvent += on_error
    try:
        ib.connect(config.TWS_HOST, config.TWS_PORT, clientId=config.CLIENT_ID,
                   readonly=False, timeout=10)
    except Exception as exc:
        print(f"CONNECT_FAILED (readonly=False): {type(exc).__name__}: {exc}")
        return 1
    try:
        contract = gld_contract(ib)
        print(f"Connected readonly=False clientId={config.CLIENT_ID} account={config.ACCOUNT_ID}")
        acct = {a.tag: a.value for a in ib.accountSummary()
                if getattr(a, "account", "") == config.ACCOUNT_ID}
        print(f"U3314869 TotalCashValue={acct.get('TotalCashValue')} "
              f"NetLiquidation={acct.get('NetLiquidation')} (USD)")

        print("Trying real-time market data Type=1 first...")
        ib.reqMarketDataType(1)
        q_live = get_quote(ib, contract, wait_sec=5)
        live_active = (q_live["bid"] is not None and q_live["ask"] is not None
                       and not q_live["is_delayed"])
        print(f"Type=1 result: bid={q_live['bid']} ask={q_live['ask']} last={q_live['last']} "
              f"spread={q_live['spread']} is_delayed={q_live['is_delayed']} "
              f"source={q_live['source']} market_data_type={q_live['market_data_type']!r}")
        print(f"Real-time (Network B) bid/ask active: {live_active}")
        quote = q_live
        if not live_active:
            print("Falling back to delayed market data Type=3...")
            ib.reqMarketDataType(3)
            quote = get_quote(ib, contract, wait_sec=5)
            print(f"Type=3 result: bid={quote['bid']} ask={quote['ask']} last={quote['last']} "
                  f"spread={quote['spread']} is_delayed={quote['is_delayed']} "
                  f"source={quote['source']} market_data_type={quote['market_data_type']!r}")

        ref = quote["last"] or quote["bid"] or quote["ask"]
        if ref is None:
            bars = fetch_gld_h1(ib, contract)
            ref = float(bars["close"].iloc[-1]) if not bars.empty else None
            print(f"No tick price available; using last closed H1 close as ref: {ref}")
        if ref is None:
            print("WHATIF_SKIPPED: no reference price (tick or bar) available")
            return 1

        order = build_marketable_limit_order("BUY", 1, bid=ref, ask=ref,
                                             account=config.ACCOUNT_ID)
        print(f"whatIf preview: BUY 1 GLD LMT {order.lmtPrice} tif={order.tif} "
              f"outsideRth={order.outsideRth} ref={ref} account={config.ACCOUNT_ID}")
        try:
            state = ib.whatIfOrder(contract, order)
            ib.sleep(2)
            if any(c == 321 and "PlaceOrder" in m for c, m in errors):
                print("whatIfOrder REJECTED: TWS 'Read-Only API' is enabled (error 321). "
                      "No preview computed; disable Read-Only API in TWS Global Configuration "
                      "> API > Settings and rerun. No live order was submitted.")
            else:
                print(f"whatIfOrder accepted: status={getattr(state, 'status', None)!r}")
                print(f" commission={getattr(state, 'commissionAndFees', None)} "
                      f"initMarginChange={getattr(state, 'initMarginChange', None)} "
                      f"maintMarginChange={getattr(state, 'maintMarginChange', None)} "
                      f"equityWithLoanChange={getattr(state, 'equityWithLoanChange', None)}")
        except Exception as exc:
            print(f"whatIfOrder REJECTED/FAILED: {type(exc).__name__}: {exc}")
            print("Likely cause: TWS 'Read-Only API' is enabled. Disable it in "
                  "TWS Global Configuration > API > Settings to allow whatIfOrder previews.")
        if errors:
            print(f"IBKR errors seen (deduped): {sorted(set(errors))}")
        print("No live order was submitted (whatIf preview only).")
        return 0
    finally:
        ib.disconnect()
        print("Disconnected.")


if __name__ == "__main__":
    raise SystemExit(main())
