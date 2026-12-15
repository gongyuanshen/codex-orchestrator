"""Run from the repo root with uv run --locked python -B scripts/benchmark_snapshot.py OUTPUT.json.

Fresh non-Git projects, actual collector subprocesses; the host actions are test fixtures, not models.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

import pytest

sys.path.insert(0, str(Path.cwd() / "tests"))
import test_v105_run_final_gate as gate
from test_hook_latency import _populate
from orchestrator import workspace_mgr as wm


def reader_usage() -> list[tuple[str, float, int]]:
    """This fixture creates multiprocessing children only for snapshot reads."""
    if sys.platform != "win32":
        return []
    from multiprocessing import active_children
    import win32process

    usage = []
    for worker in active_children():
        times = win32process.GetProcessTimes(worker.sentinel)
        cpu = (times["UserTime"] + times["KernelTime"]) / 10_000_000
        peak = win32process.GetProcessMemoryInfo(worker.sentinel)["PeakWorkingSetSize"]
        usage.append((worker.name, cpu, peak))
    return usage


def measure(tmp: Path, files: int, legacy_reads: bool, mixed: bool) -> dict:
    os.environ["CODEX_HOME"] = str(tmp / "codex-home")
    project, peer = tmp / "project", tmp / "peer"
    project.mkdir()
    peer.mkdir()
    for name, content in (("app.py", "VALUE = 1\n"), ("lib.py", "LIB = 1\n"), ("other.txt", "unowned\n")):
        (project / name).write_text(content, encoding="utf-8")
    _populate(project, files)
    if mixed:
        deep = project.joinpath("bulk", *("deep" for _ in range(12)))
        deep.mkdir(parents=True)
        for i, size in enumerate((0, 4097, 1024 * 1024, 16 * 1024 * 1024)):
            (deep / f"data-{i}.bin").write_bytes(bytes(size))
    # The two approved edits only replace a single digit. Logical bytes, not physical disk IO.
    sizes = [entry.stat().st_size for entry in project.rglob("*") if entry.is_file()]
    assert len(sizes) == files + 3 + (4 if mixed else 0)
    settings = gate.Settings(data_dir=tmp / "data", port_range=(29350, 29390))
    with gate.Database(settings=settings) as db, ThreadPoolExecutor(3) as pool, pytest.MonkeyPatch.context() as mp:
        board = gate.BoardService(db, settings)
        dispatcher = gate.RpcDispatcher(db, board, gate.WorkspaceManager(db, settings), gate.EventBus())
        other = db.create_run(project_root=peer, mode="boost", title="peer", is_git=False)["id"]
        board.worker_register(other, "live", role="coder", status="working")
        worker = board.worker_register(other, "pause", role="coder", agent_id="/root/peer", status="working")
        finished = threading.Event()
        main = threading.get_ident()
        scan, tx = wm._scan_snapshot_files, db.transaction
        active = "collector"
        phases, reads, scans, locks, samples, collisions = [], [], [], [], [], []
        rechecks = []
        readers = []

        def call(name, **args):
            return dispatcher.dispatch(name, dispatcher.validate_arguments(name, args))

        def timed(kind, fn, **kw):
            phase, start = active, time.perf_counter()
            result = fn(**kw)
            samples.append((kind, phase, round((time.perf_counter() - start) * 1000, 3)))
            return result

        def post(label):
            return timed(label, lambda: call("board_post", run_id=other, sender="peer", summary=label))["seq"]

        def probe():
            sent = []
            while not finished.is_set():
                sent.append(post("post"))
                heartbeat = timed("heartbeat", lambda: call("worker_heartbeat", run_id=other, worker_name="live"))
                assert heartbeat["run_id"] == other
                status = timed("controls", lambda: call("board_status", run_id=other, controls_only=True))
                assert status["run_id"] == other
                finished.wait(0.08)
            return sent

        @contextmanager
        def transaction():
            outer = not getattr(db._local, "tx_depth", 0)
            start = time.perf_counter()
            with tx() as conn:
                opened = time.perf_counter()
                if outer and threading.get_ident() == main and active == "workflow_closeout_run" and not collisions:
                    # Collide even if there are no longer any scans inside BEGIN IMMEDIATE.
                    collisions.extend((pool.submit(post, "collision"),
                                       pool.submit(timed, "pause", db.request_worker_control,
                                                   worker_id=worker["id"], status="stopped")))
                yield conn
            if outer:
                locks.append((active if threading.get_ident() == main else "peer",
                              round((opened - start) * 1000, 3), round((time.perf_counter() - opened) * 1000, 3)))

        def traced(root, **kw):
            start = time.perf_counter()
            result = scan(root, **kw)
            scans.append((active, "root" if root == project else "workspace", len(result),
                          bool(getattr(db._local, "tx_depth", 0)), round(time.perf_counter() - start, 4)))
            return result

        mp.setattr(db, "transaction", transaction)
        mp.setattr(wm, "_scan_snapshot_files", traced)
        if hasattr(wm, "_SnapshotWindow"):  # v1.0.7 did not have a separate byte recheck.
            verify = wm._SnapshotWindow.first_changed_file

            def checked(window, manifest):
                start = time.perf_counter()
                result = verify(window, manifest)
                rechecks.append((active, len(manifest), bool(getattr(db._local, "tx_depth", 0)),
                                 round(time.perf_counter() - start, 4)))
                if rechecks[-1][2]:
                    readers.append(reader_usage())
                return result

            mp.setattr(wm._SnapshotWindow, "first_changed_file", checked)

        def rpc(name, /, **kw):
            nonlocal active
            if name == "workspace_merge" and not reads:
                checks = ["workspace_status", "workspace_diff", "workspace_merge_preview"] if legacy_reads else ["workspace_diff"]
                for check in checks:
                    active = check
                    start = time.perf_counter()
                    review = call(check, workspace_id=kw["workspace_id"], **({} if legacy_reads else {"include_review": True}))
                    reads.append((check, time.perf_counter() - start))
                    if not legacy_reads:
                        assert review["status"]["changed_files"] == review["files"] == ["app.py"]
                        assert review["merge_preview"]["files_changed"] == ["app.py"]
                        assert not review["merge_preview"]["has_conflicts"]
            active = name + (":" + kw["phase"] if "phase" in kw else "")
            start = time.perf_counter()
            result = call(name, **kw)
            phases.append((active, time.perf_counter() - start))
            active = "collector"
            return result

        peer_job = pool.submit(probe)
        cpu, start = time.process_time(), time.perf_counter()
        try:
            rid, steps, merges = gate._two_step_run((project, db, rpc), tmp, "benchmark")
            assert all(m["mode"] == "snapshot" and m["integration_gate"] == "run_final" for m in merges)
            final = gate._request_final(rpc, rid)
            gate._turn(rpc, tmp, rid, final["step"]["id"], final["message_id"], scope="integrated",
                       commands=gate._final_commands(project, "final"), tag="final")
            result = rpc("workflow_closeout_run", run_id=rid)
            elapsed = time.perf_counter() - start - sum(s for _, s in reads)
        finally:
            finished.set()
        cpu = time.process_time() - cpu
        sent = peer_job.result()
        collision, pause = [f.result() for f in collisions]
        assert [m["seq"] for m in db.query_board_messages(other, limit=None)] == sorted(sent + [collision])
        assert pause in board.board_status(other, controls_only=True)["control_requests"]
        assert db.get_worker_by_name(other, "pause")["status"] == "working" and pause["status"] == "pending"
        assert result["run"]["status"] == "completed" and not result["cleanup_warnings"]
        assert set(result["cleaned_workspaces"]) == {s["workspace_id"] for s in steps}
        for *_, filename, expected in gate.PLAN:
            assert (project / filename).read_text(encoding="utf-8").strip() == expected
        assert scans and all(row[2] == len(sizes) for row in scans)
        assert all(row[1] == len(sizes) for row in rechecks)
        peak = None
        if sys.platform == "win32":
            import win32api
            import win32process
            peak = win32process.GetProcessMemoryInfo(win32api.GetCurrentProcess())["PeakWorkingSetSize"]
        stats = {}
        for kind in sorted({row[0] for row in samples}):
            latencies = sorted(ms for k, _, ms in samples if k == kind)
            stats[kind] = dict(n=len(latencies), p95_ms=latencies[math.ceil(.95 * len(latencies)) - 1],
                               max_ms=latencies[-1])
        return dict(files=files, mixed=mixed, tree_bytes=sum(sizes), workflow_s=elapsed,
                    inspection=reads, closeout_s=phases[-1][1], peer=stats,
                    slowest_writer_ms=max(locks, key=lambda row: row[2]), rpc_scans=sum(s[0] not in
                    {"collector", "workspace_diff", "workspace_status", "workspace_merge_preview"} for s in scans),
                    locked_scans=sum(s[3] for s in scans), byte_rechecks=rechecks,
                    locked_rechecked_files=sum(row[1] for row in rechecks if row[2]),
                    process_cpu_s=cpu, peak_working_set_bytes=peak, reader_samples=readers,
                    phases=phases, scans=scans, transactions_ms=locks, peer_samples_ms=samples)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--files", type=int, default=40000)
    parser.add_argument("--legacy-reads", action="store_true")
    parser.add_argument("--mixed", action="store_true", help="add deep directories and binary files through 16 MiB")
    args = parser.parse_args()
    if args.files < 0 or (Path.cwd().parent / ".git").exists() or args.output.exists():
        parser.error("Use a non-negative file count, a non-Git parent and a fresh output path")
    with tempfile.TemporaryDirectory(prefix="tri-snapshot-", dir=Path.cwd().parent) as d:
        report = measure(Path(d), args.files, args.legacy_reads, args.mixed)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2)
    print({k: v for k, v in report.items()
           if k not in {"phases", "scans", "byte_rechecks", "transactions_ms", "peer_samples_ms", "reader_samples"}})
