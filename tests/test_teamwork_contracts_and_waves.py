"""Phase 2 ($teamwork) structured contracts, readonly path guards, wave relay, and Schema 11 compatibility suite."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from typing import Any

import pytest
from starlette.testclient import TestClient

from orchestrator.board import BoardService
from orchestrator.config import Settings
from orchestrator.daemon import _map_exception_to_response, create_app
from orchestrator.db import PACKET_CONTRACTS_KEY, SCHEMA_VERSION, Database
from orchestrator.rpc_handlers import EventBus, RpcDispatcher
from orchestrator.verify_runner import collect as collect_verify_receipt
from orchestrator.workflow import (
    StaleVerificationEvidence,
    WorkflowConflictError,
    WorkflowService,
    stale_evidence_message,
)
from orchestrator.workspace_mgr import (
    WORKSPACES_DIRNAME,
    WorkspaceConflictError,
    WorkspaceManager,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
UPGRADE_SCRIPT = REPO_ROOT / "scripts" / "upgrade.py"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_teamwork_tree(root: Path, *, git_init: bool = False, extra_bulk_files: int = 0) -> Path:
    (root / "src" / "core").mkdir(parents=True, exist_ok=True)
    (root / "src" / "contracts").mkdir(parents=True, exist_ok=True)
    (root / "src" / "api").mkdir(parents=True, exist_ok=True)
    (root / "src" / "worker").mkdir(parents=True, exist_ok=True)
    (root / "src" / "ui").mkdir(parents=True, exist_ok=True)
    (root / "migrations").mkdir(parents=True, exist_ok=True)

    (root / "src" / "core" / "auth.py").write_text("AUTH_VERSION = 1\n", encoding="utf-8")
    (root / "migrations" / "0001_initial.sql").write_text("CREATE TABLE orders (id INT);\n", encoding="utf-8")
    (root / "migrations" / "notes.txt").write_text("non-sql migration note\n", encoding="utf-8")
    (root / "src" / "contracts" / "order_schema.py").write_text("ORDER_COLUMNS = ('order_id',)\n", encoding="utf-8")
    (root / "src" / "api" / "orders.py").write_text("API_EXPORT_READY = False\n", encoding="utf-8")
    (root / "src" / "worker" / "exporter.py").write_text("WORKER_EXPORT_READY = False\n", encoding="utf-8")
    (root / "src" / "ui" / "download.js").write_text("export const UI_READY = false;\n", encoding="utf-8")

    if extra_bulk_files > 0:
        bulk_dir = root / "src" / "bulk"
        bulk_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(extra_bulk_files):
            (bulk_dir / f"mod_{idx:03d}.py").write_text(f"CONST_{idx} = {idx}\n", encoding="utf-8")

    if git_init:
        _git(root, "init", "-b", "main")
        _git(root, "config", "user.name", "Teamwork QA")
        _git(root, "config", "user.email", "qa-teamwork@example.com")
        _git(root, "add", ".")
        _git(root, "commit", "-m", "initial teamwork fixture")
    return root


@pytest.fixture
def tw_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "isolated-codex-home"))
    project = _init_teamwork_tree(tmp_path / "project", git_init=False)
    settings = Settings(data_dir=tmp_path / "data", port_range=(29410, 29460))
    db = Database(settings=settings)
    board = BoardService(db, settings)
    ws_mgr = WorkspaceManager(db, settings)
    dispatcher = RpcDispatcher(db, board, ws_mgr, EventBus())

    def rpc(tool: str, /, **kwargs: Any) -> dict[str, Any]:
        return dispatcher.dispatch(tool, dispatcher.validate_arguments(tool, kwargs))

    yield project, settings, db, board, ws_mgr, dispatcher, rpc
    db.close()


def _env_profile() -> str:
    return "windows_minimal_py" if os.name == "nt" else "posix_minimal_py"


def _py_ok_cmd(cwd: Path, criterion: str, cmd_id: str = "chk") -> list[dict[str, Any]]:
    return [
        {
            "id": cmd_id,
            "argv": [sys.executable, "-c", "print('ok')"],
            "cwd": str(cwd),
            "timeout_sec": 15,
            "criteria": [criterion],
        }
    ]


def _confirm_single_native(rpc, run_id: str, prep: dict[str, Any]) -> dict[str, Any]:
    raw = (
        {"task_name": prep["target_agent_path"]}
        if prep.get("action_type") == "spawn_agent"
        else {"status": "queued"}
    )
    return rpc(
        "native_action_record_call",
        run_id=run_id,
        action_id=prep["action_id"],
        claim_token=prep["claim_token"],
        expected_revision=prep["expected_revision"],
        outcome="confirmed",
        raw_response=raw,
    )


def _pass_candidate_via_rpc(
    rpc,
    tmp_path: Path,
    *,
    run_id: str,
    step_id: str,
    verifier: str,
    ws_path: Path,
    criterion: str,
    tag: str,
) -> dict[str, Any]:
    req = rpc(
        "workflow_prepare_dispatch",
        run_id=run_id,
        step_id=step_id,
        dispatch_action="request_verify",
        verifier=verifier,
        task_name=verifier,
        instruction=f"Verify candidate {tag}",
    )
    _confirm_single_native(rpc, run_id, req)
    prep_v = rpc(
        "workflow_verifier_turn",
        run_id=run_id,
        step_id=step_id,
        message_id=req["message_id"],
        phase="prepare",
        scope="candidate",
        env_profile=_env_profile(),
        verification_commands=_py_ok_cmd(ws_path, criterion, f"cmd_{tag}"),
    )
    rcpt_dir = tmp_path / f"rcpt_{tag}"
    receipt = collect_verify_receipt(Path(prep_v["artifact"]["manifest_path"]), rcpt_dir)
    assert receipt["status"] == "finished"
    return rpc(
        "workflow_verifier_turn",
        run_id=run_id,
        step_id=step_id,
        phase="record",
        artifact_id=prep_v["artifact"]["id"],
        verdict="PASS",
        receipt_files=[str(rcpt_dir / "receipt.json")],
    )


def _assert_http_409(exc: Exception) -> dict[str, Any]:
    resp = _map_exception_to_response(exc)
    assert resp.status_code == 409, f"Expected HTTP 409, got {resp.status_code}: {resp.body!r}"
    return json.loads(resp.body.decode("utf-8"))


# ===========================================================================
# 1. Task Packet Versioned Structured Contracts, Ownership Purity & Plan Gate
# ===========================================================================


class TestTaskPacketStructuredContractsAndPlanGate:
    def test_versioned_packet_contracts_preserve_file_ownership_and_legacy_fallback(self, tw_env):
        project, _, db, _, _, _, rpc = tw_env
        run = rpc("run_create", mode="teamwork", title="Structured Packet Test", project_root=str(project))
        run_id = run["id"]

        contracts_v1 = [
            {
                "id": "contract_orders_v1",
                "kind": "http_api",
                "title": "Draft orders export",
                "signature": "GET /api/orders/export -> text/csv",
                "producer_step_key": "m1_schema",
                "consumer_step_keys": ["m2_api"],
                "contract_files": ["src/contracts/order_schema.py"],
                "verify_hint": "pytest -q",
            }
        ]
        pkt1 = rpc(
            "task_packet_save",
            run_id=run_id,
            title="Orders Export v1",
            goal="Draft architecture review before wave 1",
            file_ownership={"coder_schema": ["src/contracts/order_schema.py"], "coder_api": ["src/api/orders.py"]},
            acceptance_criteria=["AC-SCHEMA", "AC-API"],
            status="draft_review",
            locked_decisions=["Empty export still emits UTF-8 BOM CSV header"],
            non_goals=["Do not alter legacy order import endpoint"],
            shared_readonly_paths=["src/core/auth.py"],
            interface_contracts=contracts_v1,
        )
        assert pkt1["version"] == 1
        assert pkt1["status"] == "draft_review"
        assert pkt1["locked_decisions"] == ["Empty export still emits UTF-8 BOM CSV header"]
        assert pkt1["non_goals"] == ["Do not alter legacy order import endpoint"]
        assert pkt1["shared_readonly_paths"] == ["src/core/auth.py"]
        assert pkt1["interface_contracts"][0]["id"] == "contract_orders_v1"
        # Top-level file_ownership keys must NEVER be polluted by contract metadata!
        assert set(pkt1["file_ownership"].keys()) == {"coder_schema", "coder_api"}

        contracts_v2 = [
            {
                **contracts_v1[0],
                "id": "contract_orders_v2",
                "signature": "GET /api/orders/export?format=csv -> text/csv (cents->yuan)",
                "consumer_step_keys": ["m2_api", "m2_worker"],
            }
        ]
        pkt2 = rpc(
            "task_packet_save",
            run_id=run_id,
            title="Orders Export v2",
            goal="Frozen contract after user sign-off",
            file_ownership={
                "coder_schema": ["src/contracts/order_schema.py"],
                "coder_api": ["src/api/orders.py"],
                "coder_worker": ["src/worker/exporter.py"],
            },
            acceptance_criteria=["AC-SCHEMA", "AC-API", "AC-WORKER"],
            status="frozen",
            locked_decisions=[
                "Empty export still emits UTF-8 BOM CSV header",
                "Amounts formatted from integer cents to 2-decimal strings",
            ],
            non_goals=["Do not alter legacy order import endpoint", "No cron jobs"],
            shared_readonly_paths=["src/core/auth.py", "migrations/0001_initial.sql"],
            interface_contracts=contracts_v2,
        )
        assert pkt2["version"] == 2
        assert pkt2["status"] == "frozen"
        assert set(pkt2["file_ownership"].keys()) == {"coder_schema", "coder_api", "coder_worker"}

        # Verify raw SQLite storage keeps file_ownership_json pure and stores contracts in runs.metadata_json
        with db.read_connection() as conn:
            tp_rows = conn.execute(
                "SELECT version, file_ownership_json FROM task_packets WHERE run_id = ? ORDER BY version ASC",
                (run_id,),
            ).fetchall()
            assert set(json.loads(tp_rows[0]["file_ownership_json"]).keys()) == {"coder_schema", "coder_api"}
            assert set(json.loads(tp_rows[1]["file_ownership_json"]).keys()) == {
                "coder_schema",
                "coder_api",
                "coder_worker",
            }
            run_meta = json.loads(
                conn.execute("SELECT metadata_json FROM runs WHERE id = ?", (run_id,)).fetchone()["metadata_json"]
            )
            assert set(run_meta[PACKET_CONTRACTS_KEY].keys()) == {"1", "2"}

        # Version-specific reads via both DB and RPC task_packet_get
        got_v1 = rpc("task_packet_get", run_id=run_id, version=1)["task_packet"]
        got_v2 = rpc("task_packet_get", run_id=run_id)["task_packet"]
        assert got_v1["status"] == "draft_review"
        assert got_v1["locked_decisions"] == ["Empty export still emits UTF-8 BOM CSV header"]
        assert got_v1["interface_contracts"][0]["id"] == "contract_orders_v1"
        assert got_v2["status"] == "frozen"
        assert len(got_v2["locked_decisions"]) == 2
        assert got_v2["interface_contracts"][0]["id"] == "contract_orders_v2"
        assert [p["version"] for p in db.list_task_packets(run_id)] == [1, 2]

        # Updating run metadata must preserve packet_contracts
        rpc("run_update", run_id=run_id, metadata={"user_note": "keep contracts"})
        after_update = db.get_task_packet(run_id, version=2)
        assert after_update is not None
        assert after_update["shared_readonly_paths"] == ["src/core/auth.py", "migrations/0001_initial.sql"]

        # Legacy run without packet_contracts metadata smoothly falls back to empty lists + status="frozen"
        legacy_run = rpc("run_create", mode="teamwork", title="Legacy Run", project_root=str(project))
        legacy_id = legacy_run["id"]
        db.save_task_packet(
            legacy_id,
            title="Legacy Packet",
            goal="Pre-Phase-2 packet",
            file_ownership={"coder_api": ["src/api/orders.py"]},
            acceptance_criteria=["AC-LEGACY"],
        )
        with db.transaction() as conn:
            conn.execute("UPDATE runs SET metadata_json = '{}' WHERE id = ?", (legacy_id,))
            conn.execute("UPDATE task_packets SET status = 'active' WHERE run_id = ?", (legacy_id,))
        legacy_pkt = db.get_task_packet(legacy_id)
        assert legacy_pkt is not None
        assert legacy_pkt["status"] == "frozen"
        assert legacy_pkt["locked_decisions"] == []
        assert legacy_pkt["non_goals"] == []
        assert legacy_pkt["shared_readonly_paths"] == []
        assert legacy_pkt["interface_contracts"] == []
        assert set(legacy_pkt["file_ownership"].keys()) == {"coder_api"}

    def test_draft_review_plan_gate_blocks_dispatch_409_and_frozen_unblocks(self, tw_env):
        project, settings, db, _, _, _, rpc = tw_env
        flow = WorkflowService(db)
        run = rpc("run_create", mode="teamwork", title="Plan Gate Run", project_root=str(project))
        run_id = run["id"]

        rpc(
            "task_packet_save",
            run_id=run_id,
            title="Pending Plan",
            goal="Wait for user approval",
            file_ownership={"coder_api": ["src/api/orders.py"]},
            acceptance_criteria=["AC-1"],
            status="draft_review",
            locked_decisions=["TBD fork"],
        )
        readiness = flow.plan_readiness(run_id)
        assert readiness["ready"] is False
        assert any(m.get("reason") == "packet_draft_review" for m in readiness["contract_mismatches"])

        # HTTP /api/rpc and direct RPC dispatch must reject with 409 while status == "draft_review"
        with TestClient(create_app(settings, start_watchdog=False)) as client:
            http_res = client.post(
                "/api/rpc",
                json={
                    "tool": "workflow_prepare_dispatch",
                    "arguments": {
                        "run_id": run_id,
                        "create_workspace": True,
                        "copy_env": False,
                        "owner": "coder_api",
                        "task_name": "coder_api",
                        "verifier": "verifier_1",
                        "verifier_task_name": "verifier_1",
                        "step_key": "m1_api",
                        "step_kind": "milestone",
                        "criteria": ["AC-1"],
                        "instruction": "Attempt premature coding dispatch",
                    },
                },
            )
            assert http_res.status_code == 409
            assert "draft_review" in http_res.json()["error"]

        # No orphan workspace left behind after rejected dispatch
        assert db.list_workspaces(run_id=run_id) == []

        # Freeze the packet -> dispatch now succeeds cleanly
        rpc(
            "task_packet_save",
            run_id=run_id,
            title="Approved Plan",
            goal="User confirmed architecture",
            file_ownership={"coder_api": ["src/api/orders.py"]},
            acceptance_criteria=["AC-1"],
            status="frozen",
            locked_decisions=["Confirmed CSV BOM"],
        )
        prep = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            create_workspace=True,
            copy_env=False,
            owner="coder_api",
            task_name="coder_api",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            step_key="m1_api",
            step_kind="milestone",
            criteria=["AC-1"],
            instruction="Proceed after freeze",
        )
        assert prep["step"]["state"] == "dispatched"
        assert flow.plan_readiness(run_id)["ready"] is True


# ===========================================================================
# 2. Negative ①: file_ownership vs shared_readonly_paths Overlap Gate (409)
# ===========================================================================


class TestNegative1ReadonlyOwnershipOverlap:
    @pytest.mark.parametrize(
        ("case_label", "owner_paths", "readonly_paths"),
        [
            ("case_folding", ["SRC/Core/Auth.py"], ["src/core/auth.py"]),
            ("owner_parent_of_readonly", ["src/core"], ["src/core/auth.py"]),
            ("owner_child_of_readonly", ["migrations/0001_initial.sql"], ["migrations"]),
            ("wildcard_readonly_glob", ["migrations/0001_initial.sql"], ["migrations/*.sql"]),
            ("wildcard_owner_glob", ["src/core/*.py"], ["src/core/auth.py"]),
        ],
    )
    def test_readonly_ownership_overlap_marks_unready_and_blocks_dispatch_409(
        self, tw_env, case_label: str, owner_paths: list[str], readonly_paths: list[str]
    ):
        project, _, db, board, _, _, rpc = tw_env
        flow = WorkflowService(db)
        run = rpc("run_create", mode="teamwork", title=f"RO Overlap {case_label}", project_root=str(project))
        run_id = run["id"]

        db.save_task_packet(
            run_id,
            title=f"Packet {case_label}",
            goal="Reject readonly overlap",
            file_ownership={"coder_bad": owner_paths},
            acceptance_criteria=["AC-RO"],
            status="frozen",
            shared_readonly_paths=readonly_paths,
        )
        board.worker_register(run_id, "coder_bad", "coder", agent_id="/root/coder_bad")
        board.worker_register(run_id, "verifier_1", "verifier", agent_id="/root/verifier_1")
        flow.step_save(run_id, "m1_bad", "coder_bad", "verifier_1", kind="milestone", criteria=["AC-RO"])

        readiness = flow.plan_readiness(run_id)
        assert readiness["ready"] is False, f"{case_label} unexpectedly ready: {readiness}"
        assert any(
            m.get("reason") == "readonly_path_conflict" and m.get("owner") == "coder_bad"
            for m in readiness["contract_mismatches"]
        )
        assert any(c.get("reason") == "readonly_path_conflict" for c in readiness["ownership_conflicts"])

        with pytest.raises(WorkflowConflictError, match="readonly_path_conflict") as exc_info:
            rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                create_workspace=True,
                copy_env=False,
                owner="coder_bad",
                task_name="coder_bad",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                step_key="m1_bad_dispatch",
                criteria=["AC-RO"],
                instruction="Should fail 409 on readonly_path_conflict",
            )
        err_body = _assert_http_409(exc_info.value)
        assert "readonly_path_conflict" in err_body["error"]
        assert db.list_workspaces(run_id=run_id) == []

    def test_disjoint_files_with_glob_shared_readonly_paths_are_not_falsely_blocked(self, tw_env):
        project, _, db, board, _, _, rpc = tw_env
        flow = WorkflowService(db)
        run = rpc("run_create", mode="teamwork", title="Disjoint Glob RO", project_root=str(project))
        run_id = run["id"]

        db.save_task_packet(
            run_id,
            title="Disjoint Glob Packet",
            goal="Allow non-matching sibling and root glob non-matches",
            file_ownership={"coder_ok": ["src/api/orders.py", "migrations/notes.txt"]},
            acceptance_criteria=["AC-OK"],
            status="frozen",
            shared_readonly_paths=["migrations/*.sql", "*.lock"],
        )
        board.worker_register(run_id, "coder_ok", "coder", agent_id="/root/coder_ok")
        board.worker_register(run_id, "verifier_1", "verifier", agent_id="/root/verifier_1")
        flow.step_save(run_id, "m1_ok", "coder_ok", "verifier_1", kind="milestone", criteria=["AC-OK"])

        readiness = flow.plan_readiness(run_id)
        assert readiness["ready"] is True, readiness


# ===========================================================================
# 3. Negative ②: Sneaky Edit of shared_readonly_paths in Workspace -> 409
# ===========================================================================


class TestNegative2WorkspaceReadonlyModificationBlocked:
    @pytest.mark.parametrize("use_git", [False, True], ids=["snapshot_workspace", "git_clone_workspace"])
    def test_sneaky_readonly_edit_flagged_by_diff_and_rejected_by_merge_409(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_git: bool
    ):
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / f"codex-{use_git}"))
        project = _init_teamwork_tree(tmp_path / f"proj_{use_git}", git_init=use_git)
        settings = Settings(data_dir=tmp_path / f"data_{use_git}", port_range=(29470, 29495))

        with Database(settings=settings) as db:
            board = BoardService(db, settings)
            ws_mgr = WorkspaceManager(db, settings)
            dispatcher = RpcDispatcher(db, board, ws_mgr, EventBus())

            def rpc(tool: str, /, **kwargs: Any) -> dict[str, Any]:
                return dispatcher.dispatch(tool, dispatcher.validate_arguments(tool, kwargs))

            run = rpc("run_create", mode="teamwork", title="Readonly Merge Guard", project_root=str(project))
            run_id = run["id"]
            db.save_task_packet(
                run_id,
                title="Guarded Packet",
                goal="Forbid touching auth.py and SQL migrations",
                file_ownership={"coder_api": ["src/api/orders.py"]},
                acceptance_criteria=["AC-API"],
                status="frozen",
                shared_readonly_paths=["src/core/auth.py", "migrations/*.sql"],
            )

            prep = rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                create_workspace=True,
                copy_env=False,
                owner="coder_api",
                task_name="coder_api",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                step_key="m1_api",
                step_kind="milestone",
                criteria=["AC-API"],
                instruction="Implement orders endpoint without touching auth",
            )
            _confirm_single_native(rpc, run_id, prep)
            step_id = prep["step"]["id"]
            ws_id = prep["workspace"]["id"]
            ws_path = Path(prep["workspace"]["path"])

            rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="accept")
            # Legitimate edit + sneaky unauthorized edits to shared_readonly_paths
            (ws_path / "src" / "api" / "orders.py").write_text("API_EXPORT_READY = True\n", encoding="utf-8")
            (ws_path / "src" / "core" / "auth.py").write_text("AUTH_VERSION = 999  # TAMPERED\n", encoding="utf-8")
            (ws_path / "migrations" / "0001_initial.sql").write_text("DROP TABLE orders;\n", encoding="utf-8")
            if use_git:
                _git(ws_path, "add", ".")
                _git(ws_path, "commit", "-m", "sneaky readonly modification")

            rpc(
                "workflow_author_turn",
                run_id=run_id,
                step_id=step_id,
                message_id=prep["message_id"],
                phase="submit",
                summary="Implemented orders export",
            )
            _pass_candidate_via_rpc(
                rpc,
                tmp_path,
                run_id=run_id,
                step_id=step_id,
                verifier="verifier_1",
                ws_path=ws_path,
                criterion="AC-API",
                tag=f"ro_{use_git}",
            )

            # 1) workspace_diff(include_review=True) must surface readonly violations & block merge preview
            diff_review = rpc("workspace_diff", workspace_id=ws_id, include_review=True)
            assert diff_review["has_readonly_violations"] is True
            folded_violations = {p.replace("\\", "/").casefold() for p in diff_review["readonly_violations"]}
            assert "src/core/auth.py" in folded_violations
            assert "migrations/0001_initial.sql" in folded_violations
            preview = diff_review["merge_preview"]
            assert preview["has_readonly_violations"] is True
            assert preview["can_merge"] is False
            assert preview["merge_blocked"] is True
            assert "Shared read-only path modified" in preview["summary"]

            # 2) workspace_merge must fail with HTTP 409 "Shared read-only path modified"
            with pytest.raises((WorkspaceConflictError, WorkflowConflictError), match="Shared read-only path modified") as exc_info:
                rpc("workspace_merge", workspace_id=ws_id)
            body = _assert_http_409(exc_info.value)
            assert "Shared read-only path modified" in body["error"]
            assert "src/core/auth.py" in body["error"].replace("\\", "/")

            # Main repository files remain 100% intact
            assert (project / "src" / "core" / "auth.py").read_text(encoding="utf-8") == "AUTH_VERSION = 1\n"
            assert (project / "migrations" / "0001_initial.sql").read_text(encoding="utf-8") == "CREATE TABLE orders (id INT);\n"


# ===========================================================================
# 4. Negative ③: interface_contracts Producer Dependency Topology Gate (409)
# ===========================================================================


class TestNegative3InterfaceContractTopologyGate:
    def test_missing_producer_dependency_reports_mismatch_and_blocks_dispatch_409(self, tw_env):
        project, _, db, board, _, _, rpc = tw_env
        flow = WorkflowService(db)
        run = rpc("run_create", mode="teamwork", title="Contract Topology Gate", project_root=str(project))
        run_id = run["id"]

        db.save_task_packet(
            run_id,
            title="Topology Packet",
            goal="Consumer must depend on producer",
            file_ownership={
                "coder_schema": ["src/contracts/order_schema.py"],
                "coder_api": ["src/api/orders.py"],
                "coder_ui": ["src/ui/download.js"],
            },
            acceptance_criteria=["AC-SCHEMA", "AC-API", "AC-UI"],
            status="frozen",
            interface_contracts=[
                {
                    "id": "ic_frozen_baseline",
                    "kind": "module",
                    "title": "Pre-frozen auth contract",
                    "signature": "AUTH_VERSION: int",
                    "producer_step_key": "frozen_packet",
                    "consumer_step_keys": ["m1_schema", "m2_api"],
                    "contract_files": ["src/core/auth.py"],
                },
                {
                    "id": "ic_order_schema",
                    "kind": "python_module",
                    "title": "Order CSV column contract",
                    "signature": "ORDER_COLUMNS: tuple[str, ...]",
                    "producer_step_key": "m1_schema",
                    "consumer_step_keys": ["m2_api", "m3_ui"],
                    "contract_files": ["src/contracts/order_schema.py"],
                },
            ],
        )
        for worker in ("coder_schema", "coder_api", "coder_ui"):
            board.worker_register(run_id, worker, "coder", agent_id=f"/root/{worker}")
        board.worker_register(run_id, "verifier_1", "verifier", agent_id="/root/verifier_1")

        s1 = flow.step_save(run_id, "m1_schema", "coder_schema", "verifier_1", kind="milestone", criteria=["AC-SCHEMA"])
        # Mistake: m2_api omits dependencies=[s1["id"]]!
        s2 = flow.step_save(run_id, "m2_api", "coder_api", "verifier_1", kind="milestone", criteria=["AC-API"], dependencies=[])
        # m3_ui depends on m2_api, which lacks m1_schema -> transitive chain also broken!
        s3 = flow.step_save(
            run_id, "m3_ui", "coder_ui", "verifier_1", kind="milestone", criteria=["AC-UI"], dependencies=[s2["id"]]
        )

        readiness = flow.plan_readiness(run_id)
        assert readiness["ready"] is False
        unmet = [
            m for m in readiness["contract_mismatches"] if m.get("reason") == "unmet_interface_producer_dependency"
        ]
        assert {m["consumer_step_key"] for m in unmet} == {"m2_api", "m3_ui"}
        assert all(m["contract_id"] == "ic_order_schema" and m["producer_step_key"] == "m1_schema" for m in unmet)
        # frozen_packet contract never produces a mismatch
        assert not any(m.get("contract_id") == "ic_frozen_baseline" for m in unmet)

        # Attempting to dispatch m2_api fails with HTTP 409 unmet_interface_producer_dependency
        with pytest.raises(WorkflowConflictError, match="unmet_interface_producer_dependency") as exc_info:
            flow.step_advance(s2["id"], "dispatch", s2["revision"])
        _assert_http_409(exc_info.value)

        # Fix m2_api to depend on m1_schema -> BOTH m2_api (direct) and m3_ui (transitive 2-hop) become valid!
        flow.step_save(
            run_id,
            "m2_api",
            "coder_api",
            "verifier_1",
            step_id=s2["id"],
            expected_revision=s2["revision"],
            kind="milestone",
            criteria=["AC-API"],
            dependencies=[s1["id"]],
        )
        fixed_readiness = flow.plan_readiness(run_id)
        assert fixed_readiness["ready"] is True, fixed_readiness
        assert s3["id"]  # m3_ui satisfied via transitive dependency m3_ui -> m2_api -> m1_schema


# ===========================================================================
# 5. Negative ④: Candidate PASS Without workspace_merge Blocks Downstream Wave
# ===========================================================================


class TestNegative4UnmergedUpstreamBlocksDownstreamWave:
    def test_unmerged_candidate_pass_upstream_blocks_downstream_dispatch_and_prepare_wave_409(
        self, tw_env, tmp_path: Path
    ):
        project, _, db, _, _, _, rpc = tw_env
        run = rpc("run_create", mode="teamwork", title="Unmerged Upstream Gate", project_root=str(project))
        run_id = run["id"]

        rpc(
            "task_packet_save",
            run_id=run_id,
            title="Wave Baseline Guard",
            goal="Prevent cloning Wave 2 from stale pre-merge main tree",
            file_ownership={
                "coder_schema": ["src/contracts/order_schema.py"],
                "coder_api": ["src/api/orders.py"],
                "coder_worker": ["src/worker/exporter.py"],
            },
            acceptance_criteria=["AC-SCHEMA", "AC-API", "AC-WORKER"],
            status="frozen",
            interface_contracts=[
                {
                    "id": "ic_schema",
                    "kind": "python_module",
                    "title": "Schema v2",
                    "signature": "ORDER_COLUMNS",
                    "producer_step_key": "m1_schema",
                    "consumer_step_keys": ["m2_api", "m2_worker"],
                    "contract_files": ["src/contracts/order_schema.py"],
                }
            ],
        )

        # Wave 1 reaches candidate PASS (state == "ready_to_merge"), NOT yet merged into main repo!
        prep1 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            create_workspace=True,
            copy_env=False,
            owner="coder_schema",
            task_name="coder_schema",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            step_key="m1_schema",
            step_kind="milestone",
            criteria=["AC-SCHEMA"],
            instruction="Update order_schema.py",
        )
        _confirm_single_native(rpc, run_id, prep1)
        s1_id = prep1["step"]["id"]
        ws1_path = Path(prep1["workspace"]["path"])

        rpc("workflow_author_turn", run_id=run_id, step_id=s1_id, message_id=prep1["message_id"], phase="accept")
        (ws1_path / "src" / "contracts" / "order_schema.py").write_text(
            "ORDER_COLUMNS = ('order_id', 'total_yuan')\n", encoding="utf-8"
        )
        rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=s1_id,
            message_id=prep1["message_id"],
            phase="submit",
            summary="Added total_yuan column",
        )
        rec1 = _pass_candidate_via_rpc(
            rpc,
            tmp_path,
            run_id=run_id,
            step_id=s1_id,
            verifier="verifier_1",
            ws_path=ws1_path,
            criterion="AC-SCHEMA",
            tag="w1_cand_only",
        )
        assert rec1["step"]["state"] == "ready_to_merge"
        # Main tree still has old schema because workspace_merge has NOT been called!
        assert "total_yuan" not in (project / "src" / "contracts" / "order_schema.py").read_text(encoding="utf-8")

        # 1) Single-step downstream dispatch must be rejected with HTTP 409 and leave no new workspace
        with pytest.raises(WorkflowConflictError) as single_exc:
            rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                create_workspace=True,
                copy_env=False,
                owner="coder_api",
                task_name="coder_api",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                step_key="m2_api",
                step_kind="milestone",
                criteria=["AC-API"],
                dependencies=[s1_id],
                instruction="Premature downstream single dispatch",
            )
        _assert_http_409(single_exc.value)
        assert [w["id"] for w in db.list_workspaces(run_id=run_id)] == [prep1["workspace"]["id"]]

        # 2) Batch prepare_wave must also reject pre-flight with HTTP 409 and leave 0 Wave 2 workspaces
        with pytest.raises(WorkflowConflictError) as wave_exc:
            rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                dispatch_action="prepare_wave",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                copy_env=False,
                wave_items=[
                    {
                        "step_key": "m2_api",
                        "owner": "coder_api",
                        "task_name": "coder_api",
                        "criteria": ["AC-API"],
                        "dependencies": [s1_id],
                        "message_key": "wave2-api",
                        "instruction": "Implement API export",
                    },
                    {
                        "step_key": "m2_worker",
                        "owner": "coder_worker",
                        "task_name": "coder_worker",
                        "criteria": ["AC-WORKER"],
                        "dependencies": [s1_id],
                        "message_key": "wave2-worker",
                        "instruction": "Implement worker export",
                    },
                ],
            )
        _assert_http_409(wave_exc.value)
        assert [w["id"] for w in db.list_workspaces(run_id=run_id)] == [prep1["workspace"]["id"]]
        ws_root = project / WORKSPACES_DIRNAME
        existing_dirs = [p for p in ws_root.rglob("*") if p.is_dir() and (p / "src").is_dir()]
        assert len(existing_dirs) == 1


# ===========================================================================
# 6. Positive Wave Relay: wave_handoff_pack (<=2048B), prepare_wave, record_group & Stale Propagation
# ===========================================================================


class TestPositiveWaveRelayPrepareWaveAndStalePropagation:
    def test_prepare_wave_preflight_rejects_intra_wave_ownership_overlap_with_zero_workspaces(self, tw_env):
        project, _, db, _, _, _, rpc = tw_env
        run = rpc("run_create", mode="teamwork", title="Intra-Wave Overlap Guard", project_root=str(project))
        run_id = run["id"]
        rpc(
            "task_packet_save",
            run_id=run_id,
            title="Overlapping Wave Packet",
            goal="Reject overlapping wave_items before creating any workspace",
            file_ownership={
                "coder_a": ["src/api"],
                "coder_b": ["src/api/orders.py"],
            },
            acceptance_criteria=["AC-A", "AC-B"],
            status="frozen",
        )
        with pytest.raises(WorkflowConflictError, match="overlap") as exc_info:
            rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                dispatch_action="prepare_wave",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                copy_env=False,
                wave_items=[
                    {
                        "step_key": "m1_a",
                        "owner": "coder_a",
                        "task_name": "coder_a",
                        "criteria": ["AC-A"],
                        "message_key": "ov-a",
                        "instruction": "Edit src/api",
                    },
                    {
                        "step_key": "m1_b",
                        "owner": "coder_b",
                        "task_name": "coder_b",
                        "criteria": ["AC-B"],
                        "message_key": "ov-b",
                        "instruction": "Edit src/api/orders.py",
                    },
                ],
            )
        _assert_http_409(exc_info.value)
        assert db.list_workspaces(run_id=run_id) == []
        assert not (project / WORKSPACES_DIRNAME).exists()

    def test_wave_handoff_pack_2048_byte_cap_and_stale_drift_message_formatting(self, tw_env, tmp_path: Path):
        project, _, db, _, _, _, rpc = tw_env
        flow = WorkflowService(db)
        # Create 60 files so changed file list + long contract signature exceed 2 KB if untruncated
        many_files: list[str] = []
        (project / "src" / "many").mkdir(parents=True, exist_ok=True)
        for idx in range(60):
            rel = f"src/many/generated_endpoint_handler_module_{idx:03d}.py"
            (project / rel).write_text(f"V = {idx}\n", encoding="utf-8")
            many_files.append(rel)

        run = rpc("run_create", mode="teamwork", title="2KB Cap Stress", project_root=str(project))
        run_id = run["id"]
        db.save_task_packet(
            run_id,
            title="Cap Packet",
            goal="Ensure wave_handoff_pack never exceeds 2048 UTF-8 bytes",
            file_ownership={
                "coder_bulk": ["src/many", "src/contracts/order_schema.py"],
                "coder_api": ["src/api/orders.py"],
            },
            acceptance_criteria=["AC-BULK", "AC-API"],
            status="frozen",
            interface_contracts=[
                {
                    "id": f"ic_heavy_{i}",
                    "kind": "http_api",
                    "title": "X" * 150,
                    "signature": "GET /api/v1/heavy/" + ("param=value&" * 25),
                    "producer_step_key": "m1_bulk",
                    "consumer_step_keys": ["m2_api"],
                    "contract_files": ["src/contracts/order_schema.py"],
                }
                for i in range(6)
            ],
        )

        prep = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            create_workspace=True,
            copy_env=False,
            owner="coder_bulk",
            task_name="coder_bulk",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            step_key="m1_bulk",
            step_kind="milestone",
            criteria=["AC-BULK"],
            instruction="Modify all bulk files",
        )
        _confirm_single_native(rpc, run_id, prep)
        step_id = prep["step"]["id"]
        ws_path = Path(prep["workspace"]["path"])
        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="accept")
        for rel in many_files:
            (ws_path / rel).write_text("V = 9999\n", encoding="utf-8")
        (ws_path / "src" / "contracts" / "order_schema.py").write_text(
            "ORDER_COLUMNS = ('id', 'yuan', 'ts')\n", encoding="utf-8"
        )
        rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=prep["message_id"],
            phase="submit",
            summary="S" * 400,
        )
        _pass_candidate_via_rpc(
            rpc,
            tmp_path,
            run_id=run_id,
            step_id=step_id,
            verifier="verifier_1",
            ws_path=ws_path,
            criterion="AC-BULK",
            tag="bulk_cap",
        )
        merge_res = rpc("workspace_merge", workspace_id=prep["workspace"]["id"])
        assert merge_res["merged"] is True
        step_done = flow.get_step(step_id)
        if step_done["state"] != "done":
            step_done = rpc("workflow_step_advance", step_id=step_id, action="complete", expected_revision=step_done["revision"])
        assert step_done["state"] == "done"

        pack = step_done["checkpoint"]["wave_handoff_pack"]
        encoded = json.dumps(pack, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        assert len(encoded) <= 2048, f"wave_handoff_pack exceeded 2048B: {len(encoded)}"
        expected_sha = hashlib.sha256((project / "src" / "contracts" / "order_schema.py").read_bytes()).hexdigest()
        assert pack["contract_file_digests"] == {"src/contracts/order_schema.py": expected_sha}

        # Admit and complete downstream m2_api, then change upstream contract file & re-complete upstream
        prep2 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            create_workspace=True,
            copy_env=False,
            owner="coder_api",
            task_name="coder_api",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            step_key="m2_api",
            step_kind="milestone",
            criteria=["AC-API"],
            dependencies=[step_id],
            instruction="Consume schema",
        )
        _confirm_single_native(rpc, run_id, prep2)
        s2_id = prep2["step"]["id"]
        ws2_path = Path(prep2["workspace"]["path"])
        rpc("workflow_author_turn", run_id=run_id, step_id=s2_id, message_id=prep2["message_id"], phase="accept")
        (ws2_path / "src" / "api" / "orders.py").write_text("API_EXPORT_READY = True\n", encoding="utf-8")
        rpc("workflow_author_turn", run_id=run_id, step_id=s2_id, message_id=prep2["message_id"], phase="submit", summary="API ready")
        _pass_candidate_via_rpc(
            rpc, tmp_path, run_id=run_id, step_id=s2_id, verifier="verifier_1", ws_path=ws2_path, criterion="AC-API", tag="s2_cap"
        )
        rpc("workspace_merge", workspace_id=prep2["workspace"]["id"])
        st2 = flow.get_step(s2_id)
        if st2["state"] != "done":
            rpc("workflow_step_advance", step_id=s2_id, action="complete", expected_revision=st2["revision"])

        # Reverify upstream after contract file drift -> propagates stale to downstream m2_api
        rpc("workflow_step_advance", step_id=step_id, action="reverify", expected_revision=flow.get_step(step_id)["revision"])
        (project / "src" / "contracts" / "order_schema.py").write_text(
            "ORDER_COLUMNS = ('id', 'yuan', 'ts', 'v2')\n", encoding="utf-8"
        )
        req_re = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            instruction="Reverify upstream",
        )
        _confirm_single_native(rpc, run_id, req_re)
        pv_re = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req_re["message_id"],
            phase="prepare",
            scope="integrated",
            env_profile=_env_profile(),
            verification_commands=_py_ok_cmd(project, "AC-BULK", "re_bulk"),
        )
        rcpt_re = tmp_path / "rcpt_re_bulk"
        collect_verify_receipt(Path(pv_re["artifact"]["manifest_path"]), rcpt_re)
        rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            phase="record",
            artifact_id=pv_re["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(rcpt_re / "receipt.json")],
        )
        rpc("workflow_step_advance", step_id=step_id, action="complete", expected_revision=flow.get_step(step_id)["revision"])

        s2_stale = flow.get_step(s2_id)
        assert s2_stale["checkpoint"]["stale"]["reason"] == "upstream_contract_changed"
        assert "src/contracts/order_schema.py" in s2_stale["checkpoint"]["stale"]["changed_files"]
        stale_list = flow.stale_entries([s2_stale])
        formatted = stale_evidence_message(stale_list)
        assert "m2_api" in formatted and "src/contracts/order_schema.py" in formatted
        scan_entries = flow.stale_completion_evidence(run_id)
        assert any(e["step_id"] == s2_id for e in scan_entries)

    def test_end_to_end_prepare_wave_upstream_handoffs_record_group_and_stale_propagation(
        self, tw_env, tmp_path: Path
    ):
        project, _, db, _, _, _, rpc = tw_env
        flow = WorkflowService(db)

        run = rpc("run_create", mode="teamwork", title="Teamwork Multi-Wave Relay", project_root=str(project))
        run_id = run["id"]
        rpc(
            "task_packet_save",
            run_id=run_id,
            title="Orders Multi-Wave Contract",
            goal="Wave 1 freezes schema -> Wave 2 parallel API + Worker -> Stale tracking on upstream contract change",
            file_ownership={
                "coder_schema": ["src/contracts/order_schema.py"],
                "coder_api": ["src/api/orders.py"],
                "coder_worker": ["src/worker/exporter.py"],
            },
            acceptance_criteria=["AC-SCHEMA", "AC-API", "AC-WORKER"],
            status="frozen",
            locked_decisions=["UTF-8 BOM header on empty result", "Cents to 2-decimal yuan string"],
            non_goals=["No legacy import changes"],
            shared_readonly_paths=["src/core/auth.py", "migrations/0001_initial.sql"],
            interface_contracts=[
                {
                    "id": "contract_order_schema",
                    "kind": "python_module",
                    "title": "Shared CSV schema",
                    "signature": "ORDER_COLUMNS = ('order_id', 'customer', 'total_yuan')",
                    "producer_step_key": "m1_schema",
                    "consumer_step_keys": ["m2_api", "m2_worker"],
                    "contract_files": ["src/contracts/order_schema.py"],
                    "verify_hint": "python -c 'import src.contracts.order_schema'",
                }
            ],
        )

        # --- Wave 1: single milestone (default handoff_required == False -> 0 false-positive 409!) ---
        prep1 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            create_workspace=True,
            copy_env=False,
            owner="coder_schema",
            task_name="coder_schema",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            step_key="m1_schema",
            step_kind="milestone",
            criteria=["AC-SCHEMA"],
            message_key="w1-schema",
            instruction="Publish ORDER_COLUMNS v1 contract",
        )
        assert bool(prep1["step"]["handoff_required"]) is False
        _confirm_single_native(rpc, run_id, prep1)
        s1_id = prep1["step"]["id"]
        ws1_path = Path(prep1["workspace"]["path"])

        rpc("workflow_author_turn", run_id=run_id, step_id=s1_id, message_id=prep1["message_id"], phase="accept")
        schema_v1_text = "ORDER_COLUMNS = ('order_id', 'customer', 'total_yuan')\n"
        (ws1_path / "src" / "contracts" / "order_schema.py").write_text(schema_v1_text, encoding="utf-8")
        rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=s1_id,
            message_id=prep1["message_id"],
            phase="submit",
            summary="Published ORDER_COLUMNS v1",
        )
        _pass_candidate_via_rpc(
            rpc,
            tmp_path,
            run_id=run_id,
            step_id=s1_id,
            verifier="verifier_1",
            ws_path=ws1_path,
            criterion="AC-SCHEMA",
            tag="w1_pass",
        )
        merge1 = rpc("workspace_merge", workspace_id=prep1["workspace"]["id"], complete_step=True)
        assert merge1["merged"] is True
        s1_done = flow.get_step(s1_id)
        if s1_done["state"] != "done":
            s1_done = rpc("workflow_step_advance", step_id=s1_id, action="complete", expected_revision=s1_done["revision"])
        assert s1_done["state"] == "done"

        pack_v1 = s1_done["checkpoint"]["wave_handoff_pack"]
        sha_v1 = hashlib.sha256((project / "src" / "contracts" / "order_schema.py").read_bytes()).hexdigest()
        assert pack_v1["step_key"] == "m1_schema"
        assert pack_v1["contract_file_digests"] == {"src/contracts/order_schema.py": sha_v1}
        assert pack_v1["summary"] == "Published ORDER_COLUMNS v1"
        assert len(json.dumps(pack_v1, ensure_ascii=False).encode("utf-8")) <= 2048

        # --- Wave 2: batch prepare_wave (2 parallel steps depending on m1_schema) ---
        wave2 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            dispatch_action="prepare_wave",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            step_kind="milestone",
            copy_env=False,
            wave_items=[
                {
                    "step_key": "m2_api",
                    "owner": "coder_api",
                    "task_name": "coder_api",
                    "criteria": ["AC-API"],
                    "dependencies": ["m1_schema"],
                    "message_key": "w2-api",
                    "instruction": "Implement streaming CSV HTTP endpoint",
                },
                {
                    "step_key": "m2_worker",
                    "owner": "coder_worker",
                    "task_name": "coder_worker",
                    "criteria": ["AC-WORKER"],
                    "dependencies": [s1_id],
                    "message_key": "w2-worker",
                    "instruction": "Implement background batch CSV exporter",
                },
            ],
        )
        assert wave2["group_id"]
        spawn_plan = wave2["spawn_plan"]
        assert len(spawn_plan) == 2

        # Both Wave 2 workspaces were cloned serially AFTER Wave 1 merged -> contain schema_v1_text!
        for item in spawn_plan:
            ws_item_path = Path(item["workspace"]["path"])
            assert (ws_item_path / "src" / "contracts" / "order_schema.py").read_text(encoding="utf-8") == schema_v1_text
            assert item["upstream_handoffs"]
            assert item["upstream_handoffs"][0]["contract_file_digests"] == {
                "src/contracts/order_schema.py": sha_v1
            }

        # Confirm entire group in ONE record_group call via native_action_record_call
        group_members = [
            {
                "action_id": item["action_id"],
                "claim_token": item["claim_token"],
                "expected_revision": item["expected_revision"],
                "agent_id": f"/root/{item['owner']}",
            }
            for item in spawn_plan
        ]
        group_rec = rpc(
            "native_action_record_call",
            run_id=run_id,
            group_id=wave2["group_id"],
            members=group_members,
            outcome="confirmed",
            raw_response={"spawned": ["/root/coder_api", "/root/coder_worker"]},
        )
        assert all(m["status"] == "confirmed" for m in group_rec["members"])

        # Author accept receives upstream_handoffs; admission records upstream_handoff_digests
        item_api, item_worker = spawn_plan[0], spawn_plan[1]
        acc_api = rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=item_api["step"]["id"],
            message_id=item_api["message_id"],
            phase="accept",
        )
        assert acc_api["upstream_handoffs"][0]["contract_file_digests"] == {
            "src/contracts/order_schema.py": sha_v1
        }
        s2_api = flow.get_step(item_api["step"]["id"])
        assert (
            s2_api["checkpoint"]["admission"]["upstream_handoff_digests"][s1_id]["contract_file_digests"][
                "src/contracts/order_schema.py"
            ]
            == sha_v1
        )

        # Complete Wave 2 steps cleanly
        for item, rel_file, new_code, crit, tag in (
            (item_api, "src/api/orders.py", "API_EXPORT_READY = True\n", "AC-API", "w2_api"),
            (item_worker, "src/worker/exporter.py", "WORKER_EXPORT_READY = True\n", "AC-WORKER", "w2_worker"),
        ):
            sid = item["step"]["id"]
            if flow.get_step(sid)["state"] == "dispatched":
                rpc("workflow_author_turn", run_id=run_id, step_id=sid, message_id=item["message_id"], phase="accept")
            ws_p = Path(item["workspace"]["path"])
            (ws_p / rel_file).write_text(new_code, encoding="utf-8")
            rpc(
                "workflow_author_turn",
                run_id=run_id,
                step_id=sid,
                message_id=item["message_id"],
                phase="submit",
                summary=f"Completed {rel_file}",
            )
            _pass_candidate_via_rpc(
                rpc,
                tmp_path,
                run_id=run_id,
                step_id=sid,
                verifier="verifier_1",
                ws_path=ws_p,
                criterion=crit,
                tag=tag,
            )
            rpc("workspace_merge", workspace_id=item["workspace"]["id"], complete_step=True)
            st = flow.get_step(sid)
            if st["state"] != "done":
                rpc("workflow_step_advance", step_id=sid, action="complete", expected_revision=st["revision"])

        assert flow.plan_readiness(run_id)["ready"] is True

        # --- Upstream Reopen & Contract File Change -> Downstream Auto-Marked Stale ---
        s1_reopen = rpc(
            "workflow_step_advance",
            step_id=s1_id,
            action="reverify",
            expected_revision=flow.get_step(s1_id)["revision"],
        )
        assert s1_reopen["state"] == "integrated_review"
        # Upstream contract file changes on disk during upstream rework/re-merge and upstream re-completes
        schema_v2_text = "ORDER_COLUMNS = ('order_id', 'customer', 'total_yuan', 'currency')\n"
        (project / "src" / "contracts" / "order_schema.py").write_text(schema_v2_text, encoding="utf-8")
        sha_v2 = hashlib.sha256((project / "src" / "contracts" / "order_schema.py").read_bytes()).hexdigest()
        assert sha_v2 != sha_v1

        req_re = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=s1_id,
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            instruction="Re-verify updated upstream schema contract",
        )
        _confirm_single_native(rpc, run_id, req_re)
        prep_re = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=s1_id,
            message_id=req_re["message_id"],
            phase="prepare",
            scope="integrated",
            env_profile=_env_profile(),
            verification_commands=_py_ok_cmd(project, "AC-SCHEMA", "cmd_s1_re"),
        )
        rcpt_re = tmp_path / "rcpt_s1_re"
        collect_verify_receipt(Path(prep_re["artifact"]["manifest_path"]), rcpt_re)
        rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=s1_id,
            phase="record",
            artifact_id=prep_re["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(rcpt_re / "receipt.json")],
        )
        s1_recompleted = rpc(
            "workflow_step_advance",
            step_id=s1_id,
            action="complete",
            expected_revision=flow.get_step(s1_id)["revision"],
        )
        assert s1_recompleted["state"] == "done"
        assert s1_recompleted["checkpoint"]["wave_handoff_pack"]["contract_file_digests"] == {
            "src/contracts/order_schema.py": sha_v2
        }

        # Both downstream steps must now be automatically marked stale!
        for down_id, down_key in ((item_api["step"]["id"], "m2_api"), (item_worker["step"]["id"], "m2_worker")):
            down_step = flow.get_step(down_id)
            stale_info = down_step["checkpoint"].get("stale")
            assert stale_info is not None, f"Expected {down_key} to be marked stale"
            assert stale_info["reason"] == "upstream_contract_changed"
            assert stale_info["upstream_step_id"] == s1_id
            assert "src/contracts/order_schema.py" in stale_info["changed_files"]

        post_readiness = flow.plan_readiness(run_id)
        assert post_readiness["ready"] is False
        stale_keys = {entry["step_key"] for entry in post_readiness["stale_steps"]}
        assert {"m2_api", "m2_worker"} <= stale_keys

        # Closeout / stale_entries formatting must cleanly raise 409 StaleVerificationEvidence (never 500 TypeError)
        entries = flow.stale_entries([flow.get_step(item_api["step"]["id"]), flow.get_step(item_worker["step"]["id"])])
        msg_text = stale_evidence_message(entries)
        assert "m2_api" in msg_text and "m2_worker" in msg_text


# ===========================================================================
# 7. Mandatory Gate ⑤: Schema 11 -> 10 Downgrade & 10 -> 11 Re-upgrade Integrity
# ===========================================================================


class TestGate5Schema11DowngradeAndReupgradeCompatibility:
    def test_schema11_downgrade_to_10_and_upgrade_back_to_11_preserves_contracts_and_quick_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        assert SCHEMA_VERSION == 11
        port = _free_port()
        data_dir = tmp_path / "data_s11"
        codex_home = tmp_path / "codex_s11"
        monkeypatch.setenv("CODEX_HOME", str(codex_home))
        monkeypatch.setenv("TRI_ORCH_DATA_DIR", str(data_dir))
        monkeypatch.setenv("TRI_ORCH_PORT", str(port))
        monkeypatch.setenv("TRI_ORCH_MANIFEST_AUDIT", "1")

        # >= 45 files ensures whole-tree manifests are externalized into manifest_blobs ($manifest refs)
        project = _init_teamwork_tree(tmp_path / "project_s11", git_init=False, extra_bulk_files=45)
        settings = Settings(data_dir=data_dir, port=port, port_range=(29500, 29530))

        with Database(settings=settings) as db:
            board = BoardService(db, settings)
            ws_mgr = WorkspaceManager(db, settings)
            dispatcher = RpcDispatcher(db, board, ws_mgr, EventBus())

            def rpc(tool: str, /, **kwargs: Any) -> dict[str, Any]:
                return dispatcher.dispatch(tool, dispatcher.validate_arguments(tool, kwargs))

            run = rpc("run_create", mode="teamwork", title="Schema 11 Roundtrip", project_root=str(project))
            run_id = run["id"]

            # Write v1 draft_review + v2 frozen with all 4 structured contract fields
            db.save_task_packet(
                run_id,
                title="Draft v1",
                goal="Draft review",
                file_ownership={"coder_schema": ["src/contracts/order_schema.py"], "coder_api": ["src/api/orders.py"]},
                acceptance_criteria=["AC-1", "AC-2"],
                status="draft_review",
                locked_decisions=["Draft decision 1"],
                non_goals=["Draft non-goal 1"],
                shared_readonly_paths=["src/core/auth.py"],
                interface_contracts=[
                    {
                        "id": "ic_v1",
                        "kind": "module",
                        "title": "Schema v1",
                        "signature": "ORDER_COLUMNS",
                        "producer_step_key": "m1_schema",
                        "consumer_step_keys": ["m2_api"],
                        "contract_files": ["src/contracts/order_schema.py"],
                    }
                ],
            )
            db.save_task_packet(
                run_id,
                title="Frozen v2",
                goal="Frozen full Teamwork contract",
                file_ownership={"coder_schema": ["src/contracts/order_schema.py"], "coder_api": ["src/api/orders.py"]},
                acceptance_criteria=["AC-1", "AC-2"],
                status="frozen",
                locked_decisions=["UTF-8 BOM header", "2-decimal string amounts"],
                non_goals=["No cron scheduler"],
                shared_readonly_paths=["src/core/auth.py", "migrations/*.sql"],
                interface_contracts=[
                    {
                        "id": "ic_v2",
                        "kind": "python_module",
                        "title": "Schema v2",
                        "signature": "ORDER_COLUMNS = ('order_id', 'total_yuan')",
                        "producer_step_key": "m1_schema",
                        "consumer_step_keys": ["m2_api"],
                        "contract_files": ["src/contracts/order_schema.py"],
                    }
                ],
            )

            # Execute Wave 1 -> merge -> done (populates wave_handoff_pack, merge_equivalence, diff_archive, $manifest)
            prep1 = rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                create_workspace=True,
                copy_env=False,
                owner="coder_schema",
                task_name="coder_schema",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                step_key="m1_schema",
                step_kind="milestone",
                criteria=["AC-1"],
                instruction="Deliver schema",
            )
            _confirm_single_native(rpc, run_id, prep1)
            s1_id = prep1["step"]["id"]
            ws1_path = Path(prep1["workspace"]["path"])
            rpc("workflow_author_turn", run_id=run_id, step_id=s1_id, message_id=prep1["message_id"], phase="accept")
            (ws1_path / "src" / "contracts" / "order_schema.py").write_text(
                "ORDER_COLUMNS = ('order_id', 'total_yuan')\n", encoding="utf-8"
            )
            rpc(
                "workflow_author_turn",
                run_id=run_id,
                step_id=s1_id,
                message_id=prep1["message_id"],
                phase="submit",
                summary="Schema delivered",
            )
            _pass_candidate_via_rpc(
                rpc,
                tmp_path,
                run_id=run_id,
                step_id=s1_id,
                verifier="verifier_1",
                ws_path=ws1_path,
                criterion="AC-1",
                tag="s11_w1",
            )
            rpc("workspace_merge", workspace_id=prep1["workspace"]["id"])
            st1 = WorkflowService(db).get_step(s1_id)
            if st1["state"] != "done":
                rpc("workflow_step_advance", step_id=s1_id, action="complete", expected_revision=st1["revision"])

            # Dispatch Wave 2 step (populates upstream_handoff_digests + $manifest base_manifest)
            prep2 = rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                create_workspace=True,
                copy_env=False,
                owner="coder_api",
                task_name="coder_api",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                step_key="m2_api",
                step_kind="milestone",
                criteria=["AC-2"],
                dependencies=[s1_id],
                instruction="Deliver API",
            )
            _confirm_single_native(rpc, run_id, prep2)
            s2_id = prep2["step"]["id"]
            ws2_path = Path(prep2["workspace"]["path"])
            rpc("workflow_author_turn", run_id=run_id, step_id=s2_id, message_id=prep2["message_id"], phase="accept")
            (ws2_path / "src" / "api" / "orders.py").write_text("API_EXPORT_READY = True\n", encoding="utf-8")
            rpc(
                "workflow_author_turn",
                run_id=run_id,
                step_id=s2_id,
                message_id=prep2["message_id"],
                phase="submit",
                summary="API delivered",
            )
            _pass_candidate_via_rpc(
                rpc,
                tmp_path,
                run_id=run_id,
                step_id=s2_id,
                verifier="verifier_1",
                ws_path=ws2_path,
                criterion="AC-2",
                tag="s11_w2",
            )
            rpc("workspace_merge", workspace_id=prep2["workspace"]["id"])
            st2 = WorkflowService(db).get_step(s2_id)
            if st2["state"] != "done":
                rpc("workflow_step_advance", step_id=s2_id, action="complete", expected_revision=st2["revision"])

            # Final integration verification + closeout so run is completed (offline upgrade requires 0 active runs)
            req_fin = rpc(
                "workflow_prepare_dispatch",
                run_id=run_id,
                dispatch_action="request_final_verify",
                verifier="verifier_1",
                verifier_task_name="verifier_1",
                instruction="Whole-tree final integration review",
            )
            _confirm_single_native(rpc, run_id, req_fin)
            prep_fin = rpc(
                "workflow_verifier_turn",
                run_id=run_id,
                step_id=req_fin["step"]["id"],
                message_id=req_fin["message_id"],
                phase="prepare",
                scope="integrated",
                env_profile=_env_profile(),
                verification_commands=[
                    {
                        "id": "fin_all",
                        "argv": [sys.executable, "-c", "print('all ok')"],
                        "cwd": str(project),
                        "timeout_sec": 15,
                        "criteria": ["AC-1", "AC-2"],
                    }
                ],
            )
            rcpt_fin = tmp_path / "rcpt_s11_fin"
            collect_verify_receipt(Path(prep_fin["artifact"]["manifest_path"]), rcpt_fin)
            rpc(
                "workflow_verifier_turn",
                run_id=run_id,
                step_id=req_fin["step"]["id"],
                phase="record",
                artifact_id=prep_fin["artifact"]["id"],
                verdict="PASS",
                receipt_files=[str(rcpt_fin / "receipt.json")],
            )
            closed = rpc("workflow_closeout_run", run_id=run_id, summary="Completed teamwork waves before downgrade")
            assert closed["run"]["status"] == "completed"

            pkt_v1_before = db.get_task_packet(run_id, version=1)
            pkt_v2_before = db.get_task_packet(run_id, version=2)
            step1_before = WorkflowService(db).get_step(s1_id)
            step2_before = WorkflowService(db).get_step(s2_id)
            with db.read_connection() as conn:
                ref_count = conn.execute(
                    "SELECT COUNT(*) FROM workflow_steps WHERE instr(checkpoint_json, '\"$manifest\"') > 0"
                ).fetchone()[0]
                assert ref_count >= 2

        db_path = settings.db_path
        sub_env = dict(
            os.environ,
            PYTHONPATH=str(REPO_ROOT / "plugin" / "src"),
            PYTHONUTF8="1",
            CODEX_HOME=str(codex_home),
            TRI_ORCH_DATA_DIR=str(data_dir),
            TRI_ORCH_PORT=str(port),
        )

        # 1) Real CLI: scripts/upgrade.py downgrade --to-schema 10
        down_proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(UPGRADE_SCRIPT),
                "downgrade",
                "--data-dir",
                str(data_dir),
                "--port",
                str(port),
                "--to-schema",
                "10",
            ],
            cwd=tmp_path,
            env=sub_env,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )
        assert down_proc.returncode == 0, down_proc.stderr
        down_report = json.loads(down_proc.stdout)
        assert down_report["status"] == "downgraded_service_stopped"
        assert down_report["rows_rewritten"] > 0

        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn10:
            assert conn10.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 10
            assert conn10.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert conn10.execute("PRAGMA foreign_key_check").fetchall() == []
            assert (
                conn10.execute(
                    "SELECT COUNT(*) FROM workflow_steps WHERE instr(checkpoint_json, '$manifest') > 0"
                ).fetchone()[0]
                == 0
            )

        # 2) Upgrade back to Schema 11 and run offline compact via scripts/upgrade.py compact
        with Database(db_path, settings=settings) as upgraded_db:
            comp = upgraded_db.compact_manifests(budget_sec=None)
            assert comp["done"] is True
            assert upgraded_db.verify_compaction() == []

        compact_proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(UPGRADE_SCRIPT),
                "compact",
                "--data-dir",
                str(data_dir),
                "--port",
                str(port),
            ],
            cwd=tmp_path,
            env=sub_env,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )
        assert compact_proc.returncode == 0, compact_proc.stderr

        # 3) Verify Schema 11 PRAGMA quick_check == "ok" and 100% lossless round-trip of all new metadata
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn11:
            assert conn11.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 11
            assert conn11.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert conn11.execute("PRAGMA foreign_key_check").fetchall() == []

        with Database(db_path, settings=settings) as final_db:
            assert final_db.get_task_packet(run_id, version=1) == pkt_v1_before
            assert final_db.get_task_packet(run_id, version=2) == pkt_v2_before
            flow_after = WorkflowService(final_db)
            s1_after = flow_after.get_step(s1_id)
            s2_after = flow_after.get_step(s2_id)
            assert s1_after["checkpoint"]["wave_handoff_pack"] == step1_before["checkpoint"]["wave_handoff_pack"]
            assert s1_after["checkpoint"]["merge_equivalence"] == step1_before["checkpoint"]["merge_equivalence"]
            assert (
                s2_after["checkpoint"]["admission"]["upstream_handoff_digests"]
                == step2_before["checkpoint"]["admission"]["upstream_handoff_digests"]
            )
