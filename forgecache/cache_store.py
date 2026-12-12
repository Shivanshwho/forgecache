import hashlib
import json
import os
import time
from typing import Optional
from uuid import uuid4


class ArtifactCache:
    """Lock-free atomic checksummed filesystem artifact cache."""

    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir
        os.makedirs(self.cache_dir, exist_ok=True)

    def _entry_path(self, key: str) -> str:
        return os.path.join(self.cache_dir, f"{key}.json")

    def _sha256(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _read_json(self, path: str) -> Optional[dict]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def _restore_file(self, dest_file: str, raw: str) -> None:
        json.loads(raw)
        os.makedirs(os.path.dirname(dest_file), exist_ok=True)
        with open(dest_file, "w", encoding="utf-8") as f:
            f.write(raw)

    def _write_chunks(self, path: str, text: str, slow_flush: bool) -> None:
        mid = max(1, len(text) // 2)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text[:mid])
            f.flush()
            if slow_flush:
                time.sleep(0.03)
            f.write(text[mid:])
            f.flush()
            os.fsync(f.fileno())

    def lookup(self, key: str, dest_file: str) -> Optional[str]:
        bundle = self._read_json(self._entry_path(key))
        if bundle is None:
            return None
        if self._sha256(bundle["payload"]) != bundle["sha256"]:
            raise ValueError(f"Corrupt cache entry for key {key}")
        self._restore_file(dest_file, bundle["payload"])
        return str(bundle["output_hash"])

    def store(self, key: str, src_file: str, output_hash: str, slow_flush: bool = False) -> None:
        with open(src_file, "r", encoding="utf-8") as f:
            data = f.read()
        meta = {
            "key": key,
            "output_hash": output_hash,
            "sha256": self._sha256(data),
            "payload": data,
        }
        path = self._entry_path(key)
        tmp = f"{path}.{uuid4()}.tmp"
        self._write_chunks(tmp, json.dumps(meta), slow_flush)
        os.replace(tmp, path)
