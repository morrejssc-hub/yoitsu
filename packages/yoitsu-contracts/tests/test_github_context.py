"""Tests for GitHub context injection."""
import pytest

from yoitsu_contracts.external_events import (
    IssueLabeledEvent,
    PRLabeledEvent,
    issue_labeled_to_trigger,
    pr_labeled_to_trigger,
)


class TestGitHubContextInjection:
    """Tests for GitHub context in trigger data."""

    def test_pr_labeled_includes_github_context(self):
        """PR labeled event includes GitHub context in params."""
        event = PRLabeledEvent(
            repo="owner/repo",
            pr_number=42,
            label="ready-for-review",
            title="Add new feature",
            body="This PR adds a new feature",
            head_branch="feature/new",
            base_branch="main",
            author="developer",
        )

        trigger = pr_labeled_to_trigger(event)

        assert trigger is not None
        assert "github_context" in trigger["params"]

        github = trigger["params"]["github_context"]
        assert "pr" in github
        assert github["pr"]["number"] == 42
        assert github["pr"]["title"] == "Add new feature"
        assert github["pr"]["body"] == "This PR adds a new feature"
        assert github["pr"]["head_branch"] == "feature/new"
        assert github["pr"]["base_branch"] == "main"
        assert github["pr"]["author"] == "developer"
        assert "url" in github["pr"]
        assert "github.com" in github["pr"]["url"]

    def test_issue_labeled_includes_github_context(self):
        """Issue labeled event includes GitHub context in params."""
        event = IssueLabeledEvent(
            repo="owner/repo",
            issue_number=123,
            label="needs-review",
            title="Bug in feature X",
            body="Detailed description of the bug",
            author="reporter",
        )

        trigger = issue_labeled_to_trigger(event)

        assert trigger is not None
        assert "github_context" in trigger["params"]

        github = trigger["params"]["github_context"]
        assert "issue" in github
        assert github["issue"]["number"] == 123
        assert github["issue"]["title"] == "Bug in feature X"
        assert github["issue"]["body"] == "Detailed description of the bug"
        assert github["issue"]["author"] == "reporter"
        assert github["issue"]["labels"] == ["needs-review"]
        assert "url" in github["issue"]
        assert "github.com" in github["issue"]["url"]

    def test_pr_context_url_format(self):
        """PR context URL is correctly formatted."""
        event = PRLabeledEvent(
            repo="myorg/myrepo",
            pr_number=99,
            label="ready-for-review",
        )

        trigger = pr_labeled_to_trigger(event)

        github = trigger["params"]["github_context"]
        assert github["pr"]["url"] == "https://github.com/myorg/myrepo/pull/99"

    def test_issue_context_url_format(self):
        """Issue context URL is correctly formatted."""
        event = IssueLabeledEvent(
            repo="myorg/myrepo",
            issue_number=50,
            label="bug",
        )

        trigger = issue_labeled_to_trigger(event)

        github = trigger["params"]["github_context"]
        assert github["issue"]["url"] == "https://github.com/myorg/myrepo/issues/50"