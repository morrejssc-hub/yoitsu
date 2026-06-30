"""ArtifactBackend Protocol and exceptions for ADR-0013.

⚠️ **DEPRECATED per ADR-0015**: This module is being phased out.

The independent Artifact Store concept has been replaced by:
- Git as the native backend for code-like artifacts (bundle repo)
- URI references in events (git+ssh://, file://, https://)

ArtifactBackend/LocalFSBackend will remain for backward compatibility during migration.
New code should use git directly for code-like artifacts.

See ADR-0015 (Bundle-as-Repo) for the new model.

This module defines:
- ArtifactBackend Protocol: abstract interface for artifact storage
- Exception hierarchy: ArtifactStoreError and subclasses

Backend implementations (LocalFSBackend, etc.) are in separate modules.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, Sequence

from .artifact import ArtifactRef


class ArtifactStoreError(Exception):
    """Base exception for all artifact store errors."""

    pass


class ArtifactNotFoundError(ArtifactStoreError):
    """Raised when an artifact ref cannot be found in the store."""

    def __init__(self, digest: str, object_kind: str):
        super().__init__(f"Artifact not found: {object_kind} with digest {digest}")
        self.digest = digest
        self.object_kind = object_kind


class ArtifactValidationError(ArtifactStoreError):
    """Raised when artifact data doesn't match its ref (digest/size mismatch)."""

    def __init__(self, message: str):
        super().__init__(message)


class ArtifactBackend(Protocol):
    """Protocol for artifact storage backends.

    Implementations must provide content-addressed storage for blobs
    (byte sequences) and trees (directory snapshots).

    All implementations must ensure:
    - Same content produces same ArtifactRef (content addressing)
    - Atomic writes (write to temp, then rename)
    - Concurrent writes safe (identical content = same path)
    """

    def store_blob(self, data: bytes) -> ArtifactRef:
        """Store a blob and return its content-addressed ref.

        Args:
            data: Byte sequence to store.

        Returns:
            ArtifactRef with object_kind="blob", digest, size_bytes.

        Raises:
            ArtifactStoreError: If storage fails.
        """
        ...

    def store_tree(
        self,
        path: Path,
        *,
        exclude: Sequence[str] = (),
    ) -> ArtifactRef:
        """Store a directory tree and return its content-addressed ref.

        The tree is serialized as a canonical tar archive per ADR-0013 D4:
        - Entries sorted lexicographically by full path
        - Timestamps set to Unix epoch (0)
        - uid/gid set to 0
        - Permission bits: directories 0755, executable files 0755,
          non-executable files 0644
        - Symlinks preserved (target stored, not resolved)
        - No extended headers, no device nodes

        Args:
            path: Directory path to store.
            exclude: Exact names to exclude (files or directories).

        Returns:
            ArtifactRef with object_kind="tree", digest, size_bytes.

        Raises:
            ArtifactStoreError: If storage fails.
            FileNotFoundError: If path doesn't exist.
        """
        ...

    def retrieve_blob(self, ref: ArtifactRef) -> bytes:
        """Retrieve blob content by ref.

        Args:
            ref: ArtifactRef pointing to stored blob.

        Returns:
            Original byte sequence.

        Raises:
            ArtifactNotFoundError: If blob doesn't exist.
            ArtifactValidationError: If ref doesn't match stored data.
        """
        ...

    def materialize_tree(self, ref: ArtifactRef, target: Path) -> None:
        """Materialize a stored tree to a local directory.

        Args:
            ref: ArtifactRef pointing to stored tree.
            target: Directory path to extract tree into.

        Raises:
            ArtifactNotFoundError: If tree doesn't exist.
            ArtifactValidationError: If ref doesn't match stored data.
        """
        ...

    def exists(self, ref: ArtifactRef) -> bool:
        """Check if an artifact exists in the store.

        Args:
            ref: ArtifactRef to check.

        Returns:
            True if artifact exists, False otherwise.
        """
        ...