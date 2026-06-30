"""Artifact models for ADR-0013.

⚠️ **DEPRECATED per ADR-0015**: This module is being phased out.

The independent Artifact Store concept has been replaced by:
- Git as the native backend for code-like artifacts (bundle repo)
- URI references in events (git+ssh://, file://, https://)

ArtifactRef/ArtifactBinding will remain for backward compatibility during migration.
New code should use URI strings directly in events.

See ADR-0015 (Bundle-as-Repo) for the new model.

This module defines the artifact contract surface:
- ArtifactRef: physical identifier for stored content
- ArtifactBinding: pairs a ref with a semantic role

These models are intentionally minimal. They carry no backend logic,
no helper methods beyond validation/serialization, and no semantic
interpretation of what artifacts represent.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ArtifactRef(BaseModel):
    """Physical identifier for content in an artifact store.

    ArtifactRef is content-addressed: the same content produces the same ref.
    It carries no semantic information about what the content represents.

    Attributes:
        store_id: Backend-assigned identifier (e.g., content-addressed path).
        object_kind: Type of stored object. First version supports "blob" and "tree".
        digest: Content hash with algorithm prefix (e.g., "sha256:<hex>").
        size_bytes: Size of the stored content in bytes (must be >= 0).
        encoding: Optional encoding (e.g., "raw", "gzip"). Empty string means raw.
    """

    store_id: str = Field(min_length=1)
    object_kind: Literal["blob", "tree"]
    digest: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    encoding: str = ""


class ArtifactBinding(BaseModel):
    """Pairs an ArtifactRef with a semantic role.

    ArtifactBinding is the unit that appears in event payloads and job
    configurations. It gives meaning to an artifact ref in a specific context.

    Attributes:
        ref: The artifact being referenced.
        relation: Semantic role of this artifact (e.g., "output", "log").
        path: Optional path within the artifact (for tree artifacts).
        metadata: Optional additional metadata about this binding.
    """

    ref: ArtifactRef
    relation: str = Field(min_length=1)
    path: str = ""
    metadata: dict = Field(default_factory=dict)