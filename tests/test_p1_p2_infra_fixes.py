"""Regression tests for B3 (.triignore partial capture), B4 (Windows log rollover & bootstrap),
B7 (verify_runner heartbeat proxy bypass), and B9 (codex_bridge legacy threads schema).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from orchestrator import codex_bridge, mcp_shim, verify_runner
from orchestrator.artifacts import capture_content, digest, recapture
from orchestrator.config import Settings


# ---------------------------------------------------------------------------
# B3: capture_content(root, paths=...) honors root .triignore consistently
# ---------------------------------------------------------------------------


def test_b3_capture_content_subdir_and_single_file_respect_root_triignore(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "subdir" / "generated").mkdir(parents=True)
    (root / "subdir" / "__pycache__").mkdir(parents=True)
    (root / "ignored_tree" / "nested").mkdir(parents=True)

    (root / ".triignore").write_text(
        "\n".join([
            "# Ignore logs everywhere",
            "*.log",
            "# Path-scoped dir & file relative to project root",
            "subdir/generated/",
            "subdir/drop.txt",
            "# Root-anchored file must NOT exclude subdir/root_only.tmp",
            "/root_only.tmp",
            "# Whole directory excluded",
            "ignored_tree/",
        ]) + "\n",
        encoding="utf-8",
    )

    (root / "root_only.tmp").write_text("root ignored\n", encoding="utf-8")
    (root / "subdir" / "keep.py").write_text("print('ok')\n", encoding="utf-8")
    (root / "subdir" / "root_only.tmp").write_text("kept in subdir\n", encoding="utf-8")
    (root / "subdir" / "debug.log").write_text("noise 1\n", encoding="utf-8")
    (root / "subdir" / "drop.txt").write_text("dropped\n", encoding="utf-8")
    (root / "subdir" / "generated" / "out.bin").write_bytes(b"\x00\x01\x02")
    (root / "subdir" / "__pycache__" / "keep.cpython-312.pyc").write_bytes(b"pyc")
    (root / "ignored_tree" / "a.py").write_text("ignored a\n", encoding="utf-8")
    (root / "ignored_tree" / "nested" / "b.py").write_text("ignored b\n", encoding="utf-8")

    full = capture_content(root)
    full_subdir_keys = {k for k in full["manifest"] if k.startswith("subdir/")}
    assert full_subdir_keys == {"subdir/keep.py", "subdir/root_only.tmp"}

    # Subdir capture must match full-tree capture boundary for subdir/
    sub = capture_content(root, paths=["subdir"])
    assert set(sub["manifest"]) == full_subdir_keys
    assert sub["manifest"]["subdir/keep.py"] == full["manifest"]["subdir/keep.py"]
    assert sub["manifest"]["subdir/root_only.tmp"] == full["manifest"]["subdir/root_only.tmp"]

    # Mutating ignored files inside subdir must not cause false StaleVerificationEvidence
    before_digest = digest(sub)
    (root / "subdir" / "debug.log").write_text("noise 2 mutated\n", encoding="utf-8")
    (root / "subdir" / "generated" / "out.bin").write_bytes(b"\xff\xfe\xfd\xfc")
    assert digest(recapture(sub)) == before_digest

    # Ignored directory path captures no files (sentinel None)
    ignored_dir = capture_content(root, paths=["ignored_tree"])
    assert ignored_dir["manifest"] == {"ignored_tree": None}
    ignored_nested = capture_content(root, paths=["ignored_tree/nested"])
    assert ignored_nested["manifest"] == {"ignored_tree/nested": None}

    # Single-file branch respects root .triignore by root-relative POSIX path
    kept_file = capture_content(root, paths=["subdir/keep.py"])
    assert set(kept_file["manifest"]) == {"subdir/keep.py"}
    assert kept_file["manifest"]["subdir/keep.py"] == full["manifest"]["subdir/keep.py"]

    anchored_kept = capture_content(root, paths=["subdir/root_only.tmp"])
    assert anchored_kept["manifest"]["subdir/root_only.tmp"] == full["manifest"]["subdir/root_only.tmp"]

    anchored_ignored = capture_content(root, paths=["root_only.tmp"])
    assert anchored_ignored["manifest"] == {"root_only.tmp": None}

    glob_ignored = capture_content(root, paths=["subdir/debug.log"])
    assert glob_ignored["manifest"] == {"subdir/debug.log": None}
    glob_digest = digest(glob_ignored)
    (root / "subdir" / "debug.log").write_text("noise 3 mutated again\n", encoding="utf-8")
    assert digest(recapture(glob_ignored)) == glob_digest

    ancestor_ignored = capture_content(root, paths=["ignored_tree/a.py"])
    assert ancestor_ignored["manifest"] == {"ignored_tree/a.py": None}


# ---------------------------------------------------------------------------
# B4: mcp_shim Windows rollover resilience & windows_daemon daemon-bootstrap.log
# ---------------------------------------------------------------------------


def test_b4_shim_rotating_handler_survives_rollover_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "shim.log"
    handler = mcp_shim._ResilientRotatingFileHandler(
        log_path,
        maxBytes=64,
        backupCount=2,
        encoding="utf-8",
        delay=True,
        close_after_emit=True,
        rollover_backoff_sec=0.05,
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    test_logger = logging.getLogger(f"test.b4.rollover.{time.time_ns()}")
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(handler)

    try:
        # Simulate WinError 32 sharing violation during rotate()
        def fail_rotate(source: str, dest: str) -> None:
            err = PermissionError(13, "The process cannot access the file because it is being used by another process")
            err.winerror = 32  # type: ignore[attr-defined]
            raise err

        monkeypatch.setattr(handler, "rotate", fail_rotate)

        # Write enough bytes to trigger rollover; must NEVER raise and must keep appending
        test_logger.info("A" * 80)
        test_logger.info("B" * 80)
        handler.doRollover()  # Direct doRollover must also not raise
        test_logger.info("SENTINEL_AFTER_LOCKED_ROLLOVER")

        # Handle must be closed after emit when close_after_emit=True
        assert handler.stream is None
        text = log_path.read_text(encoding="utf-8")
        assert "A" * 80 in text
        assert "SENTINEL_AFTER_LOCKED_ROLLOVER" in text

        # Once the external lock clears and backoff elapses, rollover succeeds normally
        monkeypatch.undo()
        time.sleep(0.08)
        test_logger.info("C" * 80)
        assert (tmp_path / "shim.log.1").is_file()
        assert "C" * 80 in log_path.read_text(encoding="utf-8")
    finally:
        test_logger.removeHandler(handler)
        handler.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows file-sharing lock test")
def test_b4_shim_real_windows_locked_handle_never_raises_winerror_32(tmp_path: Path) -> None:
    log_path = tmp_path / "shim.log"
    log_path.write_text("X" * 128 + "\n", encoding="utf-8")

    handler = mcp_shim._ResilientRotatingFileHandler(
        log_path,
        maxBytes=64,
        backupCount=2,
        encoding="utf-8",
        delay=True,
        close_after_emit=True,
        rollover_backoff_sec=0.05,
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    test_logger = logging.getLogger(f"test.b4.win32.{time.time_ns()}")
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(handler)

    try:
        # Hold an actual Windows open handle to shim.log so os.rename hits real WinError 32
        with log_path.open("r", encoding="utf-8"):
            test_logger.info("RECORD_WHILE_HANDLE_HELD")
            handler.doRollover()
            test_logger.info("SECOND_RECORD_WHILE_HANDLE_HELD")
        assert handler.stream is None
        content = log_path.read_text(encoding="utf-8")
        assert "RECORD_WHILE_HANDLE_HELD" in content
        assert "SECOND_RECORD_WHILE_HANDLE_HELD" in content

        # After external handle closes and backoff expires, rotation succeeds
        time.sleep(0.08)
        test_logger.info("RECORD_AFTER_UNLOCK")
        assert (tmp_path / "shim.log.1").is_file()
    finally:
        test_logger.removeHandler(handler)
        handler.close()


def test_b4_configure_shim_logging_uses_resilient_handler_on_shim_log(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path / "shim_cfg")
    shim_logger = logging.getLogger("orchestrator.mcp_shim")
    saved_handlers = list(shim_logger.handlers)
    for h in saved_handlers:
        shim_logger.removeHandler(h)
    try:
        mcp_shim.configure_shim_logging(cfg)
        added = [h for h in shim_logger.handlers if getattr(h, "_tri_orch_shim_handler", False)]
        assert len(added) == 1
        h = added[0]
        assert isinstance(h, mcp_shim._ResilientRotatingFileHandler)
        assert Path(h.baseFilename).resolve() == cfg.shim_log_path.resolve()
        shim_logger.info("b4_smoke_record")
        assert "b4_smoke_record" in cfg.shim_log_path.read_text(encoding="utf-8")
        if os.name == "nt":
            assert h.stream is None
    finally:
        for h in list(shim_logger.handlers):
            shim_logger.removeHandler(h)
            h.close()
        for h in saved_handlers:
            shim_logger.addHandler(h)


@pytest.mark.skipif(os.name != "nt", reason="Windows WMI daemon bootstrap test")
def test_b4_windows_daemon_bootstrap_uses_independent_bootstrap_log(tmp_path: Path) -> None:
    from orchestrator import windows_daemon

    # Bootstrap redirects stdout/stderr to daemon-bootstrap.log, never holding daemon.log open
    assert "daemon-bootstrap.log" in windows_daemon._BOOTSTRAP_CODE

    # 1) Startup failure writes to daemon-bootstrap.log (and mirrors failure to daemon.log for compatibility)
    fail_dir = tmp_path / "fail_data"
    fail_dir.mkdir()
    env = dict(os.environ, TRI_ORCH_DATA_DIR=str(fail_dir), TRI_ORCH_PORT="not-a-port")
    proc = windows_daemon.spawn_daemon([sys.executable, "-m", "orchestrator.daemon"], env)
    assert proc.wait(timeout=10) != 0
    bootstrap_text = (fail_dir / "daemon-bootstrap.log").read_text(encoding="utf-8")
    daemon_text = (fail_dir / "daemon.log").read_text(encoding="utf-8")
    assert "not-a-port" in bootstrap_text
    assert "not-a-port" in daemon_text

    # 2) While running normally under the bootstrap, stdout/stderr point to daemon-bootstrap.log
    #    and daemon.log is NOT held open, so RotatingFileHandler-style rename succeeds on Windows.
    run_dir = tmp_path / "run_data"
    run_dir.mkdir()
    fake_pkg = tmp_path / "fake_pkg" / "orchestrator"
    fake_pkg.mkdir(parents=True)
    (fake_pkg / "__init__.py").write_text("", encoding="utf-8")
    (fake_pkg / "daemon.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "d = Path(os.environ['TRI_ORCH_DATA_DIR'])\n"
        "print('bootstrap-stdout-check', flush=True)\n"
        "assert Path(sys.stdout.name).name == 'daemon-bootstrap.log', sys.stdout.name\n"
        "assert Path(sys.stderr.name).name == 'daemon-bootstrap.log', sys.stderr.name\n"
        "dl = d / 'daemon.log'\n"
        "dl.write_text('log-before-rotate\\n', encoding='utf-8')\n"
        "os.rename(dl, d / 'daemon.log.1')\n"
        "(d / 'rotated.ok').write_text('ok', encoding='utf-8')\n",
        encoding="utf-8",
    )
    probe_env = dict(os.environ, TRI_ORCH_DATA_DIR=str(run_dir), PYTHONPATH=str(tmp_path / "fake_pkg"))
    res = subprocess.run(
        [sys.executable, "-c", f"exec({windows_daemon._BOOTSTRAP_CODE!r})"],
        env=probe_env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == 0, res.stderr
    assert (run_dir / "rotated.ok").read_text(encoding="utf-8") == "ok"
    assert (run_dir / "daemon.log.1").is_file()
    assert "bootstrap-stdout-check" in (run_dir / "daemon-bootstrap.log").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# B7: verify_runner heartbeat bypasses system HTTP proxy
# ---------------------------------------------------------------------------


def test_b7_verify_runner_heartbeat_bypasses_system_http_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[dict] = []
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(body)
            done.set()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        # Configure dead system proxies and strip NO_PROXY so plain urlopen would fail
        for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(key, "http://127.0.0.1:1")
        for key in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(key, raising=False)

        # Ensure urllib.request.urlopen itself is NOT called and ProxyHandler({}) IS constructed
        proxy_handler_args: list[object] = []
        orig_proxy_handler = urllib.request.ProxyHandler

        class SpyProxyHandler(orig_proxy_handler):
            def __init__(self, proxies=None):
                proxy_handler_args.append(proxies)
                super().__init__(proxies)

        def fail_urlopen(*args, **kwargs):
            raise AssertionError("verify_runner must use build_opener(ProxyHandler({})), not urlopen()")

        monkeypatch.setattr(urllib.request, "ProxyHandler", SpyProxyHandler)
        monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)

        keepalive = verify_runner._HeartbeatKeepalive(
            f"http://127.0.0.1:{port}/api/runs/r/workers/v/heartbeat",
            60.0,
            lambda: ["unit_tests"],
        )
        keepalive._send_once()
        assert done.wait(timeout=3.0)
        assert proxy_handler_args == [{}]
        assert len(received) == 1
        assert received[0]["active_commands"] == ["unit_tests"]
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# B9: codex_bridge._read_session_subagents tolerates threads table without thread_source
# ---------------------------------------------------------------------------


def test_b9_read_session_subagents_without_thread_source_column(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) Direct test on legacy threads table lacking thread_source column
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(
            """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                agent_path TEXT,
                agent_role TEXT,
                agent_nickname TEXT,
                model TEXT,
                created_at REAL,
                updated_at REAL
            );
            CREATE TABLE thread_spawn_edges (
                parent_thread_id TEXT NOT NULL,
                child_thread_id TEXT NOT NULL,
                status TEXT
            );
            INSERT INTO threads VALUES ('root', '/root', 'coordinator', 'coord', 'gpt-5', 100.0, 100.0);
            INSERT INTO threads VALUES ('child1', '/root/worker_a', 'coder', 'alpha', 'gpt-5', 101.0, 105.0);
            INSERT INTO threads VALUES ('child2', '/root/worker_a/helper', 'verifier', 'beta', 'gpt-5', 102.0, 106.0);
            INSERT INTO thread_spawn_edges VALUES ('root', 'child1', 'running');
            INSERT INTO thread_spawn_edges VALUES ('child1', 'child2', 'completed');
            """
        )
        subagents = codex_bridge._read_session_subagents(conn, ["root"])
        assert [item["thread_id"] for item in subagents["root"]] == ["child1", "child2"]
        assert subagents["root"][0]["depth"] == 1
        assert subagents["root"][0]["agent_path"] == "/root/worker_a"
        assert subagents["root"][1]["depth"] == 2
        assert subagents["root"][1]["parent_thread_id"] == "child1"
    finally:
        conn.close()

    # 2) Modern schema WITH thread_source still filters out guardian_review
    conn_modern = sqlite3.connect(":memory:")
    try:
        conn_modern.executescript(
            """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                thread_source TEXT,
                agent_path TEXT,
                created_at REAL
            );
            CREATE TABLE thread_spawn_edges (
                parent_thread_id TEXT NOT NULL,
                child_thread_id TEXT NOT NULL,
                status TEXT
            );
            INSERT INTO threads VALUES ('root', 'user', '/root', 100.0);
            INSERT INTO threads VALUES ('worker1', 'subagent', '/root/w1', 101.0);
            INSERT INTO threads VALUES ('guard1', 'guardian_review', '/root/g1', 102.0);
            INSERT INTO thread_spawn_edges VALUES ('root', 'worker1', 'running');
            INSERT INTO thread_spawn_edges VALUES ('root', 'guard1', 'running');
            """
        )
        modern_subagents = codex_bridge._read_session_subagents(conn_modern, ["root"])
        assert [item["thread_id"] for item in modern_subagents["root"]] == ["worker1"]
    finally:
        conn_modern.close()

    # 3) End-to-end get_session_subagents against on-disk legacy CODEX_HOME/state_5.sqlite
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    db_path = codex_home / "state_5.sqlite"
    disk_conn = sqlite3.connect(db_path)
    try:
        disk_conn.executescript(
            """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                agent_path TEXT,
                created_at REAL
            );
            CREATE TABLE thread_spawn_edges (
                parent_thread_id TEXT NOT NULL,
                child_thread_id TEXT NOT NULL
            );
            INSERT INTO threads VALUES ('sess_old', '/root', 10.0);
            INSERT INTO threads VALUES ('sub_old', '/root/sub', 11.0);
            INSERT INTO thread_spawn_edges VALUES ('sess_old', 'sub_old');
            """
        )
        disk_conn.commit()
    finally:
        disk_conn.close()

    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    codex_bridge.invalidate_catalog_cache()
    try:
        tree = codex_bridge.get_session_subagents("sess_old")
        assert len(tree) == 1
        assert tree[0]["thread_id"] == "sub_old"
        assert tree[0]["agent_path"] == "/root/sub"
    finally:
        codex_bridge.invalidate_catalog_cache()
