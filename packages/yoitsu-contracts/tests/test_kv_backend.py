"""Tests for KvBackend Protocol and LocalFsKvBackend implementation (GOAL B)."""

import pytest

from yoitsu_contracts.kv_backend import KvBackend, LocalFsKvBackend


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
