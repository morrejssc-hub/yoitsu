"""GitHub context models for providing PR/Issue information to roles.

These models represent GitHub-specific context that can be injected
into role context builders (e.g., reviewer role).
"""
from __future__ import annotations

from pydantic import BaseModel, Field
from typing import Literal


class GitHubComment(BaseModel):
    """A comment on a PR or Issue."""
    id: int
    author: str = ""
    body: str = ""
    created_at: str = ""


class GitHubPRContext(BaseModel):
    """GitHub Pull Request context for reviewer role.

    Contains all relevant information about a PR that a reviewer
    needs to perform a review.
    """
    number: int
    owner: str
    repo: str
    title: str = ""
    body: str = ""
    head_branch: str = ""
    base_branch: str = ""
    author: str = ""
    state: str = "open"
    files: list[str] = Field(default_factory=list)
    additions: int = 0
    deletions: int = 0
    comments: list[GitHubComment] = Field(default_factory=list)
    review_comments: list[GitHubComment] = Field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}/pull/{self.number}"


class GitHubIssueContext(BaseModel):
    """GitHub Issue context for roles that work with issues."""
    number: int
    owner: str
    repo: str
    title: str = ""
    body: str = ""
    author: str = ""
    state: str = "open"
    labels: list[str] = Field(default_factory=list)
    comments: list[GitHubComment] = Field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}/issues/{self.number}"


class GitHubContext(BaseModel):
    """Combined GitHub context for roles.

    Can contain PR, Issue, or both depending on the trigger.
    """
    pr: GitHubPRContext | None = None
    issue: GitHubIssueContext | None = None

    def has_pr(self) -> bool:
        return self.pr is not None

    def has_issue(self) -> bool:
        return self.issue is not None

    def to_context_dict(self) -> dict:
        """Convert to dict for context injection."""
        result = {}
        if self.pr:
            result["pr"] = self.pr.model_dump()
        if self.issue:
            result["issue"] = self.issue.model_dump()
        return result


def build_pr_context_from_event(event_data: dict) -> GitHubPRContext | None:
    """Build PR context from PRLabeledEvent or similar external event.

    Args:
        event_data: External event data containing PR information

    Returns:
        GitHubPRContext if event contains PR info, None otherwise
    """
    if "pr_number" not in event_data:
        return None

    # Parse repo
    repo = event_data.get("repo", "")
    parts = repo.split("/", 1)
    owner = parts[0] if len(parts) > 0 else ""
    repo_name = parts[1] if len(parts) > 1 else ""

    return GitHubPRContext(
        number=event_data.get("pr_number", 0),
        owner=owner,
        repo=repo_name,
        title=event_data.get("title", ""),
        body=event_data.get("body", ""),
        head_branch=event_data.get("head_branch", ""),
        base_branch=event_data.get("base_branch", "main"),
        author=event_data.get("author", ""),
    )


def build_issue_context_from_event(event_data: dict) -> GitHubIssueContext | None:
    """Build Issue context from IssueLabeledEvent or similar external event.

    Args:
        event_data: External event data containing Issue information

    Returns:
        GitHubIssueContext if event contains Issue info, None otherwise
    """
    if "issue_number" not in event_data:
        return None

    # Parse repo
    repo = event_data.get("repo", "")
    parts = repo.split("/", 1)
    owner = parts[0] if len(parts) > 0 else ""
    repo_name = parts[1] if len(parts) > 1 else ""

    return GitHubIssueContext(
        number=event_data.get("issue_number", 0),
        owner=owner,
        repo=repo_name,
        title=event_data.get("title", ""),
        body=event_data.get("body", ""),
        author=event_data.get("author", ""),
        labels=[event_data.get("label", "")] if event_data.get("label") else [],
    )