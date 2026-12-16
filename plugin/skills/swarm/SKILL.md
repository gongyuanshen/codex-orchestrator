---
name: swarm
description: "Concurrent multi-worker swarm coordination ($swarm) using tri-orchestrator SQLite #seq message board, domain channels (main/#backend/#ui/#verify), isolated .swarm-workspaces clones, anti-context-explosion short-pointer replies, incremental board_read(since_seq), and heartbeat stall recovery. Use for large multi-stream interactive parallel work with peer handoffs and live dashboard observability."
metadata:
  short-description: "Concurrent #seq board swarm with isolation & stall recovery"
---

# `$swarm` — `#seq` board swarm with isolated workers

Load [the shared Route A contract](../route-a-workflow.md) (`workflow5` normal path, hard/subagent rules, polling, workspaces). Dashboard: `http://127.0.0.1:18790`.

Every `task/rework/review/result` binds `step_id=step["id"]` to the step's owner/verifier and attempt (`workflow_prepare_dispatch`). Workers make at most one `inbox_wait` per worker turn (20000ms default, 25000ms max). Use one grouped wake for `board_status.next_action_groups` ([transfers-and-recovery](../reference/transfers-and-recovery.md)); handle controls first, no notice-only wakeups.

### 1. Run, plan & channels

`run_list(status="active", mode="swarm")`, else `run_create(mode="swarm", ...)`. For non-trivial splits spawn `planner` (`fork_turns="none"`, omit `model` and `reasoning_effort` to inherit parent); freeze `task_packet_save` with mutually exclusive ownership; open channels via `board_post` (`main`, `#backend`, `#ui`, `#verify`).

### 2. Isolated workers

Pair each logical verifier name and native task name through final review. Shared verifier: `workflow_prepare_dispatch(create_workspace=True, task_name="backend_1", owner="backend-1", verifier="verifier", verifier_task_name="verifier_1", dispatch_action="dispatch", ...)` → `spawn_agent` (`fork_turns="all"` when warm; omit `model` and `reasoning_effort` per [reasoning-effort](../reference/reasoning-effort.md)) → `native_action_record_call`. Per-slice verifiers use distinct pairs and reuse a non-author pair at final review.

### 3. Anti-context-explosion (CRITICAL)

Never paste diffs/logs into replies. Submit via `workflow_author_turn(phase="submit", summary=..., body_md=..., post_board_note=True)` (standalone `board_post(channel="#backend", msg_type="diff"|"test"|"handoff", mentions=["verifier"])` only for peer handoffs/blockers) and return ONLY a 1-line pointer: `已完成：<任务>，详见 #14 (@verifier)` or `阻塞：<原因>，详见 #15 (@coordinator)`.

### 4. Incremental `#seq` loop & stall recovery

1. Between `wait_agent(timeout_ms=30000)` waits: use `controls_only=True` for control checks, or `board_status(run_id, reader_name="coordinator", compact=True)` (surfaces pause, rework, exit and verify shifts without new messages); call `board_read(run_id, since_seq=last_seq, reader_name="coordinator", advance_cursor=True)` only when `latest_seq > last_seq` ([human-control](../reference/human-control.md)).
2. **Stall & Silent-Exit Recovery**: check `workspace_diff(include_review=True)` and `board_read`; get an actual native observation via `list_agents`/`wait_agent` (a heartbeat timeout is not evidence of death); wake an idle original worker on the SAME thread via `followup_task` (`send_message` if running), preserving identity and rework budget.

### 5. Cross-verification, sequential merge & close

1. On the first `#verify` handoff, spawn the verifier (`task_name="verifier_1"`, `fork_turns="none"`, omit `model` and `reasoning_effort`; `workflow_verifier_turn` prepare with absolute `cwd` → verify → record with `{"criterion", "status"}`-only `criteria_results`) and reuse via `followup_task`.
2. On `VERDICT: FAIL`, route rework to the owning `swarm_worker` thread via `followup_task`.
3. Run parallel `workspace_diff(workspace_id, include_review=True)`: distinguish `has_conflicts=false` from `dirty_main_repo=true` (blocked until main repo is clean), then `workspace_merge(workspace_id, strategy="merge", complete_step=True)` sequentially.
4. Integrated gate: ensure merged steps are `complete`, run `workflow_prepare_dispatch(dispatch_action="request_final_verify", verifier="verifier", verifier_task_name="verifier_1")` for one whole-tree `scope="integrated"` review (or per-step `scope="integrated"`), then `workflow_closeout_run(run_id)`; report leftovers.
