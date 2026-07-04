"""Tests for SpawnedJob schema per ADR-0007.

ADR-0007 Decision 2: Spawn payload is a task-semantics document.
It does not carry execution config overrides (llm, workspace, publication).
"""

import pytest
import tempfile
from pathlib import Path


def test_spawn_handler_accepts_budget_within_max_cost():
    """Phase 1: expand() ignores agent-supplied budget and computes child_share.

    Even if the agent supplies budget=1.5, the system-computed child_share is used.
    With parent budget=1.0, k=1, rho=0.25, sc=0.001 (defaults):
      child_share = (1.0 * 0.75 - 0.001) / 1 = 0.749
    The role_reader here uses a tmpdir without a bundle subdir, so get_definition
    returns None and no floor/ceiling check fires. The plan succeeds.
    """
    import pytest
    from trenni.spawn_handler import SpawnHandler
    from trenni.state import SupervisorState, SpawnedJob
    from yoitsu_contracts.role_metadata import RoleMetadataReader
    from yoitsu_contracts.events import SpawnRequestData

    with tempfile.TemporaryDirectory() as tmpdir:
        evo_path = Path(tmpdir)
        roles_dir = evo_path / "roles"
        roles_dir.mkdir()
        (roles_dir / "implementer.py").write_text('''
from palimpsest.runtime import role

@role(
    name="implementer",
    description="Test implementer",
    min_cost=0.10,
    max_cost=2.00,
)
def implementer_role(**params):
    pass
''')

        state = SupervisorState()
        role_reader = RoleMetadataReader(evo_path)
        handler = SpawnHandler(state, role_reader)

        parent_job = SpawnedJob(
            job_id="parent-123",
            source_event_id="evt-1",
            goal="Parent task",
            role="implementer",
            repo="https://github.com/org/repo",
            init_branch="main",
            bundle_sha="abc123",
            budget=1.0,
            task_id="parent-task",
            bundle="default",
        )
        state.jobs_by_id[parent_job.job_id] = parent_job

        # Agent supplies budget=1.5, but Phase 1 ignores it and computes child_share.
        payload = SpawnRequestData(
            job_id="parent-123",
            tasks=[{
                "goal": "Test task",
                "role": "implementer",
                "budget": 1.5,  # Agent-supplied; system ignores this
            }]
        )

        from types import SimpleNamespace
        event = SimpleNamespace(id="test-event", data=payload.model_dump())

        plan = handler.expand(event)
        assert len(plan.jobs) > 0
        # System-computed child_share: (1.0 * 0.75 - 0.001) / 1 = 0.749 (not 1.5)
        assert plan.jobs[0].budget == pytest.approx(0.749)
        assert plan.jobs[0].budget != 1.5


def test_spawned_job_no_execution_overrides():
    """SpawnedJob must not carry execution config overrides."""
    from trenni.state import SpawnedJob

    job = SpawnedJob(
        job_id="test-123",
        source_event_id="evt-1",
        goal="Do something",
        role="implementer",
        repo="https://github.com/org/repo",
        init_branch="main",
        bundle_sha="abc123",
        task_id="task-1",
        bundle="default",
    )
    # These fields should not exist or should be empty dicts
    # After ADR-0007, they are removed entirely
    assert not hasattr(job, "llm_overrides")
    assert not hasattr(job, "workspace_overrides")
    assert not hasattr(job, "publication_overrides")


def test_spawned_job_shared_root_default():
    """A2/M4: shared_root defaults to '' and can be set explicitly.

    Default '' means existing SpawnedJob constructions are unaffected and
    SharedDirCapability falls back to per-job isolation; a set value is the
    per-spawn-tree shared directory coordinate carried to the subprocess.
    """
    from trenni.state import SpawnedJob

    plain = SpawnedJob(
        job_id="test-123",
        source_event_id="evt-1",
        goal="Do something",
        role="planner",
        repo="",
        init_branch="main",
        bundle_sha=None,
    )
    assert plain.shared_root == ""

    shared = SpawnedJob(
        job_id="child-1",
        source_event_id="evt-2",
        goal="subgoal",
        role="planner",
        repo="",
        init_branch="main",
        bundle_sha=None,
        shared_root="/shared/tree-42",
    )
    assert shared.shared_root == "/shared/tree-42"


def test_spawned_job_corpus_root_default():
    """A2: corpus_root defaults to '' and can be set explicitly.

    Default '' means no corpus injected; a set value is the per-spawn-tree
    forensic corpus directory coordinate carried to the subprocess.
    """
    from trenni.state import SpawnedJob

    plain = SpawnedJob(
        job_id="test-456",
        source_event_id="evt-3",
        goal="Do something",
        role="planner",
        repo="",
        init_branch="main",
        bundle_sha=None,
    )
    assert plain.corpus_root == ""

    with_corpus = SpawnedJob(
        job_id="child-2",
        source_event_id="evt-4",
        goal="subgoal",
        role="planner",
        repo="",
        init_branch="main",
        bundle_sha=None,
        corpus_root="/corpus/run-99",
    )
    assert with_corpus.corpus_root == "/corpus/run-99"


def test_spawned_job_role_params_only_for_internal_flags():
    """role_params exists but should only contain role-internal flags."""
    from trenni.state import SpawnedJob

    job = SpawnedJob(
        job_id="test-123",
        source_event_id="evt-1",
        goal="Do something",
        role="planner",
        repo="https://github.com/org/repo",
        init_branch="main",
        bundle_sha="abc123",
        role_params={"mode": "fast"},  # role-internal flag, not task content
    )
    assert job.role_params == {"mode": "fast"}
    # goal is NOT in role_params per ADR-0007
    assert "goal" not in job.role_params


def test_spawn_role_optional_inherited():
    """§2.5 single role: a spawn task without a role validates; role defaults to ""
    and the SpawnHandler fills it from the spawning parent's role at expand time."""
    from yoitsu_contracts.events import SpawnRequestData

    req = SpawnRequestData(
        job_id="parent-123",
        tasks=[{
            "goal": "Test task without role",  # no role -> inherited at runtime
        }],
    )
    assert req.tasks[0].role == ""
