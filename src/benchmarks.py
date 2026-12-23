"""Market benchmarks for the dashboard: GLD and SPY buy & hold (% return).

GLD comes from the local H1 cache (data/gld_h1_cache.csv). SPY comes from the
Yahoo Finance v8 chart JSON, cached in data/spy_cache.json. An offline fetch
falls back to the cache, then to an explicit unavailable result.
"""

import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src import config

REPO_ROOT = Path(__file__).resolve().parent.parent
GLD_CACHE = REPO_ROOT / "data" / "gld_h1_cache.csv"
SPY_CACHE = REPO_ROOT / "data" / "spy_cache.json"
SPY_URLS = (
    "https://query1.finance.yahoo.com/v8/finance/chart/SPY"
    "?period1={p1}&period2={p2}&interval=1d&events=history",
    "https://query2.finance.yahoo.com/v8/finance/chart/SPY"
    "?period1={p1}&period2={p2}&interval=1d&events=history",
)


def load_gld_bars(path: Path | None = None) -> pd.DataFrame:
    p = Path(path or GLD_CACHE)
    if not p.exists():
        return pd.DataFrame()
    df = pd.read_csv(p, parse_dates=["date"])
    if df.empty:
        return df
    dates = pd.to_datetime(df["date"])
    if dates.dt.tz is None:
        dates = dates.dt.tz_localize("UTC")
    return df.assign(date=dates.dt.tz_convert(config.ET)).sort_values("date").reset_index(drop=True)


def _downsample(points: list, max_points: int = 250) -> list:
    if len(points) <= max_points:
        return points
    step = (len(points) - 1) / (max_points - 1)
    idx = sorted({round(i * step) for i in range(max_points)})
    return [points[i] for i in idx]


def buy_hold_pct(closes: list[float]) -> list[float]:
    base = float(closes[0])
    if base == 0:
        return [0.0 for _ in closes]
    return [(float(c) / base - 1.0) * 100.0 for c in closes]


def gld_benchmark(df: pd.DataFrame | None = None, max_points: int = 250) -> dict:
    df = load_gld_bars() if df is None else df
    if df is None or df.empty:
        return {"symbol": "GLD", "available": False, "error": "no GLD cache"}
    dates = pd.to_datetime(df["date"], utc=True).dt.tz_convert(config.ET)
    closes = [float(c) for c in df["close"].tolist()]
    pct = buy_hold_pct(closes)
    points = [[d.isoformat(), round(p, 4)] for d, p in zip(dates, pct)]
    return {
        "symbol": "GLD", "available": True, "source": "data/gld_h1_cache.csv",
        "start": dates.iloc[0].isoformat(), "end": dates.iloc[-1].isoformat(),
        "start_close": closes[0], "end_close": closes[-1],
        "pct_return": round(pct[-1], 4),
        "series": _downsample(points, max_points),
    }


def _read_spy_cache() -> dict | None:
    try:
        return json.loads(Path(SPY_CACHE).read_text())
    except (OSError, ValueError):
        return None


def _fetch_spy(start_ts: float, end_ts: float) -> dict | None:
    p1, p2 = int(start_ts) - 3 * 86400, int(end_ts) + 86400
    for template in SPY_URLS:
        url = template.format(p1=p1, p2=p2)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            result = data["chart"]["result"][0]
            stamps = result.get("timestamp") or []
            closes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
            rows = [(ts, c) for ts, c in zip(stamps, closes) if c is not None]
            rows = [(ts, c) for ts, c in rows if float(ts) >= start_ts - 86400]
            rows = [r for r in rows if float(r[0]) <= end_ts + 86400]
            if len(rows) < 2:
                continue
            pct = buy_hold_pct([r[1] for r in rows])
            points = [[datetime.fromtimestamp(ts, timezone.utc).isoformat(), round(p, 4)]
                      for (ts, _), p in zip(rows, pct)]
            return {
                "start_ts": rows[0][0], "end_ts": rows[-1][0],
                "start_close": float(rows[0][1]), "end_close": float(rows[-1][1]),
                "pct_return": round(pct[-1], 4),
                "series": points,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
        except Exception:
            continue
    return None


def spy_benchmark(start_ts: float, end_ts: float, max_points: int = 250, fetch: bool = True) -> dict:
    cache = _read_spy_cache()
    covered = bool(cache and cache.get("start_ts", 1e18) <= start_ts + 86400
                   and cache.get("end_ts", 0) >= end_ts - 86400)
    data = cache if covered else None
    from_cache = bool(covered)
    if data is None and fetch:
        data = _fetch_spy(start_ts, end_ts)
        if data is not None:
            try:
                Path(SPY_CACHE).parent.mkdir(parents=True, exist_ok=True)
                Path(SPY_CACHE).write_text(json.dumps(data))
            except OSError:
                pass
    if data is None and cache is not None:
        data, from_cache = cache, True
    if data is None:
        return {"symbol": "SPY", "available": False, "error": "Yahoo Finance unreachable and no cache"}
    series = data.get("series") or []
    return {
        "symbol": "SPY", "available": True,
        "source": "data/spy_cache.json",
        "stale": from_cache is False,
        "from_cache": from_cache,
        "start": series[0][0] if series else None,
        "end": series[-1][0] if series else None,
        "start_close": data.get("start_close"), "end_close": data.get("end_close"),
        "pct_return": data.get("pct_return"),
        "series": _downsample(series, max_points),
    }


def combined_benchmarks(df: pd.DataFrame | None = None, fetch: bool = True) -> dict:
    df = load_gld_bars() if df is None else df
    gld = gld_benchmark(df)
    spy = {"symbol": "SPY", "available": False, "error": "no GLD window"}
    if gld.get("available"):
        start = pd.Timestamp(gld["start"]).timestamp()
        end = pd.Timestamp(gld["end"]).timestamp()
        spy = spy_benchmark(start, end, fetch=fetch)
    return {"gld": gld, "spy": spy}
