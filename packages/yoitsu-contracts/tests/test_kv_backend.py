"""Tests for KvBackend Protocol, LocalFsKvBackend, and VersionedLocalFsKvBackend."""

import pytest

from yoitsu_contracts.kv_backend import KvBackend, LocalFsKvBackend, VersionedLocalFsKvBackend


class TestLocalFsKvBackendRoundtrip:
    """Basic put/get/exists/list_keys behaviour."""

    def test_put_then_get_returns_value(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("hello", b"world")
        assert backend.get("hello") == b"world"

    def test_get_miss_returns_none(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        assert backend.get("nonexistent") is None

    def test_exists_true_after_put(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("k", b"v")
        assert backend.exists("k") is True

    def test_exists_false_before_put(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        assert backend.exists("k") is False

    def test_overwrite_replaces_value(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("key", b"first")
        backend.put("key", b"second")
        assert backend.get("key") == b"second"

    def test_overwrite_exists_still_true(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("key", b"v1")
        backend.put("key", b"v2")
        assert backend.exists("key") is True

    def test_list_keys_all(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("alpha", b"1")
        backend.put("beta", b"2")
        backend.put("gamma", b"3")
        keys = backend.list_keys()
        assert sorted(keys) == ["alpha", "beta", "gamma"]

    def test_list_keys_with_prefix(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("memo:f(1)", b"1")
        backend.put("memo:f(2)", b"4")
        backend.put("cache:x", b"x")
        keys = backend.list_keys("memo:")
        assert sorted(keys) == ["memo:f(1)", "memo:f(2)"]

    def test_list_keys_empty_store(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        assert backend.list_keys() == []

    def test_list_keys_prefix_no_match(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("alpha", b"1")
        assert backend.list_keys("zzz") == []

    def test_binary_value_roundtrip(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        data = bytes(range(256))
        backend.put("binary_key", data)
        assert backend.get("binary_key") == data

    def test_key_with_special_chars(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        key = "f(3, 7) / result\nnewline"
        backend.put(key, b"42")
        assert backend.get(key) == b"42"
        assert key in backend.list_keys()

    def test_empty_value_roundtrip(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        backend.put("empty", b"")
        assert backend.get("empty") == b""
        assert backend.exists("empty") is True

    def test_kv_root_created_automatically(self, tmp_path):
        nested = tmp_path / "deep" / "nested" / "kv"
        backend = LocalFsKvBackend(nested)
        backend.put("x", b"y")
        assert backend.get("x") == b"y"


class TestKvBackendProtocol:
    """LocalFsKvBackend satisfies the KvBackend Protocol."""

    def test_isinstance_check(self, tmp_path):
        backend = LocalFsKvBackend(tmp_path / "kv")
        assert isinstance(backend, KvBackend)


class TestVersionedLocalFsKvBackend:
    """VersionedLocalFsKvBackend: versioned put, scalar-overwrite facade (§11.2)."""

    def test_put_then_get_returns_latest_value(self, tmp_path):
        backend = VersionedLocalFsKvBackend(tmp_path / "kv")
        backend.put("key", b"value1")
        assert backend.get("key") == b"value1"

    def test_overwrite_returns_new_value(self, tmp_path):
        backend = VersionedLocalFsKvBackend(tmp_path / "kv", flush_seq=0, writer_id="job-A")
        backend.set_flush_context(flush_seq=1, writer_id="job-A")
        backend.put("key", b"v1")
        backend.set_flush_context(flush_seq=2, writer_id="job-B")
        backend.put("key", b"v2")
        # Agent-visible facade: last write wins
        assert backend.get("key") == b"v2"

    def test_version_sidecar_created_per_put(self, tmp_path):
        """Each put() appends a version sidecar alongside the primary entry."""
        kv_path = tmp_path / "kv"
        backend = VersionedLocalFsKvBackend(kv_path)
        backend.set_flush_context(flush_seq=1, writer_id="job-X")
        backend.put("alpha", b"val1")
        backend.set_flush_context(flush_seq=2, writer_id="job-X")
        backend.put("alpha", b"val2")

        records = backend.list_version_records("alpha")
        assert len(records) == 2
        seqs = [r["flush_seq"] for r in records]
        assert seqs == [1, 2]

    def test_version_record_contains_required_fields(self, tmp_path):
        backend = VersionedLocalFsKvBackend(tmp_path / "kv")
        backend.set_flush_context(flush_seq=7, writer_id="job-99")
        backend.put("mykey", b"myvalue")

        records = backend.list_version_records("mykey")
        assert len(records) == 1
        r = records[0]
        assert r["key"] == "mykey"
        assert "value_sha256" in r
        assert r["flush_seq"] == 7
        assert r["writer_id"] == "job-99"
        assert "ts_ns" in r
        assert isinstance(r["ts_ns"], int)

    def test_list_keys_excludes_version_sidecars(self, tmp_path):
        """list_keys() must not return version sidecar names."""
        backend = VersionedLocalFsKvBackend(tmp_path / "kv")
        backend.set_flush_context(flush_seq=1, writer_id="j")
        backend.put("hello", b"world")
        backend.put("other", b"data")

        keys = backend.list_keys()
        assert sorted(keys) == ["hello", "other"]

    def test_exists_works_on_versioned_backend(self, tmp_path):
        backend = VersionedLocalFsKvBackend(tmp_path / "kv")
        backend.put("k", b"v")
        assert backend.exists("k") is True
        assert backend.exists("missing") is False

    def test_isinstance_kv_backend(self, tmp_path):
        """VersionedLocalFsKvBackend must satisfy the KvBackend Protocol."""
        backend = VersionedLocalFsKvBackend(tmp_path / "kv")
        assert isinstance(backend, KvBackend)

    def test_multiple_keys_versioned_independently(self, tmp_path):
        """Each key maintains its own version history independently."""
        backend = VersionedLocalFsKvBackend(tmp_path / "kv")
        backend.set_flush_context(flush_seq=1, writer_id="j1")
        backend.put("a", b"a1")
        backend.put("b", b"b1")
        backend.set_flush_context(flush_seq=2, writer_id="j2")
        backend.put("a", b"a2")

        a_records = backend.list_version_records("a")
        b_records = backend.list_version_records("b")
        assert len(a_records) == 2
        assert len(b_records) == 1


class TestLocalFsKvBackendVersionSidecarIsolation:
    """LocalFsKvBackend list_keys skips version sidecar files from a shared root."""

    def test_list_keys_skips_version_sidecars_in_same_dir(self, tmp_path):
        """When LocalFsKvBackend and VersionedLocalFsKvBackend share the same
        root dir (as they do in KvCapability), LocalFsKvBackend.list_keys() must
        not return sidecar names as spurious keys."""
        kv_path = tmp_path / "kv"
        versioned = VersionedLocalFsKvBackend(kv_path)
        versioned.set_flush_context(flush_seq=1, writer_id="j")
        versioned.put("real-key", b"value")

        # Now read via plain LocalFsKvBackend (simulating local cache in same dir)
        plain = LocalFsKvBackend(kv_path)
        keys = plain.list_keys()
        assert keys == ["real-key"]
