"""Fix 4 (review item 10): late session binding must not open a second active run on the same root.

run_create already rejects a second active run for one (session, canonical project, execution root).
session_bind and the late binding inside workflow_prepare_dispatch used to bypass that guard (and
promote the new run to primary), leaving two runs 进行中 in one session.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from orchestrator.board import BoardService
from orchestrator.config import Settings
from orchestrator.daemon import create_app
from orchestrator.db import Database
from orchestrator.rpc_handlers import EventBus, RpcDispatcher, get_mcp_tool_definitions
from orchestrator.workflow import WorkflowConflictError
from orchestrator.workspace_mgr import WORKSPACES_DIRNAME, WorkspaceManager


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused-codex-home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", port_range=(29350, 29390))
    with Database(settings=settings) as db:
        dispatcher = RpcDispatcher(db, BoardService(db, settings), WorkspaceManager(db, settings), EventBus())

        def rpc(tool: str, **kwargs: Any) -> dict[str, Any]:
            return dispatcher.dispatch(tool, kwargs)

        yield project, db, dispatcher, rpc


def _create(rpc, project: Path, title: str, **extra: Any) -> dict[str, Any]:
    return rpc("run_create", mode="boost", title=title, project_root=str(project), **extra)


def _prepare_args(run_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "owner": "coder_1",
        "task_name": "coder_1",
        "verifier": "verifier_1",
        "step_key": "step-1",
        "criteria": ["AC-1"],
        "instruction": "Work on AC-1",
        **extra,
    }


def _save_packet(rpc, run_id: str) -> None:
    rpc(
        "task_packet_save",
        run_id=run_id,
        title="P",
        goal="G",
        file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"],
    )


def _row_count(db: Database, table: str, run_id: str) -> int:
    return db.connect().execute(f"SELECT COUNT(*) FROM {table} WHERE run_id = ?;", (run_id,)).fetchone()[0]


def test_session_bind_rejects_second_active_run_on_same_root(env):
    project, db, _disp, rpc = env
    old = _create(rpc, project, "Old Run", session_id="sess")
    late = _create(rpc, project, "Late Run")
    # Non-blocking warning: run_create without session_id still succeeds but names the other run.
    assert [r["run_id"] for r in late["other_active_runs_same_root"]] == [old["id"]]
    assert late["other_active_runs_same_root"][0]["session_id"] == "sess"

    with pytest.raises(WorkflowConflictError) as exc_info:
        rpc("session_bind", session_id="sess", run_id=late["id"])
    msg = str(exc_info.value)
    assert old["id"] in msg and "Old Run" in msg and late["id"] in msg
    assert f'workflow_closeout_run(run_id="{old["id"]}")' in msg
    assert 'tool_advanced(tool="run_update"' in msg
    # Recommended paths come first; allow_parallel only for genuinely independent work.
    assert msg.index("workflow_closeout_run") < msg.index("allow_parallel")
    assert "genuinely independent parallel work" in msg
    assert "never to bypass an unfinished run" in msg

    # Rolled back: no binding, no session ownership, old run stays the session's primary.
    assert db.get_session_binding("sess", late["id"]) is None
    assert db.get_run(late["id"])["session_id"] is None
    assert db.get_session_binding("sess")["run_id"] == old["id"]
    assert [b["run_id"] for b in db.list_session_bindings("sess")] == [old["id"]]

    # HTTP /api/rpc maps it to 409 like run_create.
    app = create_app(db.settings, db=db, start_watchdog=False, manage_pid_file=False)
    with TestClient(app) as client:
        resp = client.post(
            "/api/rpc", json={"tool": "session_bind", "arguments": {"session_id": "sess", "run_id": late["id"]}}
        )
        assert resp.status_code == 409
        assert old["id"] in resp.json()["detail"]
    assert db.get_session_binding("sess", late["id"]) is None


def test_session_bind_allow_parallel_and_legal_rebinding(env):
    project, db, _disp, rpc = env
    old = _create(rpc, project, "Old Run", session_id="sess")
    late = _create(rpc, project, "Parallel Run")

    with pytest.raises(ValueError, match="on_active_session_run"):
        rpc("session_bind", session_id="sess", run_id=late["id"], on_active_session_run="archive_previous")

    bound = rpc("session_bind", session_id="sess", run_id=late["id"], on_active_session_run="allow_parallel")
    assert bound["bound"] is True and bound["run_id"] == late["id"]
    assert [r["run_id"] for r in bound["other_active_session_runs"]] == [old["id"]]
    assert db.get_run(late["id"])["session_id"] == "sess"
    assert db.get_run(old["id"])["status"] == "active"

    # Rebinding a run the session already owns / is bound to never conflicts (default reject).
    again = rpc("session_bind", session_id="sess", run_id=late["id"])
    assert again["bound"] is True and "other_active_session_runs" not in again
    own = rpc("session_bind", session_id="sess", run_id=old["id"], project_root=str(project))
    assert own["bound"] is True and own["is_primary"] is True
    assert "other_active_session_runs" not in own


def test_rebind_of_session_owned_run_and_bind_after_old_run_is_terminal(env):
    project, db, _disp, rpc = env
    old = _create(rpc, project, "Old Run", session_id="sess")
    assert rpc("session_bind", session_id="sess", run_id=old["id"])["is_primary"] is True

    late = _create(rpc, project, "Next Run")
    rpc("run_update", run_id=old["id"], status="archived", reason="superseded")
    bound = rpc("session_bind", session_id="sess", run_id=late["id"])
    assert bound["bound"] is True and bound["is_primary"] is True
    assert "other_active_session_runs" not in bound
    assert db.get_session_binding("sess")["run_id"] == late["id"]

    # Binding a terminal run next to an active one is harmless: it never becomes primary.
    assert rpc("session_bind", session_id="sess", run_id=old["id"])["is_primary"] is False
    assert db.get_session_binding("sess")["run_id"] == late["id"]


def test_different_roots_projects_and_sessions_are_not_blocked(env, tmp_path):
    project, db, _disp, rpc = env
    slice_dir = project / "slice"
    slice_dir.mkdir()
    other_project = tmp_path / "other-project"
    other_project.mkdir()

    old = _create(rpc, project, "Root Run", session_id="sess")
    slice_run = _create(rpc, project, "Slice Run", execution_root=str(slice_dir))
    assert "other_active_runs_same_root" not in slice_run
    other_run = _create(rpc, other_project, "Other Project Run")
    assert "other_active_runs_same_root" not in other_run
    same_root_other_session = _create(rpc, project, "Other Session Run")

    assert rpc("session_bind", session_id="sess", run_id=slice_run["id"])["bound"] is True
    assert rpc("session_bind", session_id="sess", run_id=other_run["id"])["bound"] is True
    # Same root but a different session that has no active run there.
    assert rpc("session_bind", session_id="sess-2", run_id=same_root_other_session["id"])["bound"] is True
    assert db.get_run(old["id"])["status"] == "active"


def test_run_create_409_guidance_puts_recommended_paths_first(env):
    project, db, _disp, rpc = env
    old = _create(rpc, project, "First", session_id="sess")
    with pytest.raises(WorkflowConflictError) as exc_info:
        _create(rpc, project, "Second", session_id="sess")
    msg = str(exc_info.value)
    assert old["id"] in msg
    for recommended in (
        f'workflow_closeout_run(run_id="{old["id"]}")',
        'tool_advanced(tool="run_update"',
        'on_active_session_run="archive_previous"',
    ):
        assert msg.index(recommended) < msg.index("allow_parallel"), recommended
    assert "genuinely independent parallel work" in msg
    assert "never to bypass an unfinished run" in msg
    assert len(db.list_runs()) == 1

    # With a session the guard applies; without one the warning is only informational.
    with_session = _create(rpc, project, "Parallel", session_id="sess", on_active_session_run="allow_parallel")
    assert "other_active_runs_same_root" not in with_session
    rpc("run_update", run_id=old["id"], status="archived")
    rpc("run_update", run_id=with_session["id"], status="archived")
    assert "other_active_runs_same_root" not in _create(rpc, project, "Alone")


def test_prepare_dispatch_late_binding_is_guarded_and_atomic(env):
    project, db, _disp, rpc = env
    old = _create(rpc, project, "Old Run", session_id="sess")
    late = _create(rpc, project, "Late Run")
    _save_packet(rpc, late["id"])

    with pytest.raises(WorkflowConflictError) as exc_info:
        rpc("workflow_prepare_dispatch", **_prepare_args(late["id"], session_id="sess", create_workspace=True,
                                                         copy_env=False))
    msg = str(exc_info.value)
    assert old["id"] in msg and late["id"] in msg
    assert '"on_active_session_run": "allow_parallel"' in msg
    # Rejected before any side effect: no step, inbox, native action, workspace or binding.
    for table in ("workflow_steps", "inbox_messages", "native_actions", "workspaces", "workers"):
        assert _row_count(db, table, late["id"]) == 0, table
    assert db.get_session_binding("sess", late["id"]) is None
    assert db.get_session_binding("sess")["run_id"] == old["id"]

    # Without session_id the dispatch itself is unaffected.
    prep = rpc("workflow_prepare_dispatch", **_prepare_args(late["id"]))
    assert prep["step"]["step_key"] == "step-1"
    assert db.get_session_binding("sess", late["id"]) is None

    # Dispatching on the session's own run with session_id keeps working (rebinding).
    _save_packet(rpc, old["id"])
    own = rpc("workflow_prepare_dispatch", **_prepare_args(old["id"], session_id="sess"))
    assert own["step"]["run_id"] == old["id"]


def test_prepare_dispatch_in_transaction_guard_rolls_back_everything(env, monkeypatch):
    project, db, dispatcher, rpc = env
    old = _create(rpc, project, "Old Run", session_id="sess")
    late = _create(rpc, project, "Late Run")
    _save_packet(rpc, late["id"])

    # Simulate the conflicting state appearing after the fail-fast precheck: the authoritative
    # check inside the dispatch transaction must still reject and roll back every write.
    real_guard = dispatcher._guard_session_bind_in_tx
    calls: list[int] = []

    def racing_guard(conn, session_id, run_id, on_active_session_run="reject"):
        calls.append(int(getattr(db._local, "tx_depth", 0)))
        if len(calls) == 1:
            return []
        return real_guard(conn, session_id, run_id, on_active_session_run)

    monkeypatch.setattr(dispatcher, "_guard_session_bind_in_tx", racing_guard)
    with pytest.raises(WorkflowConflictError, match=old["id"]):
        rpc("workflow_prepare_dispatch", **_prepare_args(late["id"], session_id="sess", create_workspace=True,
                                                         copy_env=False))
    assert calls[0] == 0 and calls[1] >= 1  # precheck outside, guard inside the dispatch transaction
    for table in ("workflow_steps", "inbox_messages", "native_actions", "workspaces", "workers"):
        assert _row_count(db, table, late["id"]) == 0, table
    assert db.get_session_binding("sess", late["id"]) is None
    ws_parent = project / WORKSPACES_DIRNAME
    assert not ws_parent.exists() or not any(ws_parent.iterdir())


def test_prepare_dispatch_after_explicit_parallel_bind(env):
    project, db, _disp, rpc = env
    old = _create(rpc, project, "Old Run", session_id="sess")
    late = _create(rpc, project, "Independent Run")
    _save_packet(rpc, late["id"])
    rpc("session_bind", session_id="sess", run_id=late["id"], on_active_session_run="allow_parallel")
    prep = rpc("workflow_prepare_dispatch", **_prepare_args(late["id"], session_id="sess"))
    assert prep["step"]["run_id"] == late["id"]
    assert db.get_run(old["id"])["status"] == "active"


def test_session_bind_schema_is_advanced_only():
    core_names = {tool["name"] for tool in get_mcp_tool_definitions("core")}
    assert "session_bind" not in core_names
    full = {tool["name"]: tool for tool in get_mcp_tool_definitions("full")}
    prop = full["session_bind"]["inputSchema"]["properties"]["on_active_session_run"]
    assert prop["enum"] == ["reject", "allow_parallel"] and prop["default"] == "reject"
