# Fixed parent model and reasoning-effort inheritance acceptance

This verifies that Boost, Teamwork, and Swarm keep every subagent fixed to the parent main session's model and reasoning effort, and forbid coordinator-side model/effort selection.

## Policy contract

1. **No coordinator selection**: Across Boost, Teamwork, and Swarm (and depth-1 helper spawns), every `spawn_agent` call MUST omit both `model` and `reasoning_effort` regardless of whether `fork_turns="none"` or `fork_turns="all"` is used.
2. **No role TOML overrides**: All shipped `plugin/agents/*.toml` role files MUST omit `model` and `model_reasoning_effort`.
3. **Daemon enforcement**: `workflow_prepare_dispatch` returns `native_call_hint.omit_arguments = ["model", "reasoning_effort"]` for `spawn_agent`, and both `worker_register` and `workflow_prepare_dispatch` reject `effort_plan` with `planned_source="explicit"`.
4. **Live observability**: The daemon and dashboard still read actual child `model` and `reasoning_effort` from Codex (`codex_bridge`) so any external host override (e.g. a user-edited role TOML or `[agents]` setting) remains visible without changing verification gates.

## Native host verification

1. Start a fresh Codex session with any chosen parent model/effort (for example `gpt-6.2-sol / ultra`) and confirm no `[agents]` or role TOML override sets `model` or `model_reasoning_effort`.
2. Dispatch children across both `fork_turns="none"` (e.g. `planner`, `verifier`) and `fork_turns="all"` (e.g. `coder`, `swarm_worker`), omitting both `model` and `reasoning_effort` on every `spawn_agent` call.
3. Inspect each child's first child-owned `turn_context` in its Codex rollout (ignoring copied parent turns) and confirm `payload.model` and `payload.effort` match the parent session verbatim.

## Automated scope

`uv run --no-sync python -m pytest tests/test_m7_skill_contracts.py tests/test_v0611_usability.py tests/test_v0611_residuals_and_liveness.py -q` verifies that all three modes, shared Route A rules, role TOMLs, dispatch hints, and RPC validation enforce fixed parent inheritance and forbid coordinator selection.
