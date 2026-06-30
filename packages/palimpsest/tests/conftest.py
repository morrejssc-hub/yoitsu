"""Shared fixtures for palimpsest tests."""

import os
import sys
from pathlib import Path

import pytest

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

CONTRACTS_SRC = PROJECT_ROOT.parent / "yoitsu-contracts" / "src"
if str(CONTRACTS_SRC) not in sys.path:
    sys.path.insert(0, str(CONTRACTS_SRC))


@pytest.fixture(autouse=True)
def _clear_event_fd(monkeypatch):
    """Keep the agent-unit pipe out of unit tests.

    When tests run inside a palimpsest job (or the env otherwise leaks),
    PALIMPSEST_EVENT_FD would steer runner construction to FdEventEmitter writing
    to a stale fd -> OSError. Tests want the normal (mockable) EventEmitter path.
    """
    monkeypatch.delenv("PALIMPSEST_EVENT_FD", raising=False)
