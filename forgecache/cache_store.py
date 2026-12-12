import hashlib
import json
import os
import time
from typing import Optional


class ArtifactCache:
    """Shared filesystem artifact cache (v0.1 baseline implementation)."""

    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir
        os.makedirs(self.cache_dir, exist_ok=True)

    def _entry_path(self, key: str) -> str:
        return os.path.join(self.cache_dir, key)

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
        entry_dir = self._entry_path(key)
        meta = self._read_json(os.path.join(entry_dir, "meta.json"))
        art_path = os.path.join(entry_dir, "artifact.json")
        if meta is None or not os.path.exists(art_path):
            return None
        with open(art_path, "r", encoding="utf-8") as f:
            raw = f.read()
        self._restore_file(dest_file, raw)
        return str(meta["output_hash"])

    def store(self, key: str, src_file: str, output_hash: str, slow_flush: bool = False) -> None:
        entry_dir = self._entry_path(key)
        os.makedirs(entry_dir, exist_ok=True)
        with open(src_file, "r", encoding="utf-8") as f:
            data = f.read()
        meta = {"key": key, "output_hash": output_hash, "sha256": self._sha256(data)}
        with open(os.path.join(entry_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f)
        self._write_chunks(os.path.join(entry_dir, "artifact.json"), data, slow_flush)
