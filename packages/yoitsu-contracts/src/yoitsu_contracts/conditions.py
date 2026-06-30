from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TaskState = Literal[
    "pending",
    "running",
    "evaluating",
    "submitted",
    "completed",
    "failed",
    "partial",
    "cancelled",
    "eval_failed",
]
ConditionValue = bool | None

_TERMINAL_STATES = {"completed", "failed", "partial", "cancelled", "eval_failed"}
_ALIASES = {
    "success": {"completed"},
    "failure": {"failed", "cancelled", "eval_failed"},
    "terminal": set(_TERMINAL_STATES),
}


class TaskIsCondition(BaseModel):
    kind: Literal["task_is"] = "task_is"
    task_id: str
    state: str


class AllCondition(BaseModel):
    kind: Literal["all"] = "all"
    conditions: list["Condition"] = Field(default_factory=list)


class AnyCondition(BaseModel):
    kind: Literal["any"] = "any"
    conditions: list["Condition"] = Field(default_factory=list)


class NotCondition(BaseModel):
    kind: Literal["not"] = "not"
    condition: "Condition"


Condition = TaskIsCondition | AllCondition | AnyCondition | NotCondition
AllCondition.model_rebuild()
AnyCondition.model_rebuild()
NotCondition.model_rebuild()


def condition_from_data(data: dict | None) -> Condition | None:
    if not data:
        return None
    kind = data.get("kind")
    if kind == "task_is":
        return TaskIsCondition.model_validate(data)
    if kind == "all":
        return AllCondition.model_validate(data)
    if kind == "any":
        return AnyCondition.model_validate(data)
    if kind == "not":
        return NotCondition.model_validate(data)
    raise ValueError(f"Unsupported condition kind: {kind!r}")


def condition_to_data(condition: Condition | None) -> dict | None:
    if condition is None:
        return None
    return condition.model_dump(mode="json")


def evaluate_condition(condition: Condition | None, task_states: dict[str, str]) -> ConditionValue:
    if condition is None:
        return True
    if isinstance(condition, TaskIsCondition):
        return _eval_task_is(condition, task_states)
    if isinstance(condition, AllCondition):
        values = [evaluate_condition(child, task_states) for child in condition.conditions]
        if any(value is False for value in values):
            return False
        if values and all(value is True for value in values):
            return True
        return None
    if isinstance(condition, AnyCondition):
        values = [evaluate_condition(child, task_states) for child in condition.conditions]
        if any(value is True for value in values):
            return True
        if values and all(value is False for value in values):
            return False
        return None
    child = evaluate_condition(condition.condition, task_states)
    if child is None:
        # Negative guards are optimistic: "not failed yet" should allow launch.
        return True
    return not child


def _eval_task_is(condition: TaskIsCondition, task_states: dict[str, str]) -> ConditionValue:
    actual = task_states.get(condition.task_id)
    if actual is None:
        return None

    expected_states = _ALIASES.get(condition.state, {condition.state})
    if actual in expected_states:
        return True

    if actual in _TERMINAL_STATES:
        return False

    concrete_expected = condition.state not in _ALIASES
    if concrete_expected and actual != condition.state:
        return None

    return None
