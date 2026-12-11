"""Schema 10 -> 11 migration: content-addressed manifests change storage only, never a gate or a payload.

One realistic run (two workspace steps merged, integrated-verified and completed one after another on a
tree large enough for every whole-tree manifest to be externalized) is built once with the current code
(schema 11, references).  ``upgrade.py downgrade`` turns a copy into the exact schema-10 inline format;
copies of that legacy database are then migrated in every way the release supports and compared with
the original row by row, gate by gate and payload by payload.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from orchestrator import db as db_module
from orchestrator import manifest_store as ms
from orchestrator import schema_upgrade
from orchestrator.artifacts import digest
from orchestrator.board import BoardService, _strip_artifact_manifests
from orchestrator.config import Settings
from orchestrator.daemon import _run_gc_cli, create_app
from orchestrator.db import Database, SchemaUpgradeRequired
from orchestrator.rpc_handlers import EventBus, RpcDispatcher
from orchestrator.workflow import WorkflowService
from orchestrator.workspace_mgr import WorkspaceManager

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")


REPO = Path(__file__).resolve().parents[1]
FIXED_NOW = 1_900_000_000.0


def _upgrade():
    spec = importlib.util.spec_from_file_location("schema11_upgrade", REPO / "scripts" / "upgrade.py")
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _copy_db(source: Path, target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "state.db"
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    return target


def _schema(path: Path) -> int:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """Run the real two-step workflow once (isolated env, audit on) and return its paths."""
    from test_fix1_stale_evidence import _sequential_run

    root = tmp_path_factory.mktemp("schema11")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CODEX_HOME", str(root / "isolated-codex"))
        mp.setenv("TRI_ORCH_DATA_DIR", str(root / "isolated-runtime"))
        mp.setenv("TRI_ORCH_HOST", "127.0.0.1")
        mp.setenv("TRI_ORCH_PORT", str(_free_port()))
        mp.setenv("TRI_ORCH_MANIFEST_AUDIT", "1")
        # Module scope runs before the per-test per_step_default fixture.
        mp.setattr("orchestrator.db.DEFAULT_INTEGRATION_GATE", "per_step")
        project = root / "project"
        (project / "pkg").mkdir(parents=True)
        (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        (project / "lib.py").write_text("LIB = 1\n", encoding="utf-8")
        (project / "util.py").write_text("UTIL = 1\n", encoding="utf-8")
        for index in range(40):
            (project / "pkg" / f"module_{index:03d}.py").write_text(f"N = {index}\n", encoding="utf-8")
        settings = Settings(data_dir=root / "data", port_range=(29350, 29390))
        with Database(settings=settings) as database:
            board = BoardService(database, settings)
            dispatcher = RpcDispatcher(database, board, WorkspaceManager(database, settings), EventBus())

            def rpc(tool: str, **kwargs: Any) -> dict[str, Any]:
                return dispatcher.dispatch(tool, kwargs)

            rpc.dispatcher = dispatcher  # type: ignore[attr-defined]
            rid, steps, _merges = _sequential_run((project, database, rpc), root, 2, "sess-schema11")
            with database.read_connection() as conn:
                refs = conn.execute("SELECT COUNT(*) FROM workflow_steps WHERE instr(checkpoint_json, '\"$manifest\"')"
                                    ).fetchone()[0]
            assert refs == 2, "fixture tree too small to externalize manifests"
        yield {"root": root, "project": project, "settings": settings, "run_id": rid,
               "steps": [s["id"] for s in steps], "db": settings.db_path}


@pytest.fixture
def legacy(built, tmp_path):
    """A schema-10 inline copy produced by upgrade.py downgrade (the v1.0.3 on-disk format)."""
    data = tmp_path / "legacy"
    _copy_db(built["db"], data)
    report = _upgrade().downgrade(data, port=_free_port(), to_schema=10)
    assert report["status"] == "downgraded_service_stopped" and report["rows_rewritten"] > 0
    assert _schema(data / "state.db") == 10
    return data / "state.db"


def _rows(path: Path, table: str, column: str) -> list[tuple]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        names = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        rows = conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid").fetchall()
    index = names.index(column) + 1
    return [(row[:index] + row[index + 1:], row[index]) for row in rows]


def _expanded_rows(path: Path, table: str, column: str, kind: str) -> list[tuple]:
    upgrade = _upgrade()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        has_blobs = conn.execute("SELECT 1 FROM sqlite_master WHERE name='manifest_blobs'").fetchone()
        reader = upgrade.BlobReader(conn) if has_blobs else None
        out = []
        for other, text in _rows(path, table, column):
            value = json.loads(text)
            out.append((other, reader.expand(kind, value) if reader else value))
    return out


def _assert_same_rows(a: Path, b: Path) -> None:
    for table, column, kind in ms.MANIFEST_COLUMNS:
        assert _expanded_rows(a, table, column, kind) == _expanded_rows(b, table, column, kind), table


def test_downgrade_produces_inline_schema10_rows_equal_to_the_original(built, legacy):
    _assert_same_rows(built["db"], legacy)
    with closing(sqlite3.connect(legacy)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not {"manifest_blobs", "manifest_compaction"} & tables
        for table, column, _kind in ms.MANIFEST_COLUMNS:
            assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE instr({column}, '$manifest')").fetchone()[0] == 0
        # Steps and artifacts are back in the canonical _json text v1.0.3 wrote.
        for table, column in (("workflow_steps", "checkpoint_json"), ("workflow_artifacts", "descriptor_json")):
            for (text,) in conn.execute(f"SELECT {column} FROM {table}"):
                assert text == ms._dump_canonical(json.loads(text))
    assert os.path.getsize(legacy) > 0


def _migrate(path: Path, settings: Settings, **compact: Any) -> dict:
    with Database(path, settings=settings) as database:
        return database.compact_manifests(budget_sec=None, **compact)


def test_compaction_preserves_rows_is_idempotent_and_shrinks(built, legacy, tmp_path):
    upgrade = _upgrade()
    before = upgrade.database_snapshot(legacy)
    state_before = _copy_db(legacy, tmp_path / "before")
    result = _migrate(legacy, built["settings"])
    assert result["done"] and result["rewritten"] > 0 and result["blobs_added"] > 0
    assert _schema(legacy) == 11
    upgrade.require_old_rows(legacy, before, state_before)
    _assert_same_rows(built["db"], legacy)
    with Database(legacy, settings=built["settings"]) as database:
        conn = database.connect()
        changes = conn.total_changes
        again = database.compact_manifests(budget_sec=None)
        assert again["done"] and again["rewritten"] == 0 and again["blobs_added"] == 0
        assert conn.total_changes == changes
        assert database.verify_compaction() == []
    with closing(sqlite3.connect(legacy)) as conn:
        inline = sum(len(t) for (t,) in conn.execute("SELECT checkpoint_json FROM workflow_steps"))
    with closing(sqlite3.connect(state_before)) as conn:
        old_inline = sum(len(t) for (t,) in conn.execute("SELECT checkpoint_json FROM workflow_steps"))
    assert inline < old_inline / 2


def test_compaction_batch_failure_rolls_back_and_resumes(built, legacy, tmp_path, monkeypatch):
    upgrade = _upgrade()
    before = upgrade.database_snapshot(legacy)
    state_before = _copy_db(legacy, tmp_path / "before")
    calls = {"n": 0}
    original = Database._compact_text

    def failing(self, conn, kind, text, verified):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("injected crash in batch 3")
        return original(self, conn, kind, text, verified)

    monkeypatch.setattr(Database, "_compact_text", failing)
    with Database(legacy, settings=built["settings"]) as database:
        with pytest.raises(RuntimeError, match="batch 3"):
            database.compact_manifests(budget_sec=None, batch_bytes=1)
        status = database.manifest_compaction_status()
        assert not status["done"] and status["remaining_rows"] > 0
        _assert_same_rows(built["db"], legacy)  # two committed batches + one rolled back: still equivalent
        monkeypatch.setattr(Database, "_compact_text", original)
        assert database.compact_manifests(budget_sec=None, batch_bytes=1)["done"]
    upgrade.require_old_rows(legacy, before, state_before)
    _assert_same_rows(built["db"], legacy)


def test_phase_a_failure_leaves_schema10_untouched(built, legacy, monkeypatch):
    upgrade = _upgrade()
    before = upgrade.database_snapshot(legacy)

    def boom(_conn):
        raise RuntimeError("injected phase A failure")

    monkeypatch.setattr(db_module, "_install_manifest_audit", boom)
    with pytest.raises(RuntimeError, match="phase A"):
        Database(legacy, settings=built["settings"])
    assert upgrade.database_snapshot(legacy) == before and _schema(legacy) == 10


# ---------------------------------------------------------------------------
# Gates and payloads: references, inline rows and a mix give identical results
# ---------------------------------------------------------------------------


def _gate_facts(database: Database, settings: Settings, run_id: str) -> dict:
    wf = WorkflowService(database)
    mgr = WorkspaceManager(database, settings)
    facts: dict[str, Any] = {}

    def outcome(fn, *args):
        try:
            value = fn(*args)
        except Exception as exc:  # the exact class and message are part of the gate contract
            return [type(exc).__name__, str(exc)]
        return ["ok", value]

    steps = wf._steps(run_id)
    for step in steps:
        facts[f"integrated:{step['step_key']}"] = outcome(lambda s=step: wf._valid_verification(s, "integrated")["id"])
        if (step["checkpoint"].get("admission") or {}).get("dependencies"):
            facts[f"admitted:{step['step_key']}"] = outcome(lambda s=step: digest(wf._admitted_manifest(s)))
        facts[f"checkpoint:{step['step_key']}"] = digest(step["checkpoint"])
    with database.read_connection() as conn:
        artifact_ids = [r[0] for r in conn.execute(
            "SELECT a.id FROM workflow_artifacts a JOIN workflow_steps s ON s.id=a.step_id WHERE s.run_id=? "
            "ORDER BY a.rowid", (run_id,))]
    for artifact_id in artifact_ids:
        artifact = wf._artifact(artifact_id)
        facts[f"artifact:{artifact_id}"] = [
            wf._artifact_current(artifact), digest(artifact["descriptor"]) == artifact["digest"],
            outcome(lambda a=artifact: digest(wf._frozen_manifest(a))),
            _strip_artifact_manifests(artifact),
        ]
    for ws in database.list_workspaces(run_id=run_id):
        status = mgr.workspace_status(ws["id"])
        facts[f"workspace:{ws['worker_name']}"] = [
            {k: status.get(k) for k in ("dirty", "has_uncommitted_changes", "added_files", "modified_files",
                                        "deleted_files", "uncommitted_files")},
            outcome(lambda w=ws: {k: v for k, v in mgr.workspace_gc_safety(w["id"]).items()}),
            outcome(lambda w=ws: [{k: v for k, v in (x or {}).items()} for x in mgr.workspace_storage_checks(w)]),
            digest(ws["snapshot_manifest"]),
        ]
    facts["completion"] = outcome(lambda: wf.require_completion(run_id))
    facts["stale"] = wf.stale_completion_evidence(run_id)
    facts["stale_scan_complete"] = wf.stale_scan(run_id).complete
    return facts


def _payloads(database: Database, settings: Settings, run_id: str, monkeypatch) -> dict:
    # A private MonkeyPatch: undoing the shared fixture would also drop the isolated test environment.
    with pytest.MonkeyPatch.context() as frozen:
        frozen.setattr(time, "time", lambda: FIXED_NOW)
        board = BoardService(database, settings)
        out = {
            "board_compact": board.board_status(run_id, compact=True, now=FIXED_NOW),
            "board_full": board.board_status(run_id, now=FIXED_NOW),
            "summary": WorkflowService(database).summary(run_id),
            "hook": board.hook_projection(run_id, now=FIXED_NOW),
        }
        with TestClient(create_app(settings, db=database, start_watchdog=False, start_gc=False,
                                   codex_watch_interval_sec=0)) as client:
            out["runs"] = client.get("/api/runs").json()
            out["snapshot"] = client.get(f"/api/runs/{run_id}/snapshot").json()
            out["export_json"] = client.get(f"/api/runs/{run_id}/export", params={"format": "json"}).text
            out["export_md"] = client.get(f"/api/runs/{run_id}/export", params={"format": "md"}).text
    out["hook"].pop("elapsed_ms", None)
    return json.loads(json.dumps(out, sort_keys=True, default=str))


def test_gates_and_payloads_identical_for_refs_inline_mixed_and_migrated(built, legacy, tmp_path, monkeypatch):
    settings, run_id = built["settings"], built["run_id"]
    original = _copy_db(built["db"], tmp_path / "original")
    with Database(original, settings=settings) as database:
        expected_gates = _gate_facts(database, settings, run_id)
        expected_payloads = _payloads(database, settings, run_id, monkeypatch)
    assert [e["step_key"] for e in expected_gates["stale"]] == ["s1"]  # a later whole-tree merge made s1 stale
    assert expected_gates["completion"][0] == "StaleVerificationEvidence"

    # Inline rows read by schema-11 code (phase A only), then a mix of inline and reference rows.
    with Database(legacy, settings=settings) as database:
        assert not database.manifest_compaction_status()["done"]
        assert _gate_facts(database, settings, run_id) == expected_gates
        assert _payloads(database, settings, run_id, monkeypatch) == expected_payloads
        database.compact_manifests(budget_sec=0.0, batch_bytes=1)
        database.compact_manifests(budget_sec=0.0, batch_bytes=1)
        assert not database.manifest_compaction_status()["done"]
        assert _gate_facts(database, settings, run_id) == expected_gates
        assert database.compact_manifests(budget_sec=None)["done"]
        database.manifests.clear_cache()
        assert _gate_facts(database, settings, run_id) == expected_gates
        assert _payloads(database, settings, run_id, monkeypatch) == expected_payloads


def test_live_tree_change_is_detected_the_same_way_after_migration(built, legacy, tmp_path):
    settings, run_id = built["settings"], built["run_id"]
    _migrate(legacy, settings)
    target = built["project"] / "pkg" / "module_007.py"
    original = target.read_text(encoding="utf-8")
    try:
        target.write_text("N = 'changed'\n", encoding="utf-8")
        results = []
        for path in (built["db"], legacy):
            copy = _copy_db(path, tmp_path / f"copy{len(results)}")
            with Database(copy, settings=settings) as database:
                wf = WorkflowService(database)
                results.append(([(e["step_key"], e.get("changed_paths")) for e in wf.stale_completion_evidence(run_id)],
                                _gate_facts(database, settings, run_id)["completion"]))
        assert results[0] == results[1]
        assert {key for key, _paths in results[0][0]} == {"s1", "s2"}
        assert any("pkg/module_007.py" in (paths or []) for _key, paths in results[0][0])
    finally:
        target.write_text(original, encoding="utf-8")


# ---------------------------------------------------------------------------
# Blob GC
# ---------------------------------------------------------------------------


def test_blob_gc_only_deletes_old_unreferenced_blobs(built, tmp_path):
    path = _copy_db(built["db"], tmp_path / "gc")
    with Database(path, settings=built["settings"]) as database:
        assert database.manifest_compaction_status()["done"]
        with database.read_connection() as conn:
            live = {r[0] for r in conn.execute("SELECT digest FROM manifest_blobs")}
        orphan_manifest = {f"orphan/{i}.py": "%064x" % i for i in range(30)}
        with database.transaction() as conn:
            orphan = database.manifests.put(conn, orphan_manifest)["$manifest"]
        later = time.time() + 3600
        assert database.gc_manifest_blobs(now=time.time()) == 0  # inside the grace period
        assert database.gc_manifest_blobs(now=later) == 1
        with database.read_connection() as conn:
            remaining = {r[0] for r in conn.execute("SELECT digest FROM manifest_blobs")}
        assert remaining == live and orphan not in remaining

        # A packet revision keeps merge_history (its blobs stay); resetting checkpoints orphans the rest.
        run_id = built["run_id"]
        with database.read_connection() as conn:
            kept = ms.iter_refs_in_text(r[0] for r in conn.execute(
                "SELECT json_extract(checkpoint_json, '$.merge_history') FROM workflow_steps WHERE run_id=?", (run_id,)))
        with database.transaction() as conn:
            # What save_task_packet does to executed workflow4/5 steps: keep merge_history, drop the rest.
            for step_id, text in conn.execute("SELECT id, checkpoint_json FROM workflow_steps WHERE run_id=?",
                                              (run_id,)).fetchall():
                checkpoint = json.loads(text)
                retained = {k: checkpoint[k] for k in ("merge_history", "execution_kind") if k in checkpoint}
                conn.execute("UPDATE workflow_steps SET checkpoint_json=? WHERE id=?",
                             (database.dump_checkpoint(conn, retained), step_id))
        database.gc_manifest_blobs(now=later)
        with database.read_connection() as conn:
            remaining = {r[0] for r in conn.execute("SELECT digest FROM manifest_blobs")}
            referenced = set()
            for table, column, _kind in ms.MANIFEST_COLUMNS:
                referenced |= ms.iter_refs_in_text(r[0] for r in conn.execute(f"SELECT {column} FROM {table}"))
        assert kept and kept <= remaining and referenced <= remaining
        with database.transaction() as conn:
            conn.execute("UPDATE workflow_steps SET checkpoint_json='{}'")
            conn.execute("UPDATE workflow_artifacts SET descriptor_json='{}'")
            conn.execute("UPDATE workspaces SET snapshot_manifest_json='{}'")
        assert database.gc_manifest_blobs(now=later) == len(remaining)
        with database.read_connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM manifest_blobs").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Start-up paths
# ---------------------------------------------------------------------------


def test_daemon_start_upgrades_schema10_with_a_verified_backup(built, legacy, tmp_path):
    data = legacy.parent
    settings = Settings(data_dir=data, port=_free_port())
    assert db_module.require_runtime_schema(settings.db_path, auto_upgrade_from=frozenset({10})) == "auto"
    with pytest.raises(SchemaUpgradeRequired):
        db_module.require_runtime_schema(settings.db_path)
    with pytest.raises(SchemaUpgradeRequired):  # --gc stays strict
        _run_gc_cli(settings, dry_run=False, include_all_completed=False)
    with TestClient(create_app(settings, start_watchdog=False, start_gc=False, codex_watch_interval_sec=0)) as client:
        health = client.get("/api/health").json()
        assert health["schema_version"] == 11 and "manifest_store_v1" in health["capabilities"]
        assert health["manifest_compaction"] == {"done": True, "remaining_rows": 0}
        state = client.app.state
        assert state.schema_upgrade["from_schema"] == 10
    assert _schema(settings.db_path) == 11
    assert not (data / schema_upgrade.PROGRESS_FILENAME).exists()
    [backup_dir] = [p for p in (data / "backups").iterdir() if p.name.startswith("schema10-to-11-")]
    marker = json.loads((backup_dir / "backup.json").read_text(encoding="utf-8"))
    assert marker["from_schema"] == 10 and marker["to_schema"] == 11
    assert _schema(backup_dir / "state.db") == 10
    _assert_same_rows(built["db"], settings.db_path)
    with closing(sqlite3.connect(backup_dir / "state.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM workflow_steps WHERE instr(checkpoint_json, '$manifest')"
                            ).fetchone()[0] == 0
    # The next start is a no-op upgrade (no second backup).
    with TestClient(create_app(settings, start_watchdog=False, start_gc=False, codex_watch_interval_sec=0)):
        pass
    assert len([p for p in (data / "backups").iterdir() if p.name.startswith("schema10-to-11-")]) == 1


def _upgrade_backups(data: Path) -> list[Path]:
    root = data / "backups"
    return sorted(p for p in root.iterdir() if p.name.startswith("schema10-to-11-")) if root.is_dir() else []


def test_failed_phase_a_start_does_not_pile_up_backups(built, legacy):
    """Regression: every start that failed after the backup (e.g. another process holding the write lock
    past busy_timeout) left another full-size backup directory behind while the DB stayed at schema 10."""
    data = legacy.parent
    settings = Settings(data_dir=data, port=_free_port())
    holder = sqlite3.connect(legacy, timeout=0.1, isolation_level=None)
    try:
        holder.execute("BEGIN IMMEDIATE")
        for _attempt in range(2):
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                with TestClient(create_app(settings, start_watchdog=False, start_gc=False,
                                           codex_watch_interval_sec=0)):
                    pytest.fail("phase A ran while another connection held the write lock")
            assert _upgrade_backups(data) == []
            assert not (data / schema_upgrade.PROGRESS_FILENAME).exists()
            assert _schema(legacy) == 10
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    with TestClient(create_app(settings, start_watchdog=False, start_gc=False, codex_watch_interval_sec=0)):
        pass
    assert _schema(legacy) == 11 and len(_upgrade_backups(data)) == 1


def test_failed_backup_leaves_no_partial_directory(built, legacy, monkeypatch):
    data = legacy.parent

    def boom(_path):
        raise OSError("injected failure while hashing the backup")

    monkeypatch.setattr(schema_upgrade, "_sha256_file", boom)
    with pytest.raises(OSError, match="injected"):
        schema_upgrade.begin_auto_upgrade(legacy, data)
    assert _upgrade_backups(data) == [] and not (data / schema_upgrade.PROGRESS_FILENAME).exists()
    assert _schema(legacy) == 10


def test_abandon_keeps_the_backup_once_the_db_was_migrated(built, legacy, tmp_path):
    data = legacy.parent
    info = schema_upgrade.begin_auto_upgrade(legacy, data)
    [backup] = _upgrade_backups(data)
    with Database(legacy, settings=built["settings"]):
        pass  # phase A committed: the backup is now the only schema-10 copy
    schema_upgrade.abandon_auto_upgrade(legacy, data, info)
    assert _upgrade_backups(data) == [backup]
    # Never deletes anything outside <data>/backups.
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert schema_upgrade.discard_backup(outside, data) is False and outside.is_dir()


def test_low_disk_refusal_names_the_shortfall_and_does_not_send_users_to_a_bigger_path(built, legacy, monkeypatch):
    """Regression: the refusal said "free space or use scripts/upgrade.py", but the offline path needs more."""
    data = legacy.parent
    monkeypatch.setattr(schema_upgrade, "_free_bytes", lambda _path: 10 * schema_upgrade.MIB)
    with pytest.raises(SchemaUpgradeRequired) as info:
        schema_upgrade.begin_auto_upgrade(legacy, data)
    message = str(info.value)
    assert "or use scripts/upgrade.py" not in message
    assert "10 MiB free" in message and "Free at least" in message and "--backup-dir" in message
    assert "needs more, not less" in message
    assert _upgrade_backups(data) == [] and not (data / schema_upgrade.PROGRESS_FILENAME).exists()


def test_upgrade_script_checks_free_space_before_copying(built, legacy, tmp_path, monkeypatch):
    upgrade = _upgrade()
    data = _offline_data(legacy, tmp_path)
    port = _free_port()
    target = _target_package(tmp_path)
    monkeypatch.setattr(upgrade, "_free_bytes", lambda _path: 1 * upgrade.MIB)
    with pytest.raises(upgrade.UpgradeError, match="Not enough free disk space for upgrade.py prepare"):
        upgrade.prepare(REPO / "plugin", target, data, tmp_path / "backup", port=port)
    assert not (tmp_path / "backup").exists()
    monkeypatch.undo()
    upgrade.prepare(REPO / "plugin", target, data, tmp_path / "backup", port=port)
    monkeypatch.setattr(upgrade, "_free_bytes", lambda _path: 1 * upgrade.MIB)
    before = upgrade.database_snapshot(data / "state.db")
    with pytest.raises(upgrade.UpgradeError, match="Not enough free disk space for upgrade.py apply"):
        upgrade.apply(tmp_path / "backup", database_only=True)
    assert not (tmp_path / "backup" / "apply-started.json").exists()
    assert not (tmp_path / "backup" / "state-candidate.db").exists()
    assert upgrade.database_snapshot(data / "state.db") == before


def test_startup_budget_leaves_the_rest_to_the_background_compactor(built, legacy, monkeypatch):
    settings = Settings(data_dir=legacy.parent, port=_free_port())
    monkeypatch.setenv("TRI_ORCH_STARTUP_COMPACT_SEC", "0")
    with TestClient(create_app(settings, start_watchdog=False, start_gc=False, codex_watch_interval_sec=0)) as client:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if client.get("/api/health").json()["manifest_compaction"]["done"]:
                break
            time.sleep(0.05)
        assert client.get("/api/health").json()["manifest_compaction"]["done"]
    _assert_same_rows(built["db"], settings.db_path)


def test_schema9_still_refused_and_shim_spawns_for_schema10(built, legacy, monkeypatch, tmp_path):
    from orchestrator import mcp_shim
    from test_schema10_migration import _schema9_fixture

    old = tmp_path / "old"
    old.mkdir()
    _schema9_fixture(old / "state.db", tmp_path / "workspace9")
    with pytest.raises(SchemaUpgradeRequired):
        db_module.require_runtime_schema(old / "state.db", auto_upgrade_from=schema_upgrade.AUTO_UPGRADE_FROM)
    with pytest.raises(RuntimeError, match=r"scripts/upgrade\.py"):
        with TestClient(create_app(Settings(data_dir=old, port=_free_port()), start_watchdog=False)):
            pytest.fail("schema 9 reached daemon startup")

    spawned = []

    class Proc:
        pid = 1

        @staticmethod
        def poll():
            return 1

    def fake_spawn(cfg):
        spawned.append(cfg.db_path)
        return Proc()

    monkeypatch.setattr(mcp_shim, "_spawn_detached_daemon", fake_spawn)
    with pytest.raises(RuntimeError, match="exited prematurely"):
        mcp_shim.ensure_daemon_running(Settings(data_dir=legacy.parent, port=_free_port()))
    assert spawned == [legacy]


def test_shim_waits_while_an_upgrade_is_in_progress(tmp_path, monkeypatch):
    schema_upgrade.write_progress(tmp_path, "backup")
    progress = schema_upgrade.upgrade_in_progress(tmp_path)
    assert progress and progress["pid"] == os.getpid() and progress["phase"] == "backup"
    (tmp_path / schema_upgrade.PROGRESS_FILENAME).write_text(json.dumps({"pid": 0, "started_at": 1}), "utf-8")
    assert schema_upgrade.upgrade_in_progress(tmp_path) is None


def test_old_reader_rejects_schema11(built, tmp_path, monkeypatch):
    path = _copy_db(built["db"], tmp_path / "eleven")
    upgrade = _upgrade()
    before = upgrade.database_snapshot(path)
    monkeypatch.setattr(db_module, "SCHEMA_VERSION", 10)
    with pytest.raises(RuntimeError, match="Database schema 11 is newer than supported 10"):
        db_module.require_runtime_schema(path)
    with pytest.raises(ValueError, match="Database schema 11 is newer than supported 10"):
        Database(path, settings=built["settings"])
    assert upgrade.database_snapshot(path) == before


# ---------------------------------------------------------------------------
# scripts/upgrade.py
# ---------------------------------------------------------------------------


def _offline_data(legacy: Path, tmp_path: Path) -> Path:
    data = tmp_path / "data"
    _copy_db(legacy, data)
    with closing(sqlite3.connect(data / "state.db")) as conn, conn:
        conn.execute("UPDATE runs SET status='archived'")
    return data


def _target_package(tmp_path: Path, version: str = "1.0.3", schema: int = 10, name: str = "old-package") -> Path:
    target = tmp_path / name
    (target / ".codex-plugin").mkdir(parents=True)
    (target / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"name": "tri-orchestrator", "version": version}), encoding="utf-8")
    (target / "src" / "orchestrator").mkdir(parents=True)
    (target / "src" / "orchestrator" / "db.py").write_text(f"SCHEMA_VERSION = {schema}\n", encoding="utf-8")
    return target


def test_upgrade_script_apply_rollback_compact_downgrade(built, legacy, tmp_path):
    upgrade = _upgrade()
    data = _offline_data(legacy, tmp_path)
    port = _free_port()
    target = _target_package(tmp_path)
    prepared = upgrade.prepare(REPO / "plugin", target, data, tmp_path / "backup", port=port)
    assert prepared["supported_schema"] == 11 and prepared["database_before"]["schema_version"] == 10
    size_before = os.path.getsize(data / "state.db")
    applied = upgrade.apply(tmp_path / "backup", database_only=True)
    assert applied["database_after"]["schema_version"] == 11
    upgrade.require_old_rows(data / "state.db", prepared["database_before"], tmp_path / "backup" / "state-before.db")
    assert os.path.getsize(data / "state.db") < size_before
    with closing(sqlite3.connect(data / "state.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM manifest_compaction WHERE completed_at IS NULL").fetchone()[0] == 0
    assert upgrade.rollback(tmp_path / "backup")["status"] == "rolled_back_service_stopped"
    assert upgrade.database_snapshot(data / "state.db") == prepared["database_before"]

    # Start-up style partial compaction, finished offline by `compact`, then `downgrade` back to 10.
    with Database(data / "state.db", settings=built["settings"]) as database:
        database.compact_manifests(budget_sec=0.0, batch_bytes=1)
    report = upgrade.compact(data, port=port)
    assert report["compaction"]["done"] and report["size_after"] <= report["size_before"]
    down = upgrade.downgrade(data, port=port, to_schema=10)
    assert down["schema_version"] == 10 and Path(down["backup_dir"], "state.db").is_file()
    assert _schema(Path(down["backup_dir"]) / "state.db") == 11
    _assert_same_rows(legacy, data / "state.db")
    with pytest.raises(upgrade.UpgradeError, match="schema 11"):
        upgrade.downgrade(data, port=port, to_schema=10)
    with pytest.raises(upgrade.UpgradeError, match="Only --to-schema 10"):
        upgrade.downgrade(data, port=port, to_schema=9)


def test_upgrade_apply_fails_when_a_blob_is_tampered(built, legacy, tmp_path, monkeypatch):
    upgrade = _upgrade()
    data = _offline_data(legacy, tmp_path)
    target = _target_package(tmp_path)
    upgrade.prepare(REPO / "plugin", target, data, tmp_path / "backup", port=_free_port())
    original_vacuum = upgrade._vacuum

    def tamper_then_vacuum(path):
        with closing(sqlite3.connect(path)) as conn, conn:
            digest_hex, body = conn.execute("SELECT digest, body FROM manifest_blobs LIMIT 1").fetchone()
            obj = json.loads(__import__("zlib").decompress(body))
            obj[next(iter(obj))] = "0" * 64
            text = ms.canonical_text(obj).encode()
            conn.execute("UPDATE manifest_blobs SET body=?, raw_len=? WHERE digest=?",
                         (__import__("zlib").compress(text), len(text), digest_hex))
        original_vacuum(path)

    monkeypatch.setattr(upgrade, "_vacuum", tamper_then_vacuum)
    before = upgrade.database_snapshot(data / "state.db")
    with pytest.raises(upgrade.UpgradeError, match="digest mismatch"):
        upgrade.apply(tmp_path / "backup", database_only=True)
    assert upgrade.database_snapshot(data / "state.db") == before


def test_same_version_cache_guard(built, legacy, tmp_path):
    upgrade = _upgrade()
    data = _offline_data(legacy, tmp_path)
    from orchestrator import __version__ as staged_version

    # The installed cache dir carries the same version number as the package being staged, but an older schema.
    target = _target_package(tmp_path, version=staged_version, schema=10, name=staged_version)
    upgrade.prepare(REPO / "plugin", target, data, tmp_path / "backup", port=_free_port())
    with pytest.raises(upgrade.UpgradeError, match="same version needs schema 11"):
        upgrade.apply(tmp_path / "backup")
    assert _schema(data / "state.db") == 10


# ---------------------------------------------------------------------------
# No re-bloat: many sequential whole-tree merges store each distinct manifest once
# ---------------------------------------------------------------------------


def test_sequential_merges_do_not_rebloat(tmp_path, monkeypatch):
    import test_fix1_stale_evidence as fix1

    files = int(os.environ.get("TRI_ORCH_REBLOAT_FILES", "5000"))
    project = tmp_path / "project"
    (project / "tree").mkdir(parents=True)
    for index in range(files):
        sub = project / "tree" / f"d{index // 500:02d}"
        sub.mkdir(exist_ok=True)
        (sub / f"f{index:05d}.txt").write_text(f"{index}\n", encoding="utf-8")
    plan = tuple((f"s{i}", f"coder_{i}", f"verifier_{i}", f"AC-{i}", f"file{i}.py", f"V{i} = 2") for i in range(1, 7))
    for _key, _o, _v, _c, filename, _t in plan:
        (project / filename).write_text("V = 1\n", encoding="utf-8")
    monkeypatch.setattr(fix1, "_STEPS", plan)
    settings = Settings(data_dir=tmp_path / "data", port_range=(29400, 29440))
    with Database(settings=settings) as database:
        dispatcher = RpcDispatcher(database, BoardService(database, settings), WorkspaceManager(database, settings),
                                   EventBus())

        def rpc(tool: str, **kwargs: Any) -> dict[str, Any]:
            return dispatcher.dispatch(tool, kwargs)

        rpc.dispatcher = dispatcher  # type: ignore[attr-defined]
        fix1._sequential_run((project, database, rpc), tmp_path, 6, "sess-rebloat")
        with database.read_connection() as conn:
            max_cp = conn.execute("SELECT MAX(length(checkpoint_json)) FROM workflow_steps").fetchone()[0]
            max_desc = conn.execute(
                "SELECT MAX(length(json_remove(descriptor_json, '$.verification_manifest.commands'))) "
                "FROM workflow_artifacts").fetchone()[0]
            blob_count = conn.execute("SELECT COUNT(*) FROM manifest_blobs").fetchone()[0]
            distinct: set[str] = set()
            for table, column, kind in ms.MANIFEST_COLUMNS:
                for (text,) in conn.execute(f"SELECT {column} FROM {table}"):
                    expanded = database.manifests.expand(kind, json.loads(text))
                    distinct |= {digest(leaf) for leaf in ms.iter_leaves(kind, expanded)
                                 if isinstance(leaf, dict) and len(ms.canonical_text(leaf).encode()) >= 1024}
        assert max_cp <= 64 * 1024 and max_desc <= 64 * 1024
        assert blob_count == len(distinct)


def test_upgrade_cli_reports_upgrade_errors_without_a_traceback(tmp_path):
    import subprocess

    result = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "upgrade.py"), "downgrade", "--data-dir", str(tmp_path), "--to-schema", "9"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    payload = json.loads(result.stderr)
    assert payload == {"ok": False, "action": "downgrade", "error": "Only --to-schema 10 is supported"}
