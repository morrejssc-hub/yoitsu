"""Shared fixtures for integration tests."""

import sys
from pathlib import Path

import pytest

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Add palimpsest src
PALIMPSEST_SRC = PROJECT_ROOT / "palimpsest"
if str(PALIMPSEST_SRC) not in sys.path:
    sys.path.insert(0, str(PALIMPSEST_SRC))

# Add trenni src — trenni is NOT migrated to the monorepo yet; skip any
# integration test that actually needs it rather than erroring at collection.
TRENNI_SRC = PROJECT_ROOT.parent / "trenni"
if TRENNI_SRC.exists() and str(TRENNI_SRC) not in sys.path:
    sys.path.insert(0, str(TRENNI_SRC))

# Add yoitsu-contracts src (monorepo layout: sibling package under packages/)
CONTRACTS_SRC = PROJECT_ROOT.parent / "yoitsu-contracts" / "src"
if str(CONTRACTS_SRC) not in sys.path:
    sys.path.insert(0, str(CONTRACTS_SRC))
