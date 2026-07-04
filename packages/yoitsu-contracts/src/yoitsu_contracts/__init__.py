"""Shared contracts for Yoitsu components.

Import concrete submodules directly, for example:

- `yoitsu_contracts.client`
- `yoitsu_contracts.config`
- `yoitsu_contracts.events`
- `yoitsu_contracts.conditions`
- `yoitsu_contracts.role_metadata`

⚠️ **DEPRECATED modules** (per ADR-0015):
- `yoitsu_contracts.artifact` — Use URI strings in events instead
- `yoitsu_contracts.artifact_backend` — Use git directly for code-like artifacts
- `yoitsu_contracts.local_fs_backend` — Bundle repo provides storage

See ADR-0015 for the new model.
"""

from .role_metadata import RoleMetadata, RoleMetadataReader
from .artifact import ArtifactRef, ArtifactBinding
from .artifact_backend import (
    ArtifactStoreError,
    ArtifactNotFoundError,
    ArtifactValidationError,
)
from .local_fs_backend import LocalFSBackend
# ADR-0015/ADR-0016/ADR-0017: New types for bundle, capability, and analyzer version
from .config import BundleSource, TargetSource, FinalizeResult, EventData, AnalyzerVersion
from .events import SupervisorJobFailedData
__all__ = [
    "RoleMetadata",
    "RoleMetadataReader",
    "ArtifactRef",
    "ArtifactBinding",
    "ArtifactStoreError",
    "ArtifactNotFoundError",
    "ArtifactValidationError",
    "LocalFSBackend",
    # ADR-0015/ADR-0016/ADR-0017
    "BundleSource",
    "TargetSource",
    "FinalizeResult",
    "EventData",
    "AnalyzerVersion",
    "SupervisorJobFailedData",
]
