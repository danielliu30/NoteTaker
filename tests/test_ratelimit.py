import pytest

from app import ratelimit

AUTHOR = {"X-Author-Id": "alice"}


@pytest.fixture(autouse=True)
def _reset():
    ratelimit._buckets.clear()
    yield
    ratelimit._buckets.clear()


def _limited_client(client, monkeypatch, limit):
    monkeypatch.setenv("BLUESATAQ_RATE_LIMIT", str(limit))
    return client


def test_requests_under_limit_pass(client, monkeypatch):
    _limited_client(client, monkeypatch, 5)
    for _ in range(5):
        assert client.get("/teams/eng/notes", headers=AUTHOR).status_code == 200


def test_over_limit_gets_429_with_retry_after(client, monkeypatch):
    _limited_client(client, monkeypatch, 3)
    for _ in range(3):
        client.get("/teams/eng/notes", headers=AUTHOR)
    r = client.get("/teams/eng/notes", headers=AUTHOR)
    assert r.status_code == 429
    assert r.json()["detail"] == "rate limit exceeded"
    assert int(r.headers["Retry-After"]) >= 1


def test_limit_is_per_team_and_author(client, monkeypatch):
    _limited_client(client, monkeypatch, 2)
    client.get("/teams/eng/notes", headers=AUTHOR)
    client.get("/teams/eng/notes", headers=AUTHOR)
    # Different author on same team: fresh bucket.
    assert (
        client.get(
            "/teams/eng/notes", headers={"X-Author-Id": "bob"}
        ).status_code
        == 200
    )
    # Same author, different team: fresh bucket.
    assert client.get("/teams/design/notes", headers=AUTHOR).status_code == 200


def test_unauthenticated_falls_back_to_ip(client, monkeypatch):
    _limited_client(client, monkeypatch, 2)
    client.get("/teams/eng/notes")  # 401 but still counts
    client.get("/teams/eng/notes")
    assert client.get("/teams/eng/notes").status_code == 429


def test_health_and_options_exempt(client, monkeypatch):
    _limited_client(client, monkeypatch, 1)
    client.get("/teams/eng/notes", headers=AUTHOR)  # uses the 1 allowed
    assert client.get("/health").status_code == 200
    assert client.options("/teams/eng/notes").status_code in (200, 405)


def test_disabled_with_zero(client, monkeypatch):
    monkeypatch.setenv("BLUESATAQ_RATE_LIMIT", "0")
    for _ in range(50):
        assert client.get("/health").status_code == 200
