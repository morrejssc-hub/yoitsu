"""Mock LLM gateway for testing without API keys.

Two modes:

* **Scripted replay** (``PALIMPSEST_MOCK_SCRIPT`` is set to a JSON file): a fully
  deterministic, task-agnostic driver for the spawn-DAG experiment. The harness
  authors the script; this gateway only replays it, so *no task semantics live in
  palimpsest*. Dispatch is by the job's own role (decoded from
  ``PALIMPSEST_JOB_CONFIG_B64``):

    - planner (initial): emit one ``spawn`` tool call carrying ``script["spawn_tasks"]``
      (one child per sub-problem), then go idle so the loop completes.
    - actor: go idle with the answer for its ``role_params["key"]`` taken from
      ``script["actor_answers"]`` as the completion summary (``{"key", "answer"}``).
      The actor needs no tools -- its answer travels in the summary, which the
      parent rehydrates into the reentrant scriptio's context.
    - planner (reentrant scriptio, §11.4): the reentrant parent is the same role
      with no mode='join'.  It receives child outcomes via join_context in the
      rendered messages.  When the rendered context contains ``{"key","answer"}``
      pairs (detected by ``_ANSWER_RE``), it aggregates them and emits one
      ``write_file`` tool call writing ``script["answers_path"]``.  This exercises
      the rehydrated child-outcome read path without a separate join role.

* **Pattern fallback** (no script): the original keyword-matching toy responses,
  kept for the existing no-API-key smoke behaviour.
"""

from __future__ import annotations

import base64
import json
import os
import re
import uuid
from dataclasses import dataclass

import yaml

from palimpsest.config import LLMConfig


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall]
    finish_reason: str
    input_tokens: int
    output_tokens: int
    raw_message: dict


# Matches a compact ``{"key": "q1", "answer": 42}`` blob (insertion order, which
# json.dumps preserves) anywhere in the rendered join context.
_ANSWER_RE = re.compile(r'"key"\s*:\s*"([^"]+)"\s*,\s*"answer"\s*:\s*(-?\d+)')


def _cid() -> str:
    return f"call_{uuid.uuid4().hex[:8]}"


class MockLLMGateway:
    """Mock LLM: scripted replay when a script is configured, else pattern toy calls."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self._script = self._load_script()
        self._role, self._role_params = self._load_self_identity()
        # One-shot guard: the planner spawns exactly once (initial scriptio) or
        # writes answers exactly once (reentrant scriptio); every later call
        # returns idle so the interaction loop converges.
        self._planner_spawned = False
        self._reentrant_written = False

    # --- scripted-mode setup ---------------------------------------------
    @staticmethod
    def _load_script() -> dict | None:
        path = os.environ.get("PALIMPSEST_MOCK_SCRIPT", "")
        if not path:
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
        return loaded if isinstance(loaded, dict) else None

    @staticmethod
    def _load_self_identity() -> tuple[str, dict]:
        """Decode this job's role/role_params from the same config the runner read.

        The mock is constructed with only an LLMConfig, but scripted dispatch needs
        the role; re-reading PALIMPSEST_JOB_CONFIG_B64 keeps the change local to this
        module (no signature churn across the gateway/runner)."""
        b64 = os.environ.get("PALIMPSEST_JOB_CONFIG_B64", "")
        if not b64:
            return "", {}
        try:
            cfg = yaml.safe_load(base64.b64decode(b64).decode("utf-8")) or {}
        except Exception:
            return "", {}
        role = str(cfg.get("role", "") or "")
        role_params = cfg.get("role_params") or {}
        if not isinstance(role_params, dict):
            role_params = {}
        return role, role_params

    # --- public surface ---------------------------------------------------
    def call(self, messages: list[dict], tools_schema: list[dict]) -> LLMResponse:
        if self._script is not None:
            return self._scripted_call(messages)
        return self._pattern_call(messages)

    # --- scripted dispatch ------------------------------------------------
    def _scripted_call(self, messages: list[dict]) -> LLMResponse:
        if self._role == "planner":
            return self._planner_call(messages)
        if self._role == "actor":
            return self._actor_call()
        return self._idle("Nothing to do for this role.")

    def _planner_call(self, messages: list[dict]) -> LLMResponse:
        """Planner dispatch: initial scriptio spawns actors; reentrant scriptio writes answers.

        The reentrant scriptio (§11.4) is the same role with no mode='join'.  We
        detect it by the presence of ``{"key","answer"}`` pairs in the rendered
        messages (the join_context loader injects child outcomes there).  When
        detected, aggregate and write answers.json -- exactly what the old
        mode='join' branch did, but now from the same role."""
        # Check if this is a reentrant scriptio by scanning for child-outcome pairs.
        blob = "\n".join(
            m["content"] for m in messages
            if isinstance(m, dict) and isinstance(m.get("content"), str)
        )
        has_child_outcomes = bool(_ANSWER_RE.search(blob))

        if has_child_outcomes:
            # Reentrant scriptio: aggregate child outcomes and write answers.json
            if self._reentrant_written:
                return self._idle("Aggregated answers already written.")
            self._reentrant_written = True
            answers = {key: int(val) for key, val in _ANSWER_RE.findall(blob)}
            answers_path = (self._script or {}).get("answers_path", "answers.json")
            return self._tool_response([
                ToolCall(
                    id=_cid(),
                    name="write_file",
                    arguments={"path": answers_path, "content": json.dumps(answers)},
                )
            ])

        # Initial scriptio: spawn one actor per sub-problem.
        if self._planner_spawned:
            return self._idle("Spawned one actor per sub-problem.")
        self._planner_spawned = True
        tasks = self._script.get("spawn_tasks", []) if self._script else []
        return self._tool_response([
            ToolCall(
                id=_cid(),
                name="spawn",
                arguments={"tasks": tasks},
            )
        ])

    def _actor_call(self) -> LLMResponse:
        key = str(self._role_params.get("key", ""))
        answers = (self._script or {}).get("actor_answers", {})
        answer = answers.get(key)
        # The answer rides the completion summary; keep it a compact JSON blob so the
        # join can recover it from the rendered child-state line by regex.
        return self._idle(json.dumps({"key": key, "answer": answer}))

    # --- response builders ------------------------------------------------
    def _idle(self, text: str) -> LLMResponse:
        return LLMResponse(
            text=text,
            tool_calls=[],
            finish_reason="stop",
            input_tokens=0,
            output_tokens=len(text),
            raw_message={"role": "assistant", "content": text, "tool_calls": []},
        )

    def _tool_response(self, tool_calls: list[ToolCall]) -> LLMResponse:
        return LLMResponse(
            text=None,
            tool_calls=tool_calls,
            finish_reason="tool_calls",
            input_tokens=0,
            output_tokens=50,
            raw_message={
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    }
                    for c in tool_calls
                ],
            },
        )

    # --- pattern fallback (legacy no-API-key behaviour) -------------------
    def _pattern_call(self, messages: list[dict]) -> LLMResponse:
        task_text = ""
        for msg in messages:
            if msg.get("role") == "user":
                task_text = msg.get("content", "")
                break
        tool_calls = self._generate_tool_calls(task_text)
        if tool_calls:
            return self._tool_response(tool_calls)
        return self._idle("Task completed successfully.")

    def _generate_tool_calls(self, task_text: str) -> list[ToolCall]:
        task_lower = task_text.lower()
        calls = []
        if "read" in task_lower or "review" in task_lower:
            calls.append(ToolCall(id=_cid(), name="read_file", arguments={"path": "README.md"}))
        if "error handling" in task_lower:
            calls.append(ToolCall(id=_cid(), name="read_file", arguments={"path": "palimpsest/runner.py"}))
        if "type hint" in task_lower:
            calls.append(ToolCall(id=_cid(), name="read_file", arguments={"path": "palimpsest/config.py"}))
        return calls
