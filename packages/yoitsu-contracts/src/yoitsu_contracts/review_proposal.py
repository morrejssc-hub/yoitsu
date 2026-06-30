"""Review proposal output structure for autonomous optimization loop (ADR-0010).

Per ADR-0010: Review Task outputs structured proposals that can be converted
into optimization tasks. This enables the self-optimization loop.

Review proposals flow:
1. Reviewer role analyzes observation_context
2. Outputs ReviewProposal as final JSON
3. ReviewProposal converted to TriggerData
4. Optimization task spawned from TriggerData
"""
from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ProblemCategory(str, Enum):
    """Classification of identified problems."""
    BUDGET_ACCURACY = "budget_accuracy"
    PREPARATION_RELIABILITY = "preparation_reliability"
    TOOL_RELIABILITY = "tool_reliability"
    OTHER = "other"


class SeverityLevel(str, Enum):
    """Severity of identified problem."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ActionType(str, Enum):
    """Type of proposed action."""
    ADJUST_BUDGET = "adjust_budget"
    FIX_PREPARATION = "fix_preparation"
    IMPROVE_TOOL = "improve_tool"
    MODIFY_PROMPT = "modify_prompt"
    OTHER = "other"


class ProblemClassification(BaseModel):
    """Classification of the identified problem."""
    category: ProblemCategory
    severity: SeverityLevel
    summary: str


class EvidenceEvent(BaseModel):
    """Evidence event supporting the diagnosis."""
    event_type: str  # observation.budget_variance, observation.preparation_failure, etc.
    task_id: str = ""
    job_id: str = ""
    role: str = ""
    key_metric: str  # The most relevant metric value
    timestamp: str = ""


class ExecutableProposal(BaseModel):
    """Concrete, executable proposal for optimization."""
    action_type: ActionType
    description: str
    estimated_impact: str
    implementation_notes: str = ""


class TaskTemplate(BaseModel):
    """Template for generating optimization task."""
    goal: str = "Optimize system based on review findings"
    role: str = "implementer"
    budget: float = 0.5
    repo: str = ""
    init_branch: str = ""
    bundle: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class ReviewProposal(BaseModel):
    """Complete review proposal output from reviewer role.

    This structure is output by the reviewer role when analyzing
    observation signals. It can be converted directly to a TriggerData
    for spawning an optimization task.
    """
    problem_classification: ProblemClassification
    evidence_events: list[EvidenceEvent] = Field(default_factory=list)
    executable_proposal: ExecutableProposal
    task_template: TaskTemplate = Field(default_factory=TaskTemplate)

    def to_trigger_data(self, trigger_type: str = "review_proposal") -> dict[str, Any]:
        """Convert review proposal to trigger data for task spawning.

        Returns a dict that can be used to create TriggerData.
        Merges task_template.params into the output params.

        Note: Filters forbidden task-semantic keys from task_template.params
        to prevent TriggerData validation errors.
        """
        # Build base params from proposal metadata
        base_params = {
            "proposal_id": "",  # Will be filled when stored
            "problem_category": self.problem_classification.category.value,
            "problem_severity": self.problem_classification.severity.value,
            "problem_summary": self.problem_classification.summary,
            "action_type": self.executable_proposal.action_type.value,
            "action_description": self.executable_proposal.description,
            "estimated_impact": self.executable_proposal.estimated_impact,
            "implementation_notes": self.executable_proposal.implementation_notes,
            "evidence_count": len(self.evidence_events),
            "source_review": True,
        }

        # Filter forbidden keys from task_template.params
        # Per TriggerData validation: params must not contain task semantics
        # Canonical fields (goal, role, budget, repo, init_branch, bundle) are
        # top-level, not params. params is for role-internal behavior flags only.
        forbidden_keys = {"goal", "budget", "repo", "repo_url", "branch", "init_branch", "task", "prompt", "role", "bundle"}
        filtered_template_params = {
            k: v for k, v in self.task_template.params.items()
            if k not in forbidden_keys
        }

        # Merge filtered task_template.params (template params take precedence for overrides)
        merged_params = {**base_params, **filtered_template_params}

        return {
            "trigger_type": trigger_type,
            "goal": self.task_template.goal,
            "role": self.task_template.role,
            "repo": self.task_template.repo,
            "init_branch": self.task_template.init_branch,
            "bundle": self.task_template.bundle,
            "budget": self.task_template.budget,
            "params": merged_params,
        }

    @classmethod
    def from_json_str(cls, json_str: str) -> "ReviewProposal | None":
        """Parse review proposal from JSON string.

        Handles both raw JSON and JSON embedded in markdown code blocks.
        Per reviewer.md: the model outputs analysis text followed by JSON.

        Returns None if parsing fails.
        """
        import json
        import re

        # Strategy 1: Try to extract JSON from markdown code blocks
        # Find ALL code blocks and try them from the LAST one (most likely to be the proposal)
        code_block_pattern = r'```(?:json)?\s*\n([\s\S]*?)\n```'
        code_matches = list(re.finditer(code_block_pattern, json_str))
        if code_matches:
            # Try from the last code block first (final JSON is most likely the proposal)
            for match in reversed(code_matches):
                json_content = match.group(1).strip()
                try:
                    data = json.loads(json_content)
                    return cls.model_validate(data)
                except (json.JSONDecodeError, ValueError):
                    continue  # Try next code block

        # Strategy 2: Try parsing the entire string as raw JSON
        try:
            data = json.loads(json_str)
            return cls.model_validate(data)
        except (json.JSONDecodeError, ValueError):
            pass

        # Strategy 3: Find JSON objects using balanced brace counting
        # This handles embedded JSON when there's no code block
        # We find candidate JSON objects and try them from the END
        def find_json_candidates(text: str) -> list[str]:
            """Find all potential JSON object strings using balanced braces."""
            candidates = []
            i = 0
            while i < len(text):
                if text[i] == '{':
                    # Found start of potential JSON object
                    depth = 0
                    start = i
                    in_string = False
                    escape_next = False
                    j = i
                    while j < len(text):
                        ch = text[j]
                        if escape_next:
                            escape_next = False
                        elif ch == '\\':
                            escape_next = True
                        elif ch == '"' and not escape_next:
                            in_string = not in_string
                        elif not in_string:
                            if ch == '{':
                                depth += 1
                            elif ch == '}':
                                depth -= 1
                                if depth == 0:
                                    # Found balanced JSON object
                                    candidates.append(text[start:j + 1])
                                    break
                        j += 1
                    i = j + 1
                else:
                    i += 1
            return candidates

        candidates = find_json_candidates(json_str)
        if candidates:
            # Try from the LAST candidate (most likely to be the final proposal)
            for candidate in reversed(candidates):
                try:
                    data = json.loads(candidate)
                    return cls.model_validate(data)
                except (json.JSONDecodeError, ValueError):
                    continue

        return None