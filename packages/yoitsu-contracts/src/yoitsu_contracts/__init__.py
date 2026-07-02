"""Shared contracts for Yoitsu components.

Import concrete submodules directly, for example:

- `yoitsu_contracts.client`
- `yoitsu_contracts.config`
- `yoitsu_contracts.events`
- `yoitsu_contracts.conditions`
- `yoitsu_contracts.role_metadata`
- `yoitsu_contracts.observation`
- `yoitsu_contracts.review_proposal`

⚠️ **DEPRECATED modules** (per ADR-0015):
- `yoitsu_contracts.artifact` — Use URI strings in events instead
- `yoitsu_contracts.artifact_backend` — Use git directly for code-like artifacts
- `yoitsu_contracts.local_fs_backend` — Bundle repo provides storage

See ADR-0015 for the new model.
"""

from .role_metadata import RoleMetadata, RoleMetadataReader
from .observation import (
    ObservationBudgetVarianceData,
    ObservationPreparationFailureData,
    ObservationToolRetryData,
    ObservationToolRepetitionEvent,
    ObservationContextLateLookupEvent,
    ObservationConsumedData,
    OBSERVATION_BUDGET_VARIANCE,
    OBSERVATION_PREPARATION_FAILURE,
    OBSERVATION_TOOL_RETRY,
    OBSERVATION_TOOL_REPETITION,
    OBSERVATION_CONTEXT_LATE_LOOKUP,
    OBSERVATION_CONSUMED,
)
from .artifact import ArtifactRef, ArtifactBinding
from .artifact_backend import (
    ArtifactBackend,
    ArtifactStoreError,
    ArtifactNotFoundError,
    ArtifactValidationError,
)
from .local_fs_backend import LocalFSBackend
from .review_proposal import (
    ReviewProposal,
    ProblemClassification,
    EvidenceEvent,
    ExecutableProposal,
    TaskTemplate,
    ProblemCategory,
    SeverityLevel,
    ActionType,
)
# ADR-0015/ADR-0016/ADR-0017: New types for bundle, capability, and analyzer version
from .config import BundleSource, TargetSource, FinalizeResult, EventData, AnalyzerVersion
from .config import ControlPlaneContext, HostPathView, ContainerPathView
from .events import SupervisorJobFailedData
from .kv_backend import KvBackend, LocalFsKvBackend, VersionedLocalFsKvBackend

__all__ = [
    "RoleMetadata",
    "RoleMetadataReader",
    "ObservationBudgetVarianceData",
    "ObservationPreparationFailureData",
    "ObservationToolRetryData",
    "ObservationToolRepetitionEvent",
    "ObservationContextLateLookupEvent",
    "ObservationConsumedData",
    "OBSERVATION_BUDGET_VARIANCE",
    "OBSERVATION_PREPARATION_FAILURE",
    "OBSERVATION_TOOL_RETRY",
    "OBSERVATION_TOOL_REPETITION",
    "OBSERVATION_CONTEXT_LATE_LOOKUP",
    "OBSERVATION_CONSUMED",
    "ArtifactRef",
    "ArtifactBinding",
    "ArtifactBackend",
    "ArtifactStoreError",
    "ArtifactNotFoundError",
    "ArtifactValidationError",
    "LocalFSBackend",
    "ReviewProposal",
    "ProblemClassification",
    "EvidenceEvent",
    "ExecutableProposal",
    "TaskTemplate",
    "ProblemCategory",
    "SeverityLevel",
    "ActionType",
    # ADR-0015/ADR-0016/ADR-0017
    "BundleSource",
    "TargetSource",
    "FinalizeResult",
    "EventData",
    "ControlPlaneContext",
    "HostPathView",
    "ContainerPathView",
    "AnalyzerVersion",
    "SupervisorJobFailedData",
    # KV backend
    "KvBackend",
    "LocalFsKvBackend",
    "VersionedLocalFsKvBackend",
]
