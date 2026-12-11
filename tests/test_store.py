import pytest

from app import store


@pytest.fixture
def blob_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "BLOB_DIR", tmp_path / "blobs")
    return store.BLOB_DIR


def test_write_read_roundtrip(blob_dir):
    store.write_blob("n1", 1, b"hello")
    assert store.read_blob("n1", 1) == b"hello"


def test_versions_are_immutable(blob_dir):
    store.write_blob("n1", 1, b"v1")
    store.write_blob("n1", 2, b"v2-content")
    assert store.read_blob("n1", 1) == b"v1"
    assert store.read_blob("n1", 2) == b"v2-content"


def test_read_range(blob_dir):
    store.write_blob("n1", 1, b"hello world")
    assert store.read_blob_range("n1", 1, 6, 5) == b"world"


def test_delete_blobs_removes_all_versions(blob_dir):
    store.write_blob("n1", 1, b"a")
    store.write_blob("n1", 2, b"b")
    store.delete_blobs("n1")
    assert store.list_versions("n1") == []
    assert not (blob_dir / "n1").exists()


def test_list_versions(blob_dir):
    store.write_blob("n1", 1, b"a")
    store.write_blob("n1", 3, b"b")
    assert store.list_versions("n1") == [1, 3]
    assert store.list_versions("missing") == []
