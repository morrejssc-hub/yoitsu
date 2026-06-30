"""Key-addressed KV backend for semantic memoization.

This module provides:
- KvBackend Protocol: abstract key-addressed interface (distinct from
  the hash-addressed ArtifactBackend)
- LocalFsKvBackend: local-filesystem implementation suitable for v1 scale

Design notes:
- put/get/exists/list_keys — minimal surface, overwrite semantics on put
- Keys are arbitrary strings; stored as sha256(key)-named files paired
  with a JSON header that records the original key (so list_keys works)
- One entry per file: header line (JSON) + raw value bytes separated by
  a newline sentinel b'\\n'
- Thread-safety: atomic write via NamedTemporaryFile + rename; concurrent
  reads are safe because the rename is POSIX-atomic on local filesystems
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class KvBackend(Protocol):
    """Protocol for key-addressed KV storage.

    Implementations must support overwrite semantics: a second put()
    for the same key replaces the value stored by the first put().
    """

    def put(self, key: str, value: bytes) -> None:
        """Store *value* under *key*, overwriting any prior value."""
        ...

    def get(self, key: str) -> bytes | None:
        """Return the value for *key*, or None on a cache miss."""
        ...

    def exists(self, key: str) -> bool:
        """Return True iff *key* is present."""
        ...

    def list_keys(self, prefix: str = "") -> list[str]:
        """Return all stored keys whose text starts with *prefix*.

        An empty prefix returns all keys.
        """
        ...


# ---------------------------------------------------------------------------
# Local-FS implementation
# ---------------------------------------------------------------------------

_SENTINEL = b"\x00KVVAL\x00"  # 8-byte separator between header and value


class LocalFsKvBackend:
    """Local filesystem KV backend.

    Layout::

        <kv_root>/
          <sha256(key)>   # one file per entry

    File format::

        <JSON line: {"k": "<original key>"}>\n<sentinel><raw value bytes>

    The sha256 of the key is used as the filename so that arbitrary key
    strings (including slashes, spaces, non-ASCII) map safely to filesystem
    entries.  The original key is embedded in the file so list_keys() can
    reconstruct it without an external index.
    """

    def __init__(self, kv_root: str | Path) -> None:
        self._root = Path(kv_root)
        self._root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _key_filename(self, key: str) -> Path:
        hex_digest = hashlib.sha256(key.encode()).hexdigest()
        return self._root / hex_digest

    def _encode(self, key: str, value: bytes) -> bytes:
        header = json.dumps({"k": key}).encode() + b"\n"
        return header + _SENTINEL + value

    def _decode(self, raw: bytes) -> tuple[str, bytes]:
        sep_pos = raw.find(b"\n" + _SENTINEL)
        if sep_pos == -1:
            # Malformed entry — return empty key+value rather than raising so
            # that a partially-written file does not crash list_keys.
            return "", b""
        header_bytes = raw[:sep_pos]
        value = raw[sep_pos + 1 + len(_SENTINEL):]
        header = json.loads(header_bytes.decode())
        return header["k"], value

    # ------------------------------------------------------------------
    # KvBackend implementation
    # ------------------------------------------------------------------

    def put(self, key: str, value: bytes) -> None:
        target = self._key_filename(key)
        encoded = self._encode(key, value)
        # Atomic write: temp file in same directory, then rename
        with tempfile.NamedTemporaryFile(
            dir=self._root, delete=False, suffix=".tmp"
        ) as tmp:
            tmp.write(encoded)
            tmp_path = Path(tmp.name)
        tmp_path.replace(target)  # POSIX-atomic

    def get(self, key: str) -> bytes | None:
        path = self._key_filename(key)
        if not path.exists():
            return None
        raw = path.read_bytes()
        _, value = self._decode(raw)
        return value

    def exists(self, key: str) -> bool:
        return self._key_filename(key).exists()

    def list_keys(self, prefix: str = "") -> list[str]:
        keys: list[str] = []
        for entry in self._root.iterdir():
            if entry.suffix == ".tmp" or not entry.is_file():
                continue
            try:
                raw = entry.read_bytes()
                original_key, _ = self._decode(raw)
            except Exception:
                continue
            if original_key and original_key.startswith(prefix):
                keys.append(original_key)
        return sorted(keys)
