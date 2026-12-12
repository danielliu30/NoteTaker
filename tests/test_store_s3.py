"""S3/MinIO blob backend tests — only run when explicitly configured.

Skipped by default (fs backend is the tested path). To run against a live
S3-compatible endpoint (e.g. adobe/s3mock or MinIO):

    BLUESATAQ_BLOB_BACKEND=s3 BLUESATAQ_S3_ENDPOINT=localhost:9090 \
    AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test \
    .venv/Scripts/python -m pytest tests/test_store_s3.py
"""

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("BLUESATAQ_BLOB_BACKEND") != "s3"
    or not os.environ.get("BLUESATAQ_S3_ENDPOINT"),
    reason="s3 backend not configured (set BLUESATAQ_BLOB_BACKEND=s3 "
    "and BLUESATAQ_S3_ENDPOINT)",
)

from app import store  # noqa: E402


@pytest.fixture(autouse=True)
def _unique_prefix():
    # Isolate each test under its own note id; no cleanup needed beyond
    # delete_blobs, and a fresh bucket per run isn't required.
    yield


def test_roundtrip_multichunk():
    data = b"s3 blob " * (store.CHUNK_SIZE // 4)  # >1 chunk
    ref = store.write_blob("s3t1", 1, data)
    assert store.read_blob_ref(ref) == data


def test_versions_are_immutable():
    store.write_blob("s3t2", 1, b"v1-content")
    store.write_blob("s3t2", 2, b"v2-content")
    assert store.list_versions("s3t2") == [1, 2]
    assert store.read_blob_ref(store.blob_ref("s3t2", 1)) == b"v1-content"


def test_empty_note_roundtrip():
    ref = store.write_blob("s3t3", 1, b"")
    assert store.read_blob_ref(ref) == b""


def test_missing_blob_raises():
    with pytest.raises(FileNotFoundError):
        store.read_blob_ref(store.blob_ref("s3t4", 99))


def test_delete_removes_all_versions():
    store.write_blob("s3t5", 1, b"a" * 100)
    store.write_blob("s3t5", 2, b"b" * 100)
    store.delete_blobs("s3t5")
    assert store.list_versions("s3t5") == []
    with pytest.raises(FileNotFoundError):
        store.read_blob_ref(store.blob_ref("s3t5", 1))


def test_range_read():
    data = bytes(range(256)) * 300  # ~76KB, crosses a chunk boundary
    ref = store.write_blob("s3t6", 1, data)
    off, length = 1000, 5000
    assert store.read_blob_range(ref, off, length) == data[off : off + length]
