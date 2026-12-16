"""SQLite (WAL) state engine, schema migrations, and CRUD helpers for tri-orchestrator."""

from __future__ import annotations

import json
import os
import posixpath
import re
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator import codex_bridge
from orchestrator import manifest_store as _ms
from orchestrator.config import Settings, get_settings
from orchestrator.manifest_store import ManifestStore

if TYPE_CHECKING:
    from orchestrator.workflow import WorkflowService

SCHEMA_VERSION = 11

TASK_NAME_RE = re.compile(r"^[a-z0-9_-]{1,48}$")
PENDING_AGENT_PATH_RE = re.compile(r"^/root/[a-z0-9_-]{1,48}$")

VALID_RUN_MODES = frozenset({"boost", "teamwork", "swarm"})
VALID_RUN_STATUSES = frozenset({"active", "completed", "failed", "archived"})
ENDED_RUN_STATUSES = frozenset({"completed", "failed", "archived"})
_RUN_STATUS_ZH = {"completed": "已完成", "failed": "已失败", "archived": "已归档"}  # web console labels
VALID_WORKER_ROLES = frozenset(
    {"interviewer", "planner", "investigator", "coder", "verifier", "swarm_worker"}
)
VALID_WORKER_STATUSES = frozenset({"waiting", "working", "stopped", "killed"})
# Default stall threshold = TRI_ORCH_STALL_SEC x role multiplier (explicit stall_threshold_sec wins).
# Verifiers run whole test suites and authors run long builds between tool calls.
ROLE_STALL_MULTIPLIER = {"verifier": 3, "coder": 2, "swarm_worker": 2}


def default_stall_threshold(stall_sec: float, role: str) -> int:
    return int(stall_sec) * ROLE_STALL_MULTIPLIER.get(role, 1)
VALID_MSG_TYPES = frozenset({"info", "handoff", "diff", "test", "alert", "human"})
VALID_WORKSPACE_MODES = frozenset({"git_clone", "snapshot"})
VALID_WORKSPACE_STATUSES = frozenset(
    {"active", "verified", "merged", "cleaned", "conflict"}
)


class NotFoundError(LookupError):
    """Raised when a referenced project, run, worker, workspace, or packet does not exist."""


class SchemaUpgradeRequired(RuntimeError):
    """An existing runtime database must be upgraded offline."""


def runtime_schema_version(db_path: Path) -> int | None:
    """Stored schema version, or None for a missing/empty database file."""
    if not db_path.exists():
        return None
    try:
        with codex_bridge.readonly_snapshot(db_path) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not tables:
                return None
            return int(conn.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()[0]) \
                if "schema_migrations" in tables else 0
    except (OSError, sqlite3.Error) as exc:
        raise RuntimeError(f"Unable to read runtime schema: {db_path}") from exc


def require_runtime_schema(db_path: Path, *, auto_upgrade_from: frozenset[int] = frozenset()) -> str | None:
    """Refuse a newer schema, and an older one unless listed in ``auto_upgrade_from`` (then return 'auto')."""
    version = runtime_schema_version(db_path)
    if version is None:
        return None
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"Database schema {version} is newer than supported {SCHEMA_VERSION}")
    if version < SCHEMA_VERSION:
        if version in auto_upgrade_from:
            return "auto"
        raise SchemaUpgradeRequired(
            f"Database schema {version} requires offline upgrade to {SCHEMA_VERSION}; use scripts/upgrade.py"
        )
    return None


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


_clean_opt_str = codex_bridge._clean_opt_str


def _json_dumps(value: Any, default_empty: str) -> str:
    if value is None:
        return default_empty
    if isinstance(value, str):
        # Validate JSON if caller already serialized it.
        json.loads(value)
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


INTEGRATION_GATE_KEY = "integration_gate"
DEFAULT_INTEGRATION_GATE = "run_final"
PACKET_CONTRACTS_KEY = "packet_contracts"
VALID_TASK_PACKET_STATUSES = frozenset({"frozen", "draft_review", "active", "draft"})
_PROTECTED_RUN_METADATA_KEYS = (PACKET_CONTRACTS_KEY, "boost_bakeoff")


def _with_integration_gate(metadata: dict[str, Any] | str | None) -> dict[str, Any]:
    """New runs default to the run-level final integration gate; an explicit value must be a known gate."""
    if metadata is None:
        metadata = {}
    meta = json.loads(metadata) if isinstance(metadata, str) else metadata
    if not isinstance(meta, dict):
        raise ValueError("Run metadata must be a JSON object")
    gate = meta.get(INTEGRATION_GATE_KEY, DEFAULT_INTEGRATION_GATE)
    if gate not in ("run_final", "per_step"):
        raise ValueError(f"Invalid {INTEGRATION_GATE_KEY} {gate!r}; expected 'run_final' or 'per_step'")
    return {**meta, INTEGRATION_GATE_KEY: gate}


def _keep_integration_gate(metadata: dict[str, Any] | str, existing_json: str | None) -> dict[str, Any]:
    """The gate is frozen at run creation: a metadata update keeps it and cannot change it."""
    existing = _json_loads(existing_json, {})
    meta = json.loads(metadata) if isinstance(metadata, str) else metadata
    if not isinstance(meta, dict):
        raise ValueError("Run metadata must be a JSON object")
    old = existing.get(INTEGRATION_GATE_KEY) if isinstance(existing, dict) else None
    new = meta.get(INTEGRATION_GATE_KEY, old)
    if new != old:
        raise ValueError(f"{INTEGRATION_GATE_KEY} is frozen when the run is created")
    merged = dict(meta)
    if isinstance(existing, dict):
        for key in _PROTECTED_RUN_METADATA_KEYS:
            if key in existing and key not in merged:
                merged[key] = existing[key]
    if old is None:
        return merged
    merged[INTEGRATION_GATE_KEY] = old
    return merged


def _json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return fallback


def _manifest_audit_enabled() -> bool:
    return os.environ.get("TRI_ORCH_MANIFEST_AUDIT", "").strip() == "1"


def _audit_inline_manifest(text: Any, kind: Any) -> int:
    """SQL function for the test-time audit triggers: 1 when a whitelisted path holds a large inline manifest."""
    if not _manifest_audit_enabled() or not isinstance(text, str) or kind not in _ms.MANIFEST_PATHS:
        return 0
    if len(text) < _ms.INLINE_THRESHOLD_BYTES and len(text.encode("utf-8")) < _ms.INLINE_THRESHOLD_BYTES:
        return 0
    try:
        value = json.loads(text)
    except ValueError:
        return 0
    return 1 if _ms.inline_leaves(kind, value) else 0


_AUDIT_TARGETS = (
    ("workflow_steps", "checkpoint_json", "checkpoint"),
    ("workflow_artifacts", "descriptor_json", "descriptor"),
    ("workspaces", "snapshot_manifest_json", "workspace"),
)


def _install_manifest_audit(conn: sqlite3.Connection) -> None:
    """TEMP triggers (this connection only) rejecting new inline whole-tree manifests (TRI_ORCH_MANIFEST_AUDIT=1)."""
    existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, column, kind in _AUDIT_TARGETS:
        if table not in existing:
            continue
        for event, when in (("INSERT", "INSERT"), ("UPDATE", f"UPDATE OF {column}")):
            conn.execute(
                f"CREATE TEMP TRIGGER IF NOT EXISTS tri_manifest_audit_{table}_{event.lower()} "
                f"BEFORE {when} ON main.{table} "
                f"WHEN tri_inline_manifest(NEW.{column}, '{kind}') "
                f"BEGIN SELECT RAISE(ABORT, 'tri-orchestrator manifest audit: inline manifest written to "
                f"{table}.{column}'); END"
            )


def _is_port_bindable(port: int, host: str = "127.0.0.1") -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # On Windows SO_EXCLUSIVEADDRUSE prevents binding over another listener.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def classify_project_kind(root_path: str | Path, *, legacy_fixture_layout: bool = False) -> str:
    """Classify project paths without changing the stored path."""
    path = posixpath.normpath(str(root_path).replace("\\", "/")).casefold()
    parts = tuple(path.split("/"))
    if any(parts[i:i + 2] == (".codex", "backups") for i in range(len(parts))):
        return "temp"
    # Keep schema-8 migration behavior without labeling new projects by our test layout.
    if legacy_fixture_layout and any(parts[i:i + 2] == ("docs", "verification")
           and any(part in {"fixture", "fixture-project"} for part in parts[i + 2:])
           for i in range(len(parts))):
        return "fixture"
    if any(parts[i:i + 3] == ("appdata", "local", "temp")
           or parts[i:i + 2] == ("windows", "temp") for i in range(len(parts))):
        return "temp"
    temp_root = posixpath.normpath(tempfile.gettempdir().replace("\\", "/")).casefold()
    return "temp" if path == temp_root or path.startswith(temp_root.rstrip("/") + "/") else "workspace"


def _independent_git(path: Path, recorded_git: bool) -> bool:
    try:
        (path / ".git").stat()
        return True
    except FileNotFoundError:
        return recorded_git and not path.is_dir()
    except OSError:
        return recorded_git


def _project_path(value: str) -> Path:
    return Path(os.path.abspath(codex_bridge._strip_win_extended_prefix(value)))


def _refresh_canonical_projects(
    conn: sqlite3.Connection, subtree: Path | None = None, *, codex_roots: frozenset[Path] = frozenset(),
) -> None:
    projects = [(_project_path(r["root_path"]), r) for r in conn.execute(
        "SELECT id, root_path, is_git, canonical_project_id, codex_project_id FROM projects ORDER BY rowid ASC"
    )]
    roots: dict[Path, str] = {}
    for path, project in sorted(projects, key=lambda entry: len(entry[0].parts)):
        canonical_id = project["canonical_project_id"]
        if subtree is None or path.is_relative_to(subtree):
            canonical_id = next((roots[parent] for parent in path.parents if parent in roots), None)
            saved_root = not codex_roots and project["codex_project_id"] and not project["canonical_project_id"]
            if canonical_id and (path in codex_roots or saved_root or _independent_git(path, bool(project["is_git"]))):
                canonical_id = None
            if project["canonical_project_id"] != canonical_id:
                conn.execute("UPDATE projects SET canonical_project_id = ? WHERE id = ?",
                             (canonical_id, project["id"]))
        roots.setdefault(path, canonical_id or project["id"])


def _reconcile_codex_projects(conn: sqlite3.Connection, catalog: list) -> None:
    existing = {_project_path(row["root_path"]): row for row in conn.execute("SELECT * FROM projects")}
    roots = {_project_path(item["root_path"]): item for item in catalog}
    for path, row in existing.items():
        if path in roots or _independent_git(path, bool(row["is_git"])):
            continue
        parent = next((p for p in path.parents if p in roots or p in existing), None)
        if parent is None or parent not in roots or parent in existing:
            continue
        item = roots[parent]
        conn.execute("""
            INSERT OR IGNORE INTO projects
                (id, root_path, name, is_git, created_at, codex_project_id, codex_project_name, project_kind)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'workspace')
        """, (_new_id("proj"), str(parent), item["name"], int((parent / ".git").exists()),
              time.time(), item["project_id"], item["name"]))
    _refresh_canonical_projects(conn, codex_roots=frozenset(roots))


def resolve_execution_root(execution_root: str, project_root: str | Path) -> str:
    if not execution_root:
        return ""
    root = Path(project_root).resolve(strict=False)
    execution = Path(execution_root).resolve(strict=False)
    if not execution.is_relative_to(root):
        raise ValueError("execution_root must be within the registered project_root")
    return str(execution)


def _project_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "root_path": row["root_path"],
        "name": row["name"],
        "is_git": bool(row["is_git"]),
        "created_at": row["created_at"],
        "codex_project_id": row["codex_project_id"],
        "codex_project_name": row["codex_project_name"],
        "project_kind": row["project_kind"],
        "canonical_project_id": row["canonical_project_id"],
    }


def _run_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "mode": row["mode"],
        "title": row["title"],
        "status": row["status"],
        "metadata": _json_loads(row["metadata_json"], {}),
        "metadata_json": row["metadata_json"],
        "workflow_version": row["workflow_version"],
        "session_id": row["session_id"],
        "turn_id": row["turn_id"],
        "session_seq": row["session_seq"],
        "trigger_prompt": row["trigger_prompt"],
        "execution_root": row["execution_root"],
        "trigger_model": row["trigger_model"],
        "trigger_reasoning_effort": row["trigger_reasoning_effort"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _normalize_task_packet_status(status: str | None) -> str:
    if status is None:
        return "frozen"
    if not isinstance(status, str) or not status.strip() or "\0" in status:
        raise ValueError("Task packet status must be a non-empty string")
    clean = status.strip()
    if clean not in VALID_TASK_PACKET_STATUSES:
        raise ValueError(
            f"Invalid task packet status {status!r}; expected 'draft_review' or 'frozen'"
        )
    return "frozen" if clean == "active" else clean


def _normalize_contract_str_list(values: list[str] | None, field_name: str) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise ValueError(f"{field_name} must be a list of strings")
    result: list[str] = []
    for index, item in enumerate(values):
        if not isinstance(item, str) or not item.strip() or "\0" in item:
            raise ValueError(f"{field_name}[{index}] must be a non-empty string")
        result.append(item.strip())
    return result


def _normalize_interface_contracts(
    contracts: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if contracts is None:
        return []
    if not isinstance(contracts, list):
        raise ValueError("interface_contracts must be a list of objects")
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(contracts):
        if not isinstance(raw, Mapping):
            raise ValueError(f"interface_contracts[{index}] must be an object")
        entry = dict(raw)
        raw_id = entry.get("id")
        if raw_id is None:
            cid = f"contract_{index + 1}"
        else:
            if not isinstance(raw_id, str) or not raw_id.strip() or "\0" in raw_id:
                raise ValueError(
                    f"interface_contracts[{index}].id must be a non-empty string"
                )
            cid = raw_id.strip()
        if cid in seen_ids:
            raise ValueError(f"Duplicate interface_contracts id: {cid!r}")
        seen_ids.add(cid)
        entry["id"] = cid
        for str_key in ("kind", "title", "signature", "producer_step_key", "verify_hint"):
            if str_key in entry and entry[str_key] is not None:
                val = entry[str_key]
                if not isinstance(val, str) or "\0" in val:
                    raise ValueError(
                        f"interface_contracts[{index}].{str_key} must be a string"
                    )
                entry[str_key] = val.strip()
        entry["consumer_step_keys"] = _normalize_contract_str_list(
            entry.get("consumer_step_keys"),
            f"interface_contracts[{index}].consumer_step_keys",
        )
        entry["contract_files"] = _normalize_contract_str_list(
            entry.get("contract_files"),
            f"interface_contracts[{index}].contract_files",
        )
        normalized.append(entry)
    return normalized


def extract_packet_contract(
    run_metadata: Mapping[str, Any] | str | None,
    version: int,
    *,
    fallback_status: str | None = None,
) -> dict[str, Any]:
    """Extract structured packet contract fields for ``version`` from ``runs.metadata_json``."""
    if isinstance(run_metadata, str):
        meta_obj = _json_loads(run_metadata, {})
    elif isinstance(run_metadata, Mapping):
        meta_obj = run_metadata
    else:
        meta_obj = {}
    default_status = (
        "frozen"
        if fallback_status in (None, "", "active")
        else str(fallback_status)
    )
    contracts_map = (
        meta_obj.get(PACKET_CONTRACTS_KEY)
        if isinstance(meta_obj, Mapping)
        else None
    )
    raw_entry = (
        contracts_map.get(str(int(version)))
        if isinstance(contracts_map, Mapping)
        else None
    )
    if not isinstance(raw_entry, Mapping):
        return {
            "status": default_status,
            "locked_decisions": [],
            "non_goals": [],
            "shared_readonly_paths": [],
            "interface_contracts": [],
        }
    raw_status = raw_entry.get("status")
    resolved_status = (
        ("frozen" if raw_status in (None, "", "active") else str(raw_status))
        if raw_status is not None
        else default_status
    )
    raw_ld = raw_entry.get("locked_decisions")
    raw_ng = raw_entry.get("non_goals")
    raw_ro = raw_entry.get("shared_readonly_paths")
    raw_ic = raw_entry.get("interface_contracts")
    return {
        "status": resolved_status,
        "locked_decisions": list(raw_ld) if isinstance(raw_ld, list) else [],
        "non_goals": list(raw_ng) if isinstance(raw_ng, list) else [],
        "shared_readonly_paths": list(raw_ro) if isinstance(raw_ro, list) else [],
        "interface_contracts": (
            [dict(item) if isinstance(item, Mapping) else item for item in raw_ic]
            if isinstance(raw_ic, list)
            else []
        ),
    }


def _task_packet_from_row(
    row: sqlite3.Row | Mapping[str, Any],
    run_metadata: Mapping[str, Any] | str | None = None,
) -> dict[str, Any]:
    keys = row.keys()
    effective_meta = (
        run_metadata
        if run_metadata is not None
        else (row["run_metadata_json"] if "run_metadata_json" in keys else None)
    )
    contract = extract_packet_contract(
        effective_meta,
        int(row["version"]),
        fallback_status=row["status"],
    )
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "version": row["version"],
        "title": row["title"],
        "goal": row["goal"],
        "file_ownership": _json_loads(row["file_ownership_json"], {}),
        "file_ownership_json": row["file_ownership_json"],
        "acceptance_criteria": _json_loads(row["acceptance_criteria_json"], []),
        "acceptance_criteria_json": row["acceptance_criteria_json"],
        "locked_decisions": contract["locked_decisions"],
        "non_goals": contract["non_goals"],
        "shared_readonly_paths": contract["shared_readonly_paths"],
        "interface_contracts": contract["interface_contracts"],
        "status": contract["status"],
        "created_at": row["created_at"],
    }


def _worker_from_row(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "name": row["name"],
        "role": row["role"],
        "agent_id": row["agent_id"],
        "pending_agent_path": row["pending_agent_path"] if "pending_agent_path" in keys else None,
        "codex_thread_id": row["codex_thread_id"],
        "model": row["model"],
        "reasoning_effort": row["reasoning_effort"],
        "model_provider": row["model_provider"],
        "status": row["status"],
        "workspace_id": row["workspace_id"],
        "current_task": row["current_task"],
        "last_heartbeat_at": row["last_heartbeat_at"],
        "stall_threshold_sec": row["stall_threshold_sec"],
        "stalled_alerted": bool(row["stalled_alerted"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "effort_plan": _json_or_none(row["effort_plan_json"]) if "effort_plan_json" in keys else None,
        "effort_observation": (
            _json_or_none(row["effort_observation_json"]) if "effort_observation_json" in keys else None
        ),
    }


def _json_or_none(raw: Any) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


EFFORT_SOURCES = frozenset({
    "explicit", "role_override", "agents_default", "model_default", "session_inheritance", "unknown",
})
EFFORT_PLAN_SOURCES = frozenset(EFFORT_SOURCES - {"explicit"})
EFFORT_EVIDENCE_KINDS = frozenset({"first_turn", "catalog_snapshot", "spawn_result"})
_EFFORT_PLAN_KEYS = frozenset({"target_effort", "selection_reason", "planned_source", "override_unavailable_reason"})
_EFFORT_OBSERVATION_KEYS = frozenset({"observed_effort", "observed_source", "evidence_ref", "evidence_kind", "codex_thread_id"})


def _short_label(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 32:
        raise ValueError(f"{field} must be a nonblank string of at most 32 characters")
    return value.strip()


def normalize_effort_plan(plan: Any) -> dict[str, Any]:
    """Validate an audit-only effort plan (coordinator explicit selection is forbidden; never a gate)."""
    if not isinstance(plan, dict):
        raise ValueError("effort_plan must be an object")
    unknown = set(plan) - _EFFORT_PLAN_KEYS
    if unknown:
        raise ValueError(f"Unknown effort_plan keys: {sorted(unknown)}")
    result: dict[str, Any] = {"target_effort": _short_label(plan.get("target_effort"), "target_effort")}
    reason = plan.get("selection_reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("effort_plan.selection_reason must be a nonblank string")
    result["selection_reason"] = reason.strip()
    source = plan.get("planned_source")
    if source == "explicit":
        raise ValueError(
            "Coordinator-selected reasoning effort (planned_source='explicit') is forbidden; "
            "omit model and reasoning_effort on spawn_agent so subagents inherit the parent session"
        )
    if source not in EFFORT_PLAN_SOURCES:
        raise ValueError(f"effort_plan.planned_source must be one of {sorted(EFFORT_PLAN_SOURCES)}")
    result["planned_source"] = source
    override = plan.get("override_unavailable_reason")
    if override is not None:
        if not isinstance(override, str) or not override.strip():
            raise ValueError("effort_plan.override_unavailable_reason must be a nonblank string when given")
        result["override_unavailable_reason"] = override.strip()
    result["recorded_at"] = time.time()
    return result


def normalize_effort_observation(observation: Any) -> dict[str, Any]:
    """Validate an independent effort observation; use 'unverified' when first-turn evidence is missing."""
    if not isinstance(observation, dict):
        raise ValueError("observed_effort must be an object")
    unknown = set(observation) - _EFFORT_OBSERVATION_KEYS
    if unknown:
        raise ValueError(f"Unknown observed_effort keys: {sorted(unknown)}")
    effort = _short_label(observation.get("observed_effort"), "observed_effort")
    source = observation.get("observed_source", "unknown")
    if source not in EFFORT_SOURCES:
        raise ValueError(f"observed_effort.observed_source must be one of {sorted(EFFORT_SOURCES)}")
    result: dict[str, Any] = {"observed_effort": effort, "observed_source": source}
    ref = observation.get("evidence_ref")
    if effort != "unverified" and (not isinstance(ref, str) or not ref.strip()):
        raise ValueError("observed_effort.evidence_ref is required unless observed_effort is 'unverified'")
    if isinstance(ref, str) and ref.strip():
        result["evidence_ref"] = ref.strip()
    kind = observation.get("evidence_kind")
    if kind is not None:
        if kind not in EFFORT_EVIDENCE_KINDS:
            raise ValueError(f"observed_effort.evidence_kind must be one of {sorted(EFFORT_EVIDENCE_KINDS)}")
        result["evidence_kind"] = kind
    thread = observation.get("codex_thread_id")
    if thread is not None:
        if not isinstance(thread, str) or not thread.strip():
            raise ValueError("observed_effort.codex_thread_id must be a nonblank string when given")
        result["codex_thread_id"] = thread.strip()
    result["recorded_at"] = time.time()
    return result


def _worker_subagent_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "run_id": row["run_id"],
        "thread_id": row["thread_id"],
        "parent_worker_id": row["parent_worker_id"],
        "parent_thread_id": row["parent_thread_id"],
        "depth": int(row["depth"]),
        "agent_path": row["agent_path"],
        "agent_role": row["agent_role"],
        "agent_nickname": row["agent_nickname"],
        "model": row["model"],
        "reasoning_effort": row["reasoning_effort"],
        "model_provider": row["model_provider"],
        "edge_status": row["edge_status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _board_message_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "seq": row["seq"],
        "run_id": row["run_id"],
        "channel": row["channel"],
        "sender": row["sender"],
        "sender_role": row["sender_role"],
        "mentions": _json_loads(row["mentions_json"], []),
        "mentions_json": row["mentions_json"],
        "msg_type": row["msg_type"],
        "summary": row["summary"],
        "body_md": row["body_md"],
        "created_at": row["created_at"],
    }


def _workspace_from_row(
    row: sqlite3.Row, store: ManifestStore | None = None, *, expand_files: bool = True
) -> dict[str, Any]:
    manifest = _json_loads(row["snapshot_manifest_json"], {})
    if isinstance(manifest, dict):
        if not expand_files:
            manifest.pop("files", None)
            manifest.pop("diff_archive", None)
        elif store is not None:
            manifest = store.expand("workspace", manifest)
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "worker_name": row["worker_name"],
        "path": row["path"],
        "branch_name": row["branch_name"],
        "base_commit": row["base_commit"],
        "merged_commit": row["merged_commit"],
        "merged_target_commit": row["merged_target_commit"],
        "mode": row["mode"],
        "assigned_port": row["assigned_port"],
        "status": row["status"],
        "snapshot_manifest": manifest,
        "snapshot_manifest_json": row["snapshot_manifest_json"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


_SESSION_BINDINGS_SQL = """
CREATE TABLE IF NOT EXISTS session_run_bindings (
    session_id TEXT,
    run_id TEXT NOT NULL,
    project_root TEXT NOT NULL,
    last_stop_blocked_key TEXT,
    updated_at REAL NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (session_id, run_id)
)
"""
_SESSION_BINDINGS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_session_run_bindings_run
    ON session_run_bindings (run_id, updated_at DESC)
"""

_WORKER_SUBAGENTS_SQL = """
CREATE TABLE IF NOT EXISTS worker_subagents (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL,
    parent_worker_id TEXT REFERENCES workers(id) ON DELETE CASCADE,
    parent_thread_id TEXT NOT NULL,
    depth INTEGER NOT NULL DEFAULT 2,
    agent_path TEXT NOT NULL DEFAULT '',
    agent_role TEXT,
    agent_nickname TEXT,
    model TEXT,
    reasoning_effort TEXT,
    model_provider TEXT,
    edge_status TEXT,
    created_at REAL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (run_id, thread_id)
)
"""
_WORKER_SUBAGENTS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_worker_subagents_run_parent
    ON worker_subagents (run_id, parent_worker_id, depth, created_at)
"""

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    root_path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    is_git INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    codex_project_id TEXT,
    codex_project_name TEXT,
    project_kind TEXT NOT NULL DEFAULT 'workspace' CHECK (project_kind IN ('workspace', 'fixture', 'temp')),
    canonical_project_id TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK (mode IN ('boost', 'teamwork', 'swarm')),
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'failed', 'archived')),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    session_id TEXT,
    turn_id TEXT,
    session_seq INTEGER NOT NULL DEFAULT 0,
    trigger_prompt TEXT NOT NULL DEFAULT '',
    execution_root TEXT NOT NULL DEFAULT '',
    trigger_model TEXT,
    trigger_reasoning_effort TEXT
);

CREATE TABLE IF NOT EXISTS task_packets (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    file_ownership_json TEXT NOT NULL DEFAULT '{}',
    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    UNIQUE (run_id, version)
);

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    worker_name TEXT NOT NULL,
    path TEXT NOT NULL,
    branch_name TEXT,
    base_commit TEXT,
    merged_commit TEXT,
    merged_target_commit TEXT,
    mode TEXT NOT NULL CHECK (mode IN ('git_clone', 'snapshot')),
    assigned_port INTEGER,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'verified', 'merged', 'cleaned', 'conflict')),
    snapshot_manifest_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS workers (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('interviewer', 'planner', 'investigator', 'coder', 'verifier', 'swarm_worker')),
    agent_id TEXT,
    pending_agent_path TEXT,
    codex_thread_id TEXT,
    model TEXT,
    reasoning_effort TEXT,
    model_provider TEXT,
    status TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'working', 'stopped', 'killed')),
    workspace_id TEXT,
    current_task TEXT NOT NULL DEFAULT '',
    last_heartbeat_at REAL NOT NULL,
    stall_threshold_sec INTEGER NOT NULL DEFAULT 300,
    stalled_alerted INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    effort_plan_json TEXT,
    effort_observation_json TEXT,
    UNIQUE (run_id, name)
);

""" + _SESSION_BINDINGS_SQL + ";\n" + _WORKER_SUBAGENTS_SQL + """;

CREATE TABLE IF NOT EXISTS session_turns (
    session_id TEXT NOT NULL,
    turn_id TEXT NOT NULL,
    cwd TEXT NOT NULL,
    prompt_preview TEXT NOT NULL,
    active_run_id TEXT,
    model TEXT,
    reasoning_effort TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (session_id, turn_id)
);
CREATE INDEX IF NOT EXISTS idx_session_turns_session_updated
    ON session_turns (session_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS board_messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    channel TEXT NOT NULL DEFAULT 'main',
    sender TEXT NOT NULL,
    sender_role TEXT NOT NULL DEFAULT '',
    mentions_json TEXT NOT NULL DEFAULT '[]',
    msg_type TEXT NOT NULL DEFAULT 'info' CHECK (msg_type IN ('info', 'handoff', 'diff', 'test', 'alert', 'human')),
    summary TEXT NOT NULL DEFAULT '',
    body_md TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS read_cursors (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    reader_name TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'main',
    last_seq INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (run_id, reader_name, channel)
);

CREATE INDEX IF NOT EXISTS idx_runs_project_updated
    ON runs (project_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_task_packets_run_version
    ON task_packets (run_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_workspaces_run_worker
    ON workspaces (run_id, worker_name);
CREATE INDEX IF NOT EXISTS idx_workspaces_port_status
    ON workspaces (assigned_port, status);
CREATE INDEX IF NOT EXISTS idx_workers_run_status
    ON workers (run_id, status);
CREATE INDEX IF NOT EXISTS idx_workers_heartbeat
    ON workers (status, stalled_alerted, last_heartbeat_at);
CREATE INDEX IF NOT EXISTS idx_board_messages_run_seq
    ON board_messages (run_id, seq);
CREATE INDEX IF NOT EXISTS idx_board_messages_run_channel_seq
    ON board_messages (run_id, channel, seq);
""" + _SESSION_BINDINGS_INDEX_SQL + ";\n" + _WORKER_SUBAGENTS_INDEX_SQL + ";"


def _add_missing_columns(
    conn: sqlite3.Connection,
    table_additions: Iterable[tuple[str, dict[str, str]]],
) -> None:
    for table, additions in table_additions:
        columns = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in additions.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def _migrate_session_metadata(conn: sqlite3.Connection, version: int) -> None:
    _add_missing_columns(
        conn,
        (
            ("projects", {
                "codex_project_id": "TEXT",
                "codex_project_name": "TEXT",
                "project_kind": "TEXT NOT NULL DEFAULT 'workspace' CHECK (project_kind IN ('workspace', 'fixture', 'temp'))",
                "canonical_project_id": "TEXT",
            }),
            ("runs", {
                "session_id": "TEXT",
                "turn_id": "TEXT",
                "session_seq": "INTEGER NOT NULL DEFAULT 0",
                "trigger_prompt": "TEXT NOT NULL DEFAULT ''",
                "execution_root": "TEXT NOT NULL DEFAULT ''",
            }),
        ),
    )

    bindings = {r["name"]: r["pk"] for r in conn.execute("PRAGMA table_info(session_run_bindings)")}
    if bindings["run_id"] != 2:
        conn.execute("ALTER TABLE session_run_bindings RENAME TO session_run_bindings_v8")
        conn.execute(_SESSION_BINDINGS_SQL)
        # The offline upgrade gate hashes the exact old column values in rowid order.
        conn.execute("""
            INSERT INTO session_run_bindings
                (rowid, session_id, run_id, project_root, last_stop_blocked_key, updated_at)
            SELECT rowid, session_id, run_id, project_root, last_stop_blocked_key, updated_at
            FROM session_run_bindings_v8 ORDER BY rowid ASC
        """)
        conn.execute("DROP TABLE session_run_bindings_v8")
        conn.execute(_SESSION_BINDINGS_INDEX_SQL)
    elif "is_primary" not in bindings:
        conn.execute("ALTER TABLE session_run_bindings ADD COLUMN is_primary INTEGER NOT NULL DEFAULT 1")

    if version < 9:
        conn.executemany(
            "UPDATE projects SET project_kind = ? WHERE id = ?",
            [(classify_project_kind(r["root_path"], legacy_fixture_layout=True), r["id"])
             for r in conn.execute("SELECT id, root_path FROM projects")],
        )
        _reconcile_codex_projects(conn, codex_bridge.list_codex_projects())
        conn.execute("""
            UPDATE runs SET session_id = (
                SELECT b.session_id FROM session_run_bindings AS b
                WHERE b.run_id = runs.id AND b.session_id <> ''
                ORDER BY b.updated_at DESC, b.rowid DESC LIMIT 1
            )
            WHERE (session_id IS NULL OR session_id = '') AND EXISTS (
                SELECT 1 FROM session_run_bindings AS b WHERE b.run_id = runs.id AND b.session_id <> ''
            )
        """)
        conn.execute("UPDATE runs SET session_seq = 1 WHERE session_id <> '' AND session_seq = 0")


def _migrate_model_metadata(conn: sqlite3.Connection) -> None:
    """Idempotently add Schema 10 model metadata columns and worker_subagents table."""
    _add_missing_columns(
        conn,
        (
            ("runs", {
                "trigger_model": "TEXT",
                "trigger_reasoning_effort": "TEXT",
            }),
            ("session_turns", {
                "model": "TEXT",
                "reasoning_effort": "TEXT",
            }),
            ("workers", {
                "codex_thread_id": "TEXT",
                "model": "TEXT",
                "reasoning_effort": "TEXT",
                "model_provider": "TEXT",
                # v0.6.11: structured per-task reasoning-effort plan and independent observation.
                "effort_plan_json": "TEXT",
                "effort_observation_json": "TEXT",
            }),
        ),
    )
    conn.execute(_WORKER_SUBAGENTS_SQL)
    conn.execute(_WORKER_SUBAGENTS_INDEX_SQL)


class Database:
    """Thread-safe SQLite WAL state store with explicit BEGIN IMMEDIATE write locking."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        settings: Settings | None = None,
        init_schema: bool = True,
    ) -> None:
        resolved_settings = settings or get_settings()
        target_path = db_path if db_path is not None else resolved_settings.db_path
        self.db_path: Path = Path(target_path)
        self.settings: Settings = resolved_settings
        self._is_memory = str(target_path) == ":memory:"
        if not self._is_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        # In-process RLock serializes write transactions and avoids SQLite read->write lock upgrades.
        self._write_lock = threading.RLock()
        self._pool_lock = threading.Lock()
        self._local = threading.local()
        self._conns_by_tid: dict[int, sqlite3.Connection] = {}
        self._closed = False
        self.manifests = ManifestStore(self)

        if init_schema:
            try:
                self.migrate()
            except BaseException:
                self.close()
                raise

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> Database:
        cfg = settings or get_settings()
        return cls(cfg.db_path, settings=cfg)

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            ":memory:" if self._is_memory else str(self.db_path),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        # Always configure busy_timeout before other pragmas so concurrent opens wait cleanly.
        conn.execute("PRAGMA busy_timeout=5000;")
        if not self._is_memory:
            for attempt in range(5):
                try:
                    mode = str(
                        conn.execute("PRAGMA journal_mode;").fetchone()[0]
                    ).lower()
                    if mode != "wal":
                        conn.execute("PRAGMA journal_mode=WAL;")
                    break
                except sqlite3.OperationalError:
                    if attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        if _manifest_audit_enabled():
            conn.create_function("tri_inline_manifest", 2, _audit_inline_manifest)
            _install_manifest_audit(conn)
        return conn

    def connect(self) -> sqlite3.Connection:
        """Return the calling thread's configured SQLite connection."""
        if self._closed:
            raise RuntimeError("Database has been closed")
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        tid = threading.get_ident()
        conn = self._open_connection()
        with self._pool_lock:
            if self._closed:
                conn.close()
                raise RuntimeError("Database has been closed")
            self._conns_by_tid[tid] = conn
            self._local.conn = conn
            self._local.tx_depth = 0
        return conn

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a thread-local WAL connection for read queries."""
        yield self.connect()

    @contextmanager
    def read_snapshot(self) -> Iterator[sqlite3.Connection]:
        """Read several WAL queries at one point in time, without ending a caller's transaction."""
        with self.read_connection() as conn:
            if conn.in_transaction:
                yield conn
                return
            conn.execute("BEGIN DEFERRED;")
            try:
                yield conn
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Serialize write transactions using an RLock + BEGIN IMMEDIATE (savepoints when nested)."""
        with self._write_lock:
            conn = self.connect()
            depth = int(getattr(self._local, "tx_depth", 0))
            if depth == 0:
                conn.execute("BEGIN IMMEDIATE;")
            else:
                conn.execute(f"SAVEPOINT _sp_{depth};")
            self._local.tx_depth = depth + 1
            try:
                yield conn
            except BaseException:
                if depth == 0:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                else:
                    conn.execute(f"ROLLBACK TO SAVEPOINT _sp_{depth};")
                    conn.execute(f"RELEASE SAVEPOINT _sp_{depth};")
                raise
            else:
                if depth == 0:
                    if conn.in_transaction:
                        conn.execute("COMMIT;")
                else:
                    conn.execute(f"RELEASE SAVEPOINT _sp_{depth};")
            finally:
                self._local.tx_depth = depth

    def migrate(self) -> int:
        """Create/upgrade SQLite schema idempotently and return the current schema version."""
        with self.transaction() as conn:
            version = 0
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone():
                version = conn.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise ValueError(f"Database schema {version} is newer than supported {SCHEMA_VERSION}")
            # Execute DDL statements individually so BEGIN IMMEDIATE stays active (unlike executescript).
            for stmt in _SCHEMA_SQL.split(";"):
                sql = stmt.strip()
                if sql:
                    conn.execute(sql + ";")
            worker_cols = {r["name"] for r in conn.execute("PRAGMA table_info(workers)")}
            if "agent_id" not in worker_cols:
                conn.execute("ALTER TABLE workers ADD COLUMN agent_id TEXT")
            if "pending_agent_path" not in worker_cols:
                conn.execute("ALTER TABLE workers ADD COLUMN pending_agent_path TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_workers_pending_path "
                "ON workers(run_id, pending_agent_path) "
                "WHERE pending_agent_path IS NOT NULL AND pending_agent_path != ''"
            )
            conn.execute("""CREATE TABLE IF NOT EXISTS worker_controls (
                id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
                worker_id TEXT NOT NULL REFERENCES workers(id), agent_id TEXT NOT NULL,
                requested_status TEXT NOT NULL, status TEXT NOT NULL,
                result TEXT, created_at REAL NOT NULL, resolved_at REAL)""")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_control_pending ON worker_controls(worker_id) WHERE status = 'pending'")
            # Upgrade guard if an existing table missed snapshot_manifest_json.
            ws_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(workspaces);").fetchall()
            }
            if "snapshot_manifest_json" not in ws_cols:
                conn.execute(
                    "ALTER TABLE workspaces ADD COLUMN snapshot_manifest_json TEXT NOT NULL DEFAULT '{}';"
                )
            for column in ("merged_commit", "merged_target_commit"):
                if column not in ws_cols:
                    conn.execute(f"ALTER TABLE workspaces ADD COLUMN {column} TEXT;")
            if "workflow_version" not in {r["name"] for r in conn.execute("PRAGMA table_info(runs)")}:
                conn.execute("ALTER TABLE runs ADD COLUMN workflow_version INTEGER NOT NULL DEFAULT 0")
            _migrate_session_metadata(conn, version)
            _migrate_model_metadata(conn)
            from orchestrator.workflow import install_schema
            install_schema(conn)
            from orchestrator.native_actions import install_schema as install_native_schema
            install_native_schema(conn)
            inbox_columns = {r["name"] for r in conn.execute("PRAGMA table_info(inbox_messages)")}
            for column in ("step_packet_version", "step_attempt", "step_contract_revision"):
                if column not in inbox_columns:
                    conn.execute(f"ALTER TABLE inbox_messages ADD COLUMN {column} INTEGER")
            # Schema 11: content-addressed manifests.  Phase A only creates the tables and the compaction
            # cursors; existing rows are rewritten later in small batches by compact_manifests().
            conn.execute(_ms.BLOBS_SQL)
            conn.execute(_ms.COMPACTION_SQL)
            if version < 11:
                completed = time.time() if version == 0 else None
                for table, _column, _kind in _ms.MANIFEST_COLUMNS:
                    conn.execute(
                        "INSERT OR IGNORE INTO manifest_compaction "
                        "(table_name, last_rowid, rows_rewritten, started_at, completed_at) VALUES (?, 0, 0, NULL, ?)",
                        (table, completed),
                    )
            if _manifest_audit_enabled():
                conn.create_function("tri_inline_manifest", 2, _audit_inline_manifest)
                _install_manifest_audit(conn)
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                (SCHEMA_VERSION, time.time()),
            )
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations;"
            ).fetchone()
            return int(row["v"])

    def close(self) -> None:
        """Close all thread-local connections held by this Database instance."""
        with self._write_lock:
            with self._pool_lock:
                self._closed = True
                conns = list(self._conns_by_tid.values())
                self._conns_by_tid.clear()
            for conn in conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            if hasattr(self._local, "conn"):
                delattr(self._local, "conn")
            if hasattr(self._local, "tx_depth"):
                delattr(self._local, "tx_depth")

    def __enter__(self) -> Database:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Content-addressed manifests (schema 11)
    # ------------------------------------------------------------------

    def dump_checkpoint(self, conn: sqlite3.Connection, checkpoint: Any) -> str:
        """Canonical checkpoint text with large whole-tree manifests stored as blob references."""
        return _ms._dump_canonical(self.manifests.encode(conn, "checkpoint", checkpoint))

    def dump_descriptor(self, conn: sqlite3.Connection, descriptor: Any) -> str:
        return _ms._dump_canonical(self.manifests.encode(conn, "descriptor", descriptor))

    def dump_workspace_manifest(self, conn: sqlite3.Connection, snapshot_manifest: Any) -> str:
        """Compact (insertion-ordered) workspace manifest text; a str argument is parsed first."""
        if snapshot_manifest is None:
            return "{}"
        value = json.loads(snapshot_manifest) if isinstance(snapshot_manifest, str) else snapshot_manifest
        return _ms._dump_compact(self.manifests.encode(conn, "workspace", value))

    def manifest_compaction_status(self) -> dict[str, Any]:
        """{done, remaining_rows}: rows not yet visited by the compaction cursor (cheap COUNT on rowids)."""
        with self.read_connection() as conn:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='manifest_compaction'"
            ).fetchone():
                return {"done": False, "remaining_rows": None}
            cursors = {row["table_name"]: row for row in conn.execute("SELECT * FROM manifest_compaction")}
            remaining = 0
            done = True
            for table, _column, _kind in _ms.MANIFEST_COLUMNS:
                cursor = cursors.get(table)
                if cursor is not None and cursor["completed_at"] is not None:
                    continue
                done = False
                last = int(cursor["last_rowid"]) if cursor is not None else 0
                remaining += int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE rowid > ?", (last,)).fetchone()[0])
            return {"done": done, "remaining_rows": remaining}

    def _expand_verified(self, kind: str, value: Any, verified: set[str]) -> Any:
        for digest_hex in self.manifests.referenced_digests(kind, value) - verified:
            self.manifests.get(digest_hex, use_cache=False)  # re-read and re-verify the stored bytes
            verified.add(digest_hex)
        return self.manifests.expand(kind, value)

    def _compact_text(
        self, conn: sqlite3.Connection, kind: str, text: str, verified: set[str]
    ) -> str | None:
        """Encoded replacement for one stored column value, or None when it keeps its current text."""
        try:
            old = json.loads(text)
        except ValueError:
            return None  # undecodable rows stay exactly as they are
        new = self.manifests.encode(conn, kind, old)
        if new is old:
            return None
        new_text = _ms._dump_compact(new) if kind == "workspace" else _ms._dump_canonical(new)
        expanded = self._expand_verified(kind, json.loads(new_text), verified)
        if expanded != old:
            raise _ms.ManifestBlobError(f"Manifest compaction self-check failed ({kind}); batch rolled back")
        if kind != "workspace" and text == _ms._dump_canonical(old) and _ms._dump_canonical(expanded) != text:
            raise _ms.ManifestBlobError(f"Manifest compaction byte check failed ({kind}); batch rolled back")
        return new_text

    def _compact_batch(self, batch_bytes: int, batch_ms: float, verified: set[str]) -> dict[str, Any]:
        with self.transaction() as conn:
            now = time.time()
            cursors = {row["table_name"]: row for row in conn.execute("SELECT * FROM manifest_compaction")}
            target = None
            for table, column, kind in _ms.MANIFEST_COLUMNS:
                cursor = cursors.get(table)
                if cursor is None:
                    conn.execute(
                        "INSERT INTO manifest_compaction (table_name, last_rowid, rows_rewritten) VALUES (?, 0, 0)",
                        (table,),
                    )
                    target = (table, column, kind, 0)
                    break
                if cursor["completed_at"] is None:
                    target = (table, column, kind, int(cursor["last_rowid"]))
                    break
            if target is None:
                return {"rewritten": 0, "all_done": True}
            table, column, kind, last = target
            candidates = conn.execute(
                f"SELECT rowid AS rid, length({column}) AS len FROM {table} WHERE rowid > ? ORDER BY rowid LIMIT 64",
                (last,),
            ).fetchall()
            if not candidates:
                conn.execute(
                    "UPDATE manifest_compaction SET completed_at = ?, started_at = COALESCE(started_at, ?) "
                    "WHERE table_name = ?",
                    (now, now, table),
                )
                return {"rewritten": 0, "all_done": False}
            started = time.monotonic()
            processed = 0
            rewritten = 0
            for candidate in candidates:
                last = int(candidate["rid"])
                if candidate["len"] is not None and int(candidate["len"]) >= _ms.INLINE_THRESHOLD_BYTES:
                    text = conn.execute(f"SELECT {column} FROM {table} WHERE rowid = ?", (last,)).fetchone()[0]
                    processed += len(text)
                    new_text = self._compact_text(conn, kind, text, verified)
                    if new_text is not None:
                        conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (new_text, last))
                        rewritten += 1
                if processed >= batch_bytes or (time.monotonic() - started) * 1000.0 >= batch_ms:
                    break
            conn.execute(
                "UPDATE manifest_compaction SET last_rowid = ?, rows_rewritten = rows_rewritten + ?, "
                "started_at = COALESCE(started_at, ?) WHERE table_name = ?",
                (last, rewritten, now, table),
            )
            return {"rewritten": rewritten, "all_done": False}

    def verify_compaction(self) -> list[tuple[str, int]]:
        """(table, rowid) of every row that still holds a large inline manifest at a whitelisted path."""
        residual: list[tuple[str, int]] = []
        with self.read_connection() as conn:
            for table, column, kind in _ms.MANIFEST_COLUMNS:
                rowids = [int(r[0]) for r in conn.execute(
                    f"SELECT rowid FROM {table} WHERE length({column}) >= ? ORDER BY rowid",
                    (_ms.INLINE_THRESHOLD_BYTES,),
                )]
                for rowid in rowids:
                    row = conn.execute(f"SELECT {column} FROM {table} WHERE rowid = ?", (rowid,)).fetchone()
                    if row is None or not isinstance(row[0], str):
                        continue
                    try:
                        value = json.loads(row[0])
                    except ValueError:
                        continue
                    if _ms.inline_leaves(kind, value):
                        residual.append((table, rowid))
        return residual

    def compact_manifests(
        self,
        *,
        budget_sec: float | None,
        batch_bytes: int = 8 << 20,
        batch_ms: float = 100.0,
        max_rescans: int = 3,
    ) -> dict[str, Any]:
        """Phase B of the schema-11 migration: rewrite inline manifests as blob refs in small transactions.

        Idempotent (refs encode to themselves) and crash-safe (one transaction per batch; the cursor
        advances in the same transaction).  ``budget_sec=None`` runs to completion.
        """
        started = time.monotonic()
        with self.read_connection() as conn:
            blobs_before = int(conn.execute("SELECT COUNT(*) FROM manifest_blobs").fetchone()[0])
        verified: set[str] = set()
        rewritten = 0
        rescans = 0
        while True:
            result = self._compact_batch(int(batch_bytes), float(batch_ms), verified)
            rewritten += int(result["rewritten"])
            if result["all_done"]:
                residual = self.verify_compaction()
                if residual and rescans < max_rescans:
                    rescans += 1
                    with self.transaction() as conn:
                        conn.execute("UPDATE manifest_compaction SET last_rowid = 0, completed_at = NULL")
                    continue
                if residual:
                    raise _ms.ManifestBlobError(f"Inline manifests remain after compaction: {residual[:5]}")
                break
            if budget_sec is not None and time.monotonic() - started >= budget_sec:
                break
        with self.read_connection() as conn:
            blobs_after = int(conn.execute("SELECT COUNT(*) FROM manifest_blobs").fetchone()[0])
        status = self.manifest_compaction_status()
        return {
            "done": bool(status["done"]),
            "remaining_rows": status["remaining_rows"],
            "rewritten": rewritten,
            "blobs_added": blobs_after - blobs_before,
            "elapsed_sec": round(time.monotonic() - started, 3),
        }

    def gc_manifest_blobs(self, *, now: float | None = None, grace_sec: float = 600.0) -> int:
        """Delete blobs no row references (only after compaction finished; refs found by a conservative regex)."""
        if not self.manifest_compaction_status()["done"]:
            return 0
        current = time.time() if now is None else float(now)
        with self.transaction() as conn:
            live: set[str] = set()
            for table, column, _kind in _ms.MANIFEST_COLUMNS:
                texts = (row[0] for row in conn.execute(
                    f"SELECT {column} FROM {table} WHERE instr({column}, ?) > 0", ('"' + _ms.REF_KEY + '"',)
                ))
                live |= _ms.iter_refs_in_text(texts)
            live |= {row[0] for row in conn.execute(
                "SELECT base_digest FROM manifest_blobs WHERE base_digest IS NOT NULL"
            )}
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS tri_live_manifests (digest TEXT PRIMARY KEY)")
            conn.execute("DELETE FROM temp.tri_live_manifests")
            conn.executemany("INSERT OR IGNORE INTO temp.tri_live_manifests VALUES (?)", [(d,) for d in live])
            deleted = conn.execute(
                "DELETE FROM manifest_blobs WHERE created_at < ? "
                "AND digest NOT IN (SELECT digest FROM temp.tri_live_manifests)",
                (current - float(grace_sec),),
            ).rowcount
            conn.execute("DELETE FROM temp.tri_live_manifests")
            return int(deleted)

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_root(root_path: str | Path) -> str:
        return str(Path(root_path).resolve(strict=False))

    def ensure_project(
        self,
        root_path: str | Path,
        *,
        name: str | None = None,
        is_git: bool | None = None,
        codex_project_id: str | None = None,
        codex_project_name: str | None = None,
        _codex_roots: frozenset[Path] | None = None,
    ) -> dict[str, Any]:
        """Insert or update a project keyed by its root path."""
        norm_root = self._normalize_root(root_path)
        resolved_name = (name or Path(norm_root).name or norm_root).strip()
        codex_roots = (
            _codex_roots
            if _codex_roots is not None
            else frozenset(
                _project_path(item["root_path"])
                for item in codex_bridge.list_codex_projects()
            )
        )
        now = time.time()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM projects WHERE root_path = ?;",
                (norm_root,),
            ).fetchone()
            if existing is not None:
                if is_git is not None and bool(existing["is_git"]) != bool(is_git):
                    conn.execute(
                        "UPDATE projects SET is_git = ? WHERE id = ?;",
                        (1 if is_git else 0, existing["id"]),
                    )
                if name is not None and resolved_name and existing["name"] != resolved_name:
                    conn.execute(
                        "UPDATE projects SET name = ? WHERE id = ?;",
                        (resolved_name, existing["id"]),
                    )
                if codex_project_id is not None or codex_project_name is not None:
                    conn.execute("""
                        UPDATE projects SET codex_project_id = COALESCE(?, codex_project_id),
                            codex_project_name = COALESCE(?, codex_project_name) WHERE id = ?
                    """, (codex_project_id, codex_project_name, existing["id"]))
                project_id = existing["id"]
            else:
                project_id = _new_id("proj")
                conn.execute("""
                    INSERT INTO projects
                        (id, root_path, name, is_git, created_at, codex_project_id, codex_project_name, project_kind)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (project_id, norm_root, resolved_name, int(bool(is_git)), now,
                      codex_project_id, codex_project_name, classify_project_kind(norm_root)))
            _refresh_canonical_projects(conn, _project_path(norm_root), codex_roots=codex_roots)
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?;", (project_id,)
            ).fetchone()
            assert row is not None
            return _project_from_row(row)

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?;", (project_id,)
            ).fetchone()
            return _project_from_row(row) if row is not None else None

    def reconcile_codex_projects(self) -> None:
        catalog = codex_bridge.list_codex_projects()
        with self.transaction() as conn:
            _reconcile_codex_projects(conn, catalog)

    def get_project_by_root(self, root_path: str | Path) -> dict[str, Any] | None:
        norm_root = self._normalize_root(root_path)
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE root_path = ?;", (norm_root,)
            ).fetchone()
            return _project_from_row(row) if row is not None else None

    def list_projects(self) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY created_at DESC, name ASC;"
            ).fetchall()
            return [_project_from_row(r) for r in rows]

    # ------------------------------------------------------------------
    # Runs
    # ------------------------------------------------------------------

    def create_run(
        self,
        *,
        mode: str,
        title: str,
        project_id: str | None = None,
        project_root: str | Path | None = None,
        project_name: str | None = None,
        is_git: bool | None = None,
        status: str = "active",
        metadata: dict[str, Any] | str | None = None,
        run_id: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        trigger_prompt: str = "",
        execution_root: str = "",
        trigger_model: str | None = None,
        trigger_reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        """Create a new orchestration run, auto-registering the project when project_root is given."""
        if mode not in VALID_RUN_MODES:
            raise ValueError(f"Invalid run mode {mode!r}; expected one of {sorted(VALID_RUN_MODES)}")
        if status not in VALID_RUN_STATUSES:
            raise ValueError(
                f"Invalid run status {status!r}; expected one of {sorted(VALID_RUN_STATUSES)}"
            )
        if status != "active":
            raise ValueError("New workflow runs must start active")
        if project_id is None and project_root is None:
            raise ValueError("Either project_id or project_root must be provided")
        if session_id is not None and (not isinstance(session_id, str) or not session_id.strip()):
            raise ValueError("session_id must be a non-empty string when provided")

        clean_session = session_id.strip() if session_id is not None else None
        clean_trigger_model = _clean_opt_str(trigger_model)
        clean_trigger_effort = _clean_opt_str(trigger_reasoning_effort)
        meta_json = _json_dumps(_with_integration_gate(metadata), "{}")
        rid = run_id or _new_id("run")
        prefetched_codex_roots: frozenset[Path] | None = None
        if project_id is None:
            prefetched_codex_roots = frozenset(
                _project_path(item["root_path"])
                for item in codex_bridge.list_codex_projects()
            )

        with self.transaction() as conn:
            now = time.time()
            resolved_project_id = project_id
            resolved_root_path: str
            if resolved_project_id is None:
                assert project_root is not None
                proj = self.ensure_project(
                    project_root,
                    name=project_name,
                    is_git=is_git,
                    _codex_roots=prefetched_codex_roots,
                )
                resolved_project_id = proj["id"]
                resolved_root_path = proj["root_path"]
            else:
                proj_row = conn.execute(
                    "SELECT root_path FROM projects WHERE id = ?;", (resolved_project_id,)
                ).fetchone()
                if proj_row is None:
                    raise NotFoundError(f"Project not found: {resolved_project_id}")
                resolved_root_path = str(proj_row["root_path"])

            execution_root = resolve_execution_root(execution_root, resolved_root_path)
            session_seq = self._next_session_seq(conn, clean_session) if clean_session is not None else 0
            conn.execute("""
                INSERT INTO runs
                    (id, project_id, mode, title, status, metadata_json, created_at, updated_at, workflow_version,
                     session_id, turn_id, session_seq, trigger_prompt, execution_root,
                     trigger_model, trigger_reasoning_effort)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 5, ?, ?, ?, ?, ?, ?, ?)
            """, (rid, resolved_project_id, mode, title, status, meta_json, now, now,
                  clean_session, turn_id, session_seq, trigger_prompt, execution_root,
                  clean_trigger_model, clean_trigger_effort))
            if clean_session is not None:
                self._upsert_session_binding_in_tx(
                    conn,
                    session_id=clean_session,
                    run_id=rid,
                    project_root=resolved_root_path,
                    now=now,
                )
                if turn_id:
                    conn.execute(
                        "UPDATE session_turns SET active_run_id = ? WHERE session_id = ? AND turn_id = ?",
                        (rid, clean_session, turn_id),
                    )
            row = conn.execute("SELECT * FROM runs WHERE id = ?;", (rid,)).fetchone()
            assert row is not None
            return _run_from_row(row)

    def update_run_trigger_model(
        self,
        run_id: str,
        *,
        trigger_model: str | None = None,
        trigger_reasoning_effort: str | None = None,
    ) -> dict[str, Any] | None:
        """Backfill missing trigger model / reasoning effort without overwriting an existing model."""
        clean_model = _clean_opt_str(trigger_model)
        clean_effort = _clean_opt_str(trigger_reasoning_effort)
        with self.transaction() as conn:
            existing = conn.execute("SELECT * FROM runs WHERE id = ?;", (run_id,)).fetchone()
            if existing is None:
                return None
            cur_model = _clean_opt_str(existing["trigger_model"])
            cur_effort = _clean_opt_str(existing["trigger_reasoning_effort"])
            new_model = cur_model if cur_model is not None else clean_model
            model_matches = cur_model is None or clean_model is None or cur_model == clean_model
            new_effort = (
                clean_effort
                if (cur_effort is None and clean_effort is not None and model_matches)
                else cur_effort
            )
            if new_model == existing["trigger_model"] and new_effort == existing["trigger_reasoning_effort"]:
                return _run_from_row(existing)
            now = time.time()
            conn.execute(
                """
                UPDATE runs
                SET trigger_model = ?, trigger_reasoning_effort = ?, updated_at = ?
                WHERE id = ?;
                """,
                (new_model, new_effort, now, run_id),
            )
            row = conn.execute("SELECT * FROM runs WHERE id = ?;", (run_id,)).fetchone()
            assert row is not None
            return _run_from_row(row)

    def list_session_runs_ordered(self, session_id: str) -> list[dict[str, Any]]:
        if not isinstance(session_id, str) or not session_id.strip():
            return []
        with self.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM runs
                WHERE session_id = ?
                ORDER BY created_at ASC, session_seq ASC, rowid ASC;
                """,
                (session_id.strip(),),
            ).fetchall()
            return [_run_from_row(r) for r in rows]

    def list_session_registered_agent_paths(self, session_id: str) -> set[str]:
        if not isinstance(session_id, str) or not session_id.strip():
            return set()
        with self.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT w.agent_id, w.pending_agent_path
                FROM workers AS w
                JOIN runs AS r ON r.id = w.run_id
                WHERE r.session_id = ?;
                """,
                (session_id.strip(),),
            ).fetchall()
            paths: set[str] = set()
            for row in rows:
                if agent_id := _clean_opt_str(row["agent_id"]):
                    paths.add(agent_id)
                if pending := _clean_opt_str(row["pending_agent_path"]):
                    paths.add(pending)
            return paths

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?;", (run_id,)).fetchone()
            return _run_from_row(row) if row is not None else None

    def _update_run_in_tx(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        status: str | None = None,
        title: str | None = None,
        metadata: dict[str, Any] | str | None = None,
        confirm_workers_stopped: bool = False,
        force_resolve_controls: bool = False,
        expected_working_workers: dict[str, float] | None = None,
        expected_pending_control_ids: list[str] | None = None,
        reason: str | None = None,
        require_active: bool = False,
        _completion_service: WorkflowService | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if status is not None and status not in VALID_RUN_STATUSES:
            raise ValueError(
                f"Invalid run status {status!r}; expected one of {sorted(VALID_RUN_STATUSES)}"
            )
        if not isinstance(confirm_workers_stopped, bool):
            raise ValueError("confirm_workers_stopped must be a boolean")
        if not isinstance(force_resolve_controls, bool):
            raise ValueError("force_resolve_controls must be a boolean")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("reason must be a string when provided")
        clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None

        now = time.time()
        existing = conn.execute(
            "SELECT * FROM runs WHERE id = ?;", (run_id,)
        ).fetchone()
        if existing is None:
            raise NotFoundError(f"Run not found: {run_id}")
        from orchestrator.workflow import WorkflowConflictError
        if require_active and existing["status"] != "active":
            # Checked in the writing transaction so a stale console dialog cannot rewrite a finished run.
            current = existing["status"]
            raise WorkflowConflictError(
                f"任务已结束（当前状态：{_RUN_STATUS_ZH.get(current, current)} {current}），请刷新后查看"
            )

        new_status = status if status is not None else existing["status"]
        if force_resolve_controls and new_status not in {"archived", "failed"}:
            raise ValueError(
                "force_resolve_controls is only allowed when transitioning a run to 'archived' or 'failed'"
            )
        if confirm_workers_stopped or expected_working_workers is not None:
            if (not confirm_workers_stopped or new_status not in {"archived", "failed"}
                    or not isinstance(expected_working_workers, dict)
                    or any(not isinstance(k, str) or type(v) not in (int, float)
                           for k, v in expected_working_workers.items())):
                raise ValueError("confirm_workers_stopped requires archived/failed and expected_working_workers {id: updated_at}")
            actual = dict(conn.execute("SELECT id, updated_at FROM workers WHERE run_id=? AND status='working'", (run_id,)))
            if actual != expected_working_workers:
                raise WorkflowConflictError("Working workers changed; refresh the snapshot and confirm again")
        if force_resolve_controls or expected_pending_control_ids is not None:
            if (not force_resolve_controls or not isinstance(expected_pending_control_ids, list)
                    or not all(isinstance(i, str) for i in expected_pending_control_ids)
                    or len(set(expected_pending_control_ids)) != len(expected_pending_control_ids)):
                raise ValueError("force_resolve_controls requires expected_pending_control_ids listing confirmed control IDs")
        if existing["workflow_version"] not in {0, 1, 2, 3, 4, 5}:
            raise WorkflowConflictError("Unsupported workflow version")
        if existing["workflow_version"] in {1, 2, 3, 4, 5}:
            from orchestrator.workflow import WorkflowConflictError, WorkflowService
            if existing["status"] != "active" and new_status == "active":
                raise WorkflowConflictError("Create a new continuation run instead of reopening a terminal workflow")
            if new_status == "completed":
                gate = WorkflowService(self) if _completion_service is None else _completion_service
                gate.require_completion(run_id)
        elif new_status == "completed":
            from orchestrator.workflow import WorkflowService
            WorkflowService.require_resolved_native_failures(conn, run_id)
            WorkflowService.require_handled_human_messages(conn, run_id)
        new_title = title if title is not None else existing["title"]
        new_meta = (
            _json_dumps(_keep_integration_gate(metadata, existing["metadata_json"]), "{}")
            if metadata is not None
            else existing["metadata_json"]
        )
        if clean_reason is not None:
            meta_obj = _json_loads(new_meta, {})
            if not isinstance(meta_obj, dict):
                meta_obj = {}
            meta_obj["close_reason"] = clean_reason
            new_meta = _json_dumps(meta_obj, "{}")

        resolved_controls: list[dict[str, Any]] = []
        if new_status != "active":
            pending_rows = conn.execute(
                "SELECT id FROM worker_controls WHERE run_id = ? AND status = 'pending' ORDER BY created_at, id;",
                (run_id,),
            ).fetchall()
            if force_resolve_controls and set(expected_pending_control_ids) != {r["id"] for r in pending_rows}:
                raise WorkflowConflictError("Pending controls changed; refresh the snapshot and confirm again")
            if pending_rows:
                if force_resolve_controls and new_status in {"archived", "failed"}:
                    audit_note = (
                        f"Force-resolved while marking run {new_status}: {clean_reason}"
                        if clean_reason
                        else f"Force-resolved while marking run {new_status}"
                    )
                    pending_ids = [r["id"] for r in pending_rows]
                    conn.execute(
                        """
                        UPDATE worker_controls
                        SET status = 'failed', result = ?, resolved_at = ?
                        WHERE run_id = ? AND status = 'pending';
                        """,
                        (audit_note, now, run_id),
                    )
                    placeholders = ",".join("?" for _ in pending_ids)
                    resolved_controls = [
                        dict(r)
                        for r in conn.execute(
                            f"SELECT * FROM worker_controls WHERE id IN ({placeholders}) ORDER BY created_at, id;",
                            pending_ids,
                        ).fetchall()
                    ]
                else:
                    raise ValueError("Acknowledge pending controls before closing run")

        conn.execute(
            """
            UPDATE runs
            SET status = ?, title = ?, metadata_json = ?, updated_at = ?
            WHERE id = ?;
            """,
            (new_status, new_title, new_meta, now, run_id),
        )

        demoted_session_ids: list[str] = []
        stopped_workers: list[dict[str, Any]] = []
        leaving_active_or_closing = new_status != "active" and (
            existing["status"] == "active" or status is not None or confirm_workers_stopped
        )
        if leaving_active_or_closing:
            demoted_rows = conn.execute(
                "SELECT session_id FROM session_run_bindings WHERE run_id = ? AND is_primary != 0;",
                (run_id,),
            ).fetchall()
            if demoted_rows:
                demoted_session_ids = [r["session_id"] for r in demoted_rows if r["session_id"]]
                conn.execute(
                    "UPDATE session_run_bindings SET is_primary = 0 WHERE run_id = ? AND is_primary != 0;",
                    (run_id,),
                )
                for sid in demoted_session_ids:
                    next_active = conn.execute(
                        """
                        SELECT b.run_id
                        FROM session_run_bindings AS b
                        JOIN runs AS r ON r.id = b.run_id
                        WHERE b.session_id = ? AND b.run_id != ? AND r.status = 'active'
                        ORDER BY b.is_primary DESC, r.session_seq DESC, b.updated_at DESC, b.rowid DESC
                        LIMIT 1;
                        """,
                        (sid, run_id),
                    ).fetchone()
                    if next_active is not None:
                        conn.execute(
                            "UPDATE session_run_bindings SET is_primary = 1 WHERE session_id = ? AND run_id = ?;",
                            (sid, next_active["run_id"]),
                        )
            stop_statuses = ("waiting", "working") if confirm_workers_stopped else ("waiting",)
            st_placeholders = ",".join("?" for _ in stop_statuses)
            target_worker_rows = conn.execute(
                f"SELECT id FROM workers WHERE run_id = ? AND status IN ({st_placeholders}) ORDER BY created_at ASC, name ASC;",
                (run_id, *stop_statuses),
            ).fetchall()
            if target_worker_rows:
                target_worker_ids = [r["id"] for r in target_worker_rows]
                conn.execute(
                    f"""
                    UPDATE workers
                    SET status = 'stopped', stalled_alerted = 0, updated_at = ?
                    WHERE run_id = ? AND status IN ({st_placeholders});
                    """,
                    (now, run_id, *stop_statuses),
                )
                id_placeholders = ",".join("?" for _ in target_worker_ids)
                stopped_workers = [
                    _worker_from_row(r)
                    for r in conn.execute(
                        f"SELECT * FROM workers WHERE id IN ({id_placeholders}) ORDER BY created_at ASC, name ASC;",
                        target_worker_ids,
                    ).fetchall()
                ]

        row = conn.execute("SELECT * FROM runs WHERE id = ?;", (run_id,)).fetchone()
        assert row is not None
        effects = {
            "previous_status": existing["status"],
            "stopped_workers": stopped_workers,
            "resolved_controls": resolved_controls,
            "demoted_session_ids": demoted_session_ids,
        }
        return _run_from_row(row), effects

    def update_run_with_effects(
        self,
        run_id: str,
        *,
        status: str | None = None,
        title: str | None = None,
        metadata: dict[str, Any] | str | None = None,
        confirm_workers_stopped: bool = False,
        force_resolve_controls: bool = False,
        expected_working_workers: dict[str, float] | None = None,
        expected_pending_control_ids: list[str] | None = None,
        reason: str | None = None,
        require_active: bool = False,
        _completion_service: WorkflowService | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        with self.transaction() as conn:
            return self._update_run_in_tx(
                conn,
                run_id,
                status=status,
                title=title,
                metadata=metadata,
                confirm_workers_stopped=confirm_workers_stopped,
                force_resolve_controls=force_resolve_controls,
                expected_working_workers=expected_working_workers,
                expected_pending_control_ids=expected_pending_control_ids,
                reason=reason,
                require_active=require_active,
                _completion_service=_completion_service,
            )

    def update_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        title: str | None = None,
        metadata: dict[str, Any] | str | None = None,
        confirm_workers_stopped: bool = False,
        force_resolve_controls: bool = False,
        expected_working_workers: dict[str, float] | None = None,
        expected_pending_control_ids: list[str] | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        run, _effects = self.update_run_with_effects(
            run_id,
            status=status,
            title=title,
            metadata=metadata,
            confirm_workers_stopped=confirm_workers_stopped,
            force_resolve_controls=force_resolve_controls,
            expected_working_workers=expected_working_workers,
            expected_pending_control_ids=expected_pending_control_ids,
            reason=reason,
        )
        return run

    def find_active_session_runs_for_root_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str | None,
        canonical_project_id: str,
        normalized_root: str,
    ) -> list[dict[str, Any]]:
        """Return active runs sharing (session_id, canonical_project_id, normalized_root).

        ``session_id=None`` drops the session filter and returns every active run on that root.
        """
        session_sql = ""
        params: tuple[str, ...] = ()
        if session_id is not None:
            session_sql = """
              AND (
                  r.session_id = ?
                  OR EXISTS (
                      SELECT 1 FROM session_run_bindings AS b
                      WHERE b.run_id = r.id AND b.session_id = ?
                  )
              )"""
            params = (session_id, session_id)
        rows = conn.execute(
            f"""
            SELECT r.*, p.root_path AS _project_root_path,
                   COALESCE(p.canonical_project_id, p.id) AS _canonical_project_id
            FROM runs AS r
            JOIN projects AS p ON p.id = r.project_id
            WHERE r.status = 'active'{session_sql}
            ORDER BY r.session_seq DESC, r.created_at DESC, r.rowid DESC;
            """,
            params,
        ).fetchall()
        matches: list[dict[str, Any]] = []
        for row in rows:
            if row["_canonical_project_id"] != canonical_project_id:
                continue
            eff_root = row["execution_root"] or row["_project_root_path"]
            row_norm_root = os.path.normcase(str(Path(eff_root).resolve(strict=False)))
            if row_norm_root == normalized_root:
                matches.append(_run_from_row(row))
        return matches

    def list_runs(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        mode: str | None = None,
        limit: int | None = 100,
        include_merged: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            if include_merged:
                clauses.append(
                    "(project_id = ? OR project_id IN (SELECT id FROM projects WHERE canonical_project_id = ?))"
                )
                params.extend((project_id, project_id))
            else:
                clauses.append("project_id = ?")
                params.append(project_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if mode is not None:
            clauses.append("mode = ?")
            params.append(mode)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit_sql = " LIMIT ?" if limit is not None else ""
        if limit is not None:
            params.append(max(1, int(limit)))
        with self.read_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM runs {where_sql} ORDER BY updated_at DESC, created_at DESC, rowid DESC{limit_sql};",
                params,
            ).fetchall()
            return [_run_from_row(r) for r in rows]

    def dashboard_project_activity(self) -> dict[str, dict[str, Any]]:
        """Count all runs at their canonical root and identify active unisolated writers."""
        with self.read_connection() as conn:
            rows = conn.execute("""
                SELECT COALESCE(p.canonical_project_id, p.id) AS canonical_id,
                    COUNT(*) AS total_run_count,
                    COUNT(CASE WHEN r.status = 'active' THEN 1 END) AS active_run_count,
                    COUNT(DISTINCT CASE WHEN r.status = 'active' THEN r.session_id END) AS active_session_count,
                    MAX(CASE WHEN r.status = 'active' THEN (
                        CASE WHEN json_valid(r.metadata_json)
                             THEN json_extract(r.metadata_json, '$.execution_kind') = 'coordinator_local'
                             ELSE 0 END
                        OR EXISTS (
                            SELECT 1 FROM workflow_steps AS s WHERE s.run_id = r.id
                              AND CASE WHEN json_valid(s.checkpoint_json)
                                       THEN json_extract(s.checkpoint_json, '$.execution_kind') = 'coordinator_local'
                                       ELSE 0 END
                        )
                        OR NOT EXISTS (
                            SELECT 1 FROM workspaces AS w WHERE w.run_id = r.id
                              AND w.status IN ('active', 'verified', 'conflict')
                        )
                    ) ELSE 0 END) AS has_local_writer
                FROM runs AS r JOIN projects AS p ON p.id = r.project_id
                GROUP BY canonical_id
            """)
            return {row["canonical_id"]: dict(row) for row in rows}

    # ------------------------------------------------------------------
    # Task Packets (versioned per run)
    # ------------------------------------------------------------------

    def save_task_packet(
        self,
        run_id: str,
        *,
        title: str,
        goal: str,
        file_ownership: dict[str, Any] | list[Any] | str | None = None,
        acceptance_criteria: list[Any] | dict[str, Any] | str | None = None,
        status: str | None = "frozen",
        locked_decisions: list[str] | None = None,
        non_goals: list[str] | None = None,
        shared_readonly_paths: list[str] | None = None,
        interface_contracts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Persist a new monotonically versioned task packet for run_id."""
        ownership_json = _json_dumps(file_ownership, "{}")
        criteria_json = _json_dumps(acceptance_criteria, "[]")
        resolved_status = _normalize_task_packet_status(status)
        norm_locked = _normalize_contract_str_list(locked_decisions, "locked_decisions")
        norm_non_goals = _normalize_contract_str_list(non_goals, "non_goals")
        norm_readonly = _normalize_contract_str_list(
            shared_readonly_paths, "shared_readonly_paths"
        )
        norm_contracts = _normalize_interface_contracts(interface_contracts)
        now = time.time()
        pkt_id = _new_id("pkt")
        with self.transaction() as conn:
            run_row = conn.execute(
                "SELECT * FROM runs WHERE id = ?;", (run_id,)
            ).fetchone()
            if run_row is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if run_row["workflow_version"] not in {0, 1, 2, 3, 4, 5}:
                from orchestrator.workflow import WorkflowConflictError
                raise WorkflowConflictError("Unsupported workflow version")
            if run_row["workflow_version"] in {1, 2, 3, 4, 5} and run_row["status"] != "active":
                from orchestrator.workflow import WorkflowConflictError
                raise WorkflowConflictError("Cannot change a terminal workflow task packet")
            if run_row["workflow_version"] in {1, 2, 3, 4, 5} and conn.execute(
                    "SELECT 1 FROM workflow_steps WHERE run_id=? AND state IN ('integrating','reconciliation_required')", (run_id,)).fetchone():
                from orchestrator.workflow import WorkflowConflictError
                raise WorkflowConflictError("Reconcile the in-flight merge before changing its task packet")
            if run_row["workflow_version"] == 5 and conn.execute(
                    "SELECT 1 FROM native_actions WHERE run_id=? AND action_type='spawn_agent' AND status IN ('claimed','invoking','needs_reconciliation')",
                    (run_id,)).fetchone():
                from orchestrator.workflow import WorkflowConflictError
                raise WorkflowConflictError("Reconcile the in-flight spawn_agent before changing its task packet")
            if run_row["workflow_version"] in {4, 5}:
                from orchestrator.workflow import WorkflowService
                service = WorkflowService(self)
                for step in service._steps(run_id):
                    if 'original_bindings' in step['checkpoint']:
                        service._revision_boundary(step)

            ver_row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_ver FROM task_packets WHERE run_id = ?;",
                (run_id,),
            ).fetchone()
            next_version = int(ver_row["max_ver"]) + 1
            conn.execute(
                """
                INSERT INTO task_packets (
                    id, run_id, version, title, goal,
                    file_ownership_json, acceptance_criteria_json, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    pkt_id,
                    run_id,
                    next_version,
                    title,
                    goal,
                    ownership_json,
                    criteria_json,
                    resolved_status,
                    now,
                ),
            )
            run_meta_raw = _json_loads(run_row["metadata_json"], {})
            run_meta = dict(run_meta_raw) if isinstance(run_meta_raw, dict) else {}
            existing_contracts = run_meta.get(PACKET_CONTRACTS_KEY)
            packet_contracts = (
                dict(existing_contracts) if isinstance(existing_contracts, dict) else {}
            )
            packet_contracts[str(next_version)] = {
                "status": resolved_status,
                "locked_decisions": norm_locked,
                "non_goals": norm_non_goals,
                "shared_readonly_paths": norm_readonly,
                "interface_contracts": norm_contracts,
            }
            run_meta[PACKET_CONTRACTS_KEY] = packet_contracts
            new_run_meta_json = _json_dumps(run_meta, "{}")

            if run_row["workflow_version"] == 1:
                conn.execute("UPDATE workflow_steps SET state='planned', packet_version=?, checkpoint_json='{}', revision=revision+1, contract_revision=contract_revision+1 WHERE run_id=?", (next_version, run_id))
            elif run_row["workflow_version"] in {2, 3, 4, 5}:
                for step in conn.execute("SELECT id,state,checkpoint_json FROM workflow_steps WHERE run_id=?", (run_id,)).fetchall():
                    checkpoint = json.loads(step["checkpoint_json"])
                    retained = {"original_bindings": checkpoint["original_bindings"]} if "original_bindings" in checkpoint else {}
                    if run_row["workflow_version"] in {4, 5}:
                        retained.update({key: checkpoint[key] for key in (
                            "merge_history", "handoff_history", "handoff_ack_history", "findings",
                            "review_dimensions", "complexity", "execution_kind", "source_root",
                            "coordinator_local_boundaries", "local_revision_boundaries",
                            "native_observations", "owner_last_dispatch_at", "last_failure_at",
                            "pending_owner_path", "pending_verifier_path", "frozen_verifier_binding",
                            "repro_baseline",
                        ) if key in checkpoint})
                        if "source_root" not in retained:
                            admission = checkpoint.get("admission")
                            if isinstance(admission, dict) and admission.get("source_root"):
                                retained["source_root"] = admission["source_root"]
                        if step['state'] == 'rework':
                            retained['admission_revision_required'] = True
                    state = step["state"] if step["state"] in {"rework", "needs_decision"} else "planned"
                    conn.execute("UPDATE workflow_steps SET state=?,packet_version=?,checkpoint_json=?,revision=revision+1,contract_revision=contract_revision+1 WHERE id=?",
                                 (state, next_version, self.dump_checkpoint(conn, retained), step["id"]))
            conn.execute(
                "UPDATE runs SET metadata_json = ?, updated_at = ? WHERE id = ?;",
                (new_run_meta_json, now, run_id),
            )
            row = conn.execute(
                "SELECT * FROM task_packets WHERE id = ?;", (pkt_id,)
            ).fetchone()
            assert row is not None
            return _task_packet_from_row(row, new_run_meta_json)

    def get_task_packet(
        self, run_id: str, *, version: int | None = None
    ) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            if version is None:
                row = conn.execute(
                    """
                    SELECT tp.*, r.metadata_json AS run_metadata_json
                    FROM task_packets AS tp
                    LEFT JOIN runs AS r ON r.id = tp.run_id
                    WHERE tp.run_id = ?
                    ORDER BY tp.version DESC LIMIT 1;
                    """,
                    (run_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT tp.*, r.metadata_json AS run_metadata_json
                    FROM task_packets AS tp
                    LEFT JOIN runs AS r ON r.id = tp.run_id
                    WHERE tp.run_id = ? AND tp.version = ?;
                    """,
                    (run_id, int(version)),
                ).fetchone()
            return _task_packet_from_row(row) if row is not None else None

    def list_task_packets(self, run_id: str) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT tp.*, r.metadata_json AS run_metadata_json
                FROM task_packets AS tp
                LEFT JOIN runs AS r ON r.id = tp.run_id
                WHERE tp.run_id = ?
                ORDER BY tp.version ASC;
                """,
                (run_id,),
            ).fetchall()
            return [_task_packet_from_row(r) for r in rows]

    # ------------------------------------------------------------------
    # Workspaces & Port Pool
    # ------------------------------------------------------------------

    def list_used_ports(
        self, *, inactive_statuses: tuple[str, ...] = ("cleaned",)
    ) -> set[int]:
        placeholders = ",".join("?" for _ in inactive_statuses)
        with self.read_connection() as conn:
            if inactive_statuses:
                rows = conn.execute(
                    f"""
                    SELECT assigned_port FROM workspaces
                    WHERE assigned_port IS NOT NULL AND status NOT IN ({placeholders});
                    """,
                    inactive_statuses,
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT assigned_port FROM workspaces WHERE assigned_port IS NOT NULL;"
                ).fetchall()
            return {int(r["assigned_port"]) for r in rows}

    def _allocate_port_in_tx(
        self,
        conn: sqlite3.Connection,
        port_range: tuple[int, int],
        exclude_ports: set[int] | None = None,
    ) -> int:
        start, end = port_range
        rows = conn.execute(
            "SELECT assigned_port FROM workspaces WHERE assigned_port IS NOT NULL AND status != 'cleaned';"
        ).fetchall()
        reserved = {int(r["assigned_port"]) for r in rows}
        if exclude_ports:
            reserved.update(exclude_ports)

        for port in range(start, end + 1):
            if port in reserved:
                continue
            if _is_port_bindable(port, self.settings.host):
                return port
        raise RuntimeError(f"No free TCP ports available in range {start}..{end}")

    def create_workspace(
        self,
        run_id: str,
        worker_name: str,
        *,
        path: str | Path,
        mode: str,
        branch_name: str | None = None,
        base_commit: str | None = None,
        assigned_port: int | None = None,
        auto_allocate_port: bool = True,
        port_range: tuple[int, int] | None = None,
        status: str = "active",
        snapshot_manifest: dict[str, Any] | list[Any] | str | None = None,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a workspace record and optionally allocate an unused localhost port atomically."""
        if mode not in VALID_WORKSPACE_MODES:
            raise ValueError(
                f"Invalid workspace mode {mode!r}; expected one of {sorted(VALID_WORKSPACE_MODES)}"
            )
        if status not in VALID_WORKSPACE_STATUSES:
            raise ValueError(
                f"Invalid workspace status {status!r}; expected one of {sorted(VALID_WORKSPACE_STATUSES)}"
            )

        if isinstance(snapshot_manifest, str):
            snapshot_manifest = json.loads(snapshot_manifest)
        norm_path = str(Path(path).resolve(strict=False))
        now = time.time()
        ws_id = workspace_id or _new_id("ws")
        bounds = port_range or self.settings.port_range

        with self.transaction() as conn:
            run_row = conn.execute(
                "SELECT 1 FROM runs WHERE id = ?;", (run_id,)
            ).fetchone()
            if run_row is None:
                raise NotFoundError(f"Run not found: {run_id}")

            resolved_port = assigned_port
            if resolved_port is None and auto_allocate_port:
                resolved_port = self._allocate_port_in_tx(conn, bounds)
            manifest_json = self.dump_workspace_manifest(conn, snapshot_manifest)

            conn.execute(
                """
                INSERT INTO workspaces (
                    id, run_id, worker_name, path, branch_name, base_commit,
                    mode, assigned_port, status, snapshot_manifest_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    ws_id,
                    run_id,
                    worker_name,
                    norm_path,
                    branch_name,
                    base_commit,
                    mode,
                    resolved_port,
                    status,
                    manifest_json,
                    now,
                    now,
                ),
            )
            # Link matching registered worker if it does not yet have a workspace_id.
            conn.execute(
                """
                UPDATE workers
                SET workspace_id = COALESCE(workspace_id, ?), updated_at = ?
                WHERE run_id = ? AND name = ?;
                """,
                (ws_id, now, run_id, worker_name),
            )
            row = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?;", (ws_id,)
            ).fetchone()
            assert row is not None
            return _workspace_from_row(row, self.manifests)

    def get_workspace(self, workspace_id: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?;", (workspace_id,)
            ).fetchone()
            return _workspace_from_row(row, self.manifests) if row is not None else None

    def get_workspace_by_worker(
        self,
        run_id: str,
        worker_name: str,
        *,
        include_cleaned: bool = False,
    ) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            if include_cleaned:
                row = conn.execute(
                    """
                    SELECT * FROM workspaces
                    WHERE run_id = ? AND worker_name = ?
                    ORDER BY created_at DESC LIMIT 1;
                    """,
                    (run_id, worker_name),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM workspaces
                    WHERE run_id = ? AND worker_name = ? AND status != 'cleaned'
                    ORDER BY created_at DESC LIMIT 1;
                    """,
                    (run_id, worker_name),
                ).fetchone()
            return _workspace_from_row(row, self.manifests) if row is not None else None

    _WORKSPACE_LIGHT_COLS = (
        "id, run_id, worker_name, path, branch_name, base_commit, merged_commit, "
        "merged_target_commit, mode, assigned_port, status, "
        "CASE WHEN json_valid(snapshot_manifest_json) "
        "THEN json_remove(snapshot_manifest_json, '$.files', '$.diff_archive') "
        "ELSE snapshot_manifest_json END AS snapshot_manifest_json, created_at, updated_at"
    )

    def list_workspaces(
        self,
        *,
        run_id: str | None = None,
        status: str | None = None,
        include_files: bool = True,
    ) -> list[dict[str, Any]]:
        """List workspaces; ``include_files=False`` drops snapshot_manifest['files'] and ['diff_archive'] in SQLite."""
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cols = "*" if include_files else self._WORKSPACE_LIGHT_COLS
        with self.read_connection() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM workspaces {where_sql} ORDER BY created_at ASC;",
                params,
            ).fetchall()
            return [_workspace_from_row(r, self.manifests, expand_files=include_files) for r in rows]

    def update_workspace(
        self,
        workspace_id: str,
        *,
        status: str | None = None,
        branch_name: str | None = None,
        base_commit: str | None = None,
        merged_commit: str | None = None,
        merged_target_commit: str | None = None,
        assigned_port: int | None = None,
        path: str | Path | None = None,
        snapshot_manifest: dict[str, Any] | list[Any] | str | None = None,
    ) -> dict[str, Any]:
        if status is not None and status not in VALID_WORKSPACE_STATUSES:
            raise ValueError(
                f"Invalid workspace status {status!r}; expected one of {sorted(VALID_WORKSPACE_STATUSES)}"
            )
        now = time.time()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?;", (workspace_id,)
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Workspace not found: {workspace_id}")

            new_status = status if status is not None else existing["status"]
            new_branch = branch_name if branch_name is not None else existing["branch_name"]
            new_commit = base_commit if base_commit is not None else existing["base_commit"]
            new_merged_commit = merged_commit if merged_commit is not None else existing["merged_commit"]
            new_merged_target = merged_target_commit if merged_target_commit is not None else existing["merged_target_commit"]
            new_port = assigned_port if assigned_port is not None else existing["assigned_port"]
            new_path = (
                str(Path(path).resolve(strict=False))
                if path is not None
                else existing["path"]
            )
            new_manifest = (
                self.dump_workspace_manifest(conn, snapshot_manifest)
                if snapshot_manifest is not None
                else existing["snapshot_manifest_json"]
            )
            conn.execute(
                """
                UPDATE workspaces
                SET status = ?, branch_name = ?, base_commit = ?, merged_commit = ?, merged_target_commit = ?, assigned_port = ?,
                    path = ?, snapshot_manifest_json = ?, updated_at = ?
                WHERE id = ?;
                """,
                (
                    new_status,
                    new_branch,
                    new_commit,
                    new_merged_commit,
                    new_merged_target,
                    new_port,
                    new_path,
                    new_manifest,
                    now,
                    workspace_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM workspaces WHERE id = ?;", (workspace_id,)
            ).fetchone()
            assert row is not None
            return _workspace_from_row(row, self.manifests)

    # ------------------------------------------------------------------
    # Workers
    # ------------------------------------------------------------------

    @staticmethod
    def resolve_pending_agent_path(
        *,
        task_name: str | None = None,
        pending_agent_path: str | None = None,
    ) -> str | None:
        resolved: str | None = None
        if task_name is not None:
            if not isinstance(task_name, str) or not TASK_NAME_RE.fullmatch(task_name):
                raise ValueError(
                    f"Invalid task_name {task_name!r}; must match ^[a-z0-9_-]{{1,48}}$"
                )
            resolved = f"/root/{task_name}"
        if pending_agent_path is not None:
            if not isinstance(pending_agent_path, str) or not PENDING_AGENT_PATH_RE.fullmatch(pending_agent_path):
                raise ValueError(
                    f"Invalid pending_agent_path {pending_agent_path!r}; must match ^/root/[a-z0-9_-]{{1,48}}$"
                )
            if resolved is not None and pending_agent_path != resolved:
                raise ValueError("task_name and pending_agent_path do not match")
            resolved = pending_agent_path
        return resolved

    def upsert_worker(
        self,
        run_id: str,
        name: str,
        *,
        role: str,
        agent_id: str | None = None,
        task_name: str | None = None,
        pending_agent_path: str | None = None,
        status: str = "waiting",
        workspace_id: str | None = None,
        current_task: str = "",
        stall_threshold_sec: int | None = None,
        heartbeat_at: float | None = None,
        worker_id: str | None = None,
    ) -> dict[str, Any]:
        if agent_id is not None:
            if not isinstance(agent_id, str) or not agent_id.strip():
                raise ValueError("agent_id must be non-empty")
        resolved_pending_path = self.resolve_pending_agent_path(
            task_name=task_name, pending_agent_path=pending_agent_path
        )
        if agent_id is not None and resolved_pending_path is not None and agent_id != resolved_pending_path:
            raise ValueError("agent_id does not match task_name / pending_agent_path")
        if role not in VALID_WORKER_ROLES:
            raise ValueError(
                f"Invalid worker role {role!r}; expected one of {sorted(VALID_WORKER_ROLES)}"
            )
        if status not in VALID_WORKER_STATUSES:
            raise ValueError(
                f"Invalid worker status {status!r}; expected one of {sorted(VALID_WORKER_STATUSES)}"
            )
        now = float(heartbeat_at) if heartbeat_at is not None else time.time()
        threshold = (
            int(stall_threshold_sec)
            if stall_threshold_sec is not None
            else default_stall_threshold(self.settings.stall_sec, role)
        )
        if threshold <= 0:
            raise ValueError(f"stall_threshold_sec must be > 0, got {threshold}")

        with self.transaction() as conn:
            run_row = conn.execute(
                "SELECT workflow_version, mode FROM runs WHERE id = ?;", (run_id,)
            ).fetchone()
            if run_row is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if resolved_pending_path is not None and run_row["workflow_version"] != 5:
                raise ValueError("Pre-spawn task_name/pending_agent_path requires workflow5")
            if resolved_pending_path is not None:
                dup = conn.execute(
                    """
                    SELECT name FROM workers
                    WHERE run_id = ? AND name != ?
                      AND (pending_agent_path = ? OR agent_id = ?)
                    LIMIT 1;
                    """,
                    (run_id, name, resolved_pending_path, resolved_pending_path),
                ).fetchone()
                if dup is not None:
                    raise ValueError(
                        f"Duplicate task_name / agent path {resolved_pending_path!r} in run {run_id} (already used by {dup['name']!r})"
                    )

            existing = conn.execute(
                "SELECT * FROM workers WHERE run_id = ? AND name = ?;",
                (run_id, name),
            ).fetchone()

            if existing is not None:
                if existing["agent_id"] is not None:
                    if agent_id is not None and agent_id != existing["agent_id"]:
                        raise ValueError("Native agent binding is immutable; register a new worker name")
                    if resolved_pending_path is not None and resolved_pending_path != existing["agent_id"]:
                        raise ValueError("Native agent binding is immutable; register a new worker name")
                    final_agent_id: str | None = existing["agent_id"]
                    final_pending_path: str | None = None
                else:
                    unsettled = conn.execute(
                        "SELECT 1 FROM native_actions WHERE run_id = ? AND recipient = ? AND status IN ('claimed','invoking','needs_reconciliation') LIMIT 1;",
                        (run_id, name),
                    ).fetchone()
                    if unsettled is not None:
                        if agent_id is not None or (
                            resolved_pending_path is not None
                            and resolved_pending_path != existing["pending_agent_path"]
                        ):
                            from orchestrator.native_actions import NativeActionConflictError
                            raise NativeActionConflictError(
                                f"Worker {name!r} has an unsettled native action requiring completion or reconciliation"
                            )
                    if agent_id is not None:
                        if (
                            existing["pending_agent_path"] is not None
                            and agent_id != existing["pending_agent_path"]
                        ):
                            raise ValueError(
                                f"agent_id {agent_id!r} does not match pre-frozen path {existing['pending_agent_path']!r}"
                            )
                        final_agent_id = agent_id
                        final_pending_path = None
                    else:
                        if (
                            existing["pending_agent_path"] is not None
                            and resolved_pending_path is not None
                            and resolved_pending_path != existing["pending_agent_path"]
                        ):
                            active_step = conn.execute(
                                "SELECT 1 FROM workflow_steps WHERE run_id = ? AND (owner = ? OR verifier = ?) AND state != 'planned' LIMIT 1;",
                                (run_id, name, name),
                            ).fetchone()
                            if active_step is not None:
                                raise ValueError(
                                    f"Cannot change pre-frozen path for worker {name!r} on an active workflow step"
                                )
                        final_agent_id = None
                        final_pending_path = (
                            resolved_pending_path
                            if resolved_pending_path is not None
                            else existing["pending_agent_path"]
                        )

                self._reject_pending(conn, existing["id"])
                if existing["status"] == "killed" and status != "killed":
                    raise ValueError(
                        f"Worker {name!r} is killed and cannot transition to {status!r}"
                    )
                resolved_ws = workspace_id if workspace_id is not None else existing["workspace_id"]
                conn.execute(
                    """
                    UPDATE workers
                    SET agent_id = ?, pending_agent_path = ?, role = ?, status = ?, workspace_id = ?, current_task = ?,
                        last_heartbeat_at = ?, stall_threshold_sec = ?,
                        stalled_alerted = 0, updated_at = ?
                    WHERE id = ?;
                    """,
                    (
                        final_agent_id,
                        final_pending_path,
                        role,
                        status,
                        resolved_ws,
                        current_task if current_task else existing["current_task"],
                        now,
                        threshold,
                        now,
                        existing["id"],
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM workers WHERE id = ?;", (existing["id"],)
                ).fetchone()
                assert row is not None
                return _worker_from_row(row)

            resolved_ws = workspace_id
            if resolved_ws is None:
                ws_row = conn.execute(
                    """
                    SELECT id FROM workspaces
                    WHERE run_id = ? AND worker_name = ? AND status != 'cleaned'
                    ORDER BY created_at DESC LIMIT 1;
                    """,
                    (run_id, name),
                ).fetchone()
                if ws_row is not None:
                    resolved_ws = ws_row["id"]

            wid = worker_id or _new_id("wrk")
            final_pending = None if agent_id is not None else resolved_pending_path
            conn.execute(
                """
                INSERT INTO workers (
                    id, run_id, name, role, agent_id, pending_agent_path, status, workspace_id, current_task,
                    last_heartbeat_at, stall_threshold_sec, stalled_alerted,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?);
                """,
                (
                    wid,
                    run_id,
                    name,
                    role,
                    agent_id,
                    final_pending,
                    status,
                    resolved_ws,
                    current_task,
                    now,
                    threshold,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM workers WHERE id = ?;", (wid,)).fetchone()
            assert row is not None
            return _worker_from_row(row)

    @staticmethod
    def _reject_pending(conn, worker_id):
        if conn.execute("SELECT 1 FROM worker_controls WHERE worker_id = ? AND status = 'pending'", (worker_id,)).fetchone():
            raise ValueError("Worker has a pending control request; acknowledge it first")

    def request_worker_control(self, worker_id: str, status: str) -> dict[str, Any]:
        if status not in {"stopped", "killed"}:
            raise ValueError("Control status must be stopped or killed")
        with self.transaction() as conn:
            worker = self._resolve_worker_in_tx(conn, worker_id=worker_id)
            if not worker["agent_id"]:
                raise ValueError("Worker has no native agent_id binding")
            if conn.execute("SELECT status FROM runs WHERE id = ?", (worker["run_id"],)).fetchone()[0] != "active":
                raise ValueError("Run is not active")
            pending = conn.execute("SELECT * FROM worker_controls WHERE worker_id = ? AND status = 'pending'", (worker_id,)).fetchone()
            if pending:
                if pending["requested_status"] == status:
                    return dict(pending)
                raise ValueError("Conflicting pending control request")
            if worker["status"] == "killed":
                raise ValueError("Killed worker is terminal")
            request_id = _new_id("ctl")
            conn.execute("INSERT INTO worker_controls VALUES (?, ?, ?, ?, ?, 'pending', NULL, ?, NULL)",
                         (request_id, worker["run_id"], worker_id, worker["agent_id"], status, time.time()))
            return dict(conn.execute("SELECT * FROM worker_controls WHERE id = ?", (request_id,)).fetchone())

    # History marker appended to a post-close confirmed spawn_agent row once the member is explicitly
    # confirmed stopped/killed.  The guard is explicit state, not a timestamp comparison, so unrelated
    # worker writes (re-register, status 'waiting', workspace_create, metadata sync) never lift it.
    POST_CLOSE_STOP_CONFIRMED = "post_close_stop_confirmed"

    @classmethod
    def _post_close_spawn_rows(
        cls, conn: sqlite3.Connection, run_id: str, worker_name: str
    ) -> list[tuple[sqlite3.Row, list[Any]]]:
        """Confirmed spawn_agent rows kept on a finished run whose member is not yet confirmed stopped."""
        rows = conn.execute(
            """
            SELECT action_id, updated_at, history_json FROM native_actions
            WHERE run_id = ? AND recipient = ? AND action_type = 'spawn_agent'
              AND status = 'confirmed' AND history_json LIKE '%"worker_status_kept"%';
            """,
            (run_id, worker_name),
        ).fetchall()
        unconfirmed: list[tuple[sqlite3.Row, list[Any]]] = []
        for row in rows:
            try:
                history = json.loads(row["history_json"] or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(history, list):
                continue
            pending = False
            for entry in history:
                if not isinstance(entry, dict):
                    continue
                if entry.get("worker_status_kept"):
                    pending = True
                elif entry.get("operation") == cls.POST_CLOSE_STOP_CONFIRMED:
                    pending = False
            if pending:
                unconfirmed.append((row, history))
        return unconfirmed

    @classmethod
    def _post_close_confirmed_spawn_ts(
        cls, conn: sqlite3.Connection, run_id: str, worker_name: str, worker_updated_at: float | None = None
    ) -> float | None:
        """Latest post-close confirmed spawn of this member that no explicit stop confirmation followed.

        ``worker_updated_at`` is accepted for call compatibility and deliberately ignored.
        """
        del worker_updated_at
        latest: float | None = None
        for row, _history in cls._post_close_spawn_rows(conn, run_id, worker_name):
            ts = float(row["updated_at"])
            if latest is None or ts > latest:
                latest = ts
        return latest

    @classmethod
    def _confirm_post_close_spawn_stopped(
        cls, conn: sqlite3.Connection, run_id: str, worker_name: str, *, at: float, via: str
    ) -> int:
        """Record the explicit stop confirmation on every guarding spawn row (row revision untouched)."""
        marked = 0
        for row, history in cls._post_close_spawn_rows(conn, run_id, worker_name):
            history = history + [{"operation": cls.POST_CLOSE_STOP_CONFIRMED, "via": via, "at": at}]
            conn.execute(
                "UPDATE native_actions SET history_json = ? WHERE action_id = ?;",
                (json.dumps(history, ensure_ascii=False), row["action_id"]),
            )
            marked += 1
        return marked

    def post_close_spawn_unconfirmed_names(self, run_id: str) -> set[str]:
        """Member names of ``run_id`` guarded by a post-close confirmed spawn (for the web snapshot)."""
        with self.read_connection() as conn:
            names = [
                r["recipient"] for r in conn.execute(
                    """SELECT DISTINCT recipient FROM native_actions WHERE run_id = ?
                       AND action_type = 'spawn_agent' AND status = 'confirmed'
                       AND history_json LIKE '%"worker_status_kept"%';""",
                    (run_id,),
                )
            ]
            return {name for name in names if self._post_close_spawn_rows(conn, run_id, name)}

    def mark_ended_run_worker_stopped(
        self,
        worker_id: str,
        *,
        reason: str | None = None,
        expected_updated_at: float | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Human-confirmed cleanup of a leftover working/waiting member record on a finished run.

        Also permits confirming that a member whose spawn was confirmed after the run ended is now
        stopped, advancing ``workers.updated_at`` past the reconciled ``spawn_agent`` timestamp.
        Record-only: the run is over, so no control request is queued or delivered and no host process is
        touched; workspaces are left to the usual cleanup/discard guards. Returns (worker, audit message).
        """
        from orchestrator.workflow import WorkflowConflictError
        if expected_updated_at is not None and type(expected_updated_at) not in (int, float):
            raise ValueError("expected_updated_at must be the reviewed worker updated_at number")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("'reason' must be a string")
        clean_reason = (reason or "").strip() or "Confirmed by a human in the dashboard"
        now = time.time()
        with self.transaction() as conn:
            worker = self._resolve_worker_in_tx(conn, worker_id=worker_id)
            run_status = conn.execute("SELECT status FROM runs WHERE id = ?", (worker["run_id"],)).fetchone()[0]
            if run_status not in ENDED_RUN_STATUSES:
                raise WorkflowConflictError(
                    "Run is still active; request the stop through the coordinator control path instead"
                )
            previous = worker["status"]
            worker_updated_at = float(worker["updated_at"])
            post_close_spawn_ts = (
                self._post_close_confirmed_spawn_ts(
                    conn, worker["run_id"], worker["name"], worker_updated_at
                )
                if previous != "killed"
                else None
            )
            if previous not in ("working", "waiting") and not (
                previous == "stopped" and post_close_spawn_ts is not None
            ):
                raise WorkflowConflictError(f"Worker {worker['name']!r} is already {previous!r}; nothing to clear")
            if expected_updated_at is not None and worker_updated_at != float(expected_updated_at):
                raise WorkflowConflictError("Worker record changed since it was reviewed; refresh and confirm again")
            self._reject_pending(conn, worker["id"])
            new_updated_at = max(now, worker_updated_at + 1e-6)
            if post_close_spawn_ts is not None:
                new_updated_at = max(new_updated_at, post_close_spawn_ts + 1e-6)
                self._confirm_post_close_spawn_stopped(
                    conn, worker["run_id"], worker["name"], at=new_updated_at, via="dashboard"
                )
            conn.execute(
                "UPDATE workers SET status = 'stopped', stalled_alerted = 0, updated_at = ? WHERE id = ?;",
                (new_updated_at, worker["id"]),
            )
            if previous == "stopped":
                summary = f"Post-close spawn stop confirmed: {worker['name']} confirmed stopped (run {run_status})"
                detail_line = (
                    f"Human confirmed in the dashboard that member `{worker['name']}` of this {run_status} run "
                    "(whose spawn was confirmed after the run ended) is no longer running."
                )
            else:
                summary = f"Leftover member record cleared: {worker['name']} {previous} -> stopped (run {run_status})"
                detail_line = (
                    f"Human confirmed in the dashboard that member `{worker['name']}` of this {run_status} run "
                    f"is no longer running; its record moved from `{previous}` to `stopped`."
                )
            message = self.insert_board_message(
                worker["run_id"],
                sender="human",
                sender_role="human",
                msg_type="info",
                summary=summary,
                body_md="\n".join([
                    detail_line,
                    "",
                    f"- Reason: {clean_reason}",
                    "- Record-only: no control request was queued and no host process or subagent was signalled.",
                    "- Workspace files were not touched; cleanup/discard guards still apply.",
                ]),
                created_at=now,
            )
            row = conn.execute("SELECT * FROM workers WHERE id = ?;", (worker["id"],)).fetchone()
            return _worker_from_row(row), message

    def list_worker_controls(self, run_id: str) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM worker_controls WHERE run_id = ? ORDER BY created_at, id", (run_id,))]

    def worker_control_ack(self, request_id: str, outcome: str, result: str) -> dict[str, Any]:
        if outcome not in {"applied", "failed"} or not isinstance(result, str) or not result.strip():
            raise ValueError("Acknowledgement requires applied/failed and non-empty native evidence")
        with self.transaction() as conn:
            request = conn.execute("SELECT * FROM worker_controls WHERE id = ?", (request_id,)).fetchone()
            if request is None:
                raise NotFoundError(f"Control request not found: {request_id}")
            if request["status"] != "pending":
                if request["status"] == outcome and request["result"] == result:
                    return dict(request)
                raise ValueError("Contradictory control acknowledgement")
            worker = self._resolve_worker_in_tx(conn, worker_id=request["worker_id"])
            if worker["agent_id"] != request["agent_id"]:
                raise ValueError("Native agent binding changed")
            now = time.time()
            conn.execute("UPDATE worker_controls SET status = ?, result = ?, resolved_at = ? WHERE id = ?", (outcome, result, now, request_id))
            if outcome == "applied":
                self.update_worker_status(worker_id=worker["id"], status=request["requested_status"])
            return dict(conn.execute("SELECT * FROM worker_controls WHERE id = ?", (request_id,)).fetchone())

    def get_worker(self, worker_id: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (worker_id,)
            ).fetchone()
            return _worker_from_row(row) if row is not None else None

    def get_worker_by_name(self, run_id: str, name: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM workers WHERE run_id = ? AND name = ?;",
                (run_id, name),
            ).fetchone()
            return _worker_from_row(row) if row is not None else None

    def list_workers(
        self, *, run_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.read_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM workers {where_sql} ORDER BY created_at ASC, name ASC;",
                params,
            ).fetchall()
            return [_worker_from_row(r) for r in rows]

    def _resolve_worker_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        worker_id: str | None = None,
        run_id: str | None = None,
        worker_name: str | None = None,
    ) -> sqlite3.Row:
        if worker_id is not None:
            row = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (worker_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Worker not found: {worker_id}")
            return row
        if run_id is not None and worker_name is not None:
            row = conn.execute(
                "SELECT * FROM workers WHERE run_id = ? AND name = ?;",
                (run_id, worker_name),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"Worker not found in run {run_id}: {worker_name}"
                )
            return row
        raise ValueError("Specify either worker_id or both run_id and worker_name")

    def update_worker_heartbeat(
        self,
        *,
        worker_id: str | None = None,
        run_id: str | None = None,
        worker_name: str | None = None,
        current_task: str | None = None,
        status: str | None = None,
        heartbeat_at: float | None = None,
        require_working: bool = False,
    ) -> dict[str, Any]:
        if status is not None and status not in VALID_WORKER_STATUSES:
            raise ValueError(
                f"Invalid worker status {status!r}; expected one of {sorted(VALID_WORKER_STATUSES)}"
            )
        now = float(heartbeat_at) if heartbeat_at is not None else time.time()
        with self.transaction() as conn:
            existing = self._resolve_worker_in_tx(
                conn, worker_id=worker_id, run_id=run_id, worker_name=worker_name
            )
            if require_working and existing["status"] != "working":
                from orchestrator.workflow import WorkflowConflictError
                raise WorkflowConflictError(
                    f"Cannot record keepalive heartbeat for non-working worker {existing['name']!r} "
                    f"(status={existing['status']!r})"
                )
            self._reject_pending(conn, existing["id"])
            if existing["status"] in {"stopped", "killed"}:
                raise ValueError(
                    f"Cannot record heartbeat for {existing['status']} worker {existing['name']!r}"
                )
            new_status = status if status is not None else existing["status"]
            new_task = current_task if current_task is not None else existing["current_task"]
            conn.execute(
                """
                UPDATE workers
                SET status = ?, current_task = ?, last_heartbeat_at = ?,
                    stalled_alerted = 0, updated_at = ?
                WHERE id = ?;
                """,
                (new_status, new_task, now, now, existing["id"]),
            )
            row = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (existing["id"],)
            ).fetchone()
            assert row is not None
            return _worker_from_row(row)

    def update_worker_status(
        self,
        *,
        status: str,
        worker_id: str | None = None,
        run_id: str | None = None,
        worker_name: str | None = None,
        current_task: str | None = None,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        if status not in VALID_WORKER_STATUSES:
            raise ValueError(
                f"Invalid worker status {status!r}; expected one of {sorted(VALID_WORKER_STATUSES)}"
            )
        now = time.time()
        with self.transaction() as conn:
            existing = self._resolve_worker_in_tx(
                conn, worker_id=worker_id, run_id=run_id, worker_name=worker_name
            )
            self._reject_pending(conn, existing["id"])
            if existing["status"] == "killed" and status != "killed":
                raise ValueError(
                    f"Worker {existing['name']!r} is killed and cannot transition to {status!r}"
                )
            new_task = current_task if current_task is not None else existing["current_task"]
            new_ws = workspace_id if workspace_id is not None else existing["workspace_id"]
            stalled_flag = 0
            # Transitioning to working refreshes heartbeat so a freshly resumed worker isn't immediately stalled.
            new_hb = now if status == "working" else existing["last_heartbeat_at"]
            existing_updated_at = float(existing["updated_at"])
            new_updated_at = max(now, existing_updated_at + 1e-6)
            if status in {"stopped", "killed"}:
                post_close_spawn_ts = self._post_close_confirmed_spawn_ts(
                    conn, existing["run_id"], existing["name"], existing_updated_at
                )
                if post_close_spawn_ts is not None:
                    new_updated_at = max(new_updated_at, post_close_spawn_ts + 1e-6)
                    self._confirm_post_close_spawn_stopped(
                        conn, existing["run_id"], existing["name"], at=new_updated_at,
                        via=f"worker_status_update:{status}",
                    )
            conn.execute(
                """
                UPDATE workers
                SET status = ?, current_task = ?, workspace_id = ?,
                    last_heartbeat_at = ?, stalled_alerted = ?, updated_at = ?
                WHERE id = ?;
                """,
                (status, new_task, new_ws, new_hb, stalled_flag, new_updated_at, existing["id"]),
            )
            row = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (existing["id"],)
            ).fetchone()
            assert row is not None
            return _worker_from_row(row)

    def find_stalled_workers(
        self, *, now: float | None = None, run_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Return active 'working' workers whose heartbeat exceeded stall_threshold_sec and haven't alerted."""
        ts = float(now) if now is not None else time.time()
        clauses = [
            "status = 'working'",
            "run_id IN (SELECT id FROM runs WHERE status = 'active')",
            "stalled_alerted = 0",
            "(? - last_heartbeat_at) > stall_threshold_sec",
        ]
        params: list[Any] = [ts]
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        where_sql = " AND ".join(clauses)
        with self.read_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM workers WHERE {where_sql} ORDER BY last_heartbeat_at ASC;",
                params,
            ).fetchall()
            return [_worker_from_row(r) for r in rows]

    def set_worker_effort(
        self,
        run_id: str,
        worker_name: str,
        *,
        plan: dict[str, Any] | None = None,
        observation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store a normalized effort plan and/or observation on a worker (observability only)."""
        with self.transaction() as conn:
            existing = self._resolve_worker_in_tx(conn, run_id=run_id, worker_name=worker_name)
            if plan is not None:
                conn.execute("UPDATE workers SET effort_plan_json = ? WHERE id = ?;",
                             (json.dumps(plan, ensure_ascii=False), existing["id"]))
            if observation is not None:
                conn.execute("UPDATE workers SET effort_observation_json = ? WHERE id = ?;",
                             (json.dumps(observation, ensure_ascii=False), existing["id"]))
            row = conn.execute("SELECT * FROM workers WHERE id = ?;", (existing["id"],)).fetchone()
            return _worker_from_row(row)

    def touch_worker_activity(self, run_id: str, worker_name: str, *, at: float | None = None) -> bool:
        """Refresh the heartbeat of a *working* worker that just made an MCP call (no status change)."""
        ts = float(at) if at is not None else time.time()
        with self.transaction() as conn:
            changed = conn.execute(
                """
                UPDATE workers SET last_heartbeat_at = ?, stalled_alerted = 0
                WHERE run_id = ? AND name = ? AND status = 'working' AND last_heartbeat_at < ?;
                """,
                (ts, run_id, worker_name, ts),
            )
            return changed.rowcount == 1

    def mark_worker_stalled_alerted(
        self, worker_id: str, *, alerted: bool = True
    ) -> dict[str, Any]:
        now = time.time()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (worker_id,)
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Worker not found: {worker_id}")
            conn.execute(
                "UPDATE workers SET stalled_alerted = ?, updated_at = ? WHERE id = ?;",
                (1 if alerted else 0, now, worker_id),
            )
            row = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (worker_id,)
            ).fetchone()
            assert row is not None
            return _worker_from_row(row)

    def confirmed_spawn_windows(self, run_id: str) -> dict[str, tuple[float, float]]:
        """A path is reusable between runs; a confirmed spawn belongs to one invocation."""
        with self.read_connection() as conn:
            rows = conn.execute(
                """SELECT recipient, history_json, updated_at FROM native_actions
                   WHERE run_id = ? AND action_type = 'spawn_agent' AND status = 'confirmed'""",
                (run_id,),
            )
            windows = {}
            for row in rows:
                # Reconciliation can confirm a fenced claim even when begin was never recorded.
                start = next(entry["at"] for entry in reversed(json.loads(row["history_json"]))
                             if entry["operation"] in ("begin", "claim"))
                windows[row["recipient"]] = (start, row["updated_at"])
            return windows

    def update_worker_model_meta(
        self,
        worker_id: str,
        *,
        codex_thread_id: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        model_provider: str | None = None,
    ) -> dict[str, Any] | None:
        """Preserve partial observations only within the same Codex thread."""
        clean_thread_id = _clean_opt_str(codex_thread_id)
        clean_model = _clean_opt_str(model)
        clean_effort = _clean_opt_str(reasoning_effort)
        clean_provider = _clean_opt_str(model_provider)
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (worker_id,)
            ).fetchone()
            if existing is None:
                return None
            new_thread_id = clean_thread_id if clean_thread_id is not None else existing["codex_thread_id"]
            changed_thread = new_thread_id != existing["codex_thread_id"]
            new_model = clean_model if changed_thread or clean_model is not None else existing["model"]
            new_effort = clean_effort if changed_thread or clean_effort is not None else existing["reasoning_effort"]
            new_provider = clean_provider if changed_thread or clean_provider is not None else existing["model_provider"]
            if (
                new_thread_id == existing["codex_thread_id"]
                and new_model == existing["model"]
                and new_effort == existing["reasoning_effort"]
                and new_provider == existing["model_provider"]
            ):
                return _worker_from_row(existing)
            conn.execute(
                """
                UPDATE workers
                SET codex_thread_id = ?, model = ?, reasoning_effort = ?, model_provider = ?
                WHERE id = ?;
                """,
                (new_thread_id, new_model, new_effort, new_provider, worker_id),
            )
            row = conn.execute(
                "SELECT * FROM workers WHERE id = ?;", (worker_id,)
            ).fetchone()
            assert row is not None
            return _worker_from_row(row)

    @staticmethod
    def _list_worker_subagents_in_tx(
        conn: sqlite3.Connection, run_id: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT * FROM worker_subagents
            WHERE run_id = ?
            ORDER BY depth ASC, COALESCE(created_at, 0) ASC, thread_id ASC;
            """,
            (run_id,),
        ).fetchall()
        return [_worker_subagent_from_row(r) for r in rows]

    def upsert_worker_subagents(
        self,
        run_id: str,
        subagents: Iterable[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Upsert L2+ helper subagent snapshots for run_id, preserving non-null fields."""
        items = list(subagents)
        with self.transaction() as conn:
            run_row = conn.execute(
                "SELECT 1 FROM runs WHERE id = ?;", (run_id,)
            ).fetchone()
            if run_row is None:
                raise NotFoundError(f"Run not found: {run_id}")
            now = time.time()
            for item in items:
                thread_id = _clean_opt_str(item.get("thread_id"))
                parent_thread_id = _clean_opt_str(item.get("parent_thread_id"))
                if not thread_id or not parent_thread_id:
                    raise ValueError("Subagent thread_id and parent_thread_id must be non-empty strings")
                parent_worker_id = _clean_opt_str(item.get("parent_worker_id"))
                depth = int(item.get("depth", 2))
                agent_path = _clean_opt_str(item.get("agent_path")) or ""
                agent_role = _clean_opt_str(item.get("agent_role"))
                agent_nickname = _clean_opt_str(item.get("agent_nickname"))
                model = _clean_opt_str(item.get("model"))
                reasoning_effort = _clean_opt_str(item.get("reasoning_effort"))
                model_provider = _clean_opt_str(item.get("model_provider"))
                edge_status = _clean_opt_str(item.get("edge_status"))
                raw_created = item.get("created_at")
                created_at = float(raw_created) if raw_created is not None else None
                raw_updated = item.get("updated_at")
                updated_at = float(raw_updated) if raw_updated is not None else now
                conn.execute(
                    """
                    INSERT INTO worker_subagents (
                        run_id, thread_id, parent_worker_id, parent_thread_id,
                        depth, agent_path, agent_role, agent_nickname,
                        model, reasoning_effort, model_provider, edge_status,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (run_id, thread_id) DO UPDATE SET
                        parent_worker_id = COALESCE(excluded.parent_worker_id, worker_subagents.parent_worker_id),
                        parent_thread_id = excluded.parent_thread_id,
                        depth = excluded.depth,
                        agent_path = CASE WHEN excluded.agent_path != '' THEN excluded.agent_path
                                          ELSE worker_subagents.agent_path END,
                        agent_role = COALESCE(excluded.agent_role, worker_subagents.agent_role),
                        agent_nickname = COALESCE(excluded.agent_nickname, worker_subagents.agent_nickname),
                        model = COALESCE(excluded.model, worker_subagents.model),
                        reasoning_effort = COALESCE(excluded.reasoning_effort, worker_subagents.reasoning_effort),
                        model_provider = COALESCE(excluded.model_provider, worker_subagents.model_provider),
                        edge_status = COALESCE(excluded.edge_status, worker_subagents.edge_status),
                        created_at = COALESCE(excluded.created_at, worker_subagents.created_at),
                        updated_at = excluded.updated_at;
                    """,
                    (
                        run_id,
                        thread_id,
                        parent_worker_id,
                        parent_thread_id,
                        depth,
                        agent_path,
                        agent_role,
                        agent_nickname,
                        model,
                        reasoning_effort,
                        model_provider,
                        edge_status,
                        created_at,
                        updated_at,
                    ),
                )
            return self._list_worker_subagents_in_tx(conn, run_id)

    def list_worker_subagents(self, run_id: str) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            return self._list_worker_subagents_in_tx(conn, run_id)

    # ------------------------------------------------------------------
    # Board Messages & Read Cursors
    # ------------------------------------------------------------------

    def insert_board_message(
        self,
        run_id: str,
        *,
        sender: str,
        sender_role: str = "",
        channel: str = "main",
        mentions: list[str] | str | None = None,
        msg_type: str = "info",
        summary: str = "",
        body_md: str = "",
        created_at: float | None = None,
    ) -> dict[str, Any]:
        if msg_type not in VALID_MSG_TYPES:
            raise ValueError(
                f"Invalid msg_type {msg_type!r}; expected one of {sorted(VALID_MSG_TYPES)}"
            )
        mentions_json = _json_dumps(mentions, "[]")
        ts = float(created_at) if created_at is not None else time.time()
        resolved_channel = channel.strip() or "main"

        with self.transaction() as conn:
            run_row = conn.execute(
                "SELECT status FROM runs WHERE id = ?;", (run_id,)
            ).fetchone()
            if run_row is None:
                raise NotFoundError(f"Run not found: {run_id}")
            if msg_type == "human" and sender == "human" and run_row["status"] != "active":
                from orchestrator.workflow import WorkflowConflictError
                raise WorkflowConflictError("Run is not active; this human message cannot be delivered")

            cur = conn.execute(
                """
                INSERT INTO board_messages (
                    run_id, channel, sender, sender_role,
                    mentions_json, msg_type, summary, body_md, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    run_id,
                    resolved_channel,
                    sender,
                    sender_role,
                    mentions_json,
                    msg_type,
                    summary,
                    body_md,
                    ts,
                ),
            )
            seq = int(cur.lastrowid)
            conn.execute(
                "UPDATE runs SET updated_at = ? WHERE id = ?;", (ts, run_id)
            )
            row = conn.execute(
                "SELECT * FROM board_messages WHERE seq = ?;", (seq,)
            ).fetchone()
            assert row is not None
            return _board_message_from_row(row)

    def get_board_message(self, seq: int) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM board_messages WHERE seq = ?;", (int(seq),)
            ).fetchone()
            return _board_message_from_row(row) if row is not None else None

    def board_message_range(self, run_id: str) -> dict[str, int | None]:
        # One statement pins the export bound and expected count even with interleaved runs.
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT MIN(seq) AS first_seq, MAX(seq) AS last_seq, COUNT(*) AS count "
                "FROM board_messages WHERE run_id = ?", (run_id,),
            ).fetchone()
            return dict(row)

    def query_board_messages(
        self,
        run_id: str,
        *,
        since_seq: int = 0,
        before_seq: int | None = None,
        through_seq: int | None = None,
        newest_first: bool = False,
        channel: str | None = None,
        mention: str | None = None,
        msg_type: str | None = None,
        limit: int | None = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["run_id = ?", "seq > ?"]
        params: list[Any] = [run_id, max(0, int(since_seq))]
        if before_seq is not None:
            clauses.append("seq < ?")
            params.append(before_seq)
        if through_seq is not None:
            clauses.append("seq <= ?")
            params.append(through_seq)

        if channel is not None and channel.strip() not in ("", "all"):
            clauses.append("channel = ?")
            params.append(channel.strip())
        if msg_type is not None and msg_type.strip():
            clauses.append("msg_type = ?")
            params.append(msg_type.strip())
        if mention is not None and mention.lstrip("@").strip():
            target = mention.lstrip("@").strip()
            clauses.append(
                "EXISTS (SELECT 1 FROM json_each(mentions_json) WHERE value = ?)"
            )
            params.append(target)

        where_sql = " AND ".join(clauses)
        limit_sql = ""
        if limit is not None:
            limit_sql = " LIMIT ?"
            params.append(max(1, int(limit)))
        order = "DESC" if newest_first else "ASC"
        with self.read_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM board_messages WHERE {where_sql} ORDER BY seq {order}{limit_sql};",
                params,
            ).fetchall()
            return [_board_message_from_row(r) for r in rows]

    def get_read_cursor(
        self, run_id: str, reader_name: str, channel: str = "main"
    ) -> int:
        with self.read_connection() as conn:
            row = conn.execute(
                """
                SELECT last_seq FROM read_cursors
                WHERE run_id = ? AND reader_name = ? AND channel = ?;
                """,
                (run_id, reader_name, channel),
            ).fetchone()
            return int(row["last_seq"]) if row is not None else 0

    def list_read_cursors(self, run_id: str) -> dict[tuple[str, str], int]:
        with self.read_connection() as conn:
            rows = conn.execute(
                "SELECT reader_name, channel, last_seq FROM read_cursors WHERE run_id = ?;",
                (run_id,),
            ).fetchall()
            return {(r["reader_name"], r["channel"]): int(r["last_seq"]) for r in rows}

    def set_read_cursor(
        self,
        run_id: str,
        reader_name: str,
        channel: str = "main",
        last_seq: int = 0,
    ) -> int:
        now = time.time()
        seq_val = max(0, int(last_seq))
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO read_cursors (run_id, reader_name, channel, last_seq, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (run_id, reader_name, channel)
                DO UPDATE SET
                    last_seq = MAX(read_cursors.last_seq, excluded.last_seq),
                    updated_at = excluded.updated_at;
                """,
                (run_id, reader_name, channel, seq_val, now),
            )
            row = conn.execute(
                """
                SELECT last_seq FROM read_cursors
                WHERE run_id = ? AND reader_name = ? AND channel = ?;
                """,
                (run_id, reader_name, channel),
            ).fetchone()
            return int(row["last_seq"]) if row is not None else seq_val

    def list_channels(self, run_id: str) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    channel,
                    COUNT(*) AS message_count,
                    MAX(seq) AS latest_seq,
                    MAX(created_at) AS last_message_at
                FROM board_messages
                WHERE run_id = ?
                GROUP BY channel
                ORDER BY MIN(seq) ASC;
                """,
                (run_id,),
            ).fetchall()
            return [
                {
                    "channel": r["channel"],
                    "message_count": int(r["message_count"]),
                    "latest_seq": int(r["latest_seq"]),
                    "last_message_at": r["last_message_at"],
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Session Run Bindings (M9 Lifecycle Hooks)
    # ------------------------------------------------------------------

    @staticmethod
    def _session_binding_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": row["session_id"],
            "run_id": row["run_id"],
            "project_root": row["project_root"],
            "last_stop_blocked_key": row["last_stop_blocked_key"],
            "updated_at": row["updated_at"],
            "is_primary": bool(row["is_primary"]),
        }

    @staticmethod
    def _next_session_seq(conn: sqlite3.Connection, session_id: str) -> int:
        return int(conn.execute(
            "SELECT COALESCE(MAX(session_seq), 0) + 1 FROM runs WHERE session_id = ?", (session_id,)
        ).fetchone()[0])

    _SESSION_BINDING_ORDER = """
        ORDER BY b.is_primary DESC, (r.status = 'active') DESC, r.session_seq DESC, b.updated_at DESC, b.rowid DESC
    """

    @staticmethod
    def _session_binding_row(
        conn: sqlite3.Connection, session_id: str, run_id: str | None
    ) -> sqlite3.Row | None:
        if run_id is not None:
            return conn.execute(
                "SELECT * FROM session_run_bindings WHERE session_id = ? AND run_id = ?",
                (session_id, run_id),
            ).fetchone()
        return conn.execute("""
            SELECT b.* FROM session_run_bindings AS b LEFT JOIN runs AS r ON r.id = b.run_id
            WHERE b.session_id = ? AND b.is_primary = 1
        """ + Database._SESSION_BINDING_ORDER + " LIMIT 1", (session_id,)).fetchone()

    def _upsert_session_binding_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        run_id: str,
        project_root: str,
        now: float | None = None,
        is_primary: bool = True,
    ) -> dict[str, Any]:
        ts = float(now) if now is not None else time.time()
        run_status_row = conn.execute("SELECT status FROM runs WHERE id = ?;", (run_id,)).fetchone()
        target_is_active = run_status_row is not None and run_status_row["status"] == "active"
        effective_primary = bool(is_primary and target_is_active)
        if effective_primary:
            conn.execute(
                "UPDATE session_run_bindings SET is_primary = 0 WHERE session_id = ? AND run_id != ?;",
                (session_id, run_id),
            )
        conn.execute("""
            INSERT INTO session_run_bindings (session_id, run_id, project_root, updated_at, is_primary)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (session_id, run_id) DO UPDATE SET
                project_root = excluded.project_root, updated_at = excluded.updated_at,
                is_primary = excluded.is_primary
        """, (session_id, run_id, self._normalize_root(project_root), ts, int(effective_primary)))
        row = self._session_binding_row(conn, session_id, run_id)
        assert row is not None
        return self._session_binding_from_row(row)

    def upsert_session_binding(
        self,
        session_id: str,
        run_id: str,
        project_root: str | Path | None = None,
        *,
        is_primary: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        clean_session = session_id.strip()
        clean_run = run_id.strip()
        with self.transaction() as conn:
            run_row = conn.execute("""
                SELECT r.session_id, p.root_path FROM runs AS r JOIN projects AS p ON p.id = r.project_id
                WHERE r.id = ?
            """, (clean_run,)).fetchone()
            if run_row is None:
                raise NotFoundError(f"Run not found: {clean_run}")
            if not run_row["session_id"]:
                conn.execute(
                    "UPDATE runs SET session_id = ?, session_seq = ? WHERE id = ?",
                    (clean_session, self._next_session_seq(conn, clean_session), clean_run),
                )
            resolved_root = run_row["root_path"]
            if project_root is not None and str(project_root).strip():
                resolved_root = str(project_root)
            return self._upsert_session_binding_in_tx(
                conn, session_id=clean_session, run_id=clean_run,
                project_root=resolved_root, is_primary=is_primary,
            )

    def get_session_binding(self, session_id: str, run_id: str | None = None) -> dict[str, Any] | None:
        if not isinstance(session_id, str) or not session_id.strip():
            return None
        with self.read_connection() as conn:
            row = self._session_binding_row(conn, session_id.strip(), run_id)
            return self._session_binding_from_row(row) if row is not None else None

    def list_session_bindings(self, session_id: str) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            rows = conn.execute("""
                SELECT b.* FROM session_run_bindings AS b LEFT JOIN runs AS r ON r.id = b.run_id
                WHERE b.session_id = ?
            """ + self._SESSION_BINDING_ORDER, (session_id.strip(),))
            return [self._session_binding_from_row(row) for row in rows]

    def update_session_stop_blocked_key(
        self, session_id: str, blocked_key: str | None, *, run_id: str | None = None
    ) -> dict[str, Any]:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        clean_session = session_id.strip()
        with self.transaction() as conn:
            existing = self._session_binding_row(conn, clean_session, run_id)
            if existing is None:
                raise NotFoundError(f"Session binding not found: {clean_session}")
            bound_run_id = existing["run_id"]
            conn.execute("""
                UPDATE session_run_bindings SET last_stop_blocked_key = ?
                WHERE session_id = ? AND run_id = ?
            """, (blocked_key, clean_session, bound_run_id))
            row = self._session_binding_row(conn, clean_session, bound_run_id)
            assert row is not None
            return self._session_binding_from_row(row)

    def upsert_session_turn(
        self,
        session_id: str,
        turn_id: str,
        *,
        cwd: str,
        prompt_preview: str,
        active_run_id: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        if not isinstance(turn_id, str) or not turn_id.strip():
            raise ValueError("turn_id must be a non-empty string")
        clean_session, clean_turn = session_id.strip(), turn_id.strip()
        clean_model = _clean_opt_str(model)
        clean_effort = _clean_opt_str(reasoning_effort)
        with self.transaction() as conn:
            now = time.time()
            claimed_by = conn.execute("""
                SELECT id FROM runs WHERE session_id = ? AND turn_id = ?
                ORDER BY session_seq DESC LIMIT 1
            """, (clean_session, clean_turn)).fetchone()
            if claimed_by is not None:
                active_run_id = claimed_by["id"]
            conn.execute("""
                INSERT INTO session_turns
                    (session_id, turn_id, cwd, prompt_preview, active_run_id, model, reasoning_effort, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (session_id, turn_id) DO UPDATE SET
                    cwd = excluded.cwd, prompt_preview = excluded.prompt_preview,
                    active_run_id = CASE WHEN ? THEN excluded.active_run_id
                                         ELSE COALESCE(session_turns.active_run_id, excluded.active_run_id) END,
                    model = COALESCE(excluded.model, session_turns.model),
                    reasoning_effort = COALESCE(excluded.reasoning_effort, session_turns.reasoning_effort),
                    updated_at = excluded.updated_at
            """, (clean_session, clean_turn, cwd, prompt_preview, active_run_id,
                  clean_model, clean_effort, now, now, claimed_by is not None))
            row = conn.execute(
                "SELECT * FROM session_turns WHERE session_id = ? AND turn_id = ?",
                (clean_session, clean_turn),
            ).fetchone()
            assert row is not None
            return dict(row)

    def update_session_turn_model(
        self,
        session_id: str,
        turn_id: str,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any] | None:
        """Fill missing model / reasoning_effort on an existing session_turns row."""
        if not isinstance(session_id, str) or not session_id.strip():
            return None
        if not isinstance(turn_id, str) or not turn_id.strip():
            return None
        clean_session, clean_turn = session_id.strip(), turn_id.strip()
        clean_model = _clean_opt_str(model)
        clean_effort = _clean_opt_str(reasoning_effort)
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM session_turns WHERE session_id = ? AND turn_id = ?;",
                (clean_session, clean_turn),
            ).fetchone()
            if existing is None:
                return None
            cur_model = _clean_opt_str(existing["model"])
            cur_effort = _clean_opt_str(existing["reasoning_effort"])
            new_model = cur_model if cur_model is not None else clean_model
            model_matches = cur_model is None or clean_model is None or cur_model == clean_model
            new_effort = (
                clean_effort
                if (cur_effort is None and clean_effort is not None and model_matches)
                else cur_effort
            )
            if new_model == existing["model"] and new_effort == existing["reasoning_effort"]:
                return dict(existing)
            now = time.time()
            conn.execute(
                """
                UPDATE session_turns
                SET model = ?, reasoning_effort = ?, updated_at = ?
                WHERE session_id = ? AND turn_id = ?;
                """,
                (new_model, new_effort, now, clean_session, clean_turn),
            )
            row = conn.execute(
                "SELECT * FROM session_turns WHERE session_id = ? AND turn_id = ?;",
                (clean_session, clean_turn),
            ).fetchone()
            assert row is not None
            return dict(row)

    def list_run_session_turns(self, run: dict[str, Any]) -> list[dict[str, Any]]:
        session_id = run["session_id"]
        if session_id is None:
            return []
        with self.read_connection() as conn:
            rows = conn.execute("""
                SELECT t.* FROM session_turns AS t
                WHERE t.session_id = ?
                  AND (t.turn_id = ? OR (t.active_run_id = ? AND NOT EXISTS (
                    SELECT 1 FROM runs AS claimed
                    WHERE claimed.session_id = t.session_id AND claimed.turn_id = t.turn_id
                  )))
                ORDER BY created_at ASC, rowid ASC
            """, (session_id, run["turn_id"], run["id"]))
            return [dict(row) for row in rows]

    def get_session_turn(self, session_id: str, turn_id: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute("SELECT * FROM session_turns WHERE session_id = ? AND turn_id = ?",
                               (session_id, turn_id)).fetchone()
            return dict(row) if row is not None else None

    def has_run_trigger(self, session_id: str, turn_id: str) -> bool:
        with self.read_connection() as conn:
            return conn.execute("SELECT 1 FROM runs WHERE session_id = ? AND turn_id = ? LIMIT 1",
                                (session_id, turn_id)).fetchone() is not None

    def list_session_turns(self, session_id: str) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            rows = conn.execute("""
                SELECT * FROM session_turns WHERE session_id = ?
                ORDER BY updated_at DESC, rowid DESC
            """, (session_id.strip(),))
            return [dict(row) for row in rows]
