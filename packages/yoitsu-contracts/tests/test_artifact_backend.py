"""Tests for the artifact store exception hierarchy."""

import pytest

from yoitsu_contracts.artifact_backend import (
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