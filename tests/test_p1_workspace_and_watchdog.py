"""Tests for P1/P3 workspace-engine fixes: B1 (plan_readiness & watchdog), B2 (terminal cleanup & failed GC),
B5 (two-phase workspace checkout), and B10 (_merge_git_gated post-finish exception handling)."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from orchestrator import workspace_mgr as wm_mod
from orchestrator.board import BoardService
from orchestrator.config import Settings
from orchestrator.db import Database
from orchestrator.gc import collect_storage_report, run_gc
from orchestrator.watchdog import StallWatchdog
from orchestrator.workflow import WorkflowConflictError, WorkflowService
from orchestrator.workspace_mgr import (
    WORKSPACES_DIRNAME,
    PreparedWorkspaceCheckout,
    WorkspaceCleanupGuardError,
    WorkspaceGitError,
    WorkspaceManager,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    _git(repo_dir, "config", "user.name", "Test User")
    _git(repo_dir, "config", "user.email", "test@example.invalid")
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "initial")
    return repo_dir


def _make_env(
    tmp_path: Path,
    project: Path,
    *,
    workflow_version: int = 5,
    port_range: tuple[int, int] = (29300, 29340),
) -> tuple[Settings, Database, BoardService, WorkspaceManager, WorkflowService, dict[str, Any]]:
    settings = Settings(data_dir=tmp_path / "data", port_range=port_range)
    db = Database(settings=settings)
    board = BoardService(db, settings)
    mgr = WorkspaceManager(db, settings)
    wf = WorkflowService(db)
    run = db.create_run(mode="swarm", title="p1-test", project_root=project)
    if workflow_version != 5:
        with db.transaction() as conn:
            conn.execute("UPDATE runs SET workflow_version=? WHERE id=?", (workflow_version, run["id"]))
        run = db.get_run(run["id"])
        assert run is not None
    return settings, db, board, mgr, wf, run


def _create_approved_workflow5_merged_workspace(
    tmp_path: Path,
    project: Path,
    *,
    is_git: bool,
    git_backend: str = "clone",
    run_status_after: str | None = None,
) -> tuple[Settings, Database, WorkspaceManager, WorkflowService, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Run a strict workflow5 step (v2-compatible verification without external runner) through merge & integrated PASS."""
    # Use workflow_version=2 so capture/record does not require subprocess verification receipts,
    # while still exercising WorkflowService.require_integrated (any workflow_version != 0)!
    settings, db, _board, mgr, wf, run = _make_env(tmp_path, project, workflow_version=2)
    run_id = run["id"]
    db.save_task_packet(
        run_id,
        title="Packet",
        goal="Ship app.py change",
        file_ownership={"coder": ["app.py"]},
        acceptance_criteria=["AC-1"],
    )
    db.upsert_worker(run_id, "coder", role="coder", agent_id="/root/coder")
    db.upsert_worker(run_id, "verifier", role="verifier", agent_id="/root/verifier")
    ws = mgr.workspace_create(run_id, "coder", copy_env=False, git_backend=git_backend)
    ws_path = Path(ws["path"])

    step = wf.step_save(run_id, "step-1", "coder", "verifier", workspace_id=ws["id"], criteria=["AC-1"])
    for action in ("dispatch", "accept"):
        step = wf.step_advance(step["id"], action, step["revision"])

    (ws_path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    if is_git:
        _git(ws_path, "add", "app.py")
        _git(ws_path, "commit", "-m", "update app")

    step = wf.step_advance(step["id"], "submit", step["revision"])
    evidence = tmp_path / "evidence.txt"
    evidence.write_text("evidence ok\n", encoding="utf-8")

    cand_art = wf.capture(step["id"], "candidate")
    wf.record(
        step["id"],
        cand_art["id"],
        "verifier",
        "PASS",
        [{"criterion": "AC-1", "status": "PASS"}],
        [str(evidence)],
        "cand-pass",
    )

    merge_res = mgr.workspace_merge(ws["id"])
    assert merge_res["merged"] is True
    step = wf.get_step(step["id"])
    assert step["state"] == "integrated_review"

    int_art = wf.capture(step["id"], "integrated")
    wf.record(
        step["id"],
        int_art["id"],
        "verifier",
        "PASS",
        [{"criterion": "AC-1", "status": "PASS"}],
        [str(evidence)],
        "int-pass",
    )
    step = wf.step_advance(step["id"], "complete", wf.get_step(step["id"])["revision"])
    assert step["state"] == "done"

    if run_status_after is not None:
        with db.transaction() as conn:
            conn.execute("UPDATE runs SET status=? WHERE id=?", (run_status_after, run_id))
        run = db.get_run(run_id)
        assert run is not None

    ws = db.get_workspace(ws["id"])
    assert ws is not None
    return settings, db, mgr, wf, run, step, ws


# ---------------------------------------------------------------------------
# B1: plan_readiness single-snapshot safety & watchdog per-run isolation
# ---------------------------------------------------------------------------



def test_snapshot_baseline_uses_the_bytes_actually_copied(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    source = project / "value.txt"
    source.write_text("old")
    _, db, _, mgr, _, run = _make_env(tmp_path, project, workflow_version=0)
    try:
        a = mgr.workspace_create(run["id"], "alpha")
        (Path(a["path"]) / source.name).write_text("new")
        copy = wm_mod.shutil.copy2

        def copy_then_merge(src, dst, *args, **kwargs):
            result = copy(src, dst, *args, **kwargs)
            if src == source:
                assert mgr.workspace_merge(a["id"])["merged"]
            return result

        with monkeypatch.context() as patch:
            patch.setattr(wm_mod.shutil, "copy2", copy_then_merge)
            b = mgr.workspace_create(run["id"], "beta")
        assert (Path(b["path"]) / source.name).read_text() == "old"
        assert source.read_text() == "new"
        assert not mgr.workspace_status(b["id"])["modified_files"]
        assert mgr.workspace_merge(b["id"])["merged"]
        assert source.read_text() == "new"
    finally:
        db.close()


@pytest.mark.parametrize("backend,anchor", [("clone", "branch"), ("worktree", "tag")])
def test_cleanup_requires_merge_reachable_from_retained_ref(tmp_path, backend, anchor):
    project = _init_git_repo(tmp_path / "repo")
    base = _git(project, "rev-parse", "HEAD")
    _, db, mgr, _, _, _, ws = _create_approved_workflow5_merged_workspace(
        tmp_path, project, is_git=True, git_backend=backend, run_status_after="failed"
    )
    try:
        commit = ws["merged_target_commit"]
        _git(project, "branch", "swarm/disposable", commit)
        _git(project, "update-ref", "refs/swarm-merge/transient", commit)
        _git(project, "reset", "--hard", base)
        assert not mgr.workspace_gc_safety(ws["id"])["safe_to_clean"]
        for cleanup in (mgr.workspace_cleanup, mgr.workspace_gc_cleanup):
            with pytest.raises(WorkspaceCleanupGuardError, match="retained"):
                cleanup(ws["id"])
            assert Path(ws["path"]).is_dir()
            assert db.get_workspace(ws["id"])["status"] == "merged"
        _git(project, anchor, "release-anchor", commit)
        assert mgr.workspace_gc_cleanup(ws["id"])["cleaned"]
    finally:
        db.close()


def test_b1_plan_readiness_never_raises_on_missing_run(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    _, db, _, _, wf, _ = _make_env(tmp_path, project)
    try:
        plan = wf.plan_readiness("run_does_not_exist")
        assert plan["ready"] is False
        assert plan["uncovered_criteria"] == []
        assert plan["ownership_conflicts"] == []
        assert plan["stale_steps"] == []
        assert any(m["reason"] == "run_not_found" for m in plan["contract_mismatches"])
        assert not db.connect().in_transaction
    finally:
        db.close()


def test_b1_plan_readiness_handles_drift_and_missing_contract_fields(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.py").write_text("a = 1\n", encoding="utf-8")
    (project / "b.py").write_text("b = 1\n", encoding="utf-8")
    _, db, _, mgr, wf, run = _make_env(tmp_path, project, workflow_version=5)
    try:
        run_id = run["id"]
        db.save_task_packet(
            run_id,
            title="P1",
            goal="Goal",
            file_ownership={"owner_a": ["a.py"], "owner_b": ["b.py"]},
            acceptance_criteria=["AC-A", "AC-B"],
        )
        db.upsert_worker(run_id, "owner_a", role="coder", agent_id="/root/a")
        db.upsert_worker(run_id, "owner_b", role="coder", agent_id="/root/b")
        db.upsert_worker(run_id, "ver", role="verifier", agent_id="/root/v")
        ws_a = mgr.workspace_create(run_id, "owner_a", copy_env=False)
        step_a = wf.step_save(run_id, "sa", "owner_a", "ver", workspace_id=ws_a["id"], criteria=["AC-A"])
        step_b = wf.step_save(run_id, "sb", "owner_b", "ver", criteria=["AC-B"])

        baseline = wf.plan_readiness(run_id)
        assert baseline["ready"] is True
        assert baseline["contract_mismatches"] == []
        assert baseline["stale_steps"] == []

        # Introduce packet version drift (insert v2 packet that drops owner_b and renames AC-B -> AC-C)
        # AND delete ws_a row (with FK temporarily disabled) to simulate missing workspace.
        conn = db.connect()
        conn.execute("PRAGMA foreign_keys=OFF;")
        try:
            with db.transaction() as tx:
                tx.execute(
                    """
                    INSERT INTO task_packets (
                        id, run_id, version, title, goal,
                        file_ownership_json, acceptance_criteria_json, status, created_at
                    ) VALUES (?, ?, 2, 'P2', 'Goal2', ?, ?, 'frozen', ?)
                    """,
                    (
                        "pkt_v2_drift",
                        run_id,
                        json.dumps({"owner_a": ["a.py"]}),
                        json.dumps(["AC-A", "AC-C"]),
                        time.time(),
                    ),
                )
                tx.execute("DELETE FROM workspaces WHERE id = ?;", (ws_a["id"],))
        finally:
            conn.execute("PRAGMA foreign_keys=ON;")

        plan = wf.plan_readiness(run_id)
        assert plan["ready"] is False
        assert plan["uncovered_criteria"] == ["AC-C"]
        stale_reasons = {(s["step_id"], s["reason"]) for s in plan["stale_steps"]}
        assert (step_a["id"], "packet_version_mismatch") in stale_reasons
        assert (step_b["id"], "packet_version_mismatch") in stale_reasons
        mismatch_reasons = {(m.get("step_id"), m["reason"]) for m in plan["contract_mismatches"]}
        assert (step_a["id"], "missing_workspace") in mismatch_reasons
        assert (step_b["id"], "missing_owner_ownership") in mismatch_reasons
        assert (step_b["id"], "missing_criteria") in mismatch_reasons
        assert not db.connect().in_transaction

        # Must also work safely when invoked inside an already-open DB write transaction.
        with db.transaction():
            nested_plan = wf.plan_readiness(run_id)
            assert nested_plan["ready"] is False
            assert db.connect().in_transaction
        assert not db.connect().in_transaction
    finally:
        db.close()


def test_b1_watchdog_scan_once_guards_none_run_and_isolates_broken_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy_inline_writes: None
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.py").write_text("x = 1\n", encoding="utf-8")
    settings, db, board, _mgr, wf, broken_run = _make_env(tmp_path, project, workflow_version=5)
    try:
        healthy_run = db.create_run(mode="swarm", title="healthy", project_root=project)
        legacy_run = db.create_run(mode="swarm", title="legacy", project_root=project)
        with db.transaction() as conn:
            conn.execute("UPDATE runs SET workflow_version=0 WHERE id=?", (legacy_run["id"],))

        # Put broken_run into a state with corrupt step checkpoint JSON so classify_run raises JSONDecodeError.
        db.save_task_packet(
            broken_run["id"],
            title="Broken",
            goal="G",
            file_ownership={"w1": ["a.py"]},
            acceptance_criteria=["AC-1"],
        )
        db.upsert_worker(broken_run["id"], "w1", role="coder", agent_id="/root/w1")
        db.upsert_worker(broken_run["id"], "v1", role="verifier", agent_id="/root/v1")
        bad_step = wf.step_save(broken_run["id"], "bad", "w1", "v1", criteria=["AC-1"])
        with db.transaction() as conn:
            conn.execute("UPDATE workflow_steps SET checkpoint_json='{corrupt' WHERE id=?", (bad_step["id"],))

        # Put healthy_run into an alertable workflow5 state (needs_decision blocker -> alert_required=True).
        db.save_task_packet(
            healthy_run["id"],
            title="Healthy",
            goal="G",
            file_ownership={"w2": ["a.py"]},
            acceptance_criteria=["AC-2"],
        )
        db.upsert_worker(healthy_run["id"], "w2", role="coder", agent_id="/root/w2")
        db.upsert_worker(healthy_run["id"], "v2", role="verifier", agent_id="/root/v2")
        good_step = wf.step_save(healthy_run["id"], "good", "w2", "v2", criteria=["AC-2"])
        with db.transaction() as conn:
            conn.execute("UPDATE workflow_steps SET state='needs_decision' WHERE id=?", (good_step["id"],))

        # Put a stalled legacy worker + inject a ghost stalled worker whose get_run() returns None.
        db.upsert_worker(
            legacy_run["id"],
            "legacy_w",
            role="coder",
            agent_id="/root/lw",
            status="working",
            stall_threshold_sec=10,
        )
        with db.transaction() as conn:
            conn.execute(
                "UPDATE workers SET last_heartbeat_at=? WHERE run_id=? AND name='legacy_w'",
                (time.time() - 1000, legacy_run["id"]),
            )

        real_find_stalled = db.find_stalled_workers

        def find_stalled_with_ghost(*, now: float | None = None, run_id: str | None = None):
            rows = real_find_stalled(now=now, run_id=run_id)
            ghost = {
                "id": "w_ghost",
                "run_id": "run_vanished",
                "name": "ghost",
                "role": "coder",
                "status": "working",
                "last_heartbeat_at": time.time() - 999,
                "stall_threshold_sec": 10,
            }
            return [ghost, *rows]

        monkeypatch.setattr(db, "find_stalled_workers", find_stalled_with_ghost)

        emitted: list[tuple[str, dict[str, Any]]] = []

        class _Bus:
            def publish(self, event: str, data: dict[str, Any], *, run_id: str | None = None) -> None:
                emitted.append((event, data))

        wd = StallWatchdog(db, board, event_bus=_Bus())
        alerts = wd.scan_once()

        # Both healthy_run (v5 alert) and legacy_run (legacy worker alert) must be emitted despite broken_run & ghost.
        alert_runs = {
            (a["message"]["run_id"] if a.get("message") else None)
            for a in alerts
        }
        assert healthy_run["id"] in alert_runs
        assert legacy_run["id"] in alert_runs
        assert broken_run["id"] not in alert_runs
        assert any(ev == "stall_alert" and data.get("run_id") == healthy_run["id"] for ev, data in emitted)
        assert any(ev == "stall_alert" and data.get("run_id") == legacy_run["id"] for ev, data in emitted)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# B2: Terminal run merged workspace cleanup & failed run merged GC
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("run_status", ["completed", "archived", "failed"])
@pytest.mark.parametrize("mode_kind", ["snapshot", "git_clone", "git_worktree"])
def test_b2_terminal_run_merged_workspace_cleanup_after_main_tree_edit(
    tmp_path: Path, run_status: str, mode_kind: str
) -> None:
    project = tmp_path / "project"
    is_git = mode_kind != "snapshot"
    if is_git:
        _init_git_repo(project)
    else:
        project.mkdir()
        (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    git_backend = "worktree" if mode_kind == "git_worktree" else "clone"
    _settings, db, mgr, _wf, _run, _step, ws = _create_approved_workflow5_merged_workspace(
        tmp_path,
        project,
        is_git=is_git,
        git_backend=git_backend,
        run_status_after=run_status,
    )
    try:
        # Mutate main tree AFTER merge & run termination: live-tree require_integrated would fail!
        (project / "app.py").write_text("VALUE = 999  # later main edit\n", encoding="utf-8")
        (project / "later.txt").write_text("later file\n", encoding="utf-8")
        if is_git:
            _git(project, "add", ".")
            _git(project, "commit", "-m", "later main commit")
            (project / "uncommitted.txt").write_text("dirty main tree\n", encoding="utf-8")

        res = mgr.workspace_cleanup(ws["id"])
        assert res["cleaned"] is True
        assert res["status"] == "cleaned"
        assert not Path(ws["path"]).exists()
        assert db.get_workspace(ws["id"])["status"] == "cleaned"
        if mode_kind == "git_worktree":
            assert _git(project, "branch", "--list", ws["branch_name"]) == ""
    finally:
        db.close()


def test_b2_active_run_still_enforces_live_tree_require_integrated_and_terminal_blocks_dirty(
    tmp_path: Path,
) -> None:
    # 1) Active run with edited main tree MUST still be rejected by require_integrated.
    proj_active = tmp_path / "proj_active"
    proj_active.mkdir()
    (proj_active / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _, db1, mgr1, _, _, _, ws1 = _create_approved_workflow5_merged_workspace(
        tmp_path / "env1", proj_active, is_git=False, run_status_after=None
    )
    try:
        (proj_active / "app.py").write_text("VALUE = 777\n", encoding="utf-8")
        with pytest.raises(WorkflowConflictError):
            mgr1.workspace_cleanup(ws1["id"])
        assert Path(ws1["path"]).is_dir()
    finally:
        db1.close()

    # 2) Completed run with dirty merged snapshot MUST still be rejected by static safety guard.
    proj_dirty = tmp_path / "proj_dirty"
    proj_dirty.mkdir()
    (proj_dirty / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _, db2, mgr2, _, _, _, ws2 = _create_approved_workflow5_merged_workspace(
        tmp_path / "env2", proj_dirty, is_git=False, run_status_after="completed"
    )
    try:
        (Path(ws2["path"]) / "unsaved_extra.py").write_text("x = 1\n", encoding="utf-8")
        with pytest.raises(WorkspaceCleanupGuardError, match="Unmerged snapshot changes"):
            mgr2.workspace_cleanup(ws2["id"])
        assert Path(ws2["path"]).is_dir()
        assert db2.get_workspace(ws2["id"])["status"] == "merged"
    finally:
        db2.close()

    # 3) Completed git run with corrupted merged_target_commit MUST be rejected by static safety guard.
    proj_git = _init_git_repo(tmp_path / "proj_git")
    _, db3, mgr3, _, _, _, ws3 = _create_approved_workflow5_merged_workspace(
        tmp_path / "env3", proj_git, is_git=True, run_status_after="completed"
    )
    try:
        db3.update_workspace(ws3["id"], merged_target_commit="0" * 40)
        with pytest.raises(WorkspaceCleanupGuardError, match="not intact"):
            mgr3.workspace_cleanup(ws3["id"])
        assert Path(ws3["path"]).is_dir()
    finally:
        db3.close()


def test_b2_gc_cleans_merged_failed_run_and_preserves_unmerged_failed_exclusion(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    settings, db, _, mgr, _, run = _make_env(tmp_path, project, workflow_version=0)
    try:
        ws_merged = mgr.workspace_create(run["id"], "merged_worker", copy_env=False)
        ws_unmerged = mgr.workspace_create(run["id"], "unmerged_worker", copy_env=False)
        assert mgr.workspace_merge(ws_merged["id"])["merged"] is True
        # Main tree edit after merge should not block GC of merged failed workspace.
        (project / "main.py").write_text("VALUE = 42\n", encoding="utf-8")
        with db.transaction() as conn:
            conn.execute("UPDATE runs SET status='failed' WHERE id=?", (run["id"],))

        report = collect_storage_report(db, settings, workspace_mgr=mgr)
        by_id = {it["workspace_id"]: it for it in report["workspaces"]["items"]}
        assert by_id[ws_merged["id"]]["category"] == "cleanable"
        assert by_id[ws_unmerged["id"]]["category"] == "discardable"

        preview = run_gc(db, mgr, settings, include_all_completed=True, dry_run=True)
        assert preview["cleaned_workspaces"] == [ws_merged["id"]]
        skipped_by_id = {it["workspace_id"]: it for it in preview["skipped_dirty_workspaces"]}
        assert ws_unmerged["id"] in skipped_by_id
        assert skipped_by_id[ws_unmerged["id"]]["reason"] == (
            "Run status is 'failed' (must be 'completed' or 'archived'); "
            "Workspace status is 'active', not 'merged' (+A:0, ~M:0)"
        )

        result = run_gc(db, mgr, settings, include_all_completed=True, dry_run=False)
        assert result["cleaned_workspaces"] == [ws_merged["id"]]
        assert not Path(ws_merged["path"]).exists()
        assert db.get_workspace(ws_merged["id"])["status"] == "cleaned"
        assert Path(ws_unmerged["path"]).is_dir()
        assert db.get_workspace(ws_unmerged["id"])["status"] == "active"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# B5: Two-phase workspace checkout (outside DB write lock + atomic rollback)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_git", [False, True], ids=["snapshot", "git_clone"])
def test_b5_prepare_workspace_checkout_does_not_block_on_db_write_lock(tmp_path: Path, is_git: bool) -> None:
    project = tmp_path / "proj"
    if is_git:
        _init_git_repo(project)
    else:
        project.mkdir()
        (project / "app.py").write_text("hello = 1\n", encoding="utf-8")

    _, db, _, mgr, _, run = _make_env(tmp_path, project)
    try:
        tx_entered = threading.Event()
        release_tx = threading.Event()
        tx_errors: list[BaseException] = []

        def hold_write_lock() -> None:
            try:
                with db.transaction():
                    tx_entered.set()
                    release_tx.wait(timeout=10.0)
            except BaseException as exc:  # pragma: no cover
                tx_errors.append(exc)

        holder = threading.Thread(target=hold_write_lock, daemon=True)
        holder.start()
        assert tx_entered.wait(timeout=5.0)
        try:
            # Phase 1 MUST finish without waiting on DB write lock!
            prepared = mgr.prepare_workspace_checkout(run["id"], "nonblocking", copy_env=False)
            assert isinstance(prepared, PreparedWorkspaceCheckout)
            assert prepared.ws_dir.is_dir()
            assert db.list_workspaces(run_id=run["id"]) == []
        finally:
            release_tx.set()
            holder.join(timeout=5.0)
        assert tx_errors == []

        # Phase 2 commits DB row and allocates port.
        ws = mgr.commit_workspace_record(prepared)
        assert ws["id"].startswith("ws_")
        assert ws["assigned_port"] is not None
        assert db.get_workspace(ws["id"]) is not None
        if not is_git:
            assert ws["file_count"] == 1
            assert ws["copied_bytes"] > 0
    finally:
        db.close()


@pytest.mark.parametrize("mode_kind", ["snapshot", "git_clone", "git_worktree"])
def test_b5_commit_failure_rolls_back_checkout_with_zero_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode_kind: str
) -> None:
    project = tmp_path / "proj"
    if mode_kind == "snapshot":
        project.mkdir()
        (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    else:
        _init_git_repo(project)

    git_backend = "worktree" if mode_kind == "git_worktree" else "clone"
    _, db, _, mgr, _, run = _make_env(tmp_path, project)
    try:
        prepared = mgr.prepare_workspace_checkout(run["id"], "rollback-w", copy_env=False, git_backend=git_backend)
        assert prepared.ws_dir.is_dir()

        def fail_create_workspace(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("simulated port exhaustion")

        monkeypatch.setattr(db, "create_workspace", fail_create_workspace)
        with pytest.raises(RuntimeError, match="simulated port exhaustion"):
            mgr.commit_workspace_record(prepared)

        assert db.list_workspaces(run_id=run["id"]) == []
        assert not prepared.ws_dir.exists()
        assert not (project / WORKSPACES_DIRNAME).exists()
        if mode_kind == "git_worktree":
            assert _git(project, "branch", "--list", "swarm/*") == ""
            assert len(_git(project, "worktree", "list").splitlines()) == 1
    finally:
        db.close()


def test_b5_composite_tx_rollback_and_idempotent_cleanup_prepared_workspace(tmp_path: Path) -> None:
    project = _init_git_repo(tmp_path / "proj")
    _, db, _, mgr, _, run = _make_env(tmp_path, project)
    try:
        prepared = mgr.prepare_workspace_checkout(run["id"], "comp", copy_env=False, git_backend="worktree")
        with pytest.raises(ValueError, match="downstream tx failure"):
            try:
                with db.transaction():
                    ws = mgr.commit_workspace_record(prepared, workspace_id="ws_custom_1", cleanup_on_error=False)
                    assert ws["id"] == "ws_custom_1"
                    raise ValueError("downstream tx failure")
            except BaseException:
                mgr.cleanup_prepared_workspace(prepared)
                # Must be safely idempotent if called again.
                mgr.cleanup_prepared_workspace(prepared)
                raise

        assert db.list_workspaces(run_id=run["id"]) == []
        assert not prepared.ws_dir.exists()
        assert not (project / WORKSPACES_DIRNAME).exists()
        assert _git(project, "branch", "--list", "swarm/*") == ""
        assert len(_git(project, "worktree", "list").splitlines()) == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# B10: _merge_git_gated post-finish exception must not call mark_merge_uncertain
# ---------------------------------------------------------------------------


def test_b10_merge_git_gated_post_finish_error_preserves_original_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _init_git_repo(tmp_path / "repo")
    _, db, _, mgr, wf, run = _make_env(tmp_path, project, workflow_version=2)
    try:
        run_id = run["id"]
        db.save_task_packet(
            run_id,
            title="Git Merge",
            goal="Update app.py",
            file_ownership={"coder": ["app.py"]},
            acceptance_criteria=["AC-1"],
        )
        db.upsert_worker(run_id, "coder", role="coder", agent_id="/root/coder")
        db.upsert_worker(run_id, "verifier", role="verifier", agent_id="/root/verifier")
        ws = mgr.workspace_create(run_id, "coder", copy_env=False)
        ws_path = Path(ws["path"])

        step = wf.step_save(run_id, "s1", "coder", "verifier", workspace_id=ws["id"], criteria=["AC-1"])
        for action in ("dispatch", "accept"):
            step = wf.step_advance(step["id"], action, step["revision"])
        (ws_path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(ws_path, "add", "app.py")
        _git(ws_path, "commit", "-m", "coder change")
        step = wf.step_advance(step["id"], "submit", step["revision"])

        evidence = tmp_path / "ev.txt"
        evidence.write_text("ok\n", encoding="utf-8")
        cand = wf.capture(step["id"], "candidate")
        wf.record(
            step["id"],
            cand["id"],
            "verifier",
            "PASS",
            [{"criterion": "AC-1", "status": "PASS"}],
            [str(evidence)],
            "cand",
        )

        uncertain_calls: list[tuple[str, str]] = []
        real_mark_uncertain = WorkflowService.mark_merge_uncertain

        def spy_mark_uncertain(self_wf: WorkflowService, step_id: str, error: str) -> dict[str, Any]:
            uncertain_calls.append((step_id, error))
            return real_mark_uncertain(self_wf, step_id, error)

        monkeypatch.setattr(WorkflowService, "mark_merge_uncertain", spy_mark_uncertain)

        real_run_git = wm_mod._run_git

        def fail_post_finish_diff(repo_dir: Path, *args: str, check: bool = False):
            if "diff" in args and "--name-only" in args and "HEAD" in args:
                raise WorkspaceGitError("simulated post-finish git diff failure")
            return real_run_git(repo_dir, *args, check=check)

        monkeypatch.setattr(wm_mod, "_run_git", fail_post_finish_diff)

        with pytest.raises(WorkspaceGitError, match="simulated post-finish git diff failure"):
            mgr.workspace_merge(ws["id"])

        assert uncertain_calls == []
        assert wf.get_step(step["id"])["state"] == "integrated_review"
        assert db.get_workspace(ws["id"])["status"] == "merged"
    finally:
        db.close()


def test_b10_merge_git_gated_pre_finish_error_still_marks_merge_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _init_git_repo(tmp_path / "repo")
    _, db, _, mgr, wf, run = _make_env(tmp_path, project, workflow_version=2)
    try:
        run_id = run["id"]
        db.save_task_packet(
            run_id,
            title="Git Merge Pre-Finish Error",
            goal="Update app.py",
            file_ownership={"coder": ["app.py"]},
            acceptance_criteria=["AC-1"],
        )
        db.upsert_worker(run_id, "coder", role="coder", agent_id="/root/coder")
        db.upsert_worker(run_id, "verifier", role="verifier", agent_id="/root/verifier")
        ws = mgr.workspace_create(run_id, "coder", copy_env=False)
        ws_path = Path(ws["path"])

        step = wf.step_save(run_id, "s1", "coder", "verifier", workspace_id=ws["id"], criteria=["AC-1"])
        for action in ("dispatch", "accept"):
            step = wf.step_advance(step["id"], action, step["revision"])
        (ws_path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(ws_path, "add", "app.py")
        _git(ws_path, "commit", "-m", "coder change")
        step = wf.step_advance(step["id"], "submit", step["revision"])

        evidence = tmp_path / "ev.txt"
        evidence.write_text("ok\n", encoding="utf-8")
        cand = wf.capture(step["id"], "candidate")
        wf.record(
            step["id"],
            cand["id"],
            "verifier",
            "PASS",
            [{"criterion": "AC-1", "status": "PASS"}],
            [str(evidence)],
            "cand",
        )

        def fail_finish_merge(self_wf: WorkflowService, step_id: str, proof: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("simulated finish_merge crash")

        monkeypatch.setattr(WorkflowService, "finish_merge", fail_finish_merge)

        with pytest.raises(RuntimeError, match="simulated finish_merge crash"):
            mgr.workspace_merge(ws["id"])

        assert wf.get_step(step["id"])["state"] == "reconciliation_required"
    finally:
        db.close()
