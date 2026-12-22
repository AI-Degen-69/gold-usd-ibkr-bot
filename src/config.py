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
