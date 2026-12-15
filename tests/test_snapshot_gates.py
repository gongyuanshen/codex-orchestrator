"""Real workflow5 receipts and filesystem races at the snapshot commit boundaries."""
import hashlib
import mmap
import os
from pathlib import Path

import pytest

import test_v105_run_final_gate as gate
from test_v105_run_final_gate import env
from orchestrator.workflow import WorkflowConflictError, WorkflowService
from orchestrator.workspace_mgr import WorkspaceManager


def test_hash_preserves_binary_chunks_and_file_errors(tmp_path):
    from orchestrator.workspace_mgr import _sha256_file

    path = tmp_path / "字节.bin"
    for size in (0, 65535, 65536, 65537, 131072):
        data = bytes(range(256)) * (size // 256) + bytes(range(size % 256))
        path.write_bytes(data)
        assert _sha256_file(path) == hashlib.sha256(data).hexdigest()
    path.unlink()
    with pytest.raises(FileNotFoundError) as missing:
        _sha256_file(path)
    assert Path(missing.value.filename) == path


def _rewrite(path):
    before = path.stat()
    data = path.read_bytes()
    path.write_bytes(b"!" + data[1:])
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.skipif(os.name != "nt", reason="Windows local snapshot readers")
def test_batched_reader_checks_every_byte_and_propagates_missing_file(tmp_path, monkeypatch):
    from orchestrator import workspace_mgr
    from orchestrator.artifacts import capture_content

    monkeypatch.setattr(workspace_mgr, "_BATCH_MIN_FILES", 5)
    (tmp_path / "树").mkdir()
    files = {f"树/{i}.bin": bytes([i]) * (65536 + i) for i in range(9)}
    for rel, data in files.items():
        (tmp_path / rel).write_bytes(data)
    with workspace_mgr.snapshot_readers(), workspace_mgr.watch_snapshot(tmp_path) as window:
        manifest = capture_content(tmp_path)["manifest"]
        assert manifest == {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
        assert window.first_changed_file(manifest) is None
        path = tmp_path / "树" / "8.bin"
        _rewrite(path)
        assert window.first_changed_file(manifest) == str(path)
        path.unlink()
        with pytest.raises(FileNotFoundError) as missing:
            window.first_changed_file(manifest)
        assert Path(missing.value.filename) == path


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


def test_evidence_modified_after_insert_rolls_back_the_verification(env, tmp_path, monkeypatch):
    _, db, rpc = env
    _, args = _review(env, tmp_path)
    before = db.board_message_range(args["run_id"])
    original = WorkflowService.record

    def change_after_record(*a, **kw):
        result = original(*a, **kw)
        (tmp_path / "final" / "0000.stderr").write_bytes(b"changed during commit")
        return result

    monkeypatch.setattr(WorkflowService, "record", change_after_record)
    with pytest.raises(WorkflowConflictError):
        rpc("workflow_verifier_turn", **args)
    service = WorkflowService(db)
    assert not service._latest_verification(service.get_step(args["step_id"]), "integrated")
    assert db.board_message_range(args["run_id"]) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows local snapshot readers")
def test_large_merge_and_closeout_each_start_one_pool_outside_writer(env, tmp_path, monkeypatch):
    import concurrent.futures
    from multiprocessing import active_children

    project, db, rpc = env
    starts = []
    children = set(active_children())

    class MeasuredPool(concurrent.futures.ProcessPoolExecutor):
        def __init__(self, *args, **kwargs):
            starts.append(getattr(db._local, "tx_depth", 0))
            super().__init__(*args, **kwargs)

    def invoke(tool, **kw):
        if tool not in {"workspace_merge", "workflow_closeout_run"}:
            return rpc(tool, **kw)
        with monkeypatch.context() as mp:
            mp.setattr("orchestrator.workspace_mgr._BATCH_MIN_FILES", 1)
            mp.setattr(concurrent.futures, "ProcessPoolExecutor", MeasuredPool)
            offset = len(starts)
            result = rpc(tool, **kw)
            assert starts[offset:] == [0], tool
            assert set(active_children()) <= children
            return result

    _, args = _review((project, db, invoke), tmp_path)
    invoke("workflow_verifier_turn", **args)
    invoke("workflow_closeout_run", run_id=args["run_id"])
    assert len(starts) == 3  # Two independent merges, then closeout.


@pytest.mark.skipif(os.name != "nt", reason="Windows guarded commit sharing")
def test_merge_and_closeout_parse_receipts_outside_writer(env, tmp_path, monkeypatch):
    from orchestrator import verify_runner

    project, db, rpc = env
    validate = verify_runner.validate_receipt
    calls = []
    phase = None

    def traced(*a, **kw):
        if phase in {"workspace_merge", "workflow_closeout_run"}:
            calls.append((phase, getattr(db._local, "tx_depth", 0)))
        return validate(*a, **kw)

    def invoke(tool, **kw):
        nonlocal phase
        phase = tool
        return rpc(tool, **kw)

    monkeypatch.setattr(verify_runner, "validate_receipt", traced)
    _, args = _review((project, db, invoke), tmp_path)
    invoke("workflow_verifier_turn", **args)
    invoke("workflow_closeout_run", run_id=args["run_id"])
    assert {name for name, _ in calls} == {"workspace_merge", "workflow_closeout_run"}
    assert all(depth == 0 for _, depth in calls), calls


@pytest.mark.skipif(os.name != "nt", reason="Windows guarded commit sharing")
def test_changed_record_cannot_reuse_an_earlier_step_check(env, tmp_path, monkeypatch):
    _, db, rpc = env
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    original = db.update_run_with_effects

    def corrupt(*a, **kw):
        rows = db.connect().execute("UPDATE verification_records SET request_digest=? WHERE artifact_id=?",
                                    ("0" * 64, args["artifact_id"]))
        assert rows.rowcount == 1
        return original(*a, **kw)

    monkeypatch.setattr(db, "update_run_with_effects", corrupt)
    with pytest.raises(WorkflowConflictError, match="verification changed"):
        rpc("workflow_closeout_run", run_id=args["run_id"])
    assert db.get_run(args["run_id"])["status"] == "active"


def test_equal_bytes_at_a_redirected_receipt_path_are_not_the_recorded_output(env, tmp_path, monkeypatch):
    _, db, rpc = env
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    original = db.update_run_with_effects
    path = tmp_path / "final" / "0000.stdout"
    replacement = tmp_path / "unrelated.log"
    replacement.write_bytes(path.read_bytes())
    link = tmp_path / "link"
    try:
        link.symlink_to(replacement)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows symlink privilege not available")

    def redirect(*a, **kw):
        link.replace(path)
        return original(*a, **kw)

    monkeypatch.setattr(db, "update_run_with_effects", redirect)
    with pytest.raises(WorkflowConflictError):
        rpc("workflow_closeout_run", run_id=args["run_id"])
    assert db.get_run(args["run_id"])["status"] == "active"


@pytest.mark.parametrize("name", ["receipt.json", "0000.stdout"])
def test_evidence_modified_after_run_update_still_rolls_back(env, tmp_path, monkeypatch, name):
    _, db, rpc = env
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    original = db.update_run_with_effects
    path = tmp_path / "final" / name
    before = path.read_bytes()

    def change_after_update(*a, **kw):
        result = original(*a, **kw)
        path.write_bytes(before + b"!")
        return result

    monkeypatch.setattr(db, "update_run_with_effects", change_after_update)
    with pytest.raises(WorkflowConflictError):
        rpc("workflow_closeout_run", run_id=args["run_id"])
    assert db.get_run(args["run_id"])["status"] == "active"
    assert WorkflowService(db).get_step(args["step_id"])["state"] == "integrated_review"
    assert all(ws["status"] == "merged" for ws in db.list_workspaces(run_id=args["run_id"]))


@pytest.mark.skipif(os.name != "nt", reason="Local Windows read window")
@pytest.mark.parametrize("via", ["held-writer", "hardlink", "mapping"])
@pytest.mark.parametrize("batched", [False, True])
def test_final_commit_reads_live_bytes_even_without_a_directory_signal(env, tmp_path, monkeypatch, via, batched):
    from multiprocessing import active_children

    project, db, rpc = env
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    if batched:
        monkeypatch.setattr("orchestrator.workspace_mgr._BATCH_MIN_FILES", 1)
    children = set(active_children())
    original = db.update_run_with_effects
    path = project / "other.txt"
    alias = tmp_path / "outside-link"
    alias.hardlink_to(path)
    with path.open("r+b") as writer, mmap.mmap(writer.fileno(), 0) as view:
        def edit(*a, **kw):
            if via == "mapping":
                view[0] = ord("!")
                view.flush()
            elif via == "held-writer":
                writer.write(b"!")
                writer.flush()
            else:
                with alias.open("r+b") as other:
                    other.write(b"!")
            assert path.read_bytes().startswith(b"!")
            return original(*a, **kw)

        monkeypatch.setattr(db, "update_run_with_effects", edit)
        with pytest.raises(WorkflowConflictError):
            rpc("workflow_closeout_run", run_id=args["run_id"])
    assert set(active_children()) <= children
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
def test_full_snapshot_workflow_walks_off_lock_but_rechecks_bytes_in_transaction(env, tmp_path, monkeypatch):
    from orchestrator import workspace_mgr

    project, db, rpc = env
    original = workspace_mgr._scan_snapshot_files
    recheck = workspace_mgr._SnapshotWindow.first_changed_file
    roots = []
    commits = []

    def scan(root, **kw):
        assert getattr(db._local, "tx_depth", 0) == 0, root
        roots.append(root)
        return original(root, **kw)

    def check(window, files):
        if getattr(db._local, "tx_depth", 0):
            commits.append({window.root / p for p in files})
        return recheck(window, files)

    monkeypatch.setattr(workspace_mgr, "_scan_snapshot_files", scan)
    monkeypatch.setattr(workspace_mgr._SnapshotWindow, "first_changed_file", check)
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    roots.clear()
    commits.clear()
    result = rpc("workflow_closeout_run", run_id=args["run_id"])
    assert not result["cleanup_warnings"] and len(result["cleaned_workspaces"]) == 2
    # Final precheck and independent commit read; each checkout checked before and after commit.
    assert roots.count(project) == 2
    assert commits == [{project / p for p in ("app.py", "lib.py", "other.txt")}]
    for wid in result["cleaned_workspaces"]:
        assert roots.count(Path(db.get_workspace(wid)["path"])) == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows local subtree notification path")
@pytest.mark.parametrize("via", ["add", "mapping"])
def test_checkout_change_during_gc_scan_prevents_removal(env, tmp_path, monkeypatch, via):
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
            if via == "add":
                (root / "concurrent.txt").write_bytes(b"preserve")
            else:
                with (root / "other.txt").open("r+b") as f, mmap.mmap(f.fileno(), 0) as view:
                    view[0] = ord("!")
                    view.flush()
        return files

    monkeypatch.setattr(workspace_mgr, "_scan_snapshot_files", add_after_walk)
    result = rpc("workflow_closeout_run", run_id=args["run_id"])
    assert [warning["workspace_id"] for warning in result["cleanup_warnings"]] == [wid]
    if via == "add":
        assert (checkout / "concurrent.txt").read_bytes() == b"preserve"
    else:
        assert (checkout / "other.txt").read_bytes().startswith(b"!")


@pytest.mark.skipif(os.name != "nt", reason="Windows local subtree notification path")
def test_editor_replace_remains_possible_and_blocks_closeout(env, tmp_path, monkeypatch):
    project, db, rpc = env
    _, args = _review(env, tmp_path)
    rpc("workflow_verifier_turn", **args)
    original = db.update_run_with_effects
    swap = tmp_path / "swap"
    swap.write_bytes(b"changed\n")

    def replace(*a, **kw):
        swap.replace(project / "other.txt")
        return original(*a, **kw)

    monkeypatch.setattr(db, "update_run_with_effects", replace)
    with pytest.raises(WorkflowConflictError):
        rpc("workflow_closeout_run", run_id=args["run_id"])
    assert (project / "other.txt").read_bytes() == b"changed\n"
    assert db.get_run(args["run_id"])["status"] == "active"
