"""Magnifying-glass parity replay of S0/S1 on GLD H1 bars vs the .mq5 rules.

Pulls 90D of closed GLD H1 bars from TWS and caches them to
data/gld_h1_cache.csv (gitignored; delete to refresh). Replays trades with
next-bar-open fills, SL/TP from signal-bar close (SL_FIRST), Friday rules,
$100-risk sizing and IBKR commissions. Read-only: no orders are placed.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config
from src.ibkr import connect_ib, fetch_gld_h1, gld_contract
from src.replay import signal_series, simulate, summarize

CACHE = Path("data/gld_h1_cache.csv")


def load_bars() -> pd.DataFrame:
    if CACHE.exists():
        df = pd.read_csv(CACHE, parse_dates=["date"])
        print(f"Loaded {len(df)} bars from cache {CACHE}")
        return df
    ib = connect_ib(readonly=True)
    try:
        df = fetch_gld_h1(ib, gld_contract(ib))
    finally:
        ib.disconnect()
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(CACHE, index=False)
    print(f"Pulled {len(df)} closed bars from TWS; cached to {CACHE}")
    return df


def cadence_report(times: pd.Series) -> None:
    per_day = times.dt.date.value_counts().sort_index()
    gaps_h = times.diff().dt.total_seconds() / 3600.0
    overnight_mask = (times.dt.hour < 4) | (times.dt.date != times.shift().dt.date)
    intraday = gaps_h[~overnight_mask]
    overnight = gaps_h[overnight_mask].dropna()
    print("=== Bar cadence (ET) ===")
    print(f"Bars/day mean={per_day.mean():.1f} median={per_day.median():.0f} "
          f"max={per_day.max()} trading days={len(per_day)}")
    print(f"Typical intraday gap: median={intraday.median():.2f}h p95={intraday.quantile(0.95):.2f}h")
    if len(overnight):
        print(f"Overnight gaps (20:00-04:00 ET window / day change): n={len(overnight)} "
              f"median={overnight.median():.2f}h mean={overnight.mean():.2f}h max={overnight.max():.2f}h")
    print(f"Gap histogram (hours): {gaps_h.round(1).value_counts().sort_index().head(8).to_dict()}")


def print_summary(name: str, trades: list[dict]) -> None:
    s = summarize(trades)
    pf = "inf" if np.isinf(s["profit_factor"]) else f"{s['profit_factor']:.2f}"
    print(f"{name}: trades={s['trades']} wins={s['wins']} win_rate={s['win_rate']:.1%} "
          f"net_pnl=${s['net_pnl']:.2f} profit_factor={pf} max_dd=${s['max_dd']:.2f}")


def print_trades(trades: list[dict]) -> None:
    print(f"{'strat':5} {'side':>5} {'qty':>4} {'entry_time(ET)':19} {'entry':>9} "
          f"{'exit_time(ET)':19} {'exit':>9} {'reason':15} {'net$':>9}")
    for t in sorted(trades, key=lambda x: x["entry_time"]):
        print(f"{t['strategy']:5} {t['side']:>+5} {t['qty']:>4} "
              f"{str(t['entry_time'])[:19]:19} {t['entry_price']:>9.2f} "
              f"{str(t['exit_time'])[:19]:19} {t['exit_price']:>9.2f} "
              f"{t['exit_reason']:15} {t['net_pnl']:>9.2f}")


def main() -> int:
    df = load_bars()
    times = pd.to_datetime(df["date"]).dt.tz_convert(config.ET) \
        if pd.to_datetime(df["date"]).dt.tz is not None else \
        pd.to_datetime(df["date"]).dt.tz_localize("UTC").dt.tz_convert(config.ET)
    print(f"Bars: {len(df)}  {times.iloc[0]} ET .. {times.iloc[-1]} ET")

    all_trades = []
    for strategy, sl_mult, tp_mult in (
            ("S0", config.S0_SL_MULT, config.S0_TP_MULT),
            ("S1", config.S1_SL_MULT, config.S1_TP_MULT)):
        signals, atr = signal_series(df, strategy)
        trades = simulate(df, strategy, signals, atr, sl_mult, tp_mult)
        print_summary(strategy, trades)
        all_trades += trades
    print_summary("COMBINED", sorted(all_trades, key=lambda x: x["exit_time"]))
    print("\n=== Trade table (all) ===")
    print_trades(all_trades)
    print()
    cadence_report(times)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
