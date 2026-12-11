from collections import OrderedDict


class BlobCache:
    # Tiny in-process LRU for blob bytes. Safe because blob files are
    # immutable: a cached entry keyed by blob_ref can never go stale — a
    # content update writes a new ref, which is simply a cache miss.
    def __init__(self, maxsize: int = 128):
        self._data: OrderedDict[str, bytes] = OrderedDict()
        self._maxsize = maxsize

    def get(self, key: str) -> bytes | None:
        if key not in self._data:
            return None
        self._data.move_to_end(key)
        return self._data[key]

    def put(self, key: str, value: bytes) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        if len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()


# Module-level singleton shared by all requests.
blob_cache = BlobCache()
