"""Tests for LocalFSBackend implementation."""

import hashlib
import tarfile
import tempfile
from pathlib import Path

import pytest

from yoitsu_contracts.artifact import ArtifactRef
from yoitsu_contracts.artifact_backend import (
    ArtifactNotFoundError,
    ArtifactValidationError,
)
from yoitsu_contracts.local_fs_backend import LocalFSBackend


class TestLocalFSBackendBlob:
    """Tests for blob storage."""

    def test_store_blob_returns_valid_ref(self, tmp_path):
        """store_blob returns a valid ArtifactRef."""
        backend = LocalFSBackend(store_root=tmp_path)
        data = b"hello world"
        ref = backend.store_blob(data)

        assert ref.object_kind == "blob"
        assert ref.digest.startswith("sha256:")
        assert ref.size_bytes == len(data)
        assert ref.encoding == ""  # raw, no compression
        assert ref.store_id  # non-empty

    def test_same_content_produces_same_ref(self, tmp_path):
        """Identical content produces identical ArtifactRef."""
        backend = LocalFSBackend(store_root=tmp_path)
        data = b"same content"

        ref1 = backend.store_blob(data)
        ref2 = backend.store_blob(data)

        assert ref1.digest == ref2.digest
        assert ref1.store_id == ref2.store_id
        assert ref1.size_bytes == ref2.size_bytes

    def test_different_content_produces_different_ref(self, tmp_path):
        """Different content produces different ArtifactRef."""
        backend = LocalFSBackend(store_root=tmp_path)

        ref1 = backend.store_blob(b"content A")
        ref2 = backend.store_blob(b"content B")

        assert ref1.digest != ref2.digest
        assert ref1.store_id != ref2.store_id

    def test_retrieve_blob_returns_original_data(self, tmp_path):
        """retrieve_blob returns the exact stored data."""
        backend = LocalFSBackend(store_root=tmp_path)
        original = b"test data \x00\x01\x02 binary"
        ref = backend.store_blob(original)

        retrieved = backend.retrieve_blob(ref)
        assert retrieved == original

    def test_retrieve_blob_raises_not_found_for_missing(self, tmp_path):
        """retrieve_blob raises ArtifactNotFoundError for missing blob."""
        backend = LocalFSBackend(store_root=tmp_path)
        fake_ref = ArtifactRef(
            store_id="nonexistent",
            object_kind="blob",
            digest="sha256:deadbeef",
            size_bytes=100,
        )

        with pytest.raises(ArtifactNotFoundError):
            backend.retrieve_blob(fake_ref)

    def test_exists_returns_true_for_stored_blob(self, tmp_path):
        """exists returns True for stored blob."""
        backend = LocalFSBackend(store_root=tmp_path)
        ref = backend.store_blob(b"exists test")

        assert backend.exists(ref) is True

    def test_exists_returns_false_for_missing_blob(self, tmp_path):
        """exists returns False for missing blob."""
        backend = LocalFSBackend(store_root=tmp_path)
        fake_ref = ArtifactRef(
            store_id="missing",
            object_kind="blob",
            digest="sha256:missing",
            size_bytes=10,
        )

        assert backend.exists(fake_ref) is False

    def test_empty_blob_stores_correctly(self, tmp_path):
        """Empty blob (size_bytes=0) stores and retrieves correctly."""
        backend = LocalFSBackend(store_root=tmp_path)
        ref = backend.store_blob(b"")

        assert ref.size_bytes == 0
        assert backend.retrieve_blob(ref) == b""


class TestLocalFSBackendTree:
    """Tests for tree storage."""

    def test_store_tree_returns_valid_ref(self, tmp_path):
        """store_tree returns a valid ArtifactRef."""
        backend = LocalFSBackend(store_root=tmp_path)
        tree_dir = tmp_path / "source"
        tree_dir.mkdir()
        (tree_dir / "file.txt").write_text("content")

        ref = backend.store_tree(tree_dir)

        assert ref.object_kind == "tree"
        assert ref.digest.startswith("sha256:")
        assert ref.size_bytes > 0
        assert ref.encoding == ""

    def test_same_tree_content_produces_same_ref(self, tmp_path):
        """Identical tree content produces identical ArtifactRef."""
        backend = LocalFSBackend(store_root=tmp_path)

        # Create two identical directories
        dir1 = tmp_path / "tree1"
        dir2 = tmp_path / "tree2"
        dir1.mkdir()
        dir2.mkdir()
        (dir1 / "same.txt").write_text("same")
        (dir2 / "same.txt").write_text("same")

        ref1 = backend.store_tree(dir1)
        ref2 = backend.store_tree(dir2)

        assert ref1.digest == ref2.digest

    def test_different_tree_content_produces_different_ref(self, tmp_path):
        """Different tree content produces different ArtifactRef."""
        backend = LocalFSBackend(store_root=tmp_path)

        dir1 = tmp_path / "tree1"
        dir2 = tmp_path / "tree2"
        dir1.mkdir()
        dir2.mkdir()
        (dir1 / "a.txt").write_text("content A")
        (dir2 / "b.txt").write_text("content B")

        ref1 = backend.store_tree(dir1)
        ref2 = backend.store_tree(dir2)

        assert ref1.digest != ref2.digest

    def test_tree_serialization_is_stable(self, tmp_path):
        """Same tree produces same digest regardless of mtime/uid changes."""
        backend = LocalFSBackend(store_root=tmp_path)

        dir1 = tmp_path / "tree1"
        dir2 = tmp_path / "tree2"
        dir1.mkdir()
        dir2.mkdir()

        # Same content, but touch to change mtime
        (dir1 / "stable.txt").write_text("stable content")
        (dir2 / "stable.txt").write_text("stable content")
        # Modify mtime
        import time
        time.sleep(0.1)
        (dir2 / "stable.txt").touch()

        ref1 = backend.store_tree(dir1)
        ref2 = backend.store_tree(dir2)

        # Digest should be identical despite different mtime
        assert ref1.digest == ref2.digest

    def test_materialize_tree_recreates_files(self, tmp_path):
        """materialize_tree recreates original files."""
        backend = LocalFSBackend(store_root=tmp_path)

        source = tmp_path / "source"
        source.mkdir()
        (source / "file.txt").write_text("file content")
        (source / "subdir").mkdir()
        (source / "subdir" / "nested.txt").write_text("nested content")

        ref = backend.store_tree(source)

        target = tmp_path / "target"
        target.mkdir()
        backend.materialize_tree(ref, target)

        assert (target / "file.txt").read_text() == "file content"
        assert (target / "subdir" / "nested.txt").read_text() == "nested content"

    def test_materialize_tree_preserves_executable_permission(self, tmp_path):
        """materialize_tree preserves executable/non-executable distinction."""
        backend = LocalFSBackend(store_root=tmp_path)

        source = tmp_path / "source"
        source.mkdir()
        (source / "script.sh").write_text("#!/bin/bash\n")
        (source / "script.sh").chmod(0o755)
        (source / "readonly.txt").write_text("data")
        (source / "readonly.txt").chmod(0o644)

        ref = backend.store_tree(source)

        target = tmp_path / "target"
        target.mkdir()
        backend.materialize_tree(ref, target)

        # Check executable distinction preserved
        script_mode = (target / "script.sh").stat().st_mode & 0o111
        readonly_mode = (target / "readonly.txt").stat().st_mode & 0o111
        assert script_mode != 0  # executable
        assert readonly_mode == 0  # non-executable

    def test_materialize_tree_preserves_symlinks(self, tmp_path):
        """materialize_tree preserves symlinks."""
        backend = LocalFSBackend(store_root=tmp_path)

        source = tmp_path / "source"
        source.mkdir()
        (source / "target.txt").write_text("target")
        (source / "link.txt").symlink_to("target.txt")

        ref = backend.store_tree(source)

        target = tmp_path / "target"
        target.mkdir()
        backend.materialize_tree(ref, target)

        assert (target / "link.txt").is_symlink()
        assert (target / "link.txt").read_text() == "target"

    def test_retrieve_tree_raises_not_found_for_missing(self, tmp_path):
        """materialize_tree raises ArtifactNotFoundError for missing tree."""
        backend = LocalFSBackend(store_root=tmp_path)
        fake_ref = ArtifactRef(
            store_id="missing",
            object_kind="tree",
            digest="sha256:missing",
            size_bytes=100,
        )
        target = tmp_path / "target"
        target.mkdir()

        with pytest.raises(ArtifactNotFoundError):
            backend.materialize_tree(fake_ref, target)


class TestLocalFSBackendExclude:
    """Tests for exclude functionality (exact match)."""

    def test_exclude_file_by_exact_name(self, tmp_path):
        """exclude with exact filename excludes that file."""
        backend = LocalFSBackend(store_root=tmp_path)

        source = tmp_path / "source"
        source.mkdir()
        (source / "keep.txt").write_text("keep")
        (source / "exclude.txt").write_text("exclude")

        ref_all = backend.store_tree(source, exclude=[])
        ref_excluded = backend.store_tree(source, exclude=["exclude.txt"])

        assert ref_all.digest != ref_excluded.digest

        # Verify excluded file not in stored tree
        target = tmp_path / "target"
        target.mkdir()
        backend.materialize_tree(ref_excluded, target)
        assert (target / "keep.txt").exists()
        assert not (target / "exclude.txt").exists()

    def test_exclude_directory_by_exact_name(self, tmp_path):
        """exclude with exact directory name excludes entire directory."""
        backend = LocalFSBackend(store_root=tmp_path)

        source = tmp_path / "source"
        source.mkdir()
        (source / "keep.txt").write_text("keep")
        (source / "exclude_dir").mkdir()
        (source / "exclude_dir" / "inside.txt").write_text("inside")

        ref = backend.store_tree(source, exclude=["exclude_dir"])

        target = tmp_path / "target"
        target.mkdir()
        backend.materialize_tree(ref, target)

        assert (target / "keep.txt").exists()
        assert not (target / "exclude_dir").exists()

    def test_exclude_multiple_items(self, tmp_path):
        """exclude with multiple items excludes all."""
        backend = LocalFSBackend(store_root=tmp_path)

        source = tmp_path / "source"
        source.mkdir()
        (source / "a.txt").write_text("a")
        (source / "b.txt").write_text("b")
        (source / "c.txt").write_text("c")

        ref = backend.store_tree(source, exclude=["a.txt", "c.txt"])

        target = tmp_path / "target"
        target.mkdir()
        backend.materialize_tree(ref, target)

        assert not (target / "a.txt").exists()
        assert (target / "b.txt").exists()
        assert not (target / "c.txt").exists()


class TestLocalFSBackendValidation:
    """Tests for validation and error handling."""

    def test_rejects_size_bytes_mismatch_blob(self, tmp_path):
        """Backend rejects when blob size_bytes doesn't match actual size."""
        backend = LocalFSBackend(store_root=tmp_path)
        data = b"actual content"
        ref = backend.store_blob(data)

        # Create ref with wrong size
        wrong_ref = ArtifactRef(
            store_id=ref.store_id,
            object_kind="blob",
            digest=ref.digest,
            size_bytes=999,  # wrong
        )

        with pytest.raises(ArtifactValidationError):
            backend.retrieve_blob(wrong_ref)

    def test_rejects_size_bytes_mismatch_tree(self, tmp_path):
        """Backend rejects when tree size_bytes doesn't match actual size."""
        backend = LocalFSBackend(store_root=tmp_path)

        source = tmp_path / "source"
        source.mkdir()
        (source / "file.txt").write_text("content")
        ref = backend.store_tree(source)

        # Create ref with wrong size
        wrong_ref = ArtifactRef(
            store_id=ref.store_id,
            object_kind="tree",
            digest=ref.digest,
            size_bytes=999,  # wrong
        )

        target = tmp_path / "target"
        target.mkdir()
        with pytest.raises(ArtifactValidationError):
            backend.materialize_tree(wrong_ref, target)

    def test_rejects_digest_mismatch(self, tmp_path):
        """Backend rejects when stored file is corrupted/tampered."""
        backend = LocalFSBackend(store_root=tmp_path)
        data = b"content"
        ref = backend.store_blob(data)

        # Corrupt the stored file
        store_path = tmp_path / ref.store_id
        store_path.write_bytes(b"corrupted")

        # Now ref.digest doesn't match actual content
        with pytest.raises(ArtifactValidationError):
            backend.retrieve_blob(ref)

    def test_store_id_not_trusted_for_path(self, tmp_path):
        """Backend ignores store_id and uses digest for path resolution."""
        backend = LocalFSBackend(store_root=tmp_path)
        data = b"test data"
        ref = backend.store_blob(data)

        # Create ref with misleading store_id
        wrong_store_ref = ArtifactRef(
            store_id="blobs/sha256/aa/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            object_kind="blob",
            digest=ref.digest,  # correct digest
            size_bytes=ref.size_bytes,
        )

        # Should still find the blob because we use digest, not store_id
        retrieved = backend.retrieve_blob(wrong_store_ref)
        assert retrieved == data


class TestLocalFSBackendConcurrency:
    """Tests for concurrent write safety."""

    def test_concurrent_same_content_writes_safe(self, tmp_path):
        """Two concurrent writes of same content both succeed with same ref."""
        import threading

        backend = LocalFSBackend(store_root=tmp_path)
        data = b"concurrent test"
        refs = []

        def store():
            ref = backend.store_blob(data)
            refs.append(ref)

        threads = [threading.Thread(target=store) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # Both refs should be identical
        assert refs[0].digest == refs[1].digest
        # Both should be able to retrieve
        assert backend.retrieve_blob(refs[0]) == data
        assert backend.retrieve_blob(refs[1]) == data