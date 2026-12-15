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
