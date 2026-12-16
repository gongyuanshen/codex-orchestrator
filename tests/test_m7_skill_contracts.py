"""M7 & M12 static contract tests: Codex V2 native capability unlock, macro turns, role TOML & SKILL streamlining."""
from __future__ import annotations

from pathlib import Path
import re
import tomllib

import pytest

from skill_docs import mode_corpus, reference_paths, reference_text, section, shared_corpus, shared_text, skill_text

ROOT = Path(__file__).resolve().parents[1] / "plugin"
MODES = ("boost", "teamwork", "swarm")
ALL_SKILLS = ("boost", "teamwork", "swarm")
STRICT_NO_SPAWN_ROLES = ("interviewer", "investigator")
DEPTH1_HELPER_ROLES = ("planner", "coder", "swarm_worker", "verifier")
EXPECTED_AGENT_ROLES = frozenset((*STRICT_NO_SPAWN_ROLES, *DEPTH1_HELPER_ROLES))


def _skill_text(mode: str) -> str:
    return (ROOT / "skills" / mode / "SKILL.md").read_text(encoding="utf-8")


def _inline_role_map(text: str) -> dict[str, str]:
    roles: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^- \*\*`(\w+)` \(", line)
        if match:
            roles[match.group(1)] = line
    return roles


@pytest.mark.parametrize("mode", MODES)
def test_zero_script_agent_type_omission_and_host_qualified_model_selection(mode: str) -> None:
    text = mode_corpus(mode)
    assert 'agent_type: "default"' not in text
    assert 'agent_type="default"' not in text
    assert "xhigh" not in text
    rules = section(shared_text(), "## Subagent rules")
    assert "omit `agent_type`" in rules
    assert "`CODEX_HOME`" in rules
    assert "live `spawn_agent` schema" in rules
    _assert_native_model_selection(rules)
    assert "100%" not in text
    for line in text.splitlines():
        if 'fork_turns="all"' in line:
            assert "choose `reasoning_effort`" not in line


def _assert_native_model_selection(text: str) -> None:
    assert "ALWAYS omit both `model` and `reasoning_effort`" in text
    assert 'both `fork_turns="none"` and `fork_turns="all"`' in text
    assert "MUST NOT choose, override, or adjust" in text
    assert "inherits the parent session's model and reasoning effort" in text
    assert "Pass `reasoning_effort` only with" not in text
    assert "Use `medium` for bounded reads" not in text


def test_zero_legacy_v1_or_stale_version_artifacts_across_all_skills_and_roles() -> None:
    all_docs = [ROOT / "skills/route-a-workflow.md"]
    all_docs += [ROOT / "skills" / name / "SKILL.md" for name in ALL_SKILLS]
    all_docs += sorted((ROOT / "agents").glob("*.toml"))
    all_docs += reference_paths()
    for path in all_docs:
        text = path.read_text(encoding="utf-8")
        assert "functions.exec" not in text, f"{path} still references removed functions.exec"
        assert 'agent_type="default"' not in text, f"{path} still instructs agent_type=\"default\""
        assert 'agent_type: "default"' not in text, f"{path} still instructs agent_type: \"default\""
        assert "xhigh" not in text, f"{path} still hardcodes xhigh reasoning effort"
        assert "send_input" not in text, f"{path} still references obsolete Codex V1 send_input"
        assert "Codex V1" not in text, f"{path} still references obsolete Codex V1"
        assert "software 0.5.0/schema7" not in text, f"{path} still carries stale 0.5.0/schema7 claim"
        assert "Software 0.4.0/schema6" not in text, f"{path} still carries stale 0.4.0/schema6 claim"
        assert "New runs use workflow4" not in text, f"{path} still carries stale workflow4 default claim"


@pytest.mark.parametrize("path", sorted((ROOT / "agents").glob("*.toml")), ids=lambda p: p.stem)
def test_agent_tomls_omit_model_and_reasoning_effort_overrides(path: Path) -> None:
    assert path.stem in EXPECTED_AGENT_ROLES
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "model" not in data
    assert "model_reasoning_effort" not in data
    if path.stem in STRICT_NO_SPAWN_ROLES:
        assert data["sandbox_mode"] == "read-only"
    else:
        assert "sandbox_mode" not in data


@pytest.mark.parametrize("mode", MODES)
def test_nuanced_fork_turns_replaces_blanket_none(mode: str) -> None:
    text = mode_corpus(mode)
    assert 'Always pass `fork_turns: "none"`' not in text
    assert 'forces parent model and `reasoning_effort` when `fork_turns="all"`' not in text
    rules = section(shared_text(), "## Subagent rules")
    assert "custom `agent_type` applies regardless of `fork_turns`" in rules
    assert 'fork_turns: "none"' in rules
    assert 'fork_turns: "all"' in rules
    for blind_role in ("verifier", "challenger"):
        assert blind_role in rules
    assert "unbiased blind review" in rules
    assert "warm KV cache" in rules


def test_shared_workflow_documents_nuanced_fork_turns_and_reasoning_effort() -> None:
    shared = shared_text()
    assert "omit `agent_type`" in shared
    assert "`CODEX_HOME`" in shared and "live `spawn_agent` schema" in shared
    assert "custom `agent_type` applies regardless of `fork_turns`" in shared
    assert 'fork_turns: "none"' in shared
    assert 'fork_turns: "all"' in shared
    _assert_native_model_selection(shared)


def test_swarm_uses_one_verifier_binding_through_final_review() -> None:
    swarm = skill_text("swarm")
    for action in ("dispatch", "request_final_verify"):
        example = next(line for line in swarm.splitlines() if f'dispatch_action="{action}"' in line)
        assert 'verifier="verifier", verifier_task_name="verifier_1"' in example
    assert 'task_name="verifier_1"' in next(line for line in swarm.splitlines() if "first `#verify`" in line)


def test_swarm_reasoning_effort_records_per_task_plan_and_observation() -> None:
    _, heading, rest = reference_text("reasoning-effort").partition("# Fixed parent model and reasoning effort inheritance")
    assert heading, "All modes must define fixed parent model and reasoning effort inheritance"
    rules = rest.split("\n## ", 1)[0]
    for expected in (
        "Boost, Teamwork and Swarm",
        "Coordinator selection is forbidden",
        "ALWAYS omit both `model` and `reasoning_effort`",
        'fork_turns="none"',
        'fork_turns="all"',
        "`session_inheritance`",
        'planned_source="explicit"',
        "never alter verification gates",
    ):
        assert expected in rules
    for forbidden in ("Start at `medium`", "choose `high`", "Use `ultra` only"):
        assert forbidden not in rules


def test_shared_verification_contract_explains_group_boundaries_and_keepalive() -> None:
    shared = shared_corpus()
    assert "consecutive commands with the same `parallel_group`" in shared
    assert "ungrouped commands run serially" in shared
    assert "pass a positive `max_parallel`" in shared
    assert "`verify_argv_template`" in shared
    assert "--manifest ABS --output-dir NEW_ABS --heartbeat-url URL" in shared


@pytest.mark.parametrize("role_name", STRICT_NO_SPAWN_ROLES)
def test_strict_no_spawn_roles_forbid_subagents_in_toml(role_name: str) -> None:
    data = tomllib.loads((ROOT / "agents" / f"{role_name}.toml").read_text(encoding="utf-8"))
    instructions = data["developer_instructions"]
    assert "Strictly forbidden from spawning subagents" in instructions
    assert "challenger" in instructions
    assert "MAY spawn pure read-only `investigator` helpers" not in instructions


@pytest.mark.parametrize("role_name", DEPTH1_HELPER_ROLES)
def test_depth1_roles_allow_only_readonly_investigator_helpers_in_toml(role_name: str) -> None:
    data = tomllib.loads((ROOT / "agents" / f"{role_name}.toml").read_text(encoding="utf-8"))
    instructions = data["developer_instructions"]
    assert "Never spawn nested subagents" not in instructions
    assert "max_depth = 2" in instructions
    assert "MAY spawn pure read-only `investigator` helpers" in instructions
    assert "Always omit `model` and `reasoning_effort` on `spawn_agent` so helpers inherit the parent model and reasoning effort." in instructions
    assert "cross-module call-chain lookup" in instructions
    assert "NEVER edit files" in instructions
    assert "NEVER register as author/verifier on `18790`" in instructions
    assert "NEVER submit verification receipts" in instructions
    assert "solely accountable" in instructions or "sole original verifier accountable" in instructions


@pytest.mark.parametrize("mode", MODES)
def test_inline_role_contracts_enforce_tiered_max_depth_2_helper_rules(mode: str) -> None:
    text = reference_text("inline-roles")
    roles = _inline_role_map(text)
    assert roles
    for name, line in roles.items():
        assert "Never spawn subagents." not in line, (mode, name)
        if name in STRICT_NO_SPAWN_ROLES:
            assert "Strictly forbidden from spawning subagents" in line, (mode, name)
            assert "challenger" in line, (mode, name)
            assert "may spawn pure read-only `investigator` helpers" not in line, (mode, name)
        else:
            assert name in DEPTH1_HELPER_ROLES, (mode, name)
            assert "may spawn pure read-only `investigator` helpers" in line, (mode, name)
            assert "cross-module call-chain lookup ONLY" in line, (mode, name)
            assert "omit `model` and `reasoning_effort` on `spawn_agent` to inherit parent" in line, (mode, name)
            assert "never edit files" in line, (mode, name)
            assert "never register as author/verifier on `18790`" in line, (mode, name)
            assert "never submit verification receipts" in line, (mode, name)
            assert "caller remains solely accountable" in line, (mode, name)


@pytest.mark.parametrize("mode", MODES)
def test_wait_agent_30s_compact_board_and_parallel_direct_mcp_calls_contract(mode: str) -> None:
    text = mode_corpus(mode)
    assert "Root coordinator only" in text
    assert "decode" in text and "check run_id" in text and "`native_plan`" in text
    assert "host `update_plan` arguments" in text
    assert "wait_agent(timeout_ms=30000)" in text
    assert "compact=True" in text
    assert "<=30s" in text
    assert "parallel direct MCP tool calls" in text
    for readonly_tool in ("workspace_status", "workspace_diff", "workspace_merge_preview"):
        assert readonly_tool in text
    assert "collaboration.*" in text
    assert "top-level direct calls" in text
    assert "isError" in text
    assert "automatic retries" in text


@pytest.mark.parametrize("mode", MODES)
def test_workflow5_macro_rpc_primary_path_and_reconciliation_fence(mode: str) -> None:
    text = mode_corpus(mode)
    for required in (
        "workflow5",
        "1.1.0/schema11",
        "workflow_prepare_dispatch",
        "task_name",
        "/root/<task_name>",
        "zero waiting-only bootstrap empty turns",
        "native_action_record_call",
        "workflow_author_turn",
        'phase="accept"|"submit"',
        "workflow_verifier_turn",
        'phase="prepare"',
        'phase="record"',
        "workflow_closeout_run",
        "cli_executables",
        "tri-orchestrator-challenge",
        "env_profile",
        "windows_minimal_py",
        "posix_minimal_py",
        'list_agents(path_prefix="/root/<task_name>")',
        "needs_reconciliation",
        "session_id",
        "board_status.workflow.workflow_version",
    ):
        assert required in text, (mode, required)


def test_shared_workflow_and_agent_tomls_streamline_legacy_and_adopt_role_focused_macros() -> None:
    shared = shared_corpus()
    for required in (
        "workflow_prepare_dispatch",
        "native_action_record_call",
        "workflow_author_turn",
        "workflow_verifier_turn",
        "workflow_closeout_run",
        "verify_executable",
        "verify_command_hint",
        "cli_executables",
        "tri-orchestrator-challenge",
        "windows_minimal_py",
        "posix_minimal_py",
        'list_agents(path_prefix="/root/<task_name>")',
        "board_status.workflow.workflow_version",
        "parallel direct MCP tool calls",
        "collaboration.*",
        "wait_agent(timeout_ms=30000)",
        "compact=True",
    ):
        assert required in shared, required

    for path in sorted((ROOT / "agents").glob("*.toml")):
        raw = path.read_text(encoding="utf-8")
        data = tomllib.loads(raw)
        instructions = data["developer_instructions"]
        assert "workflow5" in instructions, path
        assert "1.1.0/schema11" in instructions, path
        assert "board_status.workflow.workflow_version" in instructions, path
        assert "skills/route-a-workflow.md" not in instructions, f"{path} must not require broken relative path"
        assert "self-contained" in instructions, path
        # Streamlined Route A footer stays compact (<= 6 bullet lines under ## Route A structured workflow)
        footer = instructions.split("## Route A structured workflow", 1)[1].strip().splitlines()
        assert len(footer) <= 6, (path, len(footer))

    # Read-only interviewer/investigator stay free of coordinator dispatch/closeout boilerplate
    for readonly_role in ("interviewer", "investigator"):
        instructions = tomllib.loads((ROOT / f"agents/{readonly_role}.toml").read_text(encoding="utf-8"))["developer_instructions"]
        assert "workflow_prepare_dispatch" not in instructions, readonly_role
        assert "workflow_closeout_run" not in instructions, readonly_role

    investigator = tomllib.loads((ROOT / "agents/investigator.toml").read_text(encoding="utf-8"))["developer_instructions"]
    assert "tri-orchestrator-challenge" in investigator and "cli_executables" in investigator

    for role_name in ("coder", "swarm_worker"):
        instructions = tomllib.loads((ROOT / f"agents/{role_name}.toml").read_text(encoding="utf-8"))["developer_instructions"]
        assert "workflow_author_turn" in instructions and "execution_kind" in instructions, role_name

    planner = tomllib.loads((ROOT / "agents/planner.toml").read_text(encoding="utf-8"))["developer_instructions"]
    assert "execution_kind" in planner

    verifier = tomllib.loads((ROOT / "agents/verifier.toml").read_text(encoding="utf-8"))["developer_instructions"]
    for term in (
        "workflow_verifier_turn",
        'phase="prepare"',
        'phase="record"',
        'inbox_ack(status="accepted")',
        'inbox_ack(status="completed")',
        'action="challenge"',
        "verify_executable",
        "cli_executables",
        "tri-orchestrator-challenge",
        "execution_kind",
    ):
        assert term in verifier, term

    swarm_worker = tomllib.loads((ROOT / "agents/swarm_worker.toml").read_text(encoding="utf-8"))["developer_instructions"]
    assert "body_md=" in swarm_worker
    assert "post_board_note=True" in swarm_worker
    assert "do NOT duplicate with a separate `board_post`" in swarm_worker


def test_documented_m6_m8_fields_align_with_public_tool_catalog() -> None:
    from orchestrator.rpc_handlers import get_tool_definitions

    schemas = {tool["name"]: tool["inputSchema"] for tool in get_tool_definitions()}
    prep_props = set(schemas["workflow_prepare_dispatch"]["properties"])
    assert {"run_id", "task_name", "create_workspace", "dispatch_action", "session_id"} <= prep_props
    rec_props = set(schemas["native_action_record_call"]["properties"])
    assert {"run_id", "outcome", "raw_response", "claim_token", "expected_revision"} <= rec_props
    turn_props = schemas["workflow_author_turn"]["properties"]
    assert set(turn_props["phase"]["enum"]) == {"accept", "submit"}
    assert {"body_md", "post_board_note"} <= set(turn_props)
    ver_turn_props = schemas["workflow_verifier_turn"]["properties"]
    assert set(ver_turn_props["phase"]["enum"]) == {"prepare", "record"}
    assert {
        "run_id",
        "step_id",
        "message_id",
        "scope",
        "verification_commands",
        "env_profile",
        "artifact_id",
        "verdict",
        "receipt_files",
        "review_dimensions",
        "post_board_note",
    } <= set(ver_turn_props)
    closeout_schema = schemas["workflow_closeout_run"]
    assert "run_id" in closeout_schema["properties"]
    assert closeout_schema["required"] == ["run_id"]
    assert "session_hook_check" not in schemas
    env_enum = set(schemas["artifact_capture"]["properties"]["env_profile"]["enum"])
    assert {"none", "windows_minimal_py", "posix_minimal_py"} <= env_enum
    assert schemas["board_status"]["properties"]["compact"]["type"] == "boolean"
    assert "session_id" in schemas["run_create"]["properties"]


EXPECTED_CORE_TOOL_NAMES: tuple[str, ...] = (
    "run_create",
    "run_list",
    "task_packet_save",
    "task_packet_get",
    "board_post",
    "board_read",
    "board_status",
    "worker_control_ack",
    "workspace_diff",
    "workspace_status",
    "workspace_merge_preview",
    "workspace_merge",
    "inbox_get",
    "inbox_wait",
    "workflow_prepare_dispatch",
    "native_action_record_call",
    "workflow_author_turn",
    "workflow_verifier_turn",
    "workflow_closeout_run",
    "tool_advanced",
)
EC0142A_CORE_TOOLS_COMPACT_BYTES = 12_904
EC0142A_LIST_TOOLS_WIRE_BYTES = 12_914
MAX_TOOLS_LIST_GROWTH_RATIO = 0.05


def _compact_json_bytes(payload: object) -> int:
    import json

    return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _load_ec0142a_baseline_core_tools() -> tuple[list[dict] | None, int, int]:
    """Load baseline core tool definitions from git commit ec0142a when available."""
    import subprocess
    import mcp.types as types

    repo_root = ROOT.parent
    try:
        proc = subprocess.run(
            ["git", "show", "ec0142a:plugin/src/orchestrator/rpc_handlers.py"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except OSError:
        proc = None

    if proc is None or proc.returncode != 0 or "class RpcDispatcher" not in proc.stdout:
        return None, EC0142A_CORE_TOOLS_COMPACT_BYTES, EC0142A_LIST_TOOLS_WIRE_BYTES

    ns: dict[str, object] = {}
    exec(proc.stdout[: proc.stdout.index("class RpcDispatcher")], ns)
    baseline_fn = ns["get_mcp_tool_definitions"]
    assert callable(baseline_fn)
    baseline_core = baseline_fn("core")
    core_bytes = _compact_json_bytes(baseline_core)
    wire_json = types.ListToolsResult(
        tools=[
            types.Tool(
                name=td["name"],
                description=td.get("description", ""),
                input_schema=td["inputSchema"],
            )
            for td in baseline_core
        ]
    ).model_dump_json(by_alias=True, exclude_unset=True)
    wire_bytes = len(wire_json.encode("utf-8"))
    assert core_bytes == EC0142A_CORE_TOOLS_COMPACT_BYTES
    assert wire_bytes == EC0142A_LIST_TOOLS_WIRE_BYTES
    return baseline_core, core_bytes, wire_bytes


def test_mcp_core_tool_count_stays_20_and_tools_list_byte_growth_within_5_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import mcp.types as types
    import orchestrator.rpc_handlers as rpc_handlers
    from orchestrator.mcp_shim import create_mcp_server

    monkeypatch.delenv(rpc_handlers.TOOL_TIER_ENV, raising=False)
    assert len(EXPECTED_CORE_TOOL_NAMES) == 20

    core_defs = rpc_handlers.get_mcp_tool_definitions("core")
    core_names = [tool["name"] for tool in core_defs]
    assert len(core_defs) == 20, f"CORE_TOOL_NAMES count drifted from 20: {len(core_defs)} ({core_names})"
    assert core_names == list(EXPECTED_CORE_TOOL_NAMES)

    assert hasattr(rpc_handlers, "CORE_TOOL_NAMES"), "rpc_handlers must export CORE_TOOL_NAMES"
    exported_core = rpc_handlers.CORE_TOOL_NAMES
    assert len(exported_core) == 20
    assert list(exported_core) == list(EXPECTED_CORE_TOOL_NAMES)

    # Verify live MCP Server tools/list wire response under default tier.
    server = create_mcp_server()
    entry = server.get_request_handler("tools/list")
    assert entry is not None
    list_tools_result = asyncio.run(entry.handler(None, None))
    assert isinstance(list_tools_result, types.ListToolsResult)
    assert len(list_tools_result.tools) == 20
    assert [tool.name for tool in list_tools_result.tools] == list(EXPECTED_CORE_TOOL_NAMES)

    baseline_core, baseline_core_bytes, baseline_wire_bytes = _load_ec0142a_baseline_core_tools()
    if baseline_core is not None:
        assert [tool["name"] for tool in baseline_core] == list(EXPECTED_CORE_TOOL_NAMES)

    current_core_bytes = _compact_json_bytes(core_defs)
    current_wire_bytes = len(
        list_tools_result.model_dump_json(by_alias=True, exclude_unset=True).encode("utf-8")
    )
    core_growth = (current_core_bytes - baseline_core_bytes) / baseline_core_bytes
    wire_growth = (current_wire_bytes - baseline_wire_bytes) / baseline_wire_bytes
    assert core_growth <= MAX_TOOLS_LIST_GROWTH_RATIO, (
        f"core tools/list compact JSON grew by {core_growth:.2%} "
        f"({current_core_bytes} B vs ec0142a {baseline_core_bytes} B; limit +5.0% = {int(baseline_core_bytes * 1.05)} B)"
    )
    assert wire_growth <= MAX_TOOLS_LIST_GROWTH_RATIO, (
        f"MCP ListToolsResult wire JSON grew by {wire_growth:.2%} "
        f"({current_wire_bytes} B vs ec0142a {baseline_wire_bytes} B; limit +5.0% = {int(baseline_wire_bytes * 1.05)} B)"
    )


def test_compact_board_status_omits_challenge_findings_long_prose_and_diff_archive_body(
    tmp_path: Path,
) -> None:
    import json

    from orchestrator.board import BoardService
    from orchestrator.config import Settings
    from orchestrator.db import Database
    from orchestrator.rpc_handlers import RpcDispatcher
    from orchestrator.workspace_mgr import WorkspaceManager

    project = tmp_path / "project"
    project.mkdir()
    (project / "calc.py").write_text("def divide(a, b):\n    return a / b\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", port_range=(29210, 29240))
    db = Database(settings=settings)
    board = BoardService(db, settings)
    ws_mgr = WorkspaceManager(db, settings)
    dispatcher = RpcDispatcher(db, board, ws_mgr)

    diff_body_marker = "DIFF_ARCHIVE_UNIFIED_PATCH_BODY_MARKER_9911"
    finding_evidence_marker = "CHALLENGE_FINDING_LONG_EVIDENCE_PROSE_MARKER_9922"
    finding_counterexample_marker = "CHALLENGE_FINDING_LONG_COUNTEREXAMPLE_MARKER_9933"
    challenge_prose_marker = "CHALLENGE_CHECKPOINT_LONG_BODY_PROSE_MARKER_9944"

    try:
        run = dispatcher.dispatch(
            "run_create",
            {
                "mode": "boost",
                "title": "Compact Challenge & Diff Archive Guard",
                "project_root": str(project),
            },
        )
        run_id = run["id"]
        dispatcher.dispatch(
            "task_packet_save",
            {
                "run_id": run_id,
                "title": "Guard compact board_status payload",
                "goal": "Ensure compact=True never leaks challenge long prose or diff_archive patches",
                "file_ownership": {"coder-a": ["calc.py"], "coder-b": ["calc.py"]},
                "acceptance_criteria": ["Zero division guarded cleanly"],
            },
        )
        board.worker_register(run_id, "coder-a", "coder", agent_id="/root/coder_a")
        board.worker_register(run_id, "coder-b", "coder", agent_id="/root/coder_b")
        board.worker_register(run_id, "verifier", "verifier", agent_id="/root/verifier")

        ws_a = ws_mgr.workspace_create(run_id, "coder-a", copy_env=False)
        ws_b = ws_mgr.workspace_create(run_id, "coder-b", copy_env=False)
        (Path(ws_b["path"]) / "calc.py").write_text(
            f"def divide(a, b):\n    # {diff_body_marker}\n    return 0 if b == 0 else a / b\n",
            encoding="utf-8",
        )
        if hasattr(ws_mgr, "archive_bakeoff_runner_up"):
            ws_mgr.archive_bakeoff_runner_up(ws_b["id"], winning_workspace_id=ws_a["id"])
        else:
            ws_b_row = db.get_workspace(ws_b["id"])
            manifest = dict((ws_b_row or {}).get("snapshot_manifest") or {})
            manifest["diff_archive"] = {
                "source": "bakeoff_runner_up",
                "patch": f"--- a/calc.py\n+++ b/calc.py\n+{diff_body_marker}\n" * 40,
            }
            db.update_workspace(ws_b["id"], snapshot_manifest=manifest)

        # Also attach a synthetic large diff_archive on active ws_a to ensure active workspaces strip it too.
        ws_a_row = db.get_workspace(ws_a["id"])
        ws_a_manifest = dict((ws_a_row or {}).get("snapshot_manifest") or {})
        ws_a_manifest["diff_archive"] = {
            "source": "merge",
            "patch": f"--- a/calc.py\n+++ b/calc.py\n+{diff_body_marker}\n" * 40,
            "files": [{"path": "calc.py", "patch": diff_body_marker * 10}],
        }
        db.update_workspace(ws_a["id"], snapshot_manifest=ws_a_manifest)

        step = dispatcher.workflow.step_save(
            run_id, "fix-divide", "coder-a", "verifier", workspace_id=ws_a["id"]
        )
        long_evidence = (
            "Detailed stack trace and AST dataflow proof showing division by zero on empty batch. " * 20
        ) + finding_evidence_marker
        long_counterexample = (
            "divide(10, 0.0) -> ZeroDivisionError when denominator rounds to 0.0 under decimal quantization. " * 16
        ) + finding_counterexample_marker
        long_challenge_note = (
            "Full multi-slice challenge transcript body that belongs only in snapshot/report files. " * 20
        ) + challenge_prose_marker

        cp = dict(step.get("checkpoint") or {})
        challenge_entry = {
            "agent_id": "/root/verifier",
            "report_file": str(tmp_path / "challenge_report.json"),
            "evidence_level": "challenge_fanout_v1",
            "evidence": long_challenge_note,
        }
        cp["challenge"] = challenge_entry
        cp["challenge_history"] = [challenge_entry]
        cp["findings"] = [
            {
                "id": "chf_edge0001",
                "source": "challenge_fanout_v1",
                "slice_id": "spec_and_edge_cases",
                "severity": "high",
                "blocking": True,
                "category": "edge_case",
                "file": "calc.py",
                "line": 2,
                "criterion_id": "C1",
                "criterion": "Zero division guarded cleanly",
                "title": "Zero denominator crashes divide()",
                "evidence": long_evidence,
                "counterexample": long_counterexample,
                "dismissal_reason": long_challenge_note,
                "status": "open",
            },
            {
                "id": "chf_med0002",
                "source": "challenge_fanout_v1",
                "slice_id": "regression_and_resource_safety",
                "severity": "medium",
                "blocking": False,
                "category": "precision",
                "file": "calc.py",
                "line": 2,
                "criterion_id": "C1",
                "criterion": "Zero division guarded cleanly",
                "title": "Subnormal float denominator overflow",
                "evidence": long_evidence,
                "counterexample": long_counterexample,
                "status": "noted",
            },
        ]
        with db.transaction() as conn:
            conn.execute(
                "UPDATE workflow_steps SET checkpoint_json = ? WHERE id = ?",
                (json.dumps(cp), step["id"]),
            )

        compact_default = dispatcher.dispatch("board_status", {"run_id": run_id, "compact": True})
        compact_with_ws = dispatcher.dispatch(
            "board_status", {"run_id": run_id, "compact": True, "include_workspaces": True}
        )

        for label, payload in (("compact", compact_default), ("compact+ws", compact_with_ws)):
            raw = json.dumps(payload, ensure_ascii=False)
            assert diff_body_marker not in raw, f"{label} leaked diff_archive patch body"
            assert '"diff_archive"' not in raw, f"{label} exposed diff_archive payload"
            assert finding_evidence_marker not in raw, f"{label} leaked challenge finding long evidence prose"
            assert finding_counterexample_marker not in raw, (
                f"{label} leaked challenge finding long counterexample prose"
            )
            assert challenge_prose_marker not in raw, f"{label} leaked challenge long body prose"
    finally:
        db.close()


def test_boost_skill_4_step_fastpath_red_green_challenge_and_equivalence_contract() -> None:
    boost = _skill_text("boost")
    for required in (
        "boost_begin",
        'dispatch_action="boost_begin"',
        "message_key",
        "session_id",
        "bakeoff_variants",
        "Red-to-Green",
        "fail_before_fix",
        "repro_baseline",
        "challenge_argv_template",
        "challenge_report_file",
        "dismissed_finding_ids",
        "complete_step=True",
        "discard_bakeoff_peers=True",
        "single_workspace_equivalence_proof",
        "workflow_closeout_run",
        "dirty_main_repo=true",
        "has_conflicts=false",
    ):
        assert required in boost, f"boost/SKILL.md missing required fastpath contract term: {required}"

    # Single-workspace clean equivalence skips redundant request_final_verify, while drift falls back to it.
    assert "skips `request_final_verify`" in boost
    # Explicit prohibition against multi-channel ceremony / social chatter in $boost.
    assert "#backend" in boost and "#ui" in boost
    assert "NEVER open `#backend`/`#ui` channels" in boost or "Forbidden" in boost


def test_teamwork_skill_and_planner_structured_contracts_and_wave_pipeline() -> None:
    teamwork = _skill_text("teamwork")
    planner = tomllib.loads((ROOT / "agents/planner.toml").read_text(encoding="utf-8"))[
        "developer_instructions"
    ]
    interviewer = tomllib.loads((ROOT / "agents/interviewer.toml").read_text(encoding="utf-8"))[
        "developer_instructions"
    ]

    for doc_name, text in (("teamwork/SKILL.md", teamwork), ("agents/planner.toml", planner)):
        for required in (
            "locked_decisions",
            "non_goals",
            "shared_readonly_paths",
            "interface_contracts",
            "producer_step_key",
            "consumer_step_keys",
            "contract_files",
            "draft_review",
            "frozen",
            "plan_gate",
            "readonly_path_conflict",
            "unmet_interface_producer_dependency",
            "prepare_wave",
            "wave_items",
            "record_group",
            "wave_handoff_pack",
            "upstream_handoffs",
            "handoff_required=False",
            "request_final_verify",
            "workflow_closeout_run",
        ):
            assert required in text, f"{doc_name} missing required Teamwork contract term: {required}"

    for required in (
        "locked_decisions",
        "non_goals",
        "shared_readonly_paths",
        "interface_contracts",
        "draft_review",
        "frozen",
    ):
        assert required in interviewer, f"agents/interviewer.toml missing contract term: {required}"


def test_verifier_toml_absolute_cwd_minimal_criteria_results_and_challenge_report_contract() -> None:
    verifier = tomllib.loads((ROOT / "agents/verifier.toml").read_text(encoding="utf-8"))[
        "developer_instructions"
    ]
    shared = shared_text()

    for required in (
        "absolute path",
        "cwd",
        'expectation="fail_before_fix"',
        "repro_baseline",
        "challenge_manifest.json",
        "challenge_argv_template",
        "spec_and_edge_cases",
        "regression_and_resource_safety",
        "challenge_report_file",
        'evidence_level="challenge_fanout_v1"',
        "dismissed_finding_ids",
        "criteria_results",
        '"criterion"',
        '"status"',
        "dirty_main_repo=true",
        "has_conflicts=false",
        "shared_readonly_paths",
    ):
        assert required in verifier, f"agents/verifier.toml missing required verifier contract term: {required}"

    # Strict prohibition on extra fields inside criteria_results items.
    assert "ONLY" in verifier and "NEVER add `evidence`, `notes`, `receipt`, or extra fields" in verifier
    # Shared Route A workflow also reinforces absolute cwd, minimal criteria_results, and challenge_report_file.
    for shared_term in ("absolute `cwd`", "criteria_results", "challenge_report_file", "fail_before_fix"):
        assert shared_term in shared, f"route-a-workflow.md missing term: {shared_term}"


def test_phase1_phase2_public_tool_catalog_schema_extensions() -> None:
    from orchestrator.rpc_handlers import get_mcp_tool_definitions, get_tool_definitions

    full_schemas = {tool["name"]: tool["inputSchema"] for tool in get_tool_definitions()}
    core_schemas = {tool["name"]: tool["inputSchema"] for tool in get_mcp_tool_definitions("core")}

    prep_props = full_schemas["workflow_prepare_dispatch"]["properties"]
    core_prep_props = set(core_schemas["workflow_prepare_dispatch"]["properties"])
    dispatch_actions = set(prep_props["dispatch_action"]["enum"])
    assert {"boost_begin", "prepare_wave"} <= dispatch_actions
    # Core MCP schema (additionalProperties=False) must accept top-level boost_begin & prepare_wave fields
    # documented in boost/SKILL.md and teamwork/SKILL.md without jsonschema rejection.
    assert {
        "project_root",
        "title",
        "goal",
        "file_ownership",
        "acceptance_criteria",
        "execution_kind",
        "bakeoff_variants",
        "wave_items",
        "message_key",
        "session_id",
    } <= core_prep_props

    packet_props = set(full_schemas["task_packet_save"]["properties"])
    assert {
        "locked_decisions",
        "non_goals",
        "shared_readonly_paths",
        "interface_contracts",
        "status",
    } <= packet_props

    merge_props = set(full_schemas["workspace_merge"]["properties"])
    assert {"complete_step", "discard_bakeoff_peers"} <= merge_props

    ver_props = set(full_schemas["workflow_verifier_turn"]["properties"])
    assert {"challenge_report_file", "dismissed_finding_ids"} <= ver_props
    assert set(core_schemas) == set(EXPECTED_CORE_TOOL_NAMES)

