"""Live-readiness checklist against TWS (previews only; no live orders).

Checks: (1) connected + cash buffer, (2) write access via whatIfOrder
(no Error 321), (3) real-time GLD bid/ask, (4) no Error 2188 on H1 bars,
(5) IBKR position == state.json target_net. Prints READY FOR --live: YES/NO.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ib_async import IB

from src import config
from src.ibkr import gld_contract
from src.preflight import collect_checks, verdict
from src.state import BotState


def exit_code(ready: bool) -> int:
    """0 only when READY FOR --live: YES; 1 otherwise (run_live.ps1 gate depends on this)."""
    return 0 if ready else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Live-readiness preflight (read-only + whatIf preview)")
    ap.add_argument("--client-id", type=int, default=config.CLIENT_ID,
                    help="IBKR clientId (dashboard uses 51; never 50 live bot or 42 finance-os)")
    args = ap.parse_args([] if argv is None else argv)  # tests call main() with no argv
    client_id = args.client_id
    ib = IB()
    errors = []

    def on_error(*args):
        ints = [a for a in args if isinstance(a, int)]
        strs = [a for a in args if isinstance(a, str)]
        code = ints[-1] if ints else "?"
        msg = strs[-1] if strs else str(args)
        errors.append((code, msg))
        if code not in (2104, 2106, 2107, 2108, 2158):
            print(f"IBKR_ERROR code={code} msg={msg!r}")

    ib.errorEvent += on_error
    try:
        ib.connect(config.TWS_HOST, config.TWS_PORT, clientId=client_id,
                   readonly=False, timeout=10)
    except Exception as exc:
        print(f"FAIL 1_tws_connected_cash_buffer: CONNECT_FAILED {type(exc).__name__}: {exc}")
        print("READY FOR --live: NO")
        print("Failing items: 1_tws_connected_cash_buffer")
        return 1
    try:
        contract = gld_contract(ib)
        print(f"Connected clientId={client_id} account={config.ACCOUNT_ID} "
              f"managed={ib.managedAccounts()}")
        # Reconciliation is against LIVE state (state.json), never state_dry.json.
        checks = collect_checks(ib, contract, BotState.load(Path(config.STATE_LIVE_PATH)), errors)
        v = verdict(checks)
        for c in checks:
            print(f"{'PASS' if c['ok'] else 'FAIL'} {c['name']}: {c['detail']}")
        print(f"READY FOR --live: {'YES' if v['ready'] else 'NO'}")
        if v["failing"]:
            print(f"Failing items: {', '.join(v['failing'])}")
        return exit_code(v["ready"])
    finally:
        ib.disconnect()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
