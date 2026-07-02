"""Key-addressed KV backend for semantic memoization.

This module provides:
- KvBackend Protocol: abstract key-addressed interface (distinct from
  the hash-addressed ArtifactBackend)
- LocalFsKvBackend: local-filesystem implementation suitable for v1 scale
  (used for per-job workspace-local cache)
- VersionedLocalFsKvBackend: shared-root backend that appends a version
  record per put() call (flush_seq + writer_id + ts_ns) while exposing
  the same scalar-overwrite facade to callers.  Version history is
  backend-internal and NOT visible to agents.

Design notes:
- put/get/exists/list_keys — minimal surface, overwrite semantics on put
- Keys are arbitrary strings; stored as sha256(key)-named files paired
  with a JSON header that records the original key (so list_keys works)
- One entry per file: header line (JSON) + raw value bytes separated by
  a newline sentinel b'\\n'
- Thread-safety: atomic write via NamedTemporaryFile + rename; concurrent
  reads are safe because the rename is POSIX-atomic on local filesystems
- VersionedLocalFsKvBackend: version records are stored as sidecar files
  named <sha256(key)>.v<flush_seq> alongside the primary entry file.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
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
            if not entry.is_file():
                continue
            # Skip temp write files (.tmp / .vtmp) and version sidecar files
            # (version sidecars have a '.' in the stem: <hex64>.v<int>)
            name = entry.name
            if name.endswith(".tmp") or name.endswith(".vtmp"):
                continue
            if "." in name:
                # Version sidecar: <sha256hex>.v<flush_seq>
                continue
            try:
                raw = entry.read_bytes()
                original_key, _ = self._decode(raw)
            except Exception:
                continue
            if original_key and original_key.startswith(prefix):
                keys.append(original_key)
        return sorted(keys)


# ---------------------------------------------------------------------------
# Versioned shared-root backend (§11.2)
# ---------------------------------------------------------------------------


class VersionedLocalFsKvBackend(LocalFsKvBackend):
    """Shared-root KV backend with per-put version records (§11.2).

    Extends LocalFsKvBackend with version tracking:
    - put() writes the primary entry (overwrite, same as LocalFsKvBackend)
      AND appends a version sidecar file per call.
    - Agent-visible facade is identical to LocalFsKvBackend (scalar-overwrite).
    - Version records are backend-internal; NOT exposed to agents (§11.6).

    Version sidecar layout::

        <kv_root>/
          <sha256(key)>              # primary entry (overwrite)
          <sha256(key)>.v<flush_seq> # version sidecar (JSON, append-only)

    Version sidecar format (JSON)::

        {
          "key": "<original key>",
          "value_sha256": "<sha256(value)>",
          "flush_seq": <monotonic int>,
          "writer_id": "<writer scriptio / job id>",
          "ts_ns": <unix nanoseconds>
        }

    flush_seq is determined by the caller (KvCapability.finalize passes it).
    writer_id is optional metadata from the caller.
    """

    def __init__(
        self,
        kv_root: str | Path,
        *,
        flush_seq: int = 0,
        writer_id: str = "",
    ) -> None:
        super().__init__(kv_root)
        self._flush_seq = flush_seq
        self._writer_id = writer_id

    def set_flush_context(self, flush_seq: int, writer_id: str) -> None:
        """Update the flush context before a batch of put() calls during flush."""
        self._flush_seq = flush_seq
        self._writer_id = writer_id

    def _version_filename(self, key: str, flush_seq: int) -> Path:
        hex_digest = hashlib.sha256(key.encode()).hexdigest()
        return self._root / f"{hex_digest}.v{flush_seq}"

    def put(self, key: str, value: bytes) -> None:
        # Write primary entry (overwrite semantics, POSIX-atomic)
        super().put(key, value)
        # Append version sidecar (never overwrite; unique per flush_seq)
        version_record = {
            "key": key,
            "value_sha256": hashlib.sha256(value).hexdigest(),
            "flush_seq": self._flush_seq,
            "writer_id": self._writer_id,
            "ts_ns": time.time_ns(),
        }
        version_path = self._version_filename(key, self._flush_seq)
        encoded = json.dumps(version_record).encode()
        with tempfile.NamedTemporaryFile(
            dir=self._root, delete=False, suffix=".vtmp"
        ) as tmp:
            tmp.write(encoded)
            tmp_path = Path(tmp.name)
        tmp_path.replace(version_path)

    def list_version_records(self, key: str) -> list[dict]:
        """Return all version sidecar records for *key*, sorted by flush_seq.

        This is a backend-internal method; agents never call it.
        """
        hex_digest = hashlib.sha256(key.encode()).hexdigest()
        records: list[dict] = []
        for entry in self._root.iterdir():
            name = entry.name
            # Version sidecars match: <hex_digest>.v<int>
            if not name.startswith(hex_digest + ".v"):
                continue
            if not entry.is_file():
                continue
            try:
                records.append(json.loads(entry.read_bytes().decode()))
            except Exception:
                continue
        records.sort(key=lambda r: r.get("flush_seq", 0))
        return records
