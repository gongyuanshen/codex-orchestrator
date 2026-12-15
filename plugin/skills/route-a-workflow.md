# Route A · workflow5 · 1.0.7/schema11

Read references on demand:

| Trigger | Contract |
|---|---|
| Timeout, merge/archive recovery, manual transfer | [recovery](reference/transfers-and-recovery.md) |
| Collector commands, evidence, challenge | [verification](reference/verification.md) |
| Dependencies, overlap, handoff | [admission](reference/admission-and-handoff.md) |
| Solo or local revision | [local steps](reference/local-steps.md) |
| Stored workflow0..4 | [legacy](reference/legacy-resume.md) |
| Missing role | [inline roles](reference/inline-roles.md) |
| Human board post or pause/stop | [controls](reference/human-control.md) |
| Named tool absent from core | [advanced tools](reference/advanced-tools.md): `tool_advanced(tool=..., arguments=...)` |

## Hard rules

- PASS requires independent per-criterion checks and real `tri-orchestrator-verify` SHA-256 receipts. A receipt is not independent acceptance; board notes, SQL and worker status cannot waive a gate.
- Distinct native identities: freeze `original_bindings`; same original author and original verifier for up to 3 automatic rework rounds, then `needs_decision`. Concurrent `file_ownership` must not overlap.
- Check `isError`; no automatic retries on writes. Reconcile unknown outcomes first. Never delete dirty/unmerged work. Discard only provably unchanged abandoned workspaces of finished runs; never auto-resume stopped/killed workers.

## Subagent rules

- On EVERY `spawn_agent` (both `fork_turns="none"` and `fork_turns="all"`), ALWAYS omit both `model` and `reasoning_effort`. Coordinator/helpers MUST NOT choose, override, or adjust them; every subagent inherits the parent session's model and reasoning effort ([effort](reference/reasoning-effort.md)).
- Check the live `spawn_agent` schema and `CODEX_HOME` agents dir; if absent, omit `agent_type`, inline the role contract, keep the logical role.
- A custom `agent_type` applies regardless of `fork_turns`. Use `fork_turns: "none"` for verifier/challenger unbiased blind review; `fork_turns: "all"` allows warm KV cache for coders and scoped investigators.
- `max_depth = 2`: interviewer, investigator, challenger never spawn. Depth-1 roles delegate only read-only cross-module lookup to investigators; helpers never edit, register on 18790 or submit receipts.

## Normal path

1. Resume `run_list(status="active")` + `task_packet_get`, or close/archive any existing same-root active run first (`workflow_closeout_run`, `run_create(..., on_active_session_run="archive_previous")`, or [recovery](reference/transfers-and-recovery.md)). Create with `run_create(mode, title, project_root, session_id=$env:CODEX_THREAD_ID)` (hook-reported if unset), `execution_root` for a slice; read `source_root` and `cli_executables`.
2. `task_packet_save`: verbatim goal, owner paths, unique criteria.
3. Delegated: pick unique `message_key` BEFORE `workflow_prepare_dispatch(run_id, step_key, owner, verifier, verifier_task_name, task_name, criteria, message_key, session_id, create_workspace=True)`; fold uncommon fields in `options`. Follow `spawn_agent` hint (zero waiting-only bootstrap empty turns); immediately `native_action_record_call`. On timeout/needs_reconciliation inspect `inbox_get` and `list_agents(path_prefix="/root/<task_name>")`, never replay.
4. Worker: `workflow_author_turn(phase="accept"|"submit")`; submit after tests with summary/body + `post_board_note`. Max one `inbox_wait`/turn (20000ms default, 25000ms max).
5. `workflow_prepare_dispatch(dispatch_action="request_verify", step_id, task_name)` → spawn verifier once, later `followup_task` → record call. Verifier: `workflow_verifier_turn(phase="prepare", scope, verification_commands, env_profile)` → run `verify_argv_template` → `workflow_verifier_turn(phase="record", verdict, receipt_files, ...)`.
6. FAIL: `start_rework` for original author; repair, test, submit, re-verify.
7. Preview & merge verified workspaces sequentially; `complete` each (candidate PASS + merge proof). Then `workflow_prepare_dispatch(dispatch_action="request_final_verify", verifier)`: a non-author verifier checks the whole tree, every criterion, `scope="integrated"`. Old `per_step` runs: [recovery](reference/transfers-and-recovery.md).
8. `workflow_closeout_run(run_id)` validates gates, completes steps, stops waiting workers and cleans safe merged workspaces. On a lost reply follow the read-only `recovery` call; never replay closeout. Report still-working members, retained workspaces and unresolved actions, including on archive/failure.

## Polling, board & MCP discipline

- Root coordinator only: on start/resume, milestone changes and closeout, decode compact `board_status` JSON, check run_id, pass `native_plan` as host `update_plan` arguments (data only). Skip repeats per turn. Report unavailable/failed sync.
- `board_status(run_id, compact=True)` before/after `wait_agent(timeout_ms=30000)`; process control_requests first (<=30s). Expired heartbeat is not proof of death; observe the native host.
- Use parallel direct MCP tool calls across workspaces. One `workspace_diff(include_review=True)` includes `workspace_status` and `workspace_merge_preview`. `collaboration.*` only as top-level direct calls. Board detail, one-line #seq pointer. On wake_route=coordinator_relay, relay to bound @mentions.
- On delivery: "file", verify isError, bytes and sha256; read result_file in bounded chunks. Do not repeat the write.

## Workspaces

Pass mode, path, branch_name and workspace_id to author and verifier. For `mode="git_clone"` commit owned changes on the assigned branch, report SHA and require a clean tree. Linked worktree is opt-in.
For `mode="snapshot"`, `branch_name=None` is normal and `dirty=true` before merge is expected. Do not require a Git commit or a clean Git worktree. Verify workspace_diff and ownership; merge uses a three-way snapshot. Honor .triignore and TRI_ORCH_MAX_SNAPSHOT_MB (500).
Use `dep_mode="none"`, `dep_mode="copy"` or `dep_mode="fresh_venv_uv"` for isolated dependencies; `dep_mode="link_ro_cache"` means shared writable dependencies, not read-only or write-isolated.
