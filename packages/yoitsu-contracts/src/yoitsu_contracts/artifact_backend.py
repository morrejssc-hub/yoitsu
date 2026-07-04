"""Artifact store exception hierarchy for ADR-0013.

⚠️ **DEPRECATED per ADR-0015**: This module is being phased out.

The independent Artifact Store concept has been replaced by:
- Git as the native backend for code-like artifacts (bundle repo)
- URI references in events (git+ssh://, file://, https://)

LocalFSBackend will remain for backward compatibility during migration.
New code should use git directly for code-like artifacts.

See ADR-0015 (Bundle-as-Repo) for the new model.

This module defines:
- Exception hierarchy: ArtifactStoreError and subclasses

Backend implementations (LocalFSBackend, etc.) are in separate modules.
"""

from __future__ import annotations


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