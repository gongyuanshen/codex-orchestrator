"""Pre-release end-to-end scenarios S1-S5 against a real, isolated daemon.

Starts its own daemon from this checkout (plugin/src) on a free local port with a throwaway data
directory and an empty CODEX_HOME, drives it over HTTP exactly as Codex does (RPC, web console
endpoints and the real hook adapter), asserts every outcome and removes everything afterwards.
It never touches the live daemon (18790), its state.db or ~/.codex.

  python scripts/e2e_scenarios.py              # all scenarios
  python scripts/e2e_scenarios.py S1 S4        # a subset
  python scripts/e2e_scenarios.py --keep       # keep the temp directory for inspection

Scenarios (each one reproduces a field incident that a release must not bring back):
  S1  run_final: two workspace steps merged one after the other close on one final review
      (merging the second step must not make the first step's acceptance stale)
  S1L per_step (runs created before 1.0.5): the same flow shows the stale step in the merge result,
      the 409 and the Stop hook (also while it is still in integrated_review), and recovers
  S2  a step stuck in implementing: Stop names it once, closeout names the holder, a second run on
      the same root is refused, archive_previous supersedes it, the console marks the member stopped
  S3  closeout with a still-working helper: run completes, helper stays working and is reported
  S4  late session_bind of a second same-root run: refused, then allowed by both spellings
  S5  closing a run twice from the console: the second close is refused and nothing changes
Exit code 0 when every selected scenario passes.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "plugin" / "src"
LIVE_PORT = 18790
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Harness:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.data = base / "data"
        self.projects = base / "projects"
        self.receipts = base / "receipts"
        self.codex_home = base / "codex-home"
        for path in (self.data, self.projects, self.receipts, self.codex_home):
            path.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        assert self.port != LIVE_PORT
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None
        self.log = base / "daemon.log"

    # ------------------------------------------------------------------ process
    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("TRI_ORCH")}
        env.update({
            "TRI_ORCH_DATA_DIR": str(self.data), "TRI_ORCH_PORT": str(self.port), "TRI_ORCH_HOST": "127.0.0.1",
            "TRI_ORCH_WATCHDOG_INTERVAL_SEC": "2", "CODEX_HOME": str(self.codex_home),
            "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
            "NO_PROXY": "127.0.0.1,localhost",
        })
        return env

    def start(self) -> None:
        env = self.env()
        python = sys.executable
        if os.name == "nt" and Path(python) != Path(sys._base_executable):
            # Bypass the venv redirector so Popen owns the daemon PID, as multiprocessing does.
            env["__PYVENV_LAUNCHER__"] = python
            python = sys._base_executable
        with self.log.open("w", encoding="utf-8") as stream:
            self.proc = subprocess.Popen(
                [python, "-m", "orchestrator.daemon", "--port", str(self.port), "--data-dir", str(self.data)],
                env=env, stdout=stream, stderr=subprocess.STDOUT, cwd=str(self.base))
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"daemon exited early ({self.proc.returncode}); see {self.log}")
            try:
                code, body = self.get("/api/health")
                if code == 200:
                    if (isinstance(body, dict) and body.get("ok") is True
                            and body.get("pid") == self.proc.pid and body.get("data_dir") == str(self.data)):
                        return
                    raise RuntimeError(f"Health response from {self.url} is not from the isolated daemon; see {self.log}")
            except OSError:
                pass
            time.sleep(0.3)
        raise RuntimeError(f"daemon did not become healthy; see {self.log}")

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=15)

    # ------------------------------------------------------------------ HTTP
    def request(self, method: str, path: str, body: Any = None, timeout: float = 120) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw or b"null")
            except ValueError:
                return exc.code, raw.decode("utf-8", "replace")

    def get(self, path: str) -> tuple[int, Any]:
        return self.request("GET", path)

    def post(self, path: str, body: Any) -> tuple[int, Any]:
        return self.request("POST", path, body)

    def rpc(self, tool: str, **args: Any) -> Any:
        code, body = self.post("/api/rpc", {"tool": tool, "arguments": args})
        if code != 200:
            raise AssertionError(f"{tool} -> HTTP {code}: {json.dumps(body, ensure_ascii=False)[:1500]}")
        return body["result"]

    def rpc_error(self, tool: str, expect: int, **args: Any) -> str:
        code, body = self.post("/api/rpc", {"tool": tool, "arguments": args})
        assert code == expect, f"{tool} expected HTTP {expect}, got {code}: {json.dumps(body, ensure_ascii=False)[:800]}"
        if isinstance(body, dict):
            return str(body.get("detail") or body.get("error") or "")
        return str(body)

    def hook(self, event: str, session_id: str, cwd: Path, **extra: Any) -> dict[str, Any]:
        """The real hook adapter Codex runs (python -m orchestrator.hook_runner)."""
        payload = {"hook_event_name": event, "session_id": session_id, "cwd": str(cwd), **extra}
        proc = subprocess.run([sys.executable, "-m", "orchestrator.hook_runner"], input=json.dumps(payload),
                              capture_output=True, text=True, encoding="utf-8", env=self.env(), timeout=30)
        if proc.returncode != 0:
            raise RuntimeError(f"{event} hook exited with {proc.returncode}: {proc.stderr}")
        out = proc.stdout.strip()
        return {"raw": out, "json": json.loads(out) if out else None, "stderr": proc.stderr}

    def wait_stale_check(self, session_id: str, cwd: Path, timeout: float = 20.0) -> dict[str, Any]:
        """Poll the Stop check (without marking a block) until the background freshness scan has an answer."""
        deadline = time.monotonic() + timeout
        while True:
            res = self.rpc("session_hook_check", session_id=session_id, event_name="Stop", cwd=str(cwd),
                           mark_stop_blocked=False)
            if res.get("stale_check_complete") or time.monotonic() > deadline:
                return res
            time.sleep(0.5)

    def rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        conn = sqlite3.connect("file:" + (self.data / "state.db").as_posix() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    # ------------------------------------------------------------------ workflow helpers
    def project(self, name: str, files: list[str]) -> Path:
        path = self.projects / name
        path.mkdir(parents=True)
        _git(path, "init", "-q")
        for name_ in files:
            (path / name_).write_text("VALUE = 1\n", encoding="utf-8")
        _git(path, "add", "-A")
        _git(path, "commit", "-qm", "init")
        return path

    def record_native(self, run_id: str, action: dict[str, Any]) -> None:
        raw = {"task_name": action["target_agent_path"]} if action["action_type"] == "spawn_agent" else {"status": "queued"}
        self.rpc("native_action_record_call", run_id=run_id, action_id=action["action_id"],
                 claim_token=action["claim_token"], expected_revision=action["expected_revision"],
                 outcome="confirmed", raw_response=raw)

    def verify(self, run_id: str, step_id: str, *, scope: str, checks: list[tuple[str, Path, str, str]],
               verifier: str = "verifier_1", final: bool = False) -> dict[str, Any]:
        """checks: (criterion, cwd, file, needle).  final=True requests the run's final integration review."""
        from orchestrator.verify_runner import collect
        if final:
            req = self.rpc("workflow_prepare_dispatch", run_id=run_id, dispatch_action="request_final_verify",
                           verifier=verifier, verifier_task_name=verifier, instruction="Final integration review")
            step_id = req["step"]["id"]
        else:
            req = self.rpc("workflow_prepare_dispatch", run_id=run_id, step_id=step_id,
                           dispatch_action="request_verify", task_name=verifier, instruction=f"Verify {scope}")
        self.record_native(run_id, req)
        commands = [{"id": f"check-{criterion}", "cwd": str(cwd), "timeout_sec": 30, "criteria": [criterion],
                     "argv": [sys.executable, "-c",
                              f"from pathlib import Path; assert {needle!r} in Path({file!r}).read_text()"]}
                    for criterion, cwd, file, needle in checks]
        turn = self.rpc("workflow_verifier_turn", run_id=run_id, step_id=step_id, message_id=req["message_id"],
                        phase="prepare", scope=scope, verification_commands=commands,
                        env_profile="windows_minimal_py" if os.name == "nt" else "posix_minimal_py")
        out_dir = self.receipts / turn["artifact"]["id"]
        receipt = collect(Path(turn["artifact"]["manifest_path"]), out_dir)
        assert receipt["status"] == "finished", receipt
        return self.rpc("workflow_verifier_turn", run_id=run_id, step_id=step_id, phase="record",
                        artifact_id=turn["artifact"]["id"], verdict="PASS",
                        receipt_files=[str(out_dir / "receipt.json")])

    def dispatch_accept(self, run_id: str, key: str, criterion: str, owner: str,
                        verifier: str = "verifier_1") -> dict[str, Any]:
        prep = self.rpc("workflow_prepare_dispatch", run_id=run_id, create_workspace=True, copy_env=False,
                        owner=owner, task_name=owner, verifier=verifier, verifier_task_name=verifier,
                        step_key=key, criteria=[criterion], instruction=f"Implement {criterion}")
        self.record_native(run_id, prep)
        self.rpc("workflow_author_turn", run_id=run_id, step_id=prep["step"]["id"], message_id=prep["message_id"],
                 phase="accept")
        return prep

    def deliver_and_merge(self, run_id: str, key: str, criterion: str, owner: str, file: str) -> tuple[str, dict]:
        prep = self.dispatch_accept(run_id, key, criterion, owner)
        sid, ws = prep["step"]["id"], prep["workspace"]
        (Path(ws["path"]) / file).write_text("VALUE = 2\n", encoding="utf-8")
        _git(Path(ws["path"]), "add", "-A")
        _git(Path(ws["path"]), "commit", "-qm", key)
        self.rpc("workflow_author_turn", run_id=run_id, step_id=sid, message_id=prep["message_id"], phase="submit",
                 summary=f"Updated {file}")
        result = self.verify(run_id, sid, scope="candidate", checks=[(criterion, Path(ws["path"]), file, "VALUE = 2")])
        assert result["step"]["state"] == "ready_to_merge", result["step"]["state"]
        return sid, self.rpc("workspace_merge", workspace_id=ws["id"])

    def complete(self, step_id: str) -> dict[str, Any]:
        (row,) = self.rows("SELECT revision FROM workflow_steps WHERE id=?", (step_id,))
        return self.rpc("workflow_step_advance", step_id=step_id, action="complete", expected_revision=row["revision"])

    def session_active_count(self, session_id: str) -> int | None:
        code, sess = self.get("/api/sessions?status=all&mode=all")
        assert code == 200, sess
        for entry in sess.get("sessions", []):
            if entry.get("session_id") == session_id:
                return entry["active_count"]
        return None


def _git(path: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(path), "-c", "user.email=e2e@local", "-c", "user.name=e2e", *args],
                          check=True, capture_output=True, text=True).stdout


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _blocks(result: dict[str, Any]) -> bool:
    return bool(result["json"]) and result["json"].get("decision") == "block"


# ---------------------------------------------------------------------------- scenarios


def s1_run_final(h: Harness) -> None:
    sid = "e2e-S1"
    proj = h.project("s1", ["app.py", "a.py"])
    run = h.rpc("run_create", mode="boost", title="S1", project_root=str(proj), session_id=sid)
    rid = run["id"]
    assert run["metadata"]["integration_gate"] == "run_final", run["metadata"]
    h.rpc("task_packet_save", run_id=rid, title="P", goal="G",
          file_ownership={"coder_1": ["app.py"], "coder_2": ["a.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    s1, m1 = h.deliver_and_merge(rid, "s1", "AC-1", "coder_1", "app.py")
    assert h.complete(s1)["state"] == "done"
    s2, m2 = h.deliver_and_merge(rid, "s2", "AC-2", "coder_2", "a.py")
    assert "stale_evidence_warning" not in m2 and "request_final_verify" in m2["next"], m2
    assert h.complete(s2)["state"] == "done"
    detail = h.rpc_error("workflow_closeout_run", 409, run_id=rid)
    assert detail.startswith("Final integration verification required"), detail
    stop = h.hook("Stop", sid, proj, turn_id="s1-t1")
    assert _blocks(stop) and "request_final_verify" in stop["json"]["reason"], stop
    assert not _blocks(h.hook("Stop", sid, proj, turn_id="s1-t2")), "Stop must block once per state"
    final = h.verify(rid, "", scope="integrated", final=True,
                     checks=[("AC-1", proj, "app.py", "VALUE = 2"), ("AC-2", proj, "a.py", "VALUE = 2")])
    assert final["step"]["step_key"] == "final-integration"
    closed = h.rpc("workflow_closeout_run", run_id=rid, summary="done")
    assert closed["run"]["status"] == "completed", closed["run"]
    assert {r["state"] for r in h.rows("SELECT state FROM workflow_steps WHERE run_id=?", (rid,))} == {"done"}
    assert h.session_active_count(sid) == 0
    assert not _blocks(h.hook("Stop", sid, proj, turn_id="s1-final"))


def s1_per_step(h: Harness) -> None:
    sid = "e2e-S1L"
    proj = h.project("s1l", ["app.py", "a.py"])
    rid = h.rpc("run_create", mode="boost", title="S1L", project_root=str(proj), session_id=sid,
                metadata={"integration_gate": "per_step"})["id"]
    h.rpc("task_packet_save", run_id=rid, title="P", goal="G",
          file_ownership={"coder_1": ["app.py"], "coder_2": ["a.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    s1, _ = h.deliver_and_merge(rid, "s1", "AC-1", "coder_1", "app.py")
    h.verify(rid, s1, scope="integrated", checks=[("AC-1", proj, "app.py", "VALUE = 2")])
    s2, m2 = h.deliver_and_merge(rid, "s2", "AC-2", "coder_2", "a.py")
    assert [e["step_key"] for e in m2["stale_evidence_warning"]["steps"]] == ["s1"], m2
    h.verify(rid, s2, scope="integrated", checks=[("AC-2", proj, "a.py", "VALUE = 2")])
    # s1 still in integrated_review: once the daemon's background freshness check has finished, the hook
    # must name it instead of "PASS, awaiting complete" (before that it says the check is still running).
    h.wait_stale_check(sid, proj)
    stop = h.hook("Stop", sid, proj, turn_id="s1l-t1")
    assert _blocks(stop) and "reverify -> s1" in stop["json"]["reason"] and "仍在集成验收" in stop["json"]["reason"], stop
    detail = h.rpc_error("workflow_closeout_run", 409, run_id=rid)
    assert detail.startswith("Approved artifact or evidence is stale") and s1 in detail and s2 not in detail, detail
    h.verify(rid, s1, scope="integrated", checks=[("AC-1", proj, "app.py", "VALUE = 2")])
    assert h.rpc("workflow_closeout_run", run_id=rid)["run"]["status"] == "completed"
    assert not _blocks(h.hook("Stop", sid, proj, turn_id="s1l-final"))


def s2_stuck_step(h: Harness) -> None:
    sid = "e2e-S2"
    proj = h.project("s2", ["app.py", "shop.py"])
    rid = h.rpc("run_create", mode="swarm", title="S2", project_root=str(proj), session_id=sid)["id"]
    h.rpc("task_packet_save", run_id=rid, title="P", goal="G",
          file_ownership={"coder_a": ["app.py"], "re-shop": ["shop.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    s1, _ = h.deliver_and_merge(rid, "s1", "AC-1", "coder_a", "app.py")
    h.complete(s1)
    prep = h.dispatch_accept(rid, "re_shop", "AC-2", "re-shop")
    h.rpc("worker_register", run_id=rid, name="re-shop", role="swarm_worker", status="working",
          agent_id=prep["native_call_hint"]["target_agent_path"], stall_threshold_sec=1)
    time.sleep(4)  # heartbeat expires; the watchdog runs every 2 s
    detail = h.rpc_error("workflow_closeout_run", 409, run_id=rid)
    assert "re_shop" in detail and "@re-shop" in detail, detail
    stop = h.hook("Stop", sid, proj, turn_id="s2-t1")
    assert _blocks(stop) and "有步骤卡住" in stop["json"]["reason"] and "re_shop" in stop["json"]["reason"], stop
    assert not _blocks(h.hook("Stop", sid, proj, turn_id="s2-t2")), "stuck block must fire once per episode"
    detail = h.rpc_error("run_create", 409, mode="swarm", title="S2 again", project_root=str(proj), session_id=sid)
    assert "Active run already exists" in detail, detail
    new = h.rpc("run_create", mode="swarm", title="S2 again", project_root=str(proj), session_id=sid,
                on_active_session_run="archive_previous")
    (old,) = new["superseded_runs"]
    assert old["run_id"] == rid and old["status"] == "archived", old
    workers = {w["name"]: w for w in h.get(f"/api/runs/{rid}/snapshot")[1]["workers"]}
    assert workers["re-shop"]["status"] == "working", "working members are never auto-stopped"
    code, body = h.post(f"/api/workers/{workers['re-shop']['id']}/status", {"status": "stopped"})
    assert code in (400, 409), (code, body)
    code, body = h.post(f"/api/workers/{workers['re-shop']['id']}/status",
                        {"status": "stopped", "confirm": True, "expected_updated_at": workers["re-shop"]["updated_at"],
                         "reason": "host confirmed"})
    assert code == 200 and body["worker"]["status"] == "stopped", (code, body)
    assert h.session_active_count(sid) == 1


def s3_working_helper(h: Harness) -> None:
    sid = "e2e-S3"
    proj = h.project("s3", ["app.py"])
    rid = h.rpc("run_create", mode="boost", title="S3", project_root=str(proj), session_id=sid)["id"]
    h.rpc("task_packet_save", run_id=rid, title="P", goal="G", file_ownership={"coder_1": ["app.py"]},
          acceptance_criteria=["AC-1"])
    s1, _ = h.deliver_and_merge(rid, "s1", "AC-1", "coder_1", "app.py")
    h.complete(s1)
    h.verify(rid, "", scope="integrated", final=True, checks=[("AC-1", proj, "app.py", "VALUE = 2")])
    h.rpc("worker_register", run_id=rid, name="inspector", role="investigator", status="working",
          agent_id="/root/inspector", current_task="live helper")
    closed = h.rpc("workflow_closeout_run", run_id=rid, summary="done")
    assert closed["run"]["status"] == "completed"
    assert [w["name"] for w in closed["residuals"]["working_workers"]] == ["inspector"], closed["residuals"]
    (row,) = h.rows("SELECT status FROM workers WHERE run_id=? AND name='inspector'", (rid,))
    assert row["status"] == "working"
    assert not _blocks(h.hook("Stop", sid, proj, turn_id="s3-t1"))


def s4_late_bind(h: Harness) -> None:
    proj = h.project("s4", ["app.py"])
    a = h.rpc("run_create", mode="swarm", title="S4 A", project_root=str(proj), session_id="e2e-S4")["id"]
    b = h.rpc("run_create", mode="swarm", title="S4 B", project_root=str(proj))
    assert [r["run_id"] for r in b["other_active_runs_same_root"]] == [a], b
    detail = h.rpc_error("session_bind", 409, session_id="e2e-S4", run_id=b["id"], project_root=str(proj))
    assert "Active run already exists" in detail, detail
    bound = h.rpc("session_bind", session_id="e2e-S4", run_id=b["id"], project_root=str(proj), allow_parallel=True)
    assert bound["bound"] and [r["run_id"] for r in bound["other_active_session_runs"]] == [a], bound
    c = h.rpc("run_create", mode="swarm", title="S4 C", project_root=str(proj))["id"]
    bound = h.rpc("session_bind", session_id="e2e-S4", run_id=c, project_root=str(proj),
                  on_active_session_run="allow_parallel")
    assert bound["bound"], bound
    proj_c = h.project("s4c", ["app.py"])
    h.rpc("run_create", mode="swarm", title="S4c A", project_root=str(proj_c), session_id="e2e-S4c")
    b2 = h.rpc("run_create", mode="swarm", title="S4c B", project_root=str(proj_c))["id"]
    h.rpc("task_packet_save", run_id=b2, title="P", goal="G", file_ownership={"coder_1": ["app.py"]},
          acceptance_criteria=["AC-1"])
    detail = h.rpc_error("workflow_prepare_dispatch", 409, run_id=b2, session_id="e2e-S4c", owner="coder_1",
                         task_name="coder_1", verifier="verifier_1", verifier_task_name="verifier_1", step_key="s1",
                         criteria=["AC-1"], instruction="x")
    assert "Active run already exists" in detail, detail


def s5_close_twice(h: Harness) -> None:
    proj = h.project("s5", ["app.py"])
    rid = h.rpc("run_create", mode="boost", title="S5", project_root=str(proj), session_id="e2e-S5")["id"]
    code, body = h.post(f"/api/runs/{rid}/status", {"status": "archived", "confirm": True, "reason": "reason A"})
    assert code == 200 and body["run"]["status"] == "archived", (code, body)
    (before,) = h.rows("SELECT status, metadata_json, updated_at FROM runs WHERE id=?", (rid,))
    for status in ("failed", "archived"):
        code, body = h.post(f"/api/runs/{rid}/status", {"status": status, "confirm": True, "reason": "again"})
        assert code == 409, (code, body)
    (after,) = h.rows("SELECT status, metadata_json, updated_at FROM runs WHERE id=?", (rid,))
    assert before == after, (before, after)


SCENARIOS: dict[str, Callable[[Harness], None]] = {
    "S1": s1_run_final, "S1L": s1_per_step, "S2": s2_stuck_step, "S3": s3_working_helper,
    "S4": s4_late_bind, "S5": s5_close_twice,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("scenarios", nargs="*", help=f"subset of {', '.join(SCENARIOS)} (default: all)")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    args = parser.parse_args(argv)
    selected = [s.upper() for s in args.scenarios] or list(SCENARIOS)
    unknown = [s for s in selected if s not in SCENARIOS]
    if unknown:
        parser.error(f"unknown scenario(s): {unknown}")
    sys.path.insert(0, str(SRC))
    from orchestrator.workspace_mgr import _rmtree_safe

    base = Path(tempfile.mkdtemp(prefix="tri-orch-e2e-"))
    harness = Harness(base)
    failures: list[str] = []
    daemon_started = False
    try:
        harness.start()
        daemon_started = True
        print(f"daemon {harness.url} data={harness.data}")
        for name in selected:
            started = time.monotonic()
            try:
                SCENARIOS[name](harness)
            except Exception:
                failures.append(name)
                print(f"FAIL {name} ({time.monotonic() - started:.1f}s)")
                traceback.print_exc()
            else:
                print(f"PASS {name} ({time.monotonic() - started:.1f}s)")
    finally:
        harness.stop()
        if args.keep or failures or not daemon_started:
            print(f"kept {base} (daemon log: {harness.log})")
        else:
            _rmtree_safe(base)
    print(f"{len(selected) - len(failures)}/{len(selected)} scenarios passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
