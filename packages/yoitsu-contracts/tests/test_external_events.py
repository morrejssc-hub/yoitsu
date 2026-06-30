"""Tests for external event conversion."""
import pytest

from yoitsu_contracts.external_events import (
    CIFailureEvent,
    IssueLabeledEvent,
    PRLabeledEvent,
    ci_failure_to_trigger,
    issue_labeled_to_trigger,
    pr_labeled_to_trigger,
    DEFAULT_LABEL_ROLE_MAP,
)


class TestCIFailureEvent:
    """Tests for CI failure event conversion."""

    def test_ci_failure_basic(self):
        """Basic CI failure event conversion."""
        event = CIFailureEvent(
            repo="owner/repo",
            branch="main",
            commit_sha="abc123",
            workflow="CI",
            message="Tests failed",
        )

        trigger = ci_failure_to_trigger(event)

        assert trigger["trigger_type"] == "ci_failure"
        assert "CI failure" in trigger["goal"]
        assert "main" in trigger["goal"]
        assert trigger["role"] == "implementer"
        assert trigger["repo"] == "owner/repo"
        assert trigger["init_branch"] == "main"
        assert trigger["sha"] == "abc123"

    def test_ci_failure_with_workflow(self):
        """CI failure with workflow name."""
        event = CIFailureEvent(
            repo="owner/repo",
            branch="feature",
            commit_sha="def456",
            workflow="Test Suite",
            message="2 tests failed",
        )

        trigger = ci_failure_to_trigger(event)

        assert "Test Suite" in trigger["goal"]
        assert "feature" in trigger["goal"]

    def test_ci_failure_with_budget(self):
        """CI failure with budget."""
        event = CIFailureEvent(
            repo="owner/repo",
            branch="main",
            commit_sha="abc123",
            budget=5.0,
        )

        trigger = ci_failure_to_trigger(event)

        assert trigger["budget"] == 5.0


class TestIssueLabeledEvent:
    """Tests for issue labeled event conversion."""

    def test_issue_labeled_needs_review(self):
        """Issue with needs-review label."""
        event = IssueLabeledEvent(
            repo="owner/repo",
            issue_number=42,
            label="needs-review",
            title="Bug in feature X",
            body="Description of the bug",
        )

        trigger = issue_labeled_to_trigger(event)

        assert trigger is not None
        assert trigger["trigger_type"] == "issue_labeled"
        assert trigger["role"] == "reviewer"
        assert "Bug in feature X" in trigger["goal"]
        assert trigger["params"]["issue_number"] == 42

    def test_issue_labeled_bug(self):
        """Issue with bug label."""
        event = IssueLabeledEvent(
            repo="owner/repo",
            issue_number=123,
            label="bug",
            title="Fix the thing",
        )

        trigger = issue_labeled_to_trigger(event)

        assert trigger is not None
        assert trigger["role"] == "implementer"

    def test_issue_labeled_unknown_label(self):
        """Issue with unknown label returns None."""
        event = IssueLabeledEvent(
            repo="owner/repo",
            issue_number=42,
            label="wontfix",
            title="Not a bug",
        )

        trigger = issue_labeled_to_trigger(event)

        assert trigger is None

    def test_issue_labeled_custom_map(self):
        """Issue with custom label mapping."""
        event = IssueLabeledEvent(
            repo="owner/repo",
            issue_number=42,
            label="priority",
            title="Urgent task",
        )

        custom_map = {"priority": "planner"}
        trigger = issue_labeled_to_trigger(event, label_role_map=custom_map)

        assert trigger is not None
        assert trigger["role"] == "planner"


class TestPRLabeledEvent:
    """Tests for PR labeled event conversion."""

    def test_pr_labeled_ready_for_review(self):
        """PR with ready-for-review label."""
        event = PRLabeledEvent(
            repo="owner/repo",
            pr_number=42,
            label="ready-for-review",
            title="Add new feature",
            head_branch="feature/new",
            base_branch="main",
        )

        trigger = pr_labeled_to_trigger(event)

        assert trigger is not None
        assert trigger["trigger_type"] == "pr_labeled"
        assert trigger["role"] == "reviewer"
        assert "Add new feature" in trigger["goal"]
        assert trigger["init_branch"] == "feature/new"
        assert trigger["params"]["pr_number"] == 42
        assert trigger["params"]["base_branch"] == "main"

    def test_pr_labeled_unknown_label(self):
        """PR with unknown label returns None."""
        event = PRLabeledEvent(
            repo="owner/repo",
            pr_number=42,
            label="draft",
            title="WIP",
        )

        trigger = pr_labeled_to_trigger(event)

        assert trigger is None


class TestLabelRoleMap:
    """Tests for default label-to-role mapping."""

    def test_default_map_has_common_labels(self):
        """Default map includes common labels."""
        assert "needs-review" in DEFAULT_LABEL_ROLE_MAP
        assert "ready-for-review" in DEFAULT_LABEL_ROLE_MAP
        assert "bug" in DEFAULT_LABEL_ROLE_MAP
        assert "ci-failed" in DEFAULT_LABEL_ROLE_MAP

    def test_default_map_review_labels(self):
        """Review labels map to reviewer role."""
        assert DEFAULT_LABEL_ROLE_MAP["needs-review"] == "reviewer"
        assert DEFAULT_LABEL_ROLE_MAP["ready-for-review"] == "reviewer"

    def test_default_map_bug_label(self):
        """Bug label maps to implementer."""
        assert DEFAULT_LABEL_ROLE_MAP["bug"] == "implementer"