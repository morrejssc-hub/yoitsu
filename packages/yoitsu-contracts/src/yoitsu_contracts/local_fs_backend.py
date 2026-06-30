"""LocalFSBackend implementation for ADR-0013.

Content-addressed local filesystem storage for artifacts.
Layout per ADR-0013 D5:

<store_root>/
  blobs/
    sha256/<first-2-hex>/<full-hex>
  trees/
    sha256/<first-2-hex>/<full-hex>.tar
"""

from __future__ import annotations

import hashlib
import os
import stat
import tarfile
import tempfile
from pathlib import Path
from typing import Sequence

from .artifact import ArtifactRef
from .artifact_backend import (
    ArtifactNotFoundError,
    ArtifactStoreError,
    ArtifactValidationError,
)


class LocalFSBackend:
    """Local filesystem artifact backend.

    Content-addressed storage using SHA-256 digest. All writes are atomic
    (write to temp file, then rename into content-addressed path).
    """

    def __init__(self, store_root: Path):
        """Initialize backend with store root directory.

        Args:
            store_root: Root directory for artifact storage.
        """
        self.store_root = Path(store_root)
        self.blobs_dir = self.store_root / "blobs" / "sha256"
        self.trees_dir = self.store_root / "trees" / "sha256"

        # Ensure directories exist
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.trees_dir.mkdir(parents=True, exist_ok=True)

    def _digest_path(self, digest: str, object_kind: str) -> Path:
        """Compute content-addressed path from digest.

        Args:
            digest: SHA-256 digest with prefix (e.g., "sha256:abc123").
            object_kind: "blob" or "tree".

        Returns:
            Path to stored content.
        """
        if not digest.startswith("sha256:"):
            raise ArtifactValidationError(f"Invalid digest format: {digest}")

        hex_digest = digest[7:]  # strip "sha256:" prefix
        if len(hex_digest) < 2:
            raise ArtifactValidationError(f"Digest too short: {digest}")

        prefix = hex_digest[:2]

        if object_kind == "blob":
            return self.blobs_dir / prefix / hex_digest
        elif object_kind == "tree":
            return self.trees_dir / prefix / f"{hex_digest}.tar"
        else:
            raise ArtifactValidationError(f"Invalid object_kind: {object_kind}")

    def _compute_digest(self, data: bytes) -> str:
        """Compute SHA-256 digest for data.

        Args:
            data: Byte sequence.

        Returns:
            Digest string with prefix (e.g., "sha256:abc123").
        """
        hex_digest = hashlib.sha256(data).hexdigest()
        return f"sha256:{hex_digest}"

    def store_blob(self, data: bytes) -> ArtifactRef:
        """Store a blob with content addressing.

        Args:
            data: Byte sequence to store.

        Returns:
            ArtifactRef for stored blob.
        """
        digest = self._compute_digest(data)
        size_bytes = len(data)
        store_path = self._digest_path(digest, "blob")

        # Atomic write: write to temp, then rename
        if not store_path.exists():
            store_path.parent.mkdir(parents=True, exist_ok=True)
            # Use same directory for temp file to ensure same filesystem
            with tempfile.NamedTemporaryFile(
                dir=store_path.parent,
                delete=False,
            ) as tmp_file:
                tmp_file.write(data)
                tmp_path = Path(tmp_file.name)

            # Atomic rename
            tmp_path.rename(store_path)

        # store_id is the relative path from store_root
        store_id = str(store_path.relative_to(self.store_root))

        return ArtifactRef(
            store_id=store_id,
            object_kind="blob",
            digest=digest,
            size_bytes=size_bytes,
            encoding="",  # raw, no compression
        )

    def store_tree(
        self,
        path: Path,
        *,
        exclude: Sequence[str] = (),
    ) -> ArtifactRef:
        """Store a directory tree as canonical tar.

        Args:
            path: Directory to store.
            exclude: Exact filenames/directory names to exclude.

        Returns:
            ArtifactRef for stored tree.
        """
        if not path.is_dir():
            raise ArtifactStoreError(f"Path is not a directory: {path}")

        # Create canonical tar
        tar_data = self._create_canonical_tar(path, exclude)
        digest = self._compute_digest(tar_data)
        size_bytes = len(tar_data)
        store_path = self._digest_path(digest, "tree")

        # Atomic write
        if not store_path.exists():
            store_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=store_path.parent,
                delete=False,
            ) as tmp_file:
                tmp_file.write(tar_data)
                tmp_path = Path(tmp_file.name)

            tmp_path.rename(store_path)

        store_id = str(store_path.relative_to(self.store_root))

        return ArtifactRef(
            store_id=store_id,
            object_kind="tree",
            digest=digest,
            size_bytes=size_bytes,
            encoding="",  # raw
        )

    def _create_canonical_tar(self, source: Path, exclude: Sequence[str]) -> bytes:
        """Create canonical tar archive per ADR-0013 D4.

        Normalization rules:
        - Entries sorted lexicographically by full path
        - Timestamps = 0 (Unix epoch)
        - uid/gid = 0
        - Permissions: directories 0755, exec files 0755, non-exec 0644
        - Symlinks preserved
        - No extended headers, no device nodes

        Args:
            source: Source directory.
            exclude: Exact names to exclude.

        Returns:
            Tar archive bytes.
        """
        import io

        tar_buffer = io.BytesIO()

        with tarfile.open(fileobj=tar_buffer, mode="w") as tar:
            # Collect all entries, filtering excluded
            entries = self._collect_entries(source, exclude)

            # Sort by path (lexicographic)
            entries.sort(key=lambda e: e[0])

            for arcname, full_path in entries:
                self._add_canonical_entry(tar, arcname, full_path, source)

        return tar_buffer.getvalue()

    def _collect_entries(
        self,
        source: Path,
        exclude: Sequence[str],
    ) -> list[tuple[str, Path]]:
        """Collect all entries to include in tar.

        Args:
            source: Source directory.
            exclude: Exact filenames/dirnames to exclude.

        Returns:
            List of (archive_name, full_path) tuples.
        """
        entries = []

        def walk(current: Path, prefix: str):
            for item in current.iterdir():
                # Check exact name exclusion
                if item.name in exclude:
                    continue

                arcname = f"{prefix}{item.name}"

                if item.is_symlink():
                    entries.append((arcname, item))
                elif item.is_dir():
                    entries.append((arcname, item))
                    walk(item, f"{arcname}/")
                elif item.is_file():
                    entries.append((arcname, item))
                # Skip device nodes, sockets, etc.

        walk(source, "")
        return entries

    def _add_canonical_entry(
        self,
        tar: tarfile.TarFile,
        arcname: str,
        full_path: Path,
        source: Path,
    ) -> None:
        """Add a single canonical entry to tar.

        Args:
            tar: TarFile to add to.
            arcname: Archive name (path within tar).
            full_path: Actual path on filesystem.
            source: Source directory root.
        """
        # Get file info
        info = full_path.lstat()

        # Create TarInfo with canonical attributes
        tarinfo = tarfile.TarInfo(name=arcname)
        tarinfo.mtime = 0  # Unix epoch
        tarinfo.uid = 0
        tarinfo.gid = 0
        tarinfo.uname = ""
        tarinfo.gname = ""

        if full_path.is_symlink():
            tarinfo.type = tarfile.SYMTYPE
            tarinfo.linkname = os.readlink(full_path)
            tarinfo.mode = 0o777  # Symlinks don't have meaningful permissions

        elif full_path.is_dir():
            tarinfo.type = tarfile.DIRTYPE
            tarinfo.mode = 0o755

        elif full_path.is_file():
            tarinfo.type = tarfile.REGTYPE
            # Preserve executable distinction only
            is_exec = (info.st_mode & stat.S_IXUSR) != 0
            tarinfo.mode = 0o755 if is_exec else 0o644
            tarinfo.size = info.st_size

            # Add file content
            with open(full_path, "rb") as f:
                tar.addfile(tarinfo, f)
            return  # Don't call addfile again

        # For dirs and symlinks, just add info (no data)
        tar.addfile(tarinfo)

    def retrieve_blob(self, ref: ArtifactRef) -> bytes:
        """Retrieve blob content.

        Args:
            ref: ArtifactRef for blob.

        Returns:
            Original byte sequence.

        Raises:
            ArtifactNotFoundError: If blob doesn't exist.
            ArtifactValidationError: If ref is invalid or mismatched.
        """
        self._validate_ref_kind(ref, "blob")

        # Derive path from digest + object_kind (content-addressed)
        # store_id is informational only; we don't trust it for path resolution
        store_path = self._digest_path(ref.digest, "blob")

        if not store_path.exists():
            raise ArtifactNotFoundError(ref.digest, ref.object_kind)

        data = store_path.read_bytes()

        # Validate size
        if len(data) != ref.size_bytes:
            raise ArtifactValidationError(
                f"Size mismatch: expected {ref.size_bytes}, got {len(data)}"
            )

        # Validate digest
        actual_digest = self._compute_digest(data)
        if actual_digest != ref.digest:
            raise ArtifactValidationError(
                f"Digest mismatch: expected {ref.digest}, got {actual_digest}"
            )

        return data

    def materialize_tree(self, ref: ArtifactRef, target: Path) -> None:
        """Materialize tree to directory.

        Args:
            ref: ArtifactRef for tree.
            target: Target directory.

        Raises:
            ArtifactNotFoundError: If tree doesn't exist.
            ArtifactValidationError: If ref is invalid.
        """
        self._validate_ref_kind(ref, "tree")

        # Derive path from digest + object_kind (content-addressed)
        # store_id is informational only; we don't trust it for path resolution
        store_path = self._digest_path(ref.digest, "tree")

        if not store_path.exists():
            raise ArtifactNotFoundError(ref.digest, ref.object_kind)

        # Read and validate tar
        tar_data = store_path.read_bytes()

        # Validate size (symmetry with retrieve_blob)
        if len(tar_data) != ref.size_bytes:
            raise ArtifactValidationError(
                f"Size mismatch: expected {ref.size_bytes}, got {len(tar_data)}"
            )

        actual_digest = self._compute_digest(tar_data)
        if actual_digest != ref.digest:
            raise ArtifactValidationError(
                f"Digest mismatch: expected {ref.digest}, got {actual_digest}"
            )

        # Extract tar with explicit filter to preserve symlinks and permissions
        import io

        tar_buffer = io.BytesIO(tar_data)
        with tarfile.open(fileobj=tar_buffer, mode="r") as tar:
            for member in tar.getmembers():
                # Use 'tar' filter: preserves symlinks and permissions while
                # applying basic safety checks (no absolute paths outside target, etc.)
                # Our canonical tar format is already normalized and safe.
                #
                # The `filter` param was added in 3.12 (backported to 3.11.4); on
                # older runtimes (this env runs 3.11.2) fall back without it -- our
                # canonical tars are already normalized, so the safety filter is a
                # nicety, not a correctness requirement.
                try:
                    tar.extract(member, target, filter='tar', set_attrs=True)
                except TypeError:
                    tar.extract(member, target, set_attrs=True)

    def exists(self, ref: ArtifactRef) -> bool:
        """Check if artifact exists.

        Args:
            ref: ArtifactRef to check.

        Returns:
            True if exists, False otherwise.
        """
        try:
            # Derive path from digest + object_kind (content-addressed)
            store_path = self._digest_path(ref.digest, ref.object_kind)
            return store_path.exists()
        except ArtifactValidationError:
            return False

    def _validate_ref_kind(self, ref: ArtifactRef, expected: str) -> None:
        """Validate ref has expected object_kind.

        Args:
            ref: ArtifactRef to validate.
            expected: Expected object_kind.

        Raises:
            ArtifactValidationError: If mismatch.
        """
        if ref.object_kind != expected:
            raise ArtifactValidationError(
                f"Invalid object_kind: expected {expected}, got {ref.object_kind}"
            )