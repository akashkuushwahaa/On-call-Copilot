import dataclasses

import fakeredis

from copilot.intake import enqueue, parse_alertmanager

PAYLOAD = {"alerts": [
  {"status": "firing", "fingerprint": "a1", "startsAt": "2026-12-17T10:00:00Z",
   "labels": {"alertname": "DemoPodCrashLooping", "namespace": "demo", "pod": "orders-7d9-x"}, "annotations": {"summary": "s"}},
  {"status": "resolved", "fingerprint": "a2", "startsAt": "2026-12-17T09:00:00Z", "labels": {"alertname": "X", "namespace": "demo"}, "annotations": {}},
  {"status": "firing", "fingerprint": "a3", "startsAt": "2026-12-17T10:00:00Z", "labels": {"alertname": "Y", "namespace": "kube-system"}, "annotations": {}}]}


def test_only_firing_alerts_in_watched_namespaces_are_parsed():
    alerts = parse_alertmanager(PAYLOAD, ("demo",))
    assert [a.fingerprint for a in alerts] == ["a1"] and alerts[0].pod == "orders-7d9-x"


def test_empty_watch_list_means_all_namespaces():
    assert len(parse_alertmanager(PAYLOAD, ())) == 2


def test_secrets_are_redacted_at_intake():
    alert = {"status": "firing", "fingerprint": "s", "labels": {"namespace": "demo"},
             "annotations": {"description": "password=hunter2"}}
    a = parse_alertmanager({"alerts": [alert]}, ())[0]
    assert a.annotations["description"] == "password=[REDACTED]"


def test_rejected_webhook_is_logged_without_the_token(client, caplog):
    client.post("/alerts", json=PAYLOAD, headers={"Authorization": "Bearer wr0ngsecret"})
    assert "rejected /alerts: missing or wrong bearer token" in caplog.text
    assert "wr0ngsecret" not in caplog.text and "t0ken" not in caplog.text


def test_duplicate_fingerprint_is_queued_once():
    r = fakeredis.FakeRedis()
    a = parse_alertmanager(PAYLOAD, ("demo",))[0]
    assert enqueue(r, a, 3600) is True and enqueue(r, a, 3600) is False and r.xlen("alerts") == 1


def test_post_alerts_endpoint_queues(client):
    assert client.post("/alerts", json=PAYLOAD).json() == {"queued": 2}


def test_malformed_entry_is_skipped_but_good_ones_queue(client):
    bad = {"alerts": ["junk", {"status": "firing", "labels": {"namespace": "demo"}}, {"status": "firing", "fingerprint": "z", "labels": "x"}, PAYLOAD["alerts"][0]]}
    assert client.post("/alerts", json=bad).json() == {"queued": 1}


def test_invalid_body_returns_400(client):
    assert client.post("/alerts", content=b"not json").status_code == 400
    assert client.post("/alerts", json={"alerts": "x"}).status_code == 400


def test_xadd_failure_releases_dedupe_key(monkeypatch):
    r = fakeredis.FakeRedis()
    a = parse_alertmanager(PAYLOAD, ("demo",))[0]

    def boom(*args, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(r, "xadd", boom)
    try:
        enqueue(r, a, 3600)
    except RuntimeError:
        pass
    assert r.exists("dedupe:a1") == 0


def test_alerts_requires_bearer(client):
    del client.headers["Authorization"]
    assert client.post("/alerts", json=PAYLOAD).status_code == 401
    for bad in ("Bearer wrong", "t0ken", b"Bearer \xff"):
        assert client.post("/alerts", json=PAYLOAD, headers={"Authorization": bad}).status_code == 401
    assert client.app.state.redis.xlen("alerts") == 0
    assert client.post("/alerts", json=PAYLOAD, headers={"Authorization": "Bearer t0ken"}).json() == {"queued": 2}


def test_alerts_rejects_all_when_token_unset(client):
    client.app.state.settings = dataclasses.replace(client.app.state.settings, webhook_token="")
    assert client.post("/alerts", json=PAYLOAD, headers={"Authorization": "Bearer "}).status_code == 401
