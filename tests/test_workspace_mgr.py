"""Tests for WorkspaceManager: git clone --local, port pool, merge preview/merge, cleanup guards, and snapshot fallback."""

from __future__ import annotations

import os
import socket
import stat
import subprocess
from pathlib import Path

import pytest

from orchestrator.config import Settings
from orchestrator.db import Database
from orchestrator.workspace_mgr import (
    WorkspaceCleanupGuardError,
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceGitError,
    WorkspaceManager,
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc


def _init_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    _git(repo_dir, "config", "user.name", "Test User")
    _git(repo_dir, "config", "user.email", "test@example.com")
    (repo_dir / "app.py").write_text("line1 = 'base'\nline2 = 'unchanged'\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def _setup_mgr(tmp_path: Path, project_root: Path, port_range: tuple[int, int] = (18820, 18840)) -> tuple[Database, WorkspaceManager, str]:
    settings = Settings(data_dir=tmp_path / "data", port_range=port_range)
    db = Database.from_settings(settings)
    run = db.create_run(
        mode="swarm",
        title="workspace test run",
        project_root=project_root,
    )
    # This fixture exercises legacy merge mechanics; strict v1 gates have separate tests.
    db.connect().execute("UPDATE runs SET workflow_version=0 WHERE id=?", (run["id"],))
    return db, WorkspaceManager(db, settings), run["id"]


def test_combined_review_scans_once_per_tree_and_matches_single_tools(tmp_path, monkeypatch):
    from orchestrator import workspace_mgr
    from orchestrator.board import BoardService
    from orchestrator.rpc_handlers import EventBus, RpcDispatcher

    root = tmp_path / "project"
    root.mkdir()
    (root / ".triignore").write_text("generated/\n", encoding="utf-8")
    for name in ("conflict.txt", "delete.txt", "same.txt", "unowned.txt"):
        (root / name).write_text("original\n", encoding="utf-8")
    db, mgr, rid = _setup_mgr(tmp_path, root)
    with db:
        wid = mgr.workspace_create(rid, "author", copy_env=False)["id"]
        ws = Path(db.get_workspace(wid)["path"])
        (ws / "conflict.txt").write_text("author\n", encoding="utf-8")
        (root / "conflict.txt").write_text("peer\n", encoding="utf-8")
        (root / "unowned.txt").unlink()
        for tree in (ws, root):
            (tree / "same.txt").write_bytes(b"identical")
        (ws / "delete.txt").unlink()
        (ws / "二进制.dat").write_bytes(b"data\0")
        (ws / "generated").mkdir()
        (ws / "generated" / "ignored.txt").write_bytes(b"ignored")
        (ws / ".env").write_bytes(b"private")
        rpc = RpcDispatcher(db, BoardService(db, db.settings), mgr, EventBus())
        status = mgr.workspace_status(wid)
        preview = mgr.workspace_merge_preview(wid)
        assert status["root_changed_files"] == ["conflict.txt", "same.txt", "unowned.txt"]
        assert preview["conflict_files"] == ["conflict.txt"]
        scan = workspace_mgr._scan_snapshot_files
        calls = []

        def trace(path, **kw):
            calls.append(path)
            return scan(path, **kw)

        monkeypatch.setattr(workspace_mgr, "_scan_snapshot_files", trace)
        diff = rpc.dispatch("workspace_diff", {"workspace_id": wid})
        assert calls == [ws, root]
        assert diff["files"] == ["conflict.txt", "delete.txt", "same.txt", "二进制.dat"]
        assert "Binary files /dev/null and b/二进制.dat differ" in diff["diff"]
        assert "also modified in project root" in diff["diff"]
        assert "private" not in diff["diff"]
        calls.clear()
        review = rpc.dispatch("workspace_diff", {"workspace_id": wid, "include_review": True})
        assert calls == [ws, root]
        assert review == {**diff, "status": status, "merge_preview": preview}
        (ws / "later.txt").write_bytes(b"new")
        assert "later.txt" in mgr.workspace_diff(wid)["files"]
        with pytest.raises(ValueError, match="include_review"):
            rpc.dispatch("workspace_diff", {"workspace_id": wid, "include_review": "false"})


@pytest.mark.parametrize("body", [b"text!", b"\x00data"])
def test_review_does_not_render_bytes_from_a_different_scan(tmp_path, monkeypatch, body):
    from orchestrator import workspace_mgr

    root = tmp_path / "project"
    root.mkdir()
    db, mgr, rid = _setup_mgr(tmp_path, root)
    with db:
        ws = mgr.workspace_create(rid, "author")
        file = Path(ws["path"]) / "add"
        file.write_bytes(body)
        before = file.stat()
        scan = workspace_mgr._scan_snapshot_files

        def change(path, **kw):
            result = scan(path, **kw)
            if path == root:
                file.write_bytes(body[:-1] + b"?")
                os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
            return result

        monkeypatch.setattr(workspace_mgr, "_scan_snapshot_files", change)
        with pytest.raises(WorkspaceConflictError, match="changed.*add"):
            mgr.workspace_diff(ws["id"], include_review=True)


def test_combined_git_review_preserves_existing_results(tmp_path):
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, rid = _setup_mgr(tmp_path, repo)
    with db:
        ws = mgr.workspace_create(rid, "author")
        (Path(ws["path"]) / "new.txt").write_bytes(b"diff")
        wid = ws["id"]
        assert mgr.workspace_diff(wid, include_review=True) == {
            **mgr.workspace_diff(wid), "status": mgr.workspace_status(wid),
            "merge_preview": mgr.workspace_merge_preview(wid),
        }


def test_snapshot_sizing_copy_and_captures_agree_on_nested_scope(tmp_path):
    import time
    from orchestrator import workspace_mgr
    from orchestrator.artifacts import capture_content

    root = tmp_path / "project"
    nested = root / "目录" / "a" / "b"
    (nested / "empty").mkdir(parents=True)
    (nested / ".env").write_bytes(b"nested")
    (nested / "blob").write_bytes(b"\0" * 130000)
    (nested / "ignore").write_bytes(b"outside scope")
    (root / ".env").write_bytes(b"private")
    (root / ".triignore").write_bytes("目录/**/ignore\n".encode())
    external = tmp_path / "external"
    external.mkdir()
    (external / "other").write_bytes(b"do not copy")
    link = nested / "alias"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(external), str(link))
    else:
        link.symlink_to(external, target_is_directory=True)
    db, mgr, rid = _setup_mgr(tmp_path, root)
    with db:
        ws = mgr.workspace_create(rid, "author", copy_env=False)
        checkout = Path(ws["path"])
        assert (checkout / "目录/a/b/empty").is_dir() and not (checkout / link.relative_to(root)).exists()
        contents = capture_content(root)["manifest"]
        assert set(contents) == {".triignore", "目录/a/b/.env", "目录/a/b/blob"}
        assert contents == ws["snapshot_manifest"]["files"] == capture_content(root, deadline=time.monotonic() + 10)["manifest"]
        assert capture_content(root, paths=["目录"])["manifest"] == {k: v for k, v in contents.items() if k != ".triignore"}
        matcher = workspace_mgr._parse_triignore(workspace_mgr._read_triignore(root))
        assert workspace_mgr._estimate_snapshot_size(root, copy_env=False, triignore=matcher) == (
            sum((root / name).stat().st_size for name in contents), len(contents))


@pytest.mark.skipif(os.name != "nt", reason="Windows local snapshot copying")
def test_batched_checkout_drains_failed_copies_before_rollback_and_retry(tmp_path, monkeypatch):
    import threading
    from orchestrator import workspace_mgr
    from orchestrator.artifacts import capture_content

    root = tmp_path / "project"
    nested = root / "目录"
    (nested / "empty").mkdir(parents=True)
    (root / ".env").write_bytes(b"local")
    for i in range(273):
        (nested / str(i)).write_bytes(bytes([i % 256]) * i)
    original = capture_content(root)["manifest"]
    db, mgr, rid = _setup_mgr(tmp_path, root)
    monkeypatch.setattr(workspace_mgr, "_BATCH_MIN_FILES", 5)
    threads = set()
    copy = workspace_mgr.shutil.copy2

    def interrupted(src, dst, **kw):
        threads.add(threading.current_thread())
        if src == nested / "120":
            raise PermissionError("copy interrupted")
        return copy(src, dst, **kw)

    with db:
        with monkeypatch.context() as mp:
            mp.setattr(workspace_mgr.shutil, "copy2", interrupted)
            with pytest.raises(PermissionError, match="copy interrupted"):
                mgr.workspace_create(rid, "author")
        assert threads and not any(worker.is_alive() for worker in threads)
        assert not (root / workspace_mgr.WORKSPACES_DIRNAME).exists()
        assert db.list_workspaces(run_id=rid) == []
        ws = mgr.workspace_create(rid, "author")
        checkout = Path(ws["path"])
        assert (checkout / ".env").read_bytes() == b"local"
        assert (checkout / "目录/empty").is_dir()
        assert ws["snapshot_manifest"]["file_count"] == 274
        assert ws["copied_bytes"] == sum(range(273)) + 5
        assert original == ws["snapshot_manifest"]["files"] == capture_content(checkout)["manifest"]
        (checkout / "目录/1").write_bytes(b"changed")
        assert capture_content(root)["manifest"] == original


def test_checkout_rejects_source_replaced_by_link_after_enumeration(tmp_path, monkeypatch):
    from orchestrator import workspace_mgr

    root = tmp_path / "project"
    root.mkdir()
    source = root / ".env"
    source.write_bytes(b"local")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    link = tmp_path / "link"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        if os.name == "nt" and exc.winerror == 1314:
            pytest.skip("Windows symlink creation privilege required")
        raise
    db, mgr, rid = _setup_mgr(tmp_path, root)
    monkeypatch.setattr(workspace_mgr, "_BATCH_MIN_FILES", 1)
    copy = workspace_mgr.shutil.copy2

    def swap(src, dst, **kw):
        assert src == source
        link.replace(src)
        return copy(src, dst, **kw)

    with db:
        monkeypatch.setattr(workspace_mgr.shutil, "copy2", swap)
        with pytest.raises(WorkspaceConflictError, match="alias"):
            mgr.workspace_create(rid, "author")
        assert not (root / workspace_mgr.WORKSPACES_DIRNAME).exists()
        assert db.list_workspaces(run_id=rid) == []
        assert outside.read_bytes() == b"outside"


def test_unreadable_subtree_cannot_silently_look_clean(tmp_path, monkeypatch):
    from orchestrator.artifacts import capture_content

    hidden = tmp_path / "unreadable"
    hidden.mkdir()
    (hidden / "new").write_bytes(b"must not be missed")
    scan = os.scandir

    def denied(path):
        if Path(path) == hidden:
            raise PermissionError(str(hidden))
        return scan(path)

    monkeypatch.setattr(os, "scandir", denied)
    with pytest.raises(PermissionError, match="unreadable"):
        capture_content(tmp_path)


def test_git_clone_isolation_exclude_and_copy_env(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    (repo / ".env").write_text("API_KEY=secret123\n", encoding="utf-8")
    (repo / ".env.local").write_text("LOCAL_FLAG=1\n", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "worker-alpha", copy_env=True, dep_mode="none")
        ws_path = Path(ws["path"])

        assert ws["mode"] == "git_clone"
        assert ws["status"] == "active"
        assert ws["branch_name"].startswith("swarm/")
        assert ws["branch_name"].endswith("/worker-alpha")
        assert ws["base_commit"] == _git(repo, "rev-parse", "HEAD").stdout.strip()
        assert ws_path.is_dir()
        assert ".swarm-workspaces" in ws_path.parts

        # .git/info/exclude must contain .swarm-workspaces/, while .gitignore must NOT be created/edited.
        exclude_text = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        assert ".swarm-workspaces/" in exclude_text
        assert not (repo / ".gitignore").exists()
        main_status = _git(repo, "status", "--porcelain", "-uall").stdout
        assert ".swarm-workspaces" not in main_status

        # .env and .env.local copied without making workspace dirty.
        assert (ws_path / ".env").read_text(encoding="utf-8") == "API_KEY=secret123\n"
        assert (ws_path / ".env.local").read_text(encoding="utf-8") == "LOCAL_FLAG=1\n"
        status = mgr.workspace_status(ws["id"])
        assert status["dirty"] is False
        assert status["commits_ahead"] == 0

        # copy_env=False skips .env files.
        ws_no_env = mgr.workspace_create(run_id, "worker-beta", copy_env=False, dep_mode="none")
        ws2_path = Path(ws_no_env["path"])
        assert not (ws2_path / ".env").exists()
        assert not (ws2_path / ".env.local").exists()
    finally:
        db.close()


def test_port_pool_allocation_skips_bound_socket_and_active_db(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    # Pick a high ephemeral test range to avoid colliding with real local services.
    base_port = 18910
    db, mgr, run_id = _setup_mgr(tmp_path, repo, port_range=(base_port, base_port + 10))
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", base_port))
        sock.listen(1)

        ws1 = mgr.workspace_create(run_id, "w1")
        ws2 = mgr.workspace_create(run_id, "w2")

        assert ws1["assigned_port"] is not None
        assert ws2["assigned_port"] is not None
        assert ws1["assigned_port"] != base_port
        assert ws2["assigned_port"] != base_port
        assert ws1["assigned_port"] != ws2["assigned_port"]
        assert base_port <= ws1["assigned_port"] <= base_port + 10
        assert base_port <= ws2["assigned_port"] <= base_port + 10
    finally:
        sock.close()
        db.close()


def test_dep_modes_link_ro_cache_copy_and_fresh_venv(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    src_venv = repo / ".venv"
    (src_venv / "Scripts").mkdir(parents=True)
    (src_venv / "Scripts" / "marker.txt").write_text("keep-me", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        # link_ro_cache shares writable dependency files; cleanup preserves the source.
        ws_link = mgr.workspace_create(run_id, "w-link", dep_mode="link_ro_cache")
        ws_link_path = Path(ws_link["path"])
        assert (ws_link_path / ".venv" / "Scripts" / "marker.txt").read_text(encoding="utf-8") == "keep-me"
        assert mgr.workspace_status(ws_link["id"])["dirty"] is False
        (ws_link_path / ".venv" / "Scripts" / "marker.txt").write_text("shared-write", encoding="utf-8")
        assert (src_venv / "Scripts" / "marker.txt").read_text(encoding="utf-8") == "shared-write"

        # Merge empty branch cleanly and cleanup; source .venv must survive completely intact!
        merge_res = mgr.workspace_merge(ws_link["id"])
        assert merge_res["merged"] is True
        mgr.workspace_cleanup(ws_link["id"])
        assert (src_venv / "Scripts" / "marker.txt").read_text(encoding="utf-8") == "shared-write"

        # copy mode
        ws_copy = mgr.workspace_create(run_id, "w-copy", dep_mode="copy")
        copy_marker = Path(ws_copy["path"]) / ".venv" / "Scripts" / "marker.txt"
        assert copy_marker.read_text(encoding="utf-8") == "shared-write"
        copy_marker.write_text("isolated-write", encoding="utf-8")
        assert (src_venv / "Scripts" / "marker.txt").read_text(encoding="utf-8") == "shared-write"

        # fresh_venv_uv mode
        ws_fresh = mgr.workspace_create(run_id, "w-fresh", dep_mode="fresh_venv_uv")
        fresh_venv = Path(ws_fresh["path"]) / ".venv"
        assert fresh_venv.is_dir()
        assert (fresh_venv / "pyvenv.cfg").is_file()
        assert not (fresh_venv / "Scripts" / "marker.txt").exists()
    finally:
        db.close()


def test_status_diff_and_utf8_paths(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "w-diff")
        ws_path = Path(ws["path"])

        # Modify tracked file and create untracked UTF-8 file.
        (ws_path / "app.py").write_text("line1 = 'updated'\nline2 = 'unchanged'\n", encoding="utf-8")
        (ws_path / "说明_测试.txt").write_text("你好世界\n", encoding="utf-8")

        st1 = mgr.workspace_status(ws["id"])
        assert st1["dirty"] is True
        assert st1["has_uncommitted_changes"] is True
        assert set(st1["uncommitted_files"]) == {"app.py", "说明_测试.txt"}

        diff1 = mgr.workspace_diff(ws["id"])
        assert set(diff1["files"]) == {"app.py", "说明_测试.txt"}
        assert "+line1 = 'updated'" in diff1["diff"]
        assert "+你好世界" in diff1["diff"]

        # Commit changes and verify clean committed status & diff vs base_commit.
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "feat: update app and add utf8 doc")
        st2 = mgr.workspace_status(ws["id"])
        assert st2["dirty"] is False
        assert st2["commits_ahead"] == 1
        assert set(st2["committed_files"]) == {"app.py", "说明_测试.txt"}

        diff2 = mgr.workspace_diff(ws["id"])
        assert "+line1 = 'updated'" in diff2["diff"]
        assert "+你好世界" in diff2["diff"]
    finally:
        db.close()


def test_merge_preview_sequential_merge_and_conflict_abort(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws1 = mgr.workspace_create(run_id, "w1")
        ws2 = mgr.workspace_create(run_id, "w2")
        ws3 = mgr.workspace_create(run_id, "w3-conflict")

        p1, p2, p3 = Path(ws1["path"]), Path(ws2["path"]), Path(ws3["path"])

        # Worker 1 adds module_a.py
        (p1 / "module_a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
        _git(p1, "add", ".")
        _git(p1, "commit", "-m", "add module_a")

        # Worker 2 modifies README.md (non-overlapping)
        (p2 / "README.md").write_text("# Demo\n\nUpdated by worker 2.\n", encoding="utf-8")
        _git(p2, "add", ".")
        _git(p2, "commit", "-m", "update readme")

        # Worker 3 modifies module_a.py differently (will conflict after ws1 merges!)
        (p3 / "module_a.py").write_text("def a():\n    return 999\n", encoding="utf-8")
        _git(p3, "add", ".")
        _git(p3, "commit", "-m", "conflicting module_a")

        # Preview ws1 -> clean, main repo unchanged
        prev1 = mgr.workspace_merge_preview(ws1["id"])
        assert prev1["has_conflicts"] is False
        assert prev1["conflict_files"] == []
        assert prev1["files_changed"] == ["module_a.py"]
        assert not (repo / "module_a.py").exists()

        # Sequential merge ws1 -> clean
        m1 = mgr.workspace_merge(ws1["id"], strategy="merge")
        assert m1["merged"] is True
        assert m1["status"] == "merged"
        assert (repo / "module_a.py").read_text(encoding="utf-8") == "def a():\n    return 1\n"

        # Preview ws2 after ws1 merged -> clean
        prev2 = mgr.workspace_merge_preview(ws2["id"])
        assert prev2["has_conflicts"] is False
        assert prev2["files_changed"] == ["README.md"]

        # Sequential cherry-pick ws2 -> clean
        m2 = mgr.workspace_merge(ws2["id"], strategy="cherry-pick")
        assert m2["merged"] is True
        assert m2["status"] == "merged"
        assert "Updated by worker 2." in (repo / "README.md").read_text(encoding="utf-8")

        # Preview ws3 -> detects conflict on module_a.py without mutating repo!
        prev3 = mgr.workspace_merge_preview(ws3["id"])
        assert prev3["has_conflicts"] is True
        assert "module_a.py" in prev3["conflict_files"]
        assert _git(repo, "status", "--porcelain").stdout == ""
        assert (repo / "module_a.py").read_text(encoding="utf-8") == "def a():\n    return 1\n"

        # Merge ws3 -> aborts cleanly, preserves main repo & workspace, marks status='conflict'
        m3 = mgr.workspace_merge(ws3["id"], strategy="merge")
        assert m3["merged"] is False
        assert m3["has_conflicts"] is True
        assert m3["status"] == "conflict"
        assert "module_a.py" in m3["conflict_files"]
        assert db.get_workspace(ws3["id"])["status"] == "conflict"
        assert _git(repo, "status", "--porcelain").stdout == ""
        assert not (repo / ".git" / "MERGE_HEAD").exists()
        assert (p3 / "module_a.py").exists()

        # Cherry-pick ws3 -> also aborts cleanly without leaving CHERRY_PICK_HEAD
        m3_cp = mgr.workspace_merge(ws3["id"], strategy="cherry-pick")
        assert m3_cp["merged"] is False
        assert m3_cp["has_conflicts"] is True
        assert m3_cp["status"] == "conflict"
        assert "module_a.py" in m3_cp["conflict_files"]
        assert not (repo / ".git" / "CHERRY_PICK_HEAD").exists()
        assert _git(repo, "status", "--porcelain").stdout == ""
    finally:
        db.close()


def test_strict_cleanup_guard_and_windows_readonly_git_objects(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "w-guard")
        ws_path = Path(ws["path"])

        # Dirty & unmerged -> cleanup must refuse even with force=True
        (ws_path / "wip.txt").write_text("unsaved work\n", encoding="utf-8")
        with pytest.raises(WorkspaceCleanupGuardError):
            mgr.workspace_cleanup(ws["id"], force=True)
        assert ws_path.exists()

        # Commit wip.txt, now clean working tree, still unmerged -> cleanup must refuse even with force=True
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "wip commit")
        with pytest.raises(WorkspaceConflictError):
            # Also verify dirty-check on another uncommitted edit before merge:
            (ws_path / "extra_dirty.txt").write_text("dirty\n", encoding="utf-8")
            mgr.workspace_merge(ws["id"])
        (ws_path / "extra_dirty.txt").unlink()

        with pytest.raises(WorkspaceCleanupGuardError):
            mgr.workspace_cleanup(ws["id"], force=True)
        assert ws_path.exists()

        # Merge cleanly -> status becomes 'merged'
        merge_res = mgr.workspace_merge(ws["id"])
        assert merge_res["merged"] is True

        # Make workspace dirty AFTER merge -> cleanup must still refuse!
        (ws_path / "post_merge_edit.txt").write_text("dirty after merge\n", encoding="utf-8")
        with pytest.raises(WorkspaceCleanupGuardError):
            mgr.workspace_cleanup(ws["id"], force=True)
        assert ws_path.exists()
        (ws_path / "post_merge_edit.txt").unlink()

        # Force read-only attributes on .git/objects files (Windows PermissionError trap)
        ro_file = ws_path / ".git" / "objects" / "ro_test_obj"
        ro_file.parent.mkdir(parents=True, exist_ok=True)
        ro_file.write_bytes(b"readonly-object")
        os.chmod(ro_file, stat.S_IREAD)

        # Now merged and clean -> cleanup succeeds cleanly!
        clean_res = mgr.workspace_cleanup(ws["id"])
        assert clean_res["cleaned"] is True
        assert clean_res["status"] == "cleaned"
        assert not ws_path.exists()
        assert db.get_workspace(ws["id"])["status"] == "cleaned"
    finally:
        db.close()


def test_nongit_snapshot_fallback_diff_merge_conflict_and_cleanup(tmp_path: Path) -> None:
    proj = tmp_path / "nongit_proj"
    proj.mkdir()
    (proj / "main.py").write_text("print('v1')\n", encoding="utf-8")
    (proj / "config.json").write_text('{"port": 80}\n', encoding="utf-8")
    (proj / ".env").write_text("SECRET=abc\n", encoding="utf-8")
    # Excluded directories that must NOT be copied into workspace snapshot
    (proj / "node_modules" / "pkg").mkdir(parents=True)
    (proj / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
    (proj / "__pycache__").mkdir()
    (proj / "__pycache__" / "main.cpython-314.pyc").write_bytes(b"\x00\x01\x02")

    db, mgr, run_id = _setup_mgr(tmp_path, proj)
    try:
        ws1 = mgr.workspace_create(run_id, "snap-1", copy_env=True, dep_mode="none")
        ws2 = mgr.workspace_create(run_id, "snap-2", copy_env=True, dep_mode="none")
        p1, p2 = Path(ws1["path"]), Path(ws2["path"])

        assert ws1["mode"] == "snapshot"
        assert (p1 / "main.py").is_file()
        assert (p1 / ".env").read_text(encoding="utf-8") == "SECRET=abc\n"
        assert not (p1 / "node_modules").exists()
        assert not (p1 / "__pycache__").exists()
        assert "main.py" in ws1["snapshot_manifest"]["files"]
        assert ".env" not in ws1["snapshot_manifest"]["files"]

        # Worker 1 modifies main.py and adds helper.py
        (p1 / "main.py").write_text("print('v2')\n", encoding="utf-8")
        (p1 / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")

        st1 = mgr.workspace_status(ws1["id"])
        assert st1["dirty"] is True
        assert set(st1["changed_files"]) == {"helper.py", "main.py"}

        diff1 = mgr.workspace_diff(ws1["id"])
        assert set(diff1["files"]) == {"helper.py", "main.py"}
        assert "+print('v2')" in diff1["diff"]
        assert "+VALUE = 42" in diff1["diff"]

        # Worker 2 also modifies main.py differently and modifies config.json
        (p2 / "main.py").write_text("print('conflict-v2')\n", encoding="utf-8")
        (p2 / "config.json").write_text('{"port": 8080}\n', encoding="utf-8")

        # Unmerged snapshot workspace must reject cleanup
        with pytest.raises(WorkspaceCleanupGuardError):
            mgr.workspace_cleanup(ws1["id"], force=True)

        # Merge ws1 cleanly
        prev1 = mgr.workspace_merge_preview(ws1["id"])
        assert prev1["has_conflicts"] is False
        m1 = mgr.workspace_merge(ws1["id"])
        assert m1["merged"] is True
        assert (proj / "main.py").read_text(encoding="utf-8") == "print('v2')\n"
        assert (proj / "helper.py").read_text(encoding="utf-8") == "VALUE = 42\n"

        # Preview and merge ws2 -> must detect overlapping edit on main.py and NOT touch config.json!
        prev2 = mgr.workspace_merge_preview(ws2["id"])
        assert prev2["has_conflicts"] is True
        assert prev2["conflict_files"] == ["main.py"]
        assert (proj / "config.json").read_text(encoding="utf-8") == '{"port": 80}\n'

        m2 = mgr.workspace_merge(ws2["id"])
        assert m2["merged"] is False
        assert m2["has_conflicts"] is True
        assert m2["status"] == "conflict"
        assert m2["conflict_files"] == ["main.py"]
        # Atomic abort: non-conflicting config.json was NOT partially overwritten on conflict!
        assert (proj / "config.json").read_text(encoding="utf-8") == '{"port": 80}\n'
        assert (proj / "main.py").read_text(encoding="utf-8") == "print('v2')\n"

        # ws1 is merged & clean -> cleanup succeeds (and is idempotent); ws2 is conflict -> cleanup refused!
        assert mgr.workspace_cleanup(ws1["id"])["cleaned"] is True
        assert not p1.exists()
        assert mgr.workspace_cleanup(ws1["id"])["already_cleaned"] is True
        with pytest.raises(WorkspaceCleanupGuardError):
            mgr.workspace_cleanup(ws2["id"], force=True)
        assert p2.exists()

        # Verify snapshot deletion diff & merge
        (proj / "obsolete.txt").write_text("remove me\n", encoding="utf-8")
        ws3 = mgr.workspace_create(run_id, "snap-del", copy_env=False, dep_mode="none")
        p3 = Path(ws3["path"])
        (p3 / "obsolete.txt").unlink()
        diff3 = mgr.workspace_diff(ws3["id"])
        assert "obsolete.txt" in diff3["files"]
        assert "-remove me" in diff3["diff"]
        m3 = mgr.workspace_merge(ws3["id"])
        assert m3["merged"] is True
        assert not (proj / "obsolete.txt").exists()
        assert mgr.workspace_cleanup(ws3["id"])["cleaned"] is True
    finally:
        db.close()


@pytest.mark.parametrize("strategy", ["merge", "cherry-pick"])
def test_cleanup_rejects_post_merge_commit_after_restart(tmp_path: Path, strategy: str) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "post-merge")
        ws_path = Path(ws["path"])
        (ws_path / "first.txt").write_text("first\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "first worker commit")
        first_commit = _git(ws_path, "rev-parse", "HEAD").stdout.strip()
        # Divergence makes cherry-pick produce a different target commit ID.
        (repo / "main-only.txt").write_text("main\n", encoding="utf-8")
        _git(repo, "add", "main-only.txt")
        _git(repo, "commit", "-m", "main advances")
        assert mgr.workspace_merge(ws["id"], strategy=strategy)["merged"] is True

        settings = db.settings
        db.close()
        db = Database.from_settings(settings)
        mgr = WorkspaceManager(db, settings)
        (ws_path / "second.txt").write_text("not merged yet\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "post-merge worker commit")
        second_commit = _git(ws_path, "rev-parse", "HEAD").stdout.strip()
        assert mgr.workspace_status(ws["id"])["dirty"] is False
        assert not (repo / "second.txt").exists()

        with pytest.raises(WorkspaceCleanupGuardError, match="HEAD.*merged commit"):
            mgr.workspace_cleanup(ws["id"], force=True)
        assert ws_path.is_dir()
        assert _git(ws_path, "rev-parse", "HEAD").stdout.strip() == second_commit
        assert db.get_workspace(ws["id"])["merged_commit"] == first_commit

        assert mgr.workspace_merge(ws["id"], strategy=strategy)["merged"] is True
        assert (repo / "second.txt").read_text(encoding="utf-8") == "not merged yet\n"
        assert db.get_workspace(ws["id"])["merged_commit"] == second_commit
        target_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        assert mgr.workspace_merge(ws["id"], strategy=strategy)["commits_merged"] == []
        assert _git(repo, "rev-parse", "HEAD").stdout.strip() == target_head
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
        assert not ws_path.exists()
    finally:
        db.close()


@pytest.mark.parametrize("strategy", ["merge", "cherry-pick"])
def test_noop_merge_persists_cleanup_proof(tmp_path: Path, strategy: str) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "noop")
        assert mgr.workspace_merge(ws["id"], strategy=strategy)["merged"] is True
        settings = db.settings
        db.close()
        db = Database.from_settings(settings)
        mgr = WorkspaceManager(db, settings)
        assert db.get_workspace(ws["id"])["merged_commit"] == ws["base_commit"]
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
    finally:
        db.close()


def test_cleanup_rejects_legacy_merged_workspace_without_proof(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "legacy")
        db.update_workspace(ws["id"], status="merged")
        with pytest.raises(WorkspaceCleanupGuardError, match="missing merged commit proof"):
            mgr.workspace_cleanup(ws["id"], force=True)
        assert Path(ws["path"]).is_dir()
        assert mgr.workspace_merge(ws["id"])["merged"] is True
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
    finally:
        db.close()


@pytest.mark.parametrize("checkout", [("checkout", "-b", "other"), ("checkout", "--detach")])
def test_merge_and_cleanup_reject_changed_workspace_branch(tmp_path: Path, checkout: tuple[str, ...]) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "branch")
        ws_path = Path(ws["path"])
        assert mgr.workspace_merge(ws["id"])["merged"] is True
        _git(ws_path, *checkout)
        with pytest.raises(WorkspaceCleanupGuardError, match="expected branch"):
            mgr.workspace_cleanup(ws["id"])
        with pytest.raises(WorkspaceConflictError, match="expected branch"):
            mgr.workspace_merge(ws["id"])
        assert ws_path.is_dir()
        # HEAD can still match old proof while the recorded branch has new work.
        _git(ws_path, "checkout", ws["branch_name"])
        (ws_path / "new.txt").write_text("new branch work\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "new work on recorded branch")
        _git(ws_path, "checkout", "--detach", ws["base_commit"])
        with pytest.raises(WorkspaceCleanupGuardError):
            mgr.workspace_cleanup(ws["id"], force=True)
        assert _git(ws_path, "show", f"{ws['branch_name']}:new.txt").stdout == "new branch work\n"
    finally:
        db.close()


@pytest.mark.parametrize("strategy", ["merge", "cherry-pick"])
def test_merge_only_commit_is_not_false_noop(tmp_path: Path, strategy: str) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    _git(repo, "checkout", "-b", "side")
    (repo / "side.txt").write_text("side\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "side commit")
    _git(repo, "checkout", "main")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "merge-only")
        ws_path = Path(ws["path"])
        _git(ws_path, "merge", "--no-ff", "origin/side", "-m", "merge side")
        (ws_path / "resolution.txt").write_text("merge-only content\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "--amend", "--no-edit")
        _git(repo, "merge", "--no-ff", "side", "-m", "main merge side")
        if strategy == "cherry-pick":
            with pytest.raises(WorkspaceConflictError, match="merge commits"):
                mgr.workspace_merge(ws["id"], strategy=strategy)
            assert db.get_workspace(ws["id"])["merged_commit"] is None
            assert ws_path.is_dir()
            assert not (repo / "resolution.txt").exists()
        else:
            assert mgr.workspace_merge(ws["id"], strategy=strategy)["merged"] is True
            assert (repo / "resolution.txt").read_text(encoding="utf-8") == "merge-only content\n"
            assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
    finally:
        db.close()



def test_cherry_pick_does_not_certify_whitespace_equivalent_changes(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "indentation")
        ws_path = Path(ws["path"])
        source = "def f():\n    if False:\n        return 1\n    return 2\n"
        target = "def f():\n    if False:\n        return 1\n        return 2\n"
        (ws_path / "meaning.py").write_text(source, encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "source returns 2")
        (repo / "meaning.py").write_text(target, encoding="utf-8")
        _git(repo, "add", "meaning.py")
        _git(repo, "commit", "-m", "target returns None")
        assert mgr.workspace_merge(ws["id"], strategy="cherry-pick")["merged"] is False
        assert (repo / "meaning.py").read_text(encoding="utf-8") == target
        with pytest.raises(WorkspaceCleanupGuardError):
            mgr.workspace_cleanup(ws["id"])
        assert (ws_path / "meaning.py").read_text(encoding="utf-8") == source
    finally:
        db.close()


def test_repeat_cherry_pick_proof_is_scoped_to_target_history(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "targets")
        ws_path = Path(ws["path"])
        (ws_path / "first.txt").write_text("first\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "first")
        assert mgr.workspace_merge(ws["id"], strategy="cherry-pick")["merged"] is True
        first_target = _git(repo, "rev-parse", "HEAD").stdout.strip()
        assert db.get_workspace(ws["id"])["merged_target_commit"] == first_target
        (ws_path / "second.txt").write_text("second\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "second")
        _git(repo, "checkout", "-b", "alternate", ws["base_commit"])
        assert mgr.workspace_merge(ws["id"], strategy="cherry-pick")["merged"] is True
        assert (repo / "first.txt").read_text(encoding="utf-8") == "first\n"
        assert (repo / "second.txt").read_text(encoding="utf-8") == "second\n"
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
    finally:
        db.close()


def test_git_worktree_backend_create_preview_merge_and_cleanup(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "wt-worker", git_backend="worktree")
        assert ws["mode"] == "git_clone"
        assert ws["snapshot_manifest"]["git_backend"] == "worktree"
        ws_path = Path(ws["path"])
        assert ws_path.is_dir()
        assert (ws_path / ".git").is_file()

        (ws_path / "wt.txt").write_text("from worktree\n", encoding="utf-8")
        _git(ws_path, "add", "wt.txt")
        _git(ws_path, "commit", "-m", "worktree commit")

        preview = mgr.workspace_merge_preview(ws["id"])
        assert preview["has_conflicts"] is False
        assert "wt.txt" in preview["files_changed"]

        merged = mgr.workspace_merge(ws["id"], strategy="merge")
        assert merged["merged"] is True
        assert (repo / "wt.txt").read_text(encoding="utf-8") == "from worktree\n"

        cleaned = mgr.workspace_cleanup(ws["id"])
        assert cleaned["cleaned"] is True
        assert not ws_path.exists()
        branches = _git(repo, "branch", "--list", ws["branch_name"]).stdout.strip()
        assert branches == ""
    finally:
        db.close()


def test_git_worktree_create_does_not_delete_an_existing_branch(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        branch = f"swarm/{run_id[:12]}/worker"
        _git(repo, "switch", "-c", branch)
        _git(repo, "commit", "--allow-empty", "-m", "pre-existing work")
        original = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "switch", "main")

        with pytest.raises(WorkspaceGitError, match="already exists"):
            mgr.workspace_create(run_id, "worker", git_backend="worktree")

        assert _git(repo, "branch", "--list", branch).stdout.strip() == branch
        assert _git(repo, "rev-parse", branch).stdout.strip() == original
        assert len(_git(repo, "worktree", "list").stdout.splitlines()) == 1
        assert db.list_workspaces(run_id=run_id) == []
    finally:
        db.close()


@pytest.mark.parametrize("resource", [".env", "node_modules/"])
def test_git_worktree_copy_requires_existing_ignore_without_changing_main(tmp_path: Path, resource: str) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    if resource == ".env":
        relative_file = ".env"
        kwargs = {}
    else:
        (repo / "node_modules").mkdir()
        relative_file = "node_modules/package.txt"
        kwargs = {"dep_mode": "copy"}
    (repo / relative_file).write_text("fixture\n", encoding="utf-8")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        with pytest.raises(WorkspaceError, match="git_backend='clone'"):
            mgr.workspace_create(run_id, "worker", git_backend="worktree", **kwargs)
        assert not (repo / ".swarm-workspaces").exists()
        assert "?? " in _git(repo, "status", "--porcelain", "--", resource).stdout
        assert _git(repo, "branch", "--list", "swarm/*").stdout == ""
        assert db.list_workspaces(run_id=run_id) == []

        (repo / ".gitignore").write_text(f"{resource}\n", encoding="utf-8")
        _git(repo, "add", ".gitignore")
        _git(repo, "commit", "-m", "ignore generated local files")
        ws = mgr.workspace_create(run_id, "worker", git_backend="worktree", **kwargs)
        assert (Path(ws["path"]) / relative_file).read_text(encoding="utf-8") == "fixture\n"
        assert not mgr.workspace_status(ws["id"])["dirty"]
        assert resource not in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    finally:
        db.close()


@pytest.mark.parametrize("cleanup_name", ["workspace_cleanup", "workspace_gc_cleanup"])
def test_git_worktree_cleanup_preserves_a_locked_worktree(tmp_path: Path, cleanup_name: str) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "worker", git_backend="worktree")
        ws_path = Path(ws["path"])
        assert mgr.workspace_merge(ws["id"])["merged"]
        if cleanup_name == "workspace_gc_cleanup":
            db.update_run(run_id, status="completed")
        _git(repo, "worktree", "lock", str(ws_path))
        if cleanup_name == "workspace_gc_cleanup":
            safety = mgr.workspace_gc_safety(ws["id"])
            assert not safety["safe_to_clean"]
            assert "locked" in safety["reason"]

        cleanup = getattr(mgr, cleanup_name)
        with pytest.raises(WorkspaceError, match="locked"):
            cleanup(ws["id"])
        assert ws_path.is_dir()
        assert ws["branch_name"] in _git(repo, "worktree", "list", "--porcelain").stdout
        assert db.get_workspace(ws["id"])["status"] == "merged"

        _git(repo, "worktree", "unlock", str(ws_path))
        assert cleanup(ws["id"])["cleaned"]
        assert not ws_path.exists()
        assert ws["branch_name"] not in _git(repo, "worktree", "list", "--porcelain").stdout
        assert _git(repo, "branch", "--list", ws["branch_name"]).stdout == ""
    finally:
        db.close()


def test_git_worktree_cleanup_preserves_repurposed_branch_when_checkout_is_gone(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "worker", git_backend="worktree")
        branch = ws["branch_name"]
        assert mgr.workspace_merge(ws["id"])["merged"]
        _git(repo, "worktree", "remove", ws["path"])
        _git(repo, "switch", branch)
        _git(repo, "commit", "--allow-empty", "-m", "new work after removing the checkout")
        new_tip = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "switch", "main")

        with pytest.raises(WorkspaceCleanupGuardError, match="differs from expected commit"):
            mgr.workspace_cleanup(ws["id"])

        assert _git(repo, "rev-parse", branch).stdout.strip() == new_tip
        assert db.get_workspace(ws["id"])["status"] == "merged"
        assert not mgr.workspace_gc_safety(ws["id"])["safe_to_clean"]
    finally:
        db.close()


@pytest.mark.parametrize("backend", ["clone", "worktree"])
def test_git_cleanup_with_non_object_legacy_manifest(tmp_path: Path, backend: str) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "worker", git_backend=backend)
        assert mgr.workspace_merge(ws["id"])["merged"]
        db.update_workspace(ws["id"], snapshot_manifest=["legacy"])

        if backend == "clone":
            assert mgr.workspace_cleanup(ws["id"])["cleaned"]
            assert not Path(ws["path"]).exists()
        else:
            assert not mgr.workspace_gc_safety(ws["id"])["safe_to_clean"]
            with pytest.raises(WorkspaceCleanupGuardError, match="worktree.*metadata"):
                mgr.workspace_cleanup(ws["id"])
            assert Path(ws["path"]).is_dir()
            assert ws["branch_name"] in _git(repo, "worktree", "list", "--porcelain").stdout
            assert db.get_workspace(ws["id"])["status"] == "merged"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Diff archive tests (B1, B2, B3, pre-cleanup fallback, discard marker)
# ---------------------------------------------------------------------------


def _setup_gated_mgr(
    tmp_path: Path,
    project_root: Path,
    port_range: tuple[int, int] = (18841, 18860),
) -> tuple[Database, WorkspaceManager, str]:
    settings = Settings(data_dir=tmp_path / "data", port_range=port_range)
    db = Database.from_settings(settings)
    run = db.create_run(
        mode="swarm",
        title="gated archive test run",
        project_root=project_root,
    )
    db.connect().execute("UPDATE runs SET workflow_version=2 WHERE id=?", (run["id"],))
    return db, WorkspaceManager(db, settings), run["id"]


def _approve_gated_candidate(
    tmp_path: Path,
    db: Database,
    run_id: str,
    ws: dict,
    owned_files: list[str],
):
    from orchestrator.workflow import WorkflowService

    db.save_task_packet(
        run_id,
        title="Archive gate test",
        goal="verify merge diff archive",
        file_ownership={ws["worker_name"]: owned_files},
        acceptance_criteria=["diff archive persisted"],
    )
    db.upsert_worker(run_id, ws["worker_name"], role="coder", agent_id="/root/test-writer")
    db.upsert_worker(run_id, "verifier", role="verifier", agent_id="/root/test-verifier")
    service = WorkflowService(db)
    step = service.step_save(run_id, "main", ws["worker_name"], "verifier", workspace_id=ws["id"])
    for action in ("dispatch", "accept", "submit"):
        step = service.step_advance(step["id"], action, step["revision"])
    artifact = service.capture(step["id"], "candidate")
    evidence = tmp_path / "archive-gate-evidence.txt"
    evidence.write_text("Synthetic unit test evidence for archive gate verification.", encoding="utf-8")
    service.record(
        step["id"],
        artifact["id"],
        "verifier",
        "PASS",
        [{"criterion": "diff archive persisted", "status": "PASS"}],
        [str(evidence)],
        "candidate",
    )
    return service, service.get_step(step["id"]), evidence


def _pass_integrated_gate(service, step: dict, evidence: Path) -> None:
    artifact = service.capture(step["id"], "integrated")
    service.record(
        step["id"],
        artifact["id"],
        "verifier",
        "PASS",
        [{"criterion": "diff archive persisted", "status": "PASS"}],
        [str(evidence)],
        "integrated",
    )


@pytest.mark.parametrize("gated", [True, False])
def test_b1_snapshot_merge_and_cleanup_preserves_diff_archive_and_light_list_isolation(
    tmp_path: Path, gated: bool
) -> None:
    proj = tmp_path / "snap_proj"
    proj.mkdir()
    (proj / "app.py").write_text("line1 = 'v1'\nline2 = 'keep'\n", encoding="utf-8")
    (proj / "remove.txt").write_text("old1\nold2\n", encoding="utf-8")

    setup = _setup_gated_mgr if gated else _setup_mgr
    db, mgr, run_id = setup(tmp_path, proj)
    try:
        ws = mgr.workspace_create(run_id, "snap-writer", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])

        # Modify app.py (+2, -1), add added.py (+3, -0), delete remove.txt (+0, -2)
        (ws_path / "app.py").write_text(
            "line1 = 'v2'\nline1b = 'extra'\nline2 = 'keep'\n",
            encoding="utf-8",
        )
        (ws_path / "added.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
        (ws_path / "remove.txt").unlink()

        service = step = evidence = None
        if gated:
            service, step, evidence = _approve_gated_candidate(
                tmp_path, db, run_id, ws, ["app.py", "added.py", "remove.txt"]
            )

        merge_res = mgr.workspace_merge(ws["id"])
        assert merge_res["merged"] is True
        assert (proj / "app.py").read_text(encoding="utf-8") == "line1 = 'v2'\nline1b = 'extra'\nline2 = 'keep'\n"
        assert (proj / "added.py").read_text(encoding="utf-8") == "a = 1\nb = 2\nc = 3\n"
        assert not (proj / "remove.txt").exists()

        # Archive must be persisted during merge BEFORE target advance wiped diff visibility.
        ws_merged = db.get_workspace(ws["id"])
        assert ws_merged is not None
        merged_archive = ws_merged["snapshot_manifest"]["diff_archive"]
        assert merged_archive["source"] == "merge"
        merged_captured_at = merged_archive["captured_at"]

        if gated:
            _pass_integrated_gate(service, step, evidence)

        clean_res = mgr.workspace_cleanup(ws["id"])
        assert clean_res["cleaned"] is True
        assert not ws_path.exists()

        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        assert ws_cleaned["status"] == "cleaned"
        archive = ws_cleaned["snapshot_manifest"]["diff_archive"]

        assert archive["version"] == 1
        assert archive["source"] == "merge"
        assert archive["captured_at"] == merged_captured_at
        assert isinstance(archive["captured_at"], (int, float)) and archive["captured_at"] > 0
        assert archive["mode"] == "snapshot"
        assert archive["base_commit"] is None
        assert archive["merged_commit"] is None
        assert archive["merged_target_commit"] is None
        assert archive["commits_ahead"] == 0
        assert archive["total_files"] == 3
        assert sorted(archive["file_statuses"], key=lambda item: item["path"]) == [
            {"path": "added.py", "status": "A"},
            {"path": "app.py", "status": "M"},
            {"path": "remove.txt", "status": "D"},
        ]
        assert archive["file_statuses_truncated"] is False
        assert archive["added_lines"] == 5
        assert archive["deleted_lines"] == 3
        assert archive["truncated"] is False
        assert archive["diff"]
        assert "+line1 = 'v2'" in archive["diff"]
        assert "-line1 = 'v1'" in archive["diff"]
        assert "+a = 1" in archive["diff"]
        assert "-old1" in archive["diff"]
        assert archive["diff_bytes"] == len(archive["diff"].encode("utf-8"))
        assert not archive.get("capture_error")

        # Query isolation: light workspace listing MUST drop both files and diff_archive.
        light_rows = db.list_workspaces(run_id=run_id, include_files=False)
        assert len(light_rows) == 1
        assert "diff_archive" not in light_rows[0]["snapshot_manifest"]
        assert "files" not in light_rows[0]["snapshot_manifest"]

        # Full workspace reads preserve diff_archive even after cleanup and DB reopen.
        full_rows = db.list_workspaces(run_id=run_id, include_files=True)
        assert len(full_rows) == 1
        assert full_rows[0]["snapshot_manifest"]["diff_archive"] == archive

        settings = db.settings
        db.close()
        db = Database.from_settings(settings)
        reopened = db.get_workspace(ws["id"])
        assert reopened is not None
        assert reopened["status"] == "cleaned"
        assert reopened["snapshot_manifest"]["diff_archive"] == archive
    finally:
        db.close()


@pytest.mark.parametrize(
    ("gated", "strategy"),
    [
        (True, "merge"),
        (True, "cherry-pick"),
        (False, "merge"),
        (False, "cherry-pick"),
    ],
)
def test_b2_git_clone_merge_and_cleanup_preserves_diff_archive(
    tmp_path: Path, gated: bool, strategy: str
) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    base_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()

    setup = _setup_gated_mgr if gated else _setup_mgr
    db, mgr, run_id = setup(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "git-writer", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])

        # Commit 1: modify app.py (+1, -1) and add feature.py (+3, -0)
        (ws_path / "app.py").write_text("line1 = 'updated'\nline2 = 'unchanged'\n", encoding="utf-8")
        (ws_path / "feature.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "commit 1: update app and add feature")

        # Commit 2: append to feature.py (+1, -0) and delete README.md (+0, -1)
        (ws_path / "feature.py").write_text("x = 1\ny = 2\nz = 3\nw = 4\n", encoding="utf-8")
        (ws_path / "README.md").unlink()
        _git(ws_path, "add", "-A")
        _git(ws_path, "commit", "-m", "commit 2: extend feature and drop readme")
        source_commit = _git(ws_path, "rev-parse", "HEAD").stdout.strip()

        # Advance main with a non-conflicting file so target_commit != source_commit.
        (repo / "main_only.txt").write_text("main advance\n", encoding="utf-8")
        _git(repo, "add", "main_only.txt")
        _git(repo, "commit", "-m", "main non-conflicting advance")

        service = step = evidence = None
        if gated:
            service, step, evidence = _approve_gated_candidate(
                tmp_path, db, run_id, ws, ["app.py", "feature.py", "README.md"]
            )

        merge_res = mgr.workspace_merge(ws["id"], strategy=strategy)
        assert merge_res["merged"] is True
        target_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
        assert target_commit != source_commit

        if gated:
            _pass_integrated_gate(service, step, evidence)

        clean_res = mgr.workspace_cleanup(ws["id"])
        assert clean_res["cleaned"] is True
        assert not ws_path.exists()

        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        assert ws_cleaned["status"] == "cleaned"
        archive = ws_cleaned["snapshot_manifest"]["diff_archive"]

        assert archive["version"] == 1
        assert archive["source"] == "merge"
        assert isinstance(archive["captured_at"], (int, float)) and archive["captured_at"] > 0
        assert archive["mode"] == "git_clone"
        assert archive["base_commit"] == base_commit
        assert archive["merged_commit"] == source_commit
        assert archive["merged_target_commit"] == target_commit
        assert archive["commits_ahead"] == 2
        assert archive["total_files"] == 3
        assert sorted(archive["file_statuses"], key=lambda item: item["path"]) == [
            {"path": "README.md", "status": "D"},
            {"path": "app.py", "status": "M"},
            {"path": "feature.py", "status": "A"},
        ]
        assert archive["file_statuses_truncated"] is False
        assert archive["added_lines"] == 5
        assert archive["deleted_lines"] == 2
        assert archive["truncated"] is False
        assert archive["diff"]
        assert "+line1 = 'updated'" in archive["diff"]
        assert "+w = 4" in archive["diff"]
        assert "-# Demo" in archive["diff"]
        assert "main_only.txt" not in archive["diff"]
        assert archive["diff_bytes"] == len(archive["diff"].encode("utf-8"))
        assert not archive.get("capture_error")

        # Light list must not leak diff_archive.
        light_rows = db.list_workspaces(run_id=run_id, include_files=False)
        assert len(light_rows) == 1
        assert "diff_archive" not in light_rows[0]["snapshot_manifest"]
    finally:
        db.close()


def test_b2_git_worktree_merge_preserves_existing_manifest_keys_with_diff_archive(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "wt-archive", git_backend="worktree")
        ws_path = Path(ws["path"])
        (ws_path / "wt_note.txt").write_text("worktree line\n", encoding="utf-8")
        _git(ws_path, "add", "wt_note.txt")
        _git(ws_path, "commit", "-m", "add wt_note")

        assert mgr.workspace_merge(ws["id"])["merged"] is True
        ws_merged = db.get_workspace(ws["id"])
        assert ws_merged is not None
        assert ws_merged["snapshot_manifest"]["git_backend"] == "worktree"
        assert ws_merged["snapshot_manifest"]["diff_archive"]["total_files"] == 1

        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        assert ws_cleaned["snapshot_manifest"]["git_backend"] == "worktree"
        assert ws_cleaned["snapshot_manifest"]["diff_archive"]["source"] == "merge"
        assert "+worktree line" in ws_cleaned["snapshot_manifest"]["diff_archive"]["diff"]
    finally:
        db.close()


@pytest.mark.parametrize("mode", ["snapshot", "git_clone"])
def test_b3_diff_archive_truncates_utf8_on_newline_boundary_with_full_line_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    cap_bytes = 280
    monkeypatch.setenv("TRI_ORCH_DIFF_ARCHIVE_MAX_BYTES", str(cap_bytes))

    if mode == "git_clone":
        root = _init_git_repo(tmp_path / "repo")
    else:
        root = tmp_path / "proj"
        root.mkdir()
        (root / "app.py").write_text("line1 = 'base'\nline2 = 'unchanged'\n", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, root)
    try:
        ws = mgr.workspace_create(run_id, f"trunc-{mode}", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])

        # Modify app.py (+2, -2) and add big_utf8.txt (+30, -0) -> full counts: +32 / -2
        (ws_path / "app.py").write_text("line1 = 'changed'\nline2 = 'changed'\n", encoding="utf-8")
        big_lines = [f"第{i:02d}行：中文多字节测试截断边界-payload-{i:02d}\n" for i in range(30)]
        (ws_path / "big_utf8.txt").write_text("".join(big_lines), encoding="utf-8")
        if mode == "git_clone":
            _git(ws_path, "add", ".")
            _git(ws_path, "commit", "-m", "add large utf8 diff")

        merge_res = mgr.workspace_merge(ws["id"])
        assert merge_res["merged"] is True

        ws_merged = db.get_workspace(ws["id"])
        assert ws_merged is not None
        archive = ws_merged["snapshot_manifest"]["diff_archive"]

        assert archive["truncated"] is True
        encoded = archive["diff"].encode("utf-8")
        assert 0 < len(encoded) <= cap_bytes
        assert archive["diff_bytes"] == len(encoded)
        assert archive["diff"].endswith("\n")
        assert "\ufffd" not in archive["diff"]
        # Counts MUST reflect the full pre-truncation diff, not the truncated prefix.
        assert archive["added_lines"] == 32
        assert archive["deleted_lines"] == 2
        assert archive["total_files"] == 2
        assert len(archive["file_statuses"]) == 2
    finally:
        db.close()


@pytest.mark.parametrize("mode", ["snapshot", "git_clone"])
def test_b3_diff_archive_max_bytes_zero_omits_diff_body_but_preserves_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("TRI_ORCH_DIFF_ARCHIVE_MAX_BYTES", "0")

    if mode == "git_clone":
        root = _init_git_repo(tmp_path / "repo")
    else:
        root = tmp_path / "proj"
        root.mkdir()
        (root / "app.py").write_text("line1 = 'base'\nline2 = 'unchanged'\n", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, root)
    try:
        ws = mgr.workspace_create(run_id, f"zero-{mode}", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])

        (ws_path / "app.py").write_text("line1 = 'new'\nline1b = 'added'\nline2 = 'unchanged'\n", encoding="utf-8")
        (ws_path / "extra.py").write_text("e1 = 1\ne2 = 2\ne3 = 3\n", encoding="utf-8")
        if mode == "git_clone":
            _git(ws_path, "add", ".")
            _git(ws_path, "commit", "-m", "changes with zero cap")

        assert mgr.workspace_merge(ws["id"])["merged"] is True
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True

        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        archive = ws_cleaned["snapshot_manifest"]["diff_archive"]

        assert archive["diff"] == ""
        assert archive["diff_bytes"] == 0
        assert archive["truncated"] is True
        assert archive["total_files"] == 2
        assert sorted(archive["file_statuses"], key=lambda item: item["path"]) == [
            {"path": "app.py", "status": "M"},
            {"path": "extra.py", "status": "A"},
        ]
        assert archive["added_lines"] == 5
        assert archive["deleted_lines"] == 1
    finally:
        db.close()


def test_b3_diff_archive_caps_file_statuses_at_500_preserving_total_files(tmp_path: Path) -> None:
    proj = tmp_path / "many_files"
    proj.mkdir()
    (proj / "seed.txt").write_text("seed\n", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, proj)
    try:
        ws = mgr.workspace_create(run_id, "bulk-writer", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])
        bulk_dir = ws_path / "bulk"
        bulk_dir.mkdir()
        total_created = 505
        for idx in range(total_created):
            (bulk_dir / f"f_{idx:03d}.txt").write_text(f"val={idx}\n", encoding="utf-8")

        assert mgr.workspace_merge(ws["id"])["merged"] is True
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True

        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        archive = ws_cleaned["snapshot_manifest"]["diff_archive"]

        assert archive["total_files"] == total_created
        assert len(archive["file_statuses"]) == 500
        assert archive["file_statuses_truncated"] is True
        assert archive["added_lines"] == total_created
        assert archive["deleted_lines"] == 0
    finally:
        db.close()


def test_pre_cleanup_fallback_captures_missing_archive_before_deleting_dir(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    base_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "precleanup-git", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])
        (ws_path / "app.py").write_text("line1 = 'fallback'\nline2 = 'unchanged'\n", encoding="utf-8")
        (ws_path / "added.txt").write_text("hello fallback\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "pre-upgrade merged commit")
        source_commit = _git(ws_path, "rev-parse", "HEAD").stdout.strip()

        assert mgr.workspace_merge(ws["id"])["merged"] is True

        # Simulate a pre-upgrade merged workspace whose snapshot_manifest lacks diff_archive.
        merged_ws = db.get_workspace(ws["id"])
        assert merged_ws is not None
        stripped_manifest = {
            k: v for k, v in (merged_ws["snapshot_manifest"] or {}).items() if k != "diff_archive"
        }
        db.update_workspace(ws["id"], snapshot_manifest=stripped_manifest)
        assert "diff_archive" not in (db.get_workspace(ws["id"])["snapshot_manifest"] or {})
        assert ws_path.is_dir()

        clean_res = mgr.workspace_cleanup(ws["id"])
        assert clean_res["cleaned"] is True
        assert not ws_path.exists()

        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        assert ws_cleaned["status"] == "cleaned"
        archive = ws_cleaned["snapshot_manifest"]["diff_archive"]

        assert archive["version"] == 1
        assert archive["source"] == "pre_cleanup"
        assert archive["mode"] == "git_clone"
        assert archive["base_commit"] == base_commit
        assert archive["merged_commit"] == source_commit
        assert archive["commits_ahead"] == 1
        assert archive["total_files"] == 2
        assert sorted(archive["file_statuses"], key=lambda item: item["path"]) == [
            {"path": "added.txt", "status": "A"},
            {"path": "app.py", "status": "M"},
        ]
        assert archive["added_lines"] == 2
        assert archive["deleted_lines"] == 1
        assert "+line1 = 'fallback'" in archive["diff"]
        assert "+hello fallback" in archive["diff"]
    finally:
        db.close()


@pytest.mark.parametrize("mode", ["snapshot", "git_clone"])
def test_workspace_discard_writes_lightweight_discarded_clean_marker(
    tmp_path: Path, mode: str
) -> None:
    if mode == "git_clone":
        root = _init_git_repo(tmp_path / "repo")
    else:
        root = tmp_path / "proj"
        root.mkdir()
        (root / "app.py").write_text("line1 = 'clean'\n", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, root)
    try:
        ws = mgr.workspace_create(run_id, f"discard-{mode}", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])
        assert ws_path.is_dir()

        db.update_run(run_id, status="failed")
        res = mgr.workspace_discard(ws["id"], reason="cancelled before worker started")
        assert res["discarded"] is True
        assert res["status"] == "cleaned"
        assert not ws_path.exists()

        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        assert ws_cleaned["status"] == "cleaned"
        archive = ws_cleaned["snapshot_manifest"]["diff_archive"]

        assert archive["version"] == 1
        assert archive["source"] == "discarded_clean"
        assert isinstance(archive["captured_at"], (int, float)) and archive["captured_at"] > 0
        assert archive["mode"] == mode
        assert archive["base_commit"] == ws["base_commit"]
        assert archive["merged_commit"] is None
        assert archive["merged_target_commit"] is None
        assert archive["commits_ahead"] == 0
        assert archive["total_files"] == 0
        assert archive["file_statuses"] == []
        assert archive["file_statuses_truncated"] is False
        assert archive["added_lines"] == 0
        assert archive["deleted_lines"] == 0
        assert archive["diff"] == ""
        assert archive["truncated"] is False
        assert archive["diff_bytes"] == 0

        # Light list must not include diff_archive either.
        light_rows = db.list_workspaces(run_id=run_id, include_files=False)
        assert len(light_rows) == 1
        assert "diff_archive" not in light_rows[0]["snapshot_manifest"]
    finally:
        db.close()


def test_b3_diff_archive_tiny_max_bytes_below_first_line_cuts_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRI_ORCH_DIFF_ARCHIVE_MAX_BYTES", "8")
    proj = tmp_path / "tiny_cap"
    proj.mkdir()
    (proj / "app.py").write_text("old_line = 1\n", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, proj)
    try:
        ws = mgr.workspace_create(run_id, "tiny-cap", copy_env=False, dep_mode="none")
        (Path(ws["path"]) / "app.py").write_text("new_line = 2\n", encoding="utf-8")

        assert mgr.workspace_merge(ws["id"])["merged"] is True
        archive = db.get_workspace(ws["id"])["snapshot_manifest"]["diff_archive"]

        assert archive["truncated"] is True
        assert archive["diff"] == ""
        assert archive["diff_bytes"] == 0
        assert archive["added_lines"] == 1
        assert archive["deleted_lines"] == 1
        assert archive["total_files"] == 1
    finally:
        db.close()


@pytest.mark.parametrize("gated", [True, False])
def test_b3_fail_open_on_snapshot_merge_read_and_builder_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gated: bool
) -> None:
    from orchestrator import workspace_mgr

    proj = tmp_path / "fail_open_snap"
    proj.mkdir()
    (proj / "app.py").write_text("v = 1\n", encoding="utf-8")

    setup = _setup_gated_mgr if gated else _setup_mgr
    db, mgr, run_id = setup(tmp_path, proj)
    try:
        ws = mgr.workspace_create(run_id, "snap-failopen", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])
        (ws_path / "app.py").write_text("v = 2\n", encoding="utf-8")
        (ws_path / "added.txt").write_text("new file\n", encoding="utf-8")

        service = step = evidence = None
        if gated:
            service, step, evidence = _approve_gated_candidate(
                tmp_path, db, run_id, ws, ["app.py", "added.txt"]
            )

        def broken_reader(*args, **kwargs):
            raise OSError("simulated snapshot read failure")

        with monkeypatch.context() as mp:
            mp.setattr(workspace_mgr, "_read_text_lines_or_binary", broken_reader)
            merge_res = mgr.workspace_merge(ws["id"])

        # Merge MUST succeed and apply changes without rollback.
        assert merge_res["merged"] is True
        assert (proj / "app.py").read_text(encoding="utf-8") == "v = 2\n"
        assert (proj / "added.txt").read_text(encoding="utf-8") == "new file\n"

        ws_merged = db.get_workspace(ws["id"])
        assert ws_merged is not None
        assert ws_merged["status"] == "merged"
        archive = ws_merged["snapshot_manifest"]["diff_archive"]
        assert archive["version"] == 1
        assert archive["source"] == "merge"
        assert archive["mode"] == "snapshot"
        assert archive["total_files"] == 2
        assert "simulated snapshot read failure" in archive["capture_error"]

        if gated:
            _pass_integrated_gate(service, step, evidence)
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
        assert not ws_path.exists()
        assert db.get_workspace(ws["id"])["snapshot_manifest"]["diff_archive"] == archive
    finally:
        db.close()


@pytest.mark.parametrize("gated", [True, False])
def test_b3_fail_open_on_git_merge_capture_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gated: bool
) -> None:
    from orchestrator import workspace_mgr

    repo = _init_git_repo(tmp_path / "repo")
    base_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
    setup = _setup_gated_mgr if gated else _setup_mgr
    db, mgr, run_id = setup(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "git-failopen", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])
        (ws_path / "app.py").write_text("line1 = 'failopen'\nline2 = 'unchanged'\n", encoding="utf-8")
        _git(ws_path, "add", ".")
        _git(ws_path, "commit", "-m", "git fail-open commit")
        source_commit = _git(ws_path, "rev-parse", "HEAD").stdout.strip()

        service = step = evidence = None
        if gated:
            service, step, evidence = _approve_gated_candidate(tmp_path, db, run_id, ws, ["app.py"])

        real_run_git = workspace_mgr._run_git

        def failing_archive_git(repo_dir, *args, **kwargs):
            if "diff" in args and ("--name-status" in args or "--no-color" in args):
                raise WorkspaceGitError("simulated git archive diff failure")
            return real_run_git(repo_dir, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(workspace_mgr, "_run_git", failing_archive_git)
            merge_res = mgr.workspace_merge(ws["id"])

        assert merge_res["merged"] is True
        assert (repo / "app.py").read_text(encoding="utf-8") == "line1 = 'failopen'\nline2 = 'unchanged'\n"
        target_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()

        ws_merged = db.get_workspace(ws["id"])
        assert ws_merged is not None
        assert ws_merged["status"] == "merged"
        archive = ws_merged["snapshot_manifest"]["diff_archive"]
        assert archive["version"] == 1
        assert archive["source"] == "merge"
        assert archive["mode"] == "git_clone"
        assert archive["base_commit"] == base_commit
        assert archive["merged_commit"] == source_commit
        assert archive["merged_target_commit"] == target_commit
        assert "simulated git archive diff failure" in archive["capture_error"]

        if gated:
            _pass_integrated_gate(service, step, evidence)
        assert mgr.workspace_cleanup(ws["id"])["cleaned"] is True
        assert not ws_path.exists()
        assert db.get_workspace(ws["id"])["snapshot_manifest"]["diff_archive"] == archive
    finally:
        db.close()


@pytest.mark.parametrize("mode", ["snapshot", "git_clone"])
def test_b3_fail_open_on_pre_cleanup_fallback_capture_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from orchestrator import workspace_mgr

    if mode == "git_clone":
        root = _init_git_repo(tmp_path / "repo")
    else:
        root = tmp_path / "proj"
        root.mkdir()
        (root / "app.py").write_text("v = 1\n", encoding="utf-8")

    db, mgr, run_id = _setup_mgr(tmp_path, root)
    try:
        ws = mgr.workspace_create(run_id, f"preclean-err-{mode}", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])
        (ws_path / "app.py").write_text("v = 2\n", encoding="utf-8")
        if mode == "git_clone":
            _git(ws_path, "add", ".")
            _git(ws_path, "commit", "-m", "commit before pre-cleanup error")

        assert mgr.workspace_merge(ws["id"])["merged"] is True

        # Strip diff_archive so workspace_cleanup exercises the pre_cleanup fallback path.
        merged_ws = db.get_workspace(ws["id"])
        assert merged_ws is not None
        stripped = {
            k: v for k, v in (merged_ws["snapshot_manifest"] or {}).items() if k != "diff_archive"
        }
        db.update_workspace(ws["id"], snapshot_manifest=stripped)
        assert ws_path.is_dir()

        def broken_builder(*args, **kwargs):
            raise RuntimeError("simulated pre-cleanup archive capture crash")

        with monkeypatch.context() as mp:
            mp.setattr(workspace_mgr, "_build_diff_archive", broken_builder)
            clean_res = mgr.workspace_cleanup(ws["id"])

        # Cleanup MUST still succeed, remove the directory, and record capture_error.
        assert clean_res["cleaned"] is True
        assert clean_res["status"] == "cleaned"
        assert not ws_path.exists()

        ws_cleaned = db.get_workspace(ws["id"])
        assert ws_cleaned is not None
        assert ws_cleaned["status"] == "cleaned"
        archive = ws_cleaned["snapshot_manifest"]["diff_archive"]
        assert archive["version"] == 1
        assert archive["source"] == "pre_cleanup"
        assert archive["mode"] == mode
        assert "simulated pre-cleanup archive capture crash" in archive["capture_error"]
    finally:
        db.close()


def test_pre_cleanup_fallback_gc_and_snapshot_and_missing_dir_no_fabrication(tmp_path: Path) -> None:
    # 1. Completed run GC cleanup captures missing pre_cleanup archive while dir exists.
    repo = _init_git_repo(tmp_path / "repo")
    db, mgr, run_id = _setup_mgr(tmp_path, repo)
    try:
        ws = mgr.workspace_create(run_id, "gc-preclean", copy_env=False, dep_mode="none")
        ws_path = Path(ws["path"])
        (ws_path / "gc_note.txt").write_text("gc fallback\n", encoding="utf-8")
        _git(ws_path, "add", "gc_note.txt")
        _git(ws_path, "commit", "-m", "gc commit")
        assert mgr.workspace_merge(ws["id"])["merged"] is True

        merged_ws = db.get_workspace(ws["id"])
        assert merged_ws is not None
        db.update_workspace(
            ws["id"],
            snapshot_manifest={
                k: v for k, v in (merged_ws["snapshot_manifest"] or {}).items() if k != "diff_archive"
            },
        )
        db.update_run(run_id, status="completed")

        assert mgr.workspace_gc_cleanup(ws["id"])["cleaned"] is True
        assert not ws_path.exists()
        gc_archive = db.get_workspace(ws["id"])["snapshot_manifest"]["diff_archive"]
        assert gc_archive["source"] == "pre_cleanup"
        assert gc_archive["total_files"] == 1
        assert "+gc fallback" in gc_archive["diff"]
    finally:
        db.close()

    # 2. Snapshot pre_cleanup fallback works when dir still exists, and does NOT fabricate when dir is gone.
    proj = tmp_path / "snap_preclean"
    proj.mkdir()
    (proj / "a.txt").write_text("a\n", encoding="utf-8")
    db2, mgr2, run_id2 = _setup_mgr(tmp_path / "snap_case", proj)
    try:
        ws_present = mgr2.workspace_create(run_id2, "snap-present", copy_env=False, dep_mode="none")
        (Path(ws_present["path"]) / "a.txt").write_text("b\n", encoding="utf-8")
        assert mgr2.workspace_merge(ws_present["id"])["merged"] is True
        m_present = db2.get_workspace(ws_present["id"])["snapshot_manifest"]
        db2.update_workspace(
            ws_present["id"],
            snapshot_manifest={k: v for k, v in m_present.items() if k != "diff_archive"},
        )
        assert mgr2.workspace_cleanup(ws_present["id"])["cleaned"] is True
        snap_archive = db2.get_workspace(ws_present["id"])["snapshot_manifest"]["diff_archive"]
        assert snap_archive["version"] == 1
        assert snap_archive["source"] == "pre_cleanup"
        assert snap_archive["mode"] == "snapshot"

        # If directory is already absent on disk before cleanup, never fabricate a fake archive.
        ws_absent = mgr2.workspace_create(run_id2, "snap-absent", copy_env=False, dep_mode="none")
        assert mgr2.workspace_merge(ws_absent["id"])["merged"] is True
        m_absent = db2.get_workspace(ws_absent["id"])["snapshot_manifest"]
        db2.update_workspace(
            ws_absent["id"],
            snapshot_manifest={k: v for k, v in m_absent.items() if k != "diff_archive"},
        )
        from orchestrator.workspace_mgr import _rmtree_safe

        _rmtree_safe(Path(ws_absent["path"]))
        assert not Path(ws_absent["path"]).exists()
        db2.update_run(run_id2, status="completed")
        assert mgr2.workspace_cleanup(ws_absent["id"])["cleaned"] is True
        assert "diff_archive" not in (db2.get_workspace(ws_absent["id"])["snapshot_manifest"] or {})
    finally:
        db2.close()
