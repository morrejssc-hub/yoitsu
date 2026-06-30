"""Observation event types for self-optimization governance (ADR-0010).

Per ADR-0010: structured observation signals, not AI-generated summaries.
These events carry structured data with causal chain (task_id, job_id, role)
for optimization tasks to trace problems to their source.
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, Field

from .events import BaseEvent

# Import for type hint only
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .config import AnalyzerVersion


class ObservationBudgetVarianceData(BaseModel):
    """Emitted after job completion: planner's estimate vs actual spend.

    Per ADR-0010 Decision 5: budget prediction accuracy is a proxy for
    system modeling fidelity. variance_ratio enables normalized comparison.

    variance_ratio = (actual_cost - estimated_budget) / estimated_budget
    - positive: underestimate (actual > estimated)
    - negative: overestimate (actual < estimated)
    - near zero: accurate prediction
    """

    task_id: str
    job_id: str
    role: str
    bundle: str = ""  # Bundle MVP: inherit from job
    estimated_budget: float
    actual_cost: float
    variance_ratio: float
    analyzer_version: dict = Field(default_factory=dict)  # ADR-0017: three-party SHA


class ObservationPreparationFailureData(BaseModel):
    """Emitted when preparation function fails.

    Per ADR-0009 Issue 2: preparation failure marks job as failed immediately.
    This event provides visibility for optimization.
    """

    task_id: str
    job_id: str
    role: str
    bundle: str = ""  # Bundle MVP: inherit from job
    error_type: str
    error_message: str


class ObservationToolRetryData(BaseModel):
    """Emitted when tool call fails and is retried.

    Per ADR-0010 Decision 1: tool retry patterns indicate reliability issues.
    failure_pattern enables aggregation queries like "retry rate by pattern".
    """

    task_id: str
    job_id: str
    role: str
    bundle: str = ""  # Bundle MVP: inherit from job
    tool: str
    failure_pattern: str
    retry_count: int


# Event type namespace constants (per ADR-0010 Decision 1)
OBSERVATION_BUDGET_VARIANCE = "observation.budget_variance"
OBSERVATION_PREPARATION_FAILURE = "observation.preparation_failure"
OBSERVATION_TOOL_RETRY = "observation.tool_retry"

# New event types for Factorio Tool Evolution MVP
OBSERVATION_TOOL_REPETITION = "observation.tool_repetition"
OBSERVATION_CONTEXT_LATE_LOOKUP = "observation.context_late_lookup"

# ADR-0017: observation.consumed for idempotent trigger
OBSERVATION_CONSUMED = "observation.consumed"


class ObservationToolRepetitionEvent(BaseEvent):
    """Emitted when a tool was called many times with similar args in one job.
    
    Per Factorio Tool Evolution MVP: This signal indicates an abstraction opportunity.
    When a worker repeatedly calls the same tool with similar arguments, an optimizer
    can propose creating a higher-level script to encapsulate the pattern.
    
    This is a BaseEvent subclass for use with EventGateway.emit().
    All fields are primitives (no nested dict/list) for easier aggregation queries.
    """
    event_type: ClassVar[str] = OBSERVATION_TOOL_REPETITION
    
    role: str = ""
    bundle: str = ""
    tool_name: str = ""
    call_count: int = 0
    arg_pattern: str = ""  # String summary like "grid_5x2"
    similarity: float = 0.0  # 0.0-1.0
    # ADR-0017: analyzer version (flattened for aggregation queries)
    analyzer_version_bundle_sha: str = ""
    analyzer_version_trenni_sha: str = ""
    analyzer_version_palimpsest_sha: str = ""


class ObservationContextLateLookupEvent(BaseEvent):
    """Emitted when a job repeatedly queried data that could be in context.
    
    Per Factorio Tool Evolution MVP: This signal indicates context expansion opportunity.
    When a job repeatedly queries the same kind of data via tools, an optimizer
    can propose adding that data to the context provider.
    
    This is a BaseEvent subclass for use with EventGateway.emit().
    All fields are primitives for easier aggregation queries.
    """
    event_type: ClassVar[str] = OBSERVATION_CONTEXT_LATE_LOOKUP
    
    role: str = ""
    bundle: str = ""  # Bundle MVP: inherit from job
    tool_name: str = ""
    call_count: int = 0
    query_kind: str = ""  # String summary


class ObservationConsumedData(BaseModel):
    """Emitted after observation batch triggers a Review Task.
    
    Per ADR-0017 §2h: observation.consumed is the causal record of trigger.
    
    Flow: create Review Task first -> emit observation.consumed
    If emit fails, replay can recreate Task by checking triggered_by.
    
    Attributes:
        batch_members: List of observation event IDs that triggered this
        trigger_task_id: The Review Task's task_id
        bundle: Bundle where observations came from
        metric_type: Type of observation (e.g., "tool_retry")
    """
    batch_members: list[str]  # Event IDs of observations that triggered
    trigger_task_id: str  # Review Task's task_id
    bundle: str = ""
    metric_type: str = ""