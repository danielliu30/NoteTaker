"""S3/MinIO blob backend — BLUESATAQ_BLOB_BACKEND=s3.

Same interface as store_fs. blob_ref ("{note_id}/v{n}") maps to an object
key prefix; each 64 KiB chunk is one object "{ref}/c000000.bin". Content
is still zstd-compressed per chunk via the shared codec in store.py.

Env:
  BLUESATAQ_S3_ENDPOINT   host:port, e.g. localhost:9000
  BLUESATAQ_S3_BUCKET     bucket name (default "bluestaq")
  BLUESATAQ_S3_SECURE     "true" for HTTPS (default false)
  AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY  (or MINIO_ROOT_USER/PASSWORD)
"""

import os

from minio import Minio

from app import store

_client = None


def _s3() -> Minio:
    global _client
    if _client is None:
        endpoint = os.environ.get("BLUESATAQ_S3_ENDPOINT", "localhost:9000")
        access = os.environ.get(
            "AWS_ACCESS_KEY_ID", os.environ.get("MINIO_ROOT_USER", "")
        )
        secret = os.environ.get(
            "AWS_SECRET_ACCESS_KEY", os.environ.get("MINIO_ROOT_PASSWORD", "")
        )
        _client = Minio(
            endpoint,
            access_key=access or None,
            secret_key=secret or None,
            secure=os.environ.get("BLUESATAQ_S3_SECURE", "").lower() == "true",
        )
        bucket = _bucket()
        if not _client.bucket_exists(bucket):
            _client.make_bucket(bucket)
    return _client


def _bucket() -> str:
    return os.environ.get("BLUESATAQ_S3_BUCKET", "bluestaq")


def _put_chunk(ref: str, index: int, data: bytes) -> None:
    from io import BytesIO

    _s3().put_object(
        _bucket(),
        f"{ref}/{store._chunk_name(index)}",
        BytesIO(data),
        len(data),
        content_type="application/octet-stream",
    )


def _iter_chunks(ref: str):
    # Objects under the ref prefix, sorted by key = chunk order.
    for obj in _s3().list_objects(_bucket(), f"{ref}/", recursive=True):
        if store._CHUNK_RE.fullmatch(obj.object_name.rsplit("/", 1)[-1]):
            yield obj.object_name


def stage_blob(note_id: str, version: int, data: bytes):
    # Object stores have no "directory swap" — the CAS ordering already
    # guarantees only the winner publishes, and version keys are
    # write-once, so there's nothing to stage. The bytes are already in
    # memory (bounded by MAX_NOTE_BYTES); publish uploads them.
    return data


def publish_blob(data: bytes, note_id: str, version: int) -> str:
    ref = store.blob_ref(note_id, version)
    for i in range(0, len(data), store.CHUNK_SIZE):
        _put_chunk(
            ref,
            i // store.CHUNK_SIZE,
            store._encode_chunk(data[i : i + store.CHUNK_SIZE]),
        )
    # Marker object: an EMPTY note writes zero chunk objects, which would
    # be indistinguishable from a deleted blob. The manifest's existence
    # is the "this version exists" signal (fs backend gets this free from
    # the empty version dir).
    from io import BytesIO

    _s3().put_object(
        _bucket(),
        f"{ref}/manifest",
        BytesIO(b""),
        0,
        content_type="application/octet-stream",
    )
    return ref


def discard_blob(staged) -> None:
    # Nothing was uploaded during stage — nothing to clean up.
    pass


def write_blob(note_id: str, version: int, data: bytes) -> str:
    return publish_blob(stage_blob(note_id, version, data), note_id, version)


def read_blob_ref(ref: str) -> bytes:
    parts = []
    for key in sorted(_iter_chunks(ref)):
        resp = _s3().get_object(_bucket(), key)
        try:
            parts.append(store._decode_chunk(resp.read()))
        finally:
            resp.close()
            resp.release_conn()
    if not parts:
        # Parity with the fs backend: missing blob -> error (get_note maps
        # it to 404), but an existing EMPTY version is valid content.
        try:
            _s3().stat_object(_bucket(), f"{ref}/manifest")
        except Exception:
            raise FileNotFoundError(ref)
        return b""
    return b"".join(parts)


def read_blob_range(ref: str, offset: int, length: int) -> bytes:
    return read_blob_ref(ref)[offset : offset + length]


def delete_blobs(note_id: str) -> None:
    # Per-object deletes — note blobs are modest in count (chunks per
    # version), so batching isn't worth the extra API surface.
    for obj in _s3().list_objects(_bucket(), f"{note_id}/", recursive=True):
        _s3().remove_object(_bucket(), obj.object_name)


def list_versions(note_id: str) -> list[int]:
    # Non-recursive listing returns common prefixes ("dirs") for v{n}/.
    versions = set()
    for obj in _s3().list_objects(_bucket(), f"{note_id}/", recursive=False):
        name = obj.object_name.rstrip("/").rsplit("/", 1)[-1]
        if m := store._VERSION_RE.fullmatch(name):
            versions.add(int(m.group(1)))
    return sorted(versions)
