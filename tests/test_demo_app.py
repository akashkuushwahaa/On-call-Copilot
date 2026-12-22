import importlib.util
import logging
import urllib.error
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

APP = Path(__file__).parent.parent / "demo" / "app.py"


class FakeConn:
    def __init__(self, sql_log):
        self.sql_log = sql_log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql):
        self.sql_log.append(sql)
        return self

    def fetchone(self):
        return ("2026-01-01",)

    def close(self):
        pass


@pytest.fixture
def load(monkeypatch):
    def _load(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        spec = importlib.util.spec_from_file_location("demo_app", APP)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, TestClient(mod.app)

    return _load


@pytest.fixture
def sql(monkeypatch):
    log = []
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: FakeConn(log))
    return log


def test_fail_route_returns_500_and_logs(load, caplog):
    _, c = load(FAIL_ROUTE="1", DATABASE_URL="x")
    with caplog.at_level(logging.INFO):
        assert c.get("/").status_code == 500
    assert "ERROR" in caplog.text


@pytest.mark.parametrize("exc", [
    urllib.error.HTTPError("http://orders:8000/", 500, "boom", {}, None),
    urllib.error.URLError("refused"),
])
def test_downstream_error_returns_502(load, monkeypatch, caplog, exc):
    mod, c = load(DOWNSTREAM="http://orders:8000")

    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(mod.urllib.request, "urlopen", boom)
    with caplog.at_level(logging.INFO):
        assert c.get("/").status_code == 502
    assert "upstream http://orders:8000/ failed" in caplog.text


def test_metrics_count_status(load, sql):
    mod, c = load(DATABASE_URL="x")
    assert c.get("/").status_code == 200
    mod.FAIL_ROUTE = True
    assert c.get("/").status_code == 500
    c.get("/healthz")
    body = c.get("/metrics").text
    assert 'http_requests_total{status="500"} 1.0' in body
    assert 'http_requests_total{status="200"} 1.0' in body
    assert "http_request_duration_seconds_bucket" in body


def test_slow_flag_uses_pg_sleep(load, sql, caplog):
    _, c = load(DATABASE_URL="x")
    assert c.post("/fault/slow").json() == {"fault": "slow", "on": True}
    with caplog.at_level(logging.INFO):
        c.get("/")
    assert any("pg_sleep(1.5)" in s for s in sql)
    assert "WARN slow query" in caplog.text


def test_db_failure_logs_too_many_clients(load, monkeypatch, caplog):
    _, c = load(DATABASE_URL="x")

    def refuse(*a, **k):
        raise psycopg.OperationalError("sorry, too many clients already")

    monkeypatch.setattr(psycopg, "connect", refuse)
    with caplog.at_level(logging.INFO):
        assert c.get("/").status_code == 500
    assert "ERROR too many clients" in caplog.text


def test_cpu_flag_burns(load, sql, monkeypatch):
    mod, c = load(DATABASE_URL="x")
    calls = []
    monkeypatch.setattr(mod, "_burn", lambda: calls.append(1))
    assert c.post("/fault/cpu").json() == {"fault": "cpu", "on": True}
    c.get("/")
    assert calls == [1]


def test_reset_clears_flags(load, sql, monkeypatch):
    mod, c = load(DATABASE_URL="x")
    monkeypatch.setattr(mod, "_burn", lambda: pytest.fail("burned"))
    c.post("/fault/cpu")
    c.post("/fault/slow")
    assert c.post("/fault/reset").json() == {"fault": "reset", "on": False}
    c.get("/")
    assert not any("pg_sleep" in s for s in sql)


def test_leak_and_disk_start_background_work(load, monkeypatch):
    mod, c = load()
    started = []

    class FakeThread:
        def __init__(self, target, **k):
            self.target = target

        def start(self):
            started.append(self.target)

    monkeypatch.setattr(mod.threading, "Thread", FakeThread)
    assert c.post("/fault/leak").json() == {"fault": "leak", "on": True}
    assert c.post("/fault/disk").json() == {"fault": "disk", "on": True}
    assert started == [mod._leak_worker, mod._disk_worker]


def test_conn_leak_holds_connections(load, monkeypatch):
    mod, c = load(DATABASE_URL="x")
    n = []

    def connect(*a, **k):
        if len(n) >= 3:
            raise psycopg.OperationalError("too many clients")
        n.append(1)
        return FakeConn([])

    monkeypatch.setattr(psycopg, "connect", connect)
    assert c.post("/fault/conn-leak").json() == {"fault": "conn-leak", "on": True}
    assert len(mod.LEAKED_CONNS) == 3
    c.post("/fault/reset")
    assert mod.LEAKED_CONNS == []


def test_unhandled_exception_counts_as_500(load, sql, monkeypatch):
    mod, _ = load(DATABASE_URL="x")
    c = TestClient(mod.app, raise_server_exceptions=False)

    def boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(mod, "_burn", boom)
    c.post("/fault/cpu")
    assert c.get("/").status_code == 500
    assert 'http_requests_total{status="500"} 1.0' in c.get("/metrics").text


def test_downstream_timeout_returns_502(load, monkeypatch, caplog):
    mod, c = load(DOWNSTREAM="http://orders:8000")

    def boom(*a, **k):
        raise TimeoutError("timed out")

    monkeypatch.setattr(mod.urllib.request, "urlopen", boom)
    with caplog.at_level(logging.INFO):
        assert c.get("/").status_code == 502
    assert "upstream http://orders:8000/ failed" in caplog.text
