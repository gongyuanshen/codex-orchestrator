"""Unified RPC dispatcher, MCP tool JSON schemas, and thread-safe SSE EventBus."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from orchestrator import codex_bridge, host_features
from orchestrator.admission import (
     contains as admission_contains,
    detect_readonly_ownership_conflicts,
    overlap as admission_overlap,
    ownership_scopes,
    validate_interface_contract_dependencies,
)
from orchestrator.artifacts import capture_content, digest as artifact_digest
from orchestrator.board import (
    BoardService,
    _compact_finding_item,
    _strip_artifact_manifests,
    _strip_step_manifests,
)
from orchestrator.native_actions import NativeActionStore, digest as native_digest, unresolved_native_failures
from orchestrator.stale_monitor import COMPLETE_CHECKS, StaleEvidenceMonitor, StaleVerdict
from orchestrator.inbox import INBOX_TOOL_DEFINITIONS, InboxConflictError, InboxStore
from orchestrator.workflow import (
    ENV_PROFILES,
    StaleVerificationEvidence,
    WorkflowConflictError,
    WorkflowService,
    _id as _wf_id,
    _json as _wf_json,
    final_integration_required,
    final_verify_hint,
    is_integration_step,
    is_stale_evidence,
    is_superseded_step,
    run_integration_gate,
    stale_evidence_message,
    stale_evidence_recovery,
)
from orchestrator.db import (
    VALID_MSG_TYPES,
    VALID_RUN_MODES,
    VALID_RUN_STATUSES,
    VALID_WORKER_ROLES,
    VALID_WORKER_STATUSES,
    Database,
    NotFoundError,
    _project_path,
    normalize_effort_observation,
    normalize_effort_plan,
    resolve_execution_root,
)
from orchestrator.gc import _dir_size_bytes
from orchestrator.workspace_mgr import (
    ENV_FILENAMES,
    PreparedWorkspaceCheckout,
    VALID_DEP_MODES,
    VALID_GIT_BACKENDS,
    VALID_MERGE_STRATEGIES,
    WORKSPACES_DIRNAME,
    WorkspaceCleanupGuardError,
    WorkspaceManager,
    _is_reparse_or_symlink,
    _run_git,
    snapshot_readers,
)

logger = logging.getLogger(__name__)


def _discover_cli_executables() -> dict[str, str | None]:
    """Resolve exact paths for tri-orchestrator CLI scripts next to sys.executable."""
    scripts_dir = Path(sys.executable).parent
    ext = ".exe" if os.name == "nt" else ""
    result: dict[str, str | None] = {}
    for name in ("tri-orchestrator-verify", "tri-orchestrator-challenge"):
        candidate = scripts_dir / (name + ext)
        if candidate.is_file():
            result[name.replace("tri-orchestrator-", "")] = str(candidate)
        else:
            found = shutil.which(name)
            result[name.replace("tri-orchestrator-", "")] = found
    return result


def _clean_opt_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _extract_workspace_copy_stats(ws: dict[str, Any]) -> dict[str, Any]:
    """Extract copied_bytes / file_count metadata from workspace record or snapshot_manifest."""
    stats: dict[str, Any] = {}
    manifest = ws.get("snapshot_manifest") if isinstance(ws.get("snapshot_manifest"), dict) else {}
    for key in ("copied_bytes", "file_count"):
        if key in ws and ws[key] is not None:
            stats[key] = ws[key]
        elif key in manifest and manifest[key] is not None:
            stats[key] = manifest[key]
    return stats


def _compact_workspace_payload(
    ws: dict[str, Any], *, extra_stats: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Strip large snapshot manifests from workspace payload while preserving copy stats."""
    compact = {
        k: v
        for k, v in ws.items()
        if k not in {"snapshot_manifest", "snapshot_manifest_json"}
    }
    manifest = ws.get("snapshot_manifest")
    if isinstance(manifest, dict) and (source_root := manifest.get("project_root")):
        compact["source_root"] = source_root
    merged_stats = _extract_workspace_copy_stats(ws)
    if extra_stats:
        for key in ("copied_bytes", "file_count"):
            if key in extra_stats and extra_stats[key] is not None:
                merged_stats[key] = extra_stats[key]
    compact.update(merged_stats)
    return compact


def _resolve_live_model_and_effort(
    session_id: str | None, preferred_model: str | None = None
) -> tuple[str | None, str | None]:
    """Resolve model and matching reasoning_effort without pairing mismatched live effort."""
    preferred = _clean_opt_str(preferred_model)
    live = codex_bridge.get_thread_meta(session_id) if session_id else None
    live_model = _clean_opt_str(live.get("model")) if live else None
    live_effort = _clean_opt_str(live.get("reasoning_effort")) if live else None
    resolved_model = preferred or live_model
    resolved_effort = (
        live_effort
        if (live and resolved_model and live_model == resolved_model)
        else None
    )
    return resolved_model, resolved_effort


def _normalized_root(path: str | Path) -> str:
    """Comparison key for an execution root (matches Database.find_active_session_runs_for_root_in_tx)."""
    return os.path.normcase(str(Path(path).resolve(strict=False)))


def _run_step_summary(conn: Any, run_id: str) -> str:
    rows = conn.execute(
        "SELECT step_key, state FROM workflow_steps WHERE run_id = ? ORDER BY created_at, id;", (run_id,)
    ).fetchall()
    if not rows:
        return "0 steps"
    done_cnt = sum(1 for r in rows if r["state"] == "done")
    pending = [f"{r['step_key']}:{r['state']}" for r in rows if r["state"] != "done"]
    detail = ", ".join(pending[:4]) + (f" (+{len(pending) - 4})" if len(pending) > 4 else "")
    return f"{done_cnt}/{len(rows)} steps done" + (f" ({detail})" if detail else "")


def _active_run_entry(conn: Any, run: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": run["id"],
        "title": run["title"],
        "session_id": run.get("session_id"),
        "session_seq": run["session_seq"],
        "step_summary": _run_step_summary(conn, run["id"]),
    }


def _same_root_conflict_error(
    conn: Any,
    session_id: str,
    eff_root: str,
    conflicting: list[dict[str, Any]],
    *,
    bind_run_id: str | None = None,
) -> WorkflowConflictError:
    """409 for a second active run in one session on the same root (run_create, or binding ``bind_run_id``)."""
    summaries = "; ".join(
        f"{r['id']} (title={r['title']!r}, {_run_step_summary(conn, r['id'])})" for r in conflicting
    )
    old_id = conflicting[0]["id"]
    closeout = f'workflow_closeout_run(run_id="{old_id}") if its work is done'
    archive = (
        f'tool_advanced(tool="run_update", arguments={{"run_id": "{old_id}", "status": "archived"}}) '
        "to abandon it"
    )
    if bind_run_id is None:
        intro = ""
        recommended = (
            f"{closeout}, {archive}, or re-call "
            'run_create(..., on_active_session_run="archive_previous") to archive it and create this run in one step'
        )
        parallel = 'pass on_active_session_run="allow_parallel"'
    else:
        intro = f"Binding run {bind_run_id} would leave two active runs in this session. "
        recommended = f"{closeout}, or {archive}; then retry"
        parallel = (
            f'bind with tool_advanced(tool="session_bind", arguments={{"session_id": "{session_id}", '
            f'"run_id": "{bind_run_id}", "on_active_session_run": "allow_parallel"}})'
        )
    return WorkflowConflictError(
        f"Active run already exists for session {session_id!r} at {eff_root}: {summaries}. {intro}"
        f"Finish or retire it first (recommended): {recommended}. "
        f"Only {parallel} for genuinely independent parallel work on the same root, "
        "never to bypass an unfinished run."
    )


class EventBus:
    """Thread-safe pub/sub fan-out bus bridging sync worker threads to async SSE clients."""

    def __init__(self, max_queue_size: int = 256) -> None:
        self._lock = threading.Lock()
        self._max_queue_size = max(16, int(max_queue_size))
        self._next_id = 1
        # subscriber_id -> (loop, queue, run_id_filter)
        self._subscribers: dict[
            int,
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]], str | None],
        ] = {}

    def subscribe(
        self, run_id: str | None = None
    ) -> tuple[int, asyncio.Queue[dict[str, Any]]]:
        """Register an async SSE subscriber for the current running event loop."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        normalized_run_id = run_id.strip() if isinstance(run_id, str) and run_id.strip() else None
        with self._lock:
            sub_id = self._next_id
            self._next_id += 1
            self._subscribers[sub_id] = (loop, queue, normalized_run_id)
        return sub_id, queue

    def unsubscribe(self, sub_id: int) -> None:
        """Remove an SSE subscriber cleanly."""
        with self._lock:
            self._subscribers.pop(sub_id, None)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def publish(
        self,
        event: str,
        data: dict[str, Any],
        *,
        run_id: str | None = None,
    ) -> int:
        """Publish an event from any thread or coroutine to matching SSE subscribers."""
        payload = dict(data)
        target_run_id = run_id or (
            str(payload["run_id"]) if payload.get("run_id") else None
        )
        message = {
            "event": event,
            "data": payload,
            "timestamp": time.time(),
        }

        with self._lock:
            targets = list(self._subscribers.items())

        try:
            current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        delivered = 0
        stale_ids: list[int] = []

        for sub_id, (sub_loop, queue, filter_run_id) in targets:
            if filter_run_id and filter_run_id != target_run_id:
                continue
            if sub_loop.is_closed():
                stale_ids.append(sub_id)
                continue

            def _put(q: asyncio.Queue[dict[str, Any]] = queue, item: dict[str, Any] = message) -> None:
                # This callback runs without awaits on the subscriber's loop. Only this client lost events.
                if q.full():
                    q.get_nowait()
                    item = {**item, "data": {**item["data"], "resync_required": True}}
                q.put_nowait(item)

            try:
                if current_loop is sub_loop:
                    _put()
                else:
                    sub_loop.call_soon_threadsafe(_put)
                delivered += 1
            except RuntimeError:
                stale_ids.append(sub_id)

        if stale_ids:
            with self._lock:
                for sub_id in stale_ids:
                    self._subscribers.pop(sub_id, None)

        return delivered

    # Alias for callers using emit()
    emit = publish


_VERIFY_COMMAND_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "argv": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        "cwd": {"type": "string", "description": "Absolute dir."},
        "timeout_sec": {"type": "number", "exclusiveMinimum": 0},
        "env_keys": {"type": "array", "uniqueItems": True, "items": {"type": "string"}, "default": []},
        "criteria": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string"}},
        "parallel_group": {"type": ["string", "null"], "minLength": 1},
        "expectation": {"type": "string", "enum": ["pass", "fail_before_fix"]},
    },
    "required": ["id", "argv", "cwd", "timeout_sec", "criteria"],
    "additionalProperties": False,
}

_CRITERION_RESULT_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "criterion": {"type": "string"},
        "status": {"type": "string", "enum": ["PASS", "FAIL", "NOT_RUN"]},
    },
    "required": ["criterion", "status"],
    "additionalProperties": False,
}


def _sanitize_task_name(raw: str, fallback: str = "worker") -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", raw.strip().lower()).strip("_")[:48]
    return cleaned or fallback


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "run_create",
        "description": "Create a run and register its project root.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": sorted(VALID_RUN_MODES),
                },
                "title": {"type": "string"},
                "project_root": {"type": "string"},
                "project_id": {"type": "string"},
                "project_name": {"type": "string"},
                "is_git": {"type": "boolean"},
                "status": {
                    "type": "string",
                    "enum": sorted(VALID_RUN_STATUSES),
                    "default": "active",
                },
                "metadata": {"type": "object"},
                "session_id": {"type": "string", "minLength": 1},
                "turn_id": {"type": "string"},
                "trigger_prompt": {"type": "string"},
                "execution_root": {"type": "string"},
                "on_active_session_run": {
                    "type": "string",
                    "enum": ["reject", "archive_previous", "allow_parallel"],
                    "default": "reject",
                },
            },
            "required": ["mode", "title"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_update",
        "description": "Update an existing run's status, title, or metadata.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "status": {"type": "string", "enum": sorted(VALID_RUN_STATUSES)},
                "title": {"type": "string"},
                "metadata": {"type": "object"},
                "reason": {"type": "string", "description": "Optional reason when archiving or failing a run."},
                "expected_working_workers": {
                    "type": "object", "additionalProperties": {"type": "number"},
                    "description": "When confirming stopped workers, supply the snapshot's working worker IDs mapped to updated_at.",
                },
                "expected_pending_control_ids": {
                    "type": "array", "items": {"type": "string"}, "uniqueItems": True,
                    "description": "When force-resolving controls, supply the pending IDs explicitly reviewed.",
                },
                "confirm_workers_stopped": {
                    "type": "boolean",
                    "default": False,
                    "description": "Set true only after confirming host subagents ended to also stop working workers.",
                },
                "force_resolve_controls": {
                    "type": "boolean",
                    "default": False,
                    "description": "Allowed only for archived/failed; marks pending worker_controls failed with audit note.",
                },
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_list",
        "description": "List matching runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "status": {"type": "string", "enum": sorted(VALID_RUN_STATUSES)},
                "mode": {"type": "string", "enum": sorted(VALID_RUN_MODES)},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "task_packet_save",
        "description": "Save versioned task packet and contracts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "title": {"type": "string"},
                "goal": {"type": "string"},
                "file_ownership": {},
                "acceptance_criteria": {},
                "locked_decisions": {"type": "array", "items": {"type": "string"}},
                "non_goals": {"type": "array", "items": {"type": "string"}},
                "shared_readonly_paths": {"type": "array", "items": {"type": "string"}},
                "interface_contracts": {"type": "array", "items": {"type": "object"}},
                "status": {"type": "string", "default": "frozen"},
            },
            "required": ["run_id", "title", "goal"],
            "additionalProperties": False,
        },
    },
    {
        "name": "task_packet_get",
        "description": "Get the latest or specified task packet.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "version": {"type": "integer", "minimum": 1},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "board_post",
        "description": "Post message to #seq board.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "sender": {"type": "string"},
                "summary": {"type": "string", "default": ""},
                "body_md": {"type": "string", "default": ""},
                "channel": {"type": "string", "default": "main"},
                "sender_role": {"type": "string", "default": ""},
                "mentions": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "msg_type": {
                    "type": "string",
                    "enum": sorted(VALID_MSG_TYPES),
                    "default": "info",
                    "description": "human reserved for user.",
                },
            },
            "required": ["run_id", "sender"],
            "additionalProperties": False,
        },
    },
    {
        "name": "board_read",
        "description": "Read board messages after since_seq or cursor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "since_seq": {"type": "integer", "minimum": 0},
                "channel": {"type": "string"},
                "mention": {"type": "string"},
                "reader_name": {"type": "string"},
                "advance_cursor": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "board_status",
        "description": "Run, workers, stalls, inbox, channels, task packet and workflow.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "reader_name": {"type": "string"},
                "compact": {
                    "type": "boolean",
                    "default": False,
                    "description": "Compact poll with native_plan.",
                },
                "include_workspaces": {"type": "boolean"},
                "controls_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Controls/workers only; no scan.",
                },
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "board_channel_list",
        "description": "List active message board channels and message counts for a run.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {"name": "worker_control_ack", "description": "Acknowledge native control execution with evidence.",
     "inputSchema": {"type": "object", "properties": {
         "request_id": {"type": "string"}, "outcome": {"type": "string", "enum": ["applied", "failed"]},
         "result": {"type": "string", "minLength": 1}},
         "required": ["request_id", "outcome", "result"], "additionalProperties": False}},
    {
        "name": "worker_register",
        "description": "Register or update a worker node in a run with role, status, task, and stall threshold.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "task_name": {"type": "string", "pattern": "^[a-z0-9_-]{1,48}$"},
                "pending_agent_path": {"type": "string", "pattern": "^/root/[a-z0-9_-]{1,48}$"},
                "run_id": {"type": "string"},
                "name": {"type": "string"},
                "role": {"type": "string", "enum": sorted(VALID_WORKER_ROLES)},
                "status": {
                    "type": "string",
                    "enum": sorted(VALID_WORKER_STATUSES),
                    "default": "waiting",
                },
                "workspace_id": {"type": "string"},
                "current_task": {"type": "string", "default": ""},
                "stall_threshold_sec": {"type": "integer", "minimum": 1},
                "effort_plan": {
                    "type": "object",
                    "description": "Audit-only inheritance record (planned_source='explicit' forbidden; omit model and reasoning_effort on spawn_agent to inherit parent).",
                },
            },
            "required": ["run_id", "name", "role"],
            "additionalProperties": False,
        },
    },
    {
        "name": "worker_heartbeat",
        "description": "Refresh a worker's heartbeat timestamp and clear any stall alert flag.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "worker_name": {"type": "string"},
                "worker_id": {"type": "string"},
                "current_task": {"type": "string"},
                "status": {"type": "string", "enum": sorted(VALID_WORKER_STATUSES)},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "worker_status_update",
        "description": "Transition worker status among waiting | working | stopped | killed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": sorted(VALID_WORKER_STATUSES)},
                "run_id": {"type": "string"},
                "worker_name": {"type": "string"},
                "worker_id": {"type": "string"},
                "current_task": {"type": "string"},
                "workspace_id": {"type": "string"},
            },
            "required": ["status"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workspace_create",
        "description": "Create an isolated git clone --local (or non-git snapshot) workspace under .swarm-workspaces and allocate a test port.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "worker_name": {"type": "string"},
                "project_root": {"type": "string"},
                "copy_env": {"type": "boolean", "default": True},
                "dep_mode": {
                    "type": "string",
                    "enum": sorted(VALID_DEP_MODES),
                    "default": "none",
                },
                "git_backend": {
                    "type": "string",
                    "enum": sorted(VALID_GIT_BACKENDS),
                    "default": "auto",
                },
            },
            "required": ["run_id", "worker_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workspace_diff",
        "description": "Unified diff and files; include_review adds status and merge_preview.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "include_review": {"type": "boolean"},
            },
            "required": ["workspace_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workspace_status",
        "description": "Dirty status, commits ahead and changed files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
            },
            "required": ["workspace_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workspace_merge_preview",
        "description": "Preview conflicts (git merge-tree or 3-way snapshot).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "target_branch": {"type": "string"},
            },
            "required": ["workspace_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workspace_merge",
        "description": "Merge verified workspace into main repo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "target_branch": {"type": "string"},
                "strategy": {
                    "type": "string",
                    "enum": sorted(VALID_MERGE_STRATEGIES),
                    "default": "merge",
                },
                "reconcile": {"type": "boolean", "default": False},
                "complete_step": {"type": "boolean", "default": False},
                "discard_bakeoff_peers": {"type": "boolean", "default": False},
            },
            "required": ["workspace_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workspace_cleanup",
        "description": "Safely delete a workspace directory ONLY when status is 'merged' and working tree is clean.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["workspace_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workspace_discard",
        "description": "Delete a never-merged workspace of a failed/archived/completed run ONLY when it is identical to its baseline, no native action for it is unresolved and its author is not working.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "reason": {"type": "string", "minLength": 1},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["workspace_id", "reason"],
            "additionalProperties": False,
        },
    },
]

TOOL_DEFINITIONS.append({
    "name": "native_action_update",
    "description": "Root-coordinator native handoff ledger; never invokes host tools or acknowledges business work. ack_failure records a handled definitive failure: run_id, action_id, expected_revision and reason.",
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["claim", "begin", "record", "reconcile", "claim_group", "begin_group", "record_group", "reconcile_group", "dismiss_clarification", "ack_failure"]},
        "group_id": {"type": "string"},
        "members": {"type": "array", "minItems": 1, "items": {"type": "object"}},
        **{key: {"type": "string"} for key in ("run_id", "source_id", "recipient", "action_id", "claim_token", "source_digest", "evidence_ref", "evidence_digest", "result", "agent_id", "reason")},
        "source_type": {"type": "string", "enum": ["inbox", "control", "human"]},
        "action_type": {"type": "string", "enum": ["spawn_agent", "followup_task", "send_message", "interrupt_agent"]},
        "expected_revision": {"type": "integer", "minimum": 1},
        "cancel": {"type": "boolean", "default": False},
        "outcome": {"type": "string", "enum": ["confirmed", "failed", "not_called", "rejected", "unknown"]}
    }, "required": ["action"], "additionalProperties": False}
})
TOOL_DEFINITIONS.extend(INBOX_TOOL_DEFINITIONS + [
    {
        "name": "workflow_step_save",
        "description": "Create or revise a packet-bound work step; existing revisions require an optimistic revision check.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"}, "step_key": {"type": "string"},
                "owner": {"type": "string"}, "verifier": {"type": "string"},
                "workspace_id": {"type": "string"}, "step_id": {"type": "string"},
                "dependencies": {"type": "array", "items": {"type": "string"}},
                "kind": {"type": "string", "enum": ["task", "milestone"], "default": "task"},
                "expected_revision": {"type": "integer", "minimum": 0},
                "handoff_required": {"type": "boolean", "default": False},
                "criteria": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "complexity": {"type": "string", "enum": ["normal", "high"], "default": "normal"},
                "execution_kind": {"type": "string", "enum": ["native", "coordinator_local"], "default": "native"},
            },
            "required": ["run_id", "step_key", "owner", "verifier"], "additionalProperties": False,
        },
    },
    {
        "name": "workflow_step_advance",
        "description": "Advance one step through enforced gates, preserving evidence and the expected current revision.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_id": {"type": "string"},
                "action": {"type": "string", "enum": ["dispatch", "accept", "submit", "challenge", "start_rework",
                    "begin_integrated_review", "complete", "handoff", "ack_handoff", "reconcile", "observe", "reverify", "local_revision_boundary"]},
                "expected_revision": {"type": "integer", "minimum": 0},
                "evidence": {"type": "string"}, "agent_id": {"type": "string"},
                "artifact_id": {"type": "string"}, "recipient_agent_id": {"type": "string"},
                "handoff_digest": {"type": "string"}, "next_responsibility": {"type": "string"},
                "forbidden_actions": {"type": "array", "items": {"type": "string"}},
                "decision_seqs": {"type": "array", "items": {"type": "integer", "minimum": 1}},
                "observation": {
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"}, "state": {"type": "string"},
                        "observed_at": {"type": "number"}, "evidence": {"type": "string"},
                    },
                    "required": ["agent_id", "state", "observed_at", "evidence"], "additionalProperties": False,
                },
            },
            "required": ["step_id", "action", "expected_revision"], "additionalProperties": False,
        },
    },
    {
        "name": "artifact_capture",
        "description": "Capture a backend-generated candidate or integrated source fingerprint before independent verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_id": {"type": "string"},
                "scope": {"type": "string", "enum": ["candidate", "integrated"], "default": "candidate"},
                "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "env_profile": {
                    "type": "string",
                    "enum": sorted(ENV_PROFILES),
                    "default": "none",
                    "description": "Optional explicit environment key allowlist template (stores key names only, never values).",
                },
                "verification_commands": {"type": "array", "minItems": 1, "items": _VERIFY_COMMAND_ITEM_SCHEMA},
                "max_parallel": {"type": "integer", "minimum": 1},
            },
            "required": ["step_id"], "additionalProperties": False,
        },
    },
    {
        "name": "verification_record",
        "description": "Append immutable independent verification against a captured artifact; a receipt or board PASS is not a gate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_id": {"type": "string"}, "artifact_id": {"type": "string"},
                "verifier": {"type": "string"},
                "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
                "key": {"type": "string"},
                "criteria_results": {"type": "array", "items": _CRITERION_RESULT_ITEM_SCHEMA},
                "evidence_files": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "receipt_files": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "resolved_finding_ids": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
                "dismissed_finding_ids": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
                "review_dimensions": {"type": "object", "properties": {
                    dimension: {"type": "string", "enum": ["PASS", "FAIL", "NOT_RUN"]}
                    for dimension in ("specification", "code", "stress", "evidence")},
                    "required": ["specification", "code", "stress", "evidence"], "additionalProperties": False},
            },
            "required": ["step_id", "artifact_id", "verifier", "verdict", "criteria_results", "evidence_files", "key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workflow_review",
        "description": "Append a read-only challenger's mapped finding; the original verifier owns FAIL, rework and resolution.",
        "inputSchema": {"type": "object", "properties": {
            "step_id": {"type": "string"}, "expected_revision": {"type": "integer", "minimum": 0},
            "agent_id": {"type": "string"}, "criterion": {"type": "string"}, "evidence": {"type": "string"}},
            "required": ["step_id", "expected_revision", "agent_id", "criterion", "evidence"], "additionalProperties": False},
    },
    {
        "name": "workflow_prepare_dispatch",
        "description": "Prepare dispatch, boost_begin, prepare_wave, or Solo turn.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "project_root": {"type": "string"},
                "project_id": {"type": "string"},
                "is_git": {"type": "boolean"},
                "execution_root": {"type": "string"},
                "on_active_session_run": {
                    "type": "string",
                    "enum": ["reject", "archive_previous", "allow_parallel"],
                },
                "turn_id": {"type": "string"},
                "trigger_prompt": {"type": "string"},
                "dispatch_action": {
                    "type": "string",
                    "enum": ["dispatch", "start_rework", "request_verify", "request_final_verify", "accept_local",
                             "submit_local_for_verify", "boost_begin", "prepare_wave"],
                    "default": "dispatch",
                },
                "wave_items": {"type": "array", "minItems": 1, "items": {"type": "object"}},
                "bakeoff_variants": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "string"}},
                "create_workspace": {"type": "boolean", "default": False},
                "workspace_id": {"type": "string"},
                "workspace_base_mode": {
                    "type": "string",
                    "enum": ["auto", "git_clone", "git_worktree", "snapshot"],
                    "default": "auto",
                },
                "git_backend": {
                    "type": "string",
                    "enum": sorted(VALID_GIT_BACKENDS),
                    "default": "auto",
                },
                "copy_env": {"type": "boolean", "default": True},
                "dep_mode": {"type": "string", "enum": sorted(VALID_DEP_MODES), "default": "none"},
                "recipient": {"type": "string"},
                "role": {"type": "string", "enum": sorted(VALID_WORKER_ROLES)},
                "task_name": {"type": "string", "pattern": "^[a-z0-9_-]{1,48}$"},
                "pending_agent_path": {"type": "string", "pattern": "^/root/[a-z0-9_-]{1,48}$"},
                "agent_id": {"type": "string"},
                "worker_status": {"type": "string", "enum": sorted(VALID_WORKER_STATUSES)},
                "current_task": {"type": "string"},
                "stall_threshold_sec": {"type": "integer", "minimum": 1},
                "verifier_task_name": {"type": "string", "pattern": "^[a-z0-9_-]{1,48}$"},
                "verifier_agent_id": {"type": "string"},
                "save_step": {"type": "boolean"},
                "step_id": {"type": "string"},
                "step_key": {"type": "string"},
                "title": {"type": "string"},
                "goal": {"type": "string"},
                "instruction": {"type": "string"},
                "owner": {"type": "string"},
                "verifier": {"type": "string"},
                "file_ownership": {},
                "acceptance_criteria": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "criteria": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "commands": {"type": "array", "items": {}},
                "dependencies": {"type": "array", "items": {"type": "string"}},
                "step_kind": {"type": "string", "enum": ["task", "milestone"], "default": "task"},
                "handoff_required": {"type": "boolean", "default": False},
                "complexity": {"type": "string", "enum": ["normal", "high"], "default": "normal"},
                "execution_kind": {"type": "string", "enum": ["native", "coordinator_local"], "default": "native"},
                "expected_step_revision": {"type": "integer", "minimum": 0},
                "advance_evidence": {"type": "string"},
                "advance_agent_id": {"type": "string"},
                "observation": {
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"},
                        "state": {"type": "string"},
                        "observed_at": {"type": "number"},
                        "evidence": {"type": "string"},
                    },
                    "required": ["state", "evidence"],
                    "additionalProperties": False,
                },
                "sender": {"type": "string", "default": "coordinator"},
                "message_key": {"type": "string"},
                "key": {"type": "string"},
                "kind": {"type": "string", "enum": ["task", "rework", "review", "result", "notice"]},
                "subject": {"type": "string"},
                "summary": {"type": "string"},
                "body_md": {"type": "string"},
                "session_id": {"type": "string", "minLength": 1},
                "locked_decisions": {"type": "array", "items": {"type": "string"}},
                "non_goals": {"type": "array", "items": {"type": "string"}},
                "shared_readonly_paths": {"type": "array", "items": {"type": "string"}},
                "interface_contracts": {"type": "array", "items": {"type": "object"}},
                "effort_plan": {
                    "type": "object",
                    "description": "Audit-only inheritance record (planned_source='explicit' forbidden; omit model and reasoning_effort on spawn_agent to inherit parent).",
                },
                "options": {
                    "type": "object",
                    "description": "Low-frequency fields folded into one object; each key is validated exactly like the same top-level field.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "native_action_record_call",
        "description": "Save SHA-256 host receipt and record/reconcile native action(s).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "action_id": {"type": "string"},
                "group_id": {"type": "string"},
                "members": {"type": "array", "minItems": 1, "items": {"type": "object"}},
                "claim_token": {"type": "string"},
                "expected_revision": {"type": "integer", "minimum": 1},
                "outcome": {
                    "type": "string",
                    "enum": ["confirmed", "failed", "not_called", "rejected", "unknown"],
                },
                "raw_response": {},
                "agent_id": {"type": "string"},
                "error_text": {"type": "string"},
                "reconcile": {"type": "boolean", "default": False},
                "cancel": {"type": "boolean", "default": False},
                "observed_effort": {"type": "object"},
            },
            "required": ["run_id", "outcome", "raw_response"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workflow_author_turn",
        "description": "Accept or submit an author step ticket.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "step_id": {"type": "string"},
                "message_id": {"type": "string"},
                "phase": {"type": "string", "enum": ["accept", "submit"]},
                "author": {"type": "string"},
                "recipient": {"type": "string"},
                "expected_revision": {"type": "integer", "minimum": 0},
                "summary": {"type": "string"},
                "evidence": {"type": "string"},
                "body_md": {"type": "string"},
                "artifact_ids": {"type": "array", "items": {"type": "string"}},
                "post_board_note": {"type": "boolean", "default": False},
            },
            "required": ["run_id", "step_id", "message_id", "phase"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workflow_verifier_turn",
        "description": "Verifier macro: prepare capture/templates or record gate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "step_id": {"type": "string"},
                "phase": {"type": "string", "enum": ["prepare", "record"]},
                "message_id": {"type": "string"},
                "scope": {"type": "string", "enum": ["candidate", "integrated"]},
                "verifier": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
                "verification_commands": {"type": "array", "items": _VERIFY_COMMAND_ITEM_SCHEMA},
                "env_profile": {"type": "string"},
                "max_parallel": {"type": "integer", "minimum": 1},
                "artifact_id": {"type": "string"},
                "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
                "criteria_results": {"type": "array", "items": _CRITERION_RESULT_ITEM_SCHEMA},
                "evidence_files": {"type": "array", "items": {"type": "string"}},
                "key": {"type": "string"},
                "receipt_files": {"type": "array", "items": {"type": "string"}},
                "repro_baseline_receipt": {"type": "string"},
                "challenge_report_file": {"type": "string"},
                "review_dimensions": {"type": "object"},
                "resolved_finding_ids": {"type": "array", "items": {"type": "string"}},
                "dismissed_finding_ids": {"type": "array", "items": {"type": "string"}},
                "dismissal_reasons": {"type": ["object", "string"]},
                "challenge_evidence": {"type": "string"},
                "summary": {"type": "string"},
                "post_board_note": {"type": "boolean", "default": False},
                "body_md": {"type": "string"},
            },
            "required": ["run_id", "step_id", "phase"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workflow_closeout_run",
        "description": "Revalidate gates, complete steps, clean workspaces and close run.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "session_bind",
        "description": "Bind a root host session_id to an orchestration run_id and project_root for lifecycle hooks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "minLength": 1},
                "run_id": {"type": "string", "minLength": 1},
                "project_root": {"type": "string"},
                "on_active_session_run": {
                    "type": "string",
                    "enum": ["reject", "allow_parallel"],
                    "default": "reject",
                    "description": "Same-root active run guard, as in run_create.",
                },
                "allow_parallel": {
                    "type": "boolean",
                    "description": "Alias: true means on_active_session_run=\"allow_parallel\".",
                },
            },
            "required": ["session_id", "run_id"],
            "additionalProperties": False,
        },
    },
])

# Internal /api/rpc endpoints omitted from MCP tools/list to avoid LLM schema token tax.
INTERNAL_RPC_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "session_hook_check",
        "description": "Record eligible Codex turns, return compact resume context, and evaluate the per-Run Stop gate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "event_name": {"type": "string"},
                "cwd": {"type": "string"},
                "turn_id": {"type": "string"},
                "model": {"type": "string"},
                "prompt_preview": {"type": "string"},
                "has_mode_invocation": {"type": "boolean"},
                "stop_hook_active": {"type": "boolean", "default": False},
                "mark_stop_blocked": {"type": "boolean", "default": True},
            },
            "required": ["session_id", "event_name"],
            "additionalProperties": False,
        },
    },
]
# ---------------------------------------------------------------------------
# MCP exposure tiers (v0.6.11 usability).
#
# Every tool stays registered and callable by name on both HTTP and MCP; the tier only decides
# which schemas are *advertised* in MCP tools/list, because each advertised schema is a fixed
# per-session token cost.  The default ``core`` tier lists the normal-path macros plus the
# primitives the shipped role contracts call directly, and a small ``tool_advanced`` proxy that
# describes or invokes any advanced primitive through the same validation and handlers.
# ``TRI_ORCH_TOOL_TIER=full`` restores the complete catalog.
# ---------------------------------------------------------------------------
TOOL_TIER_ENV = "TRI_ORCH_TOOL_TIER"
VALID_TOOL_TIERS = ("core", "full")
ADVANCED_TOOL_NAMES: frozenset[str] = frozenset({
    "worker_register",
    "workflow_step_save",
    "workflow_step_advance",
    "workflow_review",
    "worker_heartbeat",
    "inbox_ack",
    "run_update",
    "native_action_update",
    "board_channel_list",
    "worker_status_update",
    "workspace_create",
    "workspace_cleanup",
    "workspace_discard",
    "inbox_send",
    "artifact_capture",
    "verification_record",
    "session_bind",
})

# Low-frequency workflow_prepare_dispatch fields accepted inside ``options`` and omitted from the
# core-tier advertised schema.  They remain valid top-level arguments for existing callers.
PREPARE_DISPATCH_OPTION_KEYS: frozenset[str] = frozenset({
    "project_id",
    "is_git",
    "execution_root",
    "turn_id",
    "trigger_prompt",
    "workspace_base_mode",
    "git_backend",
    "copy_env",
    "dep_mode",
    "pending_agent_path",
    "agent_id",
    "worker_status",
    "current_task",
    "stall_threshold_sec",
    "verifier_agent_id",
    "save_step",
    "commands",
    "step_kind",
    "handoff_required",
    "expected_step_revision",
    "advance_evidence",
    "advance_agent_id",
    "observation",
    "key",
    "subject",
    "locked_decisions",
    "non_goals",
    "shared_readonly_paths",
    "interface_contracts",
    "effort_plan",
})
_LEGACY_PREPARE_DISPATCH_OPTION_COMPAT_KEYS: frozenset[str] = frozenset({
    "goal",
    "acceptance_criteria",
    "on_active_session_run",
})
OPTION_FOLDED_TOOLS: dict[str, frozenset[str]] = {
    "workflow_prepare_dispatch": PREPARE_DISPATCH_OPTION_KEYS,
}
OPTION_ACCEPTED_TOOLS: dict[str, frozenset[str]] = {
    "workflow_prepare_dispatch": PREPARE_DISPATCH_OPTION_KEYS | _LEGACY_PREPARE_DISPATCH_OPTION_COMPAT_KEYS,
}

TOOL_ADVANCED_DEFINITION: dict[str, Any] = {
    "name": "tool_advanced",
    "description": "Describe (omit arguments) or call an advanced primitive.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "tool": {"type": "string", "enum": sorted(ADVANCED_TOOL_NAMES)},
            "arguments": {"type": "object"},
        },
        "required": ["tool"],
        "additionalProperties": False,
    },
}
TOOL_DEFINITIONS.append(TOOL_ADVANCED_DEFINITION)

CORE_TOOL_NAMES: tuple[str, ...] = tuple(
    item["name"] for item in TOOL_DEFINITIONS if item["name"] not in ADVANCED_TOOL_NAMES
)

ALL_RPC_DEFINITIONS: list[dict[str, Any]] = TOOL_DEFINITIONS + INTERNAL_RPC_DEFINITIONS


def get_tool_definitions() -> list[dict[str, Any]]:
    """Return the complete formal tool catalog (HTTP, full MCP tier, and contract tests)."""
    return [dict(item) for item in TOOL_DEFINITIONS]


def resolve_tool_tier(value: str | None = None) -> str:
    """Return the MCP exposure tier from ``value`` or ``TRI_ORCH_TOOL_TIER`` (default ``core``)."""
    raw = os.environ.get(TOOL_TIER_ENV, "") if value is None else value
    tier = raw.strip().lower() or "core"
    if tier not in VALID_TOOL_TIERS:
        raise ValueError(f"{TOOL_TIER_ENV} must be one of {VALID_TOOL_TIERS}, got {raw!r}")
    return tier


def _slim_folded_schema(definition: dict[str, Any], option_keys: frozenset[str]) -> dict[str, Any]:
    schema = definition["inputSchema"]
    properties = {key: value for key, value in schema["properties"].items() if key not in option_keys}
    properties["options"] = {
        "type": "object",
        "description": "Folded: " + ",".join(sorted(option_keys)),
    }
    return {**definition, "inputSchema": {**schema, "properties": properties}}


def get_mcp_tool_definitions(tier: str | None = None) -> list[dict[str, Any]]:
    """Return the catalog advertised in MCP tools/list for the resolved exposure tier."""
    if resolve_tool_tier(tier) == "full":
        return get_tool_definitions()
    advertised: list[dict[str, Any]] = []
    for item in TOOL_DEFINITIONS:
        if item["name"] in ADVANCED_TOOL_NAMES:
            continue
        option_keys = OPTION_FOLDED_TOOLS.get(item["name"])
        advertised.append(_slim_folded_schema(item, option_keys) if option_keys else dict(item))
    return advertised


def _fold_options(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Merge a folded ``options`` object into top-level arguments, rejecting conflicts."""
    option_keys = OPTION_ACCEPTED_TOOLS.get(tool_name) or OPTION_FOLDED_TOOLS.get(tool_name)
    if option_keys is None or "options" not in args:
        return args
    options = args["options"]
    if options is None:
        return {key: value for key, value in args.items() if key != "options"}
    if not isinstance(options, dict):
        raise ValueError(f"{tool_name}.options must be a JSON object")
    unknown = options.keys() - option_keys
    if unknown:
        raise ValueError(f"Unknown {tool_name}.options keys: {sorted(unknown)}")
    duplicated = options.keys() & args.keys()
    if duplicated:
        raise ValueError(f"{tool_name} fields given both top-level and in options: {sorted(duplicated)}")
    merged = {key: value for key, value in args.items() if key != "options"}
    merged.update(options)
    return merged


class RpcDispatcher:
    """Unified synchronous business handlers; inbox waiting stays on the async HTTP path."""

    def __init__(
        self,
        db: Database,
        board: BoardService,
        workspace_mgr: WorkspaceManager,
        event_bus: Any | None = None,
    ) -> None:
        self.db = db
        self.board = board
        self.workspace_mgr = workspace_mgr
        self.event_bus = event_bus
        self.native_actions = NativeActionStore(db)
        self.inbox = InboxStore(db, board)
        self.workflow = WorkflowService(db)
        # Without an executor this is the v1.0.3 bounded inline scan; the daemon injects one that caches
        # complete results per DB fingerprint and finishes slow scans in the background.
        self.stale_monitor = StaleEvidenceMonitor(
            self.workflow, self.board.stale_fingerprint, closeout_due_fn=self._closeout_due
        )
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "run_create": self._handle_run_create,
            "run_update": self._handle_run_update,
            "run_list": self._handle_run_list,
            "task_packet_save": self._handle_task_packet_save,
            "task_packet_get": self._handle_task_packet_get,
            "board_post": self._handle_board_post,
            "board_read": self._handle_board_read,
            "board_status": self._handle_board_status,
            "native_action_update": self._handle_native_action_update,
            "board_channel_list": self._handle_board_channel_list,
            "worker_control_ack": self._handle_worker_control_ack,
            "worker_register": self._handle_worker_register,
            "worker_heartbeat": self._handle_worker_heartbeat,
            "worker_status_update": self._handle_worker_status_update,
            "workspace_create": self._handle_workspace_create,
            "workspace_diff": self._handle_workspace_diff,
            "workspace_status": self._handle_workspace_status,
            "workspace_merge_preview": self._handle_workspace_merge_preview,
            "workspace_merge": self._handle_workspace_merge,
            "workspace_cleanup": self._handle_workspace_cleanup,
            "workspace_discard": self._handle_workspace_discard,
            "inbox_send": self._handle_inbox_send,
            "inbox_get": self._handle_inbox_get,
            "inbox_ack": self._handle_inbox_ack,
            "inbox_wait": self._async_wait_required,
            "workflow_step_save": self._handle_workflow_step_save,
            "workflow_step_advance": self._handle_workflow_step_advance,
            "artifact_capture": self._handle_artifact_capture,
            "verification_record": self._handle_verification_record,
            "workflow_review": self._handle_workflow_review,
            "workflow_prepare_dispatch": self._handle_workflow_prepare_dispatch,
            "native_action_record_call": self._handle_native_action_record_call,
            "workflow_author_turn": self._handle_workflow_author_turn,
            "workflow_verifier_turn": self._handle_workflow_verifier_turn,
            "workflow_closeout_run": self._handle_workflow_closeout_run,
            "session_bind": self._handle_session_bind,
            "session_hook_check": self._handle_session_hook_check,
            "tool_advanced": self._handle_tool_advanced,
        }

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(self._handlers.keys())

    def list_tools(self) -> list[dict[str, Any]]:
        """Return MCP tool definitions for tools/list."""
        return get_tool_definitions()

    def get_tool_schema(self, tool_name: str) -> dict[str, Any]:
        """Return inputSchema for a registered RPC tool."""
        for tool in ALL_RPC_DEFINITIONS:
            if tool["name"] == tool_name:
                return dict(tool["inputSchema"])
        raise ValueError(f"Unknown RPC tool: {tool_name!r}")

    def dispatch(
        self, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Validate tool_name and invoke the corresponding handler."""
        args = self.validate_arguments(tool_name, arguments)
        result = self._handlers[tool_name](args)
        self.record_activity(tool_name, args)
        if tool_name in self._STALE_KICK_TOOLS:
            self._kick_stale_monitor(args, result)
        return result

    # Handlers that rewrite step checkpoints inside their own transaction: prewarm the hook's
    # stale-evidence verdict once they have committed (no-op without the daemon's executor).
    _STALE_KICK_TOOLS = frozenset({"workflow_prepare_dispatch", "workflow_author_turn"})

    def _kick_stale_monitor(self, args: dict[str, Any], result: Any) -> None:
        if self.stale_monitor.executor is None:
            return
        try:
            run_id = args.get("run_id") if isinstance(args.get("run_id"), str) else None
            if run_id is None and isinstance(result, dict):
                step = result.get("step")
                run_id = result.get("run_id") or (step.get("run_id") if isinstance(step, dict) else None)
            if run_id is None and isinstance(args.get("step_id"), str):
                run_id = self.workflow.get_step(args["step_id"])["run_id"]
            if isinstance(run_id, str) and run_id:
                self.stale_monitor.kick(run_id)
        except Exception:  # advisory prewarm only
            logger.debug("stale monitor kick skipped for %s", args, exc_info=True)

    # Tool argument naming the *calling* worker (never the target of a coordinator action).
    _CALLER_FIELDS: dict[str, tuple[str, ...]] = {
        "board_post": ("sender",),
        "board_read": ("reader_name",),
        "board_status": ("reader_name",),
        "inbox_wait": ("recipient",),
        "inbox_ack": ("recipient",),
        "workflow_author_turn": ("author", "recipient"),
        "workflow_verifier_turn": ("verifier",),
        "verification_record": ("verifier",),
    }
    _STEP_ROLE_FOR_TOOL: dict[str, str] = {
        "workflow_author_turn": "owner",
        "workflow_verifier_turn": "verifier",
        "artifact_capture": "verifier",
        "verification_record": "verifier",
    }

    def record_activity(self, tool_name: str, args: dict[str, Any]) -> None:
        """Treat a worker's own MCP call as liveness: refresh its heartbeat if it is working.

        Only the identity the caller states for itself counts (board sender/reader, inbox recipient,
        the bound author/verifier of the step it is acting on).  Status never changes and failures
        are swallowed: this is a stall-alert noise reducer, not a gate.
        """
        try:
            run_id = args.get("run_id") if isinstance(args.get("run_id"), str) else None
            names = [args[f] for f in self._CALLER_FIELDS.get(tool_name, ()) if isinstance(args.get(f), str) and args[f].strip()]
            step_role = self._STEP_ROLE_FOR_TOOL.get(tool_name)
            if step_role and isinstance(args.get("step_id"), str) and not names:
                step = self.workflow.get_step(args["step_id"])
                run_id = run_id or step["run_id"]
                names.append(step[step_role])
            if tool_name == "inbox_ack" and run_id is None and isinstance(args.get("message_id"), str):
                with self.db.read_connection() as conn:
                    row = conn.execute("SELECT run_id FROM inbox_messages WHERE id=?", (args["message_id"],)).fetchone()
                run_id = row["run_id"] if row else None
            if tool_name == "workflow_review":
                run_id = self.workflow.get_step(args["step_id"])["run_id"]
                names = [w["name"] for w in self.db.list_workers(run_id=run_id) if w["agent_id"] == args["agent_id"]]
            if not run_id:
                return
            for name in dict.fromkeys(name.strip() for name in names):
                self.db.touch_worker_activity(run_id, name)
        except Exception:  # noqa: BLE001 - liveness hints must never fail the business call
            return

    def validate_arguments(self, tool_name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        """Reject missing/unknown fields at the common HTTP/MCP boundary."""
        if tool_name not in self._handlers:
            raise ValueError(f"Unknown RPC tool: {tool_name!r}")
        if arguments is None:
            args: dict[str, Any] = {}
        elif isinstance(arguments, dict):
            args = arguments
        else:
            raise ValueError("Tool arguments must be a JSON object")
        args = _fold_options(tool_name, args)
        schema = next(tool["inputSchema"] for tool in ALL_RPC_DEFINITIONS if tool["name"] == tool_name)
        properties = schema["properties"]
        unknown = args.keys() - properties.keys()
        if unknown:
            raise ValueError(f"Unknown arguments for {tool_name}: {sorted(unknown)}")
        missing = set(schema.get("required", [])) - set(args)
        if missing:
            raise ValueError(f"Missing required arguments for {tool_name}: {sorted(missing)}")
        for key, value in args.items():
            if properties[key].get("type") == "boolean" and not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
        return args

    # Alias for callers using call_tool()
    call_tool = dispatch

    def _handle_tool_advanced(self, args: dict[str, Any]) -> dict[str, Any]:
        """Describe or invoke one advanced-tier primitive through the normal validation path."""
        name = self._require_str(args, "tool").strip()
        if name not in ADVANCED_TOOL_NAMES:
            raise ValueError(f"tool_advanced only proxies advanced-tier tools: {sorted(ADVANCED_TOOL_NAMES)}")
        if "arguments" not in args or args["arguments"] is None:
            definition = next(tool for tool in TOOL_DEFINITIONS if tool["name"] == name)
            return {
                "tool": name,
                "description": definition.get("description", ""),
                "inputSchema": definition["inputSchema"],
            }
        if not isinstance(args["arguments"], dict):
            raise ValueError("tool_advanced.arguments must be a JSON object")
        return self.dispatch(name, args["arguments"])

    def _emit(
        self, event: str, data: dict[str, Any], *, run_id: str | None = None
    ) -> None:
        if self.event_bus is None:
            return
        if hasattr(self.event_bus, "publish"):
            try:
                self.event_bus.publish(event, data, run_id=run_id)
            except TypeError:
                self.event_bus.publish(event, data)
        elif hasattr(self.event_bus, "emit"):
            self.event_bus.emit(event, data)

    @staticmethod
    def _require_str(args: dict[str, Any], key: str) -> str:
        val = args.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Missing or invalid required string argument {key!r}")
        return val

    def _sync_run_agent_models(self, run_id: str) -> dict[str, dict[str, Any]]:
        """Snapshot live Codex thread model metadata for run workers and their L2+ subagents."""
        run = self.db.get_run(run_id)
        if not run or not run.get("session_id"):
            return {}

        session_id = str(run["session_id"])
        root_thread = codex_bridge.get_thread_meta(session_id)
        subagents = codex_bridge.get_session_subagents(session_id)
        workers = self.db.list_workers(run_id=run_id)
        if not workers:
            return {}

        by_id: dict[str, dict[str, Any]] = {}
        depth1_by_path: dict[str, list[dict[str, Any]]] = {}
        children_by_parent: dict[str, list[dict[str, Any]]] = {}

        for node in subagents:
            tid = _clean_opt_str(node.get("thread_id"))
            if not tid:
                continue
            by_id[tid] = node
            node_path = _clean_opt_str(node.get("agent_path"))
            if node.get("depth") == 1 and node_path:
                depth1_by_path.setdefault(node_path, []).append(node)
            parent_tid = _clean_opt_str(node.get("parent_thread_id"))
            if parent_tid:
                children_by_parent.setdefault(parent_tid, []).append(node)

        refreshed: dict[str, dict[str, Any]] = {}
        subagent_rows: list[dict[str, Any]] = []
        seen_subagent_tids: set[str] = set()

        spawn_windows = self.db.confirmed_spawn_windows(run_id) if subagents else {}
        for worker in workers:
            matched, matched_thread_id = codex_bridge.match_worker_thread(
                worker,
                session_id=session_id,
                root_thread=root_thread,
                by_id=by_id,
                depth1_by_path=depth1_by_path,
                spawn_window=spawn_windows.get(worker["name"]),
            )
            if matched is None or not matched_thread_id:
                refreshed[worker["name"]] = worker
                continue

            updated_worker = self.db.update_worker_model_meta(
                worker["id"],
                codex_thread_id=matched_thread_id,
                model=_clean_opt_str(matched.get("model")),
                reasoning_effort=_clean_opt_str(matched.get("reasoning_effort")),
                model_provider=_clean_opt_str(matched.get("model_provider")),
            )
            refreshed[worker["name"]] = (
                updated_worker if updated_worker is not None else worker
            )

            if matched_thread_id != session_id:
                queue = deque(children_by_parent.get(matched_thread_id, ()))
                visited = {matched_thread_id}
                while queue:
                    child = queue.popleft()
                    child_tid = _clean_opt_str(child.get("thread_id"))
                    if not child_tid or child_tid in visited:
                        continue
                    visited.add(child_tid)
                    depth = int(child.get("depth") or 0)
                    if depth >= 2 and child_tid not in seen_subagent_tids:
                        seen_subagent_tids.add(child_tid)
                        subagent_rows.append(
                            {
                                "thread_id": child_tid,
                                "parent_worker_id": worker["id"],
                                "parent_thread_id": (
                                    _clean_opt_str(child.get("parent_thread_id"))
                                    or matched_thread_id
                                ),
                                "depth": depth,
                                "agent_path": child.get("agent_path") or "",
                                "agent_role": child.get("agent_role"),
                                "agent_nickname": child.get("agent_nickname"),
                                "model": child.get("model"),
                                "reasoning_effort": child.get("reasoning_effort"),
                                "model_provider": child.get("model_provider"),
                                "edge_status": child.get("edge_status"),
                                "created_at": child.get("created_at"),
                                "updated_at": child.get("updated_at"),
                            }
                        )
                    queue.extend(children_by_parent.get(child_tid, ()))

        if subagent_rows:
            self.db.upsert_worker_subagents(run_id, subagent_rows)

        return refreshed

    # ------------------------------------------------------------------
    # Run & Task Packet Handlers
    # ------------------------------------------------------------------

    def _handle_run_create(self, args: dict[str, Any]) -> dict[str, Any]:
        mode = self._require_str(args, "mode").strip()
        title = self._require_str(args, "title").strip()
        project_root, project_id = args.get("project_root"), args.get("project_id")
        session_id = args.get("session_id")
        if session_id is not None:
            session_id = self._require_str(args, "session_id").strip()
        on_active_session_run = str(args.get("on_active_session_run") or "reject").strip()
        if on_active_session_run not in {"reject", "archive_previous", "allow_parallel"}:
            raise ValueError(
                f"Invalid on_active_session_run {on_active_session_run!r}; "
                "expected one of ['allow_parallel', 'archive_previous', 'reject']"
            )
        turn_id, trigger_prompt = args.get("turn_id"), args.get("trigger_prompt")
        execution_root = args.get("execution_root") or ""
        project_fields = None

        thread = None
        if project_id is None and project_root is None and session_id:
            thread = codex_bridge.get_thread_meta(session_id)
            if thread:
                project_root = thread["codex_project_root"] or thread["cwd"] or None

        if project_root is not None and project_id is None:
            requested_root = Path(project_root).resolve(strict=False)
            root = requested_root
            is_git = args.get("is_git")
            if is_git is None:
                is_git = self._is_git_project_root(root)
            codex = codex_bridge.resolve_codex_project_for_path(root)
            codex_root = Path(codex["root_path"]).resolve(strict=False) if codex else None
            registered = None

            if not is_git and not (root / ".git").exists() and root != codex_root:
                registered_parents = [
                    (path, project)
                    for project in self.db.list_projects()
                    if project["project_kind"] == "workspace"
                    and (path := Path(project["root_path"]).resolve(strict=False)) in root.parents
                ]
                if registered_parents:
                    root, registered = max(registered_parents, key=lambda parent: len(parent[0].parts))
                if codex_root in requested_root.parents and (root == requested_root or root in codex_root.parents):
                    root = codex_root
                    registered = self.db.get_project_by_root(root)
                if root != requested_root:
                    execution_root = execution_root or str(requested_root)
                    is_git = registered["is_git"] if registered else self._is_git_project_root(root)

            codex_id = codex["project_id"] if codex else None
            codex_name = codex["name"] if codex else None
            if registered:
                codex_id = codex_id or registered["codex_project_id"]
                codex_name = codex_name or registered["codex_project_name"]
            if thread and not codex:
                codex_id = thread["codex_project_id"] or codex_id
                codex_name = thread["codex_project_name"] or codex_name

            name = (args.get("project_name") or "").strip() or None
            if root != requested_root:
                name = codex_name or (registered["name"] if registered else None)
            elif name is None and (root == codex_root or thread):
                name = codex_name
            project_fields = (root, name, is_git, codex_id, codex_name)

        prefetched_codex_roots: frozenset[Path] | None = None
        if project_fields is not None:
            prefetched_codex_roots = frozenset(
                _project_path(item["root_path"])
                for item in codex_bridge.list_codex_projects()
            )

        previous_run_id = None
        superseded_entries: list[tuple[dict[str, Any], dict[str, Any]]] = []
        other_active_session_runs: list[dict[str, Any]] = []
        other_active_runs_same_root: list[dict[str, Any]] = []
        with self.db.transaction() as conn:
            if project_fields is not None:
                root, name, is_git, codex_id, codex_name = project_fields
                project_id = self.db.ensure_project(
                    root,
                    name=name,
                    is_git=is_git,
                    codex_project_id=codex_id,
                    codex_project_name=codex_name,
                    _codex_roots=prefetched_codex_roots,
                )["id"]
            project = self.db.get_project(project_id) if project_id else None
            resolved_exec_root = (
                resolve_execution_root(execution_root, project["root_path"])
                if project is not None
                else (str(Path(execution_root).resolve(strict=False)) if execution_root else "")
            )
            if session_id and project is not None:
                canonical_project_id = project["canonical_project_id"] or project["id"]
                eff_root = resolved_exec_root or project["root_path"]
                conflicting_runs = self.db.find_active_session_runs_for_root_in_tx(
                    conn,
                    session_id=session_id,
                    canonical_project_id=canonical_project_id,
                    normalized_root=_normalized_root(eff_root),
                )
                if conflicting_runs:
                    if on_active_session_run == "reject":
                        raise _same_root_conflict_error(conn, session_id, eff_root, conflicting_runs)
                    if on_active_session_run == "archive_previous":
                        for old_run in conflicting_runs:
                            archived_run, old_effects = self.db._update_run_in_tx(
                                conn,
                                old_run["id"],
                                status="archived",
                                confirm_workers_stopped=False,
                                force_resolve_controls=False,
                                reason=f"Superseded by new run {title!r}",
                            )
                            superseded_entries.append((archived_run, old_effects))
                    else:
                        other_active_session_runs = [_active_run_entry(conn, r) for r in conflicting_runs]
            elif project is not None and str(args.get("status") or "active") == "active":
                # No session to guard: warn (never reject) about other active runs on the same root.
                other_active_runs_same_root = [
                    _active_run_entry(conn, r)
                    for r in self.db.find_active_session_runs_for_root_in_tx(
                        conn,
                        session_id=None,
                        canonical_project_id=project["canonical_project_id"] or project["id"],
                        normalized_root=_normalized_root(resolved_exec_root or project["root_path"]),
                    )
                ]

            turn = None
            if session_id:
                turn = self.db.get_session_turn(session_id, turn_id) if turn_id else None
                if turn_id is None:
                    turns = self.db.list_session_turns(session_id)
                    if turns and project:
                        candidate = turns[0]
                        cwd = candidate["cwd"]
                        scope = Path(project["root_path"]).resolve(strict=False)
                        if (not cwd or Path(cwd).resolve(strict=False).is_relative_to(scope)) and not \
                                self.db.has_run_trigger(session_id, candidate["turn_id"]):
                            turn = candidate
                            turn_id = turn["turn_id"]
                if turn:
                    previous_run_id = turn["active_run_id"]
                    if trigger_prompt is None:
                        trigger_prompt = turn["prompt_preview"]
            trigger_model = _clean_opt_str(turn.get("model")) if turn else None
            trigger_reasoning_effort = _clean_opt_str(turn.get("reasoning_effort")) if turn else None
            if session_id and (not trigger_model or not trigger_reasoning_effort):
                live_model, live_effort = _resolve_live_model_and_effort(session_id, trigger_model)
                if not trigger_model:
                    trigger_model = live_model
                if not trigger_reasoning_effort and trigger_model and live_model == trigger_model:
                    trigger_reasoning_effort = live_effort
                if turn and (
                    (not _clean_opt_str(turn.get("model")) and trigger_model)
                    or (not _clean_opt_str(turn.get("reasoning_effort")) and trigger_reasoning_effort)
                ):
                    self.db.update_session_turn_model(
                        session_id,
                        turn["turn_id"],
                        model=trigger_model,
                        reasoning_effort=trigger_reasoning_effort,
                    )
            run = self.db.create_run(
                mode=mode,
                title=title,
                project_id=project_id,
                status=str(args.get("status") or "active"),
                metadata=args.get("metadata"),
                session_id=session_id,
                turn_id=turn_id,
                trigger_prompt=trigger_prompt if trigger_prompt is not None else "",
                execution_root=resolved_exec_root,
                trigger_model=trigger_model,
                trigger_reasoning_effort=trigger_reasoning_effort,
            )
            source_root = str(self.workspace_mgr.run_source_root(run["id"]))
            project_root = self.db.get_project(run["project_id"])["root_path"]

        superseded_runs: list[dict[str, Any]] = []
        for archived_run, old_effects in superseded_entries:
            old_id = archived_run["id"]
            refreshed = self._sync_run_agent_models(old_id)
            for stopped_w in old_effects["stopped_workers"]:
                self._emit(
                    "worker_updated",
                    {"run_id": old_id, "worker": refreshed.get(stopped_w["name"], stopped_w)},
                    run_id=old_id,
                )
            self._emit("run_updated", {"run_id": old_id, "run": archived_run}, run_id=old_id)
            sid_set = list(
                dict.fromkeys(
                    ([session_id] if session_id else [])
                    + ([archived_run["session_id"]] if archived_run.get("session_id") else [])
                    + list(old_effects["demoted_session_ids"])
                )
            )
            for sid in sid_set:
                self._emit("session_updated", {"run_id": old_id, "session_id": sid}, run_id=old_id)
            superseded_runs.append({
                "run_id": old_id,
                "title": archived_run["title"],
                "status": archived_run["status"],
                "stopped_workers": [w["name"] for w in old_effects["stopped_workers"]],
                "residuals": self.run_residuals(old_id),
            })

        self._emit("run_updated", {"run_id": run["id"], "run": run}, run_id=run["id"])
        if session_id:
            self._emit("session_updated", {"run_id": run["id"], "session_id": session_id}, run_id=run["id"])
            if previous_run_id and previous_run_id != run["id"]:
                self._emit("session_updated", {"run_id": previous_run_id, "session_id": session_id,
                                               "turn_id": turn_id}, run_id=previous_run_id)
        result: dict[str, Any] = {
            **run,
            "project_root": project_root,
            "source_root": source_root,
            "cli_executables": _discover_cli_executables(),
        }
        if superseded_runs:
            result["superseded_runs"] = superseded_runs
        if other_active_session_runs:
            result["other_active_session_runs"] = other_active_session_runs
        if other_active_runs_same_root:
            result["other_active_runs_same_root"] = other_active_runs_same_root
        return result

    @staticmethod
    def _is_git_project_root(root: Path) -> bool:
        if not root.is_dir():
            return False
        is_git, repo_root, _, _ = WorkspaceManager._detect_git_repo(root)
        return is_git and repo_root == root

    def close_active_run(self, args: dict[str, Any]) -> dict[str, Any]:
        """run_update for the web console's manual close: 409 unless the run is still active."""
        return self._handle_run_update(self.validate_arguments("run_update", args), require_active=True)

    def _handle_run_update(self, args: dict[str, Any], *, require_active: bool = False) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        try:
            run, effects = self.db.update_run_with_effects(
                run_id,
                status=args.get("status"),
                title=args.get("title"),
                metadata=args.get("metadata"),
                confirm_workers_stopped=bool(args.get("confirm_workers_stopped", False)),
                force_resolve_controls=bool(args.get("force_resolve_controls", False)),
                expected_working_workers=args.get("expected_working_workers"),
                expected_pending_control_ids=args.get("expected_pending_control_ids"),
                reason=args.get("reason"),
                require_active=require_active,
            )
        except StaleVerificationEvidence as exc:
            # The completion gate ran inside the (now rolled back) transaction; add the changed paths outside it.
            stale = self.workflow.stale_completion_evidence(run_id)
            if not stale:
                raise
            raise StaleVerificationEvidence(stale_evidence_message(stale)) from exc
        refreshed = self._sync_run_agent_models(run_id)
        for ctrl in effects["resolved_controls"]:
            self._emit(
                "worker_control_updated",
                {"run_id": run_id, "control_request": ctrl},
                run_id=run_id,
            )
        for stopped_w in effects["stopped_workers"]:
            self._emit(
                "worker_updated",
                {"run_id": run_id, "worker": refreshed.get(stopped_w["name"], stopped_w)},
                run_id=run_id,
            )
        self._emit("run_updated", {"run_id": run["id"], "run": run}, run_id=run["id"])
        status_changed = args.get("status") is not None and run["status"] != effects["previous_status"]
        if status_changed or effects["demoted_session_ids"]:
            session_ids = list(
                dict.fromkeys(
                    ([run["session_id"]] if run.get("session_id") else [])
                    + list(effects["demoted_session_ids"])
                )
            )
            for sid in session_ids:
                self._emit("session_updated", {"run_id": run["id"], "session_id": sid}, run_id=run["id"])
        result: dict[str, Any] = {**run, "cli_executables": _discover_cli_executables()}
        if args.get("status") in {"archived", "failed", "completed"}:
            result["residuals"] = self.run_residuals(run_id)
            result["stopped_workers"] = [w["name"] for w in effects["stopped_workers"]]
            if effects["resolved_controls"]:
                result["resolved_controls"] = effects["resolved_controls"]
        return result

    def _handle_run_list(self, args: dict[str, Any]) -> dict[str, Any]:
        runs = self.db.list_runs(
            project_id=args.get("project_id"),
            status=args.get("status"),
            mode=args.get("mode"),
            limit=int(args.get("limit") or 100),
        )
        return {"runs": runs, "count": len(runs)}

    def _handle_task_packet_save(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        title = self._require_str(args, "title")
        goal = self._require_str(args, "goal")
        pkt = self.db.save_task_packet(
            run_id,
            title=title,
            goal=goal,
            file_ownership=args.get("file_ownership"),
            acceptance_criteria=args.get("acceptance_criteria"),
            status=str(args.get("status") or "frozen"),
            locked_decisions=args.get("locked_decisions"),
            non_goals=args.get("non_goals"),
            shared_readonly_paths=args.get("shared_readonly_paths"),
            interface_contracts=args.get("interface_contracts"),
        )
        self._emit(
            "task_packet_updated",
            {"run_id": run_id, "task_packet": pkt},
            run_id=run_id,
        )
        return pkt

    def _handle_task_packet_get(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        if self.db.get_run(run_id) is None:
            raise NotFoundError(f"Run not found: {run_id}")
        raw_ver = args.get("version")
        version = int(raw_ver) if raw_ver is not None else None
        pkt = self.db.get_task_packet(run_id, version=version)
        if pkt is None:
            return {"run_id": run_id, "found": False, "task_packet": None}
        return {"found": True, "task_packet": pkt, **pkt}

    # ------------------------------------------------------------------
    # Message Board & Worker Lifecycle Handlers
    # ------------------------------------------------------------------

    def _handle_board_post(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        sender = self._require_str(args, "sender")
        pointer = self.board.board_post(
            run_id,
            sender,
            summary=str(args.get("summary") or ""),
            body_md=str(args.get("body_md") or ""),
            channel=str(args.get("channel") or "main"),
            sender_role=str(args.get("sender_role") or ""),
            mentions=args.get("mentions"),
            msg_type=str(args.get("msg_type") or "info"),
        )
        full_msg = self.board.get_message(int(pointer["seq"]))
        if full_msg is not None:
            self._emit(
                "board_message",
                {"run_id": run_id, "message": full_msg},
                run_id=run_id,
            )
        wake = self._mention_wake_route(run_id, sender, pointer["mentions"])
        if wake is not None:
            pointer = {**pointer, **wake}
        return pointer

    def _mention_wake_route(self, run_id: str, sender: str, mentions: Any) -> dict[str, Any] | None:
        """Reserved host-wake switch: say how @mentioned bound workers get woken (advisory only)."""
        if not isinstance(mentions, list) or not mentions:
            return None
        targets = []
        for name in dict.fromkeys(m for m in mentions if isinstance(m, str) and m.strip() and m != sender):
            worker = self.db.get_worker_by_name(run_id, name)
            if worker is not None and worker.get("agent_id"):
                targets.append({"name": name, "agent_id": worker["agent_id"]})
        if not targets:
            return None
        status = host_features.host_wake_status()
        route = {"wake_route": status["route"], "wake_targets": targets}
        if status["route"] == host_features.ROUTE_RELAY:
            route["wake_hint"] = "Coordinator relays: followup_task when idle, send_message when running."
        return route

    def _handle_board_read(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        raw_since = args.get("since_seq")
        return self.board.board_read(
            run_id,
            since_seq=int(raw_since) if raw_since is not None else None,
            channel=args.get("channel"),
            mention=args.get("mention"),
            reader_name=args.get("reader_name"),
            advance_cursor=bool(args.get("advance_cursor", False)),
            limit=int(args.get("limit") or 100),
        )

    def _handle_board_status(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        compact = args.get("compact", False)
        if type(compact) is not bool:
            raise ValueError("compact must be a boolean")
        include_ws = args.get("include_workspaces")
        if include_ws is not None and type(include_ws) is not bool:
            raise ValueError("include_workspaces must be a boolean when provided")
        controls_only = args.get("controls_only", False)
        if type(controls_only) is not bool:
            raise ValueError("controls_only must be a boolean")
        return self.board.board_status(
            run_id,
            reader_name=args.get("reader_name"),
            compact=compact,
            include_workspaces=include_ws,
            controls_only=controls_only,
        )

    def _handle_board_channel_list(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        return self.board.board_channel_list(run_id)

    def _handle_worker_control_ack(self, args: dict[str, Any]) -> dict[str, Any]:
        request = self.db.worker_control_ack(self._require_str(args, "request_id"), self._require_str(args, "outcome"), self._require_str(args, "result"))
        self._emit("worker_control_updated", {"run_id": request["run_id"], "control_request": request}, run_id=request["run_id"])
        if request["status"] == "applied":
            worker = self.db.get_worker(request["worker_id"])
            self._emit("worker_updated", {"run_id": request["run_id"], "worker": worker}, run_id=request["run_id"])
        return request

    def _handle_worker_register(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        name = self._require_str(args, "name")
        role = self._require_str(args, "role")
        raw_threshold = args.get("stall_threshold_sec")
        effort_plan = normalize_effort_plan(args["effort_plan"]) if args.get("effort_plan") is not None else None
        worker = self.board.worker_register(
            run_id,
            name,
            role,
            agent_id=args.get("agent_id"),
            task_name=args.get("task_name"),
            pending_agent_path=args.get("pending_agent_path"),
            status=str(args.get("status") or "waiting"),
            workspace_id=args.get("workspace_id"),
            current_task=str(args.get("current_task") or ""),
            stall_threshold_sec=(
                int(raw_threshold) if raw_threshold is not None else None
            ),
        )
        if effort_plan is not None:
            self.db.set_worker_effort(run_id, worker["name"], plan=effort_plan)
        refreshed = self._sync_run_agent_models(run_id)
        worker = refreshed.get(worker["name"]) or self.db.get_worker_by_name(run_id, worker["name"]) or worker
        self._emit(
            "worker_updated",
            {"run_id": worker["run_id"], "worker": worker},
            run_id=worker["run_id"],
        )
        return worker

    def _handle_worker_heartbeat(self, args: dict[str, Any]) -> dict[str, Any]:
        worker = self.board.worker_heartbeat(
            run_id=args.get("run_id"),
            worker_name=args.get("worker_name"),
            worker_id=args.get("worker_id"),
            current_task=args.get("current_task"),
            status=args.get("status"),
        )
        refreshed = self._sync_run_agent_models(worker["run_id"])
        worker = refreshed.get(worker["name"], worker)
        self._emit(
            "worker_updated",
            {"run_id": worker["run_id"], "worker": worker},
            run_id=worker["run_id"],
        )
        return worker

    def _handle_worker_status_update(self, args: dict[str, Any]) -> dict[str, Any]:
        status = self._require_str(args, "status")
        worker = self.board.worker_status_update(
            run_id=args.get("run_id"),
            worker_name=args.get("worker_name"),
            status=status,
            worker_id=args.get("worker_id"),
            current_task=args.get("current_task"),
            workspace_id=args.get("workspace_id"),
        )
        refreshed = self._sync_run_agent_models(worker["run_id"])
        worker = refreshed.get(worker["name"], worker)
        self._emit(
            "worker_updated",
            {"run_id": worker["run_id"], "worker": worker},
            run_id=worker["run_id"],
        )
        return worker

    @staticmethod
    def _async_wait_required(args: dict[str, Any]) -> dict[str, Any]:
        del args
        raise ValueError("inbox_wait requires the asynchronous /api/rpc path")

    def _normalize_group_members_and_result(
        self,
        action: str,
        members: list[Any] | None,
        raw_payload: Any,
    ) -> tuple[list[dict[str, Any]] | None, str | None]:
        """Strip extra per-member helper keys and normalize grouped spawn_agent payloads."""
        if not isinstance(members, list) or not members:
            if isinstance(raw_payload, str):
                return members, raw_payload
            if raw_payload is None:
                return members, None
            return members, json.dumps(raw_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

        op = action.removesuffix("_group")
        allowed_keys = (
            {"source_type", "source_id", "source_digest"}
            if op == "claim"
            else ({"action_id", "expected_revision"} if op == "reconcile" else {"action_id", "expected_revision", "claim_token"})
        )
        clean_members: list[dict[str, Any]] = []
        member_rows: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        has_spawn = False
        for item in members:
            if not isinstance(item, dict):
                clean_members.append(item)
                member_rows.append(({}, None))
                continue
            clean_members.append({k: v for k, v in item.items() if k in allowed_keys})
            row = None
            aid = item.get("action_id")
            if op != "claim" and isinstance(aid, str) and aid.strip():
                try:
                    row = self.native_actions.get(aid.strip())
                    if row.get("action_type") == "spawn_agent":
                        has_spawn = True
                except Exception:
                    row = None
            member_rows.append((item, row))

        parsed_payload: Any = raw_payload
        if isinstance(raw_payload, str):
            try:
                parsed_payload = json.loads(raw_payload)
            except ValueError:
                parsed_payload = raw_payload

        if has_spawn and op in {"record", "reconcile"}:
            if isinstance(parsed_payload, dict) and isinstance(parsed_payload.get("agents"), list):
                return clean_members, json.dumps(parsed_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            unwrapped_list: list[Any] | None = parsed_payload if isinstance(parsed_payload, list) else None
            if unwrapped_list is None and isinstance(parsed_payload, dict):
                for wrap_k in ("spawned", "results", "items"):
                    if isinstance(parsed_payload.get(wrap_k), list):
                        unwrapped_list = parsed_payload[wrap_k]
                        break
            synthesized_agents: list[dict[str, Any]] = []
            for idx, (orig_m, row) in enumerate(member_rows):
                if row is None or row.get("action_type") != "spawn_agent":
                    continue
                snap = row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {}
                expected_path = snap.get("pending_agent_path") or snap.get("agent_id") or ""
                recipient = row.get("recipient") or ""
                t_name = expected_path.removeprefix("/root/") if expected_path.startswith("/root/") else recipient
                entry: dict[str, Any] | None = None
                if isinstance(orig_m.get("agent_id"), str) and orig_m["agent_id"].strip():
                    entry = {"agent_path": expected_path, "agent_id": orig_m["agent_id"].strip()}
                elif isinstance(orig_m.get("raw_response"), dict):
                    rr = orig_m["raw_response"]
                    entry = {
                        "agent_path": rr.get("agent_path") or rr.get("path") or expected_path,
                        "agent_id": rr.get("agent_id") or rr.get("id") or expected_path,
                    }
                elif unwrapped_list is not None:
                    matched_item = None
                    for cand in unwrapped_list:
                        if isinstance(cand, dict) and (
                            cand.get("agent_path") == expected_path
                            or cand.get("path") == expected_path
                            or cand.get("canonical_path") == expected_path
                            or cand.get("task_name") in {expected_path, t_name}
                            or cand.get("agent_name") in {expected_path, t_name, recipient}
                            or cand.get("recipient") == recipient
                            or cand.get("action_id") == row["action_id"]
                            or cand.get("agent_id") == expected_path
                        ):
                            matched_item = cand
                            break
                    if matched_item is not None:
                        entry = {
                            **matched_item,
                            "agent_path": (
                                matched_item.get("agent_path")
                                or matched_item.get("path")
                                or matched_item.get("canonical_path")
                                or expected_path
                            ),
                        }
                    elif len(unwrapped_list) == len(member_rows) and idx < len(unwrapped_list):
                        pos = unwrapped_list[idx]
                        if isinstance(pos, dict):
                            entry = {
                                **pos,
                                "agent_path": pos.get("agent_path") or pos.get("path") or expected_path,
                            }
                        elif isinstance(pos, str) and pos.strip():
                            entry = {"agent_path": expected_path, "agent_id": pos.strip()}
                elif isinstance(parsed_payload, dict):
                    for key_cand in (row["action_id"], expected_path, recipient, t_name):
                        if key_cand and key_cand in parsed_payload:
                            mapped_val = parsed_payload[key_cand]
                            if isinstance(mapped_val, dict):
                                entry = {
                                    **mapped_val,
                                    "agent_path": mapped_val.get("agent_path") or mapped_val.get("path") or expected_path,
                                }
                            elif isinstance(mapped_val, str) and mapped_val.strip():
                                entry = {"agent_path": expected_path, "agent_id": mapped_val.strip()}
                            break
                if entry is None and expected_path and isinstance(parsed_payload, dict):
                    # Pre-frozen pending_agent_path confirmed as a batch (e.g. {"spawned": N}).
                    entry = {"agent_path": expected_path, "agent_id": expected_path}
                if entry is not None:
                    synthesized_agents.append(entry)
            if synthesized_agents:
                return clean_members, json.dumps(
                    {"agents": synthesized_agents}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )

        if isinstance(raw_payload, str):
            return clean_members, raw_payload
        if raw_payload is None:
            return clean_members, None
        return clean_members, json.dumps(raw_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def _handle_native_action_update(self, args: dict[str, Any]) -> dict[str, Any]:
        call_args = dict(args)
        action_name = str(call_args.get("action") or "")
        if action_name.endswith("_group") and isinstance(call_args.get("members"), list):
            clean_members, norm_result = self._normalize_group_members_and_result(
                action_name, call_args["members"], call_args.get("result")
            )
            call_args["members"] = clean_members
            if norm_result is not None:
                call_args["result"] = norm_result
        result = self.native_actions.update(**call_args)
        if 'group_id' in result:
            run_id = result['members'][0]['run_id']
            event = {'run_id': run_id, 'group_id': result['group_id'], 'members': [
                {'action_id': member['action_id'], 'status': member['status']} for member in result['members']]}
            if action_name in {'record_group', 'reconcile_group'} and any(
                m.get('action_type') == 'spawn_agent' for m in result['members']
            ):
                refreshed = self._sync_run_agent_models(run_id)
                for member in result['members']:
                    if member.get('action_type') == 'spawn_agent':
                        w = refreshed.get(member['recipient']) or self.db.get_worker_by_name(run_id, member['recipient'])
                        if w is not None:
                            self._emit('worker_updated', {'run_id': run_id, 'worker': w}, run_id=run_id)
                self._emit('workflow_updated', {'run_id': run_id}, run_id=run_id)
        else:
            run_id = result['run_id']
            event = {'run_id': run_id, 'action_id': result['action_id'], 'status': result['status']}
            if result.get('action_type') == 'spawn_agent' and args.get('action') in {'record', 'reconcile'}:
                refreshed = self._sync_run_agent_models(run_id)
                worker = refreshed.get(result['recipient']) or self.db.get_worker_by_name(run_id, result['recipient'])
                if worker is not None:
                    self._emit('worker_updated', {'run_id': run_id, 'worker': worker}, run_id=run_id)
                self._emit('workflow_updated', {'run_id': run_id}, run_id=run_id)
        self._emit('native_action_updated', event, run_id=run_id)
        return result

    def _handle_inbox_send(self, args: dict[str, Any]) -> dict[str, Any]:
        result = self.inbox.send(**args)
        if not result["duplicate"]:
            message = result["message"]
            self._emit("inbox_updated", {"run_id": message["run_id"], "message": message}, run_id=message["run_id"])
        return result

    def _handle_inbox_get(self, args: dict[str, Any]) -> dict[str, Any]:
        if set(args) == {"message_id"}:
            return self.inbox.get(self._require_str(args, "message_id"))
        if set(args) != {"run_id", "sender", "message_key"}:
            raise ValueError("inbox_get requires either message_id or run_id, sender and message_key")
        return self.inbox.lookup_dispatch(
            self._require_str(args, "run_id").strip(),
            self._require_str(args, "sender").strip(),
            self._require_str(args, "message_key").strip(),
        )

    def _handle_inbox_ack(self, args: dict[str, Any]) -> dict[str, Any]:
        message = self.inbox.ack(**args)
        self._emit("inbox_updated", {"run_id": message["run_id"], "message": message}, run_id=message["run_id"])
        return message

    def _resolve_step_dependencies(self, run_id: str, raw_deps: Any) -> list[str] | None:
        if raw_deps is None:
            return None
        if not isinstance(raw_deps, list):
            raise ValueError("dependencies must be a list of step IDs or step_keys")
        existing_steps = [s for s in self.workflow._steps_light(run_id) if not is_superseded_step(s)]
        by_id = {s["id"]: s["id"] for s in existing_steps}
        by_key = {s["step_key"]: s["id"] for s in existing_steps}
        resolved: list[str] = []
        for dep in raw_deps:
            if not isinstance(dep, str) or not dep.strip():
                raise ValueError("Each dependency must be a non-empty string")
            clean = dep.strip()
            resolved.append(by_id.get(clean) or by_key.get(clean) or clean)
        return resolved

    def _handle_workflow_step_save(self, args: dict[str, Any]) -> dict[str, Any]:
        call_args = dict(args)
        if call_args.get("dependencies") is not None and isinstance(call_args.get("run_id"), str):
            call_args["dependencies"] = self._resolve_step_dependencies(
                call_args["run_id"].strip(), call_args["dependencies"]
            )
        step = _strip_step_manifests(self.workflow.step_save(**call_args))
        run_id = step["run_id"]
        self._emit("workflow_updated", {"run_id": run_id, "step": step}, run_id=run_id)
        run = self.db.get_run(run_id)
        if run and run["session_id"]:
            self._emit("session_updated", {"run_id": run_id, "session_id": run["session_id"]}, run_id=run_id)
        return step

    def _handle_workflow_step_advance(self, args: dict[str, Any]) -> dict[str, Any]:
        step = _strip_step_manifests(self.workflow.step_advance(**args))
        self._emit("workflow_updated", {"run_id": step["run_id"], "step": step}, run_id=step["run_id"])
        if step.get("state") == "done":
            self.stale_monitor.kick(step["run_id"])
        return step

    def _handle_artifact_capture(self, args: dict[str, Any]) -> dict[str, Any]:
        artifact = self.workflow.capture(**args)
        step = self.workflow.get_step(artifact["step_id"])
        run_id = step["run_id"]
        verifier = step["verifier"]
        result = _strip_artifact_manifests(artifact)
        self._emit("workflow_updated", {"run_id": run_id, "artifact": result}, run_id=run_id)
        # Include CLI executables and ready-to-run verify template outside workspace root.
        cli_exes = _discover_cli_executables()
        verify_exe = cli_exes.get("verify")
        result["verify_executable"] = verify_exe
        result["cli_executables"] = cli_exes
        manifest_path = result.get("manifest_path")
        if manifest_path:
            suggested_out = str((self.db.settings.data_dir / "verification-receipts" / result["id"]).resolve())
            exe_or_name = verify_exe or "tri-orchestrator-verify"
            hb_url = (
                f"{self.db.settings.base_url}/api/runs/"
                f"{urllib.parse.quote(run_id, safe='')}/workers/"
                f"{urllib.parse.quote(verifier, safe='')}/heartbeat"
            )
            result["verify_argv_template"] = [
                exe_or_name, "--manifest", manifest_path, "--output-dir", suggested_out,
                "--heartbeat-url", hb_url,
            ]
            result["verify_command_hint"] = (
                f'"{exe_or_name}" --manifest "{manifest_path}" --output-dir "{suggested_out}" --heartbeat-url "{hb_url}"'
            )
        else:
            result["verify_argv_template"] = None
            result["verify_command_hint"] = None
        return result

    def _handle_verification_record(self, args: dict[str, Any]) -> dict[str, Any]:
        verification = self.workflow.record(**args)
        run_id = self.workflow.get_step(verification["step_id"])["run_id"]
        self._emit("workflow_updated", {"run_id": run_id, "verification": verification}, run_id=run_id)
        return verification

    def _handle_workflow_review(self, args: dict[str, Any]) -> dict[str, Any]:
        finding = self.workflow.review(**args)
        run_id = self.workflow.get_step(args['step_id'])['run_id']
        self._emit('workflow_updated', {'run_id': run_id, 'finding': finding}, run_id=run_id)
        return finding

    # ------------------------------------------------------------------
    # Isolated Workspace Handlers
    # ------------------------------------------------------------------

    def _handle_workspace_create(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id")
        worker_name = self._require_str(args, "worker_name")
        ws = self.workspace_mgr.workspace_create(
            run_id,
            worker_name,
            project_root=args.get("project_root"),
            copy_env=args.get("copy_env", True),
            dep_mode=str(args.get("dep_mode") or "none"),
            git_backend=str(args.get("git_backend") or "auto"),
        )
        copy_stats = _extract_workspace_copy_stats(ws)
        if copy_stats:
            ws = {**ws, **copy_stats}
        self._emit(
            "workspace_updated",
            {"run_id": ws["run_id"], "workspace": _compact_workspace_payload(ws)},
            run_id=ws["run_id"],
        )
        worker = self.db.get_worker_by_name(run_id, worker_name)
        if worker is not None:
            self._emit(
                "worker_updated",
                {"run_id": run_id, "worker": worker},
                run_id=run_id,
            )
        return ws

    def _handle_workspace_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        workspace_id = self._require_str(args, "workspace_id")
        return self.workspace_mgr.workspace_diff(workspace_id, include_review=args.get("include_review", False))

    def _handle_workspace_status(self, args: dict[str, Any]) -> dict[str, Any]:
        workspace_id = self._require_str(args, "workspace_id")
        return self.workspace_mgr.workspace_status(workspace_id)

    def _handle_workspace_merge_preview(self, args: dict[str, Any]) -> dict[str, Any]:
        workspace_id = self._require_str(args, "workspace_id")
        return self.workspace_mgr.workspace_merge_preview(
            workspace_id,
            target_branch=args.get("target_branch"),
        )

    def _handle_workspace_merge(self, args: dict[str, Any]) -> dict[str, Any]:
        workspace_id = self._require_str(args, "workspace_id")
        complete_step = bool(args.get("complete_step", False))
        discard_bakeoff_peers = bool(args.get("discard_bakeoff_peers", False))
        res = self.workspace_mgr.workspace_merge(
            workspace_id,
            target_branch=args.get("target_branch"),
            strategy=str(args.get("strategy") or "merge"),
            reconcile=args.get("reconcile", False),
            complete_step=complete_step,
            discard_bakeoff_peers=discard_bakeoff_peers,
        )
        if isinstance(res, dict):
            res = {k: v for k, v in res.items() if k not in {"snapshot_manifest", "snapshot_manifest_json"}}
            if isinstance(res.get("workspace"), dict):
                res["workspace"] = _compact_workspace_payload(res["workspace"])
            if isinstance(res.get("step"), dict):
                res["step"] = _strip_step_manifests(res["step"])
        ws = self.db.get_workspace(workspace_id)
        if ws is not None:
            compact_ws = _compact_workspace_payload(ws)
            self._emit(
                "workspace_updated",
                {"run_id": ws["run_id"], "workspace": compact_ws},
                run_id=ws["run_id"],
            )
            step: dict[str, Any] | None = None
            try:
                step = self.workflow.find_step_for_workspace(workspace_id)
            except Exception:
                step = None

            if isinstance(res, dict) and res.get("merged") and step is not None:
                if complete_step and step["state"] == "done":
                    res.setdefault("step", _strip_step_manifests(step))
                    res.setdefault("step_completed", True)
                if discard_bakeoff_peers:
                    discarded_ws_ids = {
                        d["workspace_id"]
                        for d in (res.get("discarded_bakeoff_workspaces") or [])
                        if isinstance(d, dict) and d.get("workspace_id")
                    }
                    superseded_steps: list[dict[str, Any]] = []
                    discarded_list = list(res.get("discarded_bakeoff_workspaces") or [])
                    run_for_bo = self.db.get_run(ws["run_id"])
                    for other in self.workflow._steps(ws["run_id"]):
                        if other["id"] == step["id"] or is_superseded_step(other):
                            continue
                        if (
                            run_for_bo is not None
                            and self.workflow._are_bakeoff_peers(ws["run_id"], step, other, run=run_for_bo)
                        ) or (
                            other.get("workspace_id") and other["workspace_id"] in discarded_ws_ids
                        ):
                            peer_ws_id = other.get("workspace_id")
                            if peer_ws_id and peer_ws_id not in discarded_ws_ids:
                                arch_res = self.workspace_mgr.archive_bakeoff_runner_up(
                                    peer_ws_id,
                                    winning_workspace_id=workspace_id,
                                    reason=f"Superseded by winning workspace {workspace_id} in bake-off",
                                )
                                discarded_list.append(arch_res)
                                discarded_ws_ids.add(peer_ws_id)
                            sup_step = self.workflow.supersede_bakeoff_peer(
                                other["id"],
                                winner_step_id=step["id"],
                                winner_workspace_id=workspace_id,
                            )
                            superseded_steps.append(_strip_step_manifests(sup_step))
                            if peer_ws_id:
                                peer_ws = self.db.get_workspace(peer_ws_id)
                                if peer_ws is not None:
                                    self._emit(
                                        "workspace_updated",
                                        {"run_id": ws["run_id"], "workspace": _compact_workspace_payload(peer_ws)},
                                        run_id=ws["run_id"],
                                    )
                            peer_worker = self.db.get_worker_by_name(ws["run_id"], other["owner"])
                            if peer_worker is not None:
                                self._emit(
                                    "worker_updated",
                                    {"run_id": ws["run_id"], "worker": peer_worker},
                                    run_id=ws["run_id"],
                                )
                            self._emit(
                                "workflow_updated",
                                {"run_id": ws["run_id"], "step": _strip_step_manifests(sup_step)},
                                run_id=ws["run_id"],
                            )
                    res["discarded_bakeoff_workspaces"] = discarded_list
                    res["superseded_bakeoff_steps"] = superseded_steps
                    self._record_bakeoff_winner_metadata(
                        ws["run_id"],
                        winner_step=step,
                        winner_workspace_id=workspace_id,
                        superseded_step_ids=[s["id"] for s in superseded_steps],
                    )
                step = self.workflow.get_step(step["id"])

            wf_payload: dict[str, Any] = {"run_id": ws["run_id"]}
            if step is not None:
                wf_payload["step"] = _strip_step_manifests(step)
            self._emit("workflow_updated", wf_payload, run_id=ws["run_id"])
            if isinstance(res, dict) and res.get("merged"):
                self.stale_monitor.kick(ws["run_id"])
            if (step is not None and isinstance(res, dict) and res.get("merged")
                    and (step.get("checkpoint") or {}).get("integrated_reuse", {}).get("merge_id")):
                run_now = self.db.get_run(ws["run_id"])
                all_steps_now = self.workflow._steps_light(ws["run_id"])
                needs_final = final_integration_required(run_now, all_steps_now) if run_now else True
                res["integration_gate"] = "run_final"
                res["final_integration_required"] = needs_final
                if not needs_final:
                    if step["state"] == "done":
                        res["next"] = (
                            f"Step {step['step_key']} merged and completed with single-workspace tree equivalence: "
                            "skip request_final_verify and call workflow_closeout_run directly."
                        )
                    else:
                        res["next"] = (
                            f"Step {step['step_key']} merged with single-workspace tree equivalence (no final "
                            f"integration needed): call workflow_closeout_run (or workflow_step_advance("
                            f"step_id=\"{step['id']}\", action=\"complete\", expected_revision={step['revision']}))."
                        )
                else:
                    res["next"] = (
                        f"Step {step['step_key']} is accepted on its approved candidate plus this merge proof (no per-step "
                        f"integrated review): workflow_step_advance(step_id=\"{step['id']}\", action=\"complete\", "
                        f"expected_revision={step['revision']}) or leave it to closeout. After every step is merged: "
                        + final_verify_hint() + ", then workflow_closeout_run."
                    )
            if step is not None and isinstance(res, dict) and res.get("merged"):
                # Post-commit, outside any write transaction: rehash earlier approved steps' integrated scope.
                # Advisory only; the merge already committed, so a failure here must not look like a failed merge.
                try:
                    stale = self.workflow.stale_completion_evidence(ws["run_id"], exclude={step["id"]})
                except Exception:
                    stale = []
                if stale:
                    res["stale_evidence_warning"] = {
                        "steps": stale,
                        "hint": (
                            "After this merge the integrated PASS of these earlier approved steps is stale (a "
                            "workspace step's integrated scope is the whole tree) and closeout will refuse it. "
                            "Merge every remaining workspace first, then before closeout: "
                            + stale_evidence_recovery(stale)
                            + "."
                        ),
                    }
        return res

    def _record_bakeoff_winner_metadata(
        self,
        run_id: str,
        *,
        winner_step: dict[str, Any],
        winner_workspace_id: str,
        superseded_step_ids: list[str],
    ) -> None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT metadata_json FROM runs WHERE id = ?;", (run_id,)).fetchone()
            if row is None:
                return
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except ValueError:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            bakeoff = dict(meta.get("boost_bakeoff") or {})
            bakeoff.update({
                "status": "resolved",
                "winner_step_id": winner_step["id"],
                "winner_step_key": winner_step["step_key"],
                "winner_owner": winner_step["owner"],
                "winner_workspace_id": winner_workspace_id,
                "superseded_step_ids": list(
                    dict.fromkeys([*(bakeoff.get("superseded_step_ids") or []), *superseded_step_ids])
                ),
                "resolved_at": time.time(),
            })
            meta["boost_bakeoff"] = bakeoff
            conn.execute(
                "UPDATE runs SET metadata_json = ?, updated_at = ? WHERE id = ?;",
                (json.dumps(meta, ensure_ascii=False), time.time(), run_id),
            )

    def _handle_workspace_cleanup(self, args: dict[str, Any]) -> dict[str, Any]:
        workspace_id = self._require_str(args, "workspace_id")
        res = self.workspace_mgr.workspace_cleanup(
            workspace_id,
            force=bool(args.get("force", False)),
        )
        if isinstance(res, dict):
            res = {k: v for k, v in res.items() if k not in {"snapshot_manifest", "snapshot_manifest_json"}}
            if isinstance(res.get("workspace"), dict):
                res["workspace"] = _compact_workspace_payload(res["workspace"])
        ws = self.db.get_workspace(workspace_id)
        if ws is not None:
            self._emit(
                "workspace_updated",
                {"run_id": ws["run_id"], "workspace": _compact_workspace_payload(ws)},
                run_id=ws["run_id"],
            )
        return res

    def _handle_workspace_discard(self, args: dict[str, Any]) -> dict[str, Any]:
        workspace_id = self._require_str(args, "workspace_id")
        reason = self._require_str(args, "reason")
        if args.get("dry_run", False):
            return {**self.workspace_mgr.workspace_discard_check(workspace_id), "dry_run": True}
        res = self.workspace_mgr.workspace_discard(workspace_id, reason)
        if isinstance(res, dict):
            res = {k: v for k, v in res.items() if k not in {"snapshot_manifest", "snapshot_manifest_json"}}
            if isinstance(res.get("workspace"), dict):
                res["workspace"] = _compact_workspace_payload(res["workspace"])
        ws = self.db.get_workspace(workspace_id)
        if ws is not None:
            self._emit(
                "workspace_updated",
                {"run_id": ws["run_id"], "workspace": _compact_workspace_payload(ws)},
                run_id=ws["run_id"],
            )
        return res

    def run_residuals(self, run_id: str) -> dict[str, Any]:
        """Leftovers that a finished run still holds: unremoved workspaces, unresolved native actions, and working workers."""
        workspaces = []
        for ws in self.db.list_workspaces(run_id=run_id, include_files=False):
            if ws["status"] == "cleaned" and not Path(ws["path"]).exists():
                continue
            try:
                check = self.workspace_mgr.workspace_discard_check(ws["id"])
            except Exception as exc:  # report, never fail the status update
                check = {"discardable": False, "reason": f"Inspection error: {exc}"}
            workspaces.append({
                "workspace_id": ws["id"],
                "worker_name": ws["worker_name"],
                "mode": ws["mode"],
                "status": ws["status"],
                "path": ws["path"],
                "exists": Path(ws["path"]).exists(),
                "discardable": bool(check.get("discardable")),
                "reason": check.get("reason", ""),
                "next_step": (
                    "workspace_cleanup / GC" if ws["status"] == "merged"
                    else "workspace_discard" if check.get("discardable")
                    else "inspect manually; unmerged work is never deleted automatically"
                ),
            })
        with self.db.read_connection() as conn:
            actions = [dict(row) for row in conn.execute(
                "SELECT action_id, recipient, action_type, status, updated_at FROM native_actions "
                "WHERE run_id=? AND status IN ('claimed','invoking','needs_reconciliation') ORDER BY updated_at",
                (run_id,),
            )]
            actions.extend(unresolved_native_failures(conn, run_id))
        for action in actions:
            if action["status"] == "failed":
                action["guidance"] = "Definitive native failure without a recorded coordinator disposition; never replay it automatically."
                continue
            action["guidance"] = (
                "Observe the host first (list_agents for spawn_agent), then native_action_update(action='reconcile') "
                "with that observation; never replay. If the original session can no longer be observed, leave it "
                "fenced: it blocks only discarding this run's workspace for that recipient."
            )
        working_workers = [
            {
                "worker_id": w["id"],
                "name": w["name"],
                "role": w["role"],
                "status": w["status"],
                "agent_id": w["agent_id"],
                "workspace_id": w["workspace_id"],
                "current_task": w["current_task"],
                "guidance": (
                    "Confirm the host subagent has ended, then call "
                    "worker_status_update(status='stopped') before discarding its workspace."
                ),
            }
            for w in self.db.list_workers(run_id=run_id, status="working")
        ]
        return {
            "workspaces": workspaces,
            "native_actions": actions,
            "working_workers": working_workers,
            "clean": not workspaces and not actions and not working_workers,
        }

    # ------------------------------------------------------------------
    # M6 / M8 Macro RPC & M9 Session Hook Handlers
    # ------------------------------------------------------------------

    def _require_plan_gate_and_pre_dispatch_admission(
        self,
        run_id: str,
        *,
        owner_name: str,
        step_key: str | None,
        dep_ids: list[str] | None,
        existing_step: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Pre-checkout plan_gate, readonly_path_conflict, interface_contract, and upstream-merged check."""
        packet = self.db.get_task_packet(run_id)
        if packet is None:
            return []
        if packet.get("status") == "draft_review":
            raise WorkflowConflictError(
                "Task packet status is 'draft_review' (plan_gate active); freeze task_packet_save(..., status='frozen') before coding dispatch"
            )
        source_root = self.workspace_mgr.run_source_root(run_id)
        ro_conflicts = detect_readonly_ownership_conflicts(
            source_root,
            packet.get("file_ownership") or {},
            packet.get("shared_readonly_paths"),
        )
        if ro_conflicts:
            first = ro_conflicts[0]
            raise WorkflowConflictError(
                f"readonly_path_conflict: owner {first.get('owner')!r} scope {first.get('owner_scope')!r} "
                f"overlaps shared_readonly_paths {first.get('readonly_scope')!r}"
            )
        all_steps = [s for s in self.workflow._steps(run_id) if not is_superseded_step(s)]
        steps_by_id = {s["id"]: s for s in all_steps}
        effective_deps = list(
            dep_ids
            if dep_ids is not None
            else (existing_step["dependencies"] if existing_step is not None else [])
        )
        upstream_packs: list[dict[str, Any]] = []
        for dep_id in effective_deps:
            dep_step = steps_by_id.get(dep_id)
            if dep_step is None:
                raise WorkflowConflictError(f"Unknown workflow dependency: {dep_id}")
            if dep_step["state"] != "done":
                raise WorkflowConflictError(
                    f"Upstream dependency {dep_step['step_key']} ({dep_id}) is in state {dep_step['state']!r}, expected 'done'"
                )
            if dep_step.get("workspace_id"):
                dep_ws = self.db.get_workspace(dep_step["workspace_id"])
                has_proof = bool(((dep_step.get("checkpoint") or {}).get("merge") or {}).get("proof"))
                if dep_ws is None or dep_ws["status"] not in {"merged", "cleaned"} or not has_proof:
                    raise WorkflowConflictError(
                        f"Upstream dependency {dep_step['step_key']} ({dep_id}) has not been formally merged into the main tree via workspace_merge"
                    )
            pack = (dep_step.get("checkpoint") or {}).get("wave_handoff_pack")
            if not isinstance(pack, dict):
                pack = self.workflow._build_wave_handoff_pack(dep_step)
            upstream_packs.append(pack)

        eff_step_key = (
            existing_step["step_key"]
            if existing_step is not None
            else (step_key or "")
        )
        if eff_step_key and packet.get("interface_contracts"):
            prospective: list[dict[str, Any]] = []
            replaced = False
            for s in all_steps:
                if (existing_step is not None and s["id"] == existing_step["id"]) or s["step_key"] == eff_step_key:
                    prospective.append({**s, "step_key": eff_step_key, "owner": owner_name, "dependencies": effective_deps})
                    replaced = True
                else:
                    prospective.append(s)
            if not replaced:
                prospective.append({
                    "id": f"__prospective_{eff_step_key}__",
                    "step_key": eff_step_key,
                    "owner": owner_name,
                    "dependencies": effective_deps,
                })
            ic_mismatches = [
                m
                for m in validate_interface_contract_dependencies(packet.get("interface_contracts"), prospective)
                if m.get("consumer_step_key") == eff_step_key
            ]
            if ic_mismatches:
                m0 = ic_mismatches[0]
                raise WorkflowConflictError(
                    f"unmet_interface_producer_dependency: step {eff_step_key!r} consumes contract "
                    f"{m0.get('contract_id')!r} without depending on producer {m0.get('producer_step_key')!r}"
                )
        return upstream_packs

    @staticmethod
    def _inject_upstream_handoffs_into_body(raw_body: str, upstream_handoffs: list[dict[str, Any]]) -> str:
        if not upstream_handoffs or "<!-- upstream_handoffs -->" in raw_body:
            return raw_body
        compact_json = json.dumps(upstream_handoffs, ensure_ascii=False, separators=(",", ":"))
        return f"{raw_body}\n\n<!-- upstream_handoffs -->\n{compact_json}"

    def _accept_local(self, run_id: str, args: dict[str, Any]) -> dict[str, Any]:
        """Start synchronous work without creating an author inbox or native action."""
        allowed = {"run_id", "dispatch_action", "step_key", "owner", "verifier", "agent_id", "advance_evidence",
                   "criteria", "complexity", "dependencies"}
        if extra := args.keys() - allowed:
            raise ValueError(f"Unsupported accept_local arguments: {sorted(extra)}")
        owner, verifier, agent_id, step_key, evidence = (
            self._require_str(args, k).strip() for k in ("owner", "verifier", "agent_id", "step_key", "advance_evidence")
        )
        resolved_deps = self._resolve_step_dependencies(run_id, args.get("dependencies"))
        self._require_plan_gate_and_pre_dispatch_admission(
            run_id, owner_name=owner, step_key=step_key, dep_ids=resolved_deps
        )
        with self.db.transaction() as conn:
            run = self.workflow._run(run_id)
            if run["workflow_version"] != 5 or run["mode"] != "boost":
                raise WorkflowConflictError("accept_local requires workflow5 Boost")
            if conn.execute("SELECT 1 FROM workflow_steps WHERE run_id=? AND step_key=?", (run_id, step_key)).fetchone():
                raise WorkflowConflictError("Step key already exists; inspect board_status before resuming")
            for name, role, binding in ((owner, "coder", agent_id), (verifier, "verifier", None)):
                worker = self.db.get_worker_by_name(run_id, name)
                if worker is None:
                    self.board.worker_register(run_id, name, role, agent_id=binding)
                elif worker["role"] != role or (binding and binding != worker["agent_id"]):
                    raise WorkflowConflictError(f"Local turn conflicts with existing {name} role or binding")
            step_kwargs: dict[str, Any] = {k: args[k] for k in ("criteria", "complexity") if k in args}
            if resolved_deps is not None:
                step_kwargs["dependencies"] = resolved_deps
            step = self.workflow.step_save(run_id, step_key, owner, verifier, execution_kind="coordinator_local",
                **step_kwargs)
            step = self.workflow.step_advance(step["id"], "dispatch", step["revision"], agent_id=agent_id, evidence=evidence)
            step = _strip_step_manifests(self.workflow.step_advance(step["id"], "accept", step["revision"]))
        self._emit("workflow_updated", {"run_id": run_id, "step": step}, run_id=run_id)
        return {"step": step}

    def _build_dispatch_ticket_from_db(self, run_id: str, step: dict[str, Any]) -> dict[str, Any] | None:
        with self.db.read_connection() as conn:
            msg_row = conn.execute(
                "SELECT id, key, board_seq, recipient FROM inbox_messages WHERE run_id=? AND step_id=? ORDER BY board_seq ASC LIMIT 1",
                (run_id, step["id"]),
            ).fetchone()
            if msg_row is None:
                return None
            act_row = conn.execute(
                "SELECT action_id FROM native_actions WHERE run_id=? AND source_type='inbox' AND source_id=? ORDER BY updated_at DESC LIMIT 1",
                (run_id, msg_row["id"]),
            ).fetchone()
        act = self.native_actions.get(act_row["action_id"]) if act_row is not None else None
        worker = self.db.get_worker_by_name(run_id, msg_row["recipient"])
        ws = self.db.get_workspace(step["workspace_id"]) if step.get("workspace_id") else None
        target_agent_path = (worker["agent_id"] or worker.get("pending_agent_path") or "") if worker else ""
        inferred_task_name = (
            target_agent_path.removeprefix("/root/") if target_agent_path.startswith("/root/") else None
        )
        hint_path = ws["path"] if ws else None
        act_type = act["action_type"] if act else "spawn_agent"
        if act_type == "spawn_agent":
            hint: dict[str, Any] = {
                "host_tool": "spawn_agent",
                "task_name": inferred_task_name,
                "target_agent_path": target_agent_path,
                "omit_arguments": ["model", "reasoning_effort"],
                "step_id": step["id"],
                "message_id": msg_row["id"],
                "workspace_path": hint_path,
                "next_mcp_tool": "native_action_record_call",
            }
        else:
            hint = {
                "host_tool": "followup_task",
                "target": target_agent_path,
                "target_agent_path": target_agent_path,
                "step_id": step["id"],
                "message_id": msg_row["id"],
                "workspace_path": hint_path,
                "next_mcp_tool": "native_action_record_call",
            }
        return {
            "step_id": step["id"],
            "step_key": step["step_key"],
            "owner": step["owner"],
            "workspace_id": ws["id"] if ws else None,
            "workspace_path": hint_path,
            "message_id": msg_row["id"],
            "message_key": msg_row["key"],
            "board_seq": msg_row["board_seq"],
            "action_id": act["action_id"] if act else None,
            "action_type": act_type,
            "target_agent_path": target_agent_path,
            "claim_token": act.get("claim_token") if act else None,
            "expected_revision": act["revision"] if act else None,
            "lease_expires_at": act.get("lease_expires_at") if act else None,
            "native_call_hint": hint,
        }

    def _find_idempotent_boost_begin_run(
        self,
        *,
        explicit_run_id: str | None,
        session_id: str | None,
        project_root: str | None,
        idempotency_token: str | None,
        solo_step_key: str | None,
        execution_kind: str,
    ) -> dict[str, Any] | None:
        candidates: list[dict[str, Any]] = []
        if explicit_run_id:
            r = self.db.get_run(explicit_run_id)
            if r is not None:
                candidates.append(r)
        else:
            for r in self.db.list_runs(mode="boost", status="active", limit=50):
                if session_id and r.get("session_id") == session_id:
                    candidates.append(r)
                elif not session_id and project_root:
                    proj = self.db.get_project(r["project_id"])
                    eff_r = r.get("execution_root") or (proj["root_path"] if proj else "")
                    if eff_r and _normalized_root(eff_r) == _normalized_root(project_root):
                        candidates.append(r)

        for cand in candidates:
            meta = cand.get("metadata") if isinstance(cand.get("metadata"), dict) else {}
            rec = meta.get("boost_begin_idempotency")
            if isinstance(rec, dict):
                if idempotency_token and rec.get("token") == idempotency_token:
                    return cand
                if (
                    not idempotency_token
                    and execution_kind == "coordinator_local"
                    and solo_step_key
                    and rec.get("execution_kind") == "coordinator_local"
                    and rec.get("step_key") == solo_step_key
                    and (explicit_run_id or (session_id and cand.get("session_id") == session_id))
                ):
                    return cand
            elif (
                explicit_run_id
                and not idempotency_token
                and execution_kind == "coordinator_local"
                and solo_step_key
            ):
                existing_steps = [s for s in self.workflow._steps_light(cand["id"]) if s["step_key"] == solo_step_key]
                if existing_steps and existing_steps[0]["checkpoint"].get("execution_kind") == "coordinator_local":
                    return cand
        return None

    def _reconstruct_boost_begin_response(self, run: dict[str, Any]) -> dict[str, Any]:
        run_id = run["id"]
        pkt = self.db.get_task_packet(run_id)
        raw_steps = [s for s in self.workflow._steps(run_id) if not is_integration_step(s)]
        compact_steps = [_strip_step_manifests(s) for s in raw_steps]
        ws_list = [
            _compact_workspace_payload(w)
            for w in self.db.list_workspaces(run_id=run_id, include_files=False)
        ]
        meta = run.get("metadata") if isinstance(run.get("metadata"), dict) else {}
        rec = meta.get("boost_begin_idempotency") if isinstance(meta.get("boost_begin_idempotency"), dict) else {}
        bakeoff = meta.get("boost_bakeoff") if isinstance(meta.get("boost_bakeoff"), dict) else None
        proj = self.db.get_project(run["project_id"])
        base_resp: dict[str, Any] = {
            "run_id": run_id,
            "run": run,
            "project_root": proj["root_path"] if proj else None,
            "source_root": str(self.workspace_mgr.run_source_root(run_id)),
            "packet_version": pkt["version"] if pkt else None,
            "task_packet": pkt,
            "idempotent_replay": True,
            "cli_executables": _discover_cli_executables(),
        }
        if not raw_steps:
            return {**base_resp, "step": None, "workspace": None, "dispatch_ticket": None}
        if rec.get("execution_kind") == "coordinator_local" or raw_steps[0]["checkpoint"].get("execution_kind") == "coordinator_local":
            return {
                **base_resp,
                "step": compact_steps[0],
                "workspace": None,
                "dispatch_ticket": None,
            }
        if bakeoff and len(raw_steps) >= 2:
            tickets = [t for s in raw_steps if (t := self._build_dispatch_ticket_from_db(run_id, s)) is not None]
            members = [
                {
                    "action_id": t["action_id"],
                    "claim_token": t["claim_token"],
                    "expected_revision": t["expected_revision"],
                }
                for t in tickets
                if t.get("action_id")
            ]
            return {
                **base_resp,
                "bakeoff": bakeoff,
                "group_id": rec.get("group_id") or bakeoff.get("group_id"),
                "members": members,
                "steps": compact_steps,
                "workspaces": ws_list,
                "spawn_plan": tickets,
                "step": compact_steps[0],
                "workspace": ws_list[0] if ws_list else None,
                "dispatch_ticket": None,
            }
        ticket = self._build_dispatch_ticket_from_db(run_id, raw_steps[0]) or {}
        worker = self.db.get_worker_by_name(run_id, raw_steps[0]["owner"])
        ws0 = ws_list[0] if ws_list else None
        return {
            **ticket,
            **base_resp,
            "step": compact_steps[0],
            "workspace": ws0,
            "worker": worker,
            "dispatch_ticket": ticket or None,
        }

    @staticmethod
    def _normalize_boost_ownership(
        raw_ownership: Any,
        *,
        owner: str,
        bakeoff_variants: list[str] | None,
    ) -> Any:
        if raw_ownership is None:
            return None
        if bakeoff_variants:
            if isinstance(raw_ownership, list):
                return {v: list(raw_ownership) for v in bakeoff_variants}
            if isinstance(raw_ownership, dict):
                if all(v in raw_ownership for v in bakeoff_variants):
                    return raw_ownership
                if len(raw_ownership) == 1:
                    only_paths = next(iter(raw_ownership.values()))
                    if isinstance(only_paths, list):
                        return {v: list(only_paths) for v in bakeoff_variants}
            return raw_ownership
        if isinstance(raw_ownership, list):
            return {owner: list(raw_ownership)}
        return raw_ownership

    def _save_run_metadata_patch(self, run_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT metadata_json FROM runs WHERE id = ?;", (run_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Run not found: {run_id}")
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except ValueError:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            meta.update(patch)
            conn.execute(
                "UPDATE runs SET metadata_json = ?, updated_at = ? WHERE id = ?;",
                (json.dumps(meta, ensure_ascii=False), time.time(), run_id),
            )
        run = self.db.get_run(run_id)
        assert run is not None
        return run

    def _boost_begin(self, args: dict[str, Any]) -> dict[str, Any]:
        """Single-RPC Boost fastpath setup: optional run_create + packet v1 + Solo/Native/Bakeoff dispatch."""
        explicit_run_id = _clean_opt_str(args.get("run_id"))
        session_id = _clean_opt_str(args.get("session_id"))
        project_root = _clean_opt_str(args.get("project_root"))
        execution_kind = str(args.get("execution_kind") or "native").strip()
        if execution_kind not in {"native", "coordinator_local"}:
            raise ValueError(f"Invalid execution_kind: {execution_kind!r}")

        raw_variants = args.get("bakeoff_variants")
        bakeoff_variants: list[str] | None = None
        if raw_variants is not None:
            if (
                not isinstance(raw_variants, list)
                or len(raw_variants) != 2
                or any(not isinstance(v, str) or not v.strip() for v in raw_variants)
            ):
                raise ValueError("bakeoff_variants must be a 2-element list of non-empty worker names")
            bakeoff_variants = [v.strip() for v in raw_variants]
            if bakeoff_variants[0] == bakeoff_variants[1]:
                raise ValueError("bakeoff_variants must name two distinct workers")
            if execution_kind != "native":
                raise ValueError("bakeoff_variants requires execution_kind='native'")

        key_field = "message_key" if args.get("message_key") else "key"
        explicit_key = self._require_str(args, key_field).strip() if key_field in args and args.get(key_field) is not None else None
        resolved_step_key = _clean_opt_str(args.get("step_key")) or "boost-main"

        idempotency_token: str | None = None
        if explicit_key:
            scope_prefix = session_id or explicit_run_id or (_normalized_root(project_root) if project_root else "global")
            idempotency_token = f"{scope_prefix}::{explicit_key}"

        existing_run = self._find_idempotent_boost_begin_run(
            explicit_run_id=explicit_run_id,
            session_id=session_id,
            project_root=project_root,
            idempotency_token=idempotency_token,
            solo_step_key=resolved_step_key,
            execution_kind=execution_kind,
        )
        if existing_run is not None:
            meta = existing_run.get("metadata") if isinstance(existing_run.get("metadata"), dict) else {}
            rec = meta.get("boost_begin_idempotency") if isinstance(meta.get("boost_begin_idempotency"), dict) else {}
            if rec:
                if rec.get("execution_kind") and rec["execution_kind"] != execution_kind:
                    raise WorkflowConflictError("boost_begin message_key already used with a different execution_kind")
                if (rec.get("bakeoff_variants") or None) != bakeoff_variants:
                    raise WorkflowConflictError("boost_begin message_key already used with different bakeoff_variants")
            return self._reconstruct_boost_begin_response(existing_run)

        title = (
            _clean_opt_str(args.get("title"))
            or _clean_opt_str(args.get("summary"))
            or _clean_opt_str(args.get("step_key"))
            or "Boost task"
        )
        goal = (
            _clean_opt_str(args.get("goal"))
            or _clean_opt_str(args.get("instruction"))
            or _clean_opt_str(args.get("body_md"))
            or title
        )
        inferred_owner: str | None = _clean_opt_str(args.get("owner"))
        if inferred_owner is None and not bakeoff_variants:
            raw_fo = args.get("file_ownership")
            if isinstance(raw_fo, dict) and len(raw_fo) == 1:
                only_k = next(iter(raw_fo.keys()))
                if isinstance(only_k, str) and only_k.strip():
                    inferred_owner = only_k.strip()
        owner = inferred_owner or (
            bakeoff_variants[0]
            if bakeoff_variants
            else ("coordinator" if execution_kind == "coordinator_local" else "coder")
        )
        verifier = _clean_opt_str(args.get("verifier")) or "verifier"
        if verifier == owner or (bakeoff_variants and verifier in bakeoff_variants):
            raise WorkflowConflictError("Author and verifier must be distinct workers")

        created_new_run = False
        if explicit_run_id is None:
            if project_root is None and args.get("project_id") is None and session_id is None:
                raise ValueError("boost_begin without run_id requires project_root (or project_id / bound session_id)")
            run_create_args: dict[str, Any] = {
                "mode": "boost",
                "title": title,
            }
            for opt_k in (
                "project_root",
                "project_id",
                "is_git",
                "session_id",
                "turn_id",
                "trigger_prompt",
                "execution_root",
                "on_active_session_run",
            ):
                if args.get(opt_k) is not None:
                    run_create_args[opt_k] = args[opt_k]
            created_run = self._handle_run_create(run_create_args)
            run_id = created_run["id"]
            created_new_run = True
        else:
            run_id = explicit_run_id
            existing = self.db.get_run(run_id)
            if existing is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if existing["status"] != "active":
                raise WorkflowConflictError(f"Workflow run is not active: {run_id}")
            if existing["mode"] != "boost":
                raise WorkflowConflictError("boost_begin requires a mode='boost' run")

        try:
            pkt = self.db.get_task_packet(run_id)
            raw_criteria = (
                args.get("acceptance_criteria")
                if args.get("acceptance_criteria") is not None
                else args.get("criteria")
            )
            norm_ownership = self._normalize_boost_ownership(
                args.get("file_ownership"),
                owner=owner,
                bakeoff_variants=bakeoff_variants,
            )
            if pkt is None:
                if norm_ownership is None or raw_criteria is None:
                    raise ValueError("boost_begin requires file_ownership and acceptance_criteria (or criteria)")
                pkt = self._handle_task_packet_save({
                    "run_id": run_id,
                    "title": title,
                    "goal": goal,
                    "file_ownership": norm_ownership,
                    "acceptance_criteria": raw_criteria,
                    "status": "frozen",
                    "locked_decisions": args.get("locked_decisions"),
                    "non_goals": args.get("non_goals"),
                    "shared_readonly_paths": args.get("shared_readonly_paths"),
                    "interface_contracts": args.get("interface_contracts"),
                })
            elif pkt.get("status") == "draft_review":
                raise WorkflowConflictError(
                    "Task packet status is 'draft_review' (plan_gate active); freeze task_packet_save(..., status='frozen') before coding dispatch"
                )

            step_criteria = args.get("criteria") if args.get("criteria") is not None else pkt["acceptance_criteria"]

            if execution_kind == "coordinator_local":
                local_agent_id = _clean_opt_str(args.get("agent_id")) or _clean_opt_str(args.get("advance_agent_id")) or "/root"
                local_evidence = _clean_opt_str(args.get("advance_evidence")) or f"boost_begin local {resolved_step_key}"
                local_res = self._accept_local(
                    run_id,
                    {
                        "run_id": run_id,
                        "dispatch_action": "accept_local",
                        "step_key": resolved_step_key,
                        "owner": owner,
                        "verifier": verifier,
                        "agent_id": local_agent_id,
                        "advance_evidence": local_evidence,
                        "criteria": step_criteria,
                        **({"complexity": args["complexity"]} if args.get("complexity") is not None else {}),
                        **({"dependencies": args["dependencies"]} if args.get("dependencies") is not None else {}),
                    },
                )
                if args.get("verifier_task_name") or args.get("verifier_agent_id"):
                    self.board.worker_register(
                        run_id,
                        verifier,
                        "verifier",
                        agent_id=args.get("verifier_agent_id"),
                        task_name=args.get("verifier_task_name"),
                        status="waiting",
                    )
                if session_id and not created_new_run:
                    with self.db.transaction() as conn:
                        self._guard_session_bind_in_tx(conn, session_id, run_id)
                        self.db.upsert_session_binding(session_id, run_id)
                run_obj = self._save_run_metadata_patch(
                    run_id,
                    {
                        "boost_begin_idempotency": {
                            "token": idempotency_token,
                            "message_key": explicit_key,
                            "session_id": session_id,
                            "execution_kind": "coordinator_local",
                            "step_key": resolved_step_key,
                            "bakeoff_variants": None,
                        }
                    },
                )
                proj = self.db.get_project(run_obj["project_id"])
                return {
                    "run_id": run_id,
                    "run": run_obj,
                    "project_root": proj["root_path"] if proj else None,
                    "source_root": str(self.workspace_mgr.run_source_root(run_id)),
                    "packet_version": pkt["version"],
                    "task_packet": pkt,
                    "step": local_res["step"],
                    "workspace": None,
                    "dispatch_ticket": None,
                    "idempotent_replay": False,
                    "cli_executables": _discover_cli_executables(),
                }

            if bakeoff_variants is not None:
                return self._boost_begin_bakeoff(
                    run_id=run_id,
                    pkt=pkt,
                    bakeoff_variants=bakeoff_variants,
                    verifier=verifier,
                    title=title,
                    goal=goal,
                    step_criteria=step_criteria,
                    explicit_key=explicit_key,
                    idempotency_token=idempotency_token,
                    session_id=session_id,
                    args=args,
                )

            # Single-workspace native Boost fastpath (create_workspace defaults to True).
            create_ws = bool(args["create_workspace"]) if "create_workspace" in args else True
            task_name = _clean_opt_str(args.get("task_name")) or _sanitize_task_name(owner, "coder")
            ver_task_name = _clean_opt_str(args.get("verifier_task_name")) or _sanitize_task_name(verifier, "verifier")
            sub_args: dict[str, Any] = {
                **{
                    k: v
                    for k, v in args.items()
                    if k not in {
                        "dispatch_action", "project_root", "project_id", "is_git",
                        "execution_root", "on_active_session_run", "turn_id", "trigger_prompt",
                        "bakeoff_variants", "wave_items",
                        "locked_decisions", "non_goals", "shared_readonly_paths", "interface_contracts",
                    }
                },
                "run_id": run_id,
                "dispatch_action": "dispatch",
                "create_workspace": create_ws,
                "owner": owner,
                "verifier": verifier,
                "step_key": resolved_step_key,
                "title": title,
                "goal": goal,
                "criteria": step_criteria,
                "instruction": _clean_opt_str(args.get("instruction")) or _clean_opt_str(args.get("body_md")) or goal,
            }
            if not sub_args.get("agent_id") and not sub_args.get("pending_agent_path"):
                sub_args["task_name"] = task_name
            if not sub_args.get("verifier_agent_id"):
                sub_args["verifier_task_name"] = ver_task_name

            dispatched = self._handle_workflow_prepare_dispatch(sub_args)
            run_obj = self._save_run_metadata_patch(
                run_id,
                {
                    "boost_begin_idempotency": {
                        "token": idempotency_token,
                        "message_key": explicit_key or dispatched.get("message_key"),
                        "session_id": session_id,
                        "execution_kind": "native",
                        "step_key": resolved_step_key,
                        "bakeoff_variants": None,
                    }
                },
            )
            ticket = {
                k: dispatched[k]
                for k in (
                    "message_id", "message_key", "board_seq", "action_id", "action_type",
                    "target_agent_path", "claim_token", "expected_revision", "lease_expires_at", "native_call_hint",
                )
                if k in dispatched
            }
            proj = self.db.get_project(run_obj["project_id"])
            return {
                **dispatched,
                "run_id": run_id,
                "run": run_obj,
                "project_root": proj["root_path"] if proj else None,
                "source_root": str(self.workspace_mgr.run_source_root(run_id)),
                "packet_version": pkt["version"],
                "task_packet": pkt,
                "dispatch_ticket": ticket,
                "idempotent_replay": False,
                "cli_executables": _discover_cli_executables(),
            }
        except BaseException:
            if created_new_run:
                try:
                    with self.db.transaction() as cleanup_conn:
                        cleanup_conn.execute("DELETE FROM session_run_bindings WHERE run_id = ?;", (run_id,))
                        cleanup_conn.execute("DELETE FROM task_packets WHERE run_id = ?;", (run_id,))
                        cleanup_conn.execute("DELETE FROM workflow_steps WHERE run_id = ?;", (run_id,))
                        cleanup_conn.execute("DELETE FROM workers WHERE run_id = ?;", (run_id,))
                        cleanup_conn.execute("DELETE FROM inbox_messages WHERE run_id = ?;", (run_id,))
                        cleanup_conn.execute("DELETE FROM native_actions WHERE run_id = ?;", (run_id,))
                        cleanup_conn.execute("DELETE FROM board_messages WHERE run_id = ?;", (run_id,))
                        cleanup_conn.execute("DELETE FROM runs WHERE id = ?;", (run_id,))
                except Exception:
                    pass
            raise

    def _boost_begin_bakeoff(
        self,
        *,
        run_id: str,
        pkt: dict[str, Any],
        bakeoff_variants: list[str],
        verifier: str,
        title: str,
        goal: str,
        step_criteria: list[str],
        explicit_key: str | None,
        idempotency_token: str | None,
        session_id: str | None,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Create 2 isolated A/B bake-off workspaces & candidate steps in one atomic transaction."""
        base_step_key = _clean_opt_str(args.get("step_key"))
        step_keys = [
            f"{base_step_key}-{v}" if base_step_key else f"bakeoff-{v}"
            for v in bakeoff_variants
        ]
        # Pre-check readonly conflicts before checking out any workspaces.
        source_root = self.workspace_mgr.run_source_root(run_id)
        ro_conflicts = detect_readonly_ownership_conflicts(
            source_root,
            pkt.get("file_ownership") or {},
            pkt.get("shared_readonly_paths"),
        )
        if ro_conflicts:
            first = ro_conflicts[0]
            raise WorkflowConflictError(
                f"readonly_path_conflict: owner {first.get('owner')!r} scope {first.get('owner_scope')!r} "
                f"overlaps shared_readonly_paths {first.get('readonly_scope')!r}"
            )
        for v in bakeoff_variants:
            if v not in (pkt.get("file_ownership") or {}):
                raise WorkflowConflictError(f"Bake-off variant {v!r} has no frozen file ownership in task packet")

        bakeoff_group_id = "bakeoff_" + uuid.uuid4().hex[:12]
        # Pre-seed boost_bakeoff metadata before step_advance(dispatch) so _are_bakeoff_peers exempts the pair.
        initial_bakeoff = {
            "group_id": bakeoff_group_id,
            "status": "active",
            "owners": list(bakeoff_variants),
            "step_keys": list(step_keys),
            "step_ids": [],
            "workspace_ids": [],
            "variants": [
                {"owner": v, "step_key": sk}
                for v, sk in zip(bakeoff_variants, step_keys, strict=True)
            ],
            "created_at": time.time(),
        }
        self._save_run_metadata_patch(run_id, {"boost_bakeoff": initial_bakeoff})

        base_mode = str(args.get("workspace_base_mode") or "auto").strip()
        git_backend_arg = str(args.get("git_backend") or "auto").strip()
        if base_mode == "git_worktree" and git_backend_arg == "auto":
            git_backend_arg = "worktree"

        prepared_list: list[PreparedWorkspaceCheckout] = []
        try:
            for v in bakeoff_variants:
                prep_ws = self.workspace_mgr.prepare_workspace_checkout(
                    run_id,
                    v,
                    copy_env=args.get("copy_env", True),
                    dep_mode=str(args.get("dep_mode") or "none"),
                    git_backend=git_backend_arg,
                )
                prepared_list.append(prep_ws)

            roots: list[Path] = []
            if any(p.mode == "snapshot" for p in prepared_list):
                for p in prepared_list:
                    if p.mode == "snapshot":
                        if not p.ws_dir.is_dir() or _is_reparse_or_symlink(p.ws_dir):
                            raise WorkflowConflictError(f"Prepared checkout missing or aliased: {p.ws_dir}")
                        if p.source_root not in roots:
                            roots.append(p.source_root)

            sender = str(args.get("sender") or "coordinator").strip() or "coordinator"
            ver_task_name = _clean_opt_str(args.get("verifier_task_name")) or _sanitize_task_name(verifier, "verifier")
            raw_body = _clean_opt_str(args.get("instruction")) or _clean_opt_str(args.get("body_md")) or goal
            native_group_id = "ng_" + uuid.uuid4().hex

            committed_ws: list[dict[str, Any]] = []
            committed_steps: list[dict[str, Any]] = []
            committed_workers: list[dict[str, Any]] = []
            committed_msgs: list[dict[str, Any]] = []
            begun_actions: list[dict[str, Any]] = []

            with self.workflow.snapshot_transaction(run_id, roots) as (conn, gate):
                self.board.worker_register(
                    run_id,
                    verifier,
                    "verifier",
                    agent_id=args.get("verifier_agent_id"),
                    task_name=ver_task_name if not args.get("verifier_agent_id") else None,
                    status="waiting",
                )
                for idx, (v, sk, prep_ws) in enumerate(zip(bakeoff_variants, step_keys, prepared_list, strict=True)):
                    ws = self.workspace_mgr.commit_workspace_record(prep_ws, cleanup_on_error=False)
                    t_name = _sanitize_task_name(v, f"coder_{idx + 1}")
                    w = self.board.worker_register(
                        run_id,
                        v,
                        "coder",
                        task_name=t_name,
                        status="waiting",
                        workspace_id=ws["id"],
                        current_task=f"{title} ({v})",
                    )
                    st = self.workflow.step_save(
                        run_id=run_id,
                        step_key=sk,
                        owner=v,
                        verifier=verifier,
                        workspace_id=ws["id"],
                        kind="task",
                        handoff_required=False,
                        criteria=step_criteria,
                        complexity=str(args.get("complexity") or "normal"),
                        execution_kind="native",
                    )
                    st = gate.step_advance(st["id"], "dispatch", st["revision"])
                    if roots and prep_ws.mode == "snapshot":
                        if st["checkpoint"]["admission"]["base_manifest"] != prep_ws.snapshot_manifest["files"]:
                            raise WorkflowConflictError("Source changed during bake-off workspace checkout")
                    m_key = f"{explicit_key}:{v}" if explicit_key else f"{st['id']}:dispatch:{v}:r{st['revision']}"
                    sent = self.inbox.send(
                        run_id=run_id,
                        sender=sender,
                        recipient=v,
                        key=m_key,
                        kind="task",
                        summary=f"{sk}: bake-off candidate ({v})",
                        body_md=raw_body,
                        step_id=st["id"],
                    )
                    msg = sent["message"]
                    w_now = self.db.get_worker_by_name(run_id, v)
                    assert w_now is not None
                    act_type = "spawn_agent" if not w_now["agent_id"] else "followup_task"
                    _snap, _skey, src_digest, _cdigest = self.native_actions._source(
                        conn, run_id, "inbox", msg["id"], v, act_type
                    )
                    claimed = self.native_actions._update_transaction(
                        action="claim",
                        run_id=run_id,
                        source_type="inbox",
                        source_id=msg["id"],
                        recipient=v,
                        action_type=act_type,
                        source_digest=src_digest,
                        _skip_expire=True,
                    )
                    begun = self.native_actions._update_transaction(
                        action="begin",
                        action_id=claimed["action_id"],
                        claim_token=claimed["claim_token"],
                        expected_revision=claimed["revision"],
                        _skip_expire=True,
                    )
                    committed_ws.append(ws)
                    committed_steps.append(self.workflow.get_step(st["id"]))
                    committed_workers.append(w_now)
                    committed_msgs.append(msg)
                    begun_actions.append(begun)

                frozen_group = {"id": native_group_id, "members": [b["action_id"] for b in begun_actions]}
                for ws, begun in zip(committed_ws, begun_actions, strict=True):
                    snap_with_group = begun["snapshot"] | {
                        "dispatch_workspace_id": ws["id"],
                        "native_group": frozen_group,
                    }
                    conn.execute(
                        "UPDATE native_actions SET snapshot_json=? WHERE action_id=?",
                        (json.dumps(snap_with_group, ensure_ascii=False), begun["action_id"]),
                    )

                if session_id:
                    self._guard_session_bind_in_tx(conn, session_id, run_id)
                    self.db.upsert_session_binding(session_id, run_id)

                final_bakeoff = {
                    **initial_bakeoff,
                    "step_ids": [s["id"] for s in committed_steps],
                    "workspace_ids": [w["id"] for w in committed_ws],
                    "variants": [
                        {
                            "owner": v,
                            "step_id": s["id"],
                            "step_key": s["step_key"],
                            "workspace_id": w["id"],
                            "workspace_path": w["path"],
                        }
                        for v, s, w in zip(bakeoff_variants, committed_steps, committed_ws, strict=True)
                    ],
                }
                meta_row = conn.execute("SELECT metadata_json FROM runs WHERE id = ?;", (run_id,)).fetchone()
                cur_meta = json.loads(meta_row["metadata_json"] or "{}") if meta_row else {}
                cur_meta["boost_bakeoff"] = final_bakeoff
                cur_meta["boost_begin_idempotency"] = {
                    "token": idempotency_token,
                    "message_key": explicit_key,
                    "session_id": session_id,
                    "execution_kind": "native",
                    "step_key": step_keys[0],
                    "bakeoff_variants": list(bakeoff_variants),
                    "group_id": native_group_id,
                }
                conn.execute(
                    "UPDATE runs SET metadata_json = ?, updated_at = ? WHERE id = ?;",
                    (json.dumps(cur_meta, ensure_ascii=False), time.time(), run_id),
                )
        except BaseException:
            for p in prepared_list:
                self.workspace_mgr.cleanup_prepared_workspace(p)
            raise

        spawn_plan: list[dict[str, Any]] = []
        compact_steps: list[dict[str, Any]] = []
        compact_workspaces: list[dict[str, Any]] = []
        group_members: list[dict[str, Any]] = []
        for st, ws, w, msg, begun in zip(
            committed_steps, committed_ws, committed_workers, committed_msgs, begun_actions, strict=True
        ):
            c_step = _strip_step_manifests(st)
            c_ws = _compact_workspace_payload(ws, extra_stats=_extract_workspace_copy_stats(ws))
            compact_steps.append(c_step)
            compact_workspaces.append(c_ws)
            target_path = w["agent_id"] or w.get("pending_agent_path") or ""
            t_name = target_path.removeprefix("/root/") if target_path.startswith("/root/") else w["name"]
            hint = {
                "host_tool": "spawn_agent" if begun["action_type"] == "spawn_agent" else "followup_task",
                "task_name": t_name,
                "target_agent_path": target_path,
                "omit_arguments": ["model", "reasoning_effort"],
                "step_id": st["id"],
                "message_id": msg["id"],
                "workspace_path": ws["path"],
                "next_mcp_tool": "native_action_record_call",
            }
            item_plan = {
                "owner": st["owner"],
                "step_id": st["id"],
                "step_key": st["step_key"],
                "workspace_id": ws["id"],
                "workspace_path": ws["path"],
                "message_id": msg["id"],
                "message_key": msg["key"],
                "board_seq": msg["board_seq"],
                "action_id": begun["action_id"],
                "action_type": begun["action_type"],
                "target_agent_path": target_path,
                "claim_token": begun["claim_token"],
                "expected_revision": begun["revision"],
                "lease_expires_at": begun["lease_expires_at"],
                "native_call_hint": hint,
            }
            spawn_plan.append(item_plan)
            group_members.append({
                "action_id": begun["action_id"],
                "claim_token": begun["claim_token"],
                "expected_revision": begun["revision"],
            })
            self._emit("workspace_updated", {"run_id": run_id, "workspace": c_ws}, run_id=run_id)
            self._emit("worker_updated", {"run_id": run_id, "worker": w}, run_id=run_id)
            self._emit("workflow_updated", {"run_id": run_id, "step": c_step}, run_id=run_id)
            self._emit("inbox_updated", {"run_id": run_id, "message": msg}, run_id=run_id)

        self._emit(
            "native_action_updated",
            {
                "run_id": run_id,
                "group_id": native_group_id,
                "members": [{"action_id": b["action_id"], "status": b["status"]} for b in begun_actions],
            },
            run_id=run_id,
        )
        run_obj = self.db.get_run(run_id)
        assert run_obj is not None
        proj = self.db.get_project(run_obj["project_id"])
        return {
            "run_id": run_id,
            "run": run_obj,
            "project_root": proj["root_path"] if proj else None,
            "source_root": str(self.workspace_mgr.run_source_root(run_id)),
            "packet_version": pkt["version"],
            "task_packet": pkt,
            "bakeoff": final_bakeoff,
            "group_id": native_group_id,
            "members": group_members,
            "steps": compact_steps,
            "workspaces": compact_workspaces,
            "spawn_plan": spawn_plan,
            "step": compact_steps[0],
            "workspace": compact_workspaces[0],
            "dispatch_ticket": None,
            "idempotent_replay": False,
            "cli_executables": _discover_cli_executables(),
        }

    def _prepare_wave(self, run_id: str, args: dict[str, Any]) -> dict[str, Any]:
        """Batch wave dispatch: whole-wave pre-checkout admission, serial checkouts, single group action."""
        wave_items = args.get("wave_items")
        if not isinstance(wave_items, list) or not wave_items or len(wave_items) > 50:
            raise ValueError("prepare_wave requires wave_items with 1..50 item objects")
        if any(not isinstance(item, dict) for item in wave_items):
            raise ValueError("Every entry in wave_items must be a JSON object")

        self.native_actions.expire()
        run_pre = self.db.get_run(run_id)
        if run_pre is None:
            raise NotFoundError(f"Run not found: {run_id}")
        if run_pre["status"] != "active":
            raise WorkflowConflictError(f"Workflow run is not active: {run_id}")
        packet = self.db.get_task_packet(run_id)
        if packet is None:
            raise WorkflowConflictError("Freeze a task packet before prepare_wave")
        if packet.get("status") == "draft_review":
            raise WorkflowConflictError(
                "Task packet status is 'draft_review' (plan_gate active); freeze task_packet_save(..., status='frozen') before coding dispatch"
            )
        if args.get("session_id") is not None:
            with self.db.read_connection() as rconn:
                self._guard_session_bind_in_tx(rconn, str(args["session_id"]).strip(), run_id)

        source_root = self.workspace_mgr.run_source_root(run_id)
        ro_conflicts = detect_readonly_ownership_conflicts(
            source_root,
            packet.get("file_ownership") or {},
            packet.get("shared_readonly_paths"),
        )
        if ro_conflicts:
            first = ro_conflicts[0]
            raise WorkflowConflictError(
                f"readonly_path_conflict: owner {first.get('owner')!r} scope {first.get('owner_scope')!r} "
                f"overlaps shared_readonly_paths {first.get('readonly_scope')!r}"
            )

        existing_steps = [s for s in self.workflow._steps(run_id) if not is_superseded_step(s)]
        steps_by_id = {s["id"]: s for s in existing_steps}
        steps_by_key = {s["step_key"]: s for s in existing_steps}
        default_verifier = _clean_opt_str(args.get("verifier")) or "verifier"
        default_ver_task = _clean_opt_str(args.get("verifier_task_name"))
        default_create_ws = bool(args["create_workspace"]) if "create_workspace" in args else True
        sender = str(args.get("sender") or "coordinator").strip() or "coordinator"

        normalized_items: list[dict[str, Any]] = []
        seen_owners: set[str] = set()
        seen_step_keys: set[str] = set()
        seen_msg_keys: set[str] = set()
        wave_scopes: list[tuple[str, str, list[str]]] = []

        for idx, item in enumerate(wave_items):
            ex_step: dict[str, Any] | None = None
            if _clean_opt_str(item.get("step_id")):
                ex_step = steps_by_id.get(str(item["step_id"]).strip())
                if ex_step is None:
                    raise NotFoundError(f"Workflow step not found: {item['step_id']}")
            elif _clean_opt_str(item.get("step_key")) and str(item["step_key"]).strip() in steps_by_key:
                cand_ex = steps_by_key[str(item["step_key"]).strip()]
                if cand_ex["state"] in {"planned", "rework"}:
                    ex_step = cand_ex
                else:
                    raise WorkflowConflictError(
                        f"Wave step_key {cand_ex['step_key']!r} already exists in state {cand_ex['state']!r}"
                    )

            owner = _clean_opt_str(item.get("owner")) or _clean_opt_str(item.get("recipient")) or (ex_step["owner"] if ex_step else None)
            if not owner:
                raise ValueError(f"wave_items[{idx}] requires owner")
            verifier = _clean_opt_str(item.get("verifier")) or (ex_step["verifier"] if ex_step else default_verifier)
            if owner == verifier:
                raise WorkflowConflictError(f"wave_items[{idx}] author and verifier must be distinct ({owner!r})")
            step_key = (
                ex_step["step_key"]
                if ex_step is not None
                else (_clean_opt_str(item.get("step_key")) or _clean_opt_str(item.get("title")) or f"wave-{owner}")
            )
            if owner in seen_owners:
                raise WorkflowConflictError(f"Duplicate wave owner {owner!r}; each wave item must have a distinct owner")
            if step_key in seen_step_keys:
                raise WorkflowConflictError(f"Duplicate wave step_key {step_key!r}")
            seen_owners.add(owner)
            seen_step_keys.add(step_key)

            fo = packet.get("file_ownership") or {}
            if owner not in fo or not fo[owner]:
                raise WorkflowConflictError(f"Wave owner {owner!r} has no frozen file ownership in task packet")
            try:
                owner_scopes = ownership_scopes(source_root, fo[owner])
            except ValueError as exc:
                raise WorkflowConflictError(f"Invalid ownership scope for {owner!r}: {exc}") from exc
            if not owner_scopes:
                raise WorkflowConflictError(f"Wave owner {owner!r} has empty ownership scope")
            for prev_owner, prev_sk, prev_scopes in wave_scopes:
                if admission_overlap(owner_scopes, prev_scopes):
                    raise WorkflowConflictError(
                        f"Concurrent file_ownership overlap in wave between {prev_sk!r} (@{prev_owner}) and {step_key!r} (@{owner})"
                    )
            wave_scopes.append((owner, step_key, owner_scopes))

            # Also check against already in-flight steps outside this wave.
            for active_s in existing_steps:
                if ex_step is not None and active_s["id"] == ex_step["id"]:
                    continue
                if active_s["state"] in {
                    "dispatched", "implementing", "candidate_review", "ready_to_merge",
                    "rework", "integrating", "reconciliation_required",
                }:
                    other_raw = fo.get(active_s["owner"]) or []
                    if other_raw:
                        other_scopes = ownership_scopes(source_root, other_raw)
                        if admission_overlap(owner_scopes, other_scopes):
                            raise WorkflowConflictError(
                                f"Concurrent file_ownership overlap between active step {active_s['step_key']!r} and wave item {step_key!r}"
                            )

            raw_deps = item.get("dependencies") if item.get("dependencies") is not None else (
                args.get("dependencies") if args.get("dependencies") is not None else (ex_step["dependencies"] if ex_step else [])
            )
            if not isinstance(raw_deps, list):
                raise ValueError(f"wave_items[{idx}].dependencies must be a list")
            # Reject intra-wave dependencies before resolving.
            for raw_d in raw_deps:
                if isinstance(raw_d, str) and raw_d.strip() in seen_step_keys | {
                    str(wi.get("step_key") or "").strip() for wi in wave_items
                }:
                    if raw_d.strip() not in steps_by_key or steps_by_key[raw_d.strip()]["state"] != "done":
                        raise WorkflowConflictError(
                            f"Wave item {step_key!r} depends on {raw_d!r} which is not an already-completed upstream wave step"
                        )
            resolved_deps = self._resolve_step_dependencies(run_id, raw_deps) or []
            upstream_packs: list[dict[str, Any]] = []
            for dep_id in resolved_deps:
                dep_step = steps_by_id.get(dep_id)
                if dep_step is None:
                    raise WorkflowConflictError(f"Wave item {step_key!r} references unknown dependency {dep_id!r}")
                if dep_step["state"] != "done":
                    raise WorkflowConflictError(
                        f"Upstream dependency {dep_step['step_key']!r} ({dep_id}) is {dep_step['state']!r}, expected 'done'"
                    )
                if dep_step.get("workspace_id"):
                    dep_ws = self.db.get_workspace(dep_step["workspace_id"])
                    has_proof = bool(((dep_step.get("checkpoint") or {}).get("merge") or {}).get("proof"))
                    if dep_ws is None or dep_ws["status"] not in {"merged", "cleaned"} or not has_proof:
                        raise WorkflowConflictError(
                            f"Upstream dependency {dep_step['step_key']!r} ({dep_id}) has not been formally merged into the main tree via workspace_merge"
                        )
                pack = (dep_step.get("checkpoint") or {}).get("wave_handoff_pack")
                if not isinstance(pack, dict):
                    pack = self.workflow._build_wave_handoff_pack(dep_step)
                upstream_packs.append(pack)

            item_msg_key = _clean_opt_str(item.get("message_key")) or _clean_opt_str(item.get("key"))
            if item_msg_key:
                if item_msg_key in seen_msg_keys:
                    raise ValueError(f"Duplicate message_key {item_msg_key!r} inside wave_items")
                seen_msg_keys.add(item_msg_key)
                with self.db.read_connection() as rconn:
                    if rconn.execute(
                        "SELECT 1 FROM inbox_messages WHERE run_id=? AND sender=? AND key=?",
                        (run_id, sender, item_msg_key),
                    ).fetchone() is not None:
                        raise InboxConflictError(f"Dispatch message_key {item_msg_key!r} already exists")

            create_ws = bool(item["create_workspace"]) if "create_workspace" in item else default_create_ws
            task_name = _clean_opt_str(item.get("task_name")) or _sanitize_task_name(owner)
            ver_task_name = _clean_opt_str(item.get("verifier_task_name")) or default_ver_task or _sanitize_task_name(verifier, "verifier")
            default_kind = "milestone" if run_pre["mode"] == "teamwork" else "task"
            step_kind = str(item.get("step_kind") or item.get("kind") or (ex_step["kind"] if ex_step else default_kind))
            handoff_req = (
                bool(item["handoff_required"])
                if "handoff_required" in item and item["handoff_required"] is not None
                else (bool(args["handoff_required"]) if "handoff_required" in args else None)
            )
            criteria = (
                item.get("criteria")
                if item.get("criteria") is not None
                else (item.get("acceptance_criteria") if item.get("acceptance_criteria") is not None else (ex_step["criteria"] if ex_step else None))
            )
            title = _clean_opt_str(item.get("title")) or _clean_opt_str(item.get("summary")) or step_key
            instruction = _clean_opt_str(item.get("instruction")) or _clean_opt_str(item.get("body_md")) or title
            normalized_items.append({
                "existing_step": ex_step,
                "owner": owner,
                "verifier": verifier,
                "step_key": step_key,
                "task_name": task_name,
                "agent_id": _clean_opt_str(item.get("agent_id")),
                "verifier_task_name": ver_task_name,
                "verifier_agent_id": _clean_opt_str(item.get("verifier_agent_id")) or _clean_opt_str(args.get("verifier_agent_id")),
                "create_workspace": create_ws,
                "step_kind": step_kind,
                "handoff_required": handoff_req,
                "criteria": criteria,
                "dependencies": resolved_deps,
                "complexity": str(item.get("complexity") or args.get("complexity") or "normal"),
                "title": title,
                "instruction": instruction,
                "message_key": item_msg_key,
                "upstream_handoffs": upstream_packs,
            })

        # Validate interface_contracts across existing steps + all prospective wave items BEFORE any workspace checkout!
        if packet.get("interface_contracts"):
            prospective_all: list[dict[str, Any]] = [
                s for s in existing_steps if s["step_key"] not in seen_step_keys
            ]
            for ni in normalized_items:
                ex_s = ni["existing_step"]
                prospective_all.append({
                    "id": ex_s["id"] if ex_s else f"__prospective_{ni['step_key']}__",
                    "step_key": ni["step_key"],
                    "owner": ni["owner"],
                    "dependencies": list(ni["dependencies"]),
                })
            ic_mismatches = [
                m
                for m in validate_interface_contract_dependencies(packet.get("interface_contracts"), prospective_all)
                if m.get("consumer_step_key") in seen_step_keys
            ]
            if ic_mismatches:
                m0 = ic_mismatches[0]
                raise WorkflowConflictError(
                    f"unmet_interface_producer_dependency: wave item {m0.get('consumer_step_key')!r} consumes contract "
                    f"{m0.get('contract_id')!r} without depending on producer {m0.get('producer_step_key')!r}"
                )

        # Phase 1: Serial two-phase workspace checkouts outside DB lock (0 residual dirs on failure).
        base_mode = str(args.get("workspace_base_mode") or "auto").strip()
        git_backend_arg = str(args.get("git_backend") or "auto").strip()
        if base_mode == "git_worktree" and git_backend_arg == "auto":
            git_backend_arg = "worktree"

        prepared_by_idx: dict[int, PreparedWorkspaceCheckout] = {}
        try:
            for idx, ni in enumerate(normalized_items):
                if ni["create_workspace"]:
                    prepared_by_idx[idx] = self.workspace_mgr.prepare_workspace_checkout(
                        run_id,
                        ni["owner"],
                        copy_env=args.get("copy_env", True),
                        dep_mode=str(args.get("dep_mode") or "none"),
                        git_backend=git_backend_arg,
                    )

            roots: list[Path] = []
            for prep_ws in prepared_by_idx.values():
                if prep_ws.mode == "snapshot" and run_pre["workflow_version"] == 5:
                    if not prep_ws.ws_dir.is_dir() or _is_reparse_or_symlink(prep_ws.ws_dir):
                        raise WorkflowConflictError(f"Prepared checkout missing or aliased: {prep_ws.ws_dir}")
                    if prep_ws.source_root not in roots:
                        roots.append(prep_ws.source_root)

            native_group_id = "ng_" + uuid.uuid4().hex
            committed_records: list[tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []

            with self.workflow.snapshot_transaction(run_id, roots) as (conn, gate):
                if self.db.get_task_packet(run_id) != packet:
                    raise WorkflowConflictError("Task packet changed during wave workspace checkouts")
                for idx, ni in enumerate(normalized_items):
                    prep_ws = prepared_by_idx.get(idx)
                    ws: dict[str, Any] | None = None
                    if prep_ws is not None:
                        ws = self.workspace_mgr.commit_workspace_record(prep_ws, cleanup_on_error=False)
                    elif ni["existing_step"] and ni["existing_step"].get("workspace_id"):
                        ws = self.db.get_workspace(ni["existing_step"]["workspace_id"])

                    ver_name = ni["verifier"]
                    ex_ver = self.db.get_worker_by_name(run_id, ver_name)
                    if ex_ver is None:
                        self.board.worker_register(
                            run_id,
                            ver_name,
                            "verifier",
                            agent_id=ni["verifier_agent_id"],
                            task_name=ni["verifier_task_name"] if not ni["verifier_agent_id"] else None,
                            status="waiting",
                        )

                    ex_owner_w = self.db.get_worker_by_name(run_id, ni["owner"])
                    role = ex_owner_w["role"] if ex_owner_w else ("swarm_worker" if run_pre["mode"] == "swarm" else "coder")
                    w = self.board.worker_register(
                        run_id,
                        ni["owner"],
                        role,
                        agent_id=ni["agent_id"],
                        task_name=ni["task_name"] if not (ni["agent_id"] or (ex_owner_w and ex_owner_w["agent_id"])) else None,
                        status=ex_owner_w["status"] if ex_owner_w else "waiting",
                        workspace_id=ws["id"] if ws else None,
                        current_task=ni["title"],
                    )

                    ex_s = ni["existing_step"]
                    st = self.workflow.step_save(
                        run_id=run_id,
                        step_key=ni["step_key"],
                        owner=ni["owner"],
                        verifier=ver_name,
                        workspace_id=ws["id"] if ws else None,
                        dependencies=ni["dependencies"],
                        kind=ni["step_kind"],
                        step_id=ex_s["id"] if ex_s else None,
                        expected_revision=ex_s["revision"] if ex_s else None,
                        handoff_required=ni["handoff_required"],
                        criteria=ni["criteria"],
                        complexity=ni["complexity"],
                        execution_kind="native",
                    )
                    adv_action = "start_rework" if st["state"] == "rework" else "dispatch"
                    st = gate.step_advance(
                        st["id"],
                        adv_action,
                        st["revision"],
                        agent_id=ni["agent_id"] if adv_action == "dispatch" else None,
                    )
                    if roots and prep_ws is not None and prep_ws.mode == "snapshot":
                        if st["checkpoint"]["admission"]["base_manifest"] != prep_ws.snapshot_manifest["files"]:
                            raise WorkflowConflictError("Source changed during wave workspace checkout")

                    up_handoffs = self.workflow.upstream_handoffs_for_step(st)
                    body_md = self._inject_upstream_handoffs_into_body(ni["instruction"], up_handoffs)
                    m_key = ni["message_key"] or (
                        f"{st['id']}:{adv_action}:{st['state']}:v{st['packet_version']}:c{st['contract_revision']}:a{st['attempt']}:r{st['revision']}"
                    )
                    sent = self.inbox.send(
                        run_id=run_id,
                        sender=sender,
                        recipient=ni["owner"],
                        key=m_key,
                        kind="rework" if adv_action == "start_rework" else "task",
                        summary=f"{st['step_key']}: {ni['title']}"[:160],
                        body_md=body_md,
                        step_id=st["id"],
                    )
                    msg = sent["message"]
                    w_now = self.db.get_worker_by_name(run_id, ni["owner"])
                    assert w_now is not None
                    act_type = "spawn_agent" if not w_now["agent_id"] else "followup_task"
                    _snap, _skey, src_digest, _cdigest = self.native_actions._source(
                        conn, run_id, "inbox", msg["id"], ni["owner"], act_type
                    )
                    claimed = self.native_actions._update_transaction(
                        action="claim",
                        run_id=run_id,
                        source_type="inbox",
                        source_id=msg["id"],
                        recipient=ni["owner"],
                        action_type=act_type,
                        source_digest=src_digest,
                        _skip_expire=True,
                    )
                    begun = self.native_actions._update_transaction(
                        action="begin",
                        action_id=claimed["action_id"],
                        claim_token=claimed["claim_token"],
                        expected_revision=claimed["revision"],
                        _skip_expire=True,
                    )
                    committed_records.append((
                        self.workflow.get_step(st["id"]),
                        ws,
                        w_now,
                        msg,
                        begun,
                        up_handoffs,
                    ))

                frozen_group = {"id": native_group_id, "members": [rec[4]["action_id"] for rec in committed_records]}
                for _st, ws, _w, _msg, begun, _up in committed_records:
                    snap_with_group = begun["snapshot"] | {
                        "dispatch_workspace_id": ws["id"] if ws else None,
                        "native_group": frozen_group,
                    }
                    conn.execute(
                        "UPDATE native_actions SET snapshot_json=? WHERE action_id=?",
                        (json.dumps(snap_with_group, ensure_ascii=False), begun["action_id"]),
                    )

                if args.get("session_id") is not None:
                    bind_sid = str(args["session_id"]).strip()
                    self._guard_session_bind_in_tx(conn, bind_sid, run_id)
                    self.db.upsert_session_binding(bind_sid, run_id)
        except BaseException:
            for prep_ws in prepared_by_idx.values():
                self.workspace_mgr.cleanup_prepared_workspace(prep_ws)
            raise

        spawn_plan: list[dict[str, Any]] = []
        group_members: list[dict[str, Any]] = []
        compact_steps: list[dict[str, Any]] = []
        compact_workspaces: list[dict[str, Any] | None] = []
        refreshed = self._sync_run_agent_models(run_id)
        for st, ws, w, msg, begun, up_handoffs in committed_records:
            c_step = _strip_step_manifests(st)
            c_ws = _compact_workspace_payload(ws, extra_stats=_extract_workspace_copy_stats(ws)) if ws else None
            w_out = refreshed.get(w["name"], w)
            compact_steps.append(c_step)
            compact_workspaces.append(c_ws)
            target_path = w_out["agent_id"] or w_out.get("pending_agent_path") or ""
            t_name = target_path.removeprefix("/root/") if target_path.startswith("/root/") else w_out["name"]
            ws_path = ws["path"] if ws else None
            if begun["action_type"] == "spawn_agent":
                hint = {
                    "host_tool": "spawn_agent",
                    "task_name": t_name,
                    "target_agent_path": target_path,
                    "omit_arguments": ["model", "reasoning_effort"],
                    "step_id": st["id"],
                    "message_id": msg["id"],
                    "workspace_path": ws_path,
                    "next_mcp_tool": "native_action_record_call",
                }
            else:
                hint = {
                    "host_tool": "followup_task",
                    "target": target_path,
                    "target_agent_path": target_path,
                    "step_id": st["id"],
                    "message_id": msg["id"],
                    "workspace_path": ws_path,
                    "next_mcp_tool": "native_action_record_call",
                }
            plan_entry = {
                "owner": st["owner"],
                "verifier": st["verifier"],
                "step_id": st["id"],
                "step_key": st["step_key"],
                "step": c_step,
                "workspace": c_ws,
                "workspace_id": ws["id"] if ws else None,
                "workspace_path": ws_path,
                "message_id": msg["id"],
                "message_key": msg["key"],
                "board_seq": msg["board_seq"],
                "action_id": begun["action_id"],
                "action_type": begun["action_type"],
                "target_agent_path": target_path,
                "claim_token": begun["claim_token"],
                "expected_revision": begun["revision"],
                "lease_expires_at": begun["lease_expires_at"],
                "upstream_handoffs": up_handoffs,
                "native_call_hint": hint,
            }
            spawn_plan.append(plan_entry)
            group_members.append({
                "action_id": begun["action_id"],
                "claim_token": begun["claim_token"],
                "expected_revision": begun["revision"],
            })
            if c_ws is not None:
                self._emit("workspace_updated", {"run_id": run_id, "workspace": c_ws}, run_id=run_id)
            self._emit("worker_updated", {"run_id": run_id, "worker": w_out}, run_id=run_id)
            self._emit("workflow_updated", {"run_id": run_id, "step": c_step}, run_id=run_id)
            self._emit("inbox_updated", {"run_id": run_id, "message": msg}, run_id=run_id)

        self._emit(
            "native_action_updated",
            {
                "run_id": run_id,
                "group_id": native_group_id,
                "members": [{"action_id": rec[4]["action_id"], "status": rec[4]["status"]} for rec in committed_records],
            },
            run_id=run_id,
        )
        if args.get("session_id") is not None:
            self._emit("session_updated", {"run_id": run_id, "session_id": str(args["session_id"]).strip()}, run_id=run_id)

        return {
            "run_id": run_id,
            "group_id": native_group_id,
            "members": group_members,
            "spawn_plan": spawn_plan,
            "steps": compact_steps,
            "workspaces": compact_workspaces,
        }

    def _handle_workflow_prepare_dispatch(self, args: dict[str, Any]) -> dict[str, Any]:
        dispatch_action = str(args.get("dispatch_action") or "dispatch").strip()
        if dispatch_action == "boost_begin":
            return self._boost_begin(args)
        run_id = self._require_str(args, "run_id").strip()
        if dispatch_action == "prepare_wave":
            return self._prepare_wave(run_id, args)
        if dispatch_action == "accept_local":
            return self._accept_local(run_id, args)
        submit_local = dispatch_action == "submit_local_for_verify"
        if submit_local:
            allowed = {"run_id", "dispatch_action", "step_id", "expected_step_revision", "advance_agent_id",
                       "task_name", "verifier_task_name", "message_key", "key", "instruction", "session_id"}
            if extra := args.keys() - allowed:
                raise ValueError(f"Unsupported submit_local_for_verify arguments: {sorted(extra)}")
            self._require_str(args, "step_id")
            self._require_str(args, "advance_agent_id")
            self._require_str(args, "message_key" if "message_key" in args else "key")
            if type(args.get("expected_step_revision")) is not int:
                raise ValueError("submit_local_for_verify requires expected_step_revision")
            dispatch_action = "request_verify"
        final_verify = dispatch_action == "request_final_verify"
        if final_verify:
            if args.get("create_workspace") or args.get("save_step") or args.get("workspace_id"):
                raise ValueError("request_final_verify reviews the merged source tree; it takes no workspace or step save")
            dispatch_action = "request_verify"
        if dispatch_action not in {"dispatch", "start_rework", "request_verify"}:
            raise ValueError(
                f"Invalid dispatch_action {dispatch_action!r}; expected dispatch, start_rework, request_verify, "
                "request_final_verify, boost_begin, prepare_wave, accept_local or submit_local_for_verify"
            )
        create_ws = args.get("create_workspace", False)
        if type(create_ws) is not bool:
            raise ValueError("create_workspace must be a boolean")
        sender = str(args.get("sender") or "coordinator").strip()
        if not sender:
            raise ValueError("sender must be a non-empty string")
        key_field = "message_key" if args.get("message_key") else "key"
        explicit_key = self._require_str(args, key_field).strip() if key_field in args else None
        effort_plan = normalize_effort_plan(args["effort_plan"]) if args.get("effort_plan") is not None else None

        # Fence expired leases before entering the composite transaction so a rollback never erases fences.
        self.native_actions.expire()

        run_pre = self.db.get_run(run_id)
        if run_pre is None:
            raise NotFoundError(f"Run not found: {run_id}")
        if run_pre["status"] != "active":
            raise WorkflowConflictError(f"Workflow run is not active: {run_id}")
        if args.get("session_id") is not None:
            # Fail fast before any workspace checkout; re-checked inside the transaction at binding time.
            with self.db.read_connection() as rconn:
                self._guard_session_bind_in_tx(rconn, str(args["session_id"]).strip(), run_id)

        resolved_deps_top = self._resolve_step_dependencies(run_id, args.get("dependencies"))
        if dispatch_action in {"dispatch", "start_rework"}:
            pre_step_check: dict[str, Any] | None = None
            raw_sid_check = _clean_opt_str(args.get("step_id"))
            if raw_sid_check:
                try:
                    pre_step_check = self.workflow.get_step(raw_sid_check)
                    if pre_step_check["run_id"] != run_id:
                        raise WorkflowConflictError("Workflow step belongs to another run")
                except NotFoundError:
                    pre_step_check = None
            pre_owner_check = _clean_opt_str(args.get("owner")) or _clean_opt_str(args.get("recipient")) or (
                pre_step_check["owner"] if pre_step_check else None
            )
            pre_sk_check = (
                pre_step_check["step_key"]
                if pre_step_check is not None
                else (_clean_opt_str(args.get("step_key")) or raw_sid_check or _clean_opt_str(args.get("title")))
            )
            if pre_owner_check:
                self._require_plan_gate_and_pre_dispatch_admission(
                    run_id,
                    owner_name=pre_owner_check,
                    step_key=pre_sk_check,
                    dep_ids=resolved_deps_top,
                    existing_step=pre_step_check,
                )

        prepared_ws: PreparedWorkspaceCheckout | None = None
        precreated_ws: dict[str, Any] | None = None
        precreated_ws_parent: Path | None = None
        precreated_parent_existed = True
        base_mode = str(args.get("workspace_base_mode") or "auto").strip()
        packet_before_checkout = self.db.get_task_packet(run_id) if create_ws else None
        if create_ws:
            if base_mode not in {"auto", "git_clone", "git_worktree", "snapshot"}:
                raise ValueError(f"Invalid workspace_base_mode: {base_mode!r}")
            if explicit_key is not None:
                with self.db.read_connection() as rconn:
                    if rconn.execute(
                        "SELECT 1 FROM inbox_messages WHERE run_id=? AND sender=? AND key=?",
                        (run_id, sender, explicit_key),
                    ).fetchone() is not None:
                        raise InboxConflictError(
                            "Dispatch message_key already exists; use inbox_get(run_id, sender, message_key) to reconcile"
                        )
            raw_step_id_pre = args.get("step_id")
            pre_step: dict[str, Any] | None = None
            if isinstance(raw_step_id_pre, str) and raw_step_id_pre.strip():
                try:
                    cand_pre = self.workflow.get_step(raw_step_id_pre.strip())
                    if cand_pre["run_id"] != run_id:
                        raise WorkflowConflictError("Workflow step belongs to another run")
                    pre_step = cand_pre
                except NotFoundError:
                    pre_step = None
            pre_owner = args.get("owner").strip() if isinstance(args.get("owner"), str) and args.get("owner").strip() else None
            pre_verifier = args.get("verifier").strip() if isinstance(args.get("verifier"), str) and args.get("verifier").strip() else None
            pre_recipient = args.get("recipient").strip() if isinstance(args.get("recipient"), str) and args.get("recipient").strip() else None
            if dispatch_action in {"dispatch", "start_rework"}:
                pre_target = pre_owner or pre_recipient or (pre_step["owner"] if pre_step else None)
                if not pre_target:
                    raise ValueError("owner (or recipient / existing step_id) is required for dispatch/start_rework")
                if pre_owner and pre_recipient and pre_owner != pre_recipient:
                    raise ValueError("owner and recipient conflict for author dispatch")
            else:
                pre_target = pre_verifier or pre_recipient or (pre_step["verifier"] if pre_step else None)
                if not pre_target:
                    raise ValueError("verifier (or recipient / existing step_id) is required for request_verify")
                if pre_verifier and pre_recipient and pre_verifier != pre_recipient:
                    raise ValueError("verifier and recipient conflict for request_verify")
            git_backend_arg = str(args.get("git_backend") or "auto").strip()
            if base_mode == "git_worktree" and git_backend_arg == "auto":
                git_backend_arg = "worktree"
            use_two_phase_ws = (
                getattr(self.workspace_mgr.workspace_create, "__func__", None)
                is WorkspaceManager.workspace_create
            )
            if use_two_phase_ws:
                prepared_ws = self.workspace_mgr.prepare_workspace_checkout(
                    run_id,
                    pre_target,
                    copy_env=args.get("copy_env", True),
                    dep_mode=str(args.get("dep_mode") or "none"),
                    git_backend=git_backend_arg,
                )
            else:
                proj_pre = self.db.get_project(run_pre["project_id"])
                if proj_pre is not None:
                    precreated_ws_parent = (
                        Path(run_pre["execution_root"] or proj_pre["root_path"]).resolve(strict=False)
                        / WORKSPACES_DIRNAME
                    )
                    precreated_parent_existed = precreated_ws_parent.exists()
                precreated_ws = self.workspace_mgr.workspace_create(
                    run_id,
                    pre_target,
                    copy_env=args.get("copy_env", True),
                    dep_mode=str(args.get("dep_mode") or "none"),
                    git_backend=git_backend_arg,
                )

        try:
            if prepared_ws is not None or precreated_ws is not None:
                actual_ws_mode = prepared_ws.mode if prepared_ws is not None else precreated_ws["mode"]
                expected_db_mode = "git_clone" if base_mode == "git_worktree" else base_mode
                if base_mode != "auto" and actual_ws_mode != expected_db_mode:
                    raise ValueError(
                        f"Requested workspace_base_mode={base_mode!r}, but repository produced {actual_ws_mode!r}"
                    )
            roots = []
            if (prepared_ws is not None and prepared_ws.mode == "snapshot" and dispatch_action == "dispatch"
                    and run_pre["workflow_version"] == 5):
                # Open the newly populated directory before monitoring the parent: on Windows the
                # first stat also publishes the checkout directory's pending last-write notification.
                if not prepared_ws.ws_dir.is_dir() or _is_reparse_or_symlink(prepared_ws.ws_dir):
                    raise WorkflowConflictError(f"Prepared checkout missing or aliased: {prepared_ws.ws_dir}")
                roots.append(prepared_ws.source_root)
            with self.workflow.snapshot_transaction(run_id, roots) as (conn, gate):
                run = self.db.get_run(run_id)
                if run is None:
                    raise NotFoundError(f"Run not found: {run_id}")
                if run["status"] != "active":
                    raise WorkflowConflictError(f"Workflow run is not active: {run_id}")
                if create_ws and self.db.get_task_packet(run_id) != packet_before_checkout:
                    raise WorkflowConflictError("Task packet changed during workspace checkout")
                if explicit_key is not None and conn.execute(
                    "SELECT 1 FROM inbox_messages WHERE run_id=? AND sender=? AND key=?",
                    (run_id, sender, explicit_key),
                ).fetchone() is not None:
                    raise InboxConflictError(
                        "Dispatch message_key already exists; use inbox_get(run_id, sender, message_key) to reconcile"
                    )

                raw_step_id = args.get("step_id")
                existing_step: dict[str, Any] | None = None
                if final_verify:
                    # The final integration step is created/refreshed below; it is never addressed by step_id.
                    raw_step_id = None
                    if not (args.get("verifier") or args.get("recipient")):
                        current = next((s for s in self.workflow._steps_light(run_id) if is_integration_step(s)), None)
                        if current is None:
                            raise ValueError("verifier is required for request_final_verify")
                        args = {**args, "verifier": current["verifier"]}
                if isinstance(raw_step_id, str) and raw_step_id.strip():
                    try:
                        candidate_step = self.workflow.get_step(raw_step_id.strip())
                        if candidate_step["run_id"] != run_id:
                            raise WorkflowConflictError("Workflow step belongs to another run")
                        existing_step = candidate_step
                    except NotFoundError:
                        existing_step = None

                if submit_local:
                    if (run["workflow_version"] != 5 or not existing_step or existing_step["workspace_id"]
                            or existing_step["checkpoint"].get("execution_kind") != "coordinator_local"
                            or existing_step["owner_agent_id"] != args["advance_agent_id"]):
                        raise WorkflowConflictError("Local submit requires the original workflow5 coordinator-local owner")
                    existing_step = self.workflow.step_advance(existing_step["id"], "submit", args["expected_step_revision"])

                explicit_owner = args.get("owner").strip() if isinstance(args.get("owner"), str) and args.get("owner").strip() else None
                explicit_verifier = args.get("verifier").strip() if isinstance(args.get("verifier"), str) and args.get("verifier").strip() else None
                explicit_recipient = args.get("recipient").strip() if isinstance(args.get("recipient"), str) and args.get("recipient").strip() else None

                if dispatch_action in {"dispatch", "start_rework"}:
                    owner_name = explicit_owner or explicit_recipient or (existing_step["owner"] if existing_step else None)
                    if not owner_name:
                        raise ValueError("owner (or recipient / existing step_id) is required for dispatch/start_rework")
                    if explicit_owner and explicit_recipient and explicit_owner != explicit_recipient:
                        raise ValueError("owner and recipient conflict for author dispatch")
                    if existing_step is not None and not bool(args.get("save_step", False)) and owner_name != existing_step["owner"]:
                        raise WorkflowConflictError("Executed work must retain its original author and verifier bindings")
                    verifier_name = explicit_verifier or (existing_step["verifier"] if existing_step else None)
                    target_worker_name = owner_name
                    target_agent_id = args.get("agent_id")
                    target_task_name = args.get("task_name")
                else:
                    verifier_name = explicit_verifier or explicit_recipient or (existing_step["verifier"] if existing_step else None)
                    if not verifier_name:
                        raise ValueError("verifier (or recipient / existing step_id) is required for request_verify")
                    if explicit_verifier and explicit_recipient and explicit_verifier != explicit_recipient:
                        raise ValueError("verifier and recipient conflict for request_verify")
                    if existing_step is not None and not bool(args.get("save_step", False)) and verifier_name != existing_step["verifier"]:
                        raise WorkflowConflictError("Executed work must retain its original author and verifier bindings")
                    if (
                        args.get("agent_id") is not None
                        and args.get("verifier_agent_id") is not None
                        and args["agent_id"] != args["verifier_agent_id"]
                    ):
                        raise ValueError("agent_id and verifier_agent_id conflict for request_verify")
                    if (
                        args.get("task_name") is not None
                        and args.get("verifier_task_name") is not None
                        and args["task_name"] != args["verifier_task_name"]
                    ):
                        raise ValueError("task_name and verifier_task_name conflict for request_verify")
                    owner_name = explicit_owner or (existing_step["owner"] if existing_step else None)
                    target_worker_name = verifier_name
                    target_agent_id = (
                        args.get("agent_id")
                        if args.get("agent_id") is not None
                        else args.get("verifier_agent_id")
                    )
                    target_task_name = (
                        args.get("task_name")
                        if args.get("task_name") is not None
                        else args.get("verifier_task_name")
                    )

                # 1) Optional workspace commit (Phase 2 inside short DB transaction)
                ws: dict[str, Any] | None = None
                created_ws_stats: dict[str, Any] = {}
                requested_ws_id = args.get("workspace_id").strip() if isinstance(args.get("workspace_id"), str) and args.get("workspace_id").strip() else None
                if create_ws:
                    if prepared_ws is not None:
                        if prepared_ws.worker_name != target_worker_name:
                            raise WorkflowConflictError(
                                "Workflow step owner/verifier changed during workspace preparation; retry dispatch"
                            )
                        ws = self.workspace_mgr.commit_workspace_record(
                            prepared_ws,
                            workspace_id=requested_ws_id,
                            cleanup_on_error=False,
                        )
                    else:
                        assert precreated_ws is not None
                        ws = precreated_ws
                        if requested_ws_id and requested_ws_id != ws["id"]:
                            if conn.execute("SELECT 1 FROM workspaces WHERE id = ?;", (requested_ws_id,)).fetchone():
                                raise ValueError(f"Workspace ID already exists: {requested_ws_id}")
                            old_ws_id = ws["id"]
                            conn.execute("UPDATE workspaces SET id = ? WHERE id = ?;", (requested_ws_id, old_ws_id))
                            conn.execute(
                                "UPDATE workers SET workspace_id = ? WHERE run_id = ? AND workspace_id = ?;",
                                (requested_ws_id, run_id, old_ws_id),
                            )
                            ws = self.db.get_workspace(requested_ws_id)
                            assert ws is not None
                    created_ws_stats = _extract_workspace_copy_stats(ws)
                elif requested_ws_id:
                    ws = self.db.get_workspace(requested_ws_id)
                    if ws is None:
                        raise NotFoundError(f"Workspace not found: {requested_ws_id}")
                elif existing_step and existing_step.get("workspace_id"):
                    ws = self.db.get_workspace(existing_step["workspace_id"])

                resolved_ws_id = ws["id"] if ws is not None else None

                # 2) Worker registration (supporting workflow5 pre-spawn task_name)
                existing_target_worker = self.db.get_worker_by_name(run_id, target_worker_name)
                if args.get("role") is not None:
                    resolved_role = str(args["role"]).strip()
                elif existing_target_worker is not None:
                    resolved_role = existing_target_worker["role"]
                elif dispatch_action == "request_verify":
                    resolved_role = "verifier"
                elif run["mode"] == "swarm":
                    resolved_role = "swarm_worker"
                else:
                    resolved_role = "coder"

                if args.get("worker_status") is not None:
                    resolved_worker_status = str(args["worker_status"]).strip()
                elif existing_target_worker is not None:
                    resolved_worker_status = existing_target_worker["status"]
                else:
                    resolved_worker_status = "waiting"

                raw_threshold = args.get("stall_threshold_sec")
                worker = self.board.worker_register(
                    run_id,
                    target_worker_name,
                    resolved_role,
                    agent_id=target_agent_id,
                    task_name=target_task_name,
                    pending_agent_path=args.get("pending_agent_path"),
                    status=resolved_worker_status,
                    workspace_id=resolved_ws_id if dispatch_action != "request_verify" else None,
                    current_task=str(args.get("current_task") or args.get("title") or ""),
                    stall_threshold_sec=int(raw_threshold) if raw_threshold is not None else None,
                )
                if effort_plan is not None:
                    worker = self.db.set_worker_effort(run_id, target_worker_name, plan=effort_plan)

                # In workflow5 (or when verifier_agent_id is given), ensure lazy/companion verifier is registered when creating a step.
                if dispatch_action != "request_verify" and verifier_name:
                    existing_ver_worker = self.db.get_worker_by_name(run_id, verifier_name)
                    if existing_ver_worker is None and (
                        run["workflow_version"] == 5
                        or args.get("verifier_agent_id") is not None
                    ):
                        self.board.worker_register(
                            run_id,
                            verifier_name,
                            "verifier",
                            agent_id=args.get("verifier_agent_id"),
                            task_name=args.get("verifier_task_name"),
                            status="waiting",
                        )
                    elif existing_ver_worker is not None and (
                        args.get("verifier_agent_id") is not None
                        or args.get("verifier_task_name") is not None
                    ):
                        self.board.worker_register(
                            run_id,
                            verifier_name,
                            existing_ver_worker["role"],
                            agent_id=args.get("verifier_agent_id"),
                            task_name=args.get("verifier_task_name"),
                            status=existing_ver_worker["status"],
                        )

                # If lazy verifier is now pre-binding a task_name on request_verify, sync pending_verifier_path on unbound steps.
                if (
                    dispatch_action == "request_verify"
                    and run["workflow_version"] == 5
                    and not worker["agent_id"]
                    and worker.get("pending_agent_path")
                ):
                    unbound_steps = conn.execute(
                        "SELECT id, checkpoint_json FROM workflow_steps WHERE run_id = ? AND verifier = ? AND verifier_agent_id = '';",
                        (run_id, target_worker_name),
                    ).fetchall()
                    for st_row in unbound_steps:
                        cp_data = json.loads(st_row["checkpoint_json"] or "{}")
                        if cp_data.get("pending_verifier_path") and cp_data["pending_verifier_path"] != worker["pending_agent_path"]:
                            raise WorkflowConflictError("Lazy verifier pre-spawn path conflicts with step checkpoint")
                        cp_data["pending_verifier_path"] = worker["pending_agent_path"]
                        conn.execute(
                            "UPDATE workflow_steps SET checkpoint_json = ? WHERE id = ?;",
                            (self.db.dump_checkpoint(conn, cp_data), st_row["id"]),
                        )
                    if existing_step is not None:
                        existing_step = self.workflow.get_step(existing_step["id"])

                # Auto-save initial task_packet ONLY if run has none and packet inputs were supplied.
                current_packet = self.db.get_task_packet(run_id)
                raw_criteria = args.get("criteria") if args.get("criteria") is not None else args.get("acceptance_criteria")
                if current_packet is None and args.get("file_ownership") is not None and raw_criteria is not None:
                    pkt_title = str(args.get("title") or run["title"]).strip()
                    pkt_goal = str(args.get("goal") or args.get("instruction") or args.get("body_md") or pkt_title).strip()
                    current_packet = self.db.save_task_packet(
                        run_id,
                        title=pkt_title,
                        goal=pkt_goal,
                        file_ownership=args["file_ownership"],
                        acceptance_criteria=raw_criteria,
                        locked_decisions=args.get("locked_decisions"),
                        non_goals=args.get("non_goals"),
                        shared_readonly_paths=args.get("shared_readonly_paths"),
                        interface_contracts=args.get("interface_contracts"),
                    )
                if current_packet is not None and current_packet.get("status") == "draft_review" and dispatch_action in {"dispatch", "start_rework"}:
                    raise WorkflowConflictError(
                        "Task packet status is 'draft_review' (plan_gate active); freeze task_packet_save(..., status='frozen') before coding dispatch"
                    )

                # 3) Optional workflow_step_save
                should_save_step = existing_step is None or bool(args.get("save_step", False))
                if not should_save_step and existing_step is not None and dispatch_action in {"dispatch", "start_rework"}:
                    if (
                        any(
                            args.get(k) is not None
                            for k in ("step_key", "criteria", "acceptance_criteria", "dependencies", "complexity", "execution_kind")
                        )
                        or (
                            dispatch_action == "dispatch"
                            and resolved_ws_id is not None
                            and existing_step.get("workspace_id") != resolved_ws_id
                        )
                    ) and existing_step["state"] in {"planned", "rework"}:
                        should_save_step = True

                if final_verify:
                    step = self.workflow.ensure_final_integration(run_id, verifier_name)
                elif should_save_step:
                    if not owner_name or not verifier_name:
                        raise ValueError("Both owner and verifier are required when creating or saving a workflow step")
                    resolved_step_key = (
                        existing_step["step_key"]
                        if existing_step is not None
                        else str(args.get("step_key") or raw_step_id or args.get("title") or "").strip()
                    )
                    if not resolved_step_key:
                        raise ValueError("step_key (or step_id / title) is required when creating a workflow step")
                    step = self.workflow.step_save(
                        run_id=run_id,
                        step_key=resolved_step_key,
                        owner=owner_name,
                        verifier=verifier_name,
                        workspace_id=resolved_ws_id if dispatch_action != "request_verify" else (existing_step["workspace_id"] if existing_step else None),
                        dependencies=resolved_deps_top if resolved_deps_top is not None else (existing_step["dependencies"] if existing_step else None),
                        kind=str(args.get("step_kind") or (existing_step["kind"] if existing_step else ("milestone" if run["mode"] == "teamwork" and "step_kind" not in args else "task"))),
                        step_id=existing_step["id"] if existing_step is not None else None,
                        expected_revision=(
                            int(args["expected_step_revision"])
                            if args.get("expected_step_revision") is not None
                            else (existing_step["revision"] if existing_step is not None else None)
                        ),
                        handoff_required=(
                            bool(args["handoff_required"])
                            if args.get("handoff_required") is not None
                            else (bool(existing_step["handoff_required"]) if existing_step else None)
                        ),
                        criteria=raw_criteria if raw_criteria is not None else (existing_step["criteria"] if existing_step else None),
                        complexity=str(args.get("complexity") or (existing_step["checkpoint"].get("complexity", "normal") if existing_step else "normal")),
                        execution_kind=str(args.get("execution_kind") or (existing_step["checkpoint"].get("execution_kind", "native") if existing_step else "native")),
                    )
                else:
                    assert existing_step is not None
                    if not submit_local and args.get("expected_step_revision") is not None and existing_step["revision"] != int(args["expected_step_revision"]):
                        raise WorkflowConflictError("Workflow revision conflict")
                    step = existing_step

                if args.get("commands") is not None:
                    cp_meta = dict(step["checkpoint"])
                    cp_meta["suggested_commands"] = args["commands"]
                    conn.execute(
                        "UPDATE workflow_steps SET checkpoint_json = ? WHERE id = ?;",
                        (self.db.dump_checkpoint(conn, cp_meta), step["id"]),
                    )
                    step = self.workflow.get_step(step["id"])

                # 4) workflow_step_advance
                if args.get("observation") is not None:
                    raw_obs = args["observation"]
                    if not isinstance(raw_obs, dict):
                        raise ValueError("observation must be an object")
                    obs_payload = dict(raw_obs)
                    if "agent_id" not in obs_payload:
                        obs_payload["agent_id"] = (
                            step["owner_agent_id"]
                            if dispatch_action in {"dispatch", "start_rework"}
                            else step["verifier_agent_id"]
                        )
                    if "observed_at" not in obs_payload:
                        obs_payload["observed_at"] = time.time()
                    step = self.workflow.step_advance(
                        step["id"],
                        "observe",
                        step["revision"],
                        observation=obs_payload,
                    )
                elif dispatch_action == "start_rework" and step.get("owner_agent_id"):
                    owner_w_now = self.db.get_worker_by_name(run_id, step["owner"])
                    prev_obs = (step.get("checkpoint") or {}).get("native_observations", {}).get(step["owner_agent_id"])
                    last_fail_ts = float((step.get("checkpoint") or {}).get("last_failure_at") or 0.0)
                    if (
                        owner_w_now is not None
                        and owner_w_now.get("status") == "waiting"
                        and not (isinstance(prev_obs, dict) and prev_obs.get("state") == "ended")
                        and not (
                            isinstance(prev_obs, dict)
                            and prev_obs.get("state") in {"idle", "interrupted"}
                            and float(prev_obs.get("observed_at") or 0.0) >= last_fail_ts
                        )
                    ):
                        step = self.workflow.step_advance(
                            step["id"],
                            "observe",
                            step["revision"],
                            observation={
                                "agent_id": step["owner_agent_id"],
                                "state": "idle",
                                "observed_at": max(time.time(), last_fail_ts + 0.001),
                                "evidence": "author worker settled in waiting state after candidate submission",
                            },
                        )

                if dispatch_action in {"dispatch", "start_rework"}:
                    step = gate.step_advance(
                        step["id"],
                        dispatch_action,
                        step["revision"],
                        evidence=args.get("advance_evidence"),
                        agent_id=args.get("advance_agent_id") or (target_agent_id if dispatch_action == "dispatch" else None),
                    )
                    if roots and step["checkpoint"]["admission"]["base_manifest"] != prepared_ws.snapshot_manifest["files"]:
                        raise WorkflowConflictError("Source changed during workspace checkout")
                else:
                    # request_verify
                    if step["state"] == "ready_to_merge" and not step["workspace_id"]:
                        step = self.workflow.step_advance(
                            step["id"], "begin_integrated_review", step["revision"]
                        )
                    if step["state"] not in {"candidate_review", "integrated_review"}:
                        raise WorkflowConflictError(
                            f"Cannot prepare verification dispatch when step is in state {step['state']!r}"
                        )
                    self.workflow._packet(step)
                    allow_lazy = run["workflow_version"] == 5 and not bool(worker["agent_id"])
                    if allow_lazy and not worker.get("pending_agent_path"):
                        raise WorkflowConflictError(
                            f"Lazy verifier {target_worker_name!r} requires a pre-spawn task_name or bound agent_id"
                        )
                    self.workflow._bindings(step, dispatch=True, allow_lazy_verifier=allow_lazy)

                # 5) inbox_send
                default_kind = {
                    "dispatch": "task",
                    "start_rework": "rework",
                    "request_verify": "review",
                }[dispatch_action]
                msg_kind = str(args.get("kind") or default_kind).strip()
                msg_summary = str(
                    args.get("subject")
                    or args.get("summary")
                    or args.get("title")
                    or f"{step['step_key']}: {dispatch_action}"
                ).strip()
                raw_body = args.get("body_md") if args.get("body_md") is not None else args.get("instruction")
                if raw_body is None:
                    raw_body = msg_summary
                if not isinstance(raw_body, str) or not raw_body.strip():
                    raise ValueError("body_md or instruction must be a non-empty string")

                upstream_handoffs: list[dict[str, Any]] = []
                if dispatch_action in {"dispatch", "start_rework"}:
                    upstream_handoffs = self.workflow.upstream_handoffs_for_step(step)
                    raw_body = self._inject_upstream_handoffs_into_body(raw_body, upstream_handoffs)

                msg_key = explicit_key or f"{step['id']}:{dispatch_action}:{step['state']}:v{step['packet_version']}:c{step['contract_revision']}:a{step['attempt']}:r{step['revision']}"

                sent = self.inbox.send(
                    run_id=run_id,
                    sender=sender,
                    recipient=target_worker_name,
                    key=msg_key,
                    kind=msg_kind,
                    summary=msg_summary,
                    body_md=raw_body,
                    step_id=step["id"],
                )
                msg = sent["message"]

                # 6) native_action_update(claim) + native_action_update(begin)
                worker = self.db.get_worker_by_name(run_id, target_worker_name)
                assert worker is not None
                act_type = "spawn_agent" if not worker["agent_id"] else "followup_task"
                _snap, _skey, src_digest, _cdigest = self.native_actions._source(
                    conn, run_id, "inbox", msg["id"], target_worker_name, act_type
                )
                claimed = self.native_actions._update_transaction(
                    action="claim",
                    run_id=run_id,
                    source_type="inbox",
                    source_id=msg["id"],
                    recipient=target_worker_name,
                    action_type=act_type,
                    source_digest=src_digest,
                    _skip_expire=True,
                )
                assert claimed is not None
                begun = self.native_actions._update_transaction(
                    action="begin",
                    action_id=claimed["action_id"],
                    claim_token=claimed["claim_token"],
                    expected_revision=claimed["revision"],
                    _skip_expire=True,
                )
                assert begun is not None
                # Recovery must identify this attempt's workspace even if the step is later re-dispatched.
                conn.execute(
                    "UPDATE native_actions SET snapshot_json=? WHERE action_id=?",
                    (json.dumps(begun["snapshot"] | {"dispatch_workspace_id": resolved_ws_id}, ensure_ascii=False), begun["action_id"]),
                )

                # 7) Optional session_id binding (same-root active-run guard as session_bind)
                if args.get("session_id") is not None:
                    bind_session_id = str(args["session_id"]).strip()
                    self._guard_session_bind_in_tx(conn, bind_session_id, run_id)
                    self.db.upsert_session_binding(bind_session_id, run_id)

                step = self.workflow.get_step(step["id"])
                worker = self.db.get_worker_by_name(run_id, target_worker_name)
                assert worker is not None
                if resolved_ws_id is not None:
                    ws = self.db.get_workspace(resolved_ws_id)
                if dispatch_action == "request_verify":
                    scope = "candidate" if step["state"] == "candidate_review" else "integrated"
                    root, _ = self.workflow.verification_target(step, scope)
                    hint_path = str(root)
                else:
                    hint_path = ws["path"] if ws else None
        except BaseException:
            if prepared_ws is not None:
                self.workspace_mgr.cleanup_prepared_workspace(prepared_ws)
            elif precreated_ws is not None:
                try:
                    with self.db.transaction() as cleanup_conn:
                        cleanup_conn.execute(
                            "UPDATE workers SET workspace_id = NULL WHERE run_id = ? AND workspace_id = ?;",
                            (run_id, precreated_ws["id"]),
                        )
                        cleanup_conn.execute("DELETE FROM workspaces WHERE id = ?;", (precreated_ws["id"],))
                except Exception:
                    pass
                self.workspace_mgr.remove_workspace_checkout(precreated_ws)
                if (
                    not precreated_parent_existed
                    and precreated_ws_parent is not None
                    and precreated_ws_parent.is_dir()
                ):
                    try:
                        if not any(precreated_ws_parent.iterdir()):
                            precreated_ws_parent.rmdir()
                    except OSError:
                        pass
            raise

        target_agent_path = worker["agent_id"] or worker.get("pending_agent_path") or ""
        inferred_task_name = (
            target_agent_path.removeprefix("/root/")
            if target_agent_path.startswith("/root/")
            else args.get("task_name")
        )
        if begun["action_type"] == "spawn_agent":
            hint: dict[str, Any] = {
                "host_tool": "spawn_agent",
                "task_name": inferred_task_name,
                "target_agent_path": target_agent_path,
                "omit_arguments": ["model", "reasoning_effort"],
                "step_id": step["id"],
                "message_id": msg["id"],
                "workspace_path": hint_path,
                "next_mcp_tool": "native_action_record_call",
            }
        else:
            hint = {
                "host_tool": "followup_task",
                "target": target_agent_path,
                "target_agent_path": target_agent_path,
                "step_id": step["id"],
                "message_id": msg["id"],
                "workspace_path": hint_path,
                "next_mcp_tool": "native_action_record_call",
            }

        compact_step = _strip_step_manifests(step)
        compact_ws = (
            _compact_workspace_payload(ws, extra_stats=created_ws_stats)
            if ws is not None else None
        )
        refreshed = self._sync_run_agent_models(run_id)
        worker = refreshed.get(worker["name"], worker)
        if compact_ws is not None:
            self._emit("workspace_updated", {"run_id": run_id, "workspace": compact_ws}, run_id=run_id)
        self._emit("worker_updated", {"run_id": run_id, "worker": worker}, run_id=run_id)
        self._emit("workflow_updated", {"run_id": run_id, "step": compact_step}, run_id=run_id)
        self._emit("inbox_updated", {"run_id": run_id, "message": msg}, run_id=run_id)
        self._emit(
            "native_action_updated",
            {"run_id": run_id, "action_id": begun["action_id"], "status": begun["status"]},
            run_id=run_id,
        )
        if args.get("session_id") is not None:
            self._emit(
                "session_updated", {"run_id": run_id, "session_id": str(args["session_id"]).strip()}, run_id=run_id,
            )

        return {
            "step": compact_step,
            "workspace": compact_ws,
            "worker": worker,
            "message_id": msg["id"],
            "message_key": msg["key"],
            "board_seq": msg["board_seq"],
            "action_id": begun["action_id"],
            "action_type": begun["action_type"],
            "target_agent_path": target_agent_path,
            "claim_token": begun["claim_token"],
            "expected_revision": begun["revision"],
            "lease_expires_at": begun["lease_expires_at"],
            "upstream_handoffs": upstream_handoffs,
            "native_call_hint": hint,
        }

    def _handle_native_action_record_call(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id").strip()
        if self.db.get_run(run_id) is None:
            raise NotFoundError(f"Run not found: {run_id}")
        outcome = self._require_str(args, "outcome").strip()
        raw_response = args.get("raw_response")
        if isinstance(raw_response, str):
            if not raw_response.strip():
                raise ValueError("raw_response string must be non-empty")
        elif isinstance(raw_response, list):
            if not raw_response:
                raise ValueError("raw_response list must be non-empty")
        elif not isinstance(raw_response, dict):
            raise ValueError("raw_response must be a JSON object (dict), non-empty list, or non-empty string")

        reconcile = bool(args.get("reconcile", False))
        cancel = bool(args.get("cancel", False))
        action_id = args.get("action_id")
        group_id = args.get("group_id")
        observed_effort = (
            normalize_effort_observation(args["observed_effort"]) if args.get("observed_effort") is not None else None
        )
        if observed_effort is not None and group_id:
            raise ValueError("observed_effort applies to a single native action, not a group record")
        members = args.get("members")

        is_single = isinstance(action_id, str) and bool(action_id.strip())
        is_group = isinstance(group_id, str) and bool(group_id.strip())
        if is_single == is_group:
            raise ValueError("Specify exactly one of action_id or group_id (+ members)")

        if is_single:
            clean_id = action_id.strip()
            expected_rev = args.get("expected_revision")
            if type(expected_rev) is not int or expected_rev < 1:
                raise ValueError("expected_revision must be an integer >= 1")
            row = self.native_actions.get(clean_id)
            if row["run_id"] != run_id:
                raise ValueError("action_id does not belong to run_id")
            rev_tag = expected_rev
            target_tag = clean_id
        else:
            if not isinstance(members, list) or not members:
                raise ValueError("members must be a non-empty list for group recording")
            clean_group_id = group_id.strip()
            first_member_id = members[0].get("action_id") if isinstance(members[0], dict) else None
            if not isinstance(first_member_id, str) or not first_member_id.strip():
                raise ValueError("Group members require action_id")
            first_row = self.native_actions.get(first_member_id.strip())
            if first_row["run_id"] != run_id:
                raise ValueError("group member does not belong to run_id")
            rev_tag = members[0].get("expected_revision", 1)
            target_tag = clean_group_id

        safe_run = re.sub(r"[^A-Za-z0-9._-]+", "_", run_id).strip("._-") or "run"
        safe_target = re.sub(r"[^A-Za-z0-9._-]+", "_", str(target_tag)).strip("._-") or "action"
        receipt_payload = {
            "schema_version": 1,
            "run_id": run_id,
            "target_id": target_tag,
            "expected_revision": rev_tag,
            "outcome": outcome,
            "raw_response": raw_response,
            "agent_id": args.get("agent_id"),
            "error_text": args.get("error_text"),
            "recorded_at": time.time(),
        }
        payload_bytes = (
            json.dumps(receipt_payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")

        receipt_dir = self.db.settings.data_dir / "receipts" / safe_run
        receipt_path = None
        try:
            receipt_dir.mkdir(parents=True, exist_ok=True)
            # Only the ledger publishes this exclusive file, after its revision check succeeds.
            with tempfile.NamedTemporaryFile(dir=receipt_dir, prefix=f"{safe_target}-", suffix=".json", delete=False) as fh:
                receipt_path = Path(fh.name)
                fh.write(payload_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            evidence_digest = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
        except OSError as exc:
            if receipt_path is not None:
                receipt_path.unlink(missing_ok=True)
            raise RuntimeError(f"Failed to write native action receipt to disk: {exc}") from exc

        evidence_ref = str(receipt_path.resolve())

        if isinstance(raw_response, (dict, list)):
            result_str = json.dumps(raw_response, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        else:
            result_str = raw_response
        if args.get("error_text") and isinstance(args["error_text"], str) and args["error_text"].strip():
            if isinstance(raw_response, str):
                result_str = f"{raw_response} | error: {args['error_text'].strip()}"

        op = "reconcile" if reconcile else "record"
        if is_single:
            target = dict(action=op, action_id=clean_id, claim_token=args.get("claim_token"),
                          expected_revision=expected_rev, agent_id=args.get("agent_id"))
        else:
            clean_members, norm_group_res = self._normalize_group_members_and_result(
                op + "_group", members, raw_response
            )
            if norm_group_res is not None:
                result_str = norm_group_res
            target = dict(action=op + "_group", group_id=clean_group_id, members=clean_members)
        try:
            updated = self.native_actions.update(**target, outcome=outcome, evidence_ref=evidence_ref,
                                                 evidence_digest=evidence_digest, result=result_str, cancel=cancel)
        except (ValueError, NotFoundError):
            # A rejected CAS/validation did not publish this attempt's evidence.
            receipt_path.unlink()
            raise

        if is_single:
            if observed_effort is not None and updated.get("status") == "confirmed":
                self.db.set_worker_effort(run_id, updated["recipient"], observation=observed_effort)
            refreshed = self._sync_run_agent_models(run_id)
            if updated.get("action_type") == "spawn_agent":
                w = refreshed.get(updated["recipient"]) or self.db.get_worker_by_name(run_id, updated["recipient"])
                if w is not None:
                    self._emit("worker_updated", {"run_id": run_id, "worker": w}, run_id=run_id)
                self._emit("workflow_updated", {"run_id": run_id}, run_id=run_id)
            self._emit(
                "native_action_updated",
                {"run_id": run_id, "action_id": updated["action_id"], "status": updated["status"]},
                run_id=run_id,
            )
            return updated

        refreshed = self._sync_run_agent_models(run_id)
        if any(m.get("action_type") == "spawn_agent" for m in updated["members"]):
            for member in updated["members"]:
                if member.get("action_type") == "spawn_agent":
                    w = refreshed.get(member["recipient"]) or self.db.get_worker_by_name(run_id, member["recipient"])
                    if w is not None:
                        self._emit("worker_updated", {"run_id": run_id, "worker": w}, run_id=run_id)
            self._emit("workflow_updated", {"run_id": run_id}, run_id=run_id)
        self._emit(
            "native_action_updated",
            {
                "run_id": run_id,
                "group_id": updated["group_id"],
                "members": [
                    {"action_id": m["action_id"], "status": m["status"]}
                    for m in updated["members"]
                ],
            },
            run_id=run_id,
        )
        return {
            **updated,
            "evidence_ref": evidence_ref,
            "evidence_digest": evidence_digest,
        }

    def _handle_workflow_author_turn(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_str(args, "run_id").strip()
        step_id = self._require_str(args, "step_id").strip()
        message_id = self._require_str(args, "message_id").strip()
        phase = self._require_str(args, "phase").strip()
        if phase not in {"accept", "submit"}:
            raise ValueError(f"Invalid phase {phase!r}; expected 'accept' or 'submit'")
        post_note = args.get("post_board_note", False)
        if type(post_note) is not bool:
            raise ValueError("post_board_note must be a boolean")

        if phase == "submit":
            # In git_clone workspaces, authors may edit files without committing before submit;
            # auto-commit dirty tracked/untracked workspace files (excluding copied root env files)
            # inside the isolated workspace branch so candidate artifact capture & merge see a clean HEAD.
            pre_submit_step = self.workflow.get_step(step_id)
            if pre_submit_step["run_id"] == run_id and pre_submit_step.get("workspace_id"):
                ws_submit = self.db.get_workspace(pre_submit_step["workspace_id"])
                if ws_submit is not None and ws_submit["mode"] == "git_clone":
                    ws_dir = Path(ws_submit["path"])
                    if ws_dir.is_dir() and (ws_dir / ".git").exists():
                        st_proc = _run_git(ws_dir, "status", "--porcelain")
                        if st_proc.returncode == 0 and st_proc.stdout.strip():
                            tracked_env: set[str] = set()
                            ls_env = _run_git(ws_dir, "ls-files", "--", *sorted(ENV_FILENAMES))
                            if ls_env.returncode == 0:
                                tracked_env = {ln.strip() for ln in ls_env.stdout.splitlines() if ln.strip()}
                            _run_git(ws_dir, "add", "-A", check=True)
                            for env_name in sorted(set(ENV_FILENAMES) - tracked_env):
                                if (ws_dir / env_name).exists():
                                    _run_git(ws_dir, "reset", "-q", "HEAD", "--", env_name)
                            staged_proc = _run_git(ws_dir, "diff", "--cached", "--quiet")
                            if staged_proc.returncode != 0:
                                commit_msg = str(args.get("summary") or f"Submit {pre_submit_step['step_key']}").strip()
                                _run_git(
                                    ws_dir,
                                    *self.workspace_mgr._git_identity_args(ws_dir),
                                    "commit",
                                    "-m",
                                    commit_msg,
                                    check=True,
                                )

        board_pointer: dict[str, Any] | None = None
        with self.db.transaction() as conn:
            step = self.workflow.get_step(step_id)
            if step["run_id"] != run_id:
                raise WorkflowConflictError("Workflow step does not belong to run_id")
            if args.get("expected_revision") is not None and step["revision"] != int(args["expected_revision"]):
                raise WorkflowConflictError("Workflow revision conflict")

            actor = (
                args.get("recipient")
                or args.get("author")
                or step["owner"]
            )
            if not isinstance(actor, str) or not actor.strip():
                raise ValueError("Author/recipient must be non-empty")
            actor = actor.strip()
            if actor != step["owner"]:
                raise WorkflowConflictError("Only the step owner may execute workflow_author_turn")

            msg_before = self.inbox.get(message_id)
            if msg_before["run_id"] != run_id:
                raise WorkflowConflictError("Inbox message does not belong to run_id")
            if msg_before["step_id"] is not None and msg_before["step_id"] != step_id:
                raise WorkflowConflictError("Inbox message is bound to a different workflow step")

            raw_summary = str(args.get("summary") or "").strip()
            raw_evidence = str(args.get("evidence") or raw_summary or f"{phase} on {step['step_key']}").strip()

            if phase == "accept":
                ack_msg = self.inbox.ack(message_id, actor, "accepted", raw_evidence)
                step_now = self.workflow.get_step(step_id)
                if step_now["state"] == "dispatched":
                    step = self.workflow.step_advance(step_id, "accept", step_now["revision"])
                elif step_now["state"] == "implementing" and ack_msg["kind"] == "rework" and step_now["attempt"] >= 1:
                    self.workflow._packet(step_now)
                    self.workflow._bindings(step_now, dispatch=True, allow_lazy_verifier=True)
                    step = step_now
                else:
                    raise WorkflowConflictError(
                        f"Action accept is not permitted from workflow step state {step_now['state']!r}"
                    )
                # Auto-set author worker status to "working" and refresh heartbeat.
                worker_row = self.db.get_worker_by_name(run_id, actor)
                if worker_row is not None:
                    self.db.update_worker_heartbeat(
                        run_id=run_id, worker_name=actor,
                        status="working", heartbeat_at=time.time(),
                    )
            else:
                artifact_ids = args.get("artifact_ids")
                if artifact_ids is not None:
                    if not isinstance(artifact_ids, list) or any(not isinstance(aid, str) or not aid.strip() for aid in artifact_ids):
                        raise ValueError("artifact_ids must be a list of non-empty strings")
                    for aid in artifact_ids:
                        art = self.workflow._artifact(aid.strip())
                        if art["step_id"] != step_id:
                            raise WorkflowConflictError(f"Artifact {aid!r} does not belong to step {step_id}")

                if msg_before["status"] == "pending" and msg_before["kind"] == "rework" and step["state"] == "implementing" and step["attempt"] >= 1:
                    self.inbox.ack(message_id, actor, "accepted", raw_evidence)

                step = self.workflow.step_advance(step_id, "submit", step["revision"])
                if raw_summary or artifact_ids:
                    cp = dict(step["checkpoint"])
                    cp["last_submission"] = {
                        "summary": raw_summary,
                        "artifact_ids": list(artifact_ids or []),
                        "submitted_at": time.time(),
                    }
                    conn.execute(
                        "UPDATE workflow_steps SET checkpoint_json = ? WHERE id = ?;",
                        (self.db.dump_checkpoint(conn, cp), step_id),
                    )
                    step = self.workflow.get_step(step_id)

                ack_msg = self.inbox.ack(message_id, actor, "completed", raw_evidence)
                # Auto-set author worker status to "waiting".
                worker_row = self.db.get_worker_by_name(run_id, actor)
                if worker_row is not None:
                    self.db.update_worker_status(
                        status="waiting", run_id=run_id, worker_name=actor,
                    )
                # Post board note if requested or body_md is given.
                raw_body_md = args.get("body_md")
                should_post = post_note or (raw_body_md is not None and isinstance(raw_body_md, str) and raw_body_md.strip())
                if should_post:
                    note_summary = f"#verify {step['step_key']}: {raw_summary or 'candidate submitted'}"[:160]
                    note_body = (
                        str(raw_body_md).strip() if raw_body_md and str(raw_body_md).strip()
                        else (
                            f"@coordinator @{step['verifier']} `#verify` `{step['step_key']}` "
                            f"(step `{step_id}`, attempt `{step['attempt']}`): {raw_summary or raw_evidence}"
                        )
                    )
                    board_pointer = self.board.board_post(
                        run_id,
                        sender=actor,
                        sender_role=worker_row["role"] if worker_row else "coder",
                        mentions=["coordinator", step["verifier"]],
                        msg_type="handoff",
                        summary=note_summary,
                        body_md=note_body,
                    )

        compact_step = _strip_step_manifests(step)
        refreshed = self._sync_run_agent_models(run_id)
        updated_worker = refreshed.get(actor) or self.db.get_worker_by_name(run_id, actor)
        if updated_worker is not None:
            self._emit("worker_updated", {"run_id": run_id, "worker": updated_worker}, run_id=run_id)
        self._emit("workflow_updated", {"run_id": run_id, "step": compact_step}, run_id=run_id)
        self._emit("inbox_updated", {"run_id": run_id, "message": ack_msg}, run_id=run_id)
        if board_pointer is not None:
            board_pointer.update(self._mention_wake_route(run_id, actor, board_pointer["mentions"]) or {})
            full_msg = self.board.get_message(int(board_pointer["seq"]))
            if full_msg is not None:
                self._emit("board_message", {"run_id": run_id, "message": full_msg}, run_id=run_id)
        author_out: dict[str, Any] = {
            "step": compact_step,
            "message": ack_msg,
            "board_pointer": board_pointer,
        }
        if phase == "accept":
            author_out["upstream_handoffs"] = self.workflow.upstream_handoffs_for_step(step)
        return author_out

    def _handle_workflow_verifier_turn(self, args: dict[str, Any]) -> dict[str, Any]:
        """Atomic verifier macro: prepare or record phase (zero gate weakening)."""
        run_id = self._require_str(args, "run_id").strip()
        step_id = self._require_str(args, "step_id").strip()
        phase = self._require_str(args, "phase").strip()
        if phase not in {"prepare", "record"}:
            raise ValueError(f"Invalid phase {phase!r}; expected 'prepare' or 'record'")

        if phase == "prepare":
            scope = str(args.get("scope") or "candidate").strip()
            verifier_arg = args.get("verifier")
            paths_arg = args.get("paths")
            verification_commands = args.get("verification_commands")
            env_profile = str(args.get("env_profile") or "none")
            max_parallel = args.get("max_parallel")
            if env_profile not in ENV_PROFILES:
                raise ValueError(f"Invalid env_profile {env_profile!r}; expected one of {sorted(ENV_PROFILES)}")
            if max_parallel is not None and (type(max_parallel) is not int or max_parallel < 1):
                raise ValueError("max_parallel must be a positive integer")
            resolved_commands: list[dict[str, Any]] | None = None
            is_repro_only = False
            if verification_commands is not None:
                if not isinstance(verification_commands, list) or not verification_commands:
                    raise ValueError(
                        "Invalid verification_commands in prepare stage: expected a non-empty list of command objects"
                    )
                profile_keys = ENV_PROFILES[env_profile]
                resolved_commands = []
                for idx_cmd, cmd in enumerate(verification_commands):
                    if not isinstance(cmd, dict):
                        raise ValueError(
                            f"Invalid verification_commands[{idx_cmd}] in prepare stage: expected a command object"
                        )
                    raw_cwd = cmd.get("cwd")
                    if not isinstance(raw_cwd, str) or not raw_cwd.strip() or not Path(raw_cwd).is_absolute():
                        raise ValueError(
                            f"Invalid verification_commands[{idx_cmd}].cwd in prepare stage: "
                            f"got {raw_cwd!r}, expected an absolute directory path"
                        )
                    cmd_copy = dict(cmd)
                    if profile_keys:
                        raw_keys = cmd_copy.get("env_keys")
                        if raw_keys is None:
                            raw_keys = []
                        if isinstance(raw_keys, list):
                            cmd_copy["env_keys"] = list(dict.fromkeys([*raw_keys, *profile_keys]))
                    resolved_commands.append(cmd_copy)
                is_repro_only = bool(resolved_commands) and all(
                    c.get("expectation") == "fail_before_fix" for c in resolved_commands
                )

            # Phase 1: read-only precheck + off-lock content capture/hash + manifest write.
            step_snap = self.workflow.get_step(step_id)
            if step_snap["run_id"] != run_id:
                raise WorkflowConflictError("Step does not belong to run_id")
            run_snap = self.db.get_run(run_id)
            if run_snap is None or run_snap["status"] != "active":
                raise WorkflowConflictError("Run is not active")
            verifier = (
                str(verifier_arg).strip()
                if isinstance(verifier_arg, str) and verifier_arg.strip()
                else step_snap["verifier"]
            )
            if verifier != step_snap["verifier"]:
                raise WorkflowConflictError("Only the bound independent verifier may execute workflow_verifier_turn")
            allowed_prepare_states = (
                {"dispatched", "implementing", "candidate_review", "rework"}
                if (is_repro_only and scope == "candidate")
                else {f"{scope}_review"}
            )
            if scope not in {"candidate", "integrated"} or step_snap["state"] not in allowed_prepare_states:
                raise WorkflowConflictError(f"Cannot prepare {scope} verification from {step_snap['state']}")
            self.workflow._packet(step_snap)
            self.workflow._bindings(step_snap, allow_lazy_verifier=is_repro_only)
            paths_arg = self.workflow.default_capture_paths(step_snap, scope, paths_arg)

            explicit_mid = args.get("message_id")
            if explicit_mid:
                clean_pre_mid = str(explicit_mid).strip()
                pre_msg = self.inbox.get(clean_pre_mid)
                if pre_msg["run_id"] != run_id or (pre_msg["step_id"] is not None and pre_msg["step_id"] != step_id):
                    raise WorkflowConflictError("Inbox message does not match run_id/step_id")

            root, ws = self.workflow.verification_target(step_snap, scope)
            mode, baseline = "snapshot", {}
            if ws is not None:
                mode, baseline = ws["mode"], ws["snapshot_manifest"].get("files", {})
                if paths_arg is not None:
                    raise ValueError("Workspace candidates capture the complete workspace, not a partial scope")

            identity = _wf_id("artifact")
            manifest_path: Path | None = None
            if run_snap["workflow_version"] in {3, 4, 5}:
                if resolved_commands is None:
                    raise ValueError("workflow3 requires verification_commands")
                from orchestrator.verify_runner import validate_evidence_path, validate_manifest
                if paths_arg is not None and (
                    not isinstance(paths_arg, list)
                    or not paths_arg
                    or any(not isinstance(path, str) or not path.strip() for path in paths_arg)
                ):
                    raise ValueError("Artifact scope paths must be a nonempty list of relative paths")
                manifest_path = self.db.db_path.parent / "verification-manifests" / (identity + ".json")
                validate_evidence_path(manifest_path.resolve(), {"root": str(root), "paths": paths_arg})
            elif resolved_commands is not None or env_profile != "none" or max_parallel is not None:
                raise ValueError("verification_commands requires workflow3")

            descriptor = capture_content(root, paths=paths_arg, mode=mode, baseline=baseline)
            required = self.workflow._required_capture_scope(step_snap, scope)
            if not self.workflow._covers(required, descriptor["paths"]):
                raise WorkflowConflictError("Artifact scope does not cover the frozen author/candidate scope")

            created_manifest: Path | None = None
            ack_msg_out: dict[str, Any] | None = None
            resolved_message_id: str | None = None
            try:
                if run_snap["workflow_version"] in {3, 4, 5}:
                    assert manifest_path is not None and resolved_commands is not None
                    manifest: dict[str, Any] = {
                        "schema_version": 1,
                        "evidence_level": "local_collector_v1",
                        "run_id": run_snap["id"],
                        "step_id": step_id,
                        "artifact_id": identity,
                        "scope": scope,
                        "packet_version": step_snap["packet_version"],
                        "attempt": step_snap["attempt"],
                        "contract_revision": step_snap["contract_revision"],
                        "verifier": step_snap["verifier"],
                        "verifier_agent_id": step_snap["verifier_agent_id"],
                        "artifact": dict(descriptor),
                        "commands": resolved_commands,
                    }
                    if max_parallel is not None:
                        manifest["max_parallel"] = max_parallel
                    validate_manifest(manifest)
                    covered_criteria = {criterion for cmd in resolved_commands for criterion in cmd["criteria"]}
                    if is_repro_only:
                        if not covered_criteria <= set(step_snap["criteria"]):
                            raise ValueError("verification_commands criteria must belong to the step criteria")
                        descriptor["repro_baseline_only"] = True
                    elif covered_criteria != set(step_snap["criteria"]):
                        raise ValueError("verification_commands must cover exactly the step criteria")
                    manifest_path.parent.mkdir(parents=True, exist_ok=True)
                    with manifest_path.open("x", encoding="utf-8") as stream:
                        stream.write(_wf_json(manifest))
                    created_manifest = manifest_path
                    descriptor["verification_manifest"] = manifest
                    descriptor["verification_manifest_path"] = str(manifest_path.resolve())
                    descriptor["verification_manifest_digest"] = artifact_digest(manifest)
                if scope == "integrated" and step_snap["checkpoint"].get("integrated_generation"):
                    descriptor["integrated_generation"] = step_snap["checkpoint"]["integrated_generation"]
                descriptor["required_paths"] = required
                descriptor["workspace_id"] = step_snap["workspace_id"] if scope == "candidate" else None
                if scope == "integrated" and step_snap["workspace_id"]:
                    merge = step_snap["checkpoint"].get("merge", {})
                    if not merge.get("proof"):
                        raise WorkflowConflictError("Integrated capture requires actual merge proof")
                    descriptor["merge_proof_digest"] = artifact_digest(merge["proof"])

                # Phase 2: short CAS transaction committing inbox ack, worker heartbeat, and artifact row.
                with self.db.transaction() as conn:
                    step = self.workflow.get_step(step_id)
                    if step["run_id"] != run_id:
                        raise WorkflowConflictError("Step does not belong to run_id")
                    run = self.db.get_run(run_id)
                    if run is None or run["status"] != "active":
                        raise WorkflowConflictError("Run is not active")
                    if (
                        step["state"] != step_snap["state"]
                        or step["revision"] != step_snap["revision"]
                        or step["packet_version"] != step_snap["packet_version"]
                        or step["attempt"] != step_snap["attempt"]
                        or step["contract_revision"] != step_snap["contract_revision"]
                        or step["workspace_id"] != step_snap["workspace_id"]
                        or step["checkpoint"].get("integrated_generation") != step_snap["checkpoint"].get("integrated_generation")
                    ):
                        raise WorkflowConflictError("Workflow step changed during artifact capture; retry prepare")
                    self.workflow._packet(step)
                    self.workflow._bindings(step, allow_lazy_verifier=is_repro_only)

                    if step["state"] == f"{scope}_review":
                        message_id = explicit_mid
                        if not message_id:
                            rows = conn.execute(
                                "SELECT id FROM inbox_messages WHERE run_id=? AND step_id=? AND recipient=? AND kind='review' AND status IN ('pending','accepted') ORDER BY board_seq DESC LIMIT 1",
                                (run_id, step_id, verifier),
                            ).fetchall()
                            if rows:
                                message_id = rows[0]["id"]
                        if message_id:
                            clean_mid = str(message_id).strip()
                            msg = self.inbox.get(clean_mid)
                            if msg["run_id"] != run_id or (msg["step_id"] is not None and msg["step_id"] != step_id):
                                raise WorkflowConflictError("Inbox message does not match run_id/step_id")
                            if msg["status"] == "pending":
                                ack_msg_out = self.inbox.ack(clean_mid, verifier, "accepted", f"verifier_turn prepare {step['step_key']}")
                            else:
                                ack_msg_out = msg
                            resolved_message_id = clean_mid

                        worker = self.db.get_worker_by_name(run_id, verifier)
                        if worker is not None:
                            self.db.update_worker_heartbeat(
                                run_id=run_id, worker_name=verifier,
                                status="working", heartbeat_at=time.time(),
                            )

                    self.workflow._insert_artifact(conn, identity, step, scope, descriptor)
                    raw_artifact = self.workflow._artifact(identity)
            except BaseException:
                if created_manifest is not None:
                    try:
                        created_manifest.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise

            artifact = _strip_artifact_manifests(raw_artifact)
            cli_exes = _discover_cli_executables()
            verify_exe = cli_exes.get("verify")
            manifest_path = artifact.get("manifest_path")
            verify_argv_template: list[str] | None = None
            verify_hint: str | None = None
            if manifest_path:
                suggested_out = str((self.db.settings.data_dir / "verification-receipts" / artifact["id"]).resolve())
                exe_or_name = verify_exe or "tri-orchestrator-verify"
                hb_url = (
                    f"{self.db.settings.base_url}/api/runs/"
                    f"{urllib.parse.quote(run_id, safe='')}/workers/"
                    f"{urllib.parse.quote(verifier, safe='')}/heartbeat"
                )
                verify_argv_template = [
                    exe_or_name, "--manifest", manifest_path, "--output-dir", suggested_out,
                    "--heartbeat-url", hb_url,
                ]
                verify_hint = (
                    f'"{exe_or_name}" --manifest "{manifest_path}" --output-dir "{suggested_out}" --heartbeat-url "{hb_url}"'
                )
            artifact["verify_executable"] = verify_exe
            artifact["verify_argv_template"] = verify_argv_template
            artifact["verify_command_hint"] = verify_hint
            artifact["cli_executables"] = cli_exes

            challenge_prep: dict[str, Any] | None = None
            if not is_repro_only and scope == "candidate":
                from orchestrator.challenge_runner import prepare_challenge_turn, should_prepare_challenge
                step_complexity = step_snap["checkpoint"].get("complexity", "normal")
                if should_prepare_challenge(run_snap["mode"], step_complexity):
                    challenge_prep = prepare_challenge_turn(
                        state_dir=self.db.settings.data_dir,
                        target_dir=root,
                        artifact_id=artifact["id"],
                        criteria=step_snap["criteria"],
                        run_id=run_id,
                        step_id=step_id,
                        packet_version=step_snap["packet_version"],
                        attempt=step_snap["attempt"],
                        contract_revision=step_snap["contract_revision"],
                        mode=run_snap["mode"],
                        complexity=step_complexity,
                        scoped_paths=raw_artifact["descriptor"].get("paths"),
                        artifact_descriptor=raw_artifact["descriptor"],
                        challenge_executable=cli_exes.get("challenge"),
                    )
            if challenge_prep is not None:
                artifact["challenge_manifest_path"] = challenge_prep["challenge_manifest_path"]
                artifact["challenge_report_file"] = challenge_prep["challenge_report_path"]
                artifact["challenge_argv_template"] = challenge_prep["challenge_argv_template"]
                artifact["challenge_command_hint"] = challenge_prep["challenge_command_hint"]

            refreshed = self._sync_run_agent_models(run_id)
            updated_worker = refreshed.get(verifier) or self.db.get_worker_by_name(run_id, verifier)
            if updated_worker is not None:
                self._emit("worker_updated", {"run_id": run_id, "worker": updated_worker}, run_id=run_id)
            if ack_msg_out is not None:
                self._emit("inbox_updated", {"run_id": run_id, "message": ack_msg_out}, run_id=run_id)
            self._emit("workflow_updated", {"run_id": run_id, "artifact": artifact}, run_id=run_id)

            prep_out: dict[str, Any] = {
                "artifact": artifact,
                "verify_executable": verify_exe,
                "verify_argv_template": verify_argv_template,
                "verify_command_hint": verify_hint,
                "cli_executables": cli_exes,
                "message_id": resolved_message_id,
            }
            if challenge_prep is not None:
                prep_out.update({
                    "challenge_executable": challenge_prep["challenge_executable"],
                    "challenge_manifest_path": challenge_prep["challenge_manifest_path"],
                    "challenge_report_file": challenge_prep["challenge_report_path"],
                    "challenge_report_path": challenge_prep["challenge_report_path"],
                    "challenge_argv_template": challenge_prep["challenge_argv_template"],
                    "challenge_command_hint": challenge_prep["challenge_command_hint"],
                })
            return prep_out

        # phase == "record"
        repro_receipt_arg = _clean_opt_str(args.get("repro_baseline_receipt"))
        raw_verdict = _clean_opt_str(args.get("verdict"))
        raw_artifact_id = _clean_opt_str(args.get("artifact_id"))
        receipt_files = args.get("receipt_files")

        # Standalone Red-to-Green repro baseline recording (when verdict is omitted).
        if raw_verdict is None:
            if repro_receipt_arg is not None:
                baseline = self.workflow.record_repro_baseline(
                    step_id, repro_receipt_arg, artifact_id=raw_artifact_id
                )
                step_out = _strip_step_manifests(self.workflow.get_step(step_id))
                self._emit("workflow_updated", {"run_id": run_id, "step": step_out}, run_id=run_id)
                return {"repro_baseline": baseline, "step": step_out}
            if raw_artifact_id and isinstance(receipt_files, list) and receipt_files:
                cand_art = self.workflow._artifact(raw_artifact_id)
                if cand_art["descriptor"].get("repro_baseline_only"):
                    baseline = self.workflow.record_repro_baseline(
                        step_id, str(receipt_files[0]), artifact_id=raw_artifact_id
                    )
                    step_out = _strip_step_manifests(self.workflow.get_step(step_id))
                    self._emit("workflow_updated", {"run_id": run_id, "step": step_out}, run_id=run_id)
                    return {"repro_baseline": baseline, "step": step_out}

        artifact_id = self._require_str(args, "artifact_id").strip()
        verdict = self._require_str(args, "verdict").strip()
        evidence_files = list(args.get("evidence_files") or [])
        key = args.get("key")

        board_pointer: dict[str, Any] | None = None
        ack_msg_final: dict[str, Any] | None = None
        resolved_message_id = None
        step_snap = self.workflow.get_step(step_id)
        if step_snap["run_id"] != run_id:
            raise WorkflowConflictError("Step does not belong to run_id")
        # Strict P1-1 pre-write check on criteria_results before touching inbox/challenge/DB state.
        if args.get("criteria_results") is not None:
            self.workflow.validate_criteria_results_payload(args["criteria_results"], step_snap["criteria"])

        artifact_snap = self.workflow._artifact(artifact_id)
        if artifact_snap["step_id"] != step_id:
            raise WorkflowConflictError("Verification artifact belongs to another delivery")

        recorded_repro: dict[str, Any] | None = None
        if repro_receipt_arg is not None:
            recorded_repro = self.workflow.record_repro_baseline(step_id, repro_receipt_arg)
            step_snap = self.workflow.get_step(step_id)
        elif isinstance(receipt_files, list) and receipt_files:
            from orchestrator.verify_runner import has_fail_before_fix_commands
            vm_snap = artifact_snap["descriptor"].get("verification_manifest")
            if artifact_snap["descriptor"].get("repro_baseline_only") or (
                isinstance(vm_snap, dict) and has_fail_before_fix_commands(vm_snap)
            ):
                recorded_repro = self.workflow.record_repro_baseline(
                    step_id, str(receipt_files[0]), artifact_id=artifact_id
                )
                step_snap = self.workflow.get_step(step_id)

        challenge_report_arg = _clean_opt_str(args.get("challenge_report_file"))
        validated_challenge: dict[str, Any] | None = None
        if challenge_report_arg is not None:
            validated_challenge = self.workflow.ingest_challenge_report(
                step_id,
                artifact_id,
                challenge_report_arg,
                challenge_evidence=args.get("challenge_evidence"),
            )
            for ev_p in validated_challenge["evidence_files"]:
                if ev_p not in evidence_files:
                    evidence_files.append(ev_p)
            step_snap = self.workflow.get_step(step_id)

        descriptor = artifact_snap["descriptor"]
        roots = []
        if (descriptor["mode"] == "snapshot" and descriptor["paths"] is None
                and step_snap["state"] == f"{artifact_snap['scope']}_review"):
            roots.append(Path(descriptor["root"]))
        with self.workflow.snapshot_transaction(run_id, roots, steps=[step_snap]) as (conn, gate):
            step = self.workflow.get_step(step_id)
            run = self.db.get_run(run_id)
            if run is None or run["status"] != "active":
                raise WorkflowConflictError("Run is not active")
            verifier_name = str(args.get("verifier") or step["verifier"]).strip()
            if verifier_name != step["verifier"]:
                raise WorkflowConflictError("Only the bound independent verifier may execute workflow_verifier_turn")

            artifact = self.workflow._artifact(artifact_id)
            if artifact != artifact_snap:
                raise WorkflowConflictError("Verification artifact changed during snapshot inspection")
            if args.get("scope") is not None and str(args["scope"]).strip() != artifact["scope"]:
                raise WorkflowConflictError(
                    f"Artifact {artifact_id} has scope {artifact['scope']!r}, expected {args['scope']!r}"
                )

            # Auto-locate and ack pending->accepted if needed.
            message_id = args.get("message_id")
            if not message_id:
                rows = conn.execute(
                    "SELECT id FROM inbox_messages WHERE run_id=? AND step_id=? AND recipient=? AND kind='review' AND status IN ('pending','accepted') ORDER BY board_seq DESC LIMIT 1",
                    (run_id, step_id, verifier_name),
                ).fetchall()
                if rows:
                    message_id = rows[0]["id"]
            if message_id:
                clean_mid = str(message_id).strip()
                msg = self.inbox.get(clean_mid)
                if msg["run_id"] != run_id or (msg["step_id"] is not None and msg["step_id"] != step_id):
                    raise WorkflowConflictError("Inbox message does not match run_id/step_id")
                if msg["status"] == "pending":
                    self.inbox.ack(clean_mid, verifier_name, "accepted", f"verifier_turn record {step['step_key']}")
                resolved_message_id = clean_mid

            # Auto-record Boost candidate challenge for legacy callers when challenge_report_file was not used.
            existing_ch = step["checkpoint"].get("challenge")
            needs_challenge = (
                validated_challenge is None
                and (
                    not isinstance(existing_ch, dict)
                    or existing_ch.get("agent_id") != step["verifier_agent_id"]
                    or existing_ch.get("artifact_id") != artifact_id
                    or any(existing_ch.get(k) != step[k] for k in ("packet_version", "attempt", "contract_revision"))
                )
            )
            if run["mode"] == "boost" and artifact["scope"] == "candidate" and needs_challenge:
                challenge_evidence = str(
                    args.get("challenge_evidence") or args.get("summary") or f"Independent challenge for {step['step_key']}"
                ).strip()
                step = gate.step_advance(
                    step_id, "challenge", step["revision"],
                    agent_id=step["verifier_agent_id"],
                    evidence=challenge_evidence,
                    artifact_id=artifact_id,
                )

            criteria_results = args.get("criteria_results")
            if criteria_results is None:
                if verdict == "PASS":
                    criteria_results = [{"criterion": c, "status": "PASS"} for c in step["criteria"]]
                else:
                    criteria_results = []

            # Auto-generate deterministic idempotent key if omitted.
            if not key or not str(key).strip():
                key = f"{step_id}:{artifact_id}:{step['attempt']}:{verdict}:{step['contract_revision']}"

            dismissal_reasons = args.get("dismissal_reasons")
            if dismissal_reasons is None and args.get("dismissed_finding_ids"):
                dismissal_reasons = (
                    _clean_opt_str(args.get("challenge_evidence"))
                    or _clean_opt_str(args.get("body_md"))
                    or _clean_opt_str(args.get("summary"))
                )

            record = gate.record(
                step_id=step_id,
                artifact_id=artifact_id,
                verifier=verifier_name,
                verdict=verdict,
                criteria_results=criteria_results,
                evidence_files=evidence_files,
                key=str(key).strip(),
                receipt_files=receipt_files,
                review_dimensions=args.get("review_dimensions"),
                resolved_finding_ids=args.get("resolved_finding_ids"),
                dismissed_finding_ids=args.get("dismissed_finding_ids"),
                dismissal_reasons=dismissal_reasons,
            )

            if resolved_message_id:
                msg_after = self.inbox.get(resolved_message_id)
                if msg_after["status"] == "accepted":
                    ack_msg_final = self.inbox.ack(
                        resolved_message_id, verifier_name, "completed",
                        f"verifier_turn record {verdict} {step['step_key']}",
                    )
                else:
                    ack_msg_final = msg_after

            worker = self.db.get_worker_by_name(run_id, verifier_name)
            if worker is not None:
                self.db.update_worker_status(
                    status="waiting", run_id=run_id, worker_name=verifier_name,
                )

            raw_summary = str(args.get("summary") or f"{verdict} {step['step_key']}").strip()
            if args.get("post_board_note", False) or args.get("body_md"):
                mentions = ["coordinator"] if verdict == "PASS" else ["coordinator", step["owner"]]
                mention_prefix = " ".join(f"@{m}" for m in mentions)
                note_body = str(args.get("body_md") or "").strip() or (
                    f"{mention_prefix} `#verify` `{step['step_key']}` {verdict} "
                    f"(step `{step_id}`, scope `{artifact['scope']}`, attempt `{step['attempt']}`): {raw_summary}"
                )
                board_pointer = self.board.board_post(
                    run_id,
                    sender=verifier_name,
                    sender_role="verifier",
                    channel="#verify",
                    mentions=mentions,
                    msg_type="test",
                    summary=f"#verify {step['step_key']} ({artifact['scope']}): {verdict}"[:160],
                    body_md=note_body,
                )

            step = self.workflow.get_step(step_id)

        compact_step = _strip_step_manifests(step)
        refreshed = self._sync_run_agent_models(run_id)
        updated_worker = refreshed.get(verifier_name) or self.db.get_worker_by_name(run_id, verifier_name)
        if updated_worker is not None:
            self._emit("worker_updated", {"run_id": run_id, "worker": updated_worker}, run_id=run_id)
        if ack_msg_final is not None:
            self._emit("inbox_updated", {"run_id": run_id, "message": ack_msg_final}, run_id=run_id)
        if board_pointer is not None:
            board_pointer.update(self._mention_wake_route(run_id, verifier_name, board_pointer["mentions"]) or {})
            full_msg = self.board.get_message(int(board_pointer["seq"]))
            if full_msg is not None:
                self._emit("board_message", {"run_id": run_id, "message": full_msg}, run_id=run_id)
        self._emit("workflow_updated", {"run_id": run_id, "step": compact_step, "verification": record}, run_id=run_id)
        rec_out: dict[str, Any] = {
            "verification": record,
            "step": compact_step,
            "message": ack_msg_final,
            "message_id": resolved_message_id,
            "board_pointer": board_pointer,
        }
        if recorded_repro is not None:
            rec_out["repro_baseline"] = recorded_repro
        if validated_challenge is not None:
            rec_out["challenge_summary"] = {
                "report_sha256": validated_challenge["report_sha256"],
                "blocking_count": len(validated_challenge["blocking_findings"]),
                "advisory_count": len(validated_challenge["advisory_findings"]),
            }
        return rec_out

    @snapshot_readers()
    def _handle_workflow_closeout_run(self, args: dict[str, Any]) -> dict[str, Any]:
        """Single guarded RPC to complete a run after all integrated verifications pass."""
        run_id = self._require_str(args, "run_id").strip()
        run = self.db.get_run(run_id)
        if run is None:
            raise NotFoundError(f"Run not found: {run_id}")
        if run["status"] != "active":
            raise WorkflowConflictError(f"Run is not active (status={run['status']!r})")
        packet = self.db.get_task_packet(run_id)
        if packet is None:
            raise WorkflowConflictError("Task packet is required before closeout")

        # Taken before the precheck reads anything, so a stale result can seed the hook's monitor cache.
        stale_fp = self.stale_monitor.fingerprint(run_id)
        # Step 1: Read-only precheck of all step gates, acceptance criteria coverage, and merged workspace cleanliness.
        steps_by_id = {s["id"]: s for s in self.workflow.completion_steps(run_id)}
        # run_final: steps were accepted on their own delivery; one final whole-tree gate closes the run.
        final_required = final_integration_required(run, list(steps_by_id.values()))
        problem = self.workflow.final_integration_problem(run, list(steps_by_id.values()))
        if problem:
            raise WorkflowConflictError(problem)
        stale_steps: list[dict[str, Any]] = []
        approvals = []
        # One live scan per capture scope for this precheck; the commit transaction below re-validates afresh.
        recaptures: dict[Any, Any] = {}

        def _integrated_gate(step: dict[str, Any]) -> None:
            # Stale integrated evidence still blocks; collect every stale step so the 409 names them all.
            try:
                self.workflow._valid_verification(step, "integrated", recaptures=recaptures)
                approvals.append((step, "integrated"))
            except WorkflowConflictError as exc:
                if not is_stale_evidence(exc):
                    raise
                stale_steps.append(step)

        for step in steps_by_id.values():
            if is_superseded_step(step):
                continue
            if step["state"] == "done":
                if final_required and not is_integration_step(step) and not step["checkpoint"].get("stale") and not self.workflow._upstream_contract_drift(step):
                    continue
                _integrated_gate(step)
            elif (step["state"] == "integrated_review" or
                    step["state"] == "ready_to_merge" and run["workflow_version"] == 5 and not step["workspace_id"]):
                if step["handoff_required"]:
                    raise WorkflowConflictError(
                        f"Step {step['step_key']} has handoff_required=True and must complete cross-coordinator handoff before closeout"
                    )
                if step["state"] == "ready_to_merge":
                    try:
                        candidate = self.workflow._valid_verification(step, "candidate", recaptures=recaptures)
                        approvals.append((step, "candidate"))
                    except StaleVerificationEvidence as exc:
                        raise WorkflowConflictError(
                            f"Step {step['step_key']} ({step['id']}): {exc}; request_verify for a fresh integrated review"
                        ) from exc
                    if not self.workflow._reuse_eligible(step, candidate):
                        raise WorkflowConflictError("Candidate is not reusable; request_verify for integrated review")
                else:
                    _integrated_gate(step)
            else:
                raise WorkflowConflictError(
                    f"Step {step['step_key']} is not ready for closeout (state={step['state']!r}, "
                    f"step_id={step['id']}, owner @{step['owner']}, verifier @{step['verifier']})"
                )
        if stale_steps:
            entries = self.workflow.stale_entries(stale_steps, recaptures)
            # This precheck was a full, unbounded rehash: hand its stale list to the hook monitor rather than
            # dropping the cache (which would turn the next Stop into a contradictory "pending" block).
            self.stale_monitor.record_complete(run_id, stale_fp, entries)
            # Read-only precheck (no write transaction): name every stale step, its drift and the exact recovery.
            raise StaleVerificationEvidence(stale_evidence_message(entries))

        covered = {
            criterion
            for step in steps_by_id.values()
            if not is_integration_step(step) and not is_superseded_step(step)
            for criterion in step["criteria"]
        }
        if covered != set(packet["acceptance_criteria"]):
            raise WorkflowConflictError("Workflow steps do not cover all frozen acceptance criteria")

        # Topological sort over step dependencies.
        ordered_ids: list[str] = []
        visited: set[str] = set()

        def _visit(sid: str) -> None:
            if sid in visited:
                return
            visited.add(sid)
            st = steps_by_id.get(sid)
            if st is not None:
                for dep_id in st.get("dependencies", []):
                    if dep_id in steps_by_id:
                        _visit(dep_id)
                ordered_ids.append(sid)

        for sid in steps_by_id:
            _visit(sid)
        # The final integration step completes last, after every step it reviewed.
        ordered_ids.sort(key=lambda sid: is_integration_step(steps_by_id[sid]))

        workspaces = self.db.list_workspaces(run_id=run_id, include_files=False)
        merged_ws = [ws for ws in workspaces if ws["status"] == "merged"]
        for ws in merged_ws:
            ws_status = self.workspace_mgr.checkout_status(ws["id"])
            if ws_status.get("dirty") or ws_status.get("has_uncommitted_changes"):
                raise WorkspaceCleanupGuardError(
                    f"Refusing closeout cleanup for workspace {ws['id']}: uncommitted changes ({ws_status.get('uncommitted_files')})"
                )

        # Step 2: Single atomic transaction completing steps, closing run, stopping workers, demoting primary binding, and posting closeout note.
        advanced: list[str] = []
        board_pointer: dict[str, Any] | None = None
        raw_summary = args.get("summary")
        # Never use precheck bytes as authority. Rehash after all checkout inspections, before BEGIN.
        roots = [Path(root) for root, paths, mode in recaptures if paths is None and mode == "snapshot"]
        with self.workflow.snapshot_transaction(
            run_id, roots, steps=steps_by_id.values(), approvals=approvals,
        ) as (_, gate):
            gate.require_settled_work(run_id)
            if (self.db.get_task_packet(run_id) != packet
                    or {s["id"] for s in gate._steps_light(run_id)} != steps_by_id.keys()
                    or self.db.list_workspaces(run_id=run_id, include_files=False) != workspaces):
                raise WorkflowConflictError("Run changed during closeout inspection")
            for sid in ordered_ids:
                step = gate.get_step(sid)
                if step["state"] == "ready_to_merge":
                    step = gate.step_advance(sid, "begin_integrated_review", step["revision"])
                if step["state"] == "integrated_review":
                    step = gate.step_advance(sid, "complete", step["revision"])
                    advanced.append(sid)
                steps_by_id[sid] = step
            completed_run, update_effects = self.db.update_run_with_effects(
                run_id,
                status="completed",
                _completion_service=gate,
            )
            if isinstance(raw_summary, str) and raw_summary.strip():
                board_pointer = self.board.board_post(
                    run_id,
                    sender="coordinator",
                    sender_role="coordinator",
                    msg_type="info",
                    summary=f"Run closeout: {raw_summary.strip()}"[:160],
                    body_md=raw_summary.strip(),
                )

        for sid in advanced:
            self._emit("workflow_updated", {"run_id": run_id, "step": _strip_step_manifests(steps_by_id[sid])}, run_id=run_id)

        stopped_workers = [w["name"] for w in update_effects["stopped_workers"]]
        refreshed = self._sync_run_agent_models(run_id)
        for updated_w in update_effects["stopped_workers"]:
            self._emit(
                "worker_updated",
                {"run_id": run_id, "worker": refreshed.get(updated_w["name"], updated_w)},
                run_id=run_id,
            )
        if board_pointer is not None:
            full_msg = self.board.get_message(int(board_pointer["seq"]))
            if full_msg is not None:
                self._emit("board_message", {"run_id": run_id, "message": full_msg}, run_id=run_id)

        self._emit("run_updated", {"run_id": run_id, "run": completed_run}, run_id=run_id)
        session_ids = list(
            dict.fromkeys(
                ([completed_run["session_id"]] if completed_run.get("session_id") else [])
                + list(update_effects["demoted_session_ids"])
            )
        )
        for sid in session_ids:
            self._emit("session_updated", {"run_id": run_id, "session_id": sid}, run_id=run_id)

        # Step 3: Post-commit best-effort cleanup of merged workspaces using static safety guard for completed runs.
        cleaned_workspaces: list[str] = []
        cleanup_warnings: list[dict[str, Any]] = []
        freed_bytes = 0
        for ws in merged_ws:
            ws_path = Path(ws["path"])
            ws_bytes = (
                _dir_size_bytes(ws_path)
                if ws_path.exists() and not _is_reparse_or_symlink(ws_path)
                else 0
            )
            try:
                cleanup_res = self.workspace_mgr.workspace_cleanup(ws["id"], force=False)
            except Exception as exc:
                cleanup_warnings.append({
                    "workspace_id": ws["id"],
                    "path": ws["path"],
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue
            if not cleanup_res.get("already_cleaned"):
                freed_bytes += ws_bytes
            cleaned_workspaces.append(ws["id"])
            updated_ws = self.db.get_workspace(ws["id"])
            if updated_ws is not None:
                self._emit(
                    "workspace_updated",
                    {"run_id": run_id, "workspace": _compact_workspace_payload(updated_ws)},
                    run_id=run_id,
                )
        if cleaned_workspaces or freed_bytes > 0:
            self._emit(
                "storage_updated",
                {
                    "run_id": run_id,
                    "freed_bytes": int(freed_bytes),
                    "cleaned_workspaces": cleaned_workspaces,
                },
                run_id=run_id,
            )

        residuals = self.run_residuals(run_id)
        return {
            "run": completed_run,
            "advanced_steps": advanced,
            "cleaned_workspaces": cleaned_workspaces,
            "freed_bytes": int(freed_bytes),
            "stopped_workers": stopped_workers,
            "board_pointer": board_pointer,
            "summary": str(raw_summary or "Run closeout complete").strip(),
            "cleanup_warnings": cleanup_warnings,
            "residuals": residuals,
        }

    def _guard_session_bind_in_tx(
        self, conn: Any, session_id: str, run_id: str, on_active_session_run: str = "reject"
    ) -> list[dict[str, Any]]:
        """Apply run_create's same-session/same-root active-run guard before binding ``run_id``.

        Rebinding a run the session already owns or is bound to, binding a non-active run, and
        binding on another canonical project or execution root never conflict.  Raises the
        run_create 409 by default; ``allow_parallel`` returns the tolerated runs instead.
        """
        row = conn.execute(
            """
            SELECT r.status, r.session_id, r.execution_root, p.root_path,
                   COALESCE(p.canonical_project_id, p.id) AS canonical_project_id
            FROM runs AS r JOIN projects AS p ON p.id = r.project_id WHERE r.id = ?;
            """,
            (run_id,),
        ).fetchone()
        if (
            row is None
            or row["status"] != "active"
            or row["session_id"] == session_id
            or conn.execute(
                "SELECT 1 FROM session_run_bindings WHERE session_id = ? AND run_id = ?;", (session_id, run_id)
            ).fetchone() is not None
        ):
            return []
        eff_root = row["execution_root"] or row["root_path"]
        conflicting = [
            r
            for r in self.db.find_active_session_runs_for_root_in_tx(
                conn,
                session_id=session_id,
                canonical_project_id=row["canonical_project_id"],
                normalized_root=_normalized_root(eff_root),
            )
            if r["id"] != run_id
        ]
        if conflicting and on_active_session_run != "allow_parallel":
            raise _same_root_conflict_error(conn, session_id, eff_root, conflicting, bind_run_id=run_id)
        return [_active_run_entry(conn, r) for r in conflicting]

    def _handle_session_bind(self, args: dict[str, Any]) -> dict[str, Any]:
        session_id = self._require_str(args, "session_id").strip()
        run_id = self._require_str(args, "run_id").strip()
        on_active_session_run = str(args.get("on_active_session_run") or "reject").strip()
        if on_active_session_run not in {"reject", "allow_parallel"}:
            raise ValueError(
                f"Invalid on_active_session_run {on_active_session_run!r}; expected one of ['allow_parallel', 'reject']"
            )
        alias = args.get("allow_parallel")
        if alias is not None:
            if not isinstance(alias, bool):
                raise ValueError("allow_parallel must be a boolean")
            explicit = args.get("on_active_session_run")
            wanted = "allow_parallel" if alias else "reject"
            if explicit is not None and on_active_session_run != wanted:
                raise ValueError(
                    f"allow_parallel={alias} conflicts with on_active_session_run={on_active_session_run!r}"
                )
            on_active_session_run = wanted
        with self.db.transaction() as conn:
            other_active_session_runs = self._guard_session_bind_in_tx(
                conn, session_id, run_id, on_active_session_run
            )
            binding = self.db.upsert_session_binding(
                session_id,
                run_id,
                project_root=args.get("project_root"),
            )
        self._sync_run_agent_models(run_id)
        self._emit("session_updated", {"run_id": run_id, "session_id": session_id}, run_id=run_id)
        result = {"bound": True, **binding}
        if other_active_session_runs:
            result["other_active_session_runs"] = other_active_session_runs
        return result

    def _handle_session_hook_check(self, args: dict[str, Any]) -> dict[str, Any]:
        hook_started = time.monotonic()
        empty = {
            "bound": False,
            "run_id": None,
            "project_root": None,
            "resume_context": "",
            "should_block_stop": False,
            "stop_reason": "",
            "blocked_key": "",
            "progress_classification": None,
        }
        session_id = args["session_id"]
        if not isinstance(session_id, str) or not session_id.strip():
            return empty

        session_id = session_id.strip()
        event_name = str(args["event_name"] or "").strip().lower()
        raw_cwd = args.get("cwd")
        cwd_text = raw_cwd.strip() if isinstance(raw_cwd, str) else ""
        cwd = Path(cwd_text).resolve(strict=False) if cwd_text else None
        bindings = self.db.list_session_bindings(session_id)
        matching = []
        for binding in bindings:
            run = self.db.get_run(binding["run_id"])
            if run is None or run["status"] != "active":
                if empty["run_id"] is None:
                    empty.update(run_id=binding["run_id"], project_root=binding["project_root"],
                                 progress_classification="inactive" if run else None)
                continue

            scopes = [Path(binding["project_root"]).resolve(strict=False)]
            if run["execution_root"]:
                scopes.append(Path(run["execution_root"]).resolve(strict=False))
            scope = max(
                (p for p in scopes if cwd is None or cwd.is_relative_to(p)),
                key=lambda p: len(p.parts),
                default=None,
            )
            if scope is None:
                if empty["run_id"] is None:
                    empty.update(run_id=run["id"], project_root=binding["project_root"])
                continue
            in_subagent_workspace = cwd is not None and any(
                os.path.normcase(part) == WORKSPACES_DIRNAME for part in cwd.relative_to(scope).parts
            )
            matching.append((binding, run, in_subagent_workspace, len(scope.parts) if cwd else 0))

        # Resume the same scope as the prompt. Stop must still inspect every matching run.
        if event_name != "stop":
            selected = max(
                matching,
                key=lambda match: (
                    match[3],
                    int(match[0]["is_primary"]),
                    int(match[1].get("session_seq") or 0),
                    float(match[1].get("created_at") or 0.0),
                ),
                default=None,
            )

        if event_name == "userpromptsubmit":
            turn_id = (args.get("turn_id") or "").strip()
            invoked = args.get("has_mode_invocation")
            if turn_id and (invoked is True or bindings or self.db.list_session_turns(session_id)):
                turn_model, turn_effort = _resolve_live_model_and_effort(
                    session_id, args.get("model")
                )
                turn = self.db.upsert_session_turn(
                    session_id, turn_id, cwd=cwd_text, prompt_preview=args.get("prompt_preview", ""),
                    active_run_id=selected[1]["id"] if selected else None,
                    model=turn_model,
                    reasoning_effort=turn_effort,
                )
                self._emit(
                    "session_updated",
                    {"run_id": turn["active_run_id"], "session_id": session_id, "turn_id": turn_id},
                    run_id=turn["active_run_id"],
                )
            if selected is None:
                return empty
            binding, run, _, _ = selected
            # A passive turn uses only its attribution; the hook emits no resume context.
            if invoked is False:
                return {**empty, "bound": True, "run_id": run["id"], "project_root": binding["project_root"]}
            return self._session_run_hook_result(args, binding, run, check_stop=False, hook_started=hook_started)

        turn_id = _clean_opt_str(args.get("turn_id"))
        if turn_id and event_name in {"stop", "postcompact", "sessionstart"}:
            turn = self.db.get_session_turn(session_id, turn_id)
            if turn is not None and (not turn.get("model") or not turn.get("reasoning_effort")):
                preferred_turn_model = _clean_opt_str(args.get("model")) or _clean_opt_str(
                    turn.get("model")
                )
                resolved_model, resolved_effort = _resolve_live_model_and_effort(
                    session_id, preferred_turn_model
                )
                existing_turn_model = _clean_opt_str(turn.get("model"))
                safe_effort = (
                    resolved_effort
                    if (not existing_turn_model or existing_turn_model == resolved_model)
                    else None
                )
                if (not existing_turn_model and resolved_model) or (
                    not turn.get("reasoning_effort") and safe_effort
                ):
                    turn = self.db.update_session_turn_model(
                        session_id,
                        turn_id,
                        model=resolved_model if not existing_turn_model else None,
                        reasoning_effort=safe_effort,
                    )
            for _, run, _, _ in matching:
                if run.get("turn_id") == turn_id and not run.get("trigger_reasoning_effort"):
                    existing_run_model = _clean_opt_str(run.get("trigger_model"))
                    preferred_run_model = (
                        existing_run_model
                        or _clean_opt_str(args.get("model"))
                        or (_clean_opt_str(turn.get("model")) if turn is not None else None)
                    )
                    run_model, run_effort = _resolve_live_model_and_effort(
                        session_id, preferred_run_model
                    )
                    if existing_run_model:
                        if run_model == existing_run_model and run_effort:
                            self.db.update_run_trigger_model(
                                run["id"],
                                trigger_model=existing_run_model,
                                trigger_reasoning_effort=run_effort,
                            )
                    elif run_model:
                        self.db.update_run_trigger_model(
                            run["id"],
                            trigger_model=run_model,
                            trigger_reasoning_effort=run_effort,
                        )

        if not matching:
            return empty

        if event_name != "stop":
            binding, run, _, _ = selected
            return self._session_run_hook_result(args, binding, run, check_stop=False, hook_started=hook_started)

        first = None
        for binding, run, in_subagent_workspace, _ in matching:
            result = self._session_run_hook_result(
                args, binding, run, check_stop=not in_subagent_workspace, hook_started=hook_started
            )
            if result["should_block_stop"]:
                if args.get("mark_stop_blocked") is False:
                    return result
                if time.monotonic() - hook_started >= 1.05:
                    # Client hook timeout (1.2s default) may already have elapsed; do not consume
                    # last_stop_blocked_key so the next Stop hook still delivers the reminder.
                    current = self.db.get_session_binding(session_id, run["id"])
                    current_run = self.db.get_run(run["id"])
                    if (
                        current is not None
                        and current_run is not None
                        and current_run["status"] == "active"
                        and current["last_stop_blocked_key"] != result["blocked_key"]
                    ):
                        return result
                    result.update(should_block_stop=False, stop_reason="")
                else:
                    # Another Stop request may have marked the same binding while we read the board.
                    with self.db.transaction():
                        current = self.db.get_session_binding(session_id, run["id"])
                        current_run = self.db.get_run(run["id"])
                        if (
                            current is not None
                            and current_run is not None
                            and current_run["status"] == "active"
                            and current["last_stop_blocked_key"] != result["blocked_key"]
                        ):
                            if time.monotonic() - hook_started < 1.05:
                                self.db.update_session_stop_blocked_key(
                                    session_id, result["blocked_key"], run_id=run["id"]
                                )
                            return result
                    result.update(should_block_stop=False, stop_reason="")
            if first is None:
                first = result
        return first

    # Classifier blockers for a bound agent that looks gone while its step's work is unsubmitted.
    _STUCK_CAUSES = {"observe_host": "heartbeat_expired", "idle_incomplete": "observed_idle"}

    @classmethod
    def _stuck_steps(
        cls,
        progress: dict[str, Any],
        steps: list[dict[str, Any]],
        workers: list[dict[str, Any]],
        active_inbox_rows: list[dict[str, Any]],
        *,
        wake_epochs: dict[tuple[str, str | None], float] | None = None,
    ) -> list[dict[str, Any]]:
        """Steps stuck on an unresponsive bound agent, only when nothing else blocks the run.

        Expired heartbeat (host_unknown) or a current idle/interrupted/ended host observation, never a
        human decision: any other blocker (stopped worker, exhausted budget, reconciliation) yields [].
        """
        blockers = progress.get("blockers") or []
        by_step = {s["id"]: s for s in steps}
        by_name = {w["name"]: w for w in workers}
        stuck: list[dict[str, Any]] = []
        for blocker in blockers:
            step = by_step.get(blocker.get("step_id"))
            worker = by_name.get(blocker.get("worker"))
            if step is None or worker is None or worker["status"] in {"stopped", "killed"}:
                return []
            if blocker["kind"] in cls._STUCK_CAUSES:
                cause = cls._STUCK_CAUSES[blocker["kind"]]
            elif blocker["kind"] == "user_decision":
                # With the worker not stopped, this is the "native agent ended" observation.
                cause = "observed_ended"
            else:
                return []
            checkpoint = step.get("checkpoint") if isinstance(step.get("checkpoint"), dict) else {}
            role = "owner" if worker["name"] == step["owner"] else "verifier"
            bound_agent_id = step.get(f"{role}_agent_id") or worker.get("agent_id")
            base_epoch = (
                checkpoint.get("owner_last_dispatch_at", step.get("created_at", 0))
                if role == "owner"
                else checkpoint.get("state_entered_at", step.get("created_at", 0))
            )
            wake_epoch = (wake_epochs or {}).get((worker["name"], bound_agent_id), 0)
            dispatch_epoch = max(
                base_epoch if base_epoch is not None else 0,
                wake_epoch if wake_epoch is not None else 0,
            )
            native_obs = checkpoint.get("native_observations")
            obs = (
                native_obs.get(bound_agent_id)
                if isinstance(native_obs, dict) and bound_agent_id
                else None
            )
            # Any host observation recorded for this dispatch/wake epoch acknowledges an expired heartbeat:
            # once a recorded idle/ended observation merely ages out of the stall window, the cause falls back
            # to heartbeat_expired, which must not re-arm the block (it would alternate keys every turn).
            observed_this_epoch = bool(
                isinstance(obs, dict)
                and obs.get("state") in {"running", "idle", "interrupted", "ended"}
                and (obs.get("observed_at") or 0) >= dispatch_epoch
            )
            acknowledged = cause == "heartbeat_expired" and observed_this_epoch
            acknowledged_running = acknowledged and obs.get("state") == "running"
            entry: dict[str, Any] = {
                "step_id": step["id"],
                "step_key": step["step_key"],
                "state": step["state"],
                "revision": blocker.get("revision", step["revision"]),
                "attempt": blocker.get("attempt", step["attempt"]),
                "worker": worker["name"],
                "role": role,
                "worker_status": worker["status"],
                "heartbeat_age_sec": int(worker.get("heartbeat_age_sec") or 0),
                "cause": cause,
                "dispatch_epoch": dispatch_epoch,
                "message_ids": [
                    m["id"] for m in active_inbox_rows
                    if m["step_id"] == step["id"] and m["recipient"] == worker["name"]
                ],
            }
            if acknowledged:
                entry["acknowledged"] = True
                entry["acknowledged_observation"] = obs.get("state")
            if acknowledged_running:
                entry["acknowledged_running"] = True
            stuck.append(entry)
        return stuck

    # The client hook caps a stop reason at hook_runner.MAX_STOP_REASON_CHARS (500); keep a margin.
    _STUCK_REASON_BUDGET = 480
    _STUCK_REASON_NAMED = 2

    @classmethod
    def _stuck_stop_reason(cls, run_id: str, stuck: list[dict[str, Any]]) -> str:
        causes = {
            "heartbeat_expired": "心跳已超时 {age}s，宿主状态未知",
            "observed_idle": "宿主观测为空闲/中断，尚未提交",
            "observed_ended": "宿主观测为已结束，尚未提交",
        }
        shown = stuck[: cls._STUCK_REASON_NAMED]
        names = "；".join(
            f"{e['step_key']}({e['state']}, step_id=\"{e['step_id']}\") @{e['worker']} "
            + causes[e["cause"]].format(age=e["heartbeat_age_sec"])
            for e in shown
        )
        if len(stuck) > len(shown):
            names += f"；另有 {len(stuck) - len(shown)} 项（{','.join(e['step_key'] for e in stuck[len(shown):])}）"
        roles = {e["role"] for e in stuck}
        submit = " / ".join(
            tool for role, tool in (("owner", 'workflow_author_turn(phase="submit")'),
                                    ("verifier", 'workflow_verifier_turn(phase="record")'))
            if role in roles
        )
        head = f"Run {run_id} 有步骤卡住："
        tail = (
            "。先用 list_agents / wait_agent 观测宿主，再 "
            "workflow_step_advance(action=\"observe\") 记录；若子代理仍在运行，等待或 send_message 催其 "
            f"{submit}；若已结束，用 followup_task 在原线程重新派发该步骤（不换人）；若放弃这项工作，确认成员已停止后用 "
            "run_update(status=\"archived\") 归档。不要在同一目录新开 run 绕过。"
        )
        # The recovery and the archive / no-second-run guidance must survive the hook's truncation, so
        # only the named list is shortened (stuck_steps carries every step_id).
        budget = cls._STUCK_REASON_BUDGET - len(head) - len(tail)
        if len(names) > budget:
            names = names[: max(0, budget - 1)].rstrip() + "…"
        return head + names + tail

    def _session_run_hook_result(
        self,
        args: dict[str, Any],
        binding: dict[str, Any],
        run: dict[str, Any],
        *,
        check_stop: bool,
        hook_started: float | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic() if hook_started is None else hook_started
        run_id = run["id"]
        # Hook fast path: the board_status(compact) fields the hook reads, without decoding manifests.
        status_compact = self.board.hook_projection(run_id)
        if os.environ.get("TRI_ORCH_HOOK_PROJECTION_CHECK") == "1":
            self._assert_hook_projection_matches(run_id, status_compact)
        pkt = status_compact.get("latest_task_packet")
        pkt_ver = pkt["version"] if pkt else 0
        wf = status_compact["workflow"]
        active_wf_steps = [s for s in wf["steps"] if not is_superseded_step(s)]
        unfinished = [
            f"{s['step_key']}:{s['state']}(a{s['attempt']})"
            for s in active_wf_steps
            if s["state"] != "done"
        ]
        native = status_compact["native_actions"]
        next_acts = native.get("next_actions", [])
        next_summaries = [
            f"{a['action_type']}->{a['recipient']}({a.get('summary') or a['source_id']})"
            for a in next_acts[:3]
        ]
        progress = status_compact["progress_status"]
        p_cls = progress["classification"]
        gates = {item["step_id"]: item["gate"] for item in progress["potential_candidates"] if "gate" in item}

        readiness = status_compact.get("plan_readiness") or {}
        uncovered_criteria = list(readiness.get("uncovered_criteria") or [])
        all_steps_done = bool(active_wf_steps) and all(s["state"] == "done" for s in active_wf_steps)
        native_failures = [item for item in progress["blockers"] if item["kind"] == "native_failure"]
        closeout_due = all_steps_done and not uncovered_criteria and not native_failures and run["status"] == "active"
        # run_final: once every step is accepted, one independent whole-tree review must be requested.
        final_required = final_integration_required(run, wf["steps"])
        member_steps = [s for s in active_wf_steps if not is_integration_step(s)]
        # Rehash once every step is done or only awaits completion: a later merge can leave a recorded
        # integrated PASS stale (closeout would 409 even though the step still reads "PASS, awaiting complete").
        # The monitor bounds the rehash by the hook budget; "pending" keeps the closeout reminder, whose
        # 409 names every stale step, and a later hook delivers the reverify list once it is proven.
        verdict = (
            self.stale_monitor.evaluate(run_id, status_compact["stale_fingerprint"], hook_started=started)
            if self._closeout_ready(wf["steps"], uncovered_criteria, run)
            else StaleVerdict([], "skipped", None)
        )
        stale_evidence = verdict.entries
        stale_pending = verdict.check == "pending"
        final_pending = (
            final_required
            and self.workflow.final_integration_problem(run, wf["steps"]) is not None
            and all(s["state"] == "done" or s["id"] in gates for s in member_steps)
            and not uncovered_criteria
            and not stale_evidence
            and run["status"] == "active"
        )
        awaiting_closeout = closeout_due and not stale_evidence and not final_pending
        all_steps_done_with_uncovered = all_steps_done and bool(uncovered_criteria) and run["status"] == "active"

        with self.db.read_connection() as conn:
            active_inbox_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, step_id, recipient, kind, status FROM inbox_messages WHERE run_id=? AND status IN ('pending','accepted') ORDER BY board_seq",
                    (run_id,),
                ).fetchall()
            ]
            invoking_action_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT action_id, recipient, action_type, status FROM native_actions WHERE run_id=? AND status IN ('claimed','invoking') ORDER BY action_id",
                    (run_id,),
                ).fetchall()
            ]
            native_wake_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT recipient, snapshot_json, history_json FROM native_actions "
                    "WHERE run_id=? AND source_type!='control' AND status IN ('invoking','confirmed')",
                    (run_id,),
                ).fetchall()
            ]
        wake_epochs: dict[tuple[str, str | None], float] = {}
        for wake in native_wake_rows:
            snap = json.loads(wake["snapshot_json"] or "{}")
            wake_binding = (wake["recipient"], snap.get("agent_id") or snap.get("pending_agent_path"))
            for event in json.loads(wake["history_json"] or "[]"):
                if event.get("operation") == "begin" and "at" in event:
                    wake_epochs[wake_binding] = max(wake_epochs.get(wake_binding, 0), event["at"])
        workers = status_compact.get("workers", [])
        stuck_steps = (
            self._stuck_steps(
                progress,
                wf["steps"],
                workers,
                active_inbox_rows,
                wake_epochs=wake_epochs,
            )
            if run["status"] == "active"
            else []
        )

        resume_parts = [
            f"[tri-orchestrator] run={run_id} mode={run['mode']} wf=v{run['workflow_version']} pkt=v{pkt_ver} status={p_cls}",
            f"steps_pending={','.join(unfinished) if unfinished else 'none'}",
            f"next_actions({len(next_acts)})={'; '.join(next_summaries) if next_summaries else 'none'}",
        ]
        if all_steps_done_with_uncovered:
            resume_parts.append(f"uncovered_criteria={len(uncovered_criteria)}")
        if final_pending:
            resume_parts.append("final_integration=pending(request_final_verify)")
        # Owners/verifiers of stale steps that are stopped/killed: only they make the reverify recovery
        # human-gated. An unrelated stopped member must not silence the stale-evidence Stop block.
        paused_stale_workers: list[str] = []
        if stale_evidence:
            workers_by_name = {w["name"]: w for w in workers}
            steps_by_id = {s["id"]: s for s in wf["steps"]}
            seen_paused: set[str] = set()
            for entry in stale_evidence:
                step_info = steps_by_id.get(entry["step_id"])
                candidates = (
                    (entry.get("verifier"), step_info.get("owner"))
                    if step_info is not None
                    else (entry.get("verifier"),)
                )
                for worker_name in candidates:
                    if not worker_name or worker_name in seen_paused:
                        continue
                    w_info = workers_by_name.get(worker_name)
                    if w_info is not None and w_info.get("status") in {"stopped", "killed"}:
                        seen_paused.add(worker_name)
                        paused_stale_workers.append(worker_name)
            if paused_stale_workers:
                resume_parts.append(
                    f"stale_evidence={','.join(e['step_key'] for e in stale_evidence)}"
                    f"(paused_workers={','.join(paused_stale_workers)}; human decision needed)"
                )
            else:
                resume_parts.append(
                    f"stale_evidence={','.join(e['step_key'] for e in stale_evidence)}(reverify+fresh integrated PASS)"
                )
        if closeout_due and verdict.check in {"pending", "partial"}:
            resume_parts.append("stale_check=pending")
        if stuck_steps:
            resume_parts.append(
                f"stuck={','.join(e['step_key'] + '@' + e['worker'] + '(' + e['cause'] + ')' for e in stuck_steps)}"
                "(observe host; wait/nudge, followup_task same agent, or archive)"
            )
        if native.get("needs_reconciliation_count"):
            resume_parts.append(f"needs_reconciliation={native['needs_reconciliation_count']}")
        if native_failures:
            first = native_failures[0]
            resume_parts.append(f"native_failure({len(native_failures)})={first['action_id']}@{first['recipient']}(check host; then ack_failure)")
        resume_text = " | ".join(resume_parts)
        if len(resume_text) > 800:
            resume_text = resume_text[:797] + "..."

        latest_seq = status_compact["latest_seq"]
        summary_fp = native_digest(
            [
                [(s["id"], s["state"], s["revision"], s["attempt"]) for s in wf["steps"]],
                [(v["id"], v["verdict"]) for v in wf.get("verifications", [])],
                [(m["id"], m["status"]) for m in active_inbox_rows],
                [(a["source_type"], a["source_id"], a["source_digest"]) for a in next_acts],
                uncovered_criteria,
                p_cls,
            ]
            + ([[e["step_id"] for e in stale_evidence]] if stale_evidence else [])
        )[:16]
        blocked_key = f"{run_id}:{latest_seq}:{summary_fp}"
        if stuck_steps:
            # One Stop block per stuck episode: unrelated board chatter (e.g. the watchdog's heartbeat
            # hint) and observe() revision bumps must not re-arm it; a step transition, new dispatch/wake
            # epoch, inbox change, or new cause does.
            blocked_key = f"{run_id}:stuck:" + native_digest(
                [
                    [
                        e["step_id"],
                        e["state"],
                        e["attempt"],
                        e["worker"],
                        e["dispatch_epoch"],
                        e["message_ids"],
                        e["cause"],
                    ]
                    for e in stuck_steps
                ]
            )[:16]

        should_block = False
        stop_reason = ""

        if check_stop:
            stop_hook_active = bool(args.get("stop_hook_active", False))
            has_pending_controls = any(
                c["status"] == "pending" for c in status_compact.get("control_requests", [])
            )
            has_paused_workers = any(
                w["status"] in {"stopped", "killed"} for w in workers
            )
            # All steps done: a stopped member does not gate closeout, nor the reverify of a stale step
            # unless that step's own owner/verifier is the one stopped (then it is a human decision).
            effective_paused_workers = has_paused_workers and not (
                awaiting_closeout or final_pending or (bool(stale_evidence) and not paused_stale_workers)
            )
            hard_blocker_classes = {
                "inactive",
                "user_decision",
                "needs_reconciliation",
                "needs_clarification",
                "no_progress",
                "host_unknown",
            }
            non_blocking_classes = hard_blocker_classes | {"completed"}
            has_hard_blocker = (
                p_cls in hard_blocker_classes
                or bool(progress.get("blockers"))
                or bool(native.get("needs_reconciliation_count"))
                or bool(native.get("needs_clarification"))
                or any(s["state"] in {"needs_decision", "reconciliation_required"} for s in wf["steps"])
            )
            unblocked_actions = [a for a in next_acts if a["source_type"] != "control"]

            actionable_transitions: list[str] = []
            stale_ids = {e["step_id"] for e in stale_evidence}
            if final_pending:
                actionable_transitions.append(
                    "request_final_verify -> 所有步骤已各自验收通过，收尾前需要一次整轮集成验收："
                    "workflow_prepare_dispatch(dispatch_action=\"request_final_verify\", verifier=<独立验收者，不是任何步骤的作者>, "
                    "verifier_task_name=...)，由其 workflow_verifier_turn(scope=\"integrated\") 覆盖全部验收标准，"
                    "PASS 后 workflow_closeout_run"
                )
            for step_info in active_wf_steps:
                st_id = step_info["id"]
                state = step_info["state"]
                if st_id in stale_ids:
                    continue  # named once below with its exact recovery
                if is_integration_step(step_info):
                    if not final_pending and state == "integrated_review" and not any(
                        m["step_id"] == st_id and m["recipient"] == step_info["verifier"] and m["kind"] == "review"
                        for m in active_inbox_rows
                    ) and not any(a["recipient"] == step_info["verifier"] for a in invoking_action_rows):
                        actionable_transitions.append(
                            f"integrated_review -> {step_info['step_key']}: 整轮集成验收已通过，等待 workflow_closeout_run"
                            if gates.get(st_id) == "verified" else
                            f"integrated_review -> {step_info['step_key']}: 等待整轮集成验收 PASS（@{step_info['verifier']}；"
                            "FAIL 时先修复对应步骤，再 request_final_verify）"
                        )
                    continue
                verifier_name = step_info["verifier"]
                owner_name = step_info["owner"]
                has_review_inflight = (
                    any(
                        m["step_id"] == st_id and m["recipient"] == verifier_name and m["kind"] == "review"
                        for m in active_inbox_rows
                    )
                    or any(a["recipient"] == verifier_name for a in invoking_action_rows)
                )
                has_author_inflight = (
                    any(
                        m["step_id"] == st_id and m["recipient"] == owner_name and m["kind"] in {"task", "rework"}
                        for m in active_inbox_rows
                    )
                    or any(a["recipient"] == owner_name for a in invoking_action_rows)
                )
                if state == "candidate_review" and not has_review_inflight:
                    actionable_transitions.append(
                        f"candidate_review -> {step_info['step_key']}: 等待派发验收 (@{verifier_name})"
                    )
                elif state == "ready_to_merge":
                    actionable_transitions.append(
                        f"ready_to_merge -> {step_info['step_key']}: " + (
                            "等待协调者合入" if step_info["workspace_id"] else "无工作区，等待 begin_integrated_review"
                        )
                    )
                elif state == "rework" and not has_author_inflight:
                    actionable_transitions.append(
                        f"rework -> {step_info['step_key']}: 等待派发返工 (@{owner_name})"
                    )
                elif state == "integrated_review" and not has_review_inflight:
                    if gates.get(st_id) == 'verified':
                        actionable_transitions.append(
                            f"integrated_review -> {step_info['step_key']}: 集成验收已通过，等待 complete / workflow_closeout_run"
                            + ("（证据新鲜度复核中；若 complete 返回 409 stale，按其列表重做集成验收）"
                               if verdict.check in {"pending", "partial"} else "")
                        )
                    elif gates.get(st_id) == 'reused' and step_info["workspace_id"]:
                        actionable_transitions.append(
                            f"integrated_review -> {step_info['step_key']}: 已合入，候选 PASS + 合入证明即本步验收，等待 complete"
                            + ("；全部合入后 request_final_verify 做整轮集成验收" if final_required else " / workflow_closeout_run")
                        )
                    elif gates.get(st_id) == 'reused':
                        actionable_transitions.append(
                            f"integrated_review -> {step_info['step_key']}: 无工作区，候选 PASS 复用为集成 PASS（complete 时重新核对），等待 complete / workflow_closeout_run"
                        )
                    else:
                        actionable_transitions.append(
                            f"integrated_review -> {step_info['step_key']}: 等待派发集成验收 (@{verifier_name})"
                        )

            if stale_evidence:
                # Closeout would 409: name every stale step and its recovery instead of "等待 closeout".
                # Step keys lead, so the stop reason names them all even when the tail is truncated.
                stale_final = [e for e in stale_evidence if e.get("kind") == "integration"]
                stale_done = [e for e in stale_evidence if e.get("kind") != "integration" and e["state"] == "done"]
                stale_review = [e for e in stale_evidence if e.get("kind") != "integration" and e["state"] != "done"]
                parts: list[str] = []
                if stale_done:
                    targets = "; ".join(
                        f"{e['step_key']}: step_id=\"{e['step_id']}\", expected_revision={e['revision']}"
                        for e in stale_done
                    )
                    parts.append(
                        "后续合入改动了整树集成范围，其集成 PASS 已过期；逐个 workflow_step_advance(action=\"reverify\")，"
                        f"再 request_verify 由原验收者重做 scope=\"integrated\" PASS（{targets}）"
                    )
                if stale_review:
                    targets = "; ".join(f"{e['step_key']}: step_id=\"{e['step_id']}\"" for e in stale_review)
                    parts.append(
                        "仍在集成验收、尚未 complete 的步骤其已记录的集成 PASS 已过期，complete/closeout 会被拒绝；"
                        f"不用 reverify，直接 request_verify 由原验收者重做 scope=\"integrated\" PASS（{targets}）"
                    )
                if stale_final:
                    parts.append(
                        "整轮集成 PASS 之后目录树又有改动，已过期；重新 "
                        + final_verify_hint(stale_final[0]["verifier"])
                    )
                actionable_transitions.insert(
                    0,
                    f"reverify -> {', '.join(e['step_key'] for e in stale_evidence)}: "
                    + "；".join(parts) + "，然后 workflow_closeout_run",
                )
            elif awaiting_closeout and stale_pending:
                actionable_transitions.append(
                    "workflow_closeout_run -> 所有步骤已完成，等待 closeout 收尾；证据新鲜度复核未在时限内完成（后台复核中）。"
                    "直接调用 workflow_closeout_run：它会完整重新哈希，若返回 409 stale evidence，按返回列表逐个 reverify。"
                )
            elif awaiting_closeout:
                actionable_transitions.append(
                    "workflow_closeout_run -> 所有步骤已完成，等待 closeout 收尾"
                )
            elif all_steps_done_with_uncovered:
                sample = ", ".join(str(c) for c in uncovered_criteria[:3])
                more = f" (+{len(uncovered_criteria) - 3})" if len(uncovered_criteria) > 3 else ""
                actionable_transitions.append(
                    f"uncovered_criteria -> 已建步骤均已 done，但仍有 {len(uncovered_criteria)} 项未覆盖验收标准 ({sample}{more})；"
                    f"请补齐剩余步骤后调用 workflow_closeout_run，或通过 tool_advanced(tool='run_update', arguments={{'run_id': '{run_id}', 'status': 'archived'}}) 显式归档"
                )

            should_block_on_transitions = (
                bool(actionable_transitions)
                and not has_hard_blocker
                and not has_pending_controls
                and not effective_paused_workers
            )

            if (
                run["status"] == "active"
                and not stop_hook_active
                and binding.get("last_stop_blocked_key") != blocked_key
                and not has_pending_controls
                and not effective_paused_workers
                and not has_hard_blocker
                and (
                    (p_cls not in non_blocking_classes and len(unblocked_actions) > 0)
                    or should_block_on_transitions
                )
            ):
                should_block = True
                if unblocked_actions:
                    first_act = unblocked_actions[0]
                    act_desc = f"{first_act['action_type']} -> @{first_act['recipient']}: {first_act.get('summary') or first_act['source_id']}"
                    action_count = len(unblocked_actions)
                else:
                    act_desc = actionable_transitions[0]
                    action_count = len(actionable_transitions)
                stop_reason = (
                    f"Run {run_id} 仍有 {action_count} 项无阻塞待办动作（如 {act_desc[:240]}），"
                    "请按契约继续推进或明确说明阻塞原因。"
                )
            elif (
                # host_unknown / no_progress / user_decision stay hard blockers for the generic path: heartbeat
                # expiry is not proof of death and a slow author must not be nagged. A step whose bound agent
                # looks gone would otherwise keep the run active forever, so name it once per stuck episode
                # (stuck blocked_key) when no human-gated blocker is present; the coordinator can observe the
                # host, wait, wake the same agent or archive, and the next Stop passes.
                any(not e.get("acknowledged") for e in stuck_steps)
                and run["status"] == "active"
                and not stop_hook_active
                and binding.get("last_stop_blocked_key") != blocked_key
                and not has_pending_controls
                and not effective_paused_workers
                and not native.get("needs_reconciliation_count")
                and not native.get("needs_clarification")
                and not any(s["state"] in {"needs_decision", "reconciliation_required"} for s in wf["steps"])
            ):
                should_block = True
                stop_reason = self._stuck_stop_reason(
                    run_id, [e for e in stuck_steps if not e.get("acknowledged")]
                )

        return {
            "bound": True,
            "run_id": run_id,
            "project_root": binding["project_root"],
            "resume_context": resume_text,
            "should_block_stop": should_block,
            "stop_reason": stop_reason,
            "blocked_key": blocked_key,
            "progress_classification": p_cls,
            "run_status": run["status"],
            "awaiting_closeout": awaiting_closeout,
            "final_integration_pending": final_pending,
            "stale_evidence": stale_evidence,
            "stuck_steps": stuck_steps,
            "stale_check": verdict.check,
            "stale_check_complete": verdict.check in COMPLETE_CHECKS,
            "stale_check_age_sec": verdict.age_sec,
            "hook_elapsed_ms": round((time.monotonic() - started) * 1000.0, 3),
        }

    @staticmethod
    def _closeout_ready(steps: list[dict[str, Any]], uncovered: list[Any], run: dict[str, Any]) -> bool:
        """Every step done or only awaiting completion, every criterion covered, run active (stale-scan gate)."""
        active_steps = [s for s in steps if not is_superseded_step(s)]
        return (
            bool(active_steps)
            and all(s["state"] in {"done", "integrated_review"} for s in active_steps)
            and not uncovered
            and run["status"] == "active"
        )

    def _closeout_due(self, run_id: str) -> bool:
        """Background-scan gate: the same condition the hook uses before it asks the stale monitor."""
        try:
            projection = self.board.hook_projection(run_id)
        except NotFoundError:
            return False
        return self._closeout_ready(
            projection["workflow"]["steps"],
            projection["plan_readiness"]["uncovered_criteria"],
            projection["run"],
        )

    @staticmethod
    def _hook_projection_view(status: dict[str, Any]) -> dict[str, Any]:
        """The fields _session_run_hook_result reads, normalised for projection/board_status comparison."""
        step_fields = ("id", "step_key", "state", "attempt", "revision", "owner", "verifier", "workspace_id",
                       "owner_agent_id", "verifier_agent_id", "created_at")
        hook_keys = (
            "state_entered_at", "owner_last_dispatch_at", "native_observations", "findings",
            "integrated_generation", "integrated_reuse",
        )
        steps = []
        for s in status["workflow"]["steps"]:
            cp = s.get("checkpoint")
            if isinstance(cp, dict):
                cp_view = {k: cp[k] for k in hook_keys if k in cp}
                if "findings" in cp_view and isinstance(cp_view["findings"], list):
                    cp_view["findings"] = [_compact_finding_item(f) for f in cp_view["findings"]]
            else:
                cp_view = cp
            steps.append({
                **{k: s.get(k) for k in step_fields},
                "checkpoint": cp_view,
            })
        native = status["native_actions"]
        progress = dict(status["progress_status"])
        progress.pop("plan_readiness", None)
        pkt = status.get("latest_task_packet")
        return {
            "steps": steps,
            "verifications": [(v["id"], v["verdict"]) for v in status["workflow"].get("verifications", [])],
            "uncovered_criteria": list((status.get("plan_readiness") or {}).get("uncovered_criteria") or []),
            "progress_status": progress,
            "latest_seq": status["latest_seq"],
            "packet_version": pkt["version"] if pkt else None,
            "native": {
                "next_actions": native.get("next_actions"),
                **{k: v for k, v in native.items() if k.startswith("needs_")},
            },
            "workers": [(w["name"], w["status"], w.get("agent_id"), w.get("is_stalled"))
                        for w in status.get("workers", [])],
            "control_requests": [c["status"] for c in status.get("control_requests", [])],
        }

    def _assert_hook_projection_matches(self, run_id: str, projection: dict[str, Any]) -> None:
        """TRI_ORCH_HOOK_PROJECTION_CHECK=1: the projection must equal board_status(compact) where the hook reads."""
        try:
            # Same "now" as the projection, so stall flags and heartbeat-expiry blockers are comparable.
            full = self.board.board_status(run_id, compact=True, now=projection["computed_at"])
        except (TypeError, ValueError, AttributeError):
            # board_status raises on any undecodable / non-object step JSON (even a done step); the projection only
            # decodes what the hook needs, so such a run is expected to differ.
            if any(not isinstance(s.get("checkpoint"), dict) or s.get("criteria") is None
                   or s.get("dependencies") is None for s in projection["workflow"]["steps"]):
                return
            raise
        mine = self._hook_projection_view(projection)
        theirs = self._hook_projection_view(full)
        for key, value in mine.items():
            if value != theirs[key]:
                raise AssertionError(f"hook_projection mismatch for {run_id} in {key}: {value!r} != {theirs[key]!r}")
