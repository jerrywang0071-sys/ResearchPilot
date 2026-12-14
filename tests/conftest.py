"""Explicit fixtures for tests simulating a dual-protocol loopback server."""

import pytest


@pytest.fixture(autouse=True)
def clear_model_endpoints(monkeypatch):
    """A developer's local model and verifier must not affect offline tests."""
    for name in ("RP_VERIFIER", "RP_REVIEW_SCHEMA"):
        monkeypatch.delenv(name, raising=False)
    for protocol in ("LOCAL", "OPENAI", "ANTHROPIC"):
        for field in ("URL", "MODEL", "KEY"):
            monkeypatch.delenv(f"RP_{protocol}_{field}", raising=False)


@pytest.fixture
def local_protocols(monkeypatch):
    monkeypatch.setenv("RP_LOCAL_URL", "http://127.0.0.1:18086")
    monkeypatch.setenv("RP_LOCAL_MODEL", "qwen3-0.6b")
