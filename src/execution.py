"""Guarded execution layer (Phase 3A).

Only build/price/guard logic and the what-if preview path are exercised in
Phase 3A. The live `placeOrder` path exists for Phase 3B, is never invoked
live in 3A verification, and is unit-tested only against a fake IB object.
All orders are hard-locked to GLD / U3314869.
"""

import math
from dataclasses import dataclass, field

from ib_async import LimitOrder

from src import config


@dataclass
class GuardResult:
    ok: bool
    reasons: list = field(default_factory=list)


def _is_missing(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def build_marketable_limit_order(action: str, qty: int, bid, ask,
                                 account: str = config.ACCOUNT_ID,
                                 outside_rth: bool = True,
                                 offset: float = config.MARKETABLE_OFFSET):
    """BUY at ask+offset, SELL at bid-offset (rounded to cents), DAY, ref-tagged."""
    if account != config.ALLOWED_ACCOUNT:
        raise ValueError(f"account lock: only {config.ALLOWED_ACCOUNT} allowed, got {account!r}")
    action = action.upper()
    if action not in ("BUY", "SELL"):
        raise ValueError(f"action must be BUY/SELL, got {action!r}")
    if qty is None or int(qty) <= 0:
        raise ValueError(f"qty must be positive, got {qty!r}")
    if action == "BUY":
        if _is_missing(ask):
            raise ValueError("BUY needs an ask price")
        price = round(float(ask) + offset, 2)
    else:
        if _is_missing(bid):
            raise ValueError("SELL needs a bid price")
        price = round(float(bid) - offset, 2)
    order = LimitOrder(action, int(qty), price)
    order.tif = "DAY"
    order.outsideRth = outside_rth
    order.orderRef = config.ORDER_REF
    order.account = account
    return order


def check_pretrade_guards(*, symbol: str, account: str, target_net: float,
                          is_entry: bool, action: str | None = None,
                          bid=None, ask=None, spread=None, is_delayed: bool = False,
                          source_tier: str | None = None,
                          cash_total_usd=None, estimated_cost: float = 0.0,
                          max_total_net_shares: int = config.MAX_TOTAL_NET_SHARES,
                          max_spread: float = config.MAX_SPREAD_USD,
                          cash_buffer: float = config.CASH_BUFFER_USD) -> GuardResult:
    """Hard pre-trade checks. Entry-only checks (quote quality, spread, cash
    buffer on buys) are skipped for exits/Friday flatten, which stay closable."""
    reasons = []
    if symbol != config.ALLOWED_SYMBOL:
        reasons.append(f"symbol lock: only {config.ALLOWED_SYMBOL} allowed, got {symbol!r}")
    if account != config.ALLOWED_ACCOUNT:
        reasons.append(f"account lock: only {config.ALLOWED_ACCOUNT} allowed, got {account!r}")
    if abs(target_net) > max_total_net_shares:
        reasons.append(f"max total net shares: |{target_net}| > {max_total_net_shares}")
    if is_entry:
        if _is_missing(bid) or _is_missing(ask):
            reasons.append("entry blocked: missing bid/ask")
        if is_delayed:
            reasons.append("entry blocked: delayed quote (real-time required)")
        if source_tier == "tier3_bid_ask":
            reasons.append("entry blocked: historical BID_ASK bar (real-time required)")
        eff_spread = spread
        if eff_spread is None and not _is_missing(bid) and not _is_missing(ask):
            eff_spread = float(ask) - float(bid)
        if eff_spread is not None and eff_spread > max_spread:
            reasons.append(f"entry blocked: spread {eff_spread:.2f} > cap {max_spread:.2f}")
        if (action or "").upper() == "BUY":
            if _is_missing(cash_total_usd):
                reasons.append("entry blocked: TotalCashValue unavailable for margin-debt guard")
            elif float(cash_total_usd) - estimated_cost < cash_buffer:
                reasons.append(
                    f"margin-debt guard: cash {float(cash_total_usd):.2f} - cost {estimated_cost:.2f} "
                    f"< buffer {cash_buffer:.2f}")
    return GuardResult(ok=not reasons, reasons=reasons)


def plan_flatten(position_qty: float) -> dict:
    """Delta needed to flatten a GLD position to 0 (dry-run planning helper)."""
    qty = float(position_qty or 0)
    if qty == 0:
        return {"position": 0.0, "delta": 0.0, "action": None, "shares": 0}
    return {"position": qty, "delta": -qty,
            "action": "SELL" if qty > 0 else "BUY", "shares": int(round(abs(qty)))}


def reconcile_positions(current_ibkr_qty: float, target_net: float) -> dict:
    """Startup/cycle reconciliation. Any mismatch halts entries (caller logs
    CRITICAL); exits remain possible."""
    mismatch = float(current_ibkr_qty) != float(target_net)
    return {"ok": not mismatch, "current": float(current_ibkr_qty),
            "target": float(target_net),
            "message": ("CRITICAL reconciliation mismatch: IBKR GLD qty "
                        f"{current_ibkr_qty} != virtual target_net {target_net}; entries halted"
                        if mismatch else "reconciled")}


def _ref_price(action: str, quote: dict, signal_bar_close):
    """Ref for marketable pricing: ask/bid, else last, else signal close (exits)."""
    last = quote.get("last") if quote else None
    if action == "BUY":
        for v in (quote.get("ask") if quote else None, last, signal_bar_close):
            if not _is_missing(v):
                return float(v)
    else:
        for v in (quote.get("bid") if quote else None, last, signal_bar_close):
            if not _is_missing(v):
                return float(v)
    return None


def _exec_qty(fill) -> float:
    ex = fill.execution
    # ib_async v3 Execution uses shares; keep quantity fallback for older shapes.
    v = getattr(ex, "shares", None)
    if v is None:
        v = getattr(ex, "quantity", None)
    return float(v or 0)


def _fill_commission(fill) -> float | None:
    cr = getattr(fill, "commissionReport", None)
    if cr is None:
        return None
    v = getattr(cr, "commissionAndFees", None)
    if v is None:
        v = getattr(cr, "commission", None)
    return float(v) if v is not None else None


def execute_delta(ib, contract, delta_qty: float, quote: dict,
                  account: str = config.ACCOUNT_ID, mode: str = "what_if",
                  signal_bar_close=None, wait_sec: int = 30) -> dict:
    """Execute (or preview) the netted delta. mode='what_if' uses whatIfOrder
    (no fill, no position change); mode='live' places a marketable limit,
    waits up to wait_sec, cancels any unfilled remainder, and reports fills."""
    if mode not in ("what_if", "live"):
        raise ValueError(f"mode must be what_if/live, got {mode!r}")
    if contract.symbol != config.ALLOWED_SYMBOL:
        raise ValueError(f"symbol lock: only {config.ALLOWED_SYMBOL} allowed")
    qty = int(round(abs(delta_qty)))
    if qty == 0:
        return {"mode": mode, "status": "NOOP", "filled_qty": 0}
    action = "BUY" if delta_qty > 0 else "SELL"
    ref = _ref_price(action, quote, signal_bar_close)
    if ref is None:
        raise ValueError("no reference price (bid/ask/last/signal close) to price order")
    order = build_marketable_limit_order(action, qty, bid=ref, ask=ref, account=account)
    slip_sign = 1 if action == "BUY" else -1
    telemetry = {
        "mode": mode, "action": action, "qty": qty,
        "limit_price": float(order.lmtPrice),
        "signal_bar_close": signal_bar_close,
        # Adverse-signed for both preview and live fills: positive = worse.
        "slippage_vs_signal_close": ((float(order.lmtPrice) - float(signal_bar_close)) * slip_sign
                                     if signal_bar_close is not None else None),
        "filled_qty": 0, "avg_fill_price": None, "commission": None,
        "commission_complete": False,
    }
    if mode == "what_if":
        state = ib.whatIfOrder(contract, order)
        what_if_comm = getattr(state, "commission", None)
        telemetry.update({
            "order_id": getattr(state, "orderId", getattr(order, "orderId", None)),
            "status": getattr(state, "status", "whatIf") or "whatIf",
            "commission": what_if_comm,
            "commission_complete": what_if_comm is not None,
            "init_margin_change": getattr(state, "initMarginChange", None),
            "maint_margin_change": getattr(state, "maintMarginChange", None),
            "equity_with_loan_change": getattr(state, "equityWithLoanChange", None),
        })
        return telemetry

    trade = ib.placeOrder(contract, order)
    for _ in range(wait_sec):
        if getattr(trade.orderStatus, "status", "") in ("Filled", "Cancelled", "ApiCancelled"):
            break
        ib.sleep(1)
    status = getattr(trade.orderStatus, "status", "Unknown")
    filled = float(getattr(trade.orderStatus, "filled", 0) or 0)
    if status not in ("Filled",) and filled < qty:
        ib.cancelOrder(order)
        ib.sleep(2)
        status = getattr(trade.orderStatus, "status", status)
        filled = float(getattr(trade.orderStatus, "filled", filled) or filled)
    # execDetails and commissionReport arrive asynchronously; wait briefly.
    fills = getattr(trade, "fills", []) or []
    for _ in range(10):
        if fills and all(_fill_commission(f) is not None for f in fills):
            break
        ib.sleep(0.5)
        fills = getattr(trade, "fills", []) or []
    if fills:
        fq = sum(_exec_qty(f) for f in fills)
        telemetry["avg_fill_price"] = (
            sum(float(f.execution.price) * _exec_qty(f) for f in fills) / fq
            if fq else getattr(trade.orderStatus, "avgFillPrice", None) or None)
        comms = [_fill_commission(f) for f in fills]
        telemetry["commission"] = (sum(c for c in comms if c is not None)
                                    if any(c is not None for c in comms) else None)
        telemetry["commission_complete"] = all(c is not None for c in comms)
        filled = fq or filled
    else:
        telemetry["avg_fill_price"] = getattr(trade.orderStatus, "avgFillPrice", None) or None
        telemetry["commission_complete"] = True
    # Refresh order state after the async wait so status matches the fills.
    status = getattr(trade.orderStatus, "status", status) or status
    filled = max(filled, float(getattr(trade.orderStatus, "filled", 0) or 0))
    if telemetry["avg_fill_price"] is not None and signal_bar_close is not None:
        # Adverse-signed slippage vs signal close: positive = worse than signal close.
        telemetry["slippage_vs_signal_close"] = (
            telemetry["avg_fill_price"] - float(signal_bar_close)) * slip_sign
    telemetry.update({"order_id": getattr(order, "orderId", None),
                      "status": status, "filled_qty": filled})
    return telemetry
