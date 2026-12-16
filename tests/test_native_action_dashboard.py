"""Read-only M1 projections through the existing dashboard Node harness and HTTP API tests."""
from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from orchestrator.config import Settings
from orchestrator.daemon import create_app
from orchestrator.db import Database, SCHEMA_VERSION, runtime_schema_version
from test_dashboard_behavior import run_dashboard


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
    _git(repo_dir, "config", "user.email", "test@example.com")
    (repo_dir / "app.py").write_text("line1 = 'base'\nline2 = 'unchanged'\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _has_dict_key(value: Any, target_key: str) -> bool:
    if isinstance(value, dict):
        if target_key in value:
            return True
        return any(_has_dict_key(v, target_key) for v in value.values())
    if isinstance(value, list):
        return any(_has_dict_key(item, target_key) for item in value)
    return False


def test_native_transfer_summary_is_bounded_escaped_and_collapsed():
    run_dashboard(r'''(()=>{
      const native_actions={next_actions:[{source_type:'inbox',source_id:'msg-1',recipient:'<img>',action_type:'followup',source:{summary:'<script>alert(1)</script>'}}],needs_reconciliation:[{action_id:'act-1',source_type:'inbox',source_id:'msg-2',recipient:'author',status:'needs_reconciliation',revision:2}],needs_clarification:[{source_type:'human',source_id:'7',seq:7,reason:'ambiguous <target>'}],counts:{claimed:1,invoking:2,confirmed:4,failed:1,needs_reconciliation:1,cancelled:0},next_actions_count:3,needs_reconciliation_count:1,needs_clarification_count:1,limit:50,counts_complete:false,native_actions_has_more:true};
      applySnapshot({run:{id:'A',mode:'swarm',workflow_version:0},native_actions,workers:[]});
      state.loadState='ready';renderOverview();const html=el.overviewContent.innerHTML;
      assert.strictEqual(state.nativeActions,native_actions);
      for(const text of ['等待转交 ≥3','已转交 4','需核对 ≥1','待澄清 ≥1','领取中 1','调用中 2','转交失败 1','有更多记录','不代表宿主实时状态','不等于业务完成或独立验收','msg-1','act-1','ambiguous &lt;target&gt;','当前查询下界'])assert.ok(html.includes(text),text);
      assert.ok(html.includes('data-overview-detail="native-ledger"'));
      assert.ok(!/data-overview-detail="native-ledger"\s+open/.test(html));
      assert.ok(!html.includes('<img>'));assert.ok(!html.includes('<script>'));
      state.overviewExpanded.add('native-ledger');renderOverview();
      assert.ok(/data-overview-detail="native-ledger"\s+open/.test(el.overviewContent.innerHTML));
      assert.equal(requests.length,0);
      clearRunState();assert.equal(state.nativeActions,null);
      applySnapshot({run:{id:'old',mode:'swarm',workflow_version:0},workers:[]});state.loadState='ready';renderOverview();
      assert.ok(el.overviewContent.innerHTML.includes('转交投影未加载'));
      assert.ok(!el.overviewContent.innerHTML.includes('已转交 4'));
    })()''')


def test_native_transfer_event_refresh_is_run_scoped_and_read_only():
    run_dashboard(r'''(async()=>{
      state.selectedRunId='A';state.selectedProjectId='p';
      applySnapshot({run:{id:'A',project_id:'p',mode:'swarm'},workers:[]});state.loadState='ready';connectEventSource('A');
      const first=streams[0];assert.ok(first.events.native_action_updated);
      first.events.native_action_updated({data:JSON.stringify({run_id:'other'})});assert.equal(requests.length,0);
      first.events.native_action_updated({data:JSON.stringify({run_id:'A'})});assert.equal(requests.length,1);
      requests[0].resolve({run:{id:'A',project_id:'p',mode:'swarm'},native_actions:{next_actions:[],needs_reconciliation:[],needs_clarification:[],counts:{claimed:0,invoking:0,confirmed:8,failed:0,needs_reconciliation:0,cancelled:0},next_actions_count:0,needs_reconciliation_count:0,needs_clarification_count:0,limit:50,counts_complete:true,native_actions_has_more:false},workers:[]});
      await new Promise(setImmediate);assert.equal(state.nativeActions.counts.confirmed,8);
      const next=selectRun('B');first.events.native_action_updated({data:JSON.stringify({run_id:'A'})});assert.equal(requests.length,2);assert.equal(state.nativeActions,null);
      requests[1].resolve({run:{id:'B',project_id:'p',mode:'swarm'},workers:[]});await next;assert.equal(state.nativeActions,null);
    })()''')


def test_schema_version_stays_11(tmp_path: Path):
    assert SCHEMA_VERSION == 11
    settings = Settings(data_dir=tmp_path / "schema_data")
    db = Database.from_settings(settings)
    try:
        assert runtime_schema_version(db.db_path) == 11
    finally:
        db.close()


def test_workspace_diff_api_active_and_snapshot_merged_cleaned_b1(tmp_path: Path):
    project = tmp_path / "snap_proj"
    project.mkdir()
    (project / "app.py").write_text("line1\nline2\n", encoding="utf-8")
    (project / "old.py").write_text("remove_me\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "snap_data", port_range=(28600, 28620))

    async def scenario():
        app = create_app(settings, start_watchdog=False, manage_pid_file=False)
        async with app.router.lifespan_context(app):
            db = app.state.db
            ws_mgr = app.state.workspace_mgr
            run = db.create_run(mode="swarm", title="Snapshot Diff Archive B1", project_root=project)
            run_id = run["id"]
            db.connect().execute("UPDATE runs SET workflow_version=0 WHERE id=?", (run_id,))

            ws = ws_mgr.workspace_create(run_id, "coder_snap", copy_env=False)
            ws_id = ws["id"]
            ws_path = Path(ws["path"])
            (ws_path / "app.py").write_text("line1\nline2_edited\nline3_added\n", encoding="utf-8")
            (ws_path / "new_file.py").write_text("hello = 1\nworld = 2\n", encoding="utf-8")
            (ws_path / "old.py").unlink()

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                live_resp = await client.get(f"/api/workspaces/{ws_id}/diff")
                assert live_resp.status_code == 200, live_resp.text
                live = live_resp.json()
                assert live["archived"] is False
                assert live["archive_missing"] is False
                assert live["mode"] == "snapshot"
                assert live["status"] == "active"
                assert live["dirty"] is True
                assert set(live["files"]) == {"app.py", "new_file.py", "old.py"}
                assert live["status_files"] == live["file_statuses"]
                assert live["unmerged_count"] == 3
                assert "+line2_edited" in live["diff"]
                assert "+hello = 1" in live["diff"]
                assert "-remove_me" in live["diff"]

                merge_res = ws_mgr.workspace_merge(ws_id)
                assert merge_res["merged"] is True
                cleanup_res = ws_mgr.workspace_cleanup(ws_id)
                assert cleanup_res["status"] == "cleaned"
                assert not ws_path.exists()

                arch_resp = await client.get(f"/api/workspaces/{ws_id}/diff")
                assert arch_resp.status_code == 200, arch_resp.text
                arch = arch_resp.json()
                assert arch["workspace_id"] == ws_id
                assert arch["mode"] == "snapshot"
                assert arch["status"] == "cleaned"
                assert arch["archived"] is True
                assert arch["archive_missing"] is False
                assert arch["source"] == "merge"
                assert arch["archive_source"] == "merge"
                assert isinstance(arch["captured_at"], (int, float)) and arch["captured_at"] > 0
                assert arch["dirty"] is False
                assert arch["unmerged_count"] == 0
                assert arch["total_files"] == 3
                assert set(arch["files"]) == {"app.py", "new_file.py", "old.py"}
                assert arch["status_files"] == arch["file_statuses"]
                assert {item["path"]: item["status"] for item in arch["file_statuses"]} == {
                    "app.py": "M",
                    "new_file.py": "A",
                    "old.py": "D",
                }
                assert arch["added_lines"] == 4
                assert arch["deleted_lines"] == 2
                assert arch["truncated"] is False
                assert arch["file_statuses_truncated"] is False
                assert arch["diff"]
                assert arch["diff_bytes"] == len(arch["diff"].encode("utf-8"))
                assert "+line2_edited" in arch["diff"]
                assert "+hello = 1" in arch["diff"]
                assert "-remove_me" in arch["diff"]

                # Snapshot workspace listing and light DB reads must strip diff_archive.
                snap_resp = await client.get(f"/api/runs/{run_id}/snapshot")
                assert snap_resp.status_code == 200, snap_resp.text
                snap = snap_resp.json()
                assert not _has_dict_key(snap["workspaces"], "diff_archive")
                assert not _has_dict_key(snap["workspaces"], "snapshot_manifest")
                light_ws = db.list_workspaces(run_id=run_id, include_files=False)
                assert not _has_dict_key(light_ws, "diff_archive")

    asyncio.run(scenario())


def test_workspace_diff_api_git_clone_merged_cleaned_b2(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "git_proj")
    settings = Settings(data_dir=tmp_path / "git_data", port_range=(28621, 28640))

    async def scenario():
        app = create_app(settings, start_watchdog=False, manage_pid_file=False)
        async with app.router.lifespan_context(app):
            db = app.state.db
            ws_mgr = app.state.workspace_mgr
            run = db.create_run(mode="swarm", title="Git Clone Diff Archive B2", project_root=repo)
            run_id = run["id"]
            db.connect().execute("UPDATE runs SET workflow_version=0 WHERE id=?", (run_id,))

            ws = ws_mgr.workspace_create(run_id, "coder_git", copy_env=False, dep_mode="none")
            ws_id = ws["id"]
            ws_path = Path(ws["path"])
            base_commit = ws["base_commit"]
            assert base_commit

            (ws_path / "app.py").write_text(
                "line1 = 'updated'\nline2 = 'unchanged'\nline3 = 'extra'\n",
                encoding="utf-8",
            )
            (ws_path / "feature.py").write_text("FEATURE = True\n", encoding="utf-8")
            _git(ws_path, "add", ".")
            _git(ws_path, "commit", "-m", "feat: update app and add feature")
            source_commit = _git(ws_path, "rev-parse", "HEAD")

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                live_resp = await client.get(f"/api/workspaces/{ws_id}/diff")
                assert live_resp.status_code == 200, live_resp.text
                live = live_resp.json()
                assert live["archived"] is False
                assert live["archive_missing"] is False
                assert live["mode"] == "git_clone"
                assert live["commits_ahead"] == 1
                assert set(live["files"]) == {"app.py", "feature.py"}
                assert "+line1 = 'updated'" in live["diff"]

                merge_res = ws_mgr.workspace_merge(ws_id)
                assert merge_res["merged"] is True
                cleanup_res = ws_mgr.workspace_cleanup(ws_id)
                assert cleanup_res["status"] == "cleaned"
                assert not ws_path.exists()

                arch_resp = await client.get(f"/api/workspaces/{ws_id}/diff")
                assert arch_resp.status_code == 200, arch_resp.text
                arch = arch_resp.json()
                assert arch["workspace_id"] == ws_id
                assert arch["mode"] == "git_clone"
                assert arch["status"] == "cleaned"
                assert arch["archived"] is True
                assert arch["archive_missing"] is False
                assert arch["source"] == "merge"
                assert arch["archive_source"] == "merge"
                assert isinstance(arch["captured_at"], (int, float)) and arch["captured_at"] > 0
                assert arch["dirty"] is False
                assert arch["unmerged_count"] == 0
                assert arch["base_commit"] == base_commit
                assert arch["merged_commit"] == source_commit
                assert isinstance(arch["merged_target_commit"], str) and len(arch["merged_target_commit"]) >= 7
                assert arch["commits_ahead"] == 1
                assert arch["total_files"] == 2
                assert set(arch["files"]) == {"app.py", "feature.py"}
                assert arch["status_files"] == arch["file_statuses"]
                assert {item["path"]: item["status"] for item in arch["file_statuses"]} == {
                    "app.py": "M",
                    "feature.py": "A",
                }
                assert arch["added_lines"] == 3
                assert arch["deleted_lines"] == 1
                assert arch["truncated"] is False
                assert arch["diff"]
                assert arch["diff_bytes"] == len(arch["diff"].encode("utf-8"))
                assert "+line1 = 'updated'" in arch["diff"]
                assert "+FEATURE = True" in arch["diff"]

    asyncio.run(scenario())


def test_workspace_diff_api_historical_cleaned_missing_archive_b4(tmp_path: Path):
    project = tmp_path / "hist_proj"
    project.mkdir()
    settings = Settings(data_dir=tmp_path / "hist_data", port_range=(28641, 28655))

    async def scenario():
        app = create_app(settings, start_watchdog=False, manage_pid_file=False)
        async with app.router.lifespan_context(app):
            db = app.state.db
            run = db.create_run(mode="swarm", title="Historical Cleaned B4", project_root=project)
            run_id = run["id"]

            ws_snap = db.create_workspace(
                run_id,
                "legacy_snap",
                path=tmp_path / "missing_snap_ws",
                mode="snapshot",
                status="cleaned",
                snapshot_manifest={"files": {"legacy.py": "a" * 64}},
            )
            ws_git = db.create_workspace(
                run_id,
                "legacy_git",
                path=tmp_path / "missing_git_ws",
                mode="git_clone",
                status="merged",
                branch_name="swarm/old/legacy_git",
                base_commit="1" * 40,
                snapshot_manifest={},
            )

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                for ws, expected_status in ((ws_snap, "cleaned"), (ws_git, "merged")):
                    resp = await client.get(f"/api/workspaces/{ws['id']}/diff")
                    assert resp.status_code == 200, resp.text
                    body = resp.json()
                    assert body["workspace_id"] == ws["id"]
                    assert body["status"] == expected_status
                    assert body["archived"] is False
                    assert body["archive_missing"] is True
                    assert body["files"] == []
                    assert body["file_statuses"] == []
                    assert body["status_files"] == []
                    assert body["diff"] == ""
                    assert body["dirty"] is False
                    assert body["commits_ahead"] == 0
                    assert body["added_lines"] == 0
                    assert body["deleted_lines"] == 0
                    assert body["total_files"] == 0
                    assert body["unmerged_count"] == 0
                    assert "source" not in body
                    assert "archive_source" not in body

    asyncio.run(scenario())


def test_human_message_states_full_matrix_and_compact_guard_b5(tmp_path: Path):
    project = tmp_path / "human_proj"
    project.mkdir()
    (project / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "human_data", port_range=(28656, 28680))

    async def scenario():
        app = create_app(settings, start_watchdog=False, manage_pid_file=False)
        async with app.router.lifespan_context(app):
            db = app.state.db
            board = app.state.board
            ws_mgr = app.state.workspace_mgr

            run = db.create_run(mode="swarm", title="Human States Matrix B5", project_root=project)
            run_id = run["id"]

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                # Fast path: no human messages yet -> empty dict.
                empty_snap = await client.get(f"/api/runs/{run_id}/snapshot")
                assert empty_snap.status_code == 200
                assert empty_snap.json()["human_message_states"] == {}

                worker_names = (
                    "w_relay",
                    "w_claimed",
                    "w_invoking",
                    "w_reconcile",
                    "w_expired",
                    "w_delivered",
                    "w_fail_unacked",
                    "w_fail_acked",
                )
                for wname in worker_names:
                    board.worker_register(run_id, wname, "swarm_worker", agent_id=f"/root/{wname}")

                ws = ws_mgr.workspace_create(run_id, "w_relay", copy_env=False)

                async def post_human(body_md: str, mentions: list[str] | None = None) -> int:
                    payload: dict[str, Any] = {"body_md": body_md, "channel": "human"}
                    if mentions is not None:
                        payload["mentions"] = mentions
                    resp = await client.post(f"/api/runs/{run_id}/human-message", json=payload)
                    assert resp.status_code == 200, resp.text
                    return int(resp.json()["seq"])

                async def rpc(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
                    resp = await client.post("/api/rpc", json={"tool": tool, "arguments": arguments})
                    assert resp.status_code == 200, resp.text
                    body = resp.json()
                    return body.get("result", body)

                async def claim_human(seq: int, recipient: str) -> dict[str, Any]:
                    status = await rpc("board_status", {"run_id": run_id})
                    matches = [
                        item
                        for item in status["native_actions"]["next_actions"]
                        if item["source_type"] == "human"
                        and str(item["source_id"]) == str(seq)
                        and item["recipient"] == recipient
                    ]
                    assert len(matches) == 1, f"Expected pending next_action for seq={seq}, got {matches}"
                    item = matches[0]
                    return await rpc(
                        "native_action_update",
                        {
                            "action": "claim",
                            "run_id": run_id,
                            "source_type": "human",
                            "source_id": str(seq),
                            "recipient": recipient,
                            "action_type": "send_message",
                            "source_digest": item["source_digest"],
                        },
                    )

                async def begin_action(act: dict[str, Any]) -> dict[str, Any]:
                    return await rpc(
                        "native_action_update",
                        {
                            "action": "begin",
                            "action_id": act["action_id"],
                            "expected_revision": act["revision"],
                            "claim_token": act["claim_token"],
                        },
                    )

                async def record_action(
                    act: dict[str, Any], *, outcome: str, evidence_ref: str, result: str
                ) -> dict[str, Any]:
                    return await rpc(
                        "native_action_update",
                        {
                            "action": "record",
                            "action_id": act["action_id"],
                            "expected_revision": act["revision"],
                            "claim_token": act["claim_token"],
                            "outcome": outcome,
                            "evidence_ref": evidence_ref,
                            "evidence_digest": _sha256_hex(f"{evidence_ref}:{result}"),
                            "result": result,
                        },
                    )

                # 1. pending_relay (single bound worker mention, unclaimed)
                seq_relay = await post_human("Relay instruction to w_relay", ["w_relay"])

                # 2. pending_coordinator (sent to coordinator / needs clarification)
                seq_coord = await post_human("Coordinator please reprioritize", [])

                # 3a. in_flight (claimed with active lease)
                seq_claimed = await post_human("Claimed message", ["w_claimed"])
                act_claimed = await claim_human(seq_claimed, "w_claimed")

                # 3b. in_flight (invoking with active lease)
                seq_invoking = await post_human("Invoking message", ["w_invoking"])
                act_invoking = await begin_action(await claim_human(seq_invoking, "w_invoking"))

                # 4a. needs_reconciliation (explicit needs_reconciliation via unknown outcome)
                seq_reconcile = await post_human("Unknown outcome message", ["w_reconcile"])
                act_reconcile = await record_action(
                    await begin_action(await claim_human(seq_reconcile, "w_reconcile")),
                    outcome="unknown",
                    evidence_ref="evt:unknown-1",
                    result="Host transport timed out",
                )
                assert act_reconcile["status"] == "needs_reconciliation"

                # 4b. needs_reconciliation (expired claimed/invoking lease still marked invoking in DB)
                seq_expired = await post_human("Expired lease message", ["w_expired"])
                act_expired = await begin_action(await claim_human(seq_expired, "w_expired"))

                # 5. delivered (confirmed)
                seq_delivered = await post_human("Deliver to w_delivered", ["w_delivered"])
                act_delivered = await record_action(
                    await begin_action(await claim_human(seq_delivered, "w_delivered")),
                    outcome="confirmed",
                    evidence_ref="evt:ok-1",
                    result="Delivered via native send_message",
                )
                assert act_delivered["status"] == "confirmed"

                # 6. handled (cancelled + dismiss_clarification with preserved summary detail)
                seq_handled = await post_human("Coordinator handle directly", [])
                act_handled = await rpc(
                    "native_action_update",
                    {
                        "action": "dismiss_clarification",
                        "run_id": run_id,
                        "source_id": str(seq_handled),
                        "reason": "Coordinator absorbed request into step 2 plan",
                    },
                )
                assert act_handled["status"] == "cancelled"
                assert act_handled["action_type"] == "dismiss_clarification"

                # 7a. failed (unacked)
                seq_fail_unacked = await post_human("Fail unacked", ["w_fail_unacked"])
                act_fail_unacked = await record_action(
                    await begin_action(await claim_human(seq_fail_unacked, "w_fail_unacked")),
                    outcome="failed",
                    evidence_ref="evt:fail-unacked",
                    result="Target channel closed",
                )
                assert act_fail_unacked["status"] == "failed"

                # 7b. failed (acked via ack_failure)
                seq_fail_acked = await post_human("Fail acked", ["w_fail_acked"])
                act_fail_acked = await record_action(
                    await begin_action(await claim_human(seq_fail_acked, "w_fail_acked")),
                    outcome="failed",
                    evidence_ref="evt:fail-acked",
                    result="Subagent crashed",
                )
                act_fail_acked = await rpc(
                    "native_action_update",
                    {
                        "action": "ack_failure",
                        "run_id": run_id,
                        "action_id": act_fail_acked["action_id"],
                        "expected_revision": act_fail_acked["revision"],
                        "reason": "Reassigned to replacement worker",
                    },
                )

                # Expire act_expired's lease AFTER all native_action_update calls (which run expire()),
                # so the DB row stays status='invoking' with lease_expires_at < now on read.
                with db.transaction() as conn:
                    conn.execute(
                        "UPDATE native_actions SET lease_expires_at = ? WHERE action_id = ?",
                        (time.time() - 60.0, act_expired["action_id"]),
                    )

                # Verify /api/runs/{run_id}/snapshot exposes all 7 active-run states accurately.
                snap_resp = await client.get(f"/api/runs/{run_id}/snapshot")
                assert snap_resp.status_code == 200, snap_resp.text
                hms = snap_resp.json()["human_message_states"]

                expected_keys = {
                    str(seq)
                    for seq in (
                        seq_relay,
                        seq_coord,
                        seq_claimed,
                        seq_invoking,
                        seq_reconcile,
                        seq_expired,
                        seq_delivered,
                        seq_handled,
                        seq_fail_unacked,
                        seq_fail_acked,
                    )
                }
                assert set(hms.keys()) == expected_keys

                for entry in hms.values():
                    assert {
                        "state",
                        "target",
                        "detail",
                        "acked",
                        "error",
                        "action_id",
                        "action_status",
                        "updated_at",
                    } == set(entry.keys())

                assert hms[str(seq_relay)]["state"] == "pending_relay"
                assert hms[str(seq_relay)]["target"] == "w_relay"
                assert hms[str(seq_relay)]["action_id"] is None

                assert hms[str(seq_coord)]["state"] == "pending_coordinator"
                assert hms[str(seq_coord)]["target"] is None
                assert hms[str(seq_coord)]["action_id"] is None

                assert hms[str(seq_claimed)]["state"] == "in_flight"
                assert hms[str(seq_claimed)]["target"] == "w_claimed"
                assert hms[str(seq_claimed)]["action_id"] == act_claimed["action_id"]
                assert hms[str(seq_claimed)]["action_status"] == "claimed"

                assert hms[str(seq_invoking)]["state"] == "in_flight"
                assert hms[str(seq_invoking)]["target"] == "w_invoking"
                assert hms[str(seq_invoking)]["action_id"] == act_invoking["action_id"]
                assert hms[str(seq_invoking)]["action_status"] == "invoking"

                assert hms[str(seq_reconcile)]["state"] == "needs_reconciliation"
                assert hms[str(seq_reconcile)]["target"] == "w_reconcile"
                assert hms[str(seq_reconcile)]["action_status"] == "needs_reconciliation"
                assert "Host transport timed out" in hms[str(seq_reconcile)]["detail"]

                assert hms[str(seq_expired)]["state"] == "needs_reconciliation"
                assert hms[str(seq_expired)]["target"] == "w_expired"
                assert hms[str(seq_expired)]["action_id"] == act_expired["action_id"]
                assert hms[str(seq_expired)]["action_status"] == "invoking"
                assert hms[str(seq_expired)]["detail"]

                assert hms[str(seq_delivered)]["state"] == "delivered"
                assert hms[str(seq_delivered)]["target"] == "w_delivered"
                assert hms[str(seq_delivered)]["action_status"] == "confirmed"
                assert hms[str(seq_delivered)]["detail"] == "Delivered via native send_message"
                assert hms[str(seq_delivered)]["acked"] is False
                assert hms[str(seq_delivered)]["error"] is None

                assert hms[str(seq_handled)]["state"] == "handled"
                assert hms[str(seq_handled)]["target"] is None
                assert hms[str(seq_handled)]["action_status"] == "cancelled"
                assert hms[str(seq_handled)]["detail"] == "Coordinator absorbed request into step 2 plan"

                assert hms[str(seq_fail_unacked)]["state"] == "failed"
                assert hms[str(seq_fail_unacked)]["target"] == "w_fail_unacked"
                assert hms[str(seq_fail_unacked)]["acked"] is False
                assert hms[str(seq_fail_unacked)]["error"] == "Target channel closed"
                assert "Target channel closed" in hms[str(seq_fail_unacked)]["detail"]

                assert hms[str(seq_fail_acked)]["state"] == "failed"
                assert hms[str(seq_fail_acked)]["target"] == "w_fail_acked"
                assert hms[str(seq_fail_acked)]["acked"] is True
                assert hms[str(seq_fail_acked)]["error"] == "Subagent crashed"
                assert "Subagent crashed" in hms[str(seq_fail_acked)]["detail"]
                assert "Reassigned to replacement worker" in hms[str(seq_fail_acked)]["detail"]

                # MCP compact payload guard: board_status(compact=True) excludes human_message_states
                # AND diff_archive, and storing a large diff_archive does NOT grow its serialized payload.
                full_status = await rpc("board_status", {"run_id": run_id})
                compact_before = await rpc("board_status", {"run_id": run_id, "compact": True})
                compact_ws_before = await rpc(
                    "board_status", {"run_id": run_id, "compact": True, "include_workspaces": True}
                )
                assert "human_message_states" not in full_status
                assert "human_message_states" not in compact_before
                assert not _has_dict_key(compact_before, "human_message_states")
                assert not _has_dict_key(compact_before, "diff_archive")
                assert not _has_dict_key(compact_ws_before, "diff_archive")
                assert "workspaces" not in compact_before
                for forbidden_top in (
                    "next_actions",
                    "next_action_groups",
                    "needs_reconciliation",
                    "needs_clarification",
                    "native_action_groups",
                    "counts",
                ):
                    assert forbidden_top not in compact_before

                compact_before_bytes = len(
                    json.dumps(compact_before, sort_keys=True, ensure_ascii=False).encode("utf-8")
                )
                compact_ws_before_bytes = len(
                    json.dumps(compact_ws_before, sort_keys=True, ensure_ascii=False).encode("utf-8")
                )

                sentinel_diff = ("+DIFF_ARCHIVE_SENTINEL_LINE\n" * 2500)
                full_ws = db.get_workspace(ws["id"])
                assert full_ws is not None
                db.update_workspace(
                    ws["id"],
                    snapshot_manifest={
                        **(full_ws.get("snapshot_manifest") or {}),
                        "diff_archive": {
                            "version": 1,
                            "source": "merge",
                            "captured_at": time.time(),
                            "mode": "snapshot",
                            "base_commit": None,
                            "merged_commit": None,
                            "merged_target_commit": None,
                            "commits_ahead": 0,
                            "total_files": 1,
                            "file_statuses": [{"path": "main.py", "status": "M"}],
                            "file_statuses_truncated": False,
                            "added_lines": 2500,
                            "deleted_lines": 0,
                            "diff": sentinel_diff,
                            "truncated": False,
                            "diff_bytes": len(sentinel_diff.encode("utf-8")),
                        },
                    },
                )

                compact_after = await rpc("board_status", {"run_id": run_id, "compact": True})
                compact_ws_after = await rpc(
                    "board_status", {"run_id": run_id, "compact": True, "include_workspaces": True}
                )
                compact_after_json = json.dumps(compact_after, sort_keys=True, ensure_ascii=False)
                compact_ws_after_json = json.dumps(compact_ws_after, sort_keys=True, ensure_ascii=False)
                assert set(compact_after.keys()) == set(compact_before.keys())
                assert set(compact_ws_after.keys()) == set(compact_ws_before.keys())
                assert not _has_dict_key(compact_after, "diff_archive")
                assert not _has_dict_key(compact_after, "human_message_states")
                assert not _has_dict_key(compact_ws_after, "diff_archive")
                assert not _has_dict_key(compact_ws_after, "snapshot_manifest")
                assert "DIFF_ARCHIVE_SENTINEL_LINE" not in compact_after_json
                assert "DIFF_ARCHIVE_SENTINEL_LINE" not in compact_ws_after_json
                assert len(compact_after_json.encode("utf-8")) == compact_before_bytes
                assert abs(len(compact_ws_after_json.encode("utf-8")) - compact_ws_before_bytes) <= 16

                # 8. unhandled_ended (run transitioned to archived / failed / completed with unsettled messages)
                for ended_status in ("archived", "failed", "completed"):
                    with db.transaction() as conn:
                        conn.execute(
                            "UPDATE runs SET status = ? WHERE id = ?",
                            (ended_status, run_id),
                        )
                    ended_snap = await client.get(f"/api/runs/{run_id}/snapshot")
                    assert ended_snap.status_code == 200, ended_snap.text
                    ended_hms = ended_snap.json()["human_message_states"]

                    assert ended_hms[str(seq_relay)]["state"] == "unhandled_ended"
                    assert ended_hms[str(seq_relay)]["target"] == "w_relay"
                    assert ended_hms[str(seq_relay)]["action_id"] is None

                    assert ended_hms[str(seq_coord)]["state"] == "unhandled_ended"
                    assert ended_hms[str(seq_coord)]["target"] is None
                    assert ended_hms[str(seq_coord)]["action_id"] is None

                    # Settled human messages keep their objective terminal states after run close.
                    assert ended_hms[str(seq_delivered)]["state"] == "delivered"
                    assert ended_hms[str(seq_handled)]["state"] == "handled"
                    assert ended_hms[str(seq_fail_unacked)]["state"] == "failed"
                    assert ended_hms[str(seq_fail_acked)]["state"] == "failed"

    asyncio.run(scenario())

