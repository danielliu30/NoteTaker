import sqlite3

import pytest

from app import metrics
from tests.conftest import AUTHOR


@pytest.fixture(autouse=True)
def _reset():
    metrics._stats.clear()
    yield
    metrics._stats.clear()


def test_metrics_counts_requests_and_latency(client):
    client.get("/teams/eng/notes", headers=AUTHOR)
    client.get("/teams/eng/notes", headers=AUTHOR)
    snap = client.get("/metrics").json()
    route = snap["routes"]["GET /teams/{team_id}/notes"]
    assert route["requests"] == 2
    assert route["failures"] == 0
    assert route["client_errors"] == 0
    assert route["avg_ms"] >= 0 and route["max_ms"] >= route["avg_ms"]
    assert snap["uptime_s"] >= 0


def test_metrics_counts_client_errors(client):
    client.get("/teams/eng/notes/nope", headers=AUTHOR)  # 404
    snap = client.get("/metrics").json()
    route = snap["routes"]["GET /teams/{team_id}/notes/{note_id}"]
    assert route["requests"] == 1
    assert route["client_errors"] == 1
    assert route["failures"] == 0


def test_metrics_counts_server_failures(client, monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr("app.notes.list_notes", boom)
    resp = client.get("/teams/eng/notes", headers=AUTHOR)
    assert resp.status_code == 500
    snap = client.get("/metrics").json()
    route = snap["routes"]["GET /teams/{team_id}/notes"]
    assert route["failures"] == 1


def test_metrics_route_templates_not_ids(client):
    from tests.test_notes import _create

    n = _create(client)
    client.get(f"/teams/eng/notes/{n['id']}", headers=AUTHOR)
    snap = client.get("/metrics").json()
    # Keyed by template — the concrete note id must not appear.
    assert "GET /teams/{team_id}/notes/{note_id}" in snap["routes"]
    assert not any(n["id"] in k for k in snap["routes"])


def test_favicon_returns_204_not_404(client):
    r = client.get("/favicon.ico")
    assert r.status_code == 204


def test_metrics_dashboard_served(client):
    r = client.get("/metrics/ui")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "/metrics" in r.text  # page fetches the JSON endpoint


def test_health_reports_component_status(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["checks"]["db"] == "ok"
    assert body["checks"]["blobs"] == "ok"


def test_health_degraded_when_db_down(client, monkeypatch):
    def boom():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("app.db.get_connection", boom)
    r = client.get("/health")
    assert r.status_code == 503
    assert r.json()["status"] == "degraded"
    assert r.json()["checks"]["db"].startswith("fail")
