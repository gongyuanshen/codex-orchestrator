# Route A · workflow5 · 1.0.9/schema11

Modes: native Codex for local edits/docs; `$boost` for single-goal fixes/perf needing verify & challenge; `$teamwork` to freeze contracts/ownership & run waves; `$swarm` for clear-boundary `#seq` streams.

Refs: [recovery](reference/transfers-and-recovery.md) · [verification](reference/verification.md) · [admission](reference/admission-and-handoff.md) · [local](reference/local-steps.md) · [legacy](reference/legacy-resume.md) · [roles](reference/inline-roles.md) · [controls](reference/human-control.md) · [advanced](reference/advanced-tools.md) (`tool_advanced(tool=..., arguments=...)`).

## Hard rules

- PASS needs per-criterion checks and real `tri-orchestrator-verify` SHA-256 receipts (not independent acceptance).
- Freeze `original_bindings`; keep original author and original verifier for at most 3 automatic rework rounds (`needs_decision` after). No concurrent `file_ownership`/`shared_readonly_paths` overlap.
- Check `isError`; no automatic retries on writes. Reconcile unknowns; never delete dirty work, wipe user edits, or auto-resume stopped/killed workers.

## Subagent rules

- On EVERY `spawn_agent` (both `fork_turns="none"` and `fork_turns="all"`), ALWAYS omit both `model` and `reasoning_effort`; MUST NOT choose, override, or adjust them—each inherits the parent session's model and reasoning effort ([effort](reference/reasoning-effort.md)).
- Check live `spawn_agent` schema and `CODEX_HOME`; if absent, omit `agent_type` and inline role.
- A custom `agent_type` applies regardless of `fork_turns`: `fork_turns: "none"` for verifier/challenger unbiased blind review; `fork_turns: "all"` for warm KV cache.
- `max_depth = 2`: interviewer/investigator/challenger never spawn; depth-1 spawns only read-only investigators.

## Normal path

1. `$boost`: `workflow_prepare_dispatch(dispatch_action="boost_begin", ...)`. Else `run_list(status="active")` + `task_packet_get` (close/archive active runs via `workflow_closeout_run` or `on_active_session_run="archive_previous"`), `run_create(mode, title, project_root, session_id)` (`execution_root`), read `cli_executables`, `task_packet_save`.
2. Delegated: set `message_key` BEFORE `workflow_prepare_dispatch(..., task_name, message_key, session_id, create_workspace=True)` (or `prepare_wave`; extras in `options`) → `spawn_agent` (zero waiting-only bootstrap empty turns) → `native_action_record_call`. Timeout/`needs_reconciliation`: check `inbox_get` + `list_agents(path_prefix="/root/<task_name>")`, never replay.
3. Worker: `workflow_author_turn(phase="accept"|"submit")`; max one `inbox_wait`/turn (20000–25000ms).
4. `workflow_prepare_dispatch(dispatch_action="request_verify", step_id, task_name)` → spawn verifier once, reuse via `followup_task` → record. Verifier: `workflow_verifier_turn(phase="prepare", scope, verification_commands, env_profile)` (`windows_minimal_py`|`posix_minimal_py`; absolute `cwd`; optional `expectation="fail_before_fix"`) → `verify_argv_template` (+ `challenge_argv_template` via `tri-orchestrator-challenge` on `$boost`/`complexity="high"`) → `workflow_verifier_turn(phase="record", verdict, receipt_files, criteria_results)` (`criteria_results`: ONLY `{"criterion", "status"}` `PASS|FAIL|NOT_RUN`; optional `challenge_report_file`/`dismissed_finding_ids`).
5. FAIL: `start_rework` on original author; fix, submit, re-verify.
6. Preview: `has_conflicts=false` is still blocked if `dirty_main_repo=true` (clean repo required; keep user edits). Merge via `workspace_merge(..., complete_step=True)`; run `workflow_prepare_dispatch(dispatch_action="request_final_verify", verifier)` (`scope="integrated"`) unless `$boost` single-workspace equivalence proof applies.
7. `workflow_closeout_run(run_id)` checks gates, completes steps, stops idle workers, cleans workspaces; report residuals.

## Polling, board & MCP discipline

- Root coordinator only: decode `board_status`, check run_id, pass `native_plan` as host `update_plan` arguments.
- Use `controls_only=True` for controls; `board_status(run_id, compact=True)` around `wait_agent(timeout_ms=30000)` handles `control_requests` (<=30s) and surfaces pause/rework/exit/verify shifts—call `board_read(since_seq=...)` only when `latest_seq` advances.
- Use parallel direct MCP tool calls (`workspace_diff(include_review=True)` covers `workspace_status` & `workspace_merge_preview`); `collaboration.*` top-level direct calls only; check `isError`/`sha256` on file delivery.

## Workspaces

`mode="git_clone"`: commit on branch, report SHA, clean tree. `mode="snapshot"`: `branch_name=None` is normal, `dirty=true` before merge is expected; Do not require a Git commit or a clean Git worktree; check `workspace_diff` & ownership for three-way snapshot merge. `dep_mode="none"`, `dep_mode="copy"` or `dep_mode="fresh_venv_uv"`; `dep_mode="link_ro_cache"` has shared writable dependencies, not read-only or write-isolated.
