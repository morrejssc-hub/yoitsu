"""Tests for artifact contract models (ADR-0013).

These tests verify the schema behavior of ArtifactRef and ArtifactBinding,
including validation, serialization round-trips, and integration with
JobCompletedData.
"""

import pytest

from yoitsu_contracts import ArtifactRef, ArtifactBinding
from yoitsu_contracts.events import JobCompletedData


class TestArtifactRef:
    """Tests for ArtifactRef model."""

    def test_validates_normal_payload(self):
        """ArtifactRef validates a normal payload."""
        ref = ArtifactRef(
            store_id="abc123",
            object_kind="blob",
            digest="sha256:deadbeef",
            size_bytes=1024,
        )
        assert ref.store_id == "abc123"
        assert ref.object_kind == "blob"
        assert ref.digest == "sha256:deadbeef"
        assert ref.size_bytes == 1024
        assert ref.encoding == ""  # default

    def test_validates_tree_kind(self):
        """ArtifactRef accepts 'tree' as object_kind."""
        ref = ArtifactRef(
            store_id="xyz",
            object_kind="tree",
            digest="sha256:cafe",
            size_bytes=4096,
            encoding="gzip",
        )
        assert ref.object_kind == "tree"
        assert ref.encoding == "gzip"

    def test_rejects_invalid_object_kind(self):
        """ArtifactRef rejects object_kind values other than 'blob' or 'tree'."""
        with pytest.raises(Exception):  # Pydantic ValidationError
            ArtifactRef(
                store_id="abc",
                object_kind="bundle",  # not allowed in first version
                digest="sha256:123",
                size_bytes=100,
            )

    def test_rejects_missing_required_fields(self):
        """ArtifactRef rejects missing required fields."""
        with pytest.raises(Exception):
            ArtifactRef()  # missing all required fields

        with pytest.raises(Exception):
            ArtifactRef(store_id="abc")  # missing other required fields

    def test_rejects_empty_store_id(self):
        """ArtifactRef rejects empty store_id."""
        with pytest.raises(Exception):
            ArtifactRef(
                store_id="",
                object_kind="blob",
                digest="sha256:abc",
                size_bytes=100,
            )

    def test_rejects_empty_digest(self):
        """ArtifactRef rejects empty digest."""
        with pytest.raises(Exception):
            ArtifactRef(
                store_id="abc",
                object_kind="blob",
                digest="",
                size_bytes=100,
            )

    def test_rejects_negative_size_bytes(self):
        """ArtifactRef rejects negative size_bytes."""
        with pytest.raises(Exception):
            ArtifactRef(
                store_id="abc",
                object_kind="blob",
                digest="sha256:abc",
                size_bytes=-1,
            )

    def test_accepts_zero_size_bytes(self):
        """ArtifactRef accepts zero size_bytes (valid for empty objects)."""
        ref = ArtifactRef(
            store_id="abc",
            object_kind="blob",
            digest="sha256:empty",
            size_bytes=0,
        )
        assert ref.size_bytes == 0


class TestArtifactBinding:
    """Tests for ArtifactBinding model."""

    def test_nests_artifact_ref_correctly(self):
        """ArtifactBinding nests ArtifactRef correctly."""
        ref = ArtifactRef(
            store_id="store-1",
            object_kind="blob",
            digest="sha256:abcd",
            size_bytes=100,
        )
        binding = ArtifactBinding(ref=ref, relation="output")
        assert binding.ref == ref
        assert binding.relation == "output"
        assert binding.path == ""  # default
        assert binding.metadata == {}  # default

    def test_accepts_path_and_metadata(self):
        """ArtifactBinding accepts optional path and metadata."""
        ref = ArtifactRef(
            store_id="store-2",
            object_kind="tree",
            digest="sha256:tree",
            size_bytes=4096,
        )
        binding = ArtifactBinding(
            ref=ref,
            relation="input",
            path="src/",
            metadata={"count": 5, "nested": {"key": "value"}},
        )
        assert binding.path == "src/"
        assert binding.metadata["count"] == 5
        assert binding.metadata["nested"]["key"] == "value"

    def test_rejects_empty_relation(self):
        """ArtifactBinding rejects empty relation string."""
        ref = ArtifactRef(
            store_id="store-3",
            object_kind="blob",
            digest="sha256:blob",
            size_bytes=100,
        )
        with pytest.raises(Exception):
            ArtifactBinding(ref=ref, relation="")


class TestArtifactSerialization:
    """Tests for serialization round-trips."""

    def test_artifact_ref_round_trip(self):
        """ArtifactRef round-trips through model_dump/model_validate."""
        original = ArtifactRef(
            store_id="store-id",
            object_kind="blob",
            digest="sha256:fedcba",
            size_bytes=2048,
            encoding="gzip",
        )
        data = original.model_dump(mode="json")
        restored = ArtifactRef.model_validate(data)
        assert restored == original

    def test_artifact_binding_round_trip(self):
        """ArtifactBinding round-trips through model_dump/model_validate."""
        ref = ArtifactRef(
            store_id="s",
            object_kind="tree",
            digest="sha256:t",
            size_bytes=100,
        )
        original = ArtifactBinding(
            ref=ref,
            relation="workspace",
            path="workspace/",
            metadata={"key": "value"},
        )
        data = original.model_dump(mode="json")
        restored = ArtifactBinding.model_validate(data)
        assert restored == original
        assert restored.ref == ref


class TestJobCompletedDataIntegration:
    """Tests for JobCompletedData with artifact_bindings field."""

    def test_accepts_artifact_bindings(self):
        """JobCompletedData accepts artifact_bindings field."""
        ref = ArtifactRef(
            store_id="store",
            object_kind="blob",
            digest="sha256:abc",
            size_bytes=50,
        )
        binding = ArtifactBinding(ref=ref, relation="output")
        event = JobCompletedData(
            job_id="job-1",
            task_id="task-1",
            artifact_bindings=[binding],
        )
        assert len(event.artifact_bindings) == 1
        assert event.artifact_bindings[0] == binding

    def test_defaults_artifact_bindings_to_empty_list(self):
        """JobCompletedData defaults artifact_bindings to [] when omitted."""
        event = JobCompletedData(job_id="job-1", task_id="task-1")
        assert event.artifact_bindings == []
        assert isinstance(event.artifact_bindings, list)

    def test_backward_compatible_without_artifact_bindings(self):
        """Existing code without artifact_bindings continues to work."""
        # Simulate existing code that creates JobCompletedData without the new field
        event = JobCompletedData(
            job_id="job-1",
            task_id="task-1",
            git_ref="branch:sha",
            summary="Done",
        )
        assert event.git_ref == "branch:sha"
        assert event.artifact_bindings == []

    def test_event_serialization_with_artifact_bindings(self):
        """JobCompletedData with artifact_bindings serializes correctly."""
        ref = ArtifactRef(
            store_id="store",
            object_kind="tree",
            digest="sha256:tree123",
            size_bytes=8192,
        )
        binding = ArtifactBinding(
            ref=ref,
            relation="workspace",
            path="output/",
        )
        event = JobCompletedData(
            job_id="job-1",
            task_id="task-1",
            git_ref="main:abc123",
            artifact_bindings=[binding],
        )
        data = event.model_dump(mode="json")
        restored = JobCompletedData.model_validate(data)
        assert restored.git_ref == "main:abc123"
        assert len(restored.artifact_bindings) == 1
        assert restored.artifact_bindings[0].relation == "workspace"