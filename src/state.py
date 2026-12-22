"""Virtual-hedged state: S0 and S1 tracked independently, netted only when
computing the delta vs the real IBKR position (Phase 3). Phase 2 is dry-run,
so this state is simulation-only and persisted to state.json (gitignored).
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from src import config

STATE_PATH = Path("state.json")


@dataclass
class VirtualPosition:
    side: int = 0  # +1 long, -1 short, 0 flat
    qty: int = 0
    entry_price: float | None = None
    sl_price: float | None = None
    tp_price: float | None = None
    opened_at: str | None = None

    @property
    def signed_qty(self) -> int:
        return self.side * self.qty if self.side else 0

    @property
    def is_flat(self) -> bool:
        return self.side == 0

    def clear(self) -> None:
        self.__init__()


@dataclass
class BotState:
    s0: VirtualPosition = field(default_factory=VirtualPosition)
    s1: VirtualPosition = field(default_factory=VirtualPosition)
    last_processed_bar_time: str | None = None  # ISO ET; duplicate-bar idempotency guard

    def to_dict(self) -> dict:
        return {"s0": asdict(self.s0), "s1": asdict(self.s1),
                "last_processed_bar_time": self.last_processed_bar_time}

    @classmethod
    def from_dict(cls, d: dict) -> "BotState":
        return cls(s0=VirtualPosition(**(d.get("s0") or {})),
                   s1=VirtualPosition(**(d.get("s1") or {})),
                   last_processed_bar_time=d.get("last_processed_bar_time"))

    def save(self, path: Path = STATE_PATH) -> None:
        path = Path(path)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2))
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path = STATE_PATH) -> "BotState":
        path = Path(path)
        if not path.exists():
            return cls()
        return cls.from_dict(json.loads(path.read_text()))


def target_net_qty(state: BotState) -> int:
    """Hedged virtual positions net to a single IBKR quantity."""
    return state.s0.signed_qty + state.s1.signed_qty


def compute_net_delta(state: BotState, current_ibkr_qty: float) -> dict:
    """Pure: target_net = s0.signed + s1.signed; delta = target - current."""
    target = target_net_qty(state)
    return {"target_net": target, "current": current_ibkr_qty,
            "delta": target - current_ibkr_qty}


def _et(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("datetime must be tz-aware")
    return dt.astimezone(config.ET)


def is_s0_entry_window(now_et: datetime) -> bool:
    """S0 session window only (03:00-17:00 ET). Friday cutoff is separate."""
    t = _et(now_et).time()
    return config.S0_ENTRY_FROM <= t < config.S0_ENTRY_TO


def is_friday_no_entry(now_et: datetime) -> bool:
    t = _et(now_et)
    return t.weekday() == 4 and t.time() >= config.FRIDAY_NO_ENTRY_AFTER


def is_friday_close(now_et: datetime) -> bool:
    return config.friday_flatten_due(_et(now_et))


def s1_entry_window_ok(now_et: datetime) -> bool:
    """S1 trades all hours; only the Friday cutoff applies."""
    return not is_friday_no_entry(now_et)


def entry_allowed(strategy: str, now_et: datetime) -> bool:
    t = _et(now_et)
    if strategy == "S0" and not is_s0_entry_window(t):
        return False
    if strategy == "S1" and not s1_entry_window_ok(t):
        return False
    if strategy not in ("S0", "S1"):
        raise ValueError(f"unknown strategy: {strategy!r}")
    return not is_friday_no_entry(t)
