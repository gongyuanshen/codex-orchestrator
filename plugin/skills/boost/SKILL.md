---
name: boost
description: "Use $boost for single-goal fixes/perf via 4-step fastpath: boost_begin, Red-to-Green fix, verify + challenge, equivalence closeout."
metadata:
  short-description: "4-step fastpath: verify + challenge"
---

# `$boost` — 4-step single-goal fastpath

Use [Route A](../route-a-workflow.md) (`workflow5`). Execute → Independent challenge → Original-author repair → Final re-verification. **Forbidden**: NEVER open `#backend`/`#ui` channels or post social chatter.

### 1. Step 1/4 — `boost_begin`

`workflow_prepare_dispatch(dispatch_action="boost_begin", project_root, title, goal, file_ownership, acceptance_criteria, execution_kind="coordinator_local"|"native", message_key, session_id)` (idempotent `(session_id, message_key)`; `bakeoff_variants=["coder-a", "coder-b"]` for A/B).

### 2. Route Complexity: Solo vs Delegation

Step 2/4 — Optional Red-to-Green (`expectation="fail_before_fix"` records `repro_baseline`) + minimal fix. Use `investigator` for substantive unknowns (actual callers, shared state, reproduction, independent work); known local fixes need no extra author. Post `route_decision` (`msg_type="info"`): packet version, grounds, boundary.

- **Solo**: `boost_begin(execution_kind="coordinator_local")` enters `implementing` ([local](../reference/local-steps.md): `accept_local` bundles `workflow_step_save(execution_kind="coordinator_local")` + `agent_id=step["owner_agent_id"]`); edit/test, `submit_local_for_verify`. Revise: `local_revision_boundary → task_packet_save → fresh local_revision_boundary → workflow_step_save`.
- **Delegation**: `boost_begin(execution_kind="native")` or `workflow_prepare_dispatch(dispatch_action="dispatch", create_workspace=True, ...)` → `spawn_agent` (omit `model` and `reasoning_effort`) → `native_action_record_call`.
- **Pure investigation**: Solo report contract (`investigator` stays read-only; report also uses `coordinator_local` on approved report scope for independent `verifier`; no invented code edits, workspace, or merge).

Judge by actual defects, unplanned human rescue and empty waits, not subagent count.

### 3. Step 3/4 — Verify & Challenge

`verifier` calls `workflow_verifier_turn(phase="prepare")` (absolute `cwd`), runs `verify_argv_template` (`tri-orchestrator-verify`) + `challenge_argv_template` (`tri-orchestrator-challenge` 2–3 slices), and passes `receipt_files` + `challenge_report_file` to `phase="record"`. Open `critical`/`high` findings block `PASS` (`409`) unless fixed or refuted via `dismissed_finding_ids`.

### 4. Same-Thread Rework Loop

- **Solo Path**: `start_rework` needs `owner_agent_id` + nonblank evidence in `coordinator_local_boundaries`; coordinator fixes locally (no coder thread exists).
- **Delegation Path**: `start_rework` → `followup_task` (exact original `coder` thread) → `native_action_record_call` → `request_verify` (same original `verifier`).

### 5. Merge, Cleanup & Close

Step 4/4 — Preview (`dirty_main_repo=true` blocks merge despite `has_conflicts=false`), then `workspace_merge(workspace_id, complete_step=True)` (`discard_bakeoff_peers=True` on bake-off). Clean single-workspace `single_workspace_equivalence_proof` skips `request_final_verify` to `workflow_closeout_run(run_id)`; drift/dirty repo or multi-workspace (retaining original author workspaces) runs `request_final_verify` (`scope="integrated"`). After all checks, `workflow_closeout_run` runs `workspace_cleanup`; report leftovers.
