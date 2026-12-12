def test_health(client):
    # Uses the conftest client so db/blob/queue dirs are tmp-isolated.
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    # /health reports per-component checks, not just a static ok.
    assert set(body["checks"]) == {"db", "blobs", "queue"}
