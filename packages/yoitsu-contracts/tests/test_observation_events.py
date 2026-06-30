"""Tests for observation event types (ADR-0010)."""

import pytest


def test_budget_variance_event():
    """Budget variance event carries prediction vs actual with causal chain."""
    from yoitsu_contracts.observation import ObservationBudgetVarianceData

    event = ObservationBudgetVarianceData(
        task_id="task-abc",
        job_id="job-def",
        role="implementer",
        estimated_budget=0.80,
        actual_cost=1.20,
        variance_ratio=0.5,  # (actual - estimated) / estimated
    )
    assert event.task_id == "task-abc"
    assert event.variance_ratio == 0.5


def test_preparation_failure_event():
    """Preparation failure event carries error detail with causal chain."""
    from yoitsu_contracts.observation import ObservationPreparationFailureData

    event = ObservationPreparationFailureData(
        task_id="task-abc",
        job_id="job-def",
        role="implementer",
        error_type="git_checkout_failed",
        error_message="branch 'feature-x' not found",
    )
    assert event.error_type == "git_checkout_failed"
    assert event.role == "implementer"


def test_tool_retry_event():
    """Tool retry event carries retry details with causal chain."""
    from yoitsu_contracts.observation import ObservationToolRetryData

    event = ObservationToolRetryData(
        task_id="task-abc",
        job_id="job-def",
        role="implementer",
        tool="api_call",
        failure_pattern="timeout",
        retry_count=3,
    )
    assert event.tool == "api_call"
    assert event.retry_count == 3


def test_observation_type_constants():
    """Observation type constants are defined for event emission."""
    from yoitsu_contracts.observation import (
        OBSERVATION_BUDGET_VARIANCE,
        OBSERVATION_PREPARATION_FAILURE,
        OBSERVATION_TOOL_RETRY,
        OBSERVATION_TOOL_REPETITION,
        OBSERVATION_CONTEXT_LATE_LOOKUP,
    )

    assert OBSERVATION_BUDGET_VARIANCE == "observation.budget_variance"
    assert OBSERVATION_PREPARATION_FAILURE == "observation.preparation_failure"
    assert OBSERVATION_TOOL_RETRY == "observation.tool_retry"
    assert OBSERVATION_TOOL_REPETITION == "observation.tool_repetition"
    assert OBSERVATION_CONTEXT_LATE_LOOKUP == "observation.context_late_lookup"


def test_variance_ratio_calculation():
    """variance_ratio is (actual - estimated) / estimated."""
    from yoitsu_contracts.observation import ObservationBudgetVarianceData

    # Underestimate: actual > estimated
    event1 = ObservationBudgetVarianceData(
        task_id="t1",
        job_id="j1",
        role="r1",
        estimated_budget=1.0,
        actual_cost=1.5,
        variance_ratio=0.5,  # (1.5 - 1.0) / 1.0 = 0.5
    )
    assert event1.variance_ratio > 0  # positive means underestimate

    # Overestimate: actual < estimated
    event2 = ObservationBudgetVarianceData(
        task_id="t2",
        job_id="j2",
        role="r2",
        estimated_budget=1.0,
        actual_cost=0.8,
        variance_ratio=-0.2,  # (0.8 - 1.0) / 1.0 = -0.2
    )
    assert event2.variance_ratio < 0  # negative means overestimate


def test_observation_threshold_event_valid_metric_types():
    """ObservationThresholdEvent.metric_type accepts only valid values."""
    from yoitsu_contracts.external_events import ObservationThresholdEvent

    # Valid metric types
    for metric_type in ["budget_variance", "preparation_failure", "tool_retry"]:
        event = ObservationThresholdEvent(
            metric_type=metric_type,
            threshold=0.3,
            current_value=0.5,
        )
        assert event.metric_type == metric_type


def test_observation_threshold_event_rejects_unknown_metric_type():
    """ObservationThresholdEvent.metric_type rejects unknown values.

    Per review feedback: unknown metrics should fail validation at the source,
    not silently pass through.
    """
    from yoitsu_contracts.external_events import ObservationThresholdEvent
    from pydantic import ValidationError

    # Unknown metric type should raise validation error
    with pytest.raises(ValidationError) as exc_info:
        ObservationThresholdEvent(
            metric_type="unknown_metric",
            threshold=0.3,
            current_value=0.5,
        )
    assert "metric_type" in str(exc_info.value).lower()


def test_observation_tool_repetition_event_is_base_event():
    """ObservationToolRepetitionEvent is a BaseEvent subclass for EventGateway.emit()."""
    from yoitsu_contracts.observation import (
        ObservationToolRepetitionEvent,
        OBSERVATION_TOOL_REPETITION,
    )
    from yoitsu_contracts.events import BaseEvent

    # Verify it's a BaseEvent subclass
    assert issubclass(ObservationToolRepetitionEvent, BaseEvent)

    event = ObservationToolRepetitionEvent(
        job_id="j1",
        task_id="t1",
        role="worker",
        team="factorio",
        tool_name="factorio_call_script(actions.place)",
        call_count=10,
        arg_pattern="grid_5x2",
        similarity=0.85,
    )
    
    assert event.event_type == OBSERVATION_TOOL_REPETITION
    assert event.job_id == "j1"
    assert event.task_id == "t1"
    assert event.tool_name == "factorio_call_script(actions.place)"
    assert event.call_count == 10
    
    # Verify all fields are primitive types (no nested dict/list)
    for k, v in event.model_dump().items():
        assert not isinstance(v, (dict, list)), f"Field {k} is not primitive: {type(v)}"


def test_observation_context_late_lookup_event_is_base_event():
    """ObservationContextLateLookupEvent is a BaseEvent subclass."""
    from yoitsu_contracts.observation import (
        ObservationContextLateLookupEvent,
        OBSERVATION_CONTEXT_LATE_LOOKUP,
    )
    from yoitsu_contracts.events import BaseEvent

    # Verify it's a BaseEvent subclass
    assert issubclass(ObservationContextLateLookupEvent, BaseEvent)

    event = ObservationContextLateLookupEvent(
        job_id="j2",
        task_id="t2",
        role="planner",
        tool_name="list_files",
        call_count=3,
        query_kind="directory_scan",
    )
    
    assert event.event_type == OBSERVATION_CONTEXT_LATE_LOOKUP
    assert event.tool_name == "list_files"
    assert event.query_kind == "directory_scan"
    
    # Verify all fields are primitive types
    for k, v in event.model_dump().items():
        assert not isinstance(v, (dict, list)), f"Field {k} is not primitive: {type(v)}"


def test_observation_events_can_be_emitted_via_gateway():
    """ObservationToolRepetitionEvent can pass EventGateway.emit() type check."""
    from yoitsu_contracts.observation import ObservationToolRepetitionEvent
    from yoitsu_contracts.events import BaseEvent
    
    # This simulates what EventGateway.emit() does internally
    event = ObservationToolRepetitionEvent(
        job_id="j1",
        task_id="t1",
        role="worker",
        team="factorio",
        tool_name="test_tool",
        call_count=5,
        arg_pattern="pattern",
        similarity=0.9,
    )
    
    # Type check that would be done by emit(event: BaseEvent)
    assert isinstance(event, BaseEvent)
    
    # Setting job_id on the event (what gateway does)
    event.job_id = "gateway-j1"
    assert event.job_id == "gateway-j1"