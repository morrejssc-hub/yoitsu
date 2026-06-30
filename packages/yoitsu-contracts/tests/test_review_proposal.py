"""Tests for ReviewProposal model and trigger conversion (ADR-0010)."""
from __future__ import annotations

import pytest

from yoitsu_contracts.review_proposal import (
    ReviewProposal,
    ProblemClassification,
    EvidenceEvent,
    ExecutableProposal,
    TaskTemplate,
    ProblemCategory,
    SeverityLevel,
    ActionType,
)
from yoitsu_contracts.external_events import (
    review_proposal_to_trigger,
    ObservationThresholdEvent,
    observation_threshold_to_trigger,
)


class TestReviewProposalModel:
    """Test ReviewProposal model validation."""

    def test_minimal_proposal(self):
        """Minimal valid proposal."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.BUDGET_ACCURACY,
                severity=SeverityLevel.LOW,
                summary="Minor budget variance",
            ),
            executable_proposal=ExecutableProposal(
                action_type=ActionType.ADJUST_BUDGET,
                description="Increase budget slightly",
                estimated_impact="Reduce variance by 5%",
            ),
        )
        assert proposal.problem_classification.category == ProblemCategory.BUDGET_ACCURACY
        assert proposal.evidence_events == []
        assert proposal.task_template.role == "implementer"

    def test_full_proposal(self):
        """Full proposal with all fields."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.PREPARATION_RELIABILITY,
                severity=SeverityLevel.HIGH,
                summary="Preparation failures for planner role",
            ),
            evidence_events=[
                EvidenceEvent(
                    event_type="observation.preparation_failure",
                    task_id="task-123",
                    job_id="job-456",
                    role="planner",
                    key_metric="error_type=clone_failed",
                    timestamp="2026-04-03T10:00:00Z",
                ),
            ],
            executable_proposal=ExecutableProposal(
                action_type=ActionType.FIX_PREPARATION,
                description="Fix clone timeout issue",
                estimated_impact="Eliminate 80% of prep failures",
                implementation_notes="Increase clone timeout from 30s to 60s",
            ),
            task_template=TaskTemplate(
                goal="Fix preparation clone timeout for planner",
                role="implementer",
                budget=0.5,
                repo="https://github.com/org/yoitsu",
                init_branch="main",
                params={"timeout": 60},
            ),
        )
        assert len(proposal.evidence_events) == 1
        assert proposal.task_template.budget == 0.5

    def test_to_trigger_data(self):
        """Convert proposal to trigger data."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.TOOL_RELIABILITY,
                severity=SeverityLevel.MEDIUM,
                summary="High tool retry rate",
            ),
            evidence_events=[
                EvidenceEvent(
                    event_type="observation.tool_retry",
                    role="default",
                    key_metric="retry_count=5",
                ),
            ],
            executable_proposal=ExecutableProposal(
                action_type=ActionType.IMPROVE_TOOL,
                description="Fix bash tool timeout",
                estimated_impact="Reduce retries by 50%",
            ),
            task_template=TaskTemplate(
                goal="Fix bash tool timeout handling",
                role="implementer",
                budget=0.3,
            ),
        )
        trigger = proposal.to_trigger_data()
        assert trigger["trigger_type"] == "review_proposal"
        assert trigger["role"] == "implementer"
        assert trigger["budget"] == 0.3
        assert trigger["params"]["problem_category"] == "tool_reliability"
        assert trigger["params"]["source_review"] is True

    def test_to_trigger_data_merges_task_template_params(self):
        """task_template.params are merged into trigger params."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.BUDGET_ACCURACY,
                severity=SeverityLevel.MEDIUM,
                summary="Budget variance issue",
            ),
            executable_proposal=ExecutableProposal(
                action_type=ActionType.ADJUST_BUDGET,
                description="Adjust budget",
                estimated_impact="Reduce variance",
            ),
            task_template=TaskTemplate(
                goal="Adjust planner budget",
                role="implementer",
                budget=0.5,
                params={
                    "target_role": "planner",
                    "adjustment_factor": 1.5,
                    "custom_key": "custom_value",
                },
            ),
        )
        trigger = proposal.to_trigger_data()
        # task_template.params should be merged
        assert trigger["params"]["target_role"] == "planner"
        assert trigger["params"]["adjustment_factor"] == 1.5
        assert trigger["params"]["custom_key"] == "custom_value"
        # Base params should still be present
        assert trigger["params"]["problem_category"] == "budget_accuracy"
        assert trigger["params"]["source_review"] is True

    def test_to_trigger_data_uses_task_template_team(self):
        """team from task_template is used, not hardcoded."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.BUDGET_ACCURACY,
                severity=SeverityLevel.LOW,
                summary="Test",
            ),
            executable_proposal=ExecutableProposal(
                action_type=ActionType.ADJUST_BUDGET,
                description="Test",
                estimated_impact="Test",
            ),
            task_template=TaskTemplate(
                goal="Test goal",
                bundle="factorio",
            ),
        )
        trigger = proposal.to_trigger_data()
        assert trigger["bundle"] == "factorio"  # Not hardcoded to empty

    def test_from_json_str_valid(self):
        """Parse valid JSON string."""
        json_str = """
        {
            "problem_classification": {
                "category": "budget_accuracy",
                "severity": "low",
                "summary": "Test"
            },
            "executable_proposal": {
                "action_type": "adjust_budget",
                "description": "Test",
                "estimated_impact": "Test"
            }
        }
        """
        proposal = ReviewProposal.from_json_str(json_str)
        assert proposal is not None
        assert proposal.problem_classification.summary == "Test"

    def test_from_json_str_invalid(self):
        """Parse invalid JSON string returns None."""
        proposal = ReviewProposal.from_json_str("not valid json")
        assert proposal is None

        proposal = ReviewProposal.from_json_str("{}")
        assert proposal is None  # Missing required fields

    def test_from_json_str_markdown_code_block(self):
        """Parse JSON from markdown code block (per reviewer.md output format)."""
        # This matches the format described in reviewer.md:
        # "Output the JSON at the END of your response, after your analysis"
        output = """Based on my analysis, the planner role shows consistent budget underestimation...

Here's my proposal:

```json
{
    "problem_classification": {
        "category": "budget_accuracy",
        "severity": "medium",
        "summary": "Planner underestimates budget"
    },
    "executable_proposal": {
        "action_type": "adjust_budget",
        "description": "Increase planner budget",
        "estimated_impact": "Reduce variance by 20%"
    }
}
```
"""
        proposal = ReviewProposal.from_json_str(output)
        assert proposal is not None
        assert proposal.problem_classification.summary == "Planner underestimates budget"

    def test_from_json_str_plain_code_block(self):
        """Parse JSON from plain code block (no json label)."""
        output = """Analysis text here.

```
{"problem_classification": {"category": "other", "severity": "low", "summary": "Test"}, "executable_proposal": {"action_type": "other", "description": "Test", "estimated_impact": "Test"}}
```
"""
        proposal = ReviewProposal.from_json_str(output)
        assert proposal is not None
        assert proposal.problem_classification.category == ProblemCategory.OTHER

    def test_from_json_str_embedded_in_text(self):
        """Parse JSON object found anywhere in text."""
        output = """Some analysis text. Here is the JSON: {"problem_classification": {"category": "budget_accuracy", "severity": "high", "summary": "Critical issue"}, "executable_proposal": {"action_type": "adjust_budget", "description": "Fix now", "estimated_impact": "Major improvement"}} More text after."""
        proposal = ReviewProposal.from_json_str(output)
        assert proposal is not None
        assert proposal.problem_classification.severity == SeverityLevel.HIGH

    def test_from_json_str_multiple_code_blocks_uses_last(self):
        """When multiple code blocks exist, uses the LAST one (the final proposal)."""
        # This simulates realistic model output where earlier analysis
        # contains JSON snippets (e.g., quoting data) and the final
        # block is the actual proposal
        output = '''Based on the data:

```json
{"variance_ratio": 0.35, "role": "planner"}
```

This indicates a problem. Here is my proposal:

```json
{"problem_classification": {"category": "budget_accuracy", "severity": "medium", "summary": "Budget issue"}, "executable_proposal": {"action_type": "adjust_budget", "description": "Fix", "estimated_impact": "Test"}}
```
'''
        proposal = ReviewProposal.from_json_str(output)
        assert proposal is not None
        assert proposal.problem_classification.summary == "Budget issue"
        # Should NOT parse the earlier variance_ratio JSON

    def test_from_json_str_earlier_inline_json_ignored(self):
        """Earlier inline JSON objects are ignored, final one is used."""
        output = '''Analysis shows {"variance": 0.35} for planner role.
Also {"retry_count": 5} for tools.

Final proposal: {"problem_classification": {"category": "tool_reliability", "severity": "high", "summary": "Tool issue"}, "executable_proposal": {"action_type": "improve_tool", "description": "Fix", "estimated_impact": "Test"}}'''
        proposal = ReviewProposal.from_json_str(output)
        assert proposal is not None
        assert proposal.problem_classification.category == ProblemCategory.TOOL_RELIABILITY

    def test_to_trigger_data_filters_forbidden_keys(self):
        """Forbidden task-semantic keys in task_template.params are filtered out."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.BUDGET_ACCURACY,
                severity=SeverityLevel.MEDIUM,
                summary="Budget issue",
            ),
            executable_proposal=ExecutableProposal(
                action_type=ActionType.ADJUST_BUDGET,
                description="Fix budget",
                estimated_impact="Test",
            ),
            task_template=TaskTemplate(
                goal="Fix budget estimation",
                role="implementer",
                budget=0.5,
                repo="https://github.com/org/repo",  # This goes to top-level field
                team="backend",
                params={
                    "repo": "should-be-filtered",  # Forbidden - should be filtered
                    "goal": "should-be-filtered",    # Forbidden - should be filtered
                    "budget": 999,                    # Forbidden - should be filtered
                    "target_role": "planner",        # Safe - should pass through
                    "adjustment_factor": 1.5,         # Safe - should pass through
                },
            ),
        )
        trigger = proposal.to_trigger_data()
        # Forbidden keys should NOT be in params
        assert "repo" not in trigger["params"]
        assert "goal" not in trigger["params"]
        assert "budget" not in trigger["params"]
        # Safe keys should be in params
        assert trigger["params"]["target_role"] == "planner"
        assert trigger["params"]["adjustment_factor"] == 1.5
        # Top-level fields should use task_template values
        assert trigger["repo"] == "https://github.com/org/repo"
        assert trigger["budget"] == 0.5
        assert trigger["goal"] == "Fix budget estimation"

    def test_to_trigger_data_filters_role_and_team_from_params(self):
        """role and team are canonical top-level fields, filtered from params.

        Per TriggerData docstring: role and team are top-level fields, not params.
        This prevents contradictory data like team="default" at top level but
        params["team"]="backend".
        """
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.BUDGET_ACCURACY,
                severity=SeverityLevel.MEDIUM,
                summary="Budget issue",
            ),
            executable_proposal=ExecutableProposal(
                action_type=ActionType.ADJUST_BUDGET,
                description="Fix budget",
                estimated_impact="Test",
            ),
            task_template=TaskTemplate(
                goal="Fix budget estimation",
                role="reviewer",
                bundle="factorio",
                params={
                    "role": "should-be-filtered",  # Canonical field - must be filtered
                    "bundle": "should-be-filtered",  # Canonical field - must be filtered
                    "custom_param": "safe",        # Non-canonical - should pass through
                },
            ),
        )
        trigger = proposal.to_trigger_data()
        # role and bundle should NOT be in params (they are top-level fields)
        assert "role" not in trigger["params"]
        assert "bundle" not in trigger["params"]
        # Non-canonical params should pass through
        assert trigger["params"]["custom_param"] == "safe"
        # Top-level fields use task_template values
        assert trigger["role"] == "reviewer"
        assert trigger["bundle"] == "factorio"


class TestReviewProposalTrigger:
    """Test review_proposal_to_trigger function."""

    def test_basic_conversion(self):
        """Basic conversion adds evidence summary."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.BUDGET_ACCURACY,
                severity=SeverityLevel.HIGH,
                summary="Budget estimates consistently off",
            ),
            evidence_events=[
                EvidenceEvent(
                    event_type="observation.budget_variance",
                    role="planner",
                    key_metric="variance_ratio=0.35",
                ),
            ],
            executable_proposal=ExecutableProposal(
                action_type=ActionType.ADJUST_BUDGET,
                description="Increase planner budget",
                estimated_impact="Reduce variance by 20%",
            ),
        )
        trigger = review_proposal_to_trigger(proposal)
        assert trigger["trigger_type"] == "review_proposal"
        assert trigger["role"] == "implementer"
        assert len(trigger["params"]["evidence_summary"]) == 1

    def test_no_evidence(self):
        """Conversion with no evidence events."""
        proposal = ReviewProposal(
            problem_classification=ProblemClassification(
                category=ProblemCategory.OTHER,
                severity=SeverityLevel.LOW,
                summary="Minor improvement opportunity",
            ),
            executable_proposal=ExecutableProposal(
                action_type=ActionType.OTHER,
                description="Improve logging",
                estimated_impact="Better observability",
            ),
        )
        trigger = review_proposal_to_trigger(proposal)
        assert trigger["trigger_type"] == "review_proposal"
        # evidence_summary should not be set or be empty
        assert "evidence_summary" not in trigger["params"] or trigger["params"]["evidence_summary"] == []


class TestObservationThresholdTrigger:
    """Test observation_threshold_to_trigger function."""

    def test_budget_variance_threshold(self):
        """Budget variance threshold triggers optimizer."""
        event = ObservationThresholdEvent(
            metric_type="budget_variance",
            threshold=0.3,
            current_value=0.45,
            role="planner",
            team="default",
            budget=0.5,
        )
        trigger = observation_threshold_to_trigger(event)
        assert trigger["trigger_type"] == "observation_threshold"
        assert trigger["role"] == "optimizer"
        assert trigger["budget"] == 0.5
        assert "planner role" in trigger["goal"]
        assert "0.45" in trigger["goal"]
        assert trigger["params"]["metric_type"] == "budget_variance"

    def test_preparation_failure_threshold(self):
        """Preparation failure threshold triggers optimizer."""
        event = ObservationThresholdEvent(
            metric_type="preparation_failure",
            threshold=0.1,
            current_value=0.15,
            bundle="factorio",
            budget=0.4,
            window_hours=12,
        )
        trigger = observation_threshold_to_trigger(event)
        assert trigger["role"] == "optimizer"
        assert trigger["bundle"] == "factorio"
        assert trigger["params"]["window_hours"] == 12

    def test_no_role_threshold(self):
        """Threshold without specific role."""
        event = ObservationThresholdEvent(
            metric_type="tool_retry",
            threshold=0.2,
            current_value=0.25,
            budget=0.3,
        )
        trigger = observation_threshold_to_trigger(event)
        assert "role" not in trigger["goal"]  # No role specified
        assert trigger["params"]["trigger_role"] is None


class TestProblemClassificationEnums:
    """Test problem classification enums."""

    def test_category_values(self):
        """Category enum has expected values."""
        assert ProblemCategory.BUDGET_ACCURACY.value == "budget_accuracy"
        assert ProblemCategory.PREPARATION_RELIABILITY.value == "preparation_reliability"
        assert ProblemCategory.TOOL_RELIABILITY.value == "tool_reliability"
        assert ProblemCategory.OTHER.value == "other"

    def test_severity_values(self):
        """Severity enum has expected values."""
        assert SeverityLevel.LOW.value == "low"
        assert SeverityLevel.MEDIUM.value == "medium"
        assert SeverityLevel.HIGH.value == "high"
        assert SeverityLevel.CRITICAL.value == "critical"

    def test_action_values(self):
        """Action enum has expected values."""
        assert ActionType.ADJUST_BUDGET.value == "adjust_budget"
        assert ActionType.FIX_PREPARATION.value == "fix_preparation"
        assert ActionType.IMPROVE_TOOL.value == "improve_tool"
        assert ActionType.MODIFY_PROMPT.value == "modify_prompt"
        assert ActionType.OTHER.value == "other"