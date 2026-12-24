"""Emergency GLD flatten tool.

Default --dry-run: connects read-only, prints the actual U3314869 GLD
position and the marketable-limit order it WOULD send. Nothing is submitted.
With --confirm-live (NOT used in Phase 3B): submits a guarded marketable
limit to flatten to 0, logs the fill to logs/fills.csv, resets state.json.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config
from src.bot import FILLS_FIELDS, _append_csv, _fmt
from src.execution import execute_delta, plan_flatten
from src.ibkr import connect_ib, gld_contract, get_quote
from src.state import BotState

FILLS_PATH = Path("logs/fills.csv")


def actual_gld_qty(ib) -> float:
    return sum(float(p.position) for p in ib.positions(account=config.ACCOUNT_ID)
               if p.contract.symbol == "GLD")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Flatten GLD position on U3314869")
    ap.add_argument("--dry-run", action="store_true", default=True,
                    help="print flatten plan only (default; read-only connection)")
    ap.add_argument("--confirm-live", action="store_true",
                    help="submit a real flatten order (Phase 3B: NOT run live)")
    ap.add_argument("--client-id", type=int, default=config.CLIENT_ID,
                    help="IBKR clientId (dashboard uses 51; never 50 live bot or 42 finance-os)")
    args = ap.parse_args(argv)

    ib = connect_ib(readonly=not args.confirm_live, client_id=args.client_id)
    try:
        contract = gld_contract(ib)
        qty = actual_gld_qty(ib)
        plan = plan_flatten(qty)
        print(f"GLD position on {config.ACCOUNT_ID}: {qty:g} shares")
        if plan["shares"] == 0:
            print("FLATTEN: already flat, nothing to do (dry-run plan: no order)")
            return 0
        quote = get_quote(ib, contract)
        print(f"Quote bid={quote['bid']} ask={quote['ask']} last={quote['last']} "
              f"spread={quote['spread']} is_delayed={quote['is_delayed']}")
        ref = quote["ask"] if plan["action"] == "BUY" else quote["bid"]
        ref = ref if ref is not None else quote["last"]
        print(f"Flatten plan: {plan['action']} {plan['shares']} GLD "
              f"(delta {plan['delta']:g}) marketable LMT ref={ref} outsideRth=True")
        if not args.confirm_live:
            print("DRY-RUN: no order submitted. Rerun with --confirm-live to execute (not done in Phase 3B).")
            return 0
        tele = execute_delta(ib, contract, plan["delta"], quote, mode="live")
        print(f"Live flatten telemetry: {tele}")
        state = BotState.load()
        state.s0.clear()
        state.s1.clear()
        state.last_processed_bar_time = None
        state.save()
        from datetime import datetime
        _append_csv(FILLS_PATH, FILLS_FIELDS, {
            "timestamp_et": datetime.now(config.ET).isoformat(), "mode": "live-flatten",
            "strategy_events": "manual flatten_gld", "signal_bar_close": "",
            "bid": _fmt(quote["bid"]), "ask": _fmt(quote["ask"]),
            "spread": _fmt(quote["spread"]), "is_delayed": quote["is_delayed"],
            "delta": plan["delta"], "limit_price": _fmt(tele.get("limit_price")),
            "fill_price": _fmt(tele.get("avg_fill_price")),
            "slippage_vs_close": "", "commission": _fmt(tele.get("commission")),
            "commission_complete": _fmt(tele.get("commission_complete")),
            "status": tele.get("status", ""), "ibkr_net_after": qty + plan["delta"],
            "detail": "flatten_gld --confirm-live"})
        print("state.json reset to flat; fill logged to logs/fills.csv")
        return 0
    finally:
        ib.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
