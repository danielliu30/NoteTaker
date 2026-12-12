from app import store


def test_write_read_roundtrip(blob_dir):
    ref = store.write_blob("n1", 1, b"hello")
    assert store.read_blob_ref(ref) == b"hello"


def test_versions_are_immutable(blob_dir):
    ref1 = store.write_blob("n1", 1, b"v1")
    ref2 = store.write_blob("n1", 2, b"v2-content")
    assert ref1 != ref2
    assert store.read_blob_ref(ref1) == b"v1"
    assert store.read_blob_ref(ref2) == b"v2-content"


def test_large_content_is_chunked_automatically(blob_dir):
    data = b"x" * (store.CHUNK_SIZE * 2 + 10)
    ref = store.write_blob("n1", 1, data)
    d = store.BLOB_DIR / ref
    chunks = sorted(p.name for p in d.iterdir())
    assert chunks == ["c000000.bin", "c000001.bin", "c000002.bin"]
    assert store.read_blob_ref(ref) == data


def test_compressible_chunk_stores_smaller(blob_dir):
    data = b"same line of text\n" * 5000  # ~95KB, highly compressible
    ref = store.write_blob("n1", 1, data)
    chunk_path = store.BLOB_DIR / ref / "c000000.bin"
    assert chunk_path.stat().st_size < store.CHUNK_SIZE
    assert store.read_blob_ref(ref) == data


def test_incompressible_chunk_stores_raw(blob_dir):
    data = __import__("os").urandom(store.CHUNK_SIZE + 10)
    ref = store.write_blob("n1", 1, data)
    chunk_path = store.BLOB_DIR / ref / "c000000.bin"
    # raw storage: 1 flag byte + full chunk, no zlib expansion
    assert chunk_path.stat().st_size == store.CHUNK_SIZE + 1
    assert store.read_blob_ref(ref) == data


def test_rewrite_same_version_leaves_no_stale_chunks(blob_dir):
    # Simulates a retried/orphaned write hitting the same version dir:
    # the second (shorter) write must not leave the first write's chunks.
    big = b"x" * (store.CHUNK_SIZE * 2 + 5)
    store.write_blob("n1", 1, big)
    store.write_blob("n1", 1, b"short")
    ref = store.blob_ref("n1", 1)
    assert store.read_blob_ref(ref) == b"short"
    d = store.BLOB_DIR / ref
    assert [p.name for p in d.iterdir()] == ["c000000.bin"]


def test_read_range_across_chunk_boundary(blob_dir):
    data = b"a" * store.CHUNK_SIZE + b"b" * 100
    ref = store.write_blob("n1", 1, data)
    # offset straddles the chunk boundary
    assert (
        store.read_blob_range(ref, store.CHUNK_SIZE - 5, 10)
        == b"a" * 5 + b"b" * 5
    )


def test_empty_content(blob_dir):
    ref = store.write_blob("n1", 1, b"")
    assert store.read_blob_ref(ref) == b""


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
