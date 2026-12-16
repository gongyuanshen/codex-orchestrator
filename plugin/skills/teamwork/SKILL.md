---
name: teamwork
description: "Wave-pipelined multi-agent workflow ($teamwork) with frozen interface_contracts, shared_readonly_paths, draft_review plan_gate, prepare_wave batch dispatch, and wave_handoff_pack auto-injection."
metadata:
  short-description: "Contract freeze -> Wave pipeline -> Auto handoff -> Final verify"
---

# `$teamwork` — contract freeze, readonly guards & wave pipeline

Use [Route A](../route-a-workflow.md) (`workflow5`). Dashboard: `http://127.0.0.1:18790`.

Waves use `step_kind="milestone"` (`options`) with `criteria`/`dependencies`, sharing the milestone's existing attempt counter. Single-session `$teamwork` defaults `handoff_required=False` (no self `handoff`/`ack_handoff`) and auto-injects `wave_handoff_pack` as `upstream_handoffs` after `workspace_merge`; pass `handoff_required=True` only for multi-coordinator transfers confirmed by the intended recipient ([admission](../reference/admission-and-handoff.md)).

### Step 0: Flags & run

Parse `[skip-interview]`; `run_list(status="active", mode="teamwork")`, else `run_create(mode="teamwork", ..., metadata={"skip_interview": <bool>})`.

### Step 1: Clarify requirements (inline, unless `[skip-interview]`)

Clarify in the main conversation: ask ONE high-leverage question per round (2–4 options + default), keep verbatim constraints, and capture `locked_decisions`, `non_goals`, `shared_readonly_paths`, `interface_contracts`. Use `interviewer` only if the user explicitly asks.

### Step 2: Contract & wave plan (`planner` + `plan_gate`)

Spawn `planner` (`fork_turns="none"`; omit `model` and `reasoning_effort`) for non-trivial splits. Save `task_packet_save` with exclusive `file_ownership`, `acceptance_criteria`, `locked_decisions`, `non_goals`, `shared_readonly_paths`, `interface_contracts` (`producer_step_key` → `consumer_step_keys`, `contract_files`), and `status`:
- Without `[skip-interview]` when architectural forks need confirmation (`plan_gate`): save `status="draft_review"` (blocks dispatch), confirm, then save `status="frozen"`.
- With `[skip-interview]` or clear specs: save `status="frozen"`.
Check `plan_readiness` for zero `readonly_path_conflict` and `unmet_interface_producer_dependency`.

### Step 3: Wave batch dispatch (`prepare_wave` / `coder`)

Call `workflow_prepare_dispatch(run_id, dispatch_action="prepare_wave", wave_items=[...])` (checks wave ownership, `shared_readonly_paths`, and merged upstream waves; serially checks out workspaces; injects `upstream_handoffs`; returns `group_id` `spawn_plan`) → parallel `spawn_agent` (omit `model` and `reasoning_effort`) → `tool_advanced(tool="native_action_update", arguments={"action": "record_group", ...})` (single slice: `dispatch_action="dispatch"` + `native_action_record_call`).

### Step 4: Two-stage verification (`verifier`)

Run `workflow_verifier_turn` (absolute `cwd`; `{"criterion", "status"}`-only `criteria_results`; `tri-orchestrator-challenge` on `complexity="high"`), reusing frozen `verifier` via `followup_task`.

### Step 5: Same-thread rework

On `VERDICT: FAIL`: `workflow_prepare_dispatch(dispatch_action="start_rework")` → `followup_task` on owning `coder` → re-verify with same `verifier`.

### Step 6: Wave merge, `wave_handoff_pack` & closeout

For each admitted milestone / wave, merge before dispatching dependent waves:
1. Candidate PASS → `workspace_merge_preview` (`dirty_main_repo=true` blocks merge despite `has_conflicts=false`; `shared_readonly_paths` edits fail `409`) → `workspace_merge(workspace_id, strategy="merge", complete_step=True)` sequentially.
2. Completion auto-emits `wave_handoff_pack` (commit/digest, changed files, `interface_contracts` & `contract_files` SHA-256; old per-step runs record `workflow_verifier_turn(scope="integrated")`).
3. Single-session (`handoff_required=False`) skips manual self-handoff; multi-coordinator (`handoff_required=True`) runs `action="handoff"` → intended recipient `action="ack_handoff"` (`handoff_digest`).
4. Only then admit the next dependent milestone / Wave 2 via `prepare_wave` (receiving `upstream_handoffs`), retaining original author workspaces.

After all milestones merge, `request_final_verify` runs whole-tree `scope="integrated"` verification, then `workflow_closeout_run(run_id)` runs guarded `workspace_cleanup`; report leftovers.
