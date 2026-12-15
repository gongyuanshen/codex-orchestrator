"""Real workflow5 receipts and filesystem races at the snapshot commit boundaries."""
import os
from pathlib import Path

import pytest

import test_v105_run_final_gate as gate
from test_v105_run_final_gate import env
from orchestrator.workflow import WorkflowConflictError, WorkflowService
from orchestrator.workspace_mgr import WorkspaceManager


def _rewrite(path):
    before = path.stat()
    data = path.read_bytes()
    path.write_bytes(b"!" + data[1:])
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns


def _review(env, tmp_path):
    project, db, rpc = env
    rid, steps, _ = gate._two_step_run(env, tmp_path, "snapshot-gates")
    final = gate._request_final(rpc, rid)
    sid = final["step"]["id"]
    prepared = rpc("workflow_verifier_turn", run_id=rid, step_id=sid, phase="prepare",
                   message_id=final["message_id"], scope="integrated",
                   env_profile="windows_minimal_py" if os.name == "nt" else "posix_minimal_py",
                   verification_commands=gate._final_commands(project, "final"))
    artifact = prepared["artifact"]
    out = tmp_path / "final"
    receipt = gate.collect(Path(artifact["manifest_path"]), out)
    assert receipt["status"] == "finished" and all(c["exit_code"] == 0 for c in receipt["commands"])
    return steps, dict(run_id=rid, step_id=sid, phase="record", artifact_id=artifact["id"],
                       verdict="PASS", receipt_files=[str(out / "receipt.json")])


def test_collect_without_record_is_not_pass_and_restart_rechecks_bytes(env, tmp_path):
    project, db, rpc = env
    _, args = _review(env, tmp_path)
    rid = args["run_id"]
    with gate.Database(settings=db.settings) as restarted:
        dispatcher = gate.RpcDispatcher(restarted, gate.BoardService(restarted, db.settings),
                                        WorkspaceManager(restarted), gate.EventBus())
        with pytest.raises(WorkflowConflictError):
            dispatcher.dispatch("workflow_closeout_run", {"run_id": rid})
        path = project / "other.txt"
        saved = path.read_bytes()
        _rewrite(path)
        with pytest.raises(ValueError, match="checkpoint|artifact|changed|stale"):
            dispatcher.dispatch("workflow_verifier_turn", args)
        assert restarted.get_run(rid)["status"] == "active"
        assert not dispatcher.workflow._latest_verification(dispatcher.workflow.get_step(args["step_id"]), "integrated")
        path.write_bytes(saved)
        dispatcher.dispatch("workflow_verifier_turn", args)
        assert dispatcher.dispatch("workflow_closeout_run", {"run_id": rid})["run"]["status"] == "completed"


def test_same_stamp_edit_at_final_commit_rolls_back_step_and_run(env, tmp_path, monkeypatch):
    project, db, rpc = env
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    original = db.update_run_with_effects

    def edit(*a, **kw):
        _rewrite(project / "other.txt")
        return original(*a, **kw)

    monkeypatch.setattr(db, "update_run_with_effects", edit)
    with pytest.raises(WorkflowConflictError):
        rpc("workflow_closeout_run", run_id=args["run_id"])
    assert db.get_run(args["run_id"])["status"] == "active"
    assert WorkflowService(db).get_step(args["step_id"])["state"] == "integrated_review"
    assert all(ws["status"] == "merged" for ws in db.list_workspaces(run_id=args["run_id"]))


def test_late_file_survives_post_commit_cleanup_and_restart(env, tmp_path, monkeypatch):
    _, db, rpc = env
    steps, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    wid = steps[0]["workspace_id"]
    late = Path(db.get_workspace(wid)["path"]) / "late.txt"
    original = WorkspaceManager.workspace_cleanup

    def add_file(self, workspace_id, force=False):
        assert db.get_run(args["run_id"])["status"] == "completed"
        if workspace_id == wid:
            late.write_text("keep this", encoding="utf-8")
        return original(self, workspace_id, force)

    monkeypatch.setattr(WorkspaceManager, "workspace_cleanup", add_file)
    result = rpc("workflow_closeout_run", run_id=args["run_id"])
    assert [item["workspace_id"] for item in result["cleanup_warnings"]] == [wid]
    assert result["cleaned_workspaces"] == [steps[1]["workspace_id"]]
    with gate.Database(settings=db.settings) as restarted:
        assert restarted.get_run(args["run_id"])["status"] == "completed"
        assert not WorkspaceManager(restarted).workspace_gc_safety(wid)["safe_to_clean"]
        assert late.read_text(encoding="utf-8") == "keep this"


def test_checkout_and_admission_must_be_the_same_tree(env, monkeypatch):
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="Concurrent edit", project_root=str(project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G", file_ownership={"coder": ["app.py"]},
        acceptance_criteria=["AC"])
    original = WorkspaceManager.prepare_workspace_checkout

    def edit(self, *args, **kw):
        prepared = original(self, *args, **kw)
        _rewrite(project / "other.txt")
        return prepared

    monkeypatch.setattr(WorkspaceManager, "prepare_workspace_checkout", edit)
    with pytest.raises(WorkflowConflictError, match="Source changed"):
        rpc("workflow_prepare_dispatch", run_id=rid, create_workspace=True, owner="coder", task_name="coder",
            verifier="verifier", verifier_task_name="verifier", step_key="s", criteria=["AC"], instruction="work")
    assert db.list_workspaces(run_id=rid) == []
    assert WorkflowService(db)._steps(rid) == []
    assert (project / "other.txt").read_bytes().startswith(b"!")


@pytest.mark.skipif(os.name != "nt", reason="Windows local subtree notification path")
def test_full_snapshot_workflow_does_not_hash_under_the_writer(env, tmp_path, monkeypatch):
    from orchestrator import workspace_mgr

    project, db, rpc = env
    original = workspace_mgr._scan_snapshot_files
    roots = []

    def scan(root, **kw):
        assert getattr(db._local, "tx_depth", 0) == 0, root
        roots.append(root)
        return original(root, **kw)

    monkeypatch.setattr(workspace_mgr, "_scan_snapshot_files", scan)
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    roots.clear()
    result = rpc("workflow_closeout_run", run_id=args["run_id"])
    assert not result["cleanup_warnings"] and len(result["cleaned_workspaces"]) == 2
    # Final precheck and independent commit read; each checkout checked before and after commit.
    assert roots.count(project) == 2
    for wid in result["cleaned_workspaces"]:
        assert roots.count(Path(db.get_workspace(wid)["path"])) == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows local subtree notification path")
def test_checkout_change_during_gc_scan_prevents_removal(env, tmp_path, monkeypatch):
    from orchestrator import workspace_mgr

    _, db, rpc = env
    steps, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    wid = steps[0]["workspace_id"]
    checkout = Path(db.get_workspace(wid)["path"])
    original = workspace_mgr._scan_snapshot_files

    def add_after_walk(root, **kw):
        files = original(root, **kw)
        if root == checkout and db.get_run(args["run_id"])["status"] == "completed":
            (root / "concurrent.txt").write_bytes(b"preserve")
        return files

    monkeypatch.setattr(workspace_mgr, "_scan_snapshot_files", add_after_walk)
    result = rpc("workflow_closeout_run", run_id=args["run_id"])
    assert [warning["workspace_id"] for warning in result["cleanup_warnings"]] == [wid]
    assert (checkout / "concurrent.txt").read_bytes() == b"preserve"
