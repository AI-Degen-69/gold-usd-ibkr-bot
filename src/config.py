"""Phase 1 config. Read-only constants; no order logic lives here."""

from datetime import datetime, time
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

TWS_HOST = "127.0.0.1"
TWS_PORT = 7496
CLIENT_ID = 50  # 42 is reserved for ibkr-mcp in finance-os; never reuse it here
ACCOUNT_ID = "U3314869"  # primary margin account only
SYMBOL = "GLD"
EXCHANGE = "SMART"
CURRENCY = "USD"

# S0 = XAUUSD_H1_20261222_091125, S1 = XAUUSD_H1_20261222_092356_5 (reference .mq5)
S0_SMA_FAST = 13
S0_SMA_MID = 45
S0_SMA_SLOW = 84
S0_SL_MULT = 2.9
S0_TP_MULT = 3.1  # x stop distance
S0_ENTRY_FROM = time(3, 0)  # ET
S0_ENTRY_TO = time(17, 0)  # ET, exclusive

S1_KAMA_PERIOD = 47
S1_KAMA_FAST = 5
S1_KAMA_SLOW = 29
S1_ROC_PERIOD = 46
S1_SL_MULT = 3.4
S1_TP_MULT = 2.9  # x stop distance
S1_ENTRY_FROM = None  # all day
S1_ENTRY_TO = None

ATR_PERIOD = 14

# Phase 3A micro-live caps / execution guards (configurable; defaults are the
# initial magnifying-glass phase limits)
RISK_USD_PER_TRADE = 50.0
MAX_SHARES_PER_STRATEGY = 5
MAX_TOTAL_NET_SHARES = 10
CASH_BUFFER_USD = 5000.0  # USD cash must stay >= this after any BUY (no margin debt)
MAX_SPREAD_USD = 0.45  # hard entry gate in live/what-if modes
SL_POLL_SEC = 30  # intrabar SL/TP quote check cadence while a position is open
MARKETABLE_OFFSET = 0.05  # $ beyond bid/ask for marketable limit orders
ORDER_REF = "xau-ibkr-bot"
KILL_SWITCH_PATH = "KILL_SWITCH"  # repo-root file; existence blocks new entries
STATE_LIVE_PATH = "state.json"  # --live only; never written by dry-run/what-if
STATE_DRY_PATH = "state_dry.json"  # --dry-run/--what-if simulation state (gitignored)
SNAPSHOT_LIVE_PATH = "logs/strategy_snapshot.json"
SNAPSHOT_DRY_PATH = "logs/strategy_snapshot_dry.json"
RECONNECT_BACKOFF_SEC = (5, 15, 30, 60)  # escalating reconnect delays, capped at last
ALLOWED_SYMBOL = "GLD"
ALLOWED_ACCOUNT = "U3314869"

# Both strategies, ET (America/New_York)
FRIDAY_NO_ENTRY_AFTER = time(13, 0)
FRIDAY_FLATTEN_AT = time(15, 0)


def _et(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("datetime must be tz-aware; caller localizes/attaches first")
    return dt.astimezone(ET)


def entry_window_ok(strategy: str, dt: datetime) -> bool:
    """True if a new entry is allowed at dt under the strategy ET session window
    and the shared Friday cutoff. Does not check Friday flatten (Phase 2)."""
    if strategy == "S0":
        start, end = S0_ENTRY_FROM, S0_ENTRY_TO
    elif strategy == "S1":
        start, end = S1_ENTRY_FROM, S1_ENTRY_TO
    else:
        raise ValueError(f"unknown strategy: {strategy!r}")
    t = _et(dt)
    if start is not None and not (start <= t.time() < end):
        return False
    if t.weekday() == 4 and t.time() >= FRIDAY_NO_ENTRY_AFTER:  # Friday
        return False
    return True


def friday_flatten_due(dt: datetime) -> bool:
    """True at/after 15:00 ET on Friday."""
    t = _et(dt)
    return t.weekday() == 4 and t.time() >= FRIDAY_FLATTEN_AT
