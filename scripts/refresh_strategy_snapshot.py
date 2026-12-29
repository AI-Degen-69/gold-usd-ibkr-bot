"""Read-only on-demand refresh of the closed-bar strategy snapshot.

Uses clientId=51 by default (never 50 live bot, never 42 finance-os).
Never places orders or modifies state.json.
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from src import config
from src.bot import _cash_usd, _ibkr_gld_qty, build_snapshot_payload, pd_to_et, write_snapshot
from src.ibkr import connect_ib, fetch_gld_h1, gld_contract, get_quote


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Refresh read-only strategy diagnostics snapshot")
    ap.add_argument("--client-id", type=int, default=51,
                    help="IBKR API clientId (default 51; never reuse 50 or 42)")
    ap.add_argument("--mode", choices=("live", "dry-run"), default="live",
                    help="Target snapshot slot (live -> strategy_snapshot.json, dry-run -> _dry.json)")
    ap.add_argument("--output", type=str, default=None,
                    help="Optional explicit snapshot output path")
    args = ap.parse_args(argv)

    if args.client_id in (config.CLIENT_ID, 42):
        print(f"Refusing reserved clientId={args.client_id}", file=sys.stderr)
        return 2

    default_rel = config.SNAPSHOT_LIVE_PATH if args.mode == "live" else config.SNAPSHOT_DRY_PATH
    out_path = Path(args.output) if args.output else (REPO_ROOT / default_rel)

    ib = connect_ib(readonly=True, client_id=args.client_id)
    try:
        contract = gld_contract(ib)
        df = fetch_gld_h1(ib, contract)
        if df.empty:
            raise RuntimeError("no closed H1 bars returned")
        bar_time = pd_to_et(df.iloc[-1]["date"])
        now_et = datetime.now(config.ET)
        quote = get_quote(ib, contract)
        try:
            cash_usd = _cash_usd(ib)
        except Exception:
            cash_usd = None
        try:
            ibkr_qty = _ibkr_gld_qty(ib)
        except Exception:
            ibkr_qty = None
        payload = build_snapshot_payload(
            df,
            bar_time_et=bar_time.isoformat(),
            captured_at_et=now_et.isoformat(),
            mode=args.mode,
            source="ibkr_readonly",
            quote=quote,
            cash_usd=cash_usd,
            current_ibkr_qty=ibkr_qty,
            max_spread=config.MAX_SPREAD_USD,
        )
        write_snapshot(out_path, payload)
        print(json.dumps({
            "ok": True,
            "path": str(out_path),
            "bar_time_et": payload["bar_time_et"],
            "bars_count": payload["bars_count"],
            "s0_signal": payload["strategies"]["S0"]["signal"],
            "s1_signal": payload["strategies"]["S1"]["signal"],
        }))
        return 0
    finally:
        try:
            ib.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
