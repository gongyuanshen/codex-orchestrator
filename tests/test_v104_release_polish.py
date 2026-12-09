"""v1.0.4 release polish: actionable shim errors on version skew, and a clean pre-upgrade backup directory."""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing

import httpx
import pytest

from orchestrator import __version__
from orchestrator import mcp_shim as shim
from orchestrator import schema_upgrade
from orchestrator.config import Settings
from orchestrator.db import SCHEMA_VERSION


def _health(settings: Settings, **override):
    body = {
        "status": "ok",
        "pid": os.getpid(),
        "port": settings.port,
        "data_dir": str(settings.data_dir),
        "software_version": __version__,
        "schema_version": SCHEMA_VERSION,
        "capabilities": sorted(shim.REQUIRED_CAPABILITIES),
    }
    body.update(override)
    return body


def _serve(monkeypatch, body):
    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        kwargs.pop("trust_env", None)
        return real_client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)), **kwargs)

    monkeypatch.setattr(shim.httpx, "Client", fake_client)


def test_older_daemon_message_names_the_process_and_the_fix(tmp_path, monkeypatch):
    settings = Settings(host="127.0.0.1", port=18999, data_dir=tmp_path)
    _serve(monkeypatch, _health(settings, software_version="1.0.3", schema_version=SCHEMA_VERSION - 1))
    with pytest.raises(shim.UpgradeRequiredError, match="Daemon upgrade required") as info:
        shim.fetch_health(settings)
    text = str(info.value)
    assert f"pid={os.getpid()}" in text and str(tmp_path) in text
    assert "从旧版升级" in text and "older than the running daemon" not in text


def test_newer_daemon_message_tells_the_old_session_to_reopen(tmp_path, monkeypatch):
    settings = Settings(host="127.0.0.1", port=18999, data_dir=tmp_path)
    _serve(monkeypatch, _health(settings, software_version="99.0.0", schema_version=SCHEMA_VERSION + 1))
    with pytest.raises(shim.UpgradeRequiredError, match="Daemon upgrade required") as info:
        shim.fetch_health(settings)
    text = str(info.value)
    assert "older than the running daemon" in text and "open a new Codex session" in text
    assert "An older daemon is still running" not in text


def test_version_key_orders_dotted_versions():
    assert shim._version_key("1.0.10") > shim._version_key("1.0.4") > shim._version_key("1.0.3")
    assert shim._version_key(None) == () < shim._version_key("0.1")


def test_fatal_upgrade_error_is_printed_to_stderr(tmp_path, monkeypatch, capsys):
    settings = Settings(host="127.0.0.1", port=18999, data_dir=tmp_path)
    monkeypatch.setattr(shim, "get_settings", lambda: settings)

    async def boom(cfg):
        raise shim.UpgradeRequiredError("Daemon upgrade required at http://x: an older daemon is still running")

    monkeypatch.setattr(shim, "async_main", boom)
    assert shim.main() == 1
    err = capsys.readouterr().err
    assert err.startswith("tri-orchestrator: Daemon upgrade required") and str(settings.shim_log_path) in err


def test_pre_upgrade_backup_leaves_no_wal_or_shm(tmp_path):
    db_path = tmp_path / "state.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO schema_migrations VALUES (10)")
        conn.commit()
    target = schema_upgrade.backup_database(db_path, tmp_path, from_version=10, to_version=11)
    assert (target / "state.db").is_file()
    assert not (target / "state.db-wal").exists() and not (target / "state.db-shm").exists()
