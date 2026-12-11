import json

from app import queue


def test_enqueue_creates_meta_and_body(tmp_path, monkeypatch):
    monkeypatch.setattr(queue, "QUEUE_DIR", tmp_path / "q")
    monkeypatch.setattr(queue, "DEAD_DIR", tmp_path / "q" / "dead")
    qid = queue.enqueue("POST", "/teams/eng/notes", {"x-author-id": "a"}, b"{}")
    assert (tmp_path / "q" / f"{qid}.json").exists()
    assert (tmp_path / "q" / f"{qid}.bin").read_bytes() == b"{}"


def test_pending_respects_backoff(tmp_path, monkeypatch):
    monkeypatch.setattr(queue, "QUEUE_DIR", tmp_path / "q")
    monkeypatch.setattr(queue, "DEAD_DIR", tmp_path / "q" / "dead")
    qid = queue.enqueue("POST", "/x", {}, b"")
    item = queue.pending()[0]
    queue.reschedule(item)  # attempts=1, next_attempt ~1s in future
    assert queue.pending() == []
    # force eligibility and confirm it reappears
    meta = json.loads((tmp_path / "q" / f"{qid}.json").read_text())
    meta["next_attempt"] = 0
    (tmp_path / "q" / f"{qid}.json").write_text(json.dumps(meta))
    assert len(queue.pending()) == 1


def test_reschedule_goes_dead_after_max_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(queue, "QUEUE_DIR", tmp_path / "q")
    monkeypatch.setattr(queue, "DEAD_DIR", tmp_path / "q" / "dead")
    queue.enqueue("POST", "/x", {}, b"")
    item = queue.pending()[0]
    # reschedule mutates the item in place; MAX_ATTEMPS strikes -> dead letter
    for _ in range(queue.MAX_ATTEMPTS):
        queue.reschedule(item)
    assert not list((tmp_path / "q").glob("*.json"))
    assert list((tmp_path / "q" / "dead").glob("*.json"))


def test_ack_removes_files(tmp_path, monkeypatch):
    monkeypatch.setattr(queue, "QUEUE_DIR", tmp_path / "q")
    monkeypatch.setattr(queue, "DEAD_DIR", tmp_path / "q" / "dead")
    qid = queue.enqueue("POST", "/x", {}, b"body")
    queue.ack(qid)
    assert not (tmp_path / "q" / f"{qid}.json").exists()
    assert not (tmp_path / "q" / f"{qid}.bin").exists()
