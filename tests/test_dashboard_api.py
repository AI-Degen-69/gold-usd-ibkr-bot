import json
import os
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src import benchmarks, dashboard_api as api


@pytest.fixture
def env(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    dist = tmp_path / "dist"
    dist.mkdir()
    paths = SimpleNamespace(
        tmp=tmp_path, logs=logs, data=data, dist=dist,
        lock=logs / "bot.lock", meta=logs / "bot.meta.json", audit=logs / "audit.csv", fills=logs / "fills.csv",
        events=logs / "events.log", daemon_dry=logs / "daemon.log",
        daemon_live=logs / "daemon_live.log", kill=tmp_path / "KILL_SWITCH",
        state_live=tmp_path / "state.json", state_dry=tmp_path / "state_dry.json",
        scripts=tmp_path / "scripts", gld=data / "gld_h1_cache.csv",
        spy=data / "spy_cache.json",
    )
    monkeypatch.setattr(api, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(api, "LOGS_DIR", logs)
    monkeypatch.setattr(api, "DATA_DIR", data)
    monkeypatch.setattr(api, "DIST_DIR", dist)
    monkeypatch.setattr(api, "STATE_LIVE", paths.state_live)
    monkeypatch.setattr(api, "STATE_DRY", paths.state_dry)
    monkeypatch.setattr(api, "KILL_SWITCH", paths.kill)
    monkeypatch.setattr(api, "LOCK_FILE", paths.lock)
    monkeypatch.setattr(api, "BOT_META", paths.meta)
    monkeypatch.setattr(api, "AUDIT_CSV", paths.audit)
    monkeypatch.setattr(api, "FILLS_CSV", paths.fills)
    monkeypatch.setattr(api, "EVENTS_LOG", paths.events)
    monkeypatch.setattr(api, "DAEMON_DRY", paths.daemon_dry)
    monkeypatch.setattr(api, "DAEMON_LIVE", paths.daemon_live)
    monkeypatch.setattr(api, "SNAPSHOT_LIVE", logs / "strategy_snapshot.json")
    monkeypatch.setattr(api, "SNAPSHOT_DRY", logs / "strategy_snapshot_dry.json")
    monkeypatch.setattr(api, "SCRIPTS_DIR", paths.scripts)
    monkeypatch.setattr(api, "GLD_CACHE", paths.gld)
    monkeypatch.setattr(benchmarks, "GLD_CACHE", paths.gld)
    monkeypatch.setattr(benchmarks, "SPY_CACHE", paths.spy)
    monkeypatch.setattr(api, "_REPLAY_CACHE", {})
    paths.client = TestClient(api.app)
    return paths


def _state(s0_side=0, s0_qty=0, s1_side=0, s1_qty=0):
    def pos(side, qty):
        return {"side": side, "qty": qty, "entry_price": 100.0 if side else None,
                "sl_price": 95.0 if side else None, "tp_price": 110.0 if side else None,
                "opened_at": None}
    return {"s0": pos(s0_side, s0_qty), "s1": pos(s1_side, s1_qty),
            "last_processed_bar_time": "2026-12-22T16:00:00-05:00"}


AUDIT_HEADER = ("timestamp_et,mode,bar_time_et,close,bid,ask,spread,is_delayed,"
                "s0_signal,s1_signal,s0_side,s0_qty,s1_side,s1_qty,target_net,"
                "current_ibkr_qty,delta,hypothetical_order,strategy_events,notes\n")
FILLS_HEADER = ("timestamp_et,mode,strategy_events,signal_bar_close,bid,ask,spread,"
                "is_delayed,delta,limit_price,fill_price,slippage_vs_close,commission,"
                "status,ibkr_net_after,detail\n")


def test_status_stopped_positions_kill_switch_heartbeat(env):
    env.state_live.write_text(json.dumps(_state(s0_side=1, s0_qty=5, s1_side=-1, s1_qty=2)))
    env.audit.write_text(AUDIT_HEADER + "2026-12-22T17:15:16-05:00,dry-run,"
                         "2026-12-22T16:00:00-05:00,329.6,,,0.25,True,0,1,1,5,0,0,5,0,5,"
                         "NOOP,event,note\n")
    env.events.write_text("2026-12-22T16:19:50-05:00 RECONNECT pending\n"
                          "2026-12-22T17:15:26-05:00 HEARTBEAT cycle ok mode=live target_net=3 ibkr=0\n")
    env.kill.write_text("stop\n")
    env.lock.write_text("999999999")  # stale PID
    r = env.client.get("/api/status")
    assert r.status_code == 200
    d = r.json()
    assert d["running"] is False and d["mode"] == "stopped"
    assert d["kill_switch"] is True
    assert d["heartbeat"] == "2026-12-22T17:15:26-05:00"
    assert d["positions"]["S0"]["side"] == "LONG" and d["positions"]["S0"]["target_net"] == 5
    assert d["positions"]["S0"]["sl_price"] == 95.0
    assert d["positions"]["S1"]["side"] == "SHORT" and d["positions"]["S1"]["target_net"] == -2
    assert d["target_net"] == 3
    assert d["state_source"] == "state.json"
    assert d["latest_audit"]["bar_time_et"] == "2026-12-22T16:00:00-05:00"
    assert d["latest_audit"]["close"] == "329.6"


def test_status_uses_dry_state_when_running_dry(env):
    env.state_live.write_text(json.dumps(_state(s0_side=1, s0_qty=5)))
    env.state_dry.write_text(json.dumps(_state(s1_side=1, s1_qty=3)))
    env.lock.write_text(str(os.getpid()))
    env.events.write_text("2026-12-22T17:15:26-05:00 HEARTBEAT cycle ok mode=dry-run target_net=3 ibkr=0\n")
    d = env.client.get("/api/status").json()
    assert d["running"] is True and d["pid"] == os.getpid() and d["mode"] == "dry-run"
    assert d["state_source"] == "state_dry.json"
    assert d["positions"]["S0"]["side"] == "FLAT"
    assert d["positions"]["S1"]["target_net"] == 3


def test_start_refuses_when_running(env):
    env.lock.write_text(str(os.getpid()))
    r = env.client.post("/api/bot/start", json={"mode": "dry-run"})
    assert r.status_code == 409
    assert "already running" in r.json()["detail"]["message"]


def test_start_validates_mode(env):
    r = env.client.post("/api/bot/start", json={"mode": "what-if"})
    assert r.status_code == 400


def test_start_live_refused_when_preflight_fails(env, monkeypatch):
    monkeypatch.setattr(api, "run_preflight", lambda: {
        "ready": False, "failing": ["3_realtime_quote"],
        "checks": [{"name": "3_realtime_quote", "ok": False, "detail": "delayed"}],
        "output": ""})
    r = env.client.post("/api/bot/start", json={"mode": "live"})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["ready"] is False
    assert detail["failing"] == ["3_realtime_quote"]
    assert not env.lock.exists()


def _fake_popen(monkeypatch, calls):
    class FakePopen:
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))
            self.pid = 4321
    monkeypatch.setattr(api.subprocess, "Popen", FakePopen)


def test_latest_liveness_parses_liveness_and_heartbeat(env):
    assert api.latest_liveness() is None
    env.events.write_text(
        "2026-12-22T16:40:00-05:00 LIVENESS ok mode=dry-run connected=True next_cycle=2026-12-22T17:00:10-05:00\n"
        "2026-12-22T17:00:26-05:00 HEARTBEAT cycle ok mode=dry-run target_net=0 ibkr=0\n")
    assert api.latest_liveness() == {
        "timestamp": "2026-12-22T17:00:26-05:00", "kind": "heartbeat", "connected": None}
    env.events.write_text(
        "2026-12-22T17:00:26-05:00 HEARTBEAT cycle ok mode=dry-run target_net=0 ibkr=0\n"
        "2026-12-22T17:30:00-05:00 LIVENESS ok mode=live connected=False next_cycle=2026-12-22T18:00:10-05:00\n")
    assert api.latest_liveness() == {
        "timestamp": "2026-12-22T17:30:00-05:00", "kind": "liveness", "connected": False}
    d = env.client.get("/api/status").json()
    assert d["liveness"]["kind"] == "liveness" and d["liveness"]["connected"] is False
    assert d["heartbeat"] == "2026-12-22T17:00:26-05:00"  # intact for backwards compat


def test_start_windows_spawn_is_headless_without_detached(env, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows spawn flags only")
    calls = []
    _fake_popen(monkeypatch, calls)
    r = env.client.post("/api/bot/start", json={"mode": "dry-run"})
    assert r.status_code == 200
    flags = calls[0][1]["creationflags"]
    assert flags & api.subprocess.CREATE_NO_WINDOW
    assert flags & api.subprocess.CREATE_NEW_PROCESS_GROUP
    assert not flags & api.subprocess.DETACHED_PROCESS
    si = calls[0][1]["startupinfo"]
    assert si.dwFlags & api.subprocess.STARTF_USESHOWWINDOW
    assert si.wShowWindow == api.subprocess.SW_HIDE


def test_start_dry_run_spawns_and_writes_lock(env, monkeypatch):
    calls = []
    _fake_popen(monkeypatch, calls)
    r = env.client.post("/api/bot/start", json={"mode": "dry-run"})
    assert r.status_code == 200
    d = r.json()
    assert d["started"] is True and d["pid"] == 4321 and d["mode"] == "dry-run"
    args, kwargs = calls[0]
    assert args[1:] == ["-m", "src.bot", "--dry-run", "--delay-offset-sec", "10",
                        "--risk-usd", "50", "--max-shares-per-strat", "5"]
    assert kwargs["cwd"] == str(env.tmp)
    assert env.lock.read_text() == "4321"
    assert d["log"] == "daemon.log"


def test_start_live_runs_preflight_then_logs_to_daemon_live(env, monkeypatch):
    calls = []
    _fake_popen(monkeypatch, calls)
    seen = {}

    def fake_pre():
        seen["called"] = True
        return {"ready": True, "failing": [], "checks": [], "output": ""}
    monkeypatch.setattr(api, "run_preflight", fake_pre)
    r = env.client.post("/api/bot/start", json={"mode": "live"})
    assert r.status_code == 200
    assert seen.get("called") is True
    args = calls[0][0]
    assert "--live" in args and "--dry-run" not in args
    assert r.json()["log"] == "daemon_live.log"
    assert env.lock.read_text() == "4321"


def test_stop_removes_lock_and_handles_not_running(env, monkeypatch):
    r = env.client.post("/api/bot/stop")
    assert r.status_code == 200 and r.json()["stopped"] is False
    env.lock.write_text(str(os.getpid()))
    monkeypatch.setattr(api, "terminate_pid", lambda pid: True)
    r = env.client.post("/api/bot/stop")
    assert r.status_code == 200 and r.json()["stopped"] is True
    assert not env.lock.exists()
    # Stale lock with dead PID is cleaned and reports not running.
    env.lock.write_text("999999999")
    r = env.client.post("/api/bot/stop")
    assert r.json()["stopped"] is False and not env.lock.exists()


def test_kill_switch_toggle(env):
    assert env.client.get("/api/status").json()["kill_switch"] is False
    r = env.client.post("/api/bot/kill-switch", json={"enabled": True})
    assert r.json() == {"kill_switch": True} and env.kill.exists()
    r = env.client.post("/api/bot/kill-switch", json={"enabled": False})
    assert r.json() == {"kill_switch": False} and not env.kill.exists()


def test_preflight_endpoint_parses_gates_and_uses_client_51(env, monkeypatch):
    captured = {}

    def fake_run(script, args, timeout):
        captured["script"] = script
        captured["args"] = args
        out = ("Connected clientId=51 account=U3314869 managed=['U3314869']\n"
               "PASS 1_tws_connected_cash_buffer: TotalCashValue=44000.0\n"
               "PASS 2_write_access_no_error_321: ok\n"
               "FAIL 3_realtime_quote: bid=329.0 ask=329.2 spread=0.2 is_delayed=True\n"
               "PASS 4_historical_no_error_2188: no Error 2188\n"
               "PASS 5_position_reconciliation: IBKR GLD=0 target_net=0\n"
               "READY FOR --live: NO\nFailing items: 3_realtime_quote\n")
        return SimpleNamespace(returncode=1, stdout=out, stderr="")
    monkeypatch.setattr(api, "_run_script", fake_run)
    r = env.client.post("/api/preflight")
    assert r.status_code == 200
    d = r.json()
    assert captured["script"] == "check_live_ready.py"
    assert captured["args"] == ["--client-id", "51"]
    assert d["ready"] is False
    assert d["failing"] == ["3_realtime_quote"]
    assert len(d["checks"]) == 5


def test_preflight_timeout_is_structured_failure(env, monkeypatch):
    def boom(*a, **k):
        raise api.subprocess.TimeoutExpired(cmd="x", timeout=90)
    monkeypatch.setattr(api, "_run_script", boom)
    d = env.client.post("/api/preflight").json()
    assert d["ready"] is False and d["failing"] == ["preflight_timeout"]


def test_flatten_preview_parses_plan(env, monkeypatch):
    captured = {}

    def fake_run(script, args, timeout):
        captured["script"] = script
        captured["args"] = args
        out = ("GLD position on U3314869: -3 shares\n"
               "Quote bid=329.0 ask=329.2 last=329.1 spread=0.2 is_delayed=True\n"
               "Flatten plan: BUY 3 GLD (delta 3) marketable LMT ref=329.2 outsideRth=True\n"
               "DRY-RUN: no order submitted.\n")
        return SimpleNamespace(returncode=0, stdout=out, stderr="")
    monkeypatch.setattr(api, "_run_script", fake_run)
    d = env.client.get("/api/bot/flatten-preview").json()
    assert captured["script"] == "flatten_gld.py"
    assert captured["args"] == ["--client-id", "51"]
    assert d["ok"] is True
    assert d["position_qty"] == -3.0 and d["action"] == "BUY" and d["shares"] == 3
    assert d["account"] == "U3314869"
    assert d["quote"]["is_delayed"] is True


def test_flatten_preview_already_flat(env, monkeypatch):
    out = ("GLD position on U3314869: 0 shares\n"
           "FLATTEN: already flat, nothing to do (dry-run plan: no order)\n")
    monkeypatch.setattr(api, "_run_script", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=out, stderr=""))
    d = env.client.get("/api/bot/flatten-preview").json()
    assert d["ok"] is True and d["already_flat"] is True and d["shares"] == 0
    assert d["plan"] == "No order needed (already flat)"


def test_flatten_requires_exact_confirm_and_never_calls_script(env, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("script must not run without exact confirmation")
    monkeypatch.setattr(api, "_run_script", forbidden)
    for body in ({"confirm": ""}, {"confirm": "flatten_gld"}, {"confirm": "yes"}):
        r = env.client.post("/api/bot/flatten", json=body)
        assert r.status_code == 400


def test_flatten_live_invokes_guarded_script_with_client_51(env, monkeypatch):
    captured = {}

    def fake_run(script, args, timeout):
        captured["script"] = script
        captured["args"] = args
        out = ("GLD position on U3314869: 2 shares\n"
               "Live flatten telemetry: {'mode': 'live', 'action': 'SELL', 'qty': 2, "
               "'status': 'Filled', 'avg_fill_price': 328.95, 'filled_qty': 2}\n"
               "state.json reset to flat; fill logged to logs/fills.csv\n")
        return SimpleNamespace(returncode=0, stdout=out, stderr="")
    monkeypatch.setattr(api, "_run_script", fake_run)
    r = env.client.post("/api/bot/flatten", json={"confirm": "FLATTEN_GLD"})
    assert r.status_code == 200
    d = r.json()
    assert captured["script"] == "flatten_gld.py"
    assert captured["args"] == ["--confirm-live", "--client-id", "51"]
    assert d["ok"] is True and d["status"] == "Filled"
    assert d["telemetry"]["filled_qty"] == 2


def test_live_fill_overrides_open_position_entry_with_avg_cost(env):
    state = _state(s1_side=-1, s1_qty=5)
    state["s1"]["entry_price"] = 331.36
    state["s1"]["sl_price"] = 335.2254
    state["s1"]["tp_price"] = 320.1502
    env.state_live.write_text(json.dumps(state))
    env.fills.write_text(
        FILLS_HEADER +
        "2026-12-23T18:27:08-05:00,live,s1 virtual SHORT 5 @ 331.36,331.36,331.87,332.0,"
        "0.13,False,-5,331.82,331.97,-0.61,1.30,Filled,-5,SLD 5 GLD @ 331.97\n")
    env.audit.write_text(
        AUDIT_HEADER +
        "2026-12-23T19:00:11-05:00,live,2026-12-23T18:00:00-05:00,330.93,330.97,331.08,"
        "0.11,False,0,0,0,0,-1,5,-5,-5.0,0.0,NOOP,,note\n")
    status = env.client.get("/api/status").json()
    s1 = status["positions"]["S1"]
    assert s1["entry_price"] == pytest.approx(331.71)
    assert s1["avg_cost"] == pytest.approx(331.71)
    assert s1["unrealized_pnl"] == pytest.approx(3.90)
    assert s1["sl_price"] == pytest.approx(335.2254)
    assert s1["tp_price"] == pytest.approx(320.1502)
    assert status["positions"]["S0"]["entry_price"] is None
    live = env.client.get("/api/analytics").json()["live"]
    assert live["fill_count"] == 1
    assert live["closed_trades"] == 0
    assert live["commissions"] == pytest.approx(1.30)
    assert live["open_qty"] == pytest.approx(-5)
    assert live["avg_cost"] == pytest.approx(331.71)
    assert live["realized_pnl"] == pytest.approx(0.0)
    assert live["unrealized_pnl"] == pytest.approx(3.90)
    assert live["net_pnl"] == pytest.approx(live["unrealized_pnl"])
    assert live["avg_slippage"] == pytest.approx(-0.61)


def test_live_metrics_zero_fills_graceful():
    audit = [{"timestamp_et": "2026-12-22T17:00:00-05:00", "mode": "dry-run",
              "close": "329.6", "spread": "0.25"}]
    m = api.compute_live_metrics([], audit)
    assert m["fill_count"] == 0 and m["closed_trades"] == 0
    assert m["net_pnl"] == 0.0 and m["realized_pnl"] == 0.0 and m["unrealized_pnl"] == 0.0
    assert m["equity_curve"] == [] and m["open_qty"] == 0
    assert m["avg_slippage"] is None
    assert m["avg_spread"] == 0.25


def test_live_metrics_realized_unrealized_and_filters_modes():
    fills = [
        {"timestamp_et": "2026-12-22T10:00:00-05:00", "mode": "dry-run", "delta": "5",
         "fill_price": "100", "commission": "1.30", "slippage_vs_close": "0.5", "status": "Filled"},
        {"timestamp_et": "2026-12-22T11:00:00-05:00", "mode": "live", "delta": "5",
         "fill_price": "100", "commission": "1.30", "slippage_vs_close": "0.10", "status": "Filled"},
        {"timestamp_et": "2026-12-22T12:00:00-05:00", "mode": "live", "delta": "-3",
         "fill_price": "110", "commission": "1.30", "slippage_vs_close": "0.20", "status": "Filled"},
        {"timestamp_et": "2026-12-22T12:30:00-05:00", "mode": "live", "delta": "2",
         "fill_price": "", "commission": "", "status": "GUARD_REJECTED"},
    ]
    audit = [
        {"timestamp_et": "2026-12-22T10:00:00-05:00", "mode": "dry-run", "close": "100", "spread": "0.5"},
        {"timestamp_et": "2026-12-22T13:00:00-05:00", "mode": "live", "close": "105", "spread": "0.2"},
    ]
    m = api.compute_live_metrics(fills, audit)
    assert m["fill_count"] == 2 and m["closed_trades"] == 1
    assert m["commissions"] == pytest.approx(2.6)
    assert m["realized_pnl"] == pytest.approx(27.92)
    assert m["unrealized_pnl"] == pytest.approx(9.48)
    assert m["net_pnl"] == pytest.approx(37.4)
    assert m["open_qty"] == 2 and m["avg_cost"] == pytest.approx(100.26)
    assert m["avg_slippage"] == pytest.approx(0.15)
    assert m["avg_spread"] == pytest.approx(0.2)  # live audit rows preferred
    assert m["equity_curve"][-1]["equity"] == pytest.approx(37.4)
    assert len(m["fills"]) == 2


def test_analytics_zero_fills_and_missing_cache(env):
    r = env.client.get("/api/analytics")
    assert r.status_code == 200
    d = r.json()
    assert d["live"]["fill_count"] == 0
    assert d["simulation"]["available"] is False
    assert d["benchmarks"]["gld"]["available"] is False
    assert d["benchmarks"]["spy"]["available"] is False


def test_benchmarks_gld_and_spy_from_cache(env):
    dates = pd.date_range("2026-12-01", periods=5, freq="h", tz="UTC")
    closes = [100.0, 102.0, 101.0, 105.0, 110.0]
    df = pd.DataFrame({"date": dates, "open": closes, "high": closes, "low": closes,
                       "close": closes, "volume": 1})
    df.to_csv(env.gld, index=False)
    start_ts = dates[0].timestamp()
    end_ts = dates[-1].timestamp()
    env.spy.write_text(json.dumps({
        "start_ts": start_ts, "end_ts": end_ts, "start_close": 500.0, "end_close": 525.0,
        "pct_return": 5.0,
        "series": [[dates[0].isoformat(), 0.0], [dates[-1].isoformat(), 5.0]],
    }))
    b = benchmarks.combined_benchmarks()
    assert b["gld"]["available"] is True
    assert b["gld"]["pct_return"] == pytest.approx(10.0)
    assert b["spy"]["available"] is True and b["spy"]["from_cache"] is True
    assert b["spy"]["pct_return"] == pytest.approx(5.0)


def test_spy_offline_fallback_and_fetch(env, monkeypatch):
    monkeypatch.setattr(benchmarks.urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    out = benchmarks.spy_benchmark(1000.0, 5000.0)
    assert out["available"] is False
    # With a stale cache, offline fetch falls back to the cache.
    env.spy.write_text(json.dumps({
        "start_ts": 1.0, "end_ts": 10.0, "start_close": 500.0, "end_close": 550.0,
        "pct_return": 10.0, "series": [["2026-12-01T00:00:00+00:00", 0.0],
                                        ["2026-12-02T00:00:00+00:00", 10.0]]}))
    out = benchmarks.spy_benchmark(1000.0, 5000.0)
    assert out["available"] is True and out["pct_return"] == pytest.approx(10.0)


def test_spy_fetch_parses_yahoo_and_writes_cache(env, monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            payload = {"chart": {"result": [{
                "timestamp": [1000, 2000, 3000],
                "indicators": {"quote": [{"close": [100.0, None, 120.0]}]}}]}}
            return json.dumps(payload).encode()
    monkeypatch.setattr(benchmarks.urllib.request, "urlopen", lambda *a, **k: Resp())
    out = benchmarks.spy_benchmark(900.0, 3100.0, fetch=True)
    assert out["available"] is True
    assert out["pct_return"] == pytest.approx(20.0)
    assert env.spy.exists()


def test_analytics_with_gld_cache_replay_and_benchmarks(env):
    n = 160
    dates = pd.date_range("2026-12-01", periods=n, freq="h", tz="UTC")
    closes = [100.0 + i * 0.05 for i in range(n)]
    df = pd.DataFrame({"date": dates, "open": closes, "high": [c + 0.5 for c in closes],
                       "low": [c - 0.5 for c in closes], "close": closes, "volume": 1})
    df.to_csv(env.gld, index=False)
    env.spy.write_text(json.dumps({
        "start_ts": dates[0].timestamp(), "end_ts": dates[-1].timestamp(),
        "start_close": 500.0, "end_close": 525.0, "pct_return": 5.0,
        "series": [[dates[0].isoformat(), 0.0], [dates[-1].isoformat(), 5.0]]}))
    d = env.client.get("/api/analytics").json()
    sim = d["simulation"]
    assert sim["available"] is True
    assert set(sim["strategies"]) == {"S0", "S1", "Combined"}
    assert sim["strategies"]["Combined"]["summary"]["trades"] >= 0
    # Summary must be JSON-safe (no inf).
    assert sim["strategies"]["S0"]["summary"]["profit_factor"] in (None,) or \
        isinstance(sim["strategies"]["S0"]["summary"]["profit_factor"], float)
    assert d["benchmarks"]["gld"]["available"] is True
    assert d["benchmarks"]["gld"]["pct_return"] > 0
    assert d["benchmarks"]["spy"]["pct_return"] == pytest.approx(5.0)


def test_attach_live_window_aligns_sim(env):
    live = {"equity_curve": [{"t": "2026-12-22T12:00:00-05:00", "equity": 5.0}]}
    sim = {"available": True, "strategies": {"Combined": {"trades": [
        {"exit_time": "2026-12-21T10:00:00-05:00", "net_pnl": 100.0},
        {"exit_time": "2026-12-22T13:00:00-05:00", "net_pnl": 7.0},
        {"exit_time": "2026-12-22T14:00:00-05:00", "net_pnl": -2.0},
    ]}}}
    api.attach_live_window(sim, live)
    assert sim["live_window"]["start"] == "2026-12-22T12:00:00-05:00"
    pts = sim["live_window"]["strategies"]["Combined"]
    assert [p["equity"] for p in pts] == [7.0, 5.0]


def test_logs_endpoint_limits(env):
    rows = "".join(f"2026-12-22T{i:02d}:00:00-05:00,dry-run,row{i}\n" for i in range(60))
    env.audit.write_text(AUDIT_HEADER + rows)
    env.fills.write_text(FILLS_HEADER + "f1\n" * 3)
    env.daemon_dry.write_text("\n".join(f"line {i}" for i in range(100)) + "\n")
    d = env.client.get("/api/logs").json()
    assert len(d["audit"]) == 50 and d["audit"][-1]["bar_time_et"] == "row59"
    assert len(d["fills"]) == 3
    assert d["daemon"]["file"] == "daemon.log"
    assert len(d["daemon"]["lines"]) == 80
    assert d["daemon"]["lines"][-1] == "line 99"


OLD_AUDIT_HEADER = ("timestamp_et,bar_time_et,close,bid,ask,spread,is_delayed,"
                    "s0_signal,s1_signal,s0_side,s0_qty,s1_side,s1_qty,target_net,"
                    "current_ibkr_qty,delta,hypothetical_order,notes\n")


def _csv(seq):
    return ",".join(str(x) for x in seq) + "\n"


def test_audit_legacy_rows_without_mode_align(env):
    legacy_row = _csv([
        "2026-12-22T12:53:14-05:00", "2026-12-22T11:00:00-05:00", "329.3",
        "", "", "", "True", "0", "0", "0", "0", "0", "0", "0", "0", "0",
        "NOOP", "delayed quote"])
    new_row = _csv([
        "2026-12-22T13:18:44-05:00", "dry-run", "2026-12-22T12:00:00-05:00", "328.54",
        "", "", "", "True", "0", "0", "0", "0", "0", "0", "0", "0", "0",
        "NOOP", "", "delayed quote"])
    env.audit.write_text(OLD_AUDIT_HEADER + legacy_row + new_row)
    d = env.client.get("/api/logs").json()
    assert len(d["audit"]) == 2
    first, second = d["audit"]
    assert first["mode"] == ""
    assert first["bar_time_et"] == "2026-12-22T11:00:00-05:00"
    assert first["close"] == "329.3"
    assert first["hypothetical_order"] == "NOOP"
    assert first["notes"] == "delayed quote"
    assert second["mode"] == "dry-run"
    assert second["bar_time_et"] == "2026-12-22T12:00:00-05:00"
    assert second["close"] == "328.54"
    # Status uses the last row and must not shift fields.
    s = env.client.get("/api/status").json()
    assert s["latest_audit"]["mode"] == "dry-run"
    assert s["latest_audit"]["bar_time_et"] == "2026-12-22T12:00:00-05:00"
    assert s["latest_audit"]["close"] == "328.54"
    assert s["latest_audit"]["hypothetical_order"] == "NOOP"


def test_audit_legacy_row_under_new_header(env):
    old_row = _csv([
        "2026-12-22T12:53:14-05:00", "2026-12-22T11:00:00-05:00", "329.3",
        "", "", "", "True", "0", "0", "0", "0", "0", "0", "0", "0", "0",
        "NOOP", "delayed quote"])
    new_row = _csv([
        "2026-12-22T17:15:16-05:00", "dry-run", "2026-12-22T16:00:00-05:00", "329.6",
        "", "", "", "True", "0", "0", "0", "0", "0", "0", "0", "0", "0",
        "NOOP", "", "delayed quote"])
    env.audit.write_text(AUDIT_HEADER + old_row + new_row)
    d = env.client.get("/api/logs").json()
    old, new = d["audit"]
    assert old["mode"] == ""
    assert old["bar_time_et"] == "2026-12-22T11:00:00-05:00"
    assert old["close"] == "329.3"
    assert old["hypothetical_order"] == "NOOP"
    assert new["bar_time_et"] == "2026-12-22T16:00:00-05:00"
    assert new["close"] == "329.6"


def test_pid_alive_checks():
    assert api.pid_alive(os.getpid()) is True
    assert api.pid_alive(999999999) is False
    assert api.pid_alive(0) is False


def test_spa_serving_and_api_404(env):
    (env.dist / "index.html").write_text("<html>app</html>")
    (env.dist / "favicon.svg").write_text("<svg/>")
    r = env.client.get("/")
    assert r.status_code == 200 and "app" in r.text
    r = env.client.get("/some/spa/route")
    assert r.status_code == 200 and "app" in r.text
    r = env.client.get("/favicon.svg")
    assert r.status_code == 200 and "<svg" in r.text
    r = env.client.get("/api/does-not-exist")
    assert r.status_code == 404
    outside = env.tmp / "secret.txt"
    outside.write_text("secret")
    r = env.client.get("/..%2Fsecret.txt")
    assert "secret" not in r.text


def test_loopback_and_client_id_constants():
    assert api.HOST == "127.0.0.1" and api.PORT == 8765
    assert api.DASH_CLIENT_ID == "51"
    assert api.DASH_CLIENT_ID not in ("50", "42")


def test_stop_keeps_lock_when_terminate_fails(env, monkeypatch):
    pid = os.getpid()
    env.lock.write_text(str(pid))
    env.meta.write_text(json.dumps({"pid": pid, "mode": "live", "started_at": "2026-12-23T00:00:00+00:00"}))
    monkeypatch.setattr(api, "terminate_pid", lambda p: False)
    r = env.client.post("/api/bot/stop")
    assert r.status_code == 200
    assert r.json()["stopped"] is False
    assert env.lock.exists()
    assert env.meta.exists()


def test_detect_mode_reads_bot_meta_over_stale_events_log(env, monkeypatch):
    env.events.write_text("2026-12-22T17:15:26-05:00 HEARTBEAT cycle ok mode=dry-run target_net=0 ibkr=0\n")
    calls = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            calls.append(args)
            self.pid = os.getpid()

    monkeypatch.setattr(api.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(api, "run_preflight", lambda: {"ready": True, "failing": [], "checks": [], "output": ""})
    r = env.client.post("/api/bot/start", json={"mode": "live"})
    assert r.status_code == 200
    assert env.meta.exists()
    meta = json.loads(env.meta.read_text())
    assert meta["pid"] == os.getpid() and meta["mode"] == "live"
    assert api.detect_mode(True) == "live"
    status = env.client.get("/api/status").json()
    assert status["mode"] == "live"
    assert status["state_source"] == "state.json"


def test_flatten_live_auto_enables_kill_switch(env, monkeypatch):
    assert not env.kill.exists()
    saw_kill_switch_before_script = {}

    def fake_run(script, args, timeout):
        saw_kill_switch_before_script["exists"] = env.kill.exists()
        out = ("GLD position on U3314869: 1 shares\n"
               "Live flatten telemetry: {'mode': 'live', 'action': 'SELL', 'qty': 1, "
               "'status': 'Filled', 'avg_fill_price': 329.0, 'filled_qty': 1}\n")
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    monkeypatch.setattr(api, "_run_script", fake_run)
    r = env.client.post("/api/bot/flatten", json={"confirm": "FLATTEN_GLD"})
    assert r.status_code == 200
    d = r.json()
    assert saw_kill_switch_before_script["exists"] is True
    assert env.kill.exists()
    assert d["kill_switch"] is True


def test_pack_trades_and_live_metrics_collapse_duplicate_timestamps():
    ts_same = "2026-12-18T15:00:00-05:00"
    ts_next = "2026-12-21T11:00:00-05:00"
    trades = [
        {"strategy": "S0", "side": 1, "qty": 2, "entry_time": "2026-12-18T10:00:00-05:00",
         "entry_price": 300.0, "exit_time": ts_same, "exit_price": 305.0,
         "exit_reason": "FRIDAY_FLATTEN", "bars_held": 5, "gross_pnl": 10.0,
         "commission": 2.6, "net_pnl": 7.4},
        {"strategy": "S1", "side": -1, "qty": 2, "entry_time": "2026-12-18T11:00:00-05:00",
         "entry_price": 302.0, "exit_time": ts_same, "exit_price": 305.0,
         "exit_reason": "FRIDAY_FLATTEN", "bars_held": 4, "gross_pnl": -6.0,
         "commission": 2.6, "net_pnl": -8.6},
        {"strategy": "S0", "side": 1, "qty": 1, "entry_time": "2026-12-21T09:00:00-05:00",
         "entry_price": 305.0, "exit_time": ts_next, "exit_price": 310.0,
         "exit_reason": "TP", "bars_held": 2, "gross_pnl": 5.0,
         "commission": 2.6, "net_pnl": 2.4},
    ]
    packed = api._pack_trades(trades)
    assert len(packed["equity_curve"]) == 2
    assert packed["equity_curve"][0] == {"t": ts_same, "equity": -1.2}
    assert packed["equity_curve"][1] == {"t": ts_next, "equity": 1.2}

    # Same-timestamp fill + mark in live metrics collapses to final point at that timestamp.
    fills = [
        {"timestamp_et": ts_same, "mode": "live", "delta": "2",
         "fill_price": "300", "commission": "1.30", "status": "Filled"},
    ]
    audit = [
        {"timestamp_et": ts_same, "mode": "live", "close": "301", "spread": "0.10"},
    ]
    live = api.compute_live_metrics(fills, audit)
    assert len(live["equity_curve"]) == 1
    assert live["equity_curve"][0]["t"] == ts_same
    assert live["equity_curve"][0]["equity"] == pytest.approx(0.7)


def test_commission_inclusive_cost_basis_short_and_long_open():
    # Short -5 @ 331.97, entry comm 1.30 -> avg_cost 331.71, realized 0.
    short_fills = [{
        "timestamp_et": "2026-12-23T18:27:08-05:00", "mode": "live", "delta": "-5",
        "fill_price": "331.97", "commission": "1.30", "status": "Filled"}]
    short_audit = [{
        "timestamp_et": "2026-12-23T19:00:11-05:00", "mode": "live",
        "close": "330.93", "spread": "0.11"}]
    m = api.compute_live_metrics(short_fills, short_audit)
    assert m["avg_cost"] == pytest.approx(331.71)
    assert m["realized_pnl"] == 0.0
    assert m["unrealized_pnl"] == pytest.approx(3.90)
    assert m["net_pnl"] == pytest.approx(m["unrealized_pnl"])
    assert m["commissions"] == pytest.approx(1.30)
    assert m["closed_trades"] == 0
    assert m["equity_curve"][-1]["realized"] == 0.0
    assert m["equity_curve"][-1]["equity"] == pytest.approx(3.90)

    # Long 5 @ 100, entry comm 1.30 -> avg_cost 100.26, realized 0.
    long_fills = [{
        "timestamp_et": "2026-12-22T10:00:00-05:00", "mode": "live", "delta": "5",
        "fill_price": "100", "commission": "1.30", "status": "Filled"}]
    long_audit = [{
        "timestamp_et": "2026-12-22T11:00:00-05:00", "mode": "live",
        "close": "102", "spread": "0.10"}]
    m = api.compute_live_metrics(long_fills, long_audit)
    assert m["avg_cost"] == pytest.approx(100.26)
    assert m["realized_pnl"] == 0.0
    assert m["unrealized_pnl"] == pytest.approx(8.70)
    assert m["net_pnl"] == pytest.approx(m["unrealized_pnl"])
    assert m["commissions"] == pytest.approx(1.30)
    assert m["closed_trades"] == 0


def test_closing_position_realizes_both_commissions_and_resets_unrealized():
    long_fills = [
        {"timestamp_et": "2026-12-22T10:00:00-05:00", "mode": "live", "delta": "5",
         "fill_price": "100", "commission": "1.30", "status": "Filled"},
        {"timestamp_et": "2026-12-22T11:00:00-05:00", "mode": "live", "delta": "-5",
         "fill_price": "110", "commission": "1.30", "status": "Filled"},
    ]
    audit = [{"timestamp_et": "2026-12-22T12:00:00-05:00", "mode": "live",
              "close": "105", "spread": "0.10"}]
    m = api.compute_live_metrics(long_fills, audit)
    assert m["open_qty"] == 0 and m["avg_cost"] is None
    assert m["realized_pnl"] == pytest.approx(50.0 - 2.60)
    assert m["unrealized_pnl"] == 0.0
    assert m["net_pnl"] == pytest.approx(m["realized_pnl"])
    assert m["commissions"] == pytest.approx(2.60)
    assert m["closed_trades"] == 1

    short_fills = [
        {"timestamp_et": "2026-12-23T10:00:00-05:00", "mode": "live", "delta": "-5",
         "fill_price": "331.97", "commission": "1.30", "status": "Filled"},
        {"timestamp_et": "2026-12-23T11:00:00-05:00", "mode": "live", "delta": "5",
         "fill_price": "330", "commission": "1.30", "status": "Filled"},
    ]
    m = api.compute_live_metrics(short_fills, audit)
    assert m["open_qty"] == 0 and m["avg_cost"] is None
    assert m["realized_pnl"] == pytest.approx(9.85 - 2.60)
    assert m["unrealized_pnl"] == 0.0
    assert m["net_pnl"] == pytest.approx(m["realized_pnl"])
    assert m["commissions"] == pytest.approx(2.60)
    assert m["closed_trades"] == 1


def test_status_dry_run_position_ignores_live_fill_basis(env):
    state = _state(s1_side=-1, s1_qty=5)
    state["s1"]["entry_price"] = 330.0
    env.state_dry.write_text(json.dumps(state))
    env.lock.write_text(str(os.getpid()))
    env.events.write_text(
        "2026-12-23T19:00:11-05:00 HEARTBEAT cycle ok mode=dry-run target_net=-5 ibkr=-5\n")
    env.fills.write_text(
        FILLS_HEADER +
        "2026-12-23T18:27:08-05:00,live,s1 SHORT 5,331.36,331.87,332.0,"
        "0.13,False,-5,331.82,331.97,-0.61,1.30,Filled,-5,SLD 5 GLD\n")
    env.audit.write_text(
        AUDIT_HEADER +
        "2026-12-23T19:00:11-05:00,live,2026-12-23T18:00:00-05:00,330.93,330.97,331.08,"
        "0.11,False,0,0,0,0,-1,5,-5,-5.0,0.0,NOOP,,note\n")
    s1 = env.client.get("/api/status").json()["positions"]["S1"]
    assert s1["entry_price"] == pytest.approx(330.0)
    assert s1["avg_cost"] == pytest.approx(330.0)
    assert s1["unrealized_pnl"] == pytest.approx(-4.65)


def test_status_live_override_requires_matching_signed_quantity(env):
    state = _state(s1_side=-1, s1_qty=3)
    state["s1"]["entry_price"] = 105.0
    env.state_live.write_text(json.dumps(state))
    env.fills.write_text(
        FILLS_HEADER +
        "2026-12-23T18:00:00-05:00,live,s0 BUY 5,100,100,100.1,"
        "0.1,False,5,100,100,0,1.30,Filled,5,BOT 5 GLD\n"
        "2026-12-23T18:05:00-05:00,live,s0 SELL 3,110,109.9,110,"
        "0.1,False,-3,110,110,0,1.30,Filled,2,SLD 3 GLD\n")
    env.audit.write_text(
        AUDIT_HEADER +
        "2026-12-23T19:00:11-05:00,live,2026-12-23T18:00:00-05:00,105,104.9,105.1,"
        "0.2,False,0,0,1,3,-1,3,2,2.0,0.0,NOOP,,note\n")
    s1 = env.client.get("/api/status").json()["positions"]["S1"]
    assert s1["target_net"] == -3
    assert s1["entry_price"] == pytest.approx(105.0)
    assert s1["avg_cost"] == pytest.approx(105.0)
    assert s1["unrealized_pnl"] == pytest.approx(0.0)


def test_live_metrics_marks_missing_or_partial_commission_incomplete():
    audit = [{"timestamp_et": "2026-12-22T13:00:00-05:00", "mode": "live",
              "close": "105", "spread": "0.2"}]
    missing = [{"timestamp_et": "2026-12-22T10:00:00-05:00", "mode": "live",
                "delta": "5", "fill_price": "100", "commission": ""}]
    assert api.compute_live_metrics(missing, audit)["commission_complete"] is False

    partial = [{"timestamp_et": "2026-12-22T10:00:00-05:00", "mode": "live",
                "delta": "5", "fill_price": "100", "commission": "1.30",
                "commission_complete": "False"}]
    m = api.compute_live_metrics(partial, audit)
    assert m["commission_complete"] is False
    assert m["commissions"] == pytest.approx(1.30)

    complete = [{"timestamp_et": "2026-12-22T10:00:00-05:00", "mode": "live",
                 "delta": "5", "fill_price": "100", "commission": "1.30",
                 "commission_complete": "True"}]
    assert api.compute_live_metrics(complete, audit)["commission_complete"] is True


def test_fills_csv_limit_price_backward_compat(env):
    old_header = ("timestamp_et,mode,strategy_events,signal_bar_close,bid,ask,spread,"
                  "is_delayed,delta,fill_price,slippage_vs_close,commission,status,"
                  "ibkr_net_after,detail\n")
    env.fills.write_text(
        old_header +
        "2026-12-23T18:27:08-05:00,live,s1 SHORT 5,331.36,331.87,332.0,0.13,False,-5,"
        "331.97,-0.61,1.30,Filled,-5,legacy row\n")
    rows = env.client.get("/api/logs").json()["fills"]
    assert len(rows) == 1
    assert rows[0].get("limit_price") is None
    assert float(rows[0]["fill_price"]) == pytest.approx(331.97)

    env.fills.write_text(
        FILLS_HEADER +
        "2026-12-23T18:27:08-05:00,live,s1 SHORT 5,331.36,331.87,332.0,0.13,False,-5,"
        ",331.97,-0.61,1.30,Filled,-5,blank limit\n")
    rows = env.client.get("/api/logs").json()["fills"]
    assert rows[0]["limit_price"] == ""
    assert api._f(rows[0]["limit_price"]) is None


def test_fills_legacy_boolean_status_normalized(env):
    env.fills.write_text(
        FILLS_HEADER +
        "2026-12-24T02:00:10-05:00,live,s1 exit,334.62,334.58,334.68,0.1,False,5.0,"
        "334.73,334.59,-0.03,1.3,True,Filled,0.0,legacy bool\n"
        "2026-12-24T02:00:11-05:00,live,s1 exit,334.62,334.58,334.68,0.1,False,5.0,"
        "334.73,334.59,-0.03,1.3,False,Failed,0.0,legacy false\n")
    rows = env.client.get("/api/logs").json()["fills"]
    assert [r["status"] for r in rows] == ["Filled", "Failed"]
    assert api.normalize_fill_status("True") == "Filled"
    assert api.normalize_fill_status(False) == "Failed"


def test_status_diagnostics_missing_snapshot_still_returns_live_gates(env):
    env.state_live.write_text(json.dumps(_state(s0_side=-1, s0_qty=5)))
    env.kill.write_text("stop\n")
    d = env.client.get("/api/status").json()
    diag = d["diagnostics"]
    assert diag["available"] is False
    assert diag["strategies"]["S0"]["position_side"] == "SHORT"
    assert diag["strategies"]["S0"]["position_qty"] == 5
    gates = {g["id"]: g for g in diag["strategies"]["S0"]["gates"]}
    assert gates["kill_switch"]["ok"] is False
    assert "Kill switch" in diag["strategies"]["S0"]["blocking_gates"]
    assert diag["strategies"]["S0"]["all_gates_ok"] is False
    assert "Quote" in diag["strategies"]["S0"]["unknown_gates"]
    assert "Cash" in diag["strategies"]["S0"]["unknown_gates"]


def test_build_strategy_diagnostics_window_friday_and_stale(env):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    snap_live = env.logs / "strategy_snapshot.json"
    snap_live.write_text(json.dumps({
        "bar_time_et": "2026-12-29T09:00:00-05:00",
        "captured_at_et": "2026-12-29T10:00:10-05:00",
        "mode": "live",
        "source": "ibkr_readonly",
        "bars_count": 600,
        "quote": {"bid": 326.15, "ask": 326.18, "last": 326.16,
                  "spread": 0.03, "is_delayed": False, "source_tier": "tier1_smart"},
        "cash_usd": 47000.0,
        "current_ibkr_qty": -10.0,
        "max_spread": 0.45,
        "strategies": {
            "S0": {"strategy": "S0", "signal": 0, "metrics": [], "long": {"met": 1, "total": 2, "ready": False, "conditions": [], "missing": ["x"]}, "short": {"met": 0, "total": 2, "ready": False, "conditions": [], "missing": ["y"]}},
            "S1": {"strategy": "S1", "signal": 0, "metrics": [], "long": {"met": 0, "total": 2, "ready": False, "conditions": [], "missing": ["z"]}, "short": {"met": 1, "total": 2, "ready": False, "conditions": [], "missing": ["w"]}},
        },
    }))
    positions = {
        "S0": {"side": "SHORT", "qty": 5},
        "S1": {"side": "SHORT", "qty": 5},
    }
    # Tuesday 18:00 ET: S0 window closed, S1 window open (24/5).
    tue_18 = datetime(2026, 12, 29, 18, 0, tzinfo=et)
    diag = api.build_strategy_diagnostics(
        use_dry=False, latest_audit=None, positions=positions, target_net=-10,
        last_processed_bar_time="2026-12-29T10:00:00-05:00", kill_switch=False,
        now_et=tue_18,
    )
    assert diag["available"] is True
    assert diag["stale"] is True
    s0_gates = {g["id"]: g for g in diag["strategies"]["S0"]["gates"]}
    s1_gates = {g["id"]: g for g in diag["strategies"]["S1"]["gates"]}
    assert s0_gates["window"]["ok"] is False
    assert s0_gates["window"]["detail"] == "03:00–17:00 ET"
    assert "Window" in diag["strategies"]["S0"]["blocking_gates"]
    assert diag["strategies"]["S0"]["all_gates_ok"] is False
    assert s1_gates["window"]["ok"] is True
    assert s1_gates["window"]["detail"] == "24/5"
    assert diag["strategies"]["S1"]["all_gates_ok"] is True
    assert s0_gates["cash_buffer"]["ok"] is True
    assert s0_gates["ibkr_sync"]["ok"] is True

    # Saturday 12:00 ET: weekend sleeps both S0 and S1.
    sat_12 = datetime(2026, 12, 26, 12, 0, tzinfo=et)
    diag_wknd = api.build_strategy_diagnostics(
        use_dry=False, latest_audit=None, positions=positions, target_net=-10,
        last_processed_bar_time="2026-12-29T09:00:00-05:00", kill_switch=False,
        now_et=sat_12,
    )
    for strat in ("S0", "S1"):
        w = next(g for g in diag_wknd["strategies"][strat]["gates"] if g["id"] == "window")
        assert w["ok"] is False
        assert w["detail"] == "Weekend"
        assert "Window" in diag_wknd["strategies"][strat]["blocking_gates"]
        assert diag_wknd["strategies"][strat]["all_gates_ok"] is False

    # Friday 15:10 ET: Friday gate fails for both with flatten message.
    fri_1510 = datetime(2026, 12, 25, 15, 10, tzinfo=et)
    diag_fri = api.build_strategy_diagnostics(
        use_dry=False, latest_audit=None, positions=positions, target_net=-10,
        last_processed_bar_time="2026-12-29T09:00:00-05:00", kill_switch=False,
        now_et=fri_1510,
    )
    assert diag_fri["stale"] is False
    fri_gate = next(g for g in diag_fri["strategies"]["S1"]["gates"] if g["id"] == "friday")
    assert fri_gate["ok"] is False
    assert "Flatten active" in fri_gate["detail"]


def test_diagnostics_partial_audit_fallback_preserves_delayed(env):
    snap_live = env.logs / "strategy_snapshot.json"
    snap_live.write_text(json.dumps({
        "bar_time_et": "2026-12-29T09:00:00-05:00",
        "quote": {"bid": None, "ask": None, "spread": None, "is_delayed": False, "source_tier": "tier1_smart"},
        "strategies": {"S0": {"strategy": "S0"}, "S1": {"strategy": "S1"}},
    }))
    audit = {"bid": "326.0", "ask": "326.2", "spread": "0.2", "is_delayed": "True"}
    diag = api.build_strategy_diagnostics(
        use_dry=False, latest_audit=audit,
        positions={"S0": {"side": "FLAT", "qty": 0}, "S1": {"side": "FLAT", "qty": 0}},
        target_net=0, last_processed_bar_time=None, kill_switch=False,
    )
    quote_gate = next(g for g in diag["strategies"]["S0"]["gates"] if g["id"] == "realtime_quote")
    assert quote_gate["ok"] is False
    assert quote_gate["detail"] == "Delayed quote"


def test_refresh_strategy_diagnostics_endpoint(env, monkeypatch):
    captured = {}

    def fake_run(script, args, timeout):
        captured["script"] = script
        captured["args"] = args
        return SimpleNamespace(returncode=0, stdout='{"ok": true}\n', stderr="")

    monkeypatch.setattr(api, "_run_script", fake_run)
    r = env.client.post("/api/strategy-diagnostics/refresh")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert captured["script"] == "refresh_strategy_snapshot.py"
    assert captured["args"] == ["--client-id", "51", "--mode", "live"]
