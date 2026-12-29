"""Local strategy control and analytics API (localhost only, 127.0.0.1:8765).

Hard-locks every action to GLD on U3314869. On-demand IBKR queries use
clientId=51 (never 50 live bot, never 42 finance-os). No live orders run from
this module directly; start and flatten shell out to the guarded scripts.
Routine polling reads local files only (state, logs, cache).
"""

import ast
import csv
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src import benchmarks, config
from src.replay import signal_series, simulate, summarize
from src.state import is_friday_close, is_friday_no_entry, is_s0_entry_window

REPO_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = REPO_ROOT / "logs"
DATA_DIR = REPO_ROOT / "data"
DIST_DIR = REPO_ROOT / "dashboard" / "dist"
STATE_LIVE = REPO_ROOT / "state.json"
STATE_DRY = REPO_ROOT / "state_dry.json"
KILL_SWITCH = REPO_ROOT / "KILL_SWITCH"
LOCK_FILE = LOGS_DIR / "bot.lock"
BOT_META = LOGS_DIR / "bot.meta.json"
AUDIT_CSV = LOGS_DIR / "audit.csv"
FILLS_CSV = LOGS_DIR / "fills.csv"
EVENTS_LOG = LOGS_DIR / "events.log"
DAEMON_DRY = LOGS_DIR / "daemon.log"
DAEMON_LIVE = LOGS_DIR / "daemon_live.log"
SNAPSHOT_LIVE = LOGS_DIR / Path(config.SNAPSHOT_LIVE_PATH).name
SNAPSHOT_DRY = LOGS_DIR / Path(config.SNAPSHOT_DRY_PATH).name
SCRIPTS_DIR = REPO_ROOT / "scripts"
GLD_CACHE = DATA_DIR / "gld_h1_cache.csv"
PYTHON = sys.executable
DASH_CLIENT_ID = "51"
HOST = "127.0.0.1"
PORT = 8765

app = FastAPI(title="GLD IBKR Bot Dashboard", docs_url="/api/docs",
              openapi_url="/api/openapi.json")


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------

def pid_alive(pid: int) -> bool:
    """Windows-safe PID liveness check (never sends a signal)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_lock_pid() -> int | None:
    try:
        raw = Path(LOCK_FILE).read_text().strip()
    except OSError:
        return None
    return int(raw) if raw.isdigit() else None


def bot_running() -> tuple[bool, int | None]:
    pid = read_lock_pid()
    if pid is not None and pid_alive(pid):
        return True, pid
    return False, pid


def _f(value) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def normalize_fill_status(value) -> str:
    """Map legacy boolean True/False fill status values to Filled/Failed."""
    if isinstance(value, bool):
        return "Filled" if value else "Failed"
    s = "" if value is None else str(value)
    if s.strip().lower() == "true":
        return "Filled"
    if s.strip().lower() == "false":
        return "Failed"
    return s


def _read_csv_rows(path: Path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    try:
        with p.open(newline="", encoding="utf-8", errors="replace") as f:
            rows = [dict(r) for r in csv.DictReader(f)]
    except OSError:
        return []
    for r in rows:
        if "status" in r:
            r["status"] = normalize_fill_status(r.get("status"))
    return rows


AUDIT_FIELDS = (
    "timestamp_et", "mode", "bar_time_et", "close", "bid", "ask", "spread",
    "is_delayed", "s0_signal", "s1_signal", "s0_side", "s0_qty", "s1_side",
    "s1_qty", "target_net", "current_ibkr_qty", "delta", "hypothetical_order",
    "strategy_events", "notes",
)
LEGACY_AUDIT_FIELDS = (
    "timestamp_et", "bar_time_et", "close", "bid", "ask", "spread",
    "is_delayed", "s0_signal", "s1_signal", "s0_side", "s0_qty", "s1_side",
    "s1_qty", "target_net", "current_ibkr_qty", "delta", "hypothetical_order",
    "notes",
)


def _read_audit_rows(path: Path) -> list[dict]:
    """Read logs/audit.csv and align legacy 18-column rows with AUDIT_FIELDS.

    Old rows lack mode and strategy_events. Files can mix 18-column and
    20-column rows under either header. Map by row width, not header.
    """
    try:
        with Path(path).open(newline="", encoding="utf-8", errors="replace") as f:
            raw = list(csv.reader(f))
    except OSError:
        return []
    out = []
    for row in raw[1:]:
        if not row or all(not c.strip() for c in row):
            continue
        if len(row) == len(LEGACY_AUDIT_FIELDS):
            d = {k: row[i] for i, k in enumerate(LEGACY_AUDIT_FIELDS)}
            d["mode"] = ""
            d["strategy_events"] = ""
        else:
            d = {k: row[i] if i < len(row) else ""
                 for i, k in enumerate(AUDIT_FIELDS)}
        out.append(d)
    return out


def _tail_lines(path: Path, n: int) -> list[str]:
    p = Path(path)
    if not p.exists():
        return []
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-n:]


def latest_heartbeat() -> str | None:
    for line in reversed(_tail_lines(EVENTS_LOG, 400)):
        if " HEARTBEAT " in line:
            return line.split(" ", 1)[0]
    return None


def latest_liveness() -> dict | None:
    """Most recent LIVENESS (pre-bar check-in) or HEARTBEAT line in events.log."""
    for line in reversed(_tail_lines(EVENTS_LOG, 400)):
        if " LIVENESS " in line:
            kind, connected = "liveness", None
            m = re.search(r"connected=(True|False)", line)
            if m:
                connected = m.group(1) == "True"
        elif " HEARTBEAT " in line:
            kind, connected = "heartbeat", None
        else:
            continue
        return {"timestamp": line.split(" ", 1)[0], "kind": kind, "connected": connected}
    return None


def _read_bot_meta() -> dict | None:
    try:
        data = json.loads(Path(BOT_META).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def detect_mode(running: bool) -> str:
    if not running:
        return "stopped"
    pid = read_lock_pid()
    meta = _read_bot_meta()
    if meta and pid is not None and meta.get("pid") == pid:
        mode = meta.get("mode")
        if mode in ("live", "dry-run"):
            return mode
    for line in reversed(_tail_lines(EVENTS_LOG, 400)):
        m = re.search(r"mode=(live|dry-run)", line)
        if m:
            return m.group(1)
    for log in (DAEMON_LIVE, DAEMON_DRY):
        for line in reversed(_tail_lines(log, 200)):
            m = re.search(r"mode=(live|dry-run)", line)
            if m:
                return m.group(1)
    return "dry-run"


def _position_view(p: dict | None) -> dict:
    p = p or {}
    side = int(p.get("side") or 0)
    qty = int(p.get("qty") or 0)
    label = "LONG" if side > 0 else "SHORT" if side < 0 else "FLAT"
    entry = p.get("entry_price")
    return {
        "side": label, "side_int": side, "qty": qty,
        "entry_price": entry, "avg_cost": entry,
        "sl_price": p.get("sl_price"), "tp_price": p.get("tp_price"),
        "opened_at": p.get("opened_at"), "unrealized_pnl": None,
        "target_net": side * qty if side else 0,
    }


def _load_state(path: Path) -> dict:
    try:
        import json
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def _load_snapshot(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _build_entry_gates(*, strategy: str, now_et: datetime, kill_switch: bool,
                       snap_quote: dict, cash_usd: float | None,
                       current_ibkr_qty: float | None, target_net: int,
                       max_spread: float, use_dry: bool = False) -> list[dict]:
    is_weekend = now_et.weekday() >= 5
    if strategy == "S0":
        window_ok = (not is_weekend) and is_s0_entry_window(now_et)
        window_detail = "Weekend" if is_weekend else "03:00–17:00 ET"
    else:
        window_ok = not is_weekend
        window_detail = "24/5" if window_ok else "Weekend"

    fri_close = is_friday_close(now_et)
    fri_block = is_friday_no_entry(now_et)
    if fri_close:
        fri_detail = "Flatten active (≥15:00 ET)"
    elif fri_block:
        fri_detail = "No new entries (≥13:00 ET)"
    else:
        fri_detail = "OK (<13:00 ET Fri)"

    bid = _f(snap_quote.get("bid"))
    ask = _f(snap_quote.get("ask"))
    spread = _f(snap_quote.get("spread"))
    if spread is None and bid is not None and ask is not None:
        spread = ask - bid
    is_delayed = bool(snap_quote.get("is_delayed", False)) if snap_quote else None
    source_tier = snap_quote.get("source_tier")
    if not snap_quote or (bid is None and ask is None and is_delayed is None):
        quote_ok, quote_detail = None, "No snapshot quote"
    elif bid is None or ask is None:
        quote_ok, quote_detail = False, "Missing bid/ask"
    elif is_delayed:
        quote_ok, quote_detail = False, "Delayed quote"
    elif source_tier == "tier3_bid_ask":
        quote_ok, quote_detail = False, "Historical BID_ASK bar"
    else:
        quote_ok, quote_detail = True, "Real-time"

    if spread is None:
        spread_ok, spread_detail = None, f"— / ${max_spread:.2f}"
    else:
        spread_ok = spread <= max_spread
        spread_detail = f"${spread:.2f} / ${max_spread:.2f}"

    if cash_usd is None:
        cash_ok, cash_detail = None, f"— / ${config.CASH_BUFFER_USD:,.0f}"
    else:
        cash_ok = cash_usd >= config.CASH_BUFFER_USD
        cash_detail = f"${cash_usd:,.0f} / ${config.CASH_BUFFER_USD:,.0f}"

    if current_ibkr_qty is None:
        sync_ok, sync_detail = None, f"— / {target_net}"
    else:
        matched = float(current_ibkr_qty) == float(target_net)
        if use_dry and not matched:
            sync_ok, sync_detail = None, f"{current_ibkr_qty:g} / {target_net} (dry-run)"
        else:
            sync_ok = matched
            sync_detail = f"{current_ibkr_qty:g} / {target_net}"

    return [
        {"id": "window", "label": "Window", "ok": bool(window_ok), "detail": window_detail},
        {"id": "friday", "label": "Friday", "ok": not fri_block, "detail": fri_detail},
        {"id": "kill_switch", "label": "Kill switch", "ok": not kill_switch,
         "detail": "Active" if kill_switch else "Off"},
        {"id": "realtime_quote", "label": "Quote", "ok": quote_ok, "detail": quote_detail},
        {"id": "spread", "label": "Spread", "ok": spread_ok, "detail": spread_detail},
        {"id": "cash_buffer", "label": "Cash", "ok": cash_ok, "detail": cash_detail},
        {"id": "ibkr_sync", "label": "IBKR sync", "ok": sync_ok, "detail": sync_detail},
    ]


def build_strategy_diagnostics(*, use_dry: bool, latest_audit: dict | None,
                               positions: dict, target_net: int,
                               last_processed_bar_time: str | None,
                               kill_switch: bool,
                               now_et: datetime | None = None) -> dict:
    """Combine persisted closed-bar indicator snapshot with live entry gates."""
    now_et = now_et.astimezone(config.ET) if now_et else datetime.now(config.ET)
    snap_path = SNAPSHOT_DRY if use_dry else SNAPSHOT_LIVE
    snap = _load_snapshot(snap_path)
    audit = latest_audit or {}

    if snap and isinstance(snap.get("quote"), dict):
        snap_quote = dict(snap["quote"])
    else:
        snap_quote = {}
    if not snap_quote and audit:
        delayed_raw = audit.get("is_delayed")
        is_delayed = (
            str(delayed_raw).strip().lower() in ("true", "1", "yes")
            if delayed_raw not in (None, "") else False
        )
        snap_quote = {
            "bid": _f(audit.get("bid")),
            "ask": _f(audit.get("ask")),
            "spread": _f(audit.get("spread")),
            "is_delayed": is_delayed if (audit.get("bid") or audit.get("ask")) else None,
            "source_tier": None,
        }
    elif audit and snap_quote.get("bid") is None and audit.get("bid"):
        delayed_raw = audit.get("is_delayed")
        is_delayed = (
            str(delayed_raw).strip().lower() in ("true", "1", "yes")
            if delayed_raw not in (None, "") else False
        )
        snap_quote["bid"] = _f(audit.get("bid"))
        snap_quote["ask"] = _f(audit.get("ask"))
        snap_quote["spread"] = _f(audit.get("spread"))
        snap_quote["is_delayed"] = is_delayed
        snap_quote["source_tier"] = None

    cash_usd = _f(snap.get("cash_usd")) if snap else None
    current_ibkr_qty = _f(snap.get("current_ibkr_qty")) if snap else None
    if current_ibkr_qty is None and audit.get("current_ibkr_qty") not in (None, ""):
        current_ibkr_qty = _f(audit.get("current_ibkr_qty"))
    max_spread = _f(snap.get("max_spread")) if snap else None
    if max_spread is None:
        max_spread = config.MAX_SPREAD_USD

    bar_time_et = snap.get("bar_time_et") if snap else None
    stale = False
    if last_processed_bar_time and bar_time_et:
        stale = _sort_key(last_processed_bar_time) > _sort_key(bar_time_et)

    raw_strats = (snap.get("strategies") or {}) if snap else {}
    strategies = {}
    for name in ("S0", "S1"):
        pos = positions.get(name) or {}
        gates = _build_entry_gates(
            strategy=name, now_et=now_et, kill_switch=kill_switch,
            snap_quote=snap_quote, cash_usd=cash_usd,
            current_ibkr_qty=current_ibkr_qty, target_net=target_net,
            max_spread=max_spread, use_dry=use_dry,
        )
        blocking = [g["label"] for g in gates if g["ok"] is False]
        unknown = [g["label"] for g in gates if g["ok"] is None]
        base = raw_strats.get(name)
        card = dict(base) if isinstance(base, dict) else {"strategy": name}
        card.update({
            "position_side": pos.get("side", "FLAT"),
            "position_qty": int(pos.get("qty") or 0),
            "gates": gates,
            "all_gates_ok": (not blocking and not unknown),
            "blocking_gates": blocking,
            "unknown_gates": unknown,
        })
        strategies[name] = card

    available = bool(snap and isinstance(raw_strats.get("S0"), dict)
                     and isinstance(raw_strats.get("S1"), dict))
    return {
        "available": available,
        "snapshot_file": snap_path.name,
        "bar_time_et": bar_time_et,
        "captured_at_et": snap.get("captured_at_et") if snap else None,
        "source": snap.get("source") if snap else None,
        "bars_count": snap.get("bars_count") if snap else None,
        "stale": stale,
        "evaluated_at_et": now_et.isoformat(),
        "strategies": strategies,
    }


def build_status() -> dict:
    running, pid = bot_running()
    mode = detect_mode(running)
    use_dry = mode == "dry-run"
    active_path = STATE_DRY if use_dry else STATE_LIVE
    raw = _load_state(active_path)
    audit_rows = _read_audit_rows(AUDIT_CSV)
    latest = audit_rows[-1] if audit_rows else None
    latest_audit = None
    if latest is not None:
        latest_audit = {k: latest.get(k) for k in (
            "timestamp_et", "mode", "bar_time_et", "close", "bid", "ask", "spread",
            "is_delayed", "s0_signal", "s1_signal", "target_net", "current_ibkr_qty",
            "hypothetical_order", "notes")}
    s0 = _position_view(raw.get("s0"))
    s1 = _position_view(raw.get("s1"))
    # Show the real fill average cost in Open positions only when it maps to
    # the sole open strategy and all live commissions are known.
    live = None
    if not use_dry:
        try:
            live = compute_live_metrics(_read_csv_rows(FILLS_CSV), audit_rows,
                                        with_curve=False)
        except Exception:
            live = None
    mark = _f(latest.get("close")) if latest else None
    for v in (s0, s1):
        if not v["qty"] or v["entry_price"] is None or mark is None:
            continue
        v["unrealized_pnl"] = round(v["target_net"] * (mark - v["entry_price"]), 2)
    if (live and live["open_qty"] and live["avg_cost"] is not None
            and live["commission_complete"]):
        open_views = [v for v in (s0, s1) if v["qty"]]
        if len(open_views) == 1 and open_views[0]["target_net"] == live["open_qty"]:
            open_views[0]["entry_price"] = live["avg_cost"]
            open_views[0]["avg_cost"] = live["avg_cost"]
            if mark is not None:
                open_views[0]["unrealized_pnl"] = round(
                    live["open_qty"] * (mark - live["avg_cost"]), 2)
            else:
                open_views[0]["unrealized_pnl"] = None
    kill_active = Path(KILL_SWITCH).exists()
    positions = {"S0": s0, "S1": s1}
    target_net = s0["target_net"] + s1["target_net"]
    last_bar = raw.get("last_processed_bar_time")
    return {
        "running": running, "pid": pid, "mode": mode,
        "kill_switch": kill_active,
        "heartbeat": latest_heartbeat(),
        "liveness": latest_liveness(),
        "state_source": active_path.name,
        "positions": positions,
        "target_net": target_net,
        "last_processed_bar_time": last_bar,
        "latest_audit": latest_audit,
        "diagnostics": build_strategy_diagnostics(
            use_dry=use_dry,
            latest_audit=latest_audit,
            positions=positions,
            target_net=target_net,
            last_processed_bar_time=last_bar,
            kill_switch=kill_active,
        ),
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


def parse_preflight_output(output: str) -> list[dict]:
    checks = []
    for line in output.splitlines():
        m = re.match(r"^(PASS|FAIL)\s+([^:]+):\s*(.*)$", line.strip())
        if m:
            checks.append({"name": m.group(2).strip(), "ok": m.group(1) == "PASS",
                           "detail": m.group(3).strip()})
    return checks


def _run_script(script: str, args: list[str], timeout: int) -> subprocess.CompletedProcess:
    cmd = [PYTHON, str(SCRIPTS_DIR / script), *args]
    return subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)


def run_preflight() -> dict:
    try:
        proc = _run_script("check_live_ready.py", ["--client-id", DASH_CLIENT_ID], timeout=90)
        out = (proc.stdout or "") + (proc.stderr or "")
        checks = parse_preflight_output(out)
        ready = bool(re.search(r"READY FOR --live:\s*YES", out))
        if not checks:
            last = next((ln for ln in reversed(out.splitlines()) if ln.strip()), "no output")
            checks = [{"name": "preflight", "ok": False, "detail": last.strip()}]
        if not ready and all(c["ok"] for c in checks):
            checks.append({"name": "preflight_verdict", "ok": False,
                           "detail": f"script exit code {proc.returncode}"})
        return {"ready": ready, "checks": checks,
                "failing": [c["name"] for c in checks if not c["ok"]],
                "output": "\n".join(out.splitlines()[-30:])}
    except subprocess.TimeoutExpired:
        return {"ready": False, "failing": ["preflight_timeout"],
                "checks": [{"name": "preflight_timeout", "ok": False,
                            "detail": "check_live_ready.py timed out"}], "output": ""}
    except Exception as exc:
        return {"ready": False, "failing": ["preflight_error"],
                "checks": [{"name": "preflight_error", "ok": False,
                            "detail": f"{type(exc).__name__}: {exc}"}], "output": ""}


def parse_flatten_output(output: str) -> dict:
    qty_m = re.search(r"GLD position on (U\d+):\s*(-?[\d.]+)\s+shares", output)
    plan_m = re.search(r"Flatten plan:\s*(BUY|SELL)\s+(\d+)\s+GLD", output)
    quote_m = re.search(r"Quote bid=(\S+) ask=(\S+) last=(\S+) spread=(\S+) is_delayed=(\S+)", output)
    already = "already flat" in output
    position = _f(qty_m.group(2)) if qty_m else None
    action = plan_m.group(1) if plan_m else None
    shares = int(plan_m.group(2)) if plan_m else 0
    plan = None
    if position is not None:
        plan = (f"{action} {shares} GLD" if shares else "No order needed (already flat)")
    return {
        "account": qty_m.group(1) if qty_m else config.ACCOUNT_ID,
        "position_qty": position, "action": action, "shares": shares,
        "already_flat": already, "plan": plan,
        "quote": ({"bid": _f(quote_m.group(1)), "ask": _f(quote_m.group(2)),
                   "last": _f(quote_m.group(3)), "spread": _f(quote_m.group(4)),
                   "is_delayed": quote_m.group(5) == "True"} if quote_m else None),
    }


def terminate_pid(pid: int, wait: float = 5.0) -> bool:
    if not pid_alive(pid):
        return True
    try:
        if os.name == "nt":
            try:
                os.kill(pid, signal.CTRL_BREAK_EVENT)
            except OSError:
                pass
            deadline = time.time() + wait
            while time.time() < deadline and pid_alive(pid):
                time.sleep(0.2)
            if pid_alive(pid):
                os.kill(pid, signal.SIGTERM)
                term_deadline = time.time() + 2.0
                while time.time() < term_deadline and pid_alive(pid):
                    time.sleep(0.1)
            if pid_alive(pid):
                # Windowless processes may ignore CTRL_BREAK/SIGTERM signals.
                try:
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                   capture_output=True, timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                term_deadline = time.time() + 2.0
                while time.time() < term_deadline and pid_alive(pid):
                    time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGTERM)
            deadline = time.time() + wait
            while time.time() < deadline and pid_alive(pid):
                time.sleep(0.2)
            if pid_alive(pid):
                os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    return not pid_alive(pid)


def _collapse_curve(curve: list[dict]) -> list[dict]:
    """Collapse consecutive equity-curve points that share the exact same timestamp t."""
    collapsed: list[dict] = []
    for pt in curve:
        if collapsed and collapsed[-1]["t"] == pt["t"]:
            collapsed[-1] = pt
        else:
            collapsed.append(pt)
    return collapsed


def _sort_key(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone(timezone.utc).isoformat()
    except ValueError:
        return ts


def compute_live_metrics(fill_rows: list[dict], audit_rows: list[dict],
                         with_curve: bool = True) -> dict:
    """Reconstruct live P&L from fills.csv with average-cost accounting.

    Only live modes count (mode starts with 'live'; dry-run/what-if excluded).
    Unrealized P&L marks the open position at the latest audit close.
    """
    executed = []
    commission_complete = True
    for r in fill_rows:
        if not str(r.get("mode", "")).startswith("live"):
            continue
        price = _f(r.get("fill_price"))
        delta = _f(r.get("delta"))
        if price is None or delta is None:
            continue
        raw_comm = _f(r.get("commission"))
        marker = r.get("commission_complete")
        if marker is None or str(marker).strip() == "":
            row_known = raw_comm is not None
        else:
            row_known = str(marker).strip().lower() in ("true", "1", "yes")
        if raw_comm is None or not row_known:
            commission_complete = False
        executed.append({
            "timestamp_et": r.get("timestamp_et", ""), "mode": r.get("mode"),
            "delta": delta, "fill_price": price,
            "signal_bar_close": _f(r.get("signal_bar_close")),
            "slippage_vs_close": _f(r.get("slippage_vs_close")),
            "commission": raw_comm or 0.0,
            "commission_complete": row_known,
            "status": normalize_fill_status(r.get("status", "")), "strategy_events": r.get("strategy_events", ""),
            "detail": r.get("detail", ""),
        })
    executed.sort(key=lambda r: _sort_key(r["timestamp_et"]))

    fills_with_spread = [r for r in executed if _f(r.get("slippage_vs_close")) is not None]
    slippages = [_f(r["slippage_vs_close"]) for r in fills_with_spread]
    audit_spreads = [_f(r.get("spread")) for r in audit_rows if _f(r.get("spread")) is not None]
    live_audit_spreads = [_f(r.get("spread")) for r in audit_rows
                          if str(r.get("mode", "")).startswith("live") and _f(r.get("spread")) is not None]
    spreads = live_audit_spreads or audit_spreads

    marks = []
    if with_curve:
        for r in audit_rows:
            close = _f(r.get("close"))
            if close is not None and r.get("timestamp_et"):
                marks.append((r["timestamp_et"], close))

    timeline = []
    for r in executed:
        timeline.append((_sort_key(r["timestamp_et"]), 0, "fill", r, r["timestamp_et"]))
    if with_curve:
        first_fill_ts = _sort_key(executed[0]["timestamp_et"]) if executed else None
        for ts, close in marks:
            if first_fill_ts is not None and _sort_key(ts) >= first_fill_ts:
                timeline.append((_sort_key(ts), 1, "mark", close, ts))
    timeline.sort(key=lambda x: (x[0], x[1]))

    qty = 0.0
    avg_cost = 0.0
    realized_net = 0.0
    commissions = 0.0
    closed_trades = 0
    last_price = marks[-1][1] if marks else None
    curve = []
    for _, _, kind, data, disp_ts in timeline:
        if kind == "fill":
            signed = float(data["delta"])
            price = float(data["fill_price"])
            comm = float(data["commission"])
            amt = abs(signed)
            if amt > 0:
                if qty == 0 or (qty > 0) == (signed > 0):
                    # Capitalize entry commission into per-share cost basis (IBKR style).
                    new_qty = qty + signed
                    basis = price + (comm / amt if signed > 0 else -comm / amt)
                    avg_cost = ((avg_cost * abs(qty)) + basis * amt) / abs(new_qty) if new_qty else 0.0
                    qty = new_qty
                else:
                    closing = min(amt, abs(qty))
                    direction = 1 if qty > 0 else -1
                    realized_net += (price - avg_cost) * closing * direction
                    closing_comm = comm * (closing / amt)
                    realized_net -= closing_comm
                    closed_trades += 1
                    remaining = amt - closing
                    qty += signed
                    if qty == 0:
                        avg_cost = 0.0
                    elif remaining > 0:
                        opening_comm = comm - closing_comm
                        avg_cost = price + (opening_comm / remaining if signed > 0 else -opening_comm / remaining)
            commissions += comm
            last_price = price
        else:
            last_price = float(data)
        if with_curve:
            unreal = qty * (last_price - avg_cost) if qty else 0.0
            curve.append({
                "t": disp_ts,
                "equity": round(realized_net + unreal, 2),
                "realized": round(realized_net, 2),
                "unrealized": round(unreal, 2),
            })
    if with_curve:
        curve = _collapse_curve(curve)
        if len(curve) > 400:
            step = (len(curve) - 1) / 399
            curve = [curve[round(i * step)] for i in range(400)]

    unrealized = qty * (last_price - avg_cost) if (qty and last_price is not None) else 0.0
    return {
        "fill_count": len(executed),
        "closed_trades": closed_trades,
        "realized_pnl": round(realized_net, 2),
        "unrealized_pnl": round(unrealized, 2),
        "net_pnl": round(realized_net + unrealized, 2),
        "commissions": round(commissions, 2),
        "commission_complete": commission_complete,
        "avg_slippage": round(sum(slippages) / len(slippages), 4) if slippages else None,
        "avg_spread": round(sum(spreads) / len(spreads), 4) if spreads else None,
        "open_qty": qty,
        "avg_cost": round(avg_cost, 4) if qty else None,
        "last_price": last_price,
        "equity_curve": curve,
        "fills": executed,
    }


def _clean_summary(s: dict) -> dict:
    out = dict(s)
    pf = out.get("profit_factor")
    if isinstance(pf, float) and (math.isinf(pf) or math.isnan(pf)):
        out["profit_factor"] = None
        out["profit_factor_inf"] = True
    else:
        out["profit_factor_inf"] = False
    out["win_rate"] = round(float(out.get("win_rate", 0.0)), 4)
    out["net_pnl"] = round(float(out.get("net_pnl", 0.0)), 2)
    out["max_dd"] = round(float(out.get("max_dd", 0.0)), 2)
    return out


def _pack_trades(trades: list[dict], max_points: int = 400) -> dict:
    trades = sorted(trades, key=lambda t: t["exit_time"])
    curve = []
    cum = 0.0
    rows = []
    for t in trades:
        cum += float(t["net_pnl"])
        exit_iso = t["exit_time"].isoformat() if hasattr(t["exit_time"], "isoformat") else str(t["exit_time"])
        entry_iso = t["entry_time"].isoformat() if hasattr(t["entry_time"], "isoformat") else str(t["entry_time"])
        curve.append({"t": exit_iso, "equity": round(cum, 2)})
        rows.append({
            "strategy": t["strategy"], "side": t["side"], "qty": t["qty"],
            "entry_time": entry_iso, "entry_price": round(float(t["entry_price"]), 4),
            "exit_time": exit_iso, "exit_price": round(float(t["exit_price"]), 4),
            "exit_reason": t["exit_reason"], "bars_held": t["bars_held"],
            "gross_pnl": round(float(t["gross_pnl"]), 2),
            "commission": round(float(t["commission"]), 2),
            "net_pnl": round(float(t["net_pnl"]), 2),
        })
    curve = _collapse_curve(curve)
    if len(curve) > max_points:
        step = (len(curve) - 1) / (max_points - 1)
        curve = [curve[round(i * step)] for i in range(max_points)]
    return {"summary": _clean_summary(summarize(trades)), "equity_curve": curve,
            "trades": rows}


_REPLAY_CACHE: dict = {}


def replay_baseline(df=None) -> dict:
    df = benchmarks.load_gld_bars(GLD_CACHE) if df is None else df
    if df is None or df.empty:
        return {"available": False, "error": "no GLD cache (data/gld_h1_cache.csv)"}
    key = (len(df), str(df["date"].iloc[0]), str(df["date"].iloc[-1]))
    if key in _REPLAY_CACHE:
        return _REPLAY_CACHE[key]
    out = {"available": True, "bars": len(df), "strategies": {}}
    all_trades = []
    for name, sl_mult, tp_mult in (("S0", config.S0_SL_MULT, config.S0_TP_MULT),
                                   ("S1", config.S1_SL_MULT, config.S1_TP_MULT)):
        signals, atr = signal_series(df, name)
        trades = simulate(df, name, signals, atr, sl_mult, tp_mult)
        out["strategies"][name] = _pack_trades(trades)
        all_trades += trades
    out["strategies"]["Combined"] = _pack_trades(all_trades)
    _REPLAY_CACHE[key] = out
    return out


def attach_live_window(sim: dict, live: dict) -> None:
    curve = live.get("equity_curve") or []
    if not curve or not sim.get("available"):
        sim["live_window"] = None
        return
    start_key = _sort_key(curve[0]["t"])
    strategies = {}
    for name, packed in sim.get("strategies", {}).items():
        cum = 0.0
        points = []
        for t in packed.get("trades", []):
            if _sort_key(t["exit_time"]) >= start_key:
                cum += t["net_pnl"]
                points.append({"t": t["exit_time"], "equity": round(cum, 2)})
        strategies[name] = _collapse_curve(points)
    sim["live_window"] = {"start": curve[0]["t"], "strategies": strategies}


def _active_daemon_log(running: bool, mode: str) -> Path | None:
    if running and mode == "live":
        return DAEMON_LIVE if DAEMON_LIVE.exists() else None
    if running and mode == "dry-run":
        return DAEMON_DRY if DAEMON_DRY.exists() else None
    existing = [p for p in (DAEMON_LIVE, DAEMON_DRY) if p.exists()]
    if not existing:
        return None
    return max(existing, key=lambda p: p.stat().st_mtime)


# --------------------------------------------------------------------------
# API models and routes
# --------------------------------------------------------------------------

class StartBody(BaseModel):
    mode: str = "dry-run"


class KillSwitchBody(BaseModel):
    enabled: bool


class FlattenBody(BaseModel):
    confirm: str = ""


@app.get("/api/status")
def api_status() -> dict:
    return build_status()


@app.post("/api/strategy-diagnostics/refresh")
def api_refresh_strategy_diagnostics() -> dict:
    running, _ = bot_running()
    target_mode = "dry-run" if detect_mode(running) == "dry-run" else "live"
    try:
        proc = _run_script(
            "refresh_strategy_snapshot.py",
            ["--client-id", DASH_CLIENT_ID, "--mode", target_mode],
            timeout=90,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        tail = "\n".join(out.splitlines()[-15:])
        if proc.returncode != 0:
            return {"ok": False, "error": "snapshot refresh failed", "output": tail}
        return {"ok": True, "diagnostics": build_status()["diagnostics"], "output": tail}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "snapshot refresh timed out", "output": ""}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "output": ""}


@app.post("/api/preflight")
def api_preflight() -> dict:
    return run_preflight()


@app.post("/api/bot/start")
def api_bot_start(body: StartBody) -> dict:
    mode = body.mode
    if mode not in ("live", "dry-run"):
        raise HTTPException(status_code=400, detail="mode must be 'live' or 'dry-run'")
    running, pid = bot_running()
    if running:
        raise HTTPException(status_code=409, detail={
            "message": f"Bot is already running (PID {pid})", "pid": pid})
    preflight = None
    if mode == "live":
        preflight = run_preflight()
        if not preflight["ready"]:
            raise HTTPException(status_code=409, detail={
                "message": "Preflight not ready. Live start refused.",
                "ready": False, "failing": preflight["failing"],
                "checks": preflight["checks"]})
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if LOCK_FILE.exists():
            LOCK_FILE.unlink()
    except OSError:
        pass
    log_path = DAEMON_LIVE if mode == "live" else DAEMON_DRY
    args = [PYTHON, "-m", "src.bot", "--live" if mode == "live" else "--dry-run",
            "--delay-offset-sec", "10", "--risk-usd", "50", "--max-shares-per-strat", "5"]
    kwargs = dict(cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL,
                  stdout=subprocess.STDOUT, stderr=subprocess.STDOUT, close_fds=True)
    if os.name == "nt":
        # Headless: DETACHED_PROCESS + CREATE_NO_WINDOW is invalid and spawns
        # a blank Windows Terminal window on Windows 11. Hide explicitly.
        kwargs["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP
                                   | subprocess.CREATE_NO_WINDOW)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = startupinfo
    else:
        kwargs["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as log_f:
        kwargs["stdout"] = log_f
        proc = subprocess.Popen(args, **kwargs)
    LOCK_FILE.write_text(str(proc.pid))
    BOT_META.write_text(json.dumps({
        "pid": proc.pid,
        "mode": mode,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }))
    return {"started": True, "pid": proc.pid, "mode": mode,
            "log": log_path.name, "preflight": preflight}


@app.post("/api/bot/stop")
def api_bot_stop() -> dict:
    running, pid = bot_running()
    if not running:
        for p in (LOCK_FILE, BOT_META):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        return {"stopped": False, "pid": pid, "message": "Bot is not running"}
    ok = terminate_pid(pid)
    if ok:
        for p in (LOCK_FILE, BOT_META):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
    return {"stopped": ok, "pid": pid,
            "message": "Bot stopped" if ok else "Stop signal sent; process still alive"}


@app.post("/api/bot/kill-switch")
def api_kill_switch(body: KillSwitchBody) -> dict:
    if body.enabled:
        KILL_SWITCH.write_text(f"enabled {datetime.now(timezone.utc).isoformat()}\n")
    elif KILL_SWITCH.exists():
        KILL_SWITCH.unlink()
    return {"kill_switch": KILL_SWITCH.exists()}


@app.get("/api/bot/flatten-preview")
def api_flatten_preview() -> dict:
    try:
        proc = _run_script("flatten_gld.py", ["--client-id", DASH_CLIENT_ID], timeout=90)
        out = (proc.stdout or "") + (proc.stderr or "")
        parsed = parse_flatten_output(out)
        tail = "\n".join(out.splitlines()[-25:])
        if proc.returncode != 0:
            return {"ok": False, "error": "flatten_gld.py preview failed", **parsed, "output": tail}
        return {"ok": True, **parsed, "output": tail}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "flatten preview timed out", "output": ""}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "output": ""}


@app.post("/api/bot/flatten")
def api_bot_flatten(body: FlattenBody) -> dict:
    if body.confirm != "FLATTEN_GLD":
        raise HTTPException(status_code=400, detail="confirm must be exactly FLATTEN_GLD")
    if not KILL_SWITCH.exists():
        KILL_SWITCH.write_text(f"enabled by flatten {datetime.now(timezone.utc).isoformat()}\n")
    try:
        proc = _run_script("flatten_gld.py", ["--confirm-live", "--client-id", DASH_CLIENT_ID],
                           timeout=120)
        out = (proc.stdout or "") + (proc.stderr or "")
        tail = "\n".join(out.splitlines()[-40:])
        telemetry = None
        m = re.search(r"Live flatten telemetry:\s*(\{.*\})", out)
        if m:
            try:
                telemetry = ast.literal_eval(m.group(1))
            except (ValueError, SyntaxError):
                telemetry = None
        return {"ok": proc.returncode == 0,
                "kill_switch": KILL_SWITCH.exists(),
                "status": telemetry.get("status") if isinstance(telemetry, dict) else None,
                "telemetry": telemetry, "output": tail}
    except subprocess.TimeoutExpired:
        return {"ok": False, "kill_switch": KILL_SWITCH.exists(),
                "error": "flatten timed out", "output": ""}


@app.get("/api/analytics")
def api_analytics() -> dict:
    fills = _read_csv_rows(FILLS_CSV)
    audit = _read_audit_rows(AUDIT_CSV)
    live = compute_live_metrics(fills, audit)
    try:
        df = benchmarks.load_gld_bars(GLD_CACHE)
    except Exception:
        df = None
    try:
        sim = replay_baseline(df)
    except Exception as exc:
        sim = {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        bench = benchmarks.combined_benchmarks(df)
    except Exception as exc:
        bench = {"gld": {"symbol": "GLD", "available": False, "error": str(exc)},
                 "spy": {"symbol": "SPY", "available": False, "error": str(exc)}}
    attach_live_window(sim, live)
    return {"live": live, "simulation": sim, "benchmarks": bench,
            "generated_at": datetime.now(timezone.utc).isoformat()}


@app.get("/api/logs")
def api_logs() -> dict:
    running, _ = bot_running()
    mode = detect_mode(running)
    log_path = _active_daemon_log(running, mode)
    return {
        "audit": _read_audit_rows(AUDIT_CSV)[-50:],
        "fills": _read_csv_rows(FILLS_CSV),
        "daemon": {
            "file": log_path.name if log_path else None,
            "lines": _tail_lines(log_path, 80) if log_path else [],
        },
    }


# --------------------------------------------------------------------------
# Static frontend (built dashboard/dist)
# --------------------------------------------------------------------------

if (DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    if not DIST_DIR.exists():
        return JSONResponse(
            {"detail": "Dashboard not built. Run: npm run build in dashboard/"},
            status_code=503)
    index = DIST_DIR / "index.html"
    if full_path:
        candidate = (DIST_DIR / full_path).resolve()
        try:
            candidate.relative_to(DIST_DIR.resolve())
            if candidate.is_file():
                return FileResponse(candidate)
        except ValueError:
            pass
    if index.exists():
        return FileResponse(index)
    return JSONResponse({"detail": "dashboard/dist/index.html missing"}, status_code=503)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
