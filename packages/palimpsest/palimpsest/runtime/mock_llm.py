"""Mock LLM gateway for testing without API keys.

Two modes:

* **Scripted replay** (``PALIMPSEST_MOCK_SCRIPT`` is set to a JSON file): a fully
  deterministic, task-agnostic driver for the spawn-DAG experiment. The harness
  authors the script; this gateway only replays it, so *no task semantics live in
  palimpsest*. Dispatch is by the job's own role (decoded from
  ``PALIMPSEST_JOB_CONFIG_B64``), with a single "agent" role replacing the old
  planner/actor split:

    - agent (leaf scriptio): ``role_params["key"]`` is present.  Emit a ``write_file``
      tool call writing to ``shared/<key>`` to record the answer, then go idle with the
      compact ``{"key","answer"}`` JSON summary so the parent can rehydrate it.
    - agent (reentrant scriptio, §11.4): ``role_params["key"]`` is absent AND the
      rendered messages already contain ``{"key","answer"}`` pairs (child outcomes
      injected by join_context).  Emit a ``read_file`` call reading from
      ``shared/<lookup_key>`` to demonstrate shared-dir read, then emit one
      ``write_file`` call writing ``script["answers_path"]``.
    - agent (initial scriptio): neither of the above.  Emit one ``spawn`` tool call
      carrying ``script["spawn_tasks"]`` (one agent per sub-problem).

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
        # One-shot guards: the agent spawns exactly once (initial scriptio) or
        # writes answers exactly once (reentrant scriptio); every later call
        # returns idle so the interaction loop converges.
        self._agent_spawned = False
        self._agent_written = False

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
        if self._role == "agent":
            return self._agent_call(messages)
        return self._idle("Nothing to do for this role.")

    def _agent_call(self, messages: list[dict]) -> LLMResponse:
        """Single-agent dispatch (§2.5 C1 single-role):

        - Leaf scriptio: role_params has "key" => emit write_file to shared/<key>
          (shared-dir write validation), then idle with the compact JSON summary.
        - Reentrant scriptio (§11.4): no "key" param AND child-outcome pairs present
          in the rendered messages => emit read_file from shared/<lookup_key>
          (shared-dir read validation), then write_file to produce answers.json.
        - Initial scriptio: neither => spawn one agent per sub-problem.
        """
        # Leaf path: this agent was given a key param (it is a leaf sub-agent).
        if "key" in self._role_params:
            return self._agent_leaf_call()

        # Check for reentrant scriptio by scanning for child-outcome pairs in context.
        blob = "\n".join(
            m["content"] for m in messages
            if isinstance(m, dict) and isinstance(m.get("content"), str)
        )
        has_child_outcomes = bool(_ANSWER_RE.search(blob))

        if has_child_outcomes:
            return self._agent_reentrant_call(blob)

        # Initial scriptio: spawn one agent per sub-problem.
        return self._agent_initial_call()

    def _agent_leaf_call(self) -> LLMResponse:
        """Leaf scriptio: emit write_file to shared/<key>, then idle with compact JSON summary.

        The write_file call validates the shared-dir write path end-to-end
        (§11.2 flush happens before agent.job.completed).  The answer travels
        in the idle summary so the reentrant parent can rehydrate it via regex.
        """
        key = str(self._role_params.get("key", ""))
        answers = (self._script or {}).get("actor_answers", {})
        answer = answers.get(key)
        summary = json.dumps({"key": key, "answer": answer})
        # First call: emit write_file to write the answer to the shared directory.
        # The mock scripts one tool call per interaction; on subsequent calls
        # the loop will call us again and we go idle with the summary.
        # We use a simple flag: if we haven't written yet, write; else idle.
        if not getattr(self, "_leaf_write_done", False):
            self._leaf_write_done = True
            return self._tool_response([
                ToolCall(
                    id=_cid(),
                    name="write_file",
                    arguments={"path": f"shared/{key}", "content": summary},
                )
            ])
        return self._idle(summary)

    def _agent_reentrant_call(self, blob: str) -> LLMResponse:
        """Reentrant scriptio (§11.4): emit read_file then write answers.json.

        The read_file call validates the shared-dir read path.  The write_file
        call produces the final deliverable.
        """
        if self._agent_written:
            # Deliverable-via-summary (§11.8 / D8): the aggregated answers ride the
            # terminal completion summary; run_round recovers them from the log. This
            # replaces the old absolute-path answers.json write (an out-of-workspace
            # escape now correctly rejected by SharedDirCapability path confinement).
            return self._idle(f"Aggregated answers: {json.dumps(getattr(self, '_aggregated', {}))}")
        # First call in reentrant: emit read_file to demonstrate shared-dir read.
        if not getattr(self, "_reentrant_read_done", False):
            self._reentrant_read_done = True
            # Peek at the first key found in child outcomes as the lookup target.
            first_match = _ANSWER_RE.search(blob)
            lookup_key = first_match.group(1) if first_match else "q1"
            return self._tool_response([
                ToolCall(
                    id=_cid(),
                    name="read_file",
                    arguments={"path": f"shared/{lookup_key}"},
                )
            ])
        # Second call: aggregate, write the deliverable to the workspace (relative
        # path -> repo/ root; validates the repo write branch), remember for summary.
        self._agent_written = True
        answers = {key: int(val) for key, val in _ANSWER_RE.findall(blob)}
        self._aggregated = answers
        return self._tool_response([
            ToolCall(
                id=_cid(),
                name="write_file",
                arguments={"path": "answers.json", "content": json.dumps(answers)},
            )
        ])

    def _agent_initial_call(self) -> LLMResponse:
        """Initial scriptio: spawn one agent per sub-problem."""
        if self._agent_spawned:
            return self._idle("Spawned one agent per sub-problem.")
        self._agent_spawned = True
        tasks = self._script.get("spawn_tasks", []) if self._script else []
        return self._tool_response([
            ToolCall(
                id=_cid(),
                name="spawn",
                arguments={"tasks": tasks},
            )
        ])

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
