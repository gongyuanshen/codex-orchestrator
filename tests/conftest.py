import socket

import pytest


@pytest.fixture(autouse=True)
def isolated_runtime_environment(tmp_path, monkeypatch):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    assert port != 18790
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "isolated-codex"))
    monkeypatch.setenv("TRI_ORCH_HOST", "127.0.0.1")
    monkeypatch.setenv("TRI_ORCH_DATA_DIR", str(tmp_path / "isolated-runtime"))
    monkeypatch.setenv("TRI_ORCH_PORT", str(port))
    monkeypatch.delenv("TRI_ORCH_TOOL_TIER", raising=False)
    monkeypatch.delenv("TRI_ORCH_HOST_WAKE", raising=False)
    # Schema 11: every test write must store whole-tree manifests as content-addressed references.
    # Tests that deliberately write the legacy inline format request ``legacy_inline_writes``.
    monkeypatch.setenv("TRI_ORCH_MANIFEST_AUDIT", "1")


@pytest.fixture
def legacy_inline_writes(monkeypatch):
    """Disable the manifest audit triggers for tests that write legacy inline (schema 10) rows on purpose."""
    monkeypatch.setenv("TRI_ORCH_MANIFEST_AUDIT", "0")


@pytest.fixture
def per_step_default(monkeypatch):
    """Runs created in the test default to the pre-1.0.5 per-step integrated gate.

    Modules that pin the legacy semantics (whole-tree integrated PASS per step, stale-evidence recovery)
    or that exercise other lifecycle features on the per-step flow request it; run_final has its own tests.
    """
    monkeypatch.setattr("orchestrator.db.DEFAULT_INTEGRATION_GATE", "per_step")
