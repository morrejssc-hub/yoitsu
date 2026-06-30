"""Tests for ArtifactBackend Protocol and exceptions."""

import pytest

from yoitsu_contracts.artifact_backend import (
    ArtifactBackend,
    ArtifactNotFoundError,
    ArtifactStoreError,
    ArtifactValidationError,
)


class TestArtifactExceptions:
    """Tests for artifact exception hierarchy."""

    def test_artifact_store_error_is_base_exception(self):
        """ArtifactStoreError is the base exception for all artifact errors."""
        with pytest.raises(ArtifactStoreError):
            raise ArtifactNotFoundError("sha256:abc", "blob")

    def test_artifact_not_found_error_message(self):
        """ArtifactNotFoundError carries the ref information."""
        error = ArtifactNotFoundError("sha256:abc123", "blob")
        assert "sha256:abc123" in str(error)
        assert "blob" in str(error)

    def test_artifact_validation_error_message(self):
        """ArtifactValidationError carries validation details."""
        error = ArtifactValidationError("Invalid object_kind: bundle")
        assert "bundle" in str(error)

    def test_exceptions_can_be_caught_specifically(self):
        """Each exception type can be caught separately."""
        errors = [
            ArtifactNotFoundError("sha256:abc", "blob"),
            ArtifactValidationError("invalid"),
            ArtifactStoreError("generic"),
        ]

        not_found = [e for e in errors if isinstance(e, ArtifactNotFoundError)]
        validation = [e for e in errors if isinstance(e, ArtifactValidationError)]
        generic = [e for e in errors if isinstance(e, ArtifactStoreError) and not isinstance(e, (ArtifactNotFoundError, ArtifactValidationError))]

        assert len(not_found) == 1
        assert len(validation) == 1
        assert len(generic) == 1


class TestArtifactBackendProtocol:
    """Tests for ArtifactBackend Protocol interface."""

    def test_protocol_has_required_methods(self):
        """ArtifactBackend Protocol defines all required methods."""
        # Protocol is for type checking; we verify the interface exists
        import inspect
        from typing import Protocol

        # Check that ArtifactBackend is a Protocol
        assert hasattr(ArtifactBackend, "__protocol_attrs__") or Protocol in ArtifactBackend.__bases__

        # Required methods per ADR-0013 D5
        required_methods = ["store_blob", "store_tree", "retrieve_blob", "materialize_tree", "exists"]
        for method in required_methods:
            assert hasattr(ArtifactBackend, method)

    def test_protocol_store_blob_signature(self):
        """store_blob accepts bytes and returns ArtifactRef."""
        import inspect
        sig = inspect.signature(ArtifactBackend.store_blob)
        params = list(sig.parameters.keys())
        assert "data" in params
        # Return type should be ArtifactRef

    def test_protocol_store_tree_signature(self):
        """store_tree accepts Path and optional exclude."""
        import inspect
        sig = inspect.signature(ArtifactBackend.store_tree)
        params = list(sig.parameters.keys())
        assert "path" in params
        assert "exclude" in params

    def test_protocol_retrieve_blob_signature(self):
        """retrieve_blob accepts ArtifactRef and returns bytes."""
        import inspect
        sig = inspect.signature(ArtifactBackend.retrieve_blob)
        params = list(sig.parameters.keys())
        assert "ref" in params

    def test_protocol_materialize_tree_signature(self):
        """materialize_tree accepts ArtifactRef and target Path."""
        import inspect
        sig = inspect.signature(ArtifactBackend.materialize_tree)
        params = list(sig.parameters.keys())
        assert "ref" in params
        assert "target" in params

    def test_protocol_exists_signature(self):
        """exists accepts ArtifactRef and returns bool."""
        import inspect
        sig = inspect.signature(ArtifactBackend.exists)
        params = list(sig.parameters.keys())
        assert "ref" in params