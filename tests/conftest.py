"""Pytest fixtures: clean SQLite DB per test, sample manifest/run_results."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

# Use a per-process temp SQLite file. Must be set BEFORE importing core.database.
os.environ.setdefault("DATABASE_URL", "sqlite:///./_test_dra.db")
os.environ.setdefault("TRIAGE_MODE", "heuristic")
os.environ.setdefault("CHROMA_DIR", "./.test_chroma")


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def manifest() -> dict:
    return json.loads((FIXTURES / "manifest.json").read_text())


@pytest.fixture()
def run_results() -> dict:
    return json.loads((FIXTURES / "run_results.json").read_text())


@pytest.fixture(autouse=True)
def _fresh_db():
    from core.database import drop_db, init_db

    drop_db()
    init_db()
    yield
    drop_db()
