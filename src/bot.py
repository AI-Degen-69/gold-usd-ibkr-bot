"""Phase 2 --dry-run H1 daemon (read-only; never calls placeOrder).

Each cycle: pull closed GLD H1 bars, get a quote, evaluate S0/S1 virtual
positions (SL/TP on the last closed bar, opposite-signal close & reverse,
Friday flatten), compute the hedged net delta vs the real IBKR GLD quantity,
persist the virtual state to state.json, and append one row to logs/audit.csv.
--dry-run is the default and only Phase 2 mode; hypothetical orders written
to the audit log are strings, never sent.
"""

import argparse
import csv
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from src import config
from src.ibkr import connect_ib, fetch_gld_h1, gld_contract, get_quote
from src.replay import evaluate_bar_exit, shares_for_risk
from src.state import (
    BotState,
    compute_net_delta,
    entry_allowed,
    is_friday_close,
)
from src.strategies import evaluate_s0, evaluate_s1

ET = config.ET
AUDIT_PATH = Path("logs/audit.csv")
AUDIT_FIELDS = [
    "timestamp_et", "bar_time_et", "close", "bid", "ask", "spread", "is_delayed",
    "s0_signal", "s1_signal", "s0_side", "s0_qty", "s1_side", "s1_qty",
    "target_net", "current_ibkr_qty", "delta", "hypothetical_order", "notes",
]


def _fmt(v):
    return "" if v is None else v


def run_cycle(ib, contract, state: BotState, max_spread: float) -> dict:
    df = fetch_gld_h1(ib, contract)
    if df.empty:
        raise RuntimeError("no closed H1 bars returned")
    last = df.iloc[-1]
    bar_time = pd_to_et(last["date"])
    now_et = datetime.now(ET)
    close = float(last["close"])
    quote = get_quote(ib, contract)
    spread_ok = quote["spread"] is None or quote["spread"] <= max_spread
    results = {"S0": evaluate_s0(df), "S1": evaluate_s1(df)}
    notes = []
    if not spread_ok:
        notes.append(f"spread {quote['spread']:.2f} > cap {max_spread:.2f}: new entries blocked")
    if quote["is_delayed"]:
        notes.append("delayed quote")

    for name, pos in (("S0", state.s0), ("S1", state.s1)):
        prefix = name.lower()
        if not pos.is_flat and is_friday_close(now_et):
            notes.append(f"{prefix} Friday flatten at close {close}")
            pos.clear()
            continue
        if not pos.is_flat:
            hit = evaluate_bar_exit(pos.side, pos.sl_price, pos.tp_price,
                                    float(last["high"]), float(last["low"]))
            if hit:
                notes.append(f"{prefix} virtual exit {hit[1]} at {hit[0]}")
                pos.clear()
        sig = results[name]["signal"]
        if sig != 0 and not pos.is_flat and sig == -pos.side:
            notes.append(f"{prefix} opposite signal: virtual close & reverse at close {close}")
            pos.clear()
        if sig != 0 and pos.is_flat:
            if not entry_allowed(name, now_et):
                notes.append(f"{prefix} signal {sig:+d} outside ET entry window/Friday cutoff")
            elif not spread_ok:
                notes.append(f"{prefix} signal {sig:+d} blocked by spread cap")
            else:
                r = results[name]
                qty = shares_for_risk(r["sl_dist"])
                if qty > 0 and r["sl"] is not None:
                    pos.side, pos.qty = sig, qty
                    pos.entry_price, pos.sl_price, pos.tp_price = close, r["sl"], r["tp"]
                    pos.opened_at = now_et.isoformat()
                    notes.append(f"{prefix} virtual {'LONG' if sig > 0 else 'SHORT'} {qty} @ {close} "
                                 f"SL {r['sl']:.2f} TP {r['tp']:.2f} (dry-run fill at signal close)")

    current_qty = sum(float(p.position) for p in ib.positions(account=config.ACCOUNT_ID)
                      if p.contract.symbol == "GLD")
    net = compute_net_delta(state, current_qty)
    delta = net["delta"]
    if delta > 0:
        hypothetical = f"BUY {delta:g} GLD (NOT SENT, dry-run)"
    elif delta < 0:
        hypothetical = f"SELL {-delta:g} GLD (NOT SENT, dry-run)"
    else:
        hypothetical = "NOOP (NOT SENT, dry-run)"

    row = {
        "timestamp_et": now_et.isoformat(),
        "bar_time_et": bar_time.isoformat(),
        "close": close,
        "bid": _fmt(quote["bid"]), "ask": _fmt(quote["ask"]),
        "spread": _fmt(quote["spread"]), "is_delayed": quote["is_delayed"],
        "s0_signal": results["S0"]["signal"], "s1_signal": results["S1"]["signal"],
        "s0_side": state.s0.side, "s0_qty": state.s0.qty,
        "s1_side": state.s1.side, "s1_qty": state.s1.qty,
        "target_net": net["target_net"], "current_ibkr_qty": current_qty,
        "delta": delta, "hypothetical_order": hypothetical,
        "notes": "; ".join(notes),
    }
    state.save()
    append_audit(row)
    return row


def pd_to_et(value) -> datetime:
    ts = value.to_pydatetime() if hasattr(value, "to_pydatetime") else value
    if ts.tzinfo is None:
        from datetime import timezone
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(ET)


def append_audit(row: dict, path: Path = AUDIT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=AUDIT_FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def sleep_until_next_cycle(offset_sec: int) -> None:
    now = datetime.now(ET).replace(second=0, microsecond=0)
    nxt = now + timedelta(hours=1) + timedelta(seconds=offset_sec)
    wait = (nxt - datetime.now(ET)).total_seconds()
    if wait > 0:
        print(f"Sleeping {wait:.0f}s until next H1 cycle...", flush=True)
        time.sleep(wait)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="GLD H1 bot (Phase 2: dry-run only)")
    ap.add_argument("--dry-run", action="store_true", default=True,
                    help="simulate only; never send orders (default, Phase 2 mandatory)")
    ap.add_argument("--once", action="store_true", help="run a single cycle and exit")
    ap.add_argument("--delay-offset-sec", type=int, default=915,
                    help="seconds after H1 close to wake (915 while IBKR error 2188 delay is active)")
    ap.add_argument("--max-spread", type=float, default=0.45,
                    help="max bid/ask spread ($) for new virtual entries")
    args = ap.parse_args(argv)
    if not args.dry_run:
        print("Phase 2 requires --dry-run; refusing to run live.", file=sys.stderr)
        return 2

    state = BotState.load()
    ib = connect_ib(readonly=True)
    try:
        contract = gld_contract(ib)
        print(f"Connected clientId={config.CLIENT_ID} account={config.ACCOUNT_ID} "
              f"dry-run=True delay_offset={args.delay_offset_sec}s")
        while True:
            try:
                if not ib.isConnected():
                    raise ConnectionError("TWS disconnected; reconnecting")
                row = run_cycle(ib, contract, state, args.max_spread)
                print(row, flush=True)
            except Exception as exc:
                print(f"Cycle failed ({type(exc).__name__}: {exc}); reconnecting in 30s...", flush=True)
                try:
                    ib.disconnect()
                except Exception:
                    pass
                time.sleep(30)
                ib = connect_ib(readonly=True)
                contract = gld_contract(ib)
                if args.once:
                    raise
                continue
            if args.once:
                break
            sleep_until_next_cycle(args.delay_offset_sec)
    finally:
        try:
            ib.disconnect()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
