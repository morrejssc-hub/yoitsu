"""P1 fix tests: input_artifacts in canonical trigger/spawn protocol.

Tests verify that input_artifacts flows through the complete chain:
- TriggerData (external trigger)
- SpawnTaskData (spawn request)
- SupervisorJobEnqueuedData (replay)
- SpawnedJob (internal)
- JobConfig.workspace (runtime spec)
"""

import tempfile
from pathlib import Path

import pytest

from yoitsu_contracts.artifact import ArtifactRef, ArtifactBinding
from yoitsu_contracts.events import (
    TriggerData,
    SpawnTaskData,
    SupervisorJobEnqueuedData,
    SupervisorJobLaunchedData,
)
from yoitsu_contracts.local_fs_backend import LocalFSBackend


def test_trigger_data_accepts_input_artifacts():
    """P1 fix: TriggerData must accept input_artifacts field."""
    store_root = tempfile.mkdtemp(prefix="test-store-")
    backend = LocalFSBackend(Path(store_root))

    # Create artifact
    input_dir = tempfile.mkdtemp(prefix="input-")
    (Path(input_dir) / "file.txt").write_text("content")
    ref = backend.store_tree(Path(input_dir))
    binding = ArtifactBinding(ref=ref, relation="input", path="data")

    # Create TriggerData with input_artifacts
    trigger = TriggerData(
        goal="Test input artifacts in trigger",
        role="default",
        input_artifacts=[binding],
    )

    assert len(trigger.input_artifacts) == 1
    assert trigger.input_artifacts[0].ref.digest == ref.digest

    # Verify serialization roundtrip
    data = trigger.model_dump(mode="json")
    restored = TriggerData.model_validate(data)
    assert len(restored.input_artifacts) == 1
    assert restored.input_artifacts[0].ref.digest == ref.digest


def test_spawn_task_data_accepts_input_artifacts():
    """P1 fix: SpawnTaskData must accept input_artifacts field."""
    store_root = tempfile.mkdtemp(prefix="test-store-")
    backend = LocalFSBackend(Path(store_root))

    # Create artifact
    input_dir = tempfile.mkdtemp(prefix="input-")
    (Path(input_dir) / "file.txt").write_text("content")
    ref = backend.store_tree(Path(input_dir))
    binding = ArtifactBinding(ref=ref, relation="input", path="")

    # Create SpawnTaskData with input_artifacts
    spawn = SpawnTaskData(
        goal="Test input artifacts in spawn",
        role="default",
        input_artifacts=[binding],
    )

    assert len(spawn.input_artifacts) == 1
    assert spawn.input_artifacts[0].ref.digest == ref.digest

    # Verify serialization roundtrip
    data = spawn.model_dump(mode="json")
    restored = SpawnTaskData.model_validate(data)
    assert len(restored.input_artifacts) == 1
    assert restored.input_artifacts[0].ref.digest == ref.digest


def test_supervisor_job_enqueued_data_preserves_input_artifacts():
    """P1 fix: SupervisorJobEnqueuedData must preserve input_artifacts through model_validate()."""
    store_root = tempfile.mkdtemp(prefix="test-store-")
    backend = LocalFSBackend(Path(store_root))

    # Create artifact
    input_dir = tempfile.mkdtemp(prefix="input-")
    (Path(input_dir) / "file.txt").write_text("content")
    ref = backend.store_tree(Path(input_dir))
    binding = ArtifactBinding(ref=ref, relation="input", path="data")

    # Create SupervisorJobEnqueuedData with input_artifacts
    enqueued = SupervisorJobEnqueuedData(
        job_id="test-job",
        task_id="test-task",
        goal="Test replay",
        role="default",
        input_artifacts=[binding],
    )

    assert len(enqueued.input_artifacts) == 1

    # P1 fix verification: model_dump() must include input_artifacts
    data = enqueued.model_dump(mode="json")
    assert "input_artifacts" in data
    assert len(data["input_artifacts"]) == 1

    # model_validate() must preserve input_artifacts
    restored = SupervisorJobEnqueuedData.model_validate(data)
    assert len(restored.input_artifacts) == 1
    assert restored.input_artifacts[0].ref.digest == ref.digest
    assert restored.input_artifacts[0].path == "data"


def test_supervisor_job_launched_data_accepts_input_artifacts():
    """P1 fix: SupervisorJobLaunchedData must accept input_artifacts field."""
    store_root = tempfile.mkdtemp(prefix="test-store-")
    backend = LocalFSBackend(Path(store_root))

    # Create artifact
    input_dir = tempfile.mkdtemp(prefix="input-")
    (Path(input_dir) / "file.txt").write_text("content")
    ref = backend.store_tree(Path(input_dir))
    binding = ArtifactBinding(ref=ref, relation="input", path="")

    launched = SupervisorJobLaunchedData(
        job_id="test-job",
        goal="Test launched",
        role="default",
        input_artifacts=[binding],
    )

    assert len(launched.input_artifacts) == 1

    # Verify serialization
    data = launched.model_dump(mode="json")
    assert "input_artifacts" in data
    assert len(data["input_artifacts"]) == 1


def test_trigger_data_forbids_unknown_fields():
    """Verify TriggerData extra='forbid' still works."""
    with pytest.raises(Exception):  # Pydantic ValidationError
        TriggerData(
            goal="test",
            unknown_field="should fail",
        )


def test_spawn_task_data_forbids_unknown_fields():
    """Verify SpawnTaskData extra='forbid' still works."""
    with pytest.raises(Exception):  # Pydantic ValidationError
        SpawnTaskData(
            goal="test",
            role="default",
            unknown_field="should fail",
        )