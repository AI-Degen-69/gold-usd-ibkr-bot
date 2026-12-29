"""H1 bot daemon. Modes: --dry-run (default, read-only simulation),
--what-if (margin/commission previews only via whatIfOrder, no fills), and
--live (marketable-limit execution behind all Phase 3A guards). Phase 3A
verification exercises dry-run and what-if only.

Each cycle: pull closed GLD H1 bars, quote, reconcile IBKR GLD qty vs the
virtual state, evaluate S0/S1 virtual SL/TP + signals + Friday flatten,
compute the hedged net delta, run pre-trade guards, execute/preview (or
simulate), persist state.json, append logs/audit.csv, and record every
order attempt in logs/fills.csv.
"""

import argparse
import copy
import csv
import json
import math
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src import config
from src.execution import check_pretrade_guards, execute_delta, reconcile_positions
from src.ibkr import PositionStream, connect_ib, fetch_gld_h1, gld_contract, get_quote
from src.replay import evaluate_bar_exit, shares_for_risk
from src.state import BotState, compute_net_delta, entry_allowed, is_friday_close
from src.strategies import _clean_float, diagnose_s0, diagnose_s1, evaluate_s0, evaluate_s1

ET = config.ET
KILL_SWITCH_PATH = Path(config.KILL_SWITCH_PATH)
EVENTS_PATH = Path("logs/events.log")
AUDIT_PATH = Path("logs/audit.csv")


def kill_switch_active(path: Path = KILL_SWITCH_PATH) -> bool:
    return Path(path).exists()


def entries_blocked(kill_active: bool, halt_all: bool) -> bool:
    """Kill-switch (or halt-all) blocks new entries; exits continue unless halt-all."""
    return bool(kill_active or halt_all)


def exits_allowed(kill_active: bool, halt_all: bool) -> bool:
    """Exits/flatten still allowed under a plain kill-switch; --halt-all stops them too."""
    return not halt_all


def backoff_delay(attempt: int) -> int:
    """Reconnect backoff: 5s -> 15s -> 30s -> 60s (capped). attempt is 0-based."""
    seq = config.RECONNECT_BACKOFF_SEC
    return seq[min(max(attempt, 0), len(seq) - 1)]


def event_log(message: str, path: Path = EVENTS_PATH) -> None:
    """Structured HEARTBEAT/RECONNECT/PREFLIGHT audit line (stdout + logs/events.log)."""
    line = f"{datetime.now(ET).isoformat()} {message}"
    print(line, flush=True)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass
FILLS_PATH = Path("logs/fills.csv")
AUDIT_FIELDS = [
    "timestamp_et", "mode", "bar_time_et", "close", "bid", "ask", "spread", "is_delayed",
    "s0_signal", "s1_signal", "s0_side", "s0_qty", "s1_side", "s1_qty",
    "target_net", "current_ibkr_qty", "delta", "hypothetical_order",
    "strategy_events", "notes",
]
FILLS_FIELDS = [
    "timestamp_et", "mode", "strategy_events", "signal_bar_close", "bid", "ask",
    "spread", "is_delayed", "delta", "limit_price", "fill_price",
    "slippage_vs_close", "commission", "commission_complete", "status",
    "ibkr_net_after", "detail",
]


def _fmt(v):
    return "" if v is None else v


def _fill_status(v) -> str:
    """Normalize legacy boolean/truthy status values to Filled/Failed strings."""
    if isinstance(v, bool):
        return "Filled" if v else "Failed"
    s = "" if v is None else str(v)
    if s.strip().lower() == "true":
        return "Filled"
    if s.strip().lower() == "false":
        return "Failed"
    return s


def _append_csv(path: Path, fields, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in fields})


def _record_fill(row: dict) -> None:
    """Append one fill row without letting an unwritable ledger stop monitoring."""
    try:
        _append_csv(FILLS_PATH, FILLS_FIELDS, row)
    except OSError as exc:
        event_log(f"FILL_LOG_FAILED {type(exc).__name__}: {exc}")


def _cash_usd(ib) -> float | None:
    for a in ib.accountSummary():
        if getattr(a, "account", "") == config.ACCOUNT_ID and a.tag == "TotalCashValue":
            try:
                return float(a.value)
            except (TypeError, ValueError):
                return None
    return None


def _ibkr_gld_qty(ib) -> float:
    return sum(float(p.position) for p in ib.positions(account=config.ACCOUNT_ID)
               if p.contract.symbol == "GLD")


def build_snapshot_payload(df, *, bar_time_et: str, captured_at_et: str,
                           mode: str, source: str, quote: dict | None,
                           cash_usd: float | None, current_ibkr_qty: float | None,
                           max_spread: float = config.MAX_SPREAD_USD) -> dict:
    """Build strict-JSON strategy diagnostics snapshot from closed H1 bars."""
    q = quote or {}
    return {
        "bar_time_et": bar_time_et,
        "captured_at_et": captured_at_et,
        "mode": mode,
        "source": source,
        "bars_count": int(len(df)),
        "quote": {
            "bid": _clean_float(q.get("bid")),
            "ask": _clean_float(q.get("ask")),
            "last": _clean_float(q.get("last")),
            "spread": _clean_float(q.get("spread")),
            "is_delayed": bool(q.get("is_delayed", False)),
            "source": q.get("source"),
            "source_tier": q.get("source_tier"),
        },
        "cash_usd": _clean_float(cash_usd),
        "current_ibkr_qty": _clean_float(current_ibkr_qty),
        "max_spread": _clean_float(max_spread),
        "strategies": {
            "S0": diagnose_s0(df),
            "S1": diagnose_s1(df),
        },
    }


def write_snapshot(path: Path, payload: dict) -> None:
    """Atomically write strict JSON snapshot (no NaN/Inf) with unique temp file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, indent=2, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(dir=p.parent, prefix=f"{p.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def run_cycle(ib, contract, state: BotState, mode: str = "dry-run",
              risk_usd: float = config.RISK_USD_PER_TRADE,
              max_per_strat: int = config.MAX_SHARES_PER_STRATEGY,
              max_spread: float = config.MAX_SPREAD_USD,
              kill_path: Path = KILL_SWITCH_PATH, halt_all: bool = False,
              state_path: Path | None = None,
              snapshot_path: Path | None = None) -> dict:
    # State isolation: live writes state.json only; dry-run/what-if write state_dry.json.
    if state_path is None:
        state_path = Path(config.STATE_LIVE_PATH if mode == "live" else config.STATE_DRY_PATH)
    df = fetch_gld_h1(ib, contract)
    if df.empty:
        raise RuntimeError("no closed H1 bars returned")
    last = df.iloc[-1]
    bar_time = pd_to_et(last["date"])
    now_et = datetime.now(ET)
    close = float(last["close"])
    quote = get_quote(ib, contract)
    results = {"S0": evaluate_s0(df), "S1": evaluate_s1(df)}
    notes, events = [], []
    if quote["is_delayed"]:
        notes.append("delayed quote")
    # Duplicate-bar idempotency: same latest closed bar as last cycle -> NOOP.
    duplicate_bar = (state.last_processed_bar_time is not None
                     and state.last_processed_bar_time == bar_time.isoformat())
    if duplicate_bar:
        notes.append(f"NOOP_SAME_BAR bar_time={bar_time.isoformat()} already processed; "
                     "skipping signal/entry re-evaluation")
        events.append("NOOP_SAME_BAR")
    kill_active = kill_switch_active(kill_path)
    # Reconcile PRE-cycle virtual target vs IBKR actual. (Comparing after new
    # virtual entries would flag every simulated entry as a mismatch.)
    current_qty = _ibkr_gld_qty(ib)
    recon = reconcile_positions(current_qty, state.s0.signed_qty + state.s1.signed_qty)
    recon_halts = (not recon["ok"]) and mode == "live"
    if not recon["ok"] and mode == "live":
        print(f"CRITICAL {recon['message']}", flush=True)
        notes.append(recon["message"] + "; entries halted until resolved")
    elif not recon["ok"]:
        # Dry-run/what-if: virtual != IBKR is expected (nothing was traded).
        # Informational only so the soak runs continuously; live state is isolated.
        notes.append(f"RECON_DRY_MODE: IBKR GLD={current_qty:g} != virtual target="
                     f"{state.s0.signed_qty + state.s1.signed_qty} (informational in {mode} mode)")
    if kill_active:
        notes.append("KILL_SWITCH_ACTIVE: new entries refused"
                     + ("; exits/flatten also halted (--halt-all)" if halt_all else
                        "; scheduled exits/flatten still allowed"))
        events.append("KILL_SWITCH_ACTIVE")

    opened = []  # strategy names with a virtual entry opened this cycle

    def revert_opened():
        for n in opened:
            getattr(state, n.lower()).clear()

    for name, pos in (() if duplicate_bar else (("S0", state.s0), ("S1", state.s1))):
        prefix = name.lower()
        if kill_active and halt_all:
            notes.append(f"{prefix} position change halted by --halt-all")
            continue
        if not pos.is_flat and is_friday_close(now_et):
            events.append(f"{prefix} FRIDAY_FLATTEN at {close}")
            pos.clear()
            continue
        if not pos.is_flat:
            hit = evaluate_bar_exit(pos.side, pos.sl_price, pos.tp_price,
                                    float(last["high"]), float(last["low"]))
            if hit:
                events.append(f"{prefix} virtual exit {hit[1]} at {hit[0]}")
                pos.clear()
        sig = results[name]["signal"]
        if sig != 0 and not pos.is_flat and sig == -pos.side:
            events.append(f"{prefix} opposite signal: virtual close & reverse at {close}")
            pos.clear()
        if sig != 0 and pos.is_flat:
            if recon_halts:
                notes.append(f"{prefix} signal {sig:+d} blocked by reconciliation halt")
            elif entries_blocked(kill_active, halt_all):
                notes.append(f"{prefix} signal {sig:+d} blocked by KILL_SWITCH_ACTIVE")
            elif not entry_allowed(name, now_et):
                notes.append(f"{prefix} signal {sig:+d} outside ET entry window/Friday cutoff")
            else:
                r = results[name]
                qty = min(max_per_strat, shares_for_risk(r["sl_dist"], risk_usd))
                if qty > 0 and r["sl"] is not None:
                    pos.side, pos.qty = sig, qty
                    pos.entry_price, pos.sl_price, pos.tp_price = close, r["sl"], r["tp"]
                    pos.opened_at = now_et.isoformat()
                    opened.append(name)
                    events.append(f"{prefix} virtual {'LONG' if sig > 0 else 'SHORT'} {qty} @ {close} "
                                  f"SL {r['sl']:.2f} TP {r['tp']:.2f}")

    hypothetical = "NOOP"
    fill_detail = ""
    snap_cash_fetched = False
    snap_cash = None
    if duplicate_bar:
        hypothetical = "NOOP_SAME_BAR"
    elif recon_halts:
        hypothetical = "HALTED (reconciliation mismatch; entries blocked)"
    else:
        net = compute_net_delta(state, current_qty)
        delta = net["delta"]
        if delta > 0:
            hypothetical = f"BUY {delta:g} GLD"
        elif delta < 0:
            hypothetical = f"SELL {-delta:g} GLD"
        if delta != 0:
            action = "BUY" if delta > 0 else "SELL"
            ref = quote["ask"] if action == "BUY" else quote["bid"]
            ref = ref if ref is not None else (quote["last"] if quote["last"] is not None else close)
            is_entry = bool(opened)
            snap_cash = _cash_usd(ib)
            snap_cash_fetched = True
            guards = check_pretrade_guards(
                symbol="GLD", account=config.ACCOUNT_ID, target_net=net["target_net"],
                is_entry=is_entry, action=action, bid=quote["bid"], ask=quote["ask"],
                spread=quote["spread"], is_delayed=quote["is_delayed"],
                source_tier=quote.get("source_tier"),
                cash_total_usd=snap_cash, estimated_cost=abs(delta) * ref,
                max_total_net_shares=config.MAX_TOTAL_NET_SHARES, max_spread=max_spread)
            if mode == "dry-run":
                hypothetical += " (NOT SENT, dry-run)"
                if not guards.ok:
                    notes.append("dry-run guard preview: " + "; ".join(guards.reasons))
            elif not guards.ok:
                revert_opened()
                notes.append("PRE-TRADE GUARD REJECTED: " + "; ".join(guards.reasons))
                hypothetical = "REFUSED (guard): " + "; ".join(guards.reasons)
                _append_csv(FILLS_PATH, FILLS_FIELDS, {
                    "timestamp_et": now_et.isoformat(), "mode": mode,
                    "strategy_events": "; ".join(events), "signal_bar_close": close,
                    "bid": _fmt(quote["bid"]), "ask": _fmt(quote["ask"]),
                    "spread": _fmt(quote["spread"]), "is_delayed": quote["is_delayed"],
                    "delta": delta, "status": "GUARD_REJECTED",
                    "ibkr_net_after": current_qty, "detail": "; ".join(guards.reasons)})
            else:
                tele = execute_delta(ib, contract, delta, quote, account=config.ACCOUNT_ID,
                                     mode=("what_if" if mode == "what-if" else "live"),
                                     signal_bar_close=close)
                filled = tele.get("filled_qty", 0) or 0
                signed_fill = (filled if delta > 0 else -filled) if mode == "live" else 0
                fill_detail = (f"status={tele.get('status')} commission={tele.get('commission')} "
                               f"limit={tele.get('limit_price')} fill={tele.get('avg_fill_price')}")
                notes.append(f"execution {mode}: {fill_detail}")
                hypothetical += f" ({mode}: {tele.get('status')}, NOT a live fill)" if mode == "what-if" \
                    else f" ({mode}: {tele.get('status')})"
                _append_csv(FILLS_PATH, FILLS_FIELDS, {
                    "timestamp_et": now_et.isoformat(), "mode": mode,
                    "strategy_events": "; ".join(events), "signal_bar_close": close,
                    "bid": _fmt(quote["bid"]), "ask": _fmt(quote["ask"]),
                    "spread": _fmt(quote["spread"]), "is_delayed": quote["is_delayed"],
                    "delta": delta, "limit_price": _fmt(tele.get("limit_price")),
                    "fill_price": _fmt(tele.get("avg_fill_price")),
                    "slippage_vs_close": _fmt(tele.get("slippage_vs_signal_close")),
                    "commission": _fmt(tele.get("commission")),
                    "commission_complete": _fmt(tele.get("commission_complete")),
                    "status": _fill_status(tele.get("status", "")),
                    "ibkr_net_after": current_qty + signed_fill, "detail": fill_detail})

    net = compute_net_delta(state, current_qty)
    row = {
        "timestamp_et": now_et.isoformat(), "mode": mode,
        "bar_time_et": bar_time.isoformat(), "close": close,
        "bid": _fmt(quote["bid"]), "ask": _fmt(quote["ask"]),
        "spread": _fmt(quote["spread"]), "is_delayed": quote["is_delayed"],
        "s0_signal": results["S0"]["signal"], "s1_signal": results["S1"]["signal"],
        "s0_side": state.s0.side, "s0_qty": state.s0.qty,
        "s1_side": state.s1.side, "s1_qty": state.s1.qty,
        "target_net": net["target_net"], "current_ibkr_qty": current_qty,
        "delta": net["delta"], "hypothetical_order": hypothetical,
        "strategy_events": "; ".join(events), "notes": "; ".join(notes),
    }
    if not duplicate_bar:
        state.last_processed_bar_time = bar_time.isoformat()
    state.save(state_path)
    _append_csv(AUDIT_PATH, AUDIT_FIELDS, row)
    try:
        snap_name = Path(
            config.SNAPSHOT_LIVE_PATH if mode == "live" else config.SNAPSHOT_DRY_PATH
        ).name
        target_snap = (
            Path(snapshot_path) if snapshot_path is not None
            else AUDIT_PATH.parent / snap_name
        )
        if not snap_cash_fetched:
            try:
                snap_cash = _cash_usd(ib)
            except Exception:
                snap_cash = None
        payload = build_snapshot_payload(
            df,
            bar_time_et=bar_time.isoformat(),
            captured_at_et=now_et.isoformat(),
            mode=mode,
            source="bot_cycle",
            quote=quote,
            cash_usd=snap_cash,
            current_ibkr_qty=current_qty,
            max_spread=max_spread,
        )
        write_snapshot(target_snap, payload)
    except Exception as exc:
        event_log(f"SNAPSHOT_WRITE_FAILED {type(exc).__name__}: {exc}")
    return row


def pd_to_et(value) -> datetime:
    ts = value.to_pydatetime() if hasattr(value, "to_pydatetime") else value
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(ET)


def _live_price(v) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f <= 0:
        return None
    return f


def evaluate_intrabar_exit(side: int, sl_price: float, tp_price: float,
                           bid=None, ask=None, last=None):
    """Intrabar SL/TP trigger on a live streaming quote (SL_FIRST)."""
    if side not in (1, -1):
        return None
    sl = _live_price(sl_price)
    tp = _live_price(tp_price)
    if sl is None or tp is None:
        return None
    price = _live_price(bid if side > 0 else ask)
    if price is None:
        price = _live_price(last)
    if price is None:
        return None
    if side > 0:
        hit_sl, hit_tp = price <= sl, price >= tp
    else:
        hit_sl, hit_tp = price >= sl, price <= tp
    if hit_sl:
        return price, "INTRABAR_SL"
    if hit_tp:
        return price, "INTRABAR_TP"
    return None


def _has_open_position(state: BotState) -> bool:
    return state is not None and not (state.s0.is_flat and state.s1.is_flat)


def _sync_state_from_disk(state: BotState, state_path: Path | None) -> None:
    """Adopt persisted state changed by an external tool (e.g. operator flatten)."""
    if state_path is None or not Path(state_path).exists():
        return
    persisted = BotState.load(state_path)
    if persisted.to_dict() == state.to_dict():
        return
    state.s0 = persisted.s0
    state.s1 = persisted.s1
    state.last_processed_bar_time = persisted.last_processed_bar_time
    event_log("STATE_DISK_SYNC adopted externally changed persisted state")


def _has_open_gld_order(ib) -> bool:
    open_orders = getattr(ib, "openOrders", None)
    if not callable(open_orders):
        return False
    try:
        return any(getattr(getattr(o, "contract", None), "symbol", config.SYMBOL)
                   == config.SYMBOL for o in open_orders())
    except Exception:
        return False


def _reduced_saved_positions(saved: dict, delta: float, filled: float) -> dict:
    """Triggered positions reduced by shares already filled by a partial exit."""
    restored = {name: copy.deepcopy(pos) for name, pos in saved.items()}
    remaining = float(filled)
    if remaining <= 0:
        return restored
    reduce_side = 1 if delta < 0 else -1  # sell reduces longs; buy reduces shorts
    for want_side in (reduce_side, -reduce_side):
        for pos in restored.values():
            if remaining <= 1e-9:
                break
            if pos.side == want_side and pos.qty > 0:
                take = min(float(pos.qty), remaining)
                pos.qty = int(pos.qty - take)
                remaining -= take
                if pos.qty <= 0:
                    pos.clear()
    return restored


def handle_intrabar_exits(ib, contract, state: BotState, quote: dict, *,
                          mode: str = "dry-run", state_path: Path | None = None,
                          max_spread: float = config.MAX_SPREAD_USD,
                          now_et: datetime | None = None,
                          halt_all: bool = False,
                          kill_path: Path = KILL_SWITCH_PATH,
                          wait_sec: int = 30) -> list[str]:
    """Check both virtual strategies against one live stream quote.

    Clears only triggered strategies, executes the resulting net delta, and
    keeps partial fills accounted when an order only partly fills.
    """
    if quote is None or quote.get("is_delayed"):
        return []
    now_et = now_et or datetime.now(ET)
    if state_path is None:
        state_path = Path(config.STATE_LIVE_PATH if mode == "live" else config.STATE_DRY_PATH)
    _sync_state_from_disk(state, state_path)
    triggered = []
    for name in ("S0", "S1"):
        pos = getattr(state, name.lower())
        if pos.is_flat:
            continue
        snap = copy.deepcopy(pos)
        hit = evaluate_intrabar_exit(snap.side, snap.sl_price, snap.tp_price,
                                     bid=quote.get("bid"), ask=quote.get("ask"),
                                     last=quote.get("last"))
        if hit:
            triggered.append((name, snap, hit[0], hit[1]))
    if not triggered:
        return []
    if halt_all and kill_switch_active(kill_path):
        event_log(f"INTRABAR_BLOCKED halt_all kill_switch active "
                  f"triggered={','.join(t[0] for t in triggered)}; will retry")
        return []
    if mode == "live" and _has_open_gld_order(ib):
        event_log(f"INTRABAR_BLOCKED unresolved open GLD order "
                  f"triggered={','.join(t[0] for t in triggered)}; will retry")
        return []

    bid, ask = quote.get("bid"), quote.get("ask")
    spread = quote.get("spread")
    if spread is None and bid is not None and ask is not None:
        spread = ask - bid
    if spread is None or spread > max_spread:
        event_log(f"INTRABAR_BLOCKED spread={spread} (cap {max_spread}) "
                  f"triggered={','.join(t[0] for t in triggered)}; will retry")
        return []

    saved = {name: copy.deepcopy(getattr(state, name.lower()))
             for name, _, _, _ in triggered}
    for name, _, _, _ in triggered:
        getattr(state, name.lower()).clear()
    ref = quote.get("last") or bid or ask
    tele = {}
    filled = 0.0
    partial = False
    try:
        target = state.s0.signed_qty + state.s1.signed_qty
        current_qty = _ibkr_gld_qty(ib)
        delta = target - current_qty
        action = "BUY" if delta > 0 else ("SELL" if delta < 0 else None)
        guards = check_pretrade_guards(
            symbol=contract.symbol, account=config.ACCOUNT_ID, target_net=target,
            is_entry=False, action=action, bid=bid, ask=ask, spread=spread,
            is_delayed=bool(quote.get("is_delayed")),
            source_tier=quote.get("source_tier"), max_spread=max_spread)
        if not guards.ok:
            raise RuntimeError("; ".join(guards.reasons))
        if delta != 0 and mode != "dry-run":
            tele = execute_delta(
                ib, contract, delta, quote, account=config.ACCOUNT_ID,
                mode=("what_if" if mode == "what-if" else "live"),
                signal_bar_close=ref, wait_sec=max(1, int(wait_sec)))
            if mode == "live":
                filled = float(tele.get("filled_qty") or 0)
                partial = filled + 1e-9 < abs(delta)
            elif mode == "what-if":
                if tele.get("status") in (None, "", "Inactive", "Cancelled"):
                    raise RuntimeError(f"what-if rejected status={tele.get('status')}")
        if partial:
            for name, pos in _reduced_saved_positions(saved, delta, filled).items():
                setattr(state, name.lower(), pos)
        state.save(state_path)
    except Exception as exc:
        for name, orig in saved.items():
            setattr(state, name.lower(), orig)
        event_log(f"INTRABAR_EXIT_FAILED {'/'.join(t[0] for t in triggered)} "
                  f"{type(exc).__name__}: {exc}; state restored, will retry")
        return []

    events = []
    for name, snap, price, reason in triggered:
        msg = (f"{name.lower()} {reason} at {price} qty={snap.qty} "
               f"side={snap.side} sl={snap.sl_price} tp={snap.tp_price}")
        events.append(msg)
    if partial:
        signed_fill = filled if delta > 0 else -filled
        msg = (f"{'/'.join(t[0] for t in triggered)} partial exit filled="
               f"{filled:g}/{abs(delta):g} status={tele.get('status')}; "
               "remaining position retained")
        event_log(msg)
        _record_fill({
            "timestamp_et": now_et.isoformat(), "mode": mode,
            "strategy_events": "; ".join(events + [msg]),
            "signal_bar_close": _fmt(ref), "bid": _fmt(bid), "ask": _fmt(ask),
            "spread": _fmt(spread), "is_delayed": bool(quote.get("is_delayed")),
            "delta": delta, "limit_price": _fmt(tele.get("limit_price")),
            "fill_price": _fmt(tele.get("avg_fill_price")),
            "slippage_vs_close": _fmt(tele.get("slippage_vs_signal_close")),
            "commission": _fmt(tele.get("commission")),
            "commission_complete": _fmt(tele.get("commission_complete")),
            "status": _fill_status(tele.get("status", "")),
            "ibkr_net_after": current_qty + signed_fill,
            "detail": f"intrabar partial exit delta={delta} filled={filled:g} "
                      f"target={target}"})
        return []

    for msg in events:
        event_log(msg)
    filled_net = delta if (mode == "live" and delta != 0) else 0
    status = tele.get("status") if tele else ("NO_DELTA" if delta == 0 else "DRY_RUN_SIMULATED")
    _record_fill({
        "timestamp_et": now_et.isoformat(), "mode": mode,
        "strategy_events": "; ".join(events),
        "signal_bar_close": _fmt(ref), "bid": _fmt(bid), "ask": _fmt(ask),
        "spread": _fmt(spread), "is_delayed": bool(quote.get("is_delayed")),
        "delta": delta, "limit_price": _fmt(tele.get("limit_price")),
        "fill_price": _fmt(tele.get("avg_fill_price")),
        "slippage_vs_close": _fmt(tele.get("slippage_vs_signal_close")),
        "commission": _fmt(tele.get("commission")),
        "commission_complete": _fmt(tele.get("commission_complete")),
        "status": _fill_status(status), "ibkr_net_after": current_qty + filled_net,
        "detail": f"intrabar exit delta={delta} target={target}"})
    return events


MIN_WAKE_FLOOR_SEC = 5
INTRABAR_EXEC_RESERVE_SEC = 8  # cancel ack (2s) + commission wait (up to 5s) + margin


def next_wake(now_et: datetime, delay_offset_sec: int) -> datetime:
    """Clock-anchored next wake: top-of-hour + offset, advanced past `now`.

    Anchoring to the clock hour (not now+3600+offset) gives zero cumulative
    drift. A <5s gap is pushed to the next hour so the loop never busy-spins
    on the boundary.
    """
    hour_start = now_et.replace(minute=0, second=0, microsecond=0)
    target = hour_start + timedelta(seconds=delay_offset_sec)
    while target <= now_et:
        target += timedelta(hours=1)
    if (target - now_et).total_seconds() < MIN_WAKE_FLOOR_SEC:
        target += timedelta(hours=1)
    return target


def sleep_seconds(now_et: datetime, delay_offset_sec: int) -> float:
    return (next_wake(now_et, delay_offset_sec) - now_et).total_seconds()


LIVENESS_MINUTES = (30, 40, 50, 55)  # 30m/20m/10m/5m before the H1 bar closes


def next_liveness_checkpoints(now_et: datetime, wake_time: datetime) -> list[datetime]:
    """Pre-bar-close checkpoints strictly between `now_et` and `wake_time`.

    Pure clock math on absolute times, so chunked sleeping never shifts
    the anchored H1 wake (e.g. :00:10).
    """
    out: list[datetime] = []
    hour = now_et.replace(minute=0, second=0, microsecond=0)
    while hour < wake_time:
        for minute in LIVENESS_MINUTES:
            cp = hour.replace(minute=minute)
            if now_et < cp < wake_time:
                out.append(cp)
        hour += timedelta(hours=1)
    return out


def liveness_checkpoint(ib, mode: str, wake_time: datetime, readonly: bool = True,
                         stream: PositionStream | None = None):
    """Verify TWS liveness only. Never signals, audit rows, or orders.

    Returns (ib, contract_or_None); contract is set only after a reconnect.
    """
    connected = bool(ib.isConnected()) if ib is not None else False
    contract = None
    if ib is not None and not connected:
        if stream is not None:  # cancel stream before tearing down/reconnecting
            stream.cancel()
        try:
            ib.disconnect()
        except Exception:
            pass
        new_ib = None
        try:
            new_ib = connect_ib(readonly=readonly)
            # qualifyContracts blocks on RequestTimeout (default 0 = forever);
            # bound it inside the remaining wake budget.
            remaining = (wake_time - datetime.now(ET)).total_seconds()
            new_ib.RequestTimeout = min(30.0, max(5.0, remaining))
            contract = gld_contract(new_ib)
            connected = bool(new_ib.isConnected())
            ib = new_ib
        except Exception:
            connected = False
            contract = None
            if new_ib is not None:  # don't leak an orphan clientId connection
                try:
                    new_ib.disconnect()
                except Exception:
                    pass
    event_log(f"LIVENESS ok mode={mode} connected={connected} "
              f"next_cycle={wake_time.isoformat()}")
    return ib, contract


def sleep_until_next_cycle(offset_sec: int, ib=None, mode: str = "dry-run",
                           readonly: bool = True, state: BotState | None = None,
                           contract=None, state_path: Path | None = None,
                           sl_poll_sec: int = config.SL_POLL_SEC,
                           max_spread: float = config.MAX_SPREAD_USD,
                           halt_all: bool = False,
                           kill_path: Path = KILL_SWITCH_PATH):
    """Sleep to the anchored wake in chunks, running liveness checks en route.

    While any strategy position is open, also polls one persistent streaming
    ticker every sl_poll_sec for intrabar SL/TP exits. The H1 wake never shifts.
    Returns (ib, contract_or_None); contract is set only if a checkpoint
    reconnected, so the caller can swap in the fresh connection.
    """
    now = datetime.now(ET)
    wake = next_wake(now, offset_sec)
    wait = (wake - now).total_seconds()
    if wait > 0:
        print(f"Sleeping {wait:.0f}s until next H1 cycle at {wake.isoformat()}...", flush=True)
    new_contract = None
    poll_sec = max(1, int(sl_poll_sec))
    stream = None
    if ib is not None and contract is not None and state is not None:
        stream = PositionStream(ib, contract)
    next_poll = None
    try:
        while True:
            now = datetime.now(ET)
            if now >= wake:
                break
            if state is not None:
                _sync_state_from_disk(state, state_path)
            open_pos = _has_open_position(state)
            connected = True
            if ib is not None and callable(getattr(ib, "isConnected", None)):
                connected = bool(ib.isConnected())
            if stream is not None:
                if open_pos and connected:
                    stream.sync(True, now_et=now)
                else:
                    stream.cancel()
                if not open_pos:
                    next_poll = None
                elif next_poll is None:
                    next_poll = now + timedelta(seconds=poll_sec)
            events = [("wake", wake)]
            cps = next_liveness_checkpoints(now, wake)
            if cps:
                events.append(("liveness", cps[0]))
            if open_pos and next_poll is not None and next_poll < wake:
                events.append(("poll", next_poll))
            kind, target = min(events, key=lambda e: (e[1], 0 if e[0] == "liveness" else 1))
            chunk = (target - datetime.now(ET)).total_seconds()
            if chunk > 0:
                _sleep(chunk, ib)
            now = datetime.now(ET)
            if now < target:
                continue
            if kind == "wake":
                break
            if kind == "liveness":
                if ib is not None and stream is not None and not ib.isConnected():
                    stream.cancel()
                old_ib = ib
                if ib is not None:
                    ib, reconn_contract = liveness_checkpoint(
                        ib, mode, wake, readonly, stream=stream)
                    if reconn_contract is not None:
                        new_contract = reconn_contract
                        contract = reconn_contract
                    if reconn_contract is not None or ib is not old_ib:
                        if stream is not None:
                            stream.cancel()
                        stream = (PositionStream(ib, contract)
                                  if ib is not None and contract is not None
                                  and state is not None else None)
            else:  # intrabar SL/TP poll
                step = timedelta(seconds=poll_sec)
                while next_poll is not None and next_poll <= now:
                    next_poll += step
                open_pos = _has_open_position(state)
                if stream is not None and open_pos:
                    stream.sync(True, now_et=now)
                    q = stream.quote()
                    if q is not None:
                        remaining = (wake - datetime.now(ET)).total_seconds()
                        if remaining >= INTRABAR_EXEC_RESERVE_SEC + 1:
                            handle_intrabar_exits(
                                ib, contract, state, q, mode=mode,
                                state_path=state_path, max_spread=max_spread,
                                now_et=now, halt_all=halt_all, kill_path=kill_path,
                                wait_sec=min(30, int(remaining) - INTRABAR_EXEC_RESERVE_SEC))
                    if not _has_open_position(state):
                        stream.cancel()
                        next_poll = None
                elif stream is not None:
                    stream.cancel()
                    next_poll = None
    finally:
        if stream is not None:
            stream.cancel()
    return ib, new_contract


def _sleep(seconds: float, ib=None) -> None:
    """Sleep via ib.sleep when connected so IB events (disconnects) are
    processed during the wait; plain time.sleep otherwise."""
    ib_sleep = getattr(ib, "sleep", None) if ib is not None else None
    if callable(ib_sleep):
        ib_sleep(seconds)
    else:
        time.sleep(seconds)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="GLD H1 bot (Phase 3A execution layer)")
    mode_group = ap.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", dest="mode", action="store_const", const="dry-run",
                            help="simulate only, read-only connection (default)")
    mode_group.add_argument("--what-if", dest="mode", action="store_const", const="what-if",
                            help="whatIfOrder margin/commission previews only; no fills")
    mode_group.add_argument("--live", dest="mode", action="store_const", const="live",
                            help="guarded marketable-limit execution (Phase 3B; not exercised in 3A)")
    ap.set_defaults(mode="dry-run")
    ap.add_argument("--once", action="store_true", help="run a single cycle and exit")
    ap.add_argument("--delay-offset-sec", type=int, default=915,
                    help="seconds after H1 close to wake in loop mode (915 while error 2188 delay active)")
    ap.add_argument("--risk-usd", type=float, default=config.RISK_USD_PER_TRADE)
    ap.add_argument("--max-shares-per-strat", type=int, default=config.MAX_SHARES_PER_STRATEGY)
    ap.add_argument("--max-spread", type=float, default=config.MAX_SPREAD_USD)
    ap.add_argument("--sl-poll-sec", type=int, default=config.SL_POLL_SEC,
                    help="intrabar SL/TP quote poll cadence in seconds while a position is open")
    ap.add_argument("--halt-all", action="store_true",
                    help="with KILL_SWITCH present, also block exits/flatten (default: exits allowed)")
    args = ap.parse_args(argv)

    readonly = args.mode == "dry-run"
    state_path = Path(config.STATE_LIVE_PATH if args.mode == "live" else config.STATE_DRY_PATH)
    state = BotState.load(state_path)
    ib = connect_ib(readonly=readonly)
    session_errors: list = []

    def _on_error(*a):
        ints = [x for x in a if isinstance(x, int)]
        strs = [x for x in a if isinstance(x, str)]
        session_errors.append((ints[-1] if ints else "?", strs[-1] if strs else str(a)))

    ib.errorEvent += _on_error
    try:
        contract = gld_contract(ib)
        print(f"Connected mode={args.mode} readonly={readonly} clientId={config.CLIENT_ID} "
              f"account={config.ACCOUNT_ID} risk_usd={args.risk_usd} "
              f"max_per_strat={args.max_shares_per_strat} delay_offset={args.delay_offset_sec}s "
              f"halt_all={args.halt_all} state_file={state_path}", flush=True)
        if args.mode == "live":
            from src.preflight import collect_checks
            checks = collect_checks(ib, contract, state, session_errors)
            event_log("PREFLIGHT " + " | ".join(
                f"{'PASS' if c['ok'] else 'FAIL'} {c['name']}: {c['detail']}" for c in checks))
            cash_ok = next(c["ok"] for c in checks if c["name"].startswith("1_"))
            write_ok = next(c["ok"] for c in checks if c["name"].startswith("2_"))
            quote_ok = next(c["ok"] for c in checks if c["name"].startswith("3_"))
            if not quote_ok:
                event_log("PREFLIGHT_WARN: delayed_or_missing_quote (entries will be refused until real-time Network B is active)")
            if not cash_ok or not write_ok:
                event_log("PREFLIGHT_FAILED: cash buffer or Error 321 write-access check failed; refusing to start --live")
                return 2
        attempt = 0
        while True:
            try:
                if not ib.isConnected():
                    raise ConnectionError("TWS disconnected; reconnecting")
                row = run_cycle(ib, contract, state, mode=args.mode, risk_usd=args.risk_usd,
                                max_per_strat=args.max_shares_per_strat, max_spread=args.max_spread,
                                halt_all=args.halt_all, state_path=state_path)
                print(row, flush=True)
                attempt = 0
                event_log(f"HEARTBEAT cycle ok mode={args.mode} target_net={row['target_net']} "
                          f"ibkr={row['current_ibkr_qty']}")
            except Exception as exc:
                delay = backoff_delay(attempt)
                event_log(f"RECONNECT pending attempt={attempt} backoff={delay}s after "
                          f"{type(exc).__name__}: {exc}")
                try:
                    ib.disconnect()
                except Exception:
                    pass
                time.sleep(delay)
                attempt += 1
                ib = connect_ib(readonly=readonly)
                ib.errorEvent += _on_error
                contract = gld_contract(ib)
                recon = reconcile_positions(_ibkr_gld_qty(ib),
                                            state.s0.signed_qty + state.s1.signed_qty)
                event_log(f"RECONNECT attempt={attempt} reconciled_ok={recon['ok']} "
                          f"current={recon['current']} target={recon['target']}"
                          + ("" if recon["ok"] else " CRITICAL mismatch: entries halted by cycle guards"))
                if args.once:
                    raise
                continue
            if args.once:
                break
            ib, new_contract = sleep_until_next_cycle(
                args.delay_offset_sec, ib=ib, mode=args.mode, readonly=readonly,
                state=state, contract=contract, state_path=state_path,
                sl_poll_sec=args.sl_poll_sec, max_spread=args.max_spread,
                halt_all=args.halt_all, kill_path=KILL_SWITCH_PATH)
            if new_contract is not None:  # a liveness checkpoint reconnected
                ib.errorEvent += _on_error
                contract = new_contract
    finally:
        try:
            ib.disconnect()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
