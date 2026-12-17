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


def test_duplicate_fingerprint_is_queued_once():
    r = fakeredis.FakeRedis()
    a = parse_alertmanager(PAYLOAD, ("demo",))[0]
    assert enqueue(r, a, 3600) is True and enqueue(r, a, 3600) is False and r.xlen("alerts") == 1


def test_post_alerts_endpoint_queues(client):
    assert client.post("/alerts", json=PAYLOAD).json() == {"queued": 2}
