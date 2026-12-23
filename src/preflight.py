"""Live-readiness preflight checks, shared by bot --live startup and
scripts/check_live_ready.py. Pure verdict logic (make_checks/verdict) is
unit-tested; collect_checks gathers live values from TWS (read-only reads
plus one whatIfOrder preview, which never fills).
"""

from src import config
from src.execution import build_marketable_limit_order, reconcile_positions
from src.ibkr import fetch_gld_h1, get_quote


def make_checks(*, cash_usd, had_error_321: bool, quote: dict,
                had_error_2188: bool, ibkr_qty: float, target_net: float) -> list[dict]:
    spread = quote.get("spread") if quote else None
    realtime_ok = (
        quote is not None
        and quote.get("bid") is not None and quote.get("ask") is not None
        and not quote.get("is_delayed")
        and quote.get("source_tier") != "tier3_bid_ask"
        and spread is not None and spread <= config.MAX_SPREAD_USD
    )
    recon = reconcile_positions(ibkr_qty, target_net)
    return [
        {"name": "1_tws_connected_cash_buffer", "ok": cash_usd is not None and cash_usd >= config.CASH_BUFFER_USD,
         "detail": f"TotalCashValue={cash_usd} (need >= {config.CASH_BUFFER_USD:.0f} USD on {config.ACCOUNT_ID})"},
        {"name": "2_write_access_no_error_321", "ok": not had_error_321,
         "detail": "Error 321 present (TWS Read-Only API?)" if had_error_321 else "whatIfOrder preview accepted, no Error 321"},
        {"name": "3_realtime_quote", "ok": realtime_ok,
         "detail": (f"bid={quote.get('bid')} ask={quote.get('ask')} spread={spread} "
                    f"is_delayed={quote.get('is_delayed')} "
                    f"source_tier={quote.get('source_tier')}" if quote else "no quote")},
        {"name": "4_historical_no_error_2188", "ok": not had_error_2188,
         "detail": "Error 2188 present (historical data delayed 900s)" if had_error_2188 else "no Error 2188"},
        {"name": "5_position_reconciliation", "ok": recon["ok"],
         "detail": f"IBKR GLD={ibkr_qty} target_net={target_net}"},
    ]


def verdict(checks: list[dict]) -> dict:
    failing = [c["name"] for c in checks if not c["ok"]]
    return {"ready": not failing, "failing": failing, "checks": checks}


def _cash_usd(ib):
    for a in ib.accountSummary():
        if getattr(a, "account", "") == config.ACCOUNT_ID and a.tag == "TotalCashValue":
            try:
                return float(a.value)
            except (TypeError, ValueError):
                return None
    return None


def collect_checks(ib, contract, state, errors: list) -> list[dict]:
    """Gather live values. `errors` is the session IBKR error list of
    (code, message) tuples collected by the caller's errorEvent handler."""
    cash = _cash_usd(ib)
    quote = get_quote(ib, contract, wait_sec=5)
    bars = fetch_gld_h1(ib, contract)
    ref = quote.get("last") or quote.get("bid") or quote.get("ask")
    if ref is None and not bars.empty:
        ref = float(bars["close"].iloc[-1])
    before = len(errors)
    if ref is not None:
        try:
            order = build_marketable_limit_order("BUY", 1, bid=ref, ask=ref)
            ib.whatIfOrder(contract, order)
            ib.sleep(2)
        except Exception:
            pass  # failure surfaces via error 321 check below / exception text in handler
    had_321 = any(c == 321 for c, _ in errors[before:]) or any(c == 321 for c, _ in errors)
    had_2188 = any(c == 2188 for c, _ in errors)
    ibkr_qty = sum(float(p.position) for p in ib.positions(account=config.ACCOUNT_ID)
                   if p.contract.symbol == "GLD")
    target = state.s0.signed_qty + state.s1.signed_qty
    return make_checks(cash_usd=cash, had_error_321=had_321, quote=quote,
                       had_error_2188=had_2188, ibkr_qty=ibkr_qty, target_net=target)
