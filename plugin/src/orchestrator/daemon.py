"""Singleton HTTP/SSE daemon server (Starlette + Uvicorn) for tri-orchestrator."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import logging
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from collections import deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, AsyncIterator

import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from orchestrator.board import BoardService
from orchestrator import __version__, codex_bridge, gc, host_features, schema_upgrade
from orchestrator.config import Settings, get_settings
from orchestrator.db import (
    ENDED_RUN_STATUSES, Database, NotFoundError, SCHEMA_VERSION, VALID_RUN_MODES, VALID_WORKER_ROLES,
    require_runtime_schema,
)
from orchestrator.inbox import InboxConflictError, request_wait
from orchestrator.workflow import WorkflowConflictError
from orchestrator.rpc_handlers import EventBus, RpcDispatcher, _compact_workspace_payload
from orchestrator.stale_monitor import StaleEvidenceMonitor
from orchestrator.watchdog import StallWatchdog
from orchestrator.workspace_mgr import (
    WORKSPACES_DIRNAME,
    WorkspaceCleanupGuardError,
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceManager,
)

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent / "web"
ALLOWED_MANUAL_WORKER_STATUSES = frozenset({"stopped", "killed"})
ALLOWED_MANUAL_RUN_STATUSES = frozenset({"archived", "failed"})
_DIRECTORY_OPENER_WAIT_SECONDS = 3.0


def _stale_role_contracts() -> list[str]:
    home = codex_bridge._resolve_codex_home()
    if home is None:
        return []
    stale = []
    for role in sorted(VALID_WORKER_ROLES):
        try:
            content = (home / "agents" / f"{role}.toml").read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            continue  # Native role installation is optional.
        except (OSError, UnicodeError) as exc:
            logger.warning("Cannot inspect installed role %s: %s", role, exc)
            continue
        marker = re.search(r"Current default is `workflow[0-9]+` \(`([0-9.]+/schema[0-9]+)`\)", content)
        if marker and marker[1] != f"{__version__}/schema{SCHEMA_VERSION}":
            stale.append(role)
    return stale


def _configure_daemon_logging(settings: Settings) -> None:
    """Route daemon and uvicorn logs to daemon.log so detached Windows processes never fail on stdout/isatty."""
    settings.ensure_data_dir()
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_tri_orch_daemon_handler", False):
            return
    file_handler = RotatingFileHandler(
        settings.daemon_log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler._tri_orch_daemon_handler = True  # type: ignore[attr-defined]
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)


def _write_pid_file(settings: Settings, *, started_at: float) -> None:
    """Atomically write daemon.pid.json metadata."""
    settings.ensure_data_dir()
    payload = {
        "pid": os.getpid(),
        "host": settings.host,
        "port": settings.port,
        "url": settings.base_url,
        "data_dir": str(settings.data_dir),
        "started_at": started_at,
    }
    tmp_path = settings.pid_path.with_suffix(".pid.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp_path, settings.pid_path)


def _remove_pid_file_if_owner(settings: Settings) -> None:
    """Remove daemon.pid.json only if it belongs to the current PID."""
    pid_path = settings.pid_path
    if not pid_path.exists():
        return
    try:
        raw = json.loads(pid_path.read_text(encoding="utf-8"))
        if int(raw.get("pid", -1)) == os.getpid():
            pid_path.unlink(missing_ok=True)
    except Exception:
        pass


def _json_error(
    status_code: int,
    detail: str,
    *,
    error_type: str = "Error",
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "ok": False,
        "detail": detail,
        "error": detail,
        "error_type": error_type,
    }
    if extra:
        body.update(extra)
    return JSONResponse(body, status_code=status_code)


def _map_exception_to_response(exc: Exception) -> JSONResponse:
    if isinstance(exc, (NotFoundError, FileNotFoundError)):
        return _json_error(404, str(exc), error_type=type(exc).__name__)
    if isinstance(exc, (WorkspaceCleanupGuardError, WorkspaceConflictError, InboxConflictError, WorkflowConflictError)):
        return _json_error(409, str(exc), error_type=type(exc).__name__)
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return _json_error(400, str(exc), error_type=type(exc).__name__)
    if isinstance(exc, WorkspaceError):
        return _json_error(500, str(exc), error_type=type(exc).__name__)
    logger.exception("Unhandled error in daemon endpoint")
    return _json_error(500, str(exc), error_type=type(exc).__name__)


async def _parse_json_body(request: Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        if allow_empty:
            return {}
        raise ValueError("Request JSON body is required")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid JSON body: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("JSON body must be an object")
    return parsed


def _format_utc_iso(ts: float | int | None) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def _safe_filename_segment(raw: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in raw)
    return cleaned.strip("-") or "run"


async def _launch_explorer(target_dir: Path, opener_tasks: set[asyncio.Task[int]]) -> bool:
    """Report whether the platform accepted the validated directory open request."""
    if os.name == "nt":
        try:
            await asyncio.to_thread(os.startfile, str(target_dir), "explore")
        except OSError as exc:
            raise RuntimeError(f"Windows Explorer could not open {target_dir}: {exc}") from exc
        return True

    command = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        process = await asyncio.to_thread(
            subprocess.Popen,
            [command, str(target_dir)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except OSError as exc:
        raise RuntimeError(f"Failed to start {command} for {target_dir}: {exc}") from exc

    async def wait_for_exit() -> int:
        # asyncio's subprocess transport can kill the detached file manager on shutdown.
        while (code := process.poll()) is None:
            await asyncio.sleep(0.1)
        if code != 0:
            logger.error("%s exited with status %d while opening %s", command, code, target_dir)
        return code

    # xdg-open can wait for the file manager to close; do not cancel it on HTTP timeout.
    task = asyncio.create_task(wait_for_exit())
    opener_tasks.add(task)
    task.add_done_callback(opener_tasks.discard)
    done, _ = await asyncio.wait({task}, timeout=_DIRECTORY_OPENER_WAIT_SECONDS)
    code = task.result() if done else process.poll()
    if code is None:
        return False
    if code != 0:
        raise WorkspaceError(f"{command} exited with status {code} while opening {target_dir}")
    return True


_RUN_MODE_LABELS: dict[str, str] = {
    "boost": "极速模式",
    "teamwork": "协同模式",
    "swarm": "蜂窝模式",
}
_RUN_STATUS_LABELS: dict[str, str] = {
    "active": "进行中",
    "completed": "已完成",
    "failed": "已失败",
    "archived": "已归档",
}
_TASK_PACKET_STATUS_LABELS: dict[str, str] = {
    "active": "生效中",
    "frozen": "已冻结",
    "draft_review": "待确认（规划门）",
    "completed": "已完成",
    "archived": "已归档",
    "superseded": "已替换",
    "draft": "草稿",
}
_WORKER_STATUS_LABELS: dict[str, str] = {
    "waiting": "待命",
    "working": "执行中",
    "stopped": "已暂停",
    "killed": "已终止",
}
_ROLE_LABELS: dict[str, str] = {
    "coordinator": "主协调者",
    "interviewer": "需求访谈",
    "planner": "架构规划",
    "investigator": "代码勘探",
    "coder": "开发实现",
    "verifier": "独立验收",
    "swarm_worker": "蜂窝执行",
    "human": "人工干预",
    "system": "系统监控",
    "watchdog": "看门狗",
    "agent": "协作代理",
}
_WORKSPACE_MODE_LABELS: dict[str, str] = {
    "git_clone": "Git 本地克隆",
    "snapshot": "目录快照",
}
_WORKSPACE_STATUS_LABELS: dict[str, str] = {
    "active": "活跃",
    "verified": "已验证",
    "merged": "已合入",
    "cleaned": "已清理",
    "conflict": "有冲突",
}
_CHANNEL_LABELS: dict[str, str] = {
    "main": "主频道",
    "human": "人工",
}
_MSG_TYPE_LABELS: dict[str, str] = {
    "info": "通知",
    "handoff": "交接",
    "diff": "差异",
    "test": "测试",
    "alert": "告警",
    "human": "人工",
}


def _display_label(
    mapping: dict[str, str], value: Any, *, fallback: str | None = None
) -> str:
    raw = str(value or "").strip()
    if not raw:
        return fallback if fallback is not None else "-"
    return mapping.get(raw, raw)


def _format_model_effort(model: Any, effort: Any) -> str:
    m = str(model or "").strip()
    e = str(effort or "").strip()
    if not m:
        return "-"
    return f"{m} ({e})" if e else m


def _markdown_header(bundle: dict[str, Any]) -> str:
    """Render a localized Chinese Markdown run report while preserving raw dynamic values."""
    run = bundle["run"]
    project = bundle.get("project") or {}
    packets = bundle.get("task_packets") or []
    workers = bundle.get("workers") or []
    workspaces = bundle.get("workspaces") or []
    helper_subagents = bundle.get("helper_subagents") or []
    session_subagents = bundle.get("session_subagents") or []

    lines: list[str] = [
        f"# 三重编排器运行报告：{run.get('title') or run['id']}",
        "",
        f"- **运行 ID**：`{run['id']}`",
        f"- **编排模式**：`{_display_label(_RUN_MODE_LABELS, run.get('mode'))}`",
        f"- **运行状态**：`{_display_label(_RUN_STATUS_LABELS, run.get('status'))}`",
        f"- **所属项目**：`{project.get('name', '')}` (`{project.get('root_path', '')}`)",
        *(
            [f"- **主对话模型**：`{_format_model_effort(run.get('codex_model'), run.get('codex_reasoning_effort'))}`"]
            if run.get("codex_model")
            else []
        ),
        *(
            [f"- **触发时模型快照**：`{_format_model_effort(run.get('trigger_model'), run.get('trigger_reasoning_effort'))}`"]
            if run.get("trigger_model")
            else []
        ),
        f"- **创建时间 (UTC)**：`{_format_utc_iso(run.get('created_at'))}`",
        f"- **更新时间 (UTC)**：`{_format_utc_iso(run.get('updated_at'))}`",
        "",
    ]

    workflow = bundle.get("workflow")
    if workflow is not None:
        label = "结构化验收门禁" if run.get("workflow_version") else "旧流程，未启用结构化门禁"
        lines.extend([f"## 工作流状态（{label}）", ""])
        for step in workflow["steps"]:
            lines.append(f"- `{step['step_key']}`：`{step['state']}`；返工 {step['attempt']}/3；修订 {step['revision']}")
        for blocker in workflow["blockers"]:
            lines.append(f"- **阻塞**：{blocker}")
        if "inbox" in bundle:
            lines.append(f"- **未处置业务收件**：{bundle['inbox']['blocking_count']}")
        lines.append("")

    if packets:
        latest = packets[-1]
        lines.extend(
            [
                f"## 任务契约 (v{latest.get('version', 1)})",
                "",
                f"- **标题**：{latest.get('title', '')}",
                f"- **状态**：`{_display_label(_TASK_PACKET_STATUS_LABELS, latest.get('status'))}`",
                f"- **核心目标**：{latest.get('goal', '')}",
                "",
                "### 文件所有权矩阵",
                "",
                "```json",
                json.dumps(latest.get("file_ownership", {}), ensure_ascii=False, indent=2),
                "```",
                "",
                "### 验收标准",
                "",
            ]
        )
        criteria = latest.get("acceptance_criteria") or []
        if isinstance(criteria, list) and criteria:
            for item in criteria:
                lines.append(f"- {item}")
        else:
            lines.append("- （无）")
        lines.append("")

    lines.extend(["## 成员列表", ""])
    if workers:
        lines.append("| 名称 | 职责角色 | 模型 / 推理强度 | 状态 | 工作区 ID | 当前任务 | 最近心跳 (UTC) |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
        for w in workers:
            model_text = _format_model_effort(w.get("model"), w.get("reasoning_effort")).replace("|", "/")
            lines.append(
                f"| `{w['name']}` | `{_display_label(_ROLE_LABELS, w.get('role'))}` | "
                f"`{model_text}` | "
                f"`{_display_label(_WORKER_STATUS_LABELS, w.get('status'))}` | "
                f"`{w.get('workspace_id') or '-'}` | {str(w.get('current_task') or '').replace('|', '/')} | "
                f"`{_format_utc_iso(w.get('last_heartbeat_at'))}` |"
            )
    else:
        lines.append("_暂无已注册成员。_")
    lines.append("")

    if helper_subagents or session_subagents:
        lines.extend(["## 辅助子代理（L2+ 与未登记原生子代理）", ""])
        lines.append("| 归属 | 层级 | 路径 / 昵称 | 角色 | 模型 / 推理强度 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for sub in (*helper_subagents, *session_subagents):
            parent_name = sub.get("parent_worker_name") or "coordinator"
            owner_text = (
                "主会话（未登记）"
                if sub.get("registered") is False and parent_name == "coordinator"
                else f"`{str(parent_name).replace('|', '/')}`"
            )
            depth = sub.get("depth")
            depth_text = f"L{depth}" if depth is not None else "-"
            raw_path = str(sub.get("agent_path") or sub.get("thread_id") or "-").replace("|", "/")
            nickname = str(sub.get("agent_nickname") or "").strip().replace("|", "/")
            path_text = f"`{raw_path}` ({nickname})" if nickname else f"`{raw_path}`"
            role_text = _display_label(_ROLE_LABELS, sub.get("agent_role"), fallback="-").replace("|", "/")
            model_text = _format_model_effort(sub.get("model"), sub.get("reasoning_effort")).replace("|", "/")
            lines.append(f"| {owner_text} | `{depth_text}` | {path_text} | `{role_text}` | `{model_text}` |")
        lines.append("")

    lines.extend(["## 隔离工作区", ""])
    if workspaces:
        lines.append("| ID | 所属成员 | 隔离模式 | 状态 | 分支 | 端口 | 本地路径 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
        for ws in workspaces:
            lines.append(
                f"| `{ws['id']}` | `{ws['worker_name']}` | "
                f"`{_display_label(_WORKSPACE_MODE_LABELS, ws.get('mode'))}` | "
                f"`{_display_label(_WORKSPACE_STATUS_LABELS, ws.get('status'))}` | "
                f"`{ws.get('branch_name') or '-'}` | `{ws.get('assigned_port') or '-'}` | "
                f"`{ws['path']}` |"
            )
    else:
        lines.append("_暂无隔离工作区。_")
    lines.append("")

    lines.extend(["## 消息板 (`#seq`)", ""])
    span = bundle.get("message_range")
    if span:
        bounds = f"（#{span['first_seq']} – #{span['last_seq']}）" if span["count"] else ""
        lines.extend([f"共 {span['count']} 条{bounds}", ""])
    return "\n".join(lines) + "\n"


def _markdown_messages(messages: list[dict[str, Any]]) -> str:
    lines = []
    if messages:
        for msg in messages:
            mentions = ", ".join(f"@{m}" for m in (msg.get("mentions") or []))
            channel_label = _display_label(_CHANNEL_LABELS, msg.get("channel"))
            role_label = _display_label(
                _ROLE_LABELS, msg.get("sender_role") or "agent", fallback="协作代理"
            )
            msg_type_label = _display_label(_MSG_TYPE_LABELS, msg.get("msg_type"))
            lines.extend(
                [
                    f"### #{msg['seq']} [{channel_label}] {msg['sender']}（{role_label}）— `{msg_type_label}`",
                    f"- **时间 (UTC)**：`{_format_utc_iso(msg.get('created_at'))}`",
                    *( [f"- **@提及**：{mentions}"] if mentions else [] ),
                    *( [f"- **摘要**：{msg['summary']}"] if msg.get("summary") else [] ),
                    "",
                    msg.get("body_md") or msg.get("summary") or "",
                    "",
                ]
            )
    else:
        lines.append("_暂无消息记录。_")
    lines.append("")
    return "\n".join(lines)


def build_markdown_report(bundle: dict[str, Any]) -> str:
    return _markdown_header(bundle) + _markdown_messages(bundle.get("messages") or [])


def _message_page(db: Database, run_id: str, *, before_seq: int | None, since_seq: int | None,
                  through_seq: int | None) -> dict[str, Any]:
    older = since_seq is None
    rows = db.query_board_messages(run_id, since_seq=since_seq or 0, before_seq=before_seq,
                                   through_seq=through_seq, newest_first=older, limit=101)
    messages = rows[:100]
    if older:
        messages.reverse()
    return {
        "messages": messages,
        "message_page": {
            "direction": "older" if older else "newer",
            "first_seq": messages[0]["seq"] if messages else None,
            "last_seq": messages[-1]["seq"] if messages else None,
            "has_more": len(rows) > 100,
        },
    }


def _export_pages(db: Database, run_id: str, span: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
    first = last = None
    count = 0
    while last != span["last_seq"]:
        page = db.query_board_messages(run_id, since_seq=last or 0, through_seq=span["last_seq"], limit=1000)
        if not page:
            break
        for msg in page:
            if msg["run_id"] != run_id or not (last or 0) < msg["seq"] <= span["last_seq"]:
                raise RuntimeError(f"Invalid export ordering or run: {run_id}, #{msg['seq']}")
            first = first or msg["seq"]
            last = msg["seq"]
        count += len(page)
        yield page
    if (first, last, count) != (span["first_seq"], span["last_seq"], span["count"]):
        raise RuntimeError(f"Incomplete export for {run_id}: expected {span}, read {count} through #{last}")


def _export_response(db: Database, bundle: dict[str, Any], fmt: str) -> StreamingResponse:
    # Validate the complete file before sending HTTP 200; spill large reports to an auto-removed file.
    run_id = bundle["run"]["id"]
    span = bundle["message_range"]
    out = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
    try:
        pages = _export_pages(db, run_id, span)
        if fmt == "json":
            out.write(json.dumps(bundle, ensure_ascii=False)[:-1].encode("utf-8") + b',"messages":[')
            for i, page in enumerate(pages):
                if i:
                    out.write(b",")
                out.write(json.dumps(page, ensure_ascii=False)[1:-1].encode("utf-8"))
            out.write(b"]}")
        else:
            out.write(_markdown_header(bundle).encode("utf-8"))
            for page in pages:
                out.write(_markdown_messages(page).encode("utf-8"))
            if not span["count"]:
                out.write(_markdown_messages([]).encode("utf-8"))
        length = out.tell()
        out.seek(0)
        short = _safe_filename_segment(run_id[:16])
        return StreamingResponse(
            iter(lambda: out.read(128 * 1024), b""),
            media_type="application/json" if fmt == "json" else "text/markdown",
            headers={"Content-Disposition": f'attachment; filename="tri-orchestrator-run-{short}.{fmt}"',
                     "Content-Length": str(length)},
            background=BackgroundTask(out.close),
        )
    except BaseException:
        out.close()
        raise


def _resolve_live_model_fields(
    live: dict[str, Any] | None,
    stored: dict[str, Any],
) -> tuple[str | None, str | None, str | None, str | None]:
    """Resolve model metadata preferring live Codex state, falling back safely to snapshots."""
    stored_model = stored.get("model")
    stored_effort = stored.get("reasoning_effort")
    stored_provider = stored.get("model_provider")
    if live is None:
        return (
            stored_model,
            stored_effort,
            stored_provider,
            "snapshot" if stored_model else None,
        )

    live_model = live.get("model")
    live_effort = live.get("reasoning_effort")
    live_provider = live.get("model_provider")
    model = live_model if live_model is not None else stored_model
    same_or_fallback = live_model is None or stored_model is None or live_model == stored_model
    reasoning_effort = live_effort if live_effort is not None else (stored_effort if same_or_fallback else None)
    model_provider = live_provider if live_provider is not None else (stored_provider if same_or_fallback else None)
    model_source = "live" if live_model else ("snapshot" if stored_model else None)
    return model, reasoning_effort, model_provider, model_source


def _collect_worker_subagents(
    worker_id: str,
    worker_name: str,
    worker_thread_id: str | None,
    *,
    children_by_parent: dict[str, list[dict[str, Any]]],
    stored_for_worker: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    live_desc_by_id: dict[str, dict[str, Any]] = {}
    if worker_thread_id:
        queue = deque(children_by_parent.get(worker_thread_id, []))
        seen = {worker_thread_id}
        while queue:
            child = queue.popleft()
            tid = child["thread_id"]
            if tid in seen:
                continue
            seen.add(tid)
            if (child.get("depth") or 0) >= 2:
                live_desc_by_id[tid] = child
            queue.extend(children_by_parent.get(tid, []))

    result: list[dict[str, Any]] = []
    for tid in set(live_desc_by_id) | set(stored_for_worker):
        live = live_desc_by_id.get(tid)
        stored = stored_for_worker.get(tid) or {}
        model, reasoning_effort, model_provider, model_source = _resolve_live_model_fields(live, stored)
        src = live if live is not None else stored
        edge_status = (
            live.get("edge_status")
            if live is not None and live.get("edge_status") is not None
            else stored.get("edge_status")
        )
        result.append({
            "thread_id": tid,
            "parent_thread_id": src.get("parent_thread_id") if src.get("parent_thread_id") is not None else stored.get("parent_thread_id"),
            "parent_worker_id": worker_id,
            "parent_worker_name": worker_name,
            "depth": src.get("depth") if src.get("depth") is not None else stored.get("depth"),
            "agent_path": (src.get("agent_path") if src.get("agent_path") is not None else stored.get("agent_path")) or "",
            "agent_role": src.get("agent_role") if src.get("agent_role") is not None else stored.get("agent_role"),
            "agent_nickname": src.get("agent_nickname") if src.get("agent_nickname") is not None else stored.get("agent_nickname"),
            "model": model,
            "reasoning_effort": reasoning_effort,
            "model_provider": model_provider,
            "edge_status": edge_status,
            "status": edge_status,
            "model_source": model_source,
            "created_at": src.get("created_at") if src.get("created_at") is not None else stored.get("created_at"),
            "updated_at": src.get("updated_at") if src.get("updated_at") is not None else stored.get("updated_at"),
        })
    result.sort(
        key=lambda s: (
            int(s.get("depth") or 0),
            float(s.get("created_at") or 0.0),
            str(s.get("thread_id") or ""),
        )
    )
    return result


def _collect_session_subagents(
    database: Database,
    dashboard_run: dict[str, Any],
    session_id: str,
    live_tree: list[dict[str, Any]],
    *,
    children_by_parent: dict[str, list[dict[str, Any]]],
    matched_worker_thread_ids: set[str],
) -> list[dict[str, Any]]:
    registered_paths = database.list_session_registered_agent_paths(session_id)
    ordered_runs = database.list_session_runs_ordered(session_id)
    run_id = dashboard_run["id"]
    idx = next((i for i, r in enumerate(ordered_runs) if r["id"] == run_id), None)
    if idx is not None:
        run_created = float(ordered_runs[idx]["created_at"])
        win_start: float | None = run_created - 10.0 if idx == 0 else run_created
        win_end: float | None = (
            float(ordered_runs[idx + 1]["created_at"]) if idx + 1 < len(ordered_runs) else None
        )
    else:
        raw_created = dashboard_run.get("created_at")
        win_start = float(raw_created) - 10.0 if raw_created is not None else None
        win_end = None

    queue: deque[tuple[dict[str, Any], str]] = deque()
    for node in live_tree:
        if node.get("depth") != 1:
            continue
        npath = node.get("agent_path") or ""
        ntid = node["thread_id"]
        if npath in registered_paths or ntid in registered_paths or ntid in matched_worker_thread_ids:
            continue
        node_created = node.get("created_at")
        if node_created is not None and win_start is not None:
            ts = float(node_created)
            if ts < win_start or (win_end is not None and ts >= win_end):
                continue
        queue.append((node, "coordinator"))

    collected: list[dict[str, Any]] = []
    seen: set[str] = set()
    while queue:
        node, parent_name = queue.popleft()
        tid = node["thread_id"]
        if tid in seen:
            continue
        seen.add(tid)
        collected.append({
            **node,
            "registered": False,
            "parent_worker_id": None,
            "parent_worker_name": parent_name,
            "status": node.get("edge_status"),
            "model_source": "live" if node.get("model") else None,
        })
        next_parent = node.get("agent_path") or node.get("agent_nickname") or parent_name
        for child in children_by_parent.get(tid, []):
            if (child.get("depth") or 0) >= 2 and child["thread_id"] not in seen:
                queue.append((child, next_parent))

    collected.sort(
        key=lambda s: (
            int(s.get("depth") or 0),
            float(s.get("created_at") or 0.0),
            str(s.get("thread_id") or ""),
        )
    )
    return collected


def _build_model_summary(
    dashboard_run: dict[str, Any],
    enriched_workers: list[dict[str, Any]],
    helper_subagents: list[dict[str, Any]],
    session_subagents: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    roles_by_key: dict[tuple[str, str | None], set[str]] = {}
    counts: dict[tuple[str, str | None], int] = {}

    def _add(model_val: Any, effort_val: Any, role_val: str) -> None:
        m = str(model_val or "").strip()
        if not m:
            return
        e = str(effort_val).strip() or None if effort_val is not None else None
        key = (m, e)
        counts[key] = counts.get(key, 0) + 1
        roles_by_key.setdefault(key, set()).add(role_val)

    if dashboard_run.get("codex_model"):
        root_model = dashboard_run["codex_model"]
        root_effort = dashboard_run.get("codex_reasoning_effort")
        if root_effort is None and dashboard_run.get("trigger_model") == root_model:
            root_effort = dashboard_run.get("trigger_reasoning_effort")
    elif dashboard_run.get("trigger_model"):
        root_model = dashboard_run["trigger_model"]
        root_effort = dashboard_run.get("trigger_reasoning_effort")
    else:
        root_model = None
        root_effort = None

    _add(root_model, root_effort, "coordinator")

    session_id = dashboard_run.get("session_id")
    for w in enriched_workers:
        if (
            w.get("agent_id") == "/root"
            and session_id is not None
            and w.get("codex_thread_id") == session_id
            and root_model
        ):
            continue
        _add(w.get("model"), w.get("reasoning_effort"), str(w.get("role") or "worker"))

    for sub in helper_subagents:
        _add(sub.get("model"), sub.get("reasoning_effort"), str(sub.get("agent_role") or "subagent"))

    for sub in session_subagents:
        _add(sub.get("model"), sub.get("reasoning_effort"), str(sub.get("agent_role") or "subagent"))

    return [
        {
            "model": m,
            "reasoning_effort": e,
            "count": n,
            "roles": sorted(roles_by_key[(m, e)]),
        }
        for (m, e), n in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0][0], item[0][1] or ""),
        )
    ]


def _enrich_snapshot_agents(
    database: Database,
    dashboard_run: dict[str, Any],
    workers: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Read-only enrichment of workers, L2+ helper subagents, unregistered session subagents, and model summary."""
    stored_subagents = database.list_worker_subagents(dashboard_run["id"])
    stored_by_worker: dict[str, dict[str, dict[str, Any]]] = {}
    for row in stored_subagents:
        parent_wid = row.get("parent_worker_id")
        tid = row.get("thread_id")
        if parent_wid and tid:
            stored_by_worker.setdefault(str(parent_wid), {})[str(tid)] = row

    session_id = dashboard_run.get("session_id")
    if session_id:
        root_thread = codex_bridge.get_thread_meta(session_id)
        live_tree = codex_bridge.get_session_subagents(session_id)
    else:
        root_thread = None
        live_tree = []

    by_id: dict[str, dict[str, Any]] = {}
    depth1_by_path: dict[str, list[dict[str, Any]]] = {}
    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    for node in live_tree:
        tid = node["thread_id"]
        by_id[tid] = node
        if node.get("depth") == 1 and node.get("agent_path"):
            depth1_by_path.setdefault(node["agent_path"], []).append(node)
        parent_tid = node.get("parent_thread_id")
        if parent_tid:
            children_by_parent.setdefault(parent_tid, []).append(node)

    enriched_workers: list[dict[str, Any]] = []
    helper_subagents: list[dict[str, Any]] = []
    matched_worker_thread_ids: set[str] = set()

    spawn_windows = database.confirmed_spawn_windows(dashboard_run["id"]) if live_tree else {}
    for w in workers:
        matched_live, codex_thread_id = codex_bridge.match_worker_thread(
            w,
            session_id=session_id,
            root_thread=root_thread,
            by_id=by_id,
            depth1_by_path=depth1_by_path,
            spawn_window=spawn_windows.get(w["name"]),
        )
        if matched_live is not None and codex_thread_id:
            matched_worker_thread_ids.add(codex_thread_id)
        same_thread = codex_thread_id == w.get("codex_thread_id")
        model, reasoning_effort, model_provider, model_source = _resolve_live_model_fields(
            matched_live, w if same_thread else {}
        )
        agent_nickname = matched_live.get("agent_nickname") if matched_live is not None else None

        is_root_or_session = w.get("agent_id") == "/root" or (session_id is not None and codex_thread_id == session_id)
        if is_root_or_session:
            worker_subagents: list[dict[str, Any]] = []
        else:
            worker_subagents = _collect_worker_subagents(
                w["id"],
                w["name"],
                codex_thread_id,
                children_by_parent=children_by_parent,
                stored_for_worker=stored_by_worker.get(w["id"], {}) if same_thread else {},
            )
            helper_subagents.extend(worker_subagents)

        enriched_workers.append({
            **w,
            "codex_thread_id": codex_thread_id,
            "model": model,
            "reasoning_effort": reasoning_effort,
            "model_provider": model_provider,
            "agent_nickname": agent_nickname,
            "model_source": model_source,
            "subagents": worker_subagents,
        })

    session_subagents: list[dict[str, Any]] = []
    if session_id and live_tree:
        session_subagents = _collect_session_subagents(
            database,
            dashboard_run,
            session_id,
            live_tree,
            children_by_parent=children_by_parent,
            matched_worker_thread_ids=matched_worker_thread_ids,
        )

    model_summary = _build_model_summary(
        dashboard_run, enriched_workers, helper_subagents, session_subagents
    )
    return enriched_workers, helper_subagents, session_subagents, model_summary


def _publish_gc_events(
    database: Database, event_bus: EventBus, result: dict[str, Any]
) -> None:
    """Broadcast workspace_updated and storage_updated SSE events after actual GC cleanup."""
    if result.get("dry_run"):
        return
    cleaned_workspaces = list(result.get("cleaned_workspaces") or [])
    cleaned_results = list(result.get("cleaned_results") or [])
    freed_bytes = int(result.get("freed_bytes") or 0)
    if not cleaned_workspaces and not cleaned_results and freed_bytes <= 0:
        return
    for ws_id in cleaned_workspaces:
        ws = database.get_workspace(ws_id)
        if ws is not None:
            stripped_ws = {
                k: v
                for k, v in ws.items()
                if k not in {"snapshot_manifest", "snapshot_manifest_json"}
            }
            event_bus.publish(
                "workspace_updated",
                {"run_id": ws["run_id"], "workspace": stripped_ws},
                run_id=ws["run_id"],
            )
    event_bus.publish(
        "storage_updated",
        {
            "freed_bytes": freed_bytes,
            "cleaned_results": cleaned_results,
            "cleaned_workspaces": cleaned_workspaces,
            "pruned_upgrade_backups": list(result.get("pruned_upgrade_backups") or []),
            "report": result.get("report_after"),
        },
        run_id=None,
    )


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except (TypeError, ValueError):
            pass
    return []


def _human_target(recipient: Any) -> str | None:
    if isinstance(recipient, str):
        clean = recipient.strip()
        if clean and clean != "coordinator":
            return clean
    return None


def _extract_reconciliation_detail(row: Any, *, lease_expired: bool) -> str:
    if lease_expired:
        return "转达租约已过期，待协调者核对"
    result_text = str(row["result"] or "").strip()
    if result_text:
        return result_text
    history = _parse_json_list(row["history_json"])
    if history and isinstance(history[-1], dict):
        last = history[-1]
        for key in ("source_race", "group_uncertainty", "reason", "result"):
            val = str(last.get(key) or "").strip()
            if val:
                return val
    return "转达结果待核对"


def _build_human_message_states(
    database: Database,
    run_id: str,
    status_summary: dict[str, Any],
    *,
    now: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Build Web-only read-only state map keyed by str(seq) for human board messages."""
    ts = float(now) if now is not None else time.time()
    run_info = status_summary.get("run") or {}
    run_status = str(run_info.get("status") or "active")

    with database.read_connection() as conn:
        human_rows = conn.execute(
            """
            SELECT seq, mentions_json, created_at
            FROM board_messages
            WHERE run_id = ? AND msg_type = 'human' AND sender = 'human'
            ORDER BY seq ASC;
            """,
            (run_id,),
        ).fetchall()
        if not human_rows:
            return {}
        action_rows = conn.execute(
            """
            SELECT action_id, source_id, recipient, action_type, status,
                   revision, lease_expires_at, outcome, result, history_json, updated_at
            FROM native_actions
            WHERE run_id = ? AND source_type = 'human'
            ORDER BY updated_at ASC, revision ASC, rowid ASC;
            """,
            (run_id,),
        ).fetchall()

    actions_by_seq: dict[str, list[Any]] = {}
    for row in action_rows:
        actions_by_seq.setdefault(str(row["source_id"]), []).append(row)

    native = status_summary.get("native_actions") or {}
    next_actions_by_seq: dict[str, dict[str, Any]] = {}
    for item in native.get("next_actions") or []:
        if isinstance(item, dict) and item.get("source_type") == "human":
            next_actions_by_seq[str(item.get("source_id"))] = item

    clarifications_by_seq: dict[str, dict[str, Any]] = {}
    for item in native.get("needs_clarification") or []:
        if isinstance(item, dict) and item.get("source_type") == "human":
            clarifications_by_seq[str(item.get("source_id"))] = item

    workers_by_name = {
        str(w["name"]): w
        for w in (status_summary.get("workers") or [])
        if isinstance(w, dict) and w.get("name")
    }
    pending_control_worker_ids = {
        str(c["worker_id"])
        for c in (status_summary.get("control_requests") or [])
        if isinstance(c, dict) and c.get("status") == "pending" and c.get("worker_id")
    }

    def _entry(
        state: str,
        *,
        target: str | None = None,
        detail: str = "",
        acked: bool = False,
        error: str | None = None,
        action_id: str | None = None,
        action_status: str | None = None,
        updated_at: float | None = None,
    ) -> dict[str, Any]:
        return {
            "state": state,
            "target": target,
            "detail": detail,
            "acked": acked,
            "error": error,
            "action_id": action_id,
            "action_status": action_status,
            "updated_at": float(updated_at) if updated_at is not None else None,
        }

    states: dict[str, dict[str, Any]] = {}
    for msg in human_rows:
        sid = str(msg["seq"])
        mentions = [str(m).strip() for m in _parse_json_list(msg["mentions_json"]) if str(m).strip()]
        mention_target = _human_target(mentions[0]) if len(mentions) == 1 else None
        actions = actions_by_seq.get(sid) or []

        if actions:
            confirmed = [r for r in actions if r["status"] == "confirmed"]
            if confirmed:
                row = confirmed[-1]
                target = _human_target(row["recipient"]) or mention_target
                res = str(row["result"] or "").strip()
                detail = res or (f"已转达给 @{target}" if target else "已转达")
                states[sid] = _entry(
                    "delivered",
                    target=target,
                    detail=detail,
                    action_id=row["action_id"],
                    action_status=row["status"],
                    updated_at=row["updated_at"],
                )
                continue

            dismissed = [
                r
                for r in actions
                if r["status"] == "cancelled" and r["action_type"] == "dismiss_clarification"
            ]
            if dismissed:
                row = dismissed[-1]
                target = _human_target(row["recipient"]) or mention_target
                res = str(row["result"] or "").strip()
                states[sid] = _entry(
                    "handled",
                    target=target,
                    detail=res or "协调者已处理",
                    action_id=row["action_id"],
                    action_status=row["status"],
                    updated_at=row["updated_at"],
                )
                continue

            reconcile_rows = [
                (r, r["status"] in ("claimed", "invoking"))
                for r in actions
                if r["status"] == "needs_reconciliation"
                or (
                    r["status"] in ("claimed", "invoking")
                    and r["lease_expires_at"] is not None
                    and float(r["lease_expires_at"]) <= ts
                )
            ]
            if reconcile_rows:
                row, lease_expired = reconcile_rows[-1]
                target = _human_target(row["recipient"]) or mention_target
                states[sid] = _entry(
                    "needs_reconciliation",
                    target=target,
                    detail=_extract_reconciliation_detail(row, lease_expired=lease_expired),
                    action_id=row["action_id"],
                    action_status=row["status"],
                    updated_at=row["updated_at"],
                )
                continue

            active_rows = [r for r in actions if r["status"] in ("claimed", "invoking")]
            if active_rows:
                row = active_rows[-1]
                target = _human_target(row["recipient"]) or mention_target
                if row["status"] == "invoking":
                    detail = f"正在调用原生通道转达给 @{target}" if target else "正在调用原生通道转达"
                else:
                    detail = f"协调者已领取，准备转达给 @{target}" if target else "协调者已领取，准备转达"
                states[sid] = _entry(
                    "in_flight",
                    target=target,
                    detail=detail,
                    action_id=row["action_id"],
                    action_status=row["status"],
                    updated_at=row["updated_at"],
                )
                continue

            other_cancelled = [r for r in actions if r["status"] == "cancelled"]
            if other_cancelled:
                row = other_cancelled[-1]
                target = _human_target(row["recipient"]) or mention_target
                res = str(row["result"] or "").strip()
                states[sid] = _entry(
                    "handled",
                    target=target,
                    detail=res or "协调者已取消转达",
                    action_id=row["action_id"],
                    action_status=row["status"],
                    updated_at=row["updated_at"],
                )
                continue

            latest = actions[-1]
            if latest["status"] == "failed":
                target = _human_target(latest["recipient"]) or mention_target
                history = _parse_json_list(latest["history_json"])
                last_hist = history[-1] if history and isinstance(history[-1], dict) else None
                acked = bool(last_hist is not None and last_hist.get("operation") == "ack_failure")
                ack_reason = str(last_hist.get("reason") or "").strip() if acked and last_hist else ""
                raw_err = str(latest["result"] or "").strip()
                if acked:
                    if raw_err and ack_reason:
                        detail = f"{raw_err}（已确认：{ack_reason}）"
                    else:
                        detail = ack_reason or raw_err or "转达失败（已确认）"
                else:
                    detail = raw_err or f"转达失败（{latest['outcome'] or 'failed'}）"
                states[sid] = _entry(
                    "failed",
                    target=target,
                    detail=detail,
                    acked=acked,
                    error=raw_err or None,
                    action_id=latest["action_id"],
                    action_status=latest["status"],
                    updated_at=latest["updated_at"],
                )
                continue

        if run_status != "active":
            states[sid] = _entry(
                "unhandled_ended",
                target=mention_target,
                detail="任务结束前未处理",
            )
            continue

        if sid in next_actions_by_seq:
            item = next_actions_by_seq[sid]
            target = _human_target(item.get("recipient")) or mention_target
            states[sid] = _entry(
                "pending_relay",
                target=target,
                detail=f"等待协调者转达给 @{target}" if target else "等待协调者转达",
            )
            continue

        if sid in clarifications_by_seq:
            item = clarifications_by_seq[sid]
            target = _human_target(item.get("recipient")) or mention_target
            reason = str(item.get("reason") or "").strip()
            states[sid] = _entry(
                "pending_coordinator",
                target=target,
                detail=reason or "等待协调者处理",
            )
            continue

        # Fallback when native_actions projection hit its limit=50 cap.
        if mention_target is not None:
            worker = workers_by_name.get(mention_target)
            if (
                worker is not None
                and worker.get("agent_id")
                and worker.get("status") not in {"stopped", "killed"}
                and str(worker.get("id") or "") not in pending_control_worker_ids
            ):
                states[sid] = _entry(
                    "pending_relay",
                    target=mention_target,
                    detail=f"等待协调者转达给 @{mention_target}",
                )
                continue
            states[sid] = _entry(
                "pending_coordinator",
                target=mention_target,
                detail="收件人当前不可直接转达，等待协调者处理",
            )
            continue

        states[sid] = _entry(
            "pending_coordinator",
            target=None,
            detail="Recipient is ambiguous",
        )

    return states


def _build_archived_workspace_diff(ws: dict[str, Any]) -> dict[str, Any]:
    """Build a live-compatible workspace diff response from snapshot_manifest['diff_archive']."""
    workspace_id = ws["id"]
    ws_status = ws.get("status") or "cleaned"
    manifest = ws.get("snapshot_manifest")
    archive = manifest.get("diff_archive") if isinstance(manifest, dict) else None

    if not isinstance(archive, dict) or not archive:
        return {
            "workspace_id": workspace_id,
            "mode": ws["mode"],
            "status": ws_status,
            "branch_name": ws.get("branch_name"),
            "base_commit": ws.get("base_commit"),
            "merged_commit": ws.get("merged_commit"),
            "merged_target_commit": ws.get("merged_target_commit"),
            "files": [],
            "file_statuses": [],
            "status_files": [],
            "diff": "",
            "commits_ahead": 0,
            "added_lines": 0,
            "deleted_lines": 0,
            "total_files": 0,
            "truncated": False,
            "file_statuses_truncated": False,
            "diff_bytes": 0,
            "dirty": False,
            "unmerged_count": 0,
            "archived": False,
            "archive_missing": True,
            "summary": "Workspace cleaned" if ws_status == "cleaned" else "Workspace directory missing",
        }

    raw_file_statuses = archive.get("file_statuses")
    file_statuses: list[dict[str, str]] = []
    if isinstance(raw_file_statuses, list):
        for item in raw_file_statuses:
            if isinstance(item, dict) and item.get("path"):
                file_statuses.append({
                    "path": str(item["path"]),
                    "status": str(item.get("status") or "M"),
                })
    files = [item["path"] for item in file_statuses]
    diff_text = archive.get("diff") if isinstance(archive.get("diff"), str) else ""
    commits_ahead = int(archive.get("commits_ahead") or 0)
    added_lines = int(archive.get("added_lines") or 0)
    deleted_lines = int(archive.get("deleted_lines") or 0)
    raw_total = archive.get("total_files")
    total_files = (
        int(raw_total) if isinstance(raw_total, int) and not isinstance(raw_total, bool) else len(files)
    )
    truncated = bool(archive.get("truncated", False))
    file_statuses_truncated = bool(archive.get("file_statuses_truncated", False))
    raw_diff_bytes = archive.get("diff_bytes")
    diff_bytes = (
        int(raw_diff_bytes)
        if isinstance(raw_diff_bytes, int) and not isinstance(raw_diff_bytes, bool)
        else len(diff_text.encode("utf-8"))
    )
    archive_source = archive.get("source")
    captured_at = archive.get("captured_at")
    mode = archive.get("mode") or ws["mode"]
    base_commit = (
        archive.get("base_commit") if archive.get("base_commit") is not None else ws.get("base_commit")
    )
    merged_commit = (
        archive.get("merged_commit") if archive.get("merged_commit") is not None else ws.get("merged_commit")
    )
    merged_target_commit = (
        archive.get("merged_target_commit")
        if archive.get("merged_target_commit") is not None
        else ws.get("merged_target_commit")
    )
    if archive_source == "discarded_clean":
        summary = "Workspace discarded (clean)"
    elif archive_source == "bakeoff_runner_up":
        summary = f"Bake-off runner-up archived diff ({total_files} file(s), +{added_lines}/-{deleted_lines})"
    else:
        summary = f"Archived diff ({total_files} file(s), +{added_lines}/-{deleted_lines})"

    payload: dict[str, Any] = {
        "workspace_id": workspace_id,
        "mode": mode,
        "status": ws_status,
        "branch_name": ws.get("branch_name"),
        "base_commit": base_commit,
        "merged_commit": merged_commit,
        "merged_target_commit": merged_target_commit,
        "files": files,
        "file_statuses": file_statuses,
        "status_files": file_statuses,
        "diff": diff_text,
        "commits_ahead": commits_ahead,
        "added_lines": added_lines,
        "deleted_lines": deleted_lines,
        "total_files": total_files,
        "truncated": truncated,
        "file_statuses_truncated": file_statuses_truncated,
        "diff_bytes": diff_bytes,
        "dirty": False,
        "unmerged_count": 0,
        "archived": True,
        "archive_missing": False,
        "archive_source": archive_source,
        "source": archive_source,
        "captured_at": captured_at,
        "summary": summary,
    }
    if archive.get("capture_error") is not None:
        payload["capture_error"] = str(archive["capture_error"])
    return payload


_SEVERITY_RANK: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
}


def _norm_rel_path_key(raw: Any) -> str:
    text = str(raw or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.strip("/").casefold()


def _paths_overlap_readonly(candidate: Any, readonly_pattern: Any) -> bool:
    cand = _norm_rel_path_key(candidate)
    ro = _norm_rel_path_key(readonly_pattern)
    if not cand or not ro:
        return False
    if ro in {"*", "**"} or cand in {"*", "**"}:
        return True
    for suffix in ("/**", "/*"):
        if ro.endswith(suffix):
            ro = ro[: -len(suffix)].rstrip("/")
            if not ro:
                return True
        if cand.endswith(suffix):
            cand = cand[: -len(suffix)].rstrip("/")
            if not cand:
                return True
    if "*" in ro or "?" in ro:
        import fnmatch
        if fnmatch.fnmatchcase(cand, ro):
            return True
    if "*" in cand or "?" in cand:
        import fnmatch
        if fnmatch.fnmatchcase(ro, cand):
            return True
    return cand == ro or cand.startswith(ro + "/") or ro.startswith(cand + "/")


def _query_workspace_diff_archives_light(
    database: Database, run_id: str
) -> dict[str, dict[str, Any]]:
    """Read compact diff_archive metadata per workspace without scanning disk or decoding $.files."""
    out: dict[str, dict[str, Any]] = {}
    try:
        with database.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT id,
                       CASE WHEN json_valid(snapshot_manifest_json)
                            THEN json_extract(snapshot_manifest_json, '$.diff_archive')
                            ELSE NULL END AS archive_json
                FROM workspaces
                WHERE run_id = ?;
                """,
                (run_id,),
            ).fetchall()
    except Exception:
        return out
    for row in rows:
        raw = row["archive_json"]
        if not raw:
            continue
        try:
            arch = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            continue
        if not isinstance(arch, dict) or not arch:
            continue
        raw_fs = arch.get("file_statuses")
        file_statuses: list[dict[str, str]] = []
        if isinstance(raw_fs, list):
            for item in raw_fs[:50]:
                if isinstance(item, dict) and item.get("path"):
                    file_statuses.append({
                        "path": str(item["path"]),
                        "status": str(item.get("status") or item.get("code") or "M"),
                    })
        total_files = arch.get("total_files")
        if not isinstance(total_files, int) or isinstance(total_files, bool):
            total_files = len(raw_fs) if isinstance(raw_fs, list) else len(file_statuses)
        diff_str = arch.get("diff") if isinstance(arch.get("diff"), str) else ""
        out[str(row["id"])] = {
            "workspace_id": str(row["id"]),
            "available": True,
            "source": arch.get("source"),
            "total_files": int(total_files),
            "added_lines": int(arch.get("added_lines") or 0),
            "deleted_lines": int(arch.get("deleted_lines") or 0),
            "commits_ahead": int(arch.get("commits_ahead") or 0),
            "truncated": bool(arch.get("truncated", False)),
            "captured_at": arch.get("captured_at"),
            "has_diff": bool(diff_str.strip()),
            "file_statuses": file_statuses,
        }
    return out


def _parse_iso_duration_ms(started_at: Any, ended_at: Any) -> int | None:
    if not isinstance(started_at, str) or not isinstance(ended_at, str):
        return None
    try:
        s_dt = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        e_dt = datetime.fromisoformat(ended_at.replace("Z", "+00:00"))
        delta_ms = round((e_dt - s_dt).total_seconds() * 1000.0)
        return max(0, int(delta_ms))
    except (TypeError, ValueError):
        return None


def _inspect_verification_receipt_light(record: dict[str, Any]) -> dict[str, Any]:
    """Extract duration_ms and per-command exit codes from a persisted verification_receipt JSON if present."""
    info: dict[str, Any] = {
        "receipt_file": None,
        "duration_ms": None,
        "commands": {},
    }
    raw_dur = record.get("duration_ms")
    if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and math.isfinite(raw_dur):
        info["duration_ms"] = max(0, int(round(raw_dur)))
    manifest = record.get("evidence_manifest")
    if not isinstance(manifest, list):
        return info
    for item in manifest:
        if not isinstance(item, dict):
            continue
        if item.get("kind") != "verification_receipt":
            continue
        p_str = str(item.get("path") or "").strip()
        if not p_str:
            continue
        info["receipt_file"] = p_str
        try:
            p = Path(p_str)
            if not p.is_file() or p.stat().st_size > 262_144:
                continue
            receipt = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(receipt, dict):
            continue
        total_ms = 0
        has_cmd_dur = False
        for cmd in receipt.get("commands") or []:
            if not isinstance(cmd, dict):
                continue
            cid = str(cmd.get("command_id") or cmd.get("id") or "").strip()
            cmd_dur = cmd.get("duration_ms")
            if isinstance(cmd_dur, (int, float)) and not isinstance(cmd_dur, bool) and math.isfinite(cmd_dur):
                c_ms: int | None = max(0, int(round(cmd_dur)))
            else:
                c_ms = _parse_iso_duration_ms(cmd.get("started_at"), cmd.get("ended_at"))
            if c_ms is not None:
                total_ms += c_ms
                has_cmd_dur = True
            if cid:
                info["commands"][cid] = {
                    "exit_code": cmd.get("exit_code"),
                    "status": cmd.get("status"),
                    "duration_ms": c_ms,
                }
        if info["duration_ms"] is None:
            if has_cmd_dur:
                info["duration_ms"] = total_ms
            else:
                info["duration_ms"] = _parse_iso_duration_ms(receipt.get("started_at"), receipt.get("ended_at"))
        break
    return info


def _build_boost_evidence_projection(
    run: dict[str, Any],
    workflow: dict[str, Any] | None,
    workers: list[dict[str, Any]],
    workspaces: list[dict[str, Any]],
    diff_archives: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Read-only projection of Boost repro_baseline, challenge findings, merge equivalence, and bakeoff."""
    wf = workflow if isinstance(workflow, dict) else {}
    steps = [s for s in (wf.get("steps") or []) if isinstance(s, dict)]
    verifications = [v for v in (wf.get("verifications") or []) if isinstance(v, dict)]
    stage_timings = wf.get("stage_timings") if isinstance(wf.get("stage_timings"), dict) else {}
    timing_by_step_id: dict[str, int] = {}
    for t_entry in stage_timings.get("steps") or []:
        if isinstance(t_entry, dict) and t_entry.get("step_id") and isinstance(t_entry.get("stages_sec"), dict):
            sec_sum = sum(
                float(val)
                for val in t_entry["stages_sec"].values()
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)
            )
            if sec_sum > 0:
                timing_by_step_id[str(t_entry["step_id"])] = int(round(sec_sum * 1000.0))

    ver_by_step: dict[str, list[dict[str, Any]]] = {}
    for rec in verifications:
        sid = str(rec.get("step_id") or "")
        if sid:
            ver_by_step.setdefault(sid, []).append(rec)

    ws_by_id = {str(ws["id"]): ws for ws in workspaces if isinstance(ws, dict) and ws.get("id")}
    ws_by_worker: dict[str, dict[str, Any]] = {}
    for ws in workspaces:
        if isinstance(ws, dict) and ws.get("worker_name"):
            wname = str(ws["worker_name"])
            if wname not in ws_by_worker or ws.get("status") != "cleaned":
                ws_by_worker[wname] = ws
    worker_by_name = {
        str(w["name"]): w for w in workers if isinstance(w, dict) and w.get("name")
    }

    repro_baselines: list[dict[str, Any]] = []
    challenge_findings: list[dict[str, Any]] = []
    challenge_slices: list[str] = []
    has_fanout_report = False
    merge_equivalence: dict[str, Any] | None = None

    for step in steps:
        sid = str(step.get("id") or "")
        skey = str(step.get("step_key") or sid)
        cp = step.get("checkpoint") if isinstance(step.get("checkpoint"), dict) else {}
        step_vers = ver_by_step.get(sid) or []
        latest_ver = step_vers[-1] if step_vers else None
        latest_pass = next((v for v in reversed(step_vers) if v.get("verdict") == "PASS"), None)
        pass_receipt_info = _inspect_verification_receipt_light(latest_pass) if latest_pass else None
        latest_receipt_info = (
            pass_receipt_info
            if latest_ver is not None and latest_ver is latest_pass
            else (_inspect_verification_receipt_light(latest_ver) if latest_ver else None)
        )

        # 1) Red -> Green repro_baseline
        raw_repro = cp.get("repro_baseline")
        repro_items: list[dict[str, Any]] = []
        if isinstance(raw_repro, dict) and raw_repro:
            if isinstance(raw_repro.get("commands"), list) and raw_repro["commands"]:
                for sub_cmd in raw_repro["commands"]:
                    if isinstance(sub_cmd, dict):
                        repro_items.append({**raw_repro, **sub_cmd})
            else:
                repro_items.append(raw_repro)
        elif isinstance(raw_repro, list):
            repro_items.extend(x for x in raw_repro if isinstance(x, dict) and x)

        for entry in repro_items:
            cmd_id = str(entry.get("command_id") or entry.get("id") or "repro").strip() or "repro"
            red_exit = (
                entry.get("exit_code")
                if entry.get("exit_code") is not None
                else (
                    entry.get("red_exit_code")
                    if entry.get("red_exit_code") is not None
                    else entry.get("before_exit_code")
                )
            )
            green_exit = (
                entry.get("green_exit_code")
                if entry.get("green_exit_code") is not None
                else entry.get("after_exit_code")
            )
            green_receipt = entry.get("green_receipt_file") or entry.get("after_receipt_file")
            green_dur = entry.get("green_duration_ms")
            green_ver_id = entry.get("green_verification_id")

            if green_exit is None and pass_receipt_info is not None:
                matched_cmd = pass_receipt_info["commands"].get(cmd_id)
                if matched_cmd and matched_cmd.get("exit_code") is not None:
                    green_exit = matched_cmd["exit_code"]
                    green_dur = green_dur if green_dur is not None else matched_cmd.get("duration_ms")
                else:
                    green_exit = 0
                green_receipt = green_receipt or pass_receipt_info.get("receipt_file")
                green_dur = green_dur if green_dur is not None else pass_receipt_info.get("duration_ms")
                green_ver_id = green_ver_id or (latest_pass.get("id") if latest_pass else None)
            elif green_exit is None and latest_receipt_info is not None and latest_ver is not None:
                matched_cmd = latest_receipt_info["commands"].get(cmd_id)
                if matched_cmd and matched_cmd.get("exit_code") is not None:
                    green_exit = matched_cmd["exit_code"]
                green_receipt = green_receipt or latest_receipt_info.get("receipt_file")
                green_ver_id = green_ver_id or latest_ver.get("id")

            if green_exit == 0 or (
                green_exit is None
                and step.get("state") in {"ready_to_merge", "integrating", "integrated_review", "handoff", "done"}
                and latest_pass is not None
            ):
                green_exit = 0
                repro_status = "green"
            elif (isinstance(green_exit, int) and green_exit != 0) or (
                latest_ver is not None and latest_ver.get("verdict") == "FAIL"
            ):
                repro_status = "fail"
            else:
                repro_status = "pending"

            repro_baselines.append({
                "step_id": sid,
                "step_key": skey,
                "command_id": cmd_id,
                "red_command_id": cmd_id,
                "red_exit_code": red_exit,
                "red_receipt_file": entry.get("receipt_file") or entry.get("red_receipt_file"),
                "red_sha256": entry.get("sha256") or entry.get("receipt_sha256"),
                "red_summary": str(entry.get("summary") or entry.get("command") or "").strip(),
                "captured_at": entry.get("captured_at"),
                "green_passed": repro_status == "green",
                "green_exit_code": green_exit,
                "green_command_id": cmd_id if repro_status == "green" else None,
                "green_receipt_file": green_receipt,
                "green_verification_id": green_ver_id,
                "green_duration_ms": green_dur,
                "status": repro_status,
            })

        # 2) Challenge findings & slices
        raw_challenge = cp.get("challenge")
        if isinstance(raw_challenge, dict):
            if raw_challenge.get("evidence_level") == "challenge_fanout_v1" or raw_challenge.get("source") == "challenge_fanout_v1" or raw_challenge.get("report_file"):
                has_fanout_report = True
            for sl in raw_challenge.get("slices") or []:
                sl_id = str(sl.get("slice_id") if isinstance(sl, dict) else sl).strip()
                if sl_id and sl_id not in challenge_slices:
                    challenge_slices.append(sl_id)

        raw_findings = cp.get("findings")
        if isinstance(raw_findings, list):
            for idx, f in enumerate(raw_findings):
                if not isinstance(f, dict):
                    continue
                src = str(
                    f.get("source")
                    or ("challenge_fanout_v1" if ("severity" in f or "counterexample" in f or "file" in f) else "challenger")
                )
                if src == "challenge_fanout_v1":
                    has_fanout_report = True
                sl_id = str(f.get("slice_id") or "").strip() or None
                if sl_id and sl_id not in challenge_slices:
                    challenge_slices.append(sl_id)
                sev_raw = str(f.get("severity") or ("high" if src != "challenge_fanout_v1" else "medium")).strip().lower()
                sev = sev_raw if sev_raw in _SEVERITY_RANK else "medium"
                st_raw = str(f.get("status") or "open").strip().lower()
                if st_raw in {"resolved", "fixed", "closed"}:
                    norm_st = "resolved"
                elif st_raw in {"dismissed", "rejected"}:
                    norm_st = "dismissed"
                else:
                    norm_st = "open"
                line_val = f.get("line")
                line_num = int(line_val) if isinstance(line_val, int) and not isinstance(line_val, bool) and line_val >= 1 else None
                dismiss_reason = str(
                    f.get("dismissal_reason")
                    or f.get("dismiss_reason")
                    or f.get("rebuttal")
                    or f.get("rationale")
                    or ""
                ).strip()
                challenge_findings.append({
                    "id": str(f.get("id") or f"{sid}_finding_{idx + 1}"),
                    "step_id": sid,
                    "step_key": skey,
                    "source": src,
                    "slice_id": sl_id,
                    "slice": sl_id or str(f.get("slice") or f.get("category") or "").strip(),
                    "severity": sev,
                    "category": str(f.get("category") or "").strip(),
                    "file": str(f.get("file") or f.get("path") or "").strip(),
                    "line": line_num,
                    "criterion": str(f.get("criterion_id") or f.get("criterion") or "").strip(),
                    "title": str(f.get("title") or f.get("summary") or f.get("message") or "").strip(),
                    "evidence": str(f.get("evidence") or "").strip(),
                    "counterexample": (
                        str(f["counterexample"])
                        if f.get("counterexample") is not None and str(f.get("counterexample")).strip() != ""
                        else None
                    ),
                    "status": norm_st,
                    "dismissal_reason": dismiss_reason or None,
                    "dismiss_reason": dismiss_reason or None,
                    "attempt": f.get("attempt"),
                })

        # 3) Single-workspace merge equivalence proof
        raw_eq = cp.get("merge_equivalence")
        raw_reuse = cp.get("integrated_reuse") if isinstance(cp.get("integrated_reuse"), dict) else None
        if isinstance(raw_eq, dict) and raw_eq:
            if "single_workspace_equivalence_proof" in raw_eq:
                eq_ok = bool(raw_eq.get("single_workspace_equivalence_proof"))
            elif "equivalent" in raw_eq:
                eq_ok = bool(raw_eq.get("equivalent"))
            elif "eligible" in raw_eq:
                eq_ok = bool(raw_eq.get("eligible"))
            else:
                eq_ok = False
            checks = {
                k: v
                for k, v in raw_eq.items()
                if isinstance(v, bool) and k != "single_workspace_equivalence_proof"
            }
            merge_equivalence = {
                **raw_eq,
                "step_id": sid,
                "step_key": skey,
                "single_workspace_equivalence_proof": eq_ok,
                "mode": raw_eq.get("mode"),
                "basis": str(raw_eq.get("basis") or (raw_reuse.get("basis") if raw_reuse else "") or "").strip(),
                "reason": str(raw_eq.get("reason") or "").strip(),
                "checks": checks,
            }
        elif merge_equivalence is None and raw_reuse and "single-workspace" in str(raw_reuse.get("basis") or ""):
            merge_equivalence = {
                "step_id": sid,
                "step_key": skey,
                "single_workspace_equivalence_proof": True,
                "mode": None,
                "basis": str(raw_reuse.get("basis") or ""),
                "reason": "",
                "checks": {},
            }

    challenge_findings.sort(
        key=lambda item: (
            item["status"] != "open",
            _SEVERITY_RANK.get(item["severity"], 99),
            item["step_key"],
            item["id"],
        )
    )
    by_severity = {k: 0 for k in _SEVERITY_RANK}
    by_status = {"open": 0, "resolved": 0, "dismissed": 0}
    blocking_open = 0
    for item in challenge_findings:
        by_severity[item["severity"]] = by_severity.get(item["severity"], 0) + 1
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
        if item["status"] == "open" and item["severity"] in {"critical", "high"}:
            blocking_open += 1

    challenge_summary = {
        "total": len(challenge_findings),
        "by_severity": by_severity,
        "by_status": by_status,
        "blocking_open_count": blocking_open,
        "slices": challenge_slices,
        "has_fanout_report": has_fanout_report,
    }

    # 4) Best-of-2 Bake-off projection
    meta = run.get("metadata") if isinstance(run.get("metadata"), dict) else {}
    raw_bakeoff = meta.get("boost_bakeoff")
    runner_up_ws_ids = {
        ws_id
        for ws_id, arch in diff_archives.items()
        if arch.get("source") == "bakeoff_runner_up"
    }
    superseded_steps = [s for s in steps if s.get("kind") != "integration" and s.get("state") == "superseded"]
    bakeoff_enabled = bool(
        raw_bakeoff
        or runner_up_ws_ids
        or (str(run.get("mode") or "") == "boost" and superseded_steps)
    )
    bakeoff_proj: dict[str, Any] | None = None
    if bakeoff_enabled:
        bo_dict = raw_bakeoff if isinstance(raw_bakeoff, dict) else {}
        variant_Hints: list[str] = []
        if isinstance(raw_bakeoff, list):
            variant_Hints = [str(v) for v in raw_bakeoff if str(v).strip()]
        elif isinstance(bo_dict.get("variants"), list):
            variant_Hints = [str(v) for v in bo_dict["variants"] if str(v).strip()]
        elif isinstance(bo_dict.get("bakeoff_variants"), list):
            variant_Hints = [str(v) for v in bo_dict["bakeoff_variants"] if str(v).strip()]

        explicit_step_ids = {
            str(x)
            for x in (bo_dict.get("step_ids") or [])
            if x is not None and str(x).strip()
        }
        explicit_step_keys = {
            str(x)
            for x in (bo_dict.get("step_keys") or [])
            if x is not None and str(x).strip()
        }
        candidate_steps: list[dict[str, Any]] = []
        for s in steps:
            if s.get("kind") == "integration":
                continue
            if explicit_step_ids and str(s.get("id")) in explicit_step_ids:
                candidate_steps.append(s)
            elif explicit_step_keys and str(s.get("step_key")) in explicit_step_keys:
                candidate_steps.append(s)
            elif variant_Hints and str(s.get("owner") or "") in variant_Hints:
                candidate_steps.append(s)
            elif not (explicit_step_ids or explicit_step_keys or variant_Hints):
                candidate_steps.append(s)
        if not candidate_steps:
            candidate_steps = [s for s in steps if s.get("kind") != "integration"]

        winner_step_id = str(bo_dict.get("winner_step_id") or "").strip() or None
        winner_ws_id = str(bo_dict.get("winner_workspace_id") or "").strip() or None
        winner_owner = str(bo_dict.get("winner_owner") or bo_dict.get("winner") or "").strip() or None
        superseded_step_ids = {
            str(x)
            for x in (bo_dict.get("superseded_step_ids") or [])
            if x is not None and str(x).strip()
        }

        candidates_out: list[dict[str, Any]] = []
        any_decided = bool(
            winner_step_id or winner_ws_id or winner_owner or runner_up_ws_ids or superseded_steps or superseded_step_ids
        )
        for s in candidate_steps:
            sid = str(s.get("id") or "")
            skey = str(s.get("step_key") or sid)
            owner = str(s.get("owner") or "")
            cp = s.get("checkpoint") if isinstance(s.get("checkpoint"), dict) else {}
            ws_id = str(s.get("workspace_id") or "").strip() or None
            ws_obj = ws_by_id.get(ws_id) if ws_id else ws_by_worker.get(owner)
            if ws_obj and not ws_id:
                ws_id = str(ws_obj["id"])
            worker_obj = worker_by_name.get(owner)
            ws_status = str(ws_obj.get("status") or "") if ws_obj else None
            arch_info = diff_archives.get(ws_id) if ws_id else None

            s_vers = ver_by_step.get(sid) or []
            s_latest_ver = s_vers[-1] if s_vers else None
            c_results = s_latest_ver.get("criteria_results") if isinstance(s_latest_ver, dict) else None
            criteria_list = s.get("criteria") if isinstance(s.get("criteria"), list) else []
            total_crit = len(c_results) if isinstance(c_results, list) and c_results else len(criteria_list)
            passed_crit = (
                sum(1 for c in c_results if isinstance(c, dict) and str(c.get("status") or "").upper() == "PASS")
                if isinstance(c_results, list) and c_results
                else (total_crit if s.get("state") == "done" else 0)
            )

            dur_ms: int | None = None
            for dur_key in ("duration_ms", "verification_duration_ms"):
                raw_d = cp.get(dur_key)
                if isinstance(raw_d, (int, float)) and not isinstance(raw_d, bool) and math.isfinite(raw_d):
                    dur_ms = max(0, int(round(raw_d)))
                    break
            if dur_ms is None and s_latest_ver is not None:
                r_info = _inspect_verification_receipt_light(s_latest_ver)
                dur_ms = r_info.get("duration_ms")
            if dur_ms is None and sid in timing_by_step_id:
                dur_ms = timing_by_step_id[sid]

            s_findings = [f for f in challenge_findings if f["step_id"] == sid]
            s_high_findings = [f for f in s_findings if f["severity"] in {"critical", "high"} and f["status"] == "open"]

            is_merged = bool(
                ws_status == "merged"
                or (ws_status == "cleaned" and arch_info and arch_info.get("source") not in {"bakeoff_runner_up", "discarded_clean"})
                or cp.get("merge")
            )
            is_runner_up = bool(
                s.get("state") == "superseded"
                or sid in superseded_step_ids
                or bool(cp.get("superseded"))
                or (ws_id and ws_id in runner_up_ws_ids)
                or (arch_info and arch_info.get("source") == "bakeoff_runner_up")
            )
            is_winner = bool(
                (winner_step_id and sid == winner_step_id)
                or (winner_ws_id and ws_id == winner_ws_id)
                or (winner_owner and owner == winner_owner)
                or (not is_runner_up and (is_merged or (any_decided and s.get("state") == "done")))
            )
            if is_winner:
                outcome = "winner"
                winner_step_id = winner_step_id or sid
                winner_ws_id = winner_ws_id or ws_id
                winner_owner = winner_owner or owner
                any_decided = True
            elif is_runner_up:
                outcome = "runner_up"
                any_decided = True
            else:
                outcome = "competing"

            variant_label = str(cp.get("bakeoff_variant") or owner or skey)
            candidates_out.append({
                "candidate_id": sid or variant_label,
                "variant": variant_label,
                "label": variant_label,
                "step_id": sid,
                "step_key": skey,
                "step_state": s.get("state"),
                "owner": owner,
                "worker_name": owner,
                "worker_id": str(worker_obj["id"]) if worker_obj and worker_obj.get("id") else None,
                "workspace_id": ws_id,
                "state": s.get("state"),
                "workspace_status": ws_status,
                "verdict": s_latest_ver.get("verdict") if isinstance(s_latest_ver, dict) else None,
                "passed_criteria": passed_crit,
                "total_criteria": total_crit,
                "all_criteria_passed": bool(total_crit > 0 and passed_crit >= total_crit),
                "duration_ms": dur_ms,
                "findings_count": len(s_findings),
                "high_findings_count": len(s_high_findings),
                "open_high_findings": len(s_high_findings),
                "outcome": outcome,
                "is_winner": outcome == "winner",
                "merged": is_merged or (is_winner and s.get("state") == "done"),
                "has_archived_diff": bool(arch_info),
                "archive_source": arch_info.get("source") if isinstance(arch_info, dict) else None,
                "diff_stats": (
                    {
                        "total_files": arch_info.get("total_files"),
                        "added_lines": arch_info.get("added_lines"),
                        "deleted_lines": arch_info.get("deleted_lines"),
                    }
                    if isinstance(arch_info, dict)
                    else None
                ),
                "diff_archive": arch_info,
            })

        # Also include any bakeoff_runner_up workspace not linked to a step above
        covered_ws = {c["workspace_id"] for c in candidates_out if c.get("workspace_id")}
        for r_ws_id in sorted(runner_up_ws_ids - covered_ws):
            ws_obj = ws_by_id.get(r_ws_id)
            if not ws_obj:
                continue
            owner = str(ws_obj.get("worker_name") or "runner-up")
            worker_obj = worker_by_name.get(owner)
            r_arch = diff_archives.get(r_ws_id)
            candidates_out.append({
                "candidate_id": r_ws_id,
                "variant": owner,
                "label": owner,
                "step_id": None,
                "step_key": owner,
                "step_state": "superseded",
                "owner": owner,
                "worker_name": owner,
                "worker_id": str(worker_obj["id"]) if worker_obj and worker_obj.get("id") else None,
                "workspace_id": r_ws_id,
                "state": "superseded",
                "workspace_status": str(ws_obj.get("status") or "cleaned"),
                "verdict": None,
                "passed_criteria": 0,
                "total_criteria": 0,
                "all_criteria_passed": False,
                "duration_ms": None,
                "findings_count": 0,
                "high_findings_count": 0,
                "open_high_findings": 0,
                "outcome": "runner_up",
                "is_winner": False,
                "merged": False,
                "has_archived_diff": bool(r_arch),
                "archive_source": r_arch.get("source") if isinstance(r_arch, dict) else "bakeoff_runner_up",
                "diff_stats": (
                    {
                        "total_files": r_arch.get("total_files"),
                        "added_lines": r_arch.get("added_lines"),
                        "deleted_lines": r_arch.get("deleted_lines"),
                    }
                    if isinstance(r_arch, dict)
                    else None
                ),
                "diff_archive": r_arch,
            })

        if candidates_out:
            bakeoff_proj = {
                "enabled": True,
                "status": "decided" if any_decided and any(c["outcome"] == "winner" for c in candidates_out) else "in_progress",
                "variants": variant_Hints or [c["variant"] for c in candidates_out],
                "winner_step_id": winner_step_id,
                "winner_workspace_id": winner_ws_id,
                "winner_owner": winner_owner,
                "candidates": candidates_out,
            }

    has_evidence = bool(
        repro_baselines
        or challenge_findings
        or has_fanout_report
        or merge_equivalence is not None
        or bakeoff_proj is not None
    )
    finding_counts = {
        **by_severity,
        **by_status,
        "total": len(challenge_findings),
        "blocking_open_count": blocking_open,
    }
    return {
        "has_evidence": has_evidence,
        "repro_baselines": repro_baselines,
        "challenge_findings": challenge_findings,
        "findings": challenge_findings,
        "challenge_summary": challenge_summary,
        "finding_counts": finding_counts,
        "merge_equivalence": merge_equivalence,
        "bakeoff": bakeoff_proj,
    }


def _extract_pack_contract_digests(pack: dict[str, Any]) -> dict[str, str]:
    """Normalize contract file SHA-256 digests from any wave_handoff_pack layout."""
    digests: dict[str, str] = {}
    for dict_key in ("contract_file_digests", "contract_files_sha256", "contract_digests", "file_digests"):
        raw_map = pack.get(dict_key)
        if isinstance(raw_map, dict):
            for fp, sha in raw_map.items():
                if fp and isinstance(sha, str) and sha.strip():
                    digests[str(fp)] = sha.strip()
        elif isinstance(raw_map, list):
            for item in raw_map:
                if isinstance(item, dict) and item.get("path"):
                    sha_val = item.get("sha256") or item.get("digest") or item.get("hash")
                    if isinstance(sha_val, str) and sha_val.strip():
                        digests[str(item["path"])] = sha_val.strip()
    top_cf = pack.get("contract_files")
    if isinstance(top_cf, dict):
        for fp, sha in top_cf.items():
            if fp and isinstance(sha, str) and sha.strip():
                digests[str(fp)] = sha.strip()
            elif fp and isinstance(sha, dict):
                sha_val = sha.get("sha256") or sha.get("digest") or sha.get("hash")
                if isinstance(sha_val, str) and sha_val.strip():
                    digests[str(fp)] = sha_val.strip()
    elif isinstance(top_cf, list):
        for item in top_cf:
            if isinstance(item, dict) and item.get("path"):
                sha_val = item.get("sha256") or item.get("digest") or item.get("hash")
                if isinstance(sha_val, str) and sha_val.strip():
                    digests[str(item["path"])] = sha_val.strip()
    raw_ic = pack.get("interface_contracts")
    if isinstance(raw_ic, list):
        for ic in raw_ic:
            if not isinstance(ic, dict):
                continue
            for sub_key in ("contract_file_digests", "contract_files_sha256", "file_digests"):
                sub_map = ic.get(sub_key)
                if isinstance(sub_map, dict):
                    for fp, sha in sub_map.items():
                        if fp and isinstance(sha, str) and sha.strip():
                            digests[str(fp)] = sha.strip()
            cf = ic.get("contract_files")
            if isinstance(cf, dict):
                for fp, sha in cf.items():
                    if fp and isinstance(sha, str) and sha.strip():
                        digests[str(fp)] = sha.strip()
            elif isinstance(cf, list):
                for item in cf:
                    if isinstance(item, dict) and item.get("path") and isinstance(item.get("sha256"), str):
                        digests[str(item["path"])] = item["sha256"].strip()
    return digests


def _build_packet_contracts_and_waves_projection(
    run: dict[str, Any],
    latest_packet: dict[str, Any] | None,
    packets: list[dict[str, Any]],
    workflow: dict[str, Any] | None,
    plan_readiness: dict[str, Any] | None,
    progress_status: dict[str, Any] | None,
    workspaces: list[dict[str, Any]],
    diff_archives: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read-only projection of Teamwork packet_contracts and topological wave_handoffs."""
    meta = run.get("metadata") if isinstance(run.get("metadata"), dict) else {}
    raw_pc_map = meta.get("packet_contracts") if isinstance(meta.get("packet_contracts"), dict) else {}
    wf = workflow if isinstance(workflow, dict) else {}
    steps = [s for s in (wf.get("steps") or []) if isinstance(s, dict)]
    pr = plan_readiness if isinstance(plan_readiness, dict) else {}
    ps = progress_status if isinstance(progress_status, dict) else {}

    ws_by_id = {str(ws["id"]): ws for ws in workspaces if isinstance(ws, dict) and ws.get("id")}
    step_by_id = {str(s["id"]): s for s in steps if s.get("id")}
    step_by_key = {str(s["step_key"]): s for s in steps if s.get("step_key")}

    def _step_merged_ready(step: dict[str, Any]) -> bool:
        if step.get("state") != "done":
            return False
        cp = step.get("checkpoint") if isinstance(step.get("checkpoint"), dict) else {}
        if isinstance(cp.get("wave_handoff_pack"), dict) and cp["wave_handoff_pack"]:
            return True
        ws_id = step.get("workspace_id")
        if not ws_id:
            return True
        ws = ws_by_id.get(str(ws_id))
        if ws is None:
            return bool(cp.get("merge"))
        return str(ws.get("status") or "") in {"merged", "cleaned"} or bool(ws.get("merged_commit")) or bool(cp.get("merge"))

    # Normalize per-step wave_handoff_pack
    packs_by_step_id: dict[str, dict[str, Any]] = {}
    packs_list: list[dict[str, Any]] = []
    for step in steps:
        if step.get("kind") == "integration":
            continue
        cp = step.get("checkpoint") if isinstance(step.get("checkpoint"), dict) else {}
        raw_pack = cp.get("wave_handoff_pack")
        if not isinstance(raw_pack, dict) or not raw_pack:
            continue
        sid = str(step.get("id") or "")
        skey = str(raw_pack.get("step_key") or step.get("step_key") or sid)
        digests = _extract_pack_contract_digests(raw_pack)
        raw_changed = (
            raw_pack.get("changed_files")
            or raw_pack.get("file_statuses")
            or raw_pack.get("files")
            or []
        )
        changed_files: list[dict[str, str]] = []
        if isinstance(raw_changed, list):
            for entry in raw_changed[:50]:
                if isinstance(entry, dict) and entry.get("path"):
                    changed_files.append({
                        "path": str(entry["path"]),
                        "status": str(entry.get("status") or entry.get("code") or "M"),
                    })
                elif isinstance(entry, str) and entry.strip():
                    changed_files.append({"path": entry.strip(), "status": "M"})
        norm_pack = {
            **raw_pack,
            "step_id": sid,
            "step_key": skey,
            "owner": str(step.get("owner") or raw_pack.get("owner") or ""),
            "merged_commit": raw_pack.get("merged_commit") or raw_pack.get("snapshot_digest"),
            "summary": str(raw_pack.get("summary") or "").strip(),
            "changed_files": changed_files,
            "contract_file_digests": digests,
            "contract_digests": [{"path": fp, "sha256": sha} for fp, sha in digests.items()],
            "receipt_ref": (
                raw_pack.get("verification_id")
                or raw_pack.get("receipt_ref")
                or raw_pack.get("receipt_file")
            ),
            "merged_ready": _step_merged_ready(step),
            "merge_ready": _step_merged_ready(step),
        }
        packs_by_step_id[sid] = norm_pack
        packs_list.append(norm_pack)

    # Normalize versioned (or flat) packet_contracts
    _FLAT_CONTRACT_KEYS = {
        "status",
        "locked_decisions",
        "non_goals",
        "shared_readonly_paths",
        "interface_contracts",
        "version",
        "plan_gate_required",
        "readonly_violations",
    }
    is_flat_pc = bool(raw_pc_map) and any(k in _FLAT_CONTRACT_KEYS for k in raw_pc_map.keys())
    if is_flat_pc:
        flat_ver = str(
            raw_pc_map.get("version")
            or (latest_packet.get("version") if isinstance(latest_packet, dict) and latest_packet.get("version") is not None else "1")
        )
        versioned_pc_map: dict[str, Any] = {
            k: v for k, v in raw_pc_map.items() if k not in _FLAT_CONTRACT_KEYS and isinstance(v, dict)
        }
        versioned_pc_map.setdefault(flat_ver, raw_pc_map)
    else:
        versioned_pc_map = raw_pc_map

    by_version: dict[str, dict[str, Any]] = {}
    pkt_by_ver = {str(p["version"]): p for p in packets if isinstance(p, dict) and p.get("version") is not None}
    all_ver_keys = sorted(
        set(versioned_pc_map.keys()) | set(pkt_by_ver.keys()),
        key=lambda k: (0, int(k)) if str(k).isdigit() else (1, str(k)),
    )
    for vkey in all_ver_keys:
        raw_c = versioned_pc_map.get(vkey) if isinstance(versioned_pc_map.get(vkey), dict) else {}
        pkt_c = pkt_by_ver.get(vkey) if isinstance(pkt_by_ver.get(vkey), dict) else {}
        by_version[str(vkey)] = {
            "version": int(vkey) if str(vkey).isdigit() else vkey,
            "status": str(pkt_c.get("status") or raw_c.get("status") or "frozen"),
            "locked_decisions": [
                str(x).strip()
                for x in ((pkt_c.get("locked_decisions") if pkt_c.get("locked_decisions") is not None else raw_c.get("locked_decisions")) or [])
                if str(x).strip()
            ],
            "non_goals": [
                str(x).strip()
                for x in ((pkt_c.get("non_goals") if pkt_c.get("non_goals") is not None else raw_c.get("non_goals")) or [])
                if str(x).strip()
            ],
            "shared_readonly_paths": [
                str(x).strip()
                for x in ((pkt_c.get("shared_readonly_paths") if pkt_c.get("shared_readonly_paths") is not None else raw_c.get("shared_readonly_paths")) or [])
                if str(x).strip()
            ],
            "interface_contracts": [
                dict(ic)
                for ic in ((pkt_c.get("interface_contracts") if pkt_c.get("interface_contracts") is not None else raw_c.get("interface_contracts")) or [])
                if isinstance(ic, dict)
            ],
        }

    cur_ver = (
        str(latest_packet["version"])
        if isinstance(latest_packet, dict) and latest_packet.get("version") is not None
        else (all_ver_keys[-1] if all_ver_keys else None)
    )
    cur_base = by_version.get(cur_ver, {}) if cur_ver is not None else {}
    cur_status = str(
        (latest_packet.get("status") if isinstance(latest_packet, dict) else None)
        or cur_base.get("status")
        or ""
    ).strip()
    plan_gate_pending = cur_status == "draft_review"
    locked_decisions: list[str] = list(cur_base.get("locked_decisions") or [])
    non_goals: list[str] = list(cur_base.get("non_goals") or [])
    shared_readonly_paths: list[str] = list(cur_base.get("shared_readonly_paths") or [])
    raw_interfaces: list[dict[str, Any]] = list(cur_base.get("interface_contracts") or [])

    # Detect shared_readonly_paths violations (read-only, 0 disk I/O)
    readonly_violations: list[dict[str, Any]] = []
    seen_ro_keys: set[tuple[str, str, str]] = set()

    def _add_ro_violation(kind: str, actor: str, path_val: str, detail: str = "") -> None:
        k = (kind, actor, path_val)
        if k in seen_ro_keys:
            return
        seen_ro_keys.add(k)
        readonly_violations.append({
            "kind": kind,
            "owner": actor,
            "path": path_val,
            "detail": detail,
        })

    for mm in pr.get("contract_mismatches") or []:
        if isinstance(mm, dict) and "readonly" in str(mm.get("reason") or "").lower():
            paths = mm.get("paths") if isinstance(mm.get("paths"), list) else ([mm["path"]] if mm.get("path") else [])
            for p_item in paths or ["(readonly conflict)"]:
                _add_ro_violation(
                    str(mm.get("reason") or "readonly_path_conflict"),
                    str(mm.get("owner") or mm.get("step_key") or ""),
                    str(p_item),
                )
    for rc in (pr.get("readonly_path_conflicts") or pr.get("readonly_conflicts") or []):
        if isinstance(rc, dict):
            paths = rc.get("paths") if isinstance(rc.get("paths"), list) else ([rc["path"]] if rc.get("path") else [])
            for p_item in paths or ["(readonly conflict)"]:
                _add_ro_violation(
                    "readonly_path_conflict",
                    str(rc.get("owner") or rc.get("step_key") or ""),
                    str(p_item),
                )

    if shared_readonly_paths and isinstance(latest_packet, dict):
        from orchestrator.admission import (
            detect_readonly_ownership_conflicts,
            find_readonly_violations,
        )

        fo = latest_packet.get("file_ownership")
        if fo:
            for conflict in detect_readonly_ownership_conflicts(None, fo, shared_readonly_paths):
                c_owner = str(conflict.get("owner") or conflict.get("step_key") or "")
                c_ro = str(conflict.get("readonly_scope") or "")
                for c_path in conflict.get("paths") or [conflict.get("owner_scope") or "(readonly conflict)"]:
                    _add_ro_violation(
                        "ownership_overlap",
                        c_owner,
                        str(c_path),
                        f"overlaps {c_ro}" if c_ro else "",
                    )
        for ws_id, arch in diff_archives.items():
            ws_obj = ws_by_id.get(ws_id) or {}
            w_owner = str(ws_obj.get("worker_name") or ws_id)
            changed_paths = [
                str(fs["path"])
                for fs in (arch.get("file_statuses") or [])
                if isinstance(fs, dict) and fs.get("path")
            ]
            if changed_paths:
                for v_path in find_readonly_violations(None, changed_paths, shared_readonly_paths):
                    _add_ro_violation("modified_readonly_path", w_owner, str(v_path), "protected readonly path")

    mismatches = [m for m in (pr.get("contract_mismatches") or []) if isinstance(m, dict)]
    enriched_interfaces: list[dict[str, Any]] = []
    contract_producer_blocking_ids: set[str] = set()

    for idx, ic in enumerate(raw_interfaces):
        cid = str(ic.get("id") or f"contract_{idx + 1}").strip()
        p_key = str(ic.get("producer_step_key") or "").strip()
        c_keys = [
            str(k).strip()
            for k in (ic.get("consumer_step_keys") or [])
            if str(k).strip()
        ]
        c_files = [
            str(f).strip()
            for f in (ic.get("contract_files") or [])
            if isinstance(f, str) and f.strip()
        ]
        p_step = step_by_key.get(p_key) or step_by_id.get(p_key) if p_key and p_key != "frozen_packet" else None
        p_sid = str(p_step["id"]) if p_step and p_step.get("id") else None
        p_pack = packs_by_step_id.get(p_sid) if p_sid else None
        pack_digests = p_pack.get("contract_file_digests", {}) if isinstance(p_pack, dict) else {}

        file_digests: dict[str, str] = {}
        for cf_path in c_files:
            if cf_path in pack_digests:
                file_digests[cf_path] = pack_digests[cf_path]
            else:
                norm_cf = _norm_rel_path_key(cf_path)
                for k_path, sha_val in pack_digests.items():
                    if _norm_rel_path_key(k_path) == norm_cf:
                        file_digests[cf_path] = sha_val
                        break

        if not p_key or p_key == "frozen_packet":
            p_state = "frozen_packet"
            merged_ready = not plan_gate_pending
        elif p_step is not None:
            p_state = str(p_step.get("state") or "planned")
            merged_ready = _step_merged_ready(p_step)
        else:
            p_state = "unplanned"
            merged_ready = False

        dep_mismatch = any(
            m.get("reason") == "unmet_interface_producer_dependency"
            and (
                m.get("contract_id") == cid
                or m.get("id") == cid
                or (p_key and m.get("producer_step_key") == p_key)
            )
            for m in mismatches
        )

        consumer_step_ids: list[str] = []
        any_consumer_unfinished = False
        for ck in c_keys:
            c_step = step_by_key.get(ck) or step_by_id.get(ck)
            if c_step and c_step.get("id"):
                consumer_step_ids.append(str(c_step["id"]))
                if c_step.get("state") != "done":
                    any_consumer_unfinished = True
            else:
                any_consumer_unfinished = True

        if p_sid and not merged_ready and (any_consumer_unfinished or not c_keys):
            contract_producer_blocking_ids.add(p_sid)

        enriched_interfaces.append({
            "id": cid,
            "name": str(ic.get("title") or ic.get("name") or cid).strip(),
            "kind": str(ic.get("kind") or "interface").strip(),
            "title": str(ic.get("title") or ic.get("name") or cid).strip(),
            "signature": str(ic.get("signature") or "").strip(),
            "producer_step_key": p_key or "frozen_packet",
            "producer_step_id": p_sid,
            "producer_state": p_state,
            "consumer_step_keys": c_keys,
            "consumer_step_ids": consumer_step_ids,
            "contract_files": c_files,
            "contract_file_digests": file_digests,
            "contract_digests": [{"path": fp, "sha256": sha} for fp, sha in file_digests.items()],
            "verify_hint": str(ic.get("verify_hint") or "").strip(),
            "upstream_merged_ready": merged_ready,
            "upstream_merge_ready": merged_ready,
            "dependency_mismatch": dep_mismatch,
        })

    has_contracts = bool(
        plan_gate_pending
        or locked_decisions
        or non_goals
        or shared_readonly_paths
        or enriched_interfaces
        or readonly_violations
    )
    plan_gate_obj = {
        "status": (
            "awaiting_confirmation"
            if plan_gate_pending
            else ("confirmed" if cur_status in {"frozen", "active"} else (cur_status or "none"))
        ),
        "pending": plan_gate_pending,
        "required": plan_gate_pending,
    }
    packet_contracts_proj: dict[str, Any] = {
        "has_contracts": has_contracts,
        "version": int(cur_ver) if cur_ver and cur_ver.isdigit() else cur_ver,
        "status": cur_status or None,
        "plan_gate_pending": plan_gate_pending,
        "plan_gate": plan_gate_obj,
        "locked_decisions": locked_decisions,
        "non_goals": non_goals,
        "shared_readonly_paths": shared_readonly_paths,
        "readonly_clean": len(readonly_violations) == 0,
        "readonly_violations": readonly_violations,
        "interface_contracts": enriched_interfaces,
        "by_version": by_version,
    }

    # Topological Wave grouping (Wave 1 -> Wave 2 -> ... -> 整树终验)
    business_steps = [
        s for s in steps if s.get("kind") != "integration" and s.get("state") != "superseded"
    ]
    integration_step = next((s for s in steps if s.get("kind") == "integration"), None)
    biz_by_id = {str(s["id"]): s for s in business_steps if s.get("id")}
    biz_by_key = {str(s["step_key"]): s for s in business_steps if s.get("step_key")}

    parents_map: dict[str, list[str]] = {}
    children_map: dict[str, list[str]] = {sid: [] for sid in biz_by_id}
    for s in business_steps:
        sid = str(s["id"])
        raw_deps = s.get("dependencies") if isinstance(s.get("dependencies"), list) else []
        resolved_parents: list[str] = []
        for dep in raw_deps:
            dep_str = str(dep or "")
            target_id = dep_str if dep_str in biz_by_id else (str(biz_by_key[dep_str]["id"]) if dep_str in biz_by_key else None)
            if target_id and target_id != sid and target_id not in resolved_parents:
                resolved_parents.append(target_id)
                children_map.setdefault(target_id, []).append(sid)
        parents_map[sid] = resolved_parents

    in_deg = {sid: len(parents_map.get(sid, [])) for sid in biz_by_id}
    ready_queue = [str(s["id"]) for s in business_steps if in_deg.get(str(s["id"]), 0) == 0]
    level_of: dict[str, int] = {sid: 0 for sid in ready_queue}
    idx_q = 0
    while idx_q < len(ready_queue):
        cur_sid = ready_queue[idx_q]
        idx_q += 1
        for nxt_sid in children_map.get(cur_sid, []):
            in_deg[nxt_sid] = in_deg.get(nxt_sid, 1) - 1
            level_of[nxt_sid] = max(level_of.get(nxt_sid, 0), level_of[cur_sid] + 1)
            if in_deg[nxt_sid] == 0:
                ready_queue.append(nxt_sid)

    max_lvl = max(level_of.values(), default=-1)
    waves_by_lvl: dict[int, list[dict[str, Any]]] = {}
    for s in business_steps:
        sid = str(s["id"])
        lvl = level_of.get(sid, max_lvl + 1)
        waves_by_lvl.setdefault(lvl, []).append(s)

    dep_wait_parents: set[str] = set()
    for dw in ps.get("dependency_waits") or []:
        if isinstance(dw, dict):
            for dep_id in dw.get("dependencies") or []:
                if dep_id:
                    dep_wait_parents.add(str(dep_id))
    for p_sid, c_sids in children_map.items():
        p_step = biz_by_id.get(p_sid)
        if p_step and not _step_merged_ready(p_step):
            if any(biz_by_id.get(csid, {}).get("state") != "done" for csid in c_sids):
                dep_wait_parents.add(p_sid)

    blocking_step_ids = sorted(contract_producer_blocking_ids | dep_wait_parents)

    waves_out: list[dict[str, Any]] = []
    for w_idx, lvl in enumerate(sorted(waves_by_lvl.keys()), start=1):
        w_steps = waves_by_lvl[lvl]
        step_summaries = []
        done_cnt = 0
        pack_cnt = 0
        any_active = False
        for s in w_steps:
            sid = str(s["id"])
            st = str(s.get("state") or "planned")
            merged_ok = _step_merged_ready(s)
            has_pack = sid in packs_by_step_id
            if st == "done" and merged_ok:
                done_cnt += 1
            if has_pack:
                pack_cnt += 1
            if st not in {"planned", "done"}:
                any_active = True
            ws_id = str(s.get("workspace_id") or "") or None
            ws_obj = ws_by_id.get(ws_id) if ws_id else None
            step_summaries.append({
                "step_id": sid,
                "step_key": str(s.get("step_key") or sid),
                "owner": str(s.get("owner") or ""),
                "state": st,
                "workspace_id": ws_id,
                "workspace_status": str(ws_obj.get("status") or "") if ws_obj else None,
                "merged_ready": merged_ok,
                "has_handoff_pack": has_pack,
                "is_blocking_downstream": sid in blocking_step_ids,
            })
        if done_cnt == len(w_steps) and len(w_steps) > 0:
            w_status = "done"
        elif any_active or done_cnt > 0:
            w_status = "active"
        else:
            w_status = "pending"
        waves_out.append({
            "wave": w_idx,
            "wave_index": w_idx,
            "label": f"Wave {w_idx}",
            "kind": "wave",
            "status": w_status,
            "done_count": done_cnt,
            "total_count": len(w_steps),
            "handoff_pack_count": pack_cnt,
            "steps": step_summaries,
        })

    pipeline_out: list[dict[str, Any]] = list(waves_out)
    integration_gate_obj: dict[str, Any] | None = None
    if waves_out or integration_step is not None:
        if integration_step is not None:
            ig_state = str(integration_step.get("state") or "planned")
            ig_status = "done" if ig_state == "done" else ("active" if ig_state != "planned" else "pending")
            ig_id = str(integration_step.get("id") or "") or None
            ig_key = str(integration_step.get("step_key") or "final-integration")
        else:
            all_waves_done = bool(waves_out) and all(w["status"] == "done" for w in waves_out)
            ig_status = "done" if str(run.get("status") or "") == "completed" and all_waves_done else "pending"
            ig_state = "done" if ig_status == "done" else "uncreated"
            ig_id = None
            ig_key = "final-integration"
        integration_gate_obj = {
            "wave": len(waves_out) + 1,
            "label": "整树终验",
            "kind": "final_verify",
            "status": ig_status,
            "done": ig_status == "done",
            "step_id": ig_id,
            "step_key": ig_key,
            "state": ig_state,
            "done_count": 1 if ig_status == "done" else 0,
            "total_count": 1,
            "handoff_pack_count": 0,
            "steps": [],
        }
        pipeline_out.append(integration_gate_obj)

    has_cross_wave_deps = len(waves_out) >= 2
    wave_handoffs_proj: dict[str, Any] = {
        "has_waves": bool(has_cross_wave_deps or packs_list or blocking_step_ids),
        "waves": waves_out,
        "pipeline": pipeline_out,
        "integration_gate": integration_gate_obj,
        "packs": packs_list,
        "handoff_packs": packs_by_step_id,
        "blocking_contract_step_ids": blocking_step_ids,
        "blocking_contract_nodes": blocking_step_ids,
    }
    return packet_contracts_proj, wave_handoffs_proj


def create_app(
    settings: Settings | None = None,
    *,
    db: Database | None = None,
    start_watchdog: bool = True,
    keepalive_sec: float = 15.0,
    manage_pid_file: bool = False,
    codex_watch_interval_sec: float | None = None,
    start_gc: bool = True,
    gc_interval_sec: float | None = None,
    stale_background: bool | None = None,
) -> Starlette:
    """Build the Starlette HTTP/SSE application for tri-orchestrator.

    ``stale_background`` (default: the real daemon, i.e. ``manage_pid_file``; env
    TRI_ORCH_STALE_BACKGROUND=0/1 overrides) gives the session hooks' stale-evidence check a cache and
    one background scan thread, so large trees never push a hook past its client timeout.
    """
    cfg = settings or get_settings()
    owns_db = db is None
    watch_interval = (
        (1.0 if start_watchdog else 0.0)
        if codex_watch_interval_sec is None
        else float(codex_watch_interval_sec)
    )
    effective_gc_interval = float(
        cfg.gc_interval_sec if gc_interval_sec is None else gc_interval_sec
    )
    if start_gc and (not math.isfinite(effective_gc_interval) or effective_gc_interval <= 0):
        raise ValueError(f"gc_interval_sec must be > 0, got {effective_gc_interval}")

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        started_at = time.time()
        cfg.ensure_data_dir()
        upgrade_info: dict[str, Any] | None = None
        if owns_db:
            if require_runtime_schema(
                cfg.db_path, auto_upgrade_from=schema_upgrade.AUTO_UPGRADE_FROM
            ) == "auto":
                upgrade_info = await asyncio.to_thread(
                    schema_upgrade.begin_auto_upgrade, cfg.db_path, cfg.data_dir
                )
        try:
            database = db if db is not None else Database.from_settings(cfg)
        except BaseException:
            if upgrade_info is not None:
                schema_upgrade.abandon_auto_upgrade(cfg.db_path, cfg.data_dir, upgrade_info)
            raise
        compactor: schema_upgrade.BackgroundCompactor | None = None
        if owns_db:
            maintenance = await asyncio.to_thread(schema_upgrade.startup_maintenance, database, cfg.data_dir)
            if upgrade_info is not None:
                logger.info("Automatic schema upgrade: %s; startup maintenance: %s", upgrade_info, maintenance)
            elif (maintenance.get("vacuum") or {}).get("vacuumed"):
                logger.info("Startup maintenance reclaimed space: %s", maintenance["vacuum"])
            if not maintenance["compaction"]["done"]:
                compactor = schema_upgrade.BackgroundCompactor(database)
                compactor.start()
            database.reconcile_codex_projects()
        board = BoardService(database, cfg)
        workspace_mgr = WorkspaceManager(database, cfg)
        event_bus = EventBus()
        dispatcher = RpcDispatcher(database, board, workspace_mgr, event_bus)
        env_bg = os.environ.get("TRI_ORCH_STALE_BACKGROUND", "").strip()
        use_stale_bg = (
            env_bg == "1" if env_bg in {"0", "1"}
            else (manage_pid_file if stale_background is None else bool(stale_background))
        )
        stale_executor: ThreadPoolExecutor | None = None
        if use_stale_bg:
            stale_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tri-stale")
            dispatcher.stale_monitor = StaleEvidenceMonitor(
                dispatcher.workflow,
                board.stale_fingerprint,
                executor=stale_executor,
                closeout_due_fn=dispatcher._closeout_due,
            )
        dispatcher.native_actions.recover()
        watchdog = StallWatchdog(database, board, event_bus)
        shutdown_event = asyncio.Event()

        app.state.settings = cfg
        app.state.started_at = started_at
        app.state.schema_upgrade = upgrade_info
        app.state.manifest_compactor = compactor
        app.state.db = database
        app.state.board = board
        app.state.workspace_mgr = workspace_mgr
        app.state.event_bus = event_bus
        app.state.dispatcher = dispatcher
        app.state.inbox = dispatcher.inbox
        app.state.workflow = dispatcher.workflow
        app.state.inbox_wait_tasks = set()
        app.state.directory_opener_tasks = set()
        app.state.watchdog = watchdog
        app.state.shutdown_event = shutdown_event

        if manage_pid_file:
            _write_pid_file(cfg, started_at=started_at)

        watchdog_task: asyncio.Task[None] | None = None
        if start_watchdog:
            watchdog_task = asyncio.create_task(watchdog.run())

        async def _watch_codex_catalog() -> None:
            last_fp = await asyncio.to_thread(codex_bridge.get_codex_state_fingerprint)
            while not shutdown_event.is_set():
                try:
                    await asyncio.wait_for(shutdown_event.wait(), timeout=watch_interval)
                    break
                except asyncio.TimeoutError:
                    pass
                try:
                    current_fp = await asyncio.to_thread(codex_bridge.get_codex_state_fingerprint)
                except Exception:
                    logger.exception("Failed to inspect Codex catalog fingerprint")
                    continue
                if current_fp != last_fp:
                    last_fp = current_fp
                    codex_bridge.invalidate_catalog_cache()
                    event_bus.publish(
                        "codex_catalog_updated",
                        {"changed_at": time.time()},
                        run_id=None,
                    )

        codex_watch_task: asyncio.Task[None] | None = None
        if watch_interval > 0:
            codex_watch_task = asyncio.create_task(_watch_codex_catalog())

        async def _run_gc_loop() -> None:
            while not shutdown_event.is_set():
                gc_future = asyncio.ensure_future(
                    asyncio.to_thread(
                        gc.run_gc,
                        database,
                        workspace_mgr,
                        cfg,
                        include_all_completed=False,
                    )
                )
                try:
                    gc_result = await asyncio.shield(gc_future)
                except asyncio.CancelledError:
                    try:
                        await gc_future
                    except Exception:
                        logger.exception("Background GC pass failed during shutdown")
                    raise
                except Exception:
                    logger.exception("Background GC pass failed")
                else:
                    publish_future = asyncio.ensure_future(
                        asyncio.to_thread(_publish_gc_events, database, event_bus, gc_result)
                    )
                    try:
                        await asyncio.shield(publish_future)
                    except asyncio.CancelledError:
                        try:
                            await publish_future
                        except Exception:
                            logger.exception("Failed to publish background GC events during shutdown")
                        raise
                    except Exception:
                        logger.exception("Failed to publish background GC events")

                try:
                    await asyncio.wait_for(
                        shutdown_event.wait(), timeout=effective_gc_interval
                    )
                    break
                except asyncio.TimeoutError:
                    continue

        gc_task: asyncio.Task[None] | None = None
        if start_gc:
            gc_task = asyncio.create_task(_run_gc_loop())
        app.state.gc_task = gc_task

        try:
            yield
        finally:
            shutdown_event.set()
            waiting = (*app.state.inbox_wait_tasks, *app.state.directory_opener_tasks)
            for task in waiting:
                task.cancel()
            # A cancelled short DB read must finish before its connection is closed.
            await asyncio.gather(*waiting, return_exceptions=True)
            watchdog.stop()
            for bg_task in (watchdog_task, codex_watch_task, gc_task):
                if bg_task is not None:
                    bg_task.cancel()
                    try:
                        await bg_task
                    except asyncio.CancelledError:
                        pass
            dispatcher.stale_monitor.shutdown()
            if stale_executor is not None:
                # Cancel queued work; an active scan still owns a connection to this database.
                await asyncio.to_thread(stale_executor.shutdown, wait=True, cancel_futures=True)
            if compactor is not None:
                await asyncio.to_thread(compactor.stop)
            if manage_pid_file:
                _remove_pid_file_if_owner(cfg)
            if owns_db:
                database.close()

    # ------------------------------------------------------------------
    # Static Dashboard Routes
    # ------------------------------------------------------------------

    def _serve_web_file(filename: str, media_type: str) -> Response:
        target = (WEB_DIR / filename).resolve(strict=False)
        if not target.is_file():
            return _json_error(404, f"Static asset not found: {filename}", error_type="FileNotFoundError")
        return Response(
            content=target.read_bytes(),
            media_type=media_type,
            headers={"Cache-Control": "no-cache"},
        )

    async def web_index(request: Request) -> Response:
        del request
        return _serve_web_file("index.html", "text/html; charset=utf-8")

    async def web_styles(request: Request) -> Response:
        del request
        return _serve_web_file("styles.css", "text/css; charset=utf-8")

    async def web_app_js(request: Request) -> Response:
        del request
        return _serve_web_file("app.js", "application/javascript; charset=utf-8")

    async def web_mascot_sprites_js(request: Request) -> Response:
        del request
        return _serve_web_file("mascot-sprites.js", "application/javascript; charset=utf-8")

    # ------------------------------------------------------------------
    # Health & RPC Bridge
    # ------------------------------------------------------------------

    async def api_health(request: Request) -> JSONResponse:
        state = request.app.state
        return JSONResponse(
            {
                "status": "ok",
                "ok": True,
                "pid": os.getpid(),
                "host": state.settings.host,
                "port": state.settings.port,
                "data_dir": str(state.settings.data_dir),
                "started_at": state.started_at,
                "sse_subscribers": state.event_bus.subscriber_count(),
                "software_version": __version__,
                "stale_role_contracts": await asyncio.to_thread(_stale_role_contracts),
                "schema_version": SCHEMA_VERSION,
                "manifest_compaction": await asyncio.to_thread(state.db.manifest_compaction_status),
                "host_wake": host_features.host_wake_status(probe=host_features.cached_probe),
                "capabilities": [
                    "durable_inbox_v1",
                    "workflow_gates_v1",
                    "async_inbox_wait_v1",
                    "workflow_modes_v2",
                    "native_actions_v1",
                    "verification_receipts_v1",
                    "plan_admission_v1",
                    "compact_handoff_v1",
                    "recipient_groups_v1",
                    "progress_classification_v1",
                    "workflow_reviews_v1",
                    "macro_rpc_v1",
                    "compact_board_v1",
                    "workflow5_direct_spawn_v1",
                    "session_hooks_v1",
                    "agent_model_tracking_v1",
                    "codex_catalog_sync_v1",
                    "manifest_store_v1",
                ],
            }
        )

    async def api_tools(request: Request) -> JSONResponse:
        dispatcher: RpcDispatcher = request.app.state.dispatcher
        return JSONResponse({"tools": dispatcher.list_tools()})

    async def api_rpc(request: Request) -> Response:
        dispatcher: RpcDispatcher = request.app.state.dispatcher
        try:
            body = await _parse_json_body(request)
            tool_name = body.get("tool") or body.get("name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise ValueError("Missing required 'tool' field in /api/rpc request")
            name = tool_name.strip()
            arguments = dispatcher.validate_arguments(name, body.get("arguments"))
            if name == "inbox_wait":
                await asyncio.to_thread(dispatcher.record_activity, name, arguments)
                result = await request_wait(request, arguments)
                if result is None:
                    return Response(status_code=499)
            else:
                result = await asyncio.to_thread(dispatcher.dispatch, name, arguments)
            return JSONResponse({"ok": True, "tool": tool_name.strip(), "result": result})
        except Exception as exc:
            return _map_exception_to_response(exc)

    # ------------------------------------------------------------------
    # Projects, Runs, Snapshot, Export
    # ------------------------------------------------------------------

    def _dashboard_projects(database: Database, include_merged: bool) -> list[dict[str, Any]]:
        activity = database.dashboard_project_activity()
        return [
            {
                **project,
                "display_name": project["codex_project_name"] or project["name"],
                **{key: counts.get(key, 0) for key in ("active_run_count", "active_session_count", "total_run_count")},
            }
            for project in database.list_projects()
            if include_merged or project["canonical_project_id"] is None
            for counts in [activity.get(project["canonical_project_id"] or project["id"], {})]
        ]

    def _concurrent_risk(canonical_id: str, activity: dict[str, dict[str, Any]]) -> dict[str, Any]:
        counts = activity.get(canonical_id, {})
        active_count = counts.get("active_run_count", 0)
        return {
            "canonical_project_id": canonical_id,
            "concurrent_project_active_count": active_count,
            "concurrent_local_write_risk": active_count > 1 and bool(counts["has_local_writer"]),
        }

    def _enrich_runs(
        database: Database, runs: list[dict[str, Any]], activity: dict[str, dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not runs:
            return []
        projects = {project["id"]: project for project in database.list_projects()}
        threads = codex_bridge.get_threads_meta(run["session_id"] for run in runs if run["session_id"])
        enriched = []
        for run in runs:
            project = projects[run["project_id"]]
            canonical = projects[project["canonical_project_id"] or project["id"]]
            thread = threads.get(run["session_id"]) or {}
            thread_name = thread.get("title")
            enriched.append({
                **run,
                **_concurrent_risk(canonical["id"], activity),
                "codex_thread_name": thread_name,
                "codex_project_name": canonical["codex_project_name"] or project["codex_project_name"]
                or thread.get("codex_project_name"),
                "session_display_name": thread_name or (run["title"] if run["session_id"] else None),
                "codex_model": thread.get("model"),
                "codex_reasoning_effort": thread.get("reasoning_effort"),
                "codex_model_provider": thread.get("model_provider"),
            })
        return enriched

    def _build_codex_catalog_projection(
        database: Database, *, mode: str | None = None
    ) -> dict[str, Any] | None:
        runs_by_session: dict[str, list[dict[str, Any]]] = {}
        for run in database.list_runs(limit=None):
            if run["session_id"]:
                runs_by_session.setdefault(run["session_id"], []).append(run)

        raw = codex_bridge.get_codex_catalog(include_exec_session_ids=runs_by_session.keys())
        if raw is None:
            return None

        effective_mode = None if mode in {None, "all"} else mode
        db_projects = database.list_projects()
        db_by_id = {proj["id"]: proj for proj in db_projects}
        activity = database.dashboard_project_activity()
        db_by_root: dict[str, dict[str, Any]] = {}
        db_with_keys: list[tuple[str, dict[str, Any]]] = []
        for proj in db_projects:
            key = codex_bridge._path_key(proj["root_path"])
            db_with_keys.append((key, proj))
            existing = db_by_root.get(key)
            if existing is None or (
                existing["canonical_project_id"] is not None
                and proj["canonical_project_id"] is None
            ):
                db_by_root[key] = proj

        desktop_by_id = {p["codex_project_id"]: p for p in raw["projects"]}
        desktop_roots = [
            {"project_id": p["codex_project_id"], "name": p["name"], "root_path": root}
            for p in raw["projects"]
            for root in p["root_paths"]
        ]
        registered_roots = [
            {"project_id": p["id"], "name": p["name"], "root_path": p["root_path"]}
            for p in db_by_root.values()
        ]
        cli_by_root: dict[str, dict[str, Any]] = {}

        def canonical_db_project(project: dict[str, Any]) -> dict[str, Any]:
            return db_by_id[project["canonical_project_id"]] if project["canonical_project_id"] else project

        def desktop_project_id(thread: codex_bridge._CodexCatalogThread) -> str | None:
            codex_id = thread["codex_project_id"]
            if codex_id in desktop_by_id:
                return codex_id
            match = codex_bridge._match_project(thread["cwd"], desktop_roots)
            if match is not None:
                return match["project_id"]
            for run in runs_by_session.get(thread["session_id"], []):
                project = db_by_id[run["project_id"]]
                canonical = canonical_db_project(project)
                for p in (project, canonical):
                    if p["codex_project_id"] in desktop_by_id:
                        return p["codex_project_id"]
                for root in (run["execution_root"], project["root_path"], canonical["root_path"]):
                    match = codex_bridge._match_project(root, desktop_roots)
                    if match is not None:
                        return match["project_id"]
            return None

        @cache
        def cli_git_root(cwd: str, *, parents: bool) -> str | None:
            path = Path(cwd)
            if not path.is_absolute():
                return None
            for candidate in (path, *path.parents) if parents else (path,):
                try:
                    if (candidate / ".git").exists():
                        return str(candidate)
                except OSError:
                    continue
            return None

        pending_threads = raw["unmatched_cli_threads"]
        for sid in raw["missing_session_ids"]:
            run = runs_by_session[sid][0]
            root = db_by_id[run["project_id"]]["root_path"]
            cwd = run["execution_root"] or root
            if codex_bridge._is_internal_chatgpt_project_root(cwd):
                continue
            metadata = run["metadata"]
            source = codex_bridge._clean_opt_str(metadata.get("codex_source")) if isinstance(metadata, dict) else None
            if source is not None:
                source = source.lower()
            pending_threads.append({
                "session_id": sid,
                "title": run["title"],
                "cwd": cwd,
                "codex_project_id": None,
                "codex_project_name": None,
                "codex_project_root": None,
                "is_pinned": False,
                "created_at": run["created_at"],
                "updated_at": run["updated_at"],
                "model": run["trigger_model"],
                "reasoning_effort": run["trigger_reasoning_effort"],
                "model_provider": None,
                "codex_source": source,
                "client_kind": "cli" if source in {"cli", "exec"} else "desktop",
            })

        for thread in pending_threads:
            desktop_id = desktop_project_id(thread)
            if desktop_id is not None:
                cp = desktop_by_id[desktop_id]
            else:
                bound_runs = runs_by_session.get(thread["session_id"])
                if bound_runs:
                    db_project = canonical_db_project(db_by_id[bound_runs[0]["project_id"]])
                else:
                    match = codex_bridge._match_project(thread["cwd"], registered_roots)
                    db_project = canonical_db_project(db_by_id[match["project_id"]]) if match else None
                cwd = thread["cwd"]
                if db_project:
                    root = db_project["root_path"]
                    is_git = db_project["is_git"] or cli_git_root(root, parents=False) is not None
                else:
                    git_root = cli_git_root(cwd, parents=True)
                    root = git_root or cwd
                    is_git = git_root is not None
                root_key = codex_bridge._path_key(root)
                cp = cli_by_root.get(root_key)
                if cp is None:
                    cp = {
                        "codex_project_id": None,
                        "name": db_project["name"] if db_project else (Path(root).name or root or "CLI"),
                        "root_path": root,
                        "position": len(raw["projects"]) + len(cli_by_root),
                        "is_git": is_git,
                        "project_origin": "cli",
                        "threads": [],
                    }
                    cli_by_root[root_key] = cp
                if thread["codex_source"] is None:
                    thread["client_kind"] = "cli"
            thread.update(
                codex_project_id=cp["codex_project_id"],
                codex_project_name=cp["name"],
                codex_project_root=cp["root_path"],
            )
            cp["threads"].append(thread)

        projected_projects: list[dict[str, Any]] = []
        global_active_runs: list[dict[str, Any]] = []
        concurrent_risks: list[dict[str, Any]] = []

        for cp in (*raw["projects"], *cli_by_root.values()):
            root_key = codex_bridge._path_key(cp["root_path"])
            root_prefix = root_key.rstrip("/") + "/"
            db_proj = db_by_root.get(root_key)
            project_origin = cp["project_origin"]
            if db_proj:
                proj_id = db_proj["id"]
            elif project_origin == "desktop":
                proj_id = f"codex:{cp['codex_project_id']}"
            else:
                proj_id = "codex:cli:" + hashlib.sha256(root_key.encode("utf-8")).hexdigest()
            db_project_id = db_proj["id"] if db_proj else None

            matching_activity_ids: set[str] = {
                str(proj["canonical_project_id"] or proj["id"])
                for p_key, proj in db_with_keys
                if p_key == root_key or p_key.startswith(root_prefix)
            }

            threads_out: list[dict[str, Any]] = []
            proj_all_runs: list[dict[str, Any]] = []
            proj_active_runs_all_modes = 0
            proj_active_sessions: set[str] = set()
            proj_total_runs = 0

            for ct in sorted(cp["threads"], key=codex_bridge._catalog_thread_sort_key):
                raw_thread_runs = sorted(
                    runs_by_session.get(ct["session_id"], []),
                    key=lambda r: (r.get("session_seq") or 0, r.get("updated_at") or 0.0),
                    reverse=True,
                )
                decorated_all: list[dict[str, Any]] = []
                for r in raw_thread_runs:
                    if r.get("status") == "active":
                        matching_activity_ids.add(canonical_db_project(db_by_id[r["project_id"]])["id"])
                    copy_r = {
                        **r,
                        "canonical_project_id": proj_id,
                        "codex_project_id": cp["codex_project_id"],
                        "codex_project_name": cp["name"],
                        "codex_thread_name": ct["title"],
                        "session_display_name": ct["title"],
                        "codex_model": ct["model"],
                        "codex_reasoning_effort": ct["reasoning_effort"],
                        "codex_model_provider": ct["model_provider"],
                    }
                    decorated_all.append(copy_r)

                active_in_thread = [r for r in decorated_all if r.get("status") == "active"]
                active_count = len(active_in_thread)
                if active_count > 0:
                    proj_active_sessions.add(ct["session_id"])
                    proj_active_runs_all_modes += active_count
                global_active_runs.extend(active_in_thread)

                visible_runs = (
                    decorated_all
                    if effective_mode is None
                    else [r for r in decorated_all if r.get("mode") == effective_mode]
                )
                proj_total_runs += len(visible_runs)
                proj_all_runs.extend(decorated_all)

                threads_out.append({
                    **ct,
                    "project_id": proj_id,
                    "active_count": active_count,
                    "runs": visible_runs,
                })

            has_local_writer = any(
                bool(activity.get(cid, {}).get("has_local_writer"))
                for cid in matching_activity_ids
            )
            concurrent_risk = proj_active_runs_all_modes > 1 and has_local_writer
            for r in proj_all_runs:
                r["concurrent_project_active_count"] = proj_active_runs_all_modes
                r["concurrent_local_write_risk"] = concurrent_risk
            if concurrent_risk:
                concurrent_risks.append({
                    "canonical_project_id": proj_id,
                    "concurrent_project_active_count": proj_active_runs_all_modes,
                    "concurrent_local_write_risk": True,
                })

            projected_projects.append({
                "id": proj_id,
                "codex_project_id": cp["codex_project_id"],
                "db_project_id": db_project_id,
                "name": cp["name"],
                "display_name": cp["name"],
                "root_path": cp["root_path"],
                "position": cp["position"],
                "is_git": cp["is_git"],
                "project_kind": db_proj["project_kind"] if project_origin == "cli" and db_proj else "workspace",
                "canonical_project_id": None,
                "project_origin": project_origin,
                "client_kinds": sorted({t["client_kind"] for t in threads_out}) or [project_origin],
                "active_run_count": proj_active_runs_all_modes,
                "active_session_count": len(proj_active_sessions),
                "total_run_count": proj_total_runs,
                "thread_count": len(threads_out),
                "threads": threads_out,
            })

        global_active_runs.sort(
            key=lambda r: (r.get("updated_at") or 0.0, r.get("created_at") or 0.0),
            reverse=True,
        )
        return {
            "available": True,
            "projects": projected_projects,
            "global_active_runs": global_active_runs,
            "concurrent_risks": concurrent_risks,
        }

    async def api_codex_catalog(request: Request) -> JSONResponse:
        database: Database = request.app.state.db
        mode = request.query_params.get("mode") or "all"
        if mode != "all" and mode not in VALID_RUN_MODES:
            return _json_error(400, f"Invalid mode: {mode!r}", error_type="ValueError")

        def build() -> dict[str, Any]:
            projection = _build_codex_catalog_projection(database, mode=mode)
            if projection is None:
                return {
                    "available": False,
                    "projects": [],
                    "global_active_runs": [],
                    "concurrent_risks": [],
                }
            return projection

        return JSONResponse(await asyncio.to_thread(build))

    async def api_projects(request: Request) -> JSONResponse:
        database: Database = request.app.state.db
        include_merged = request.query_params.get("include_merged", "1")
        if include_merged not in {"0", "1"}:
            return _json_error(400, "include_merged must be 0 or 1", error_type="ValueError")

        def build() -> dict[str, Any]:
            projects = _dashboard_projects(database, include_merged == "1")
            payload: dict[str, Any] = {"projects": projects}
            codex_catalog = _build_codex_catalog_projection(database)
            if codex_catalog is not None:
                payload["codex_catalog"] = codex_catalog
            return payload

        return JSONResponse(await asyncio.to_thread(build))

    async def api_runs(request: Request) -> JSONResponse:
        database: Database = request.app.state.db
        qp = request.query_params
        project_id = qp.get("project_id") or None
        status = qp.get("status") or None
        mode = qp.get("mode") or None
        raw_limit = qp.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 100
        except ValueError:
            return _json_error(400, f"Invalid limit: {raw_limit!r}", error_type="ValueError")

        def build() -> dict[str, Any]:
            effective_mode = None if mode == "all" else mode
            if project_id and project_id.startswith("codex:"):
                projection = _build_codex_catalog_projection(database, mode=mode or "all")
                matched: list[dict[str, Any]] = []
                if projection is not None:
                    for proj in projection["projects"]:
                        if proj["id"] == project_id:
                            for thread in proj["threads"]:
                                for run in thread["runs"]:
                                    if status is not None and run.get("status") != status:
                                        continue
                                    matched.append(run)
                            break
                matched.sort(
                    key=lambda r: (r.get("updated_at") or 0.0, r.get("created_at") or 0.0),
                    reverse=True,
                )
                return {"runs": matched[: max(1, limit)]}

            runs = database.list_runs(
                project_id=project_id, status=status, mode=effective_mode,
                limit=limit, include_merged=True,
            )
            enriched = _enrich_runs(database, runs, database.dashboard_project_activity())
            if project_id is not None:
                projection = _build_codex_catalog_projection(database, mode=mode or "all")
                if projection is not None:
                    existing_ids = {r["id"] for r in enriched}
                    for proj in projection["projects"]:
                        if proj["id"] == project_id or proj.get("db_project_id") == project_id:
                            for thread in proj["threads"]:
                                for run in thread["runs"]:
                                    if run["id"] in existing_ids:
                                        continue
                                    if status is not None and run.get("status") != status:
                                        continue
                                    enriched.append(run)
                                    existing_ids.add(run["id"])
                            enriched.sort(
                                key=lambda r: (r.get("updated_at") or 0.0, r.get("created_at") or 0.0),
                                reverse=True,
                            )
                            enriched = enriched[: max(1, limit)]
                            break
            return {"runs": enriched}

        return JSONResponse(await asyncio.to_thread(build))

    async def api_sessions(request: Request) -> JSONResponse:
        database: Database = request.app.state.db
        qp = request.query_params
        project_id = qp.get("project_id") or "all"
        status = qp.get("status", "all")
        mode = qp.get("mode", "all")
        if status not in {"active", "all"} or mode not in VALID_RUN_MODES | {"all"}:
            return _json_error(400, "Invalid session status or mode", error_type="ValueError")

        def build() -> dict[str, Any]:
            project = database.get_project(project_id) if project_id != "all" else None
            selected = database.list_runs(
                project_id=(project["canonical_project_id"] or project_id) if project else (
                    None if project_id == "all" else project_id
                ),
                status=None if status == "all" else status,
                mode=None if mode == "all" else mode,
                include_merged=True,
                limit=None,
            )
            global_active = database.list_runs(status="active", limit=None) if project_id != "all" or mode != "all" else [
                run for run in selected if run["status"] == "active"
            ]
            activity = database.dashboard_project_activity()
            by_id = {run["id"]: run for run in (*selected, *global_active)}
            enriched = {run["id"]: run for run in _enrich_runs(database, list(by_id.values()), activity)}
            groups: dict[tuple[str, str | None], dict[str, Any]] = {}
            for raw in selected:
                run = enriched[raw["id"]]
                canonical_id, session_id = run["canonical_project_id"], run["session_id"]
                group = groups.setdefault((canonical_id, session_id), {
                    "project_id": canonical_id,
                    "canonical_project_id": canonical_id,
                    "session_id": session_id if session_id is not None else "unbound",
                    "codex_thread_name": run["codex_thread_name"],
                    "session_display_name": run["session_display_name"],
                    "codex_model": run.get("codex_model"),
                    "codex_reasoning_effort": run.get("codex_reasoning_effort"),
                    "codex_model_provider": run.get("codex_model_provider"),
                    "runs": [],
                    "active_count": 0,
                })
                group["runs"].append(run)
                group["active_count"] += run["status"] == "active"
            for group in groups.values():
                group["runs"].sort(key=lambda run: (run["session_seq"], run["updated_at"]), reverse=True)
                model_run = next((r for r in group["runs"] if r.get("codex_model") is not None), group["runs"][0])
                group["codex_model"] = model_run.get("codex_model")
                group["codex_reasoning_effort"] = model_run.get("codex_reasoning_effort")
                group["codex_model_provider"] = model_run.get("codex_model_provider")
            sessions = sorted(
                groups.values(),
                key=lambda group: (
                    group["active_count"] > 0,
                    max((run["updated_at"] for run in group["runs"]), default=0.0),
                ),
                reverse=True,
            )
            payload: dict[str, Any] = {
                "sessions": sessions,
                "global_active_runs": [enriched[run["id"]] for run in global_active],
                "concurrent_risks": [
                    risk for canonical_id in sorted(activity)
                    if (risk := _concurrent_risk(canonical_id, activity))["concurrent_local_write_risk"]
                ],
            }
            codex_catalog = _build_codex_catalog_projection(database, mode=mode)
            if codex_catalog is not None:
                payload["codex_catalog"] = codex_catalog
            return payload

        return JSONResponse(await asyncio.to_thread(build))

    async def api_run(request: Request) -> JSONResponse:
        database: Database = request.app.state.db
        run_id = request.path_params["run_id"]
        try:
            run = await asyncio.to_thread(database.get_run, run_id)
            if run is None:
                raise NotFoundError(f"Run not found: {run_id}")
            project = await asyncio.to_thread(database.get_project, run["project_id"])
            return JSONResponse({"run": run, "project": project})
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _build_run_summary_sync(state: Any, run_id: str) -> dict[str, Any]:
        database: Database = state.db
        board: BoardService = state.board

        run = database.get_run(run_id)
        if run is None:
            raise NotFoundError(f"Run not found: {run_id}")
        project = database.get_project(run["project_id"])
        [dashboard_run] = _enrich_runs(database, [run], database.dashboard_project_activity())
        packets = database.list_task_packets(run_id)
        latest_packet = packets[-1] if packets else None
        status_summary = board.board_status(run_id)

        # Disk checks are explicitly requested through workspace diff/status.
        # An omitted count means not inspected, never a fabricated clean result.
        workspaces = status_summary["workspaces"]
        enriched_workers, helper_subagents, session_subagents, model_summary = _enrich_snapshot_agents(
            database, dashboard_run, status_summary["workers"]
        )
        # Members whose spawn was confirmed after the run ended keep their workspace guarded until a human
        # confirms they stopped; the console offers 标记已停止 for them even when recorded 'stopped'.
        unconfirmed = (
            database.post_close_spawn_unconfirmed_names(run_id) if run["status"] in ENDED_RUN_STATUSES else set()
        )
        enriched_workers = [
            {**w, "post_close_spawn_unconfirmed": w.get("name") in unconfirmed and w.get("status") != "killed"}
            for w in enriched_workers
        ]

        channels = [ch["channel"] for ch in status_summary["channels"]]
        for default_ch in ("main", "human"):
            if default_ch not in channels:
                channels.append(default_ch)

        human_message_states = _build_human_message_states(database, run_id, status_summary)
        diff_archives = _query_workspace_diff_archives_light(database, run_id)
        boost_evidence = _build_boost_evidence_projection(
            dashboard_run,
            status_summary["workflow"],
            enriched_workers,
            workspaces,
            diff_archives,
        )
        packet_contracts, wave_handoffs = _build_packet_contracts_and_waves_projection(
            dashboard_run,
            latest_packet,
            packets,
            status_summary["workflow"],
            status_summary["plan_readiness"],
            status_summary["progress_status"],
            workspaces,
            diff_archives,
        )

        return {
            "run": dashboard_run,
            "session_turns": database.list_run_session_turns(run),
            "project": project,
            "task_packet": latest_packet,
            "task_packets": packets,
            "packet_contracts": packet_contracts,
            "wave_handoffs": wave_handoffs,
            "boost_evidence": boost_evidence,
            "workers": enriched_workers,
            "helper_subagents": helper_subagents,
            "session_subagents": session_subagents,
            "model_summary": model_summary,
            "workspaces": workspaces,
            "message_count": sum(ch["message_count"] for ch in status_summary["channels"]),
            "channels": channels,
            "latest_seq": status_summary["latest_seq"],
            "stalled_workers": status_summary["stalled_workers"],
            "control_requests": status_summary["control_requests"],
            "workflow": status_summary["workflow"],
            "inbox": status_summary["inbox"],
            "native_actions": status_summary["native_actions"],
            "human_message_states": human_message_states,
            "resume_context": status_summary["resume_context"],
            "plan_readiness": status_summary["plan_readiness"],
            "progress_status": status_summary["progress_status"],
        }

    def _dashboard_page_sync(request: Request, *, summary: bool) -> JSONResponse:
        run_id = request.path_params["run_id"]
        db = request.app.state.db
        query = request.query_params

        def cursor(name: str) -> int | None:
            if name not in query:
                return None
            raw = query[name]
            if len(query.getlist(name)) != 1 or not re.fullmatch(r"[0-9]{1,19}", raw) or int(raw) > 2**63 - 1:
                raise ValueError(f"Invalid {name}: expected one non-negative SQLite sequence")
            return int(raw)

        before, since, through = (cursor(key) for key in ("before_seq", "since_seq", "through_seq"))
        if before is not None and since is not None:
            raise ValueError("before_seq and since_seq are mutually exclusive")
        if through is not None and (summary or since is None or through < since):
            raise ValueError("through_seq requires a messages page with since_seq <= through_seq")
        if summary:
            result = _build_run_summary_sync(request.app.state, run_id)
            through = result["latest_seq"]
        else:
            if before is None and since is None:
                raise ValueError("A message page requires before_seq or since_seq")
            if db.get_run(run_id) is None:
                raise NotFoundError(f"Run not found: {run_id}")
            result = {"run_id": run_id}
        result.update(_message_page(db, run_id, before_seq=before, since_seq=since, through_seq=through))
        return JSONResponse(result)

    async def api_run_snapshot(request: Request) -> JSONResponse:
        try:
            return await asyncio.to_thread(_dashboard_page_sync, request, summary=True)
        except Exception as exc:
            return _map_exception_to_response(exc)

    async def api_run_messages(request: Request) -> JSONResponse:
        try:
            return await asyncio.to_thread(_dashboard_page_sync, request, summary=False)
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _export_sync(state: Any, run_id: str, fmt: str) -> StreamingResponse:
        span = state.db.board_message_range(run_id)
        bundle = _build_run_summary_sync(state, run_id)
        bundle.update(exported_at_utc=_format_utc_iso(time.time()), message_range=span,
                      message_count=span["count"], latest_seq=span["last_seq"] or 0)
        return _export_response(state.db, bundle, fmt)

    async def api_run_export(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        fmt = (request.query_params.get("format") or "md").strip().lower()
        if fmt not in {"md", "json"}:
            return _json_error(
                400,
                f"Unsupported export format {fmt!r}; expected 'md' or 'json'",
                error_type="ValueError",
            )
        try:
            return await asyncio.to_thread(_export_sync, request.app.state, run_id, fmt)
        except Exception as exc:
            return _map_exception_to_response(exc)

    # ------------------------------------------------------------------
    # SSE Live Stream
    # ------------------------------------------------------------------

    async def api_events(request: Request) -> StreamingResponse:
        event_bus: EventBus = request.app.state.event_bus
        shutdown_event: asyncio.Event = request.app.state.shutdown_event
        run_id = request.query_params.get("run_id") or None
        sub_id, queue = event_bus.subscribe(run_id=run_id)

        async def event_stream() -> AsyncIterator[str]:
            try:
                yield "retry: 2000\n\n: connected\n\n"
                while not shutdown_event.is_set():
                    if await request.is_disconnected():
                        break
                    get_task = asyncio.create_task(queue.get())
                    stop_task = asyncio.create_task(shutdown_event.wait())
                    try:
                        done, pending = await asyncio.wait(
                            {get_task, stop_task},
                            timeout=keepalive_sec,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for p in pending:
                            p.cancel()
                        if stop_task in done or shutdown_event.is_set():
                            break
                        if get_task in done:
                            item = get_task.result()
                            data = item["data"]
                            if run_id is None and item["event"] == "run_updated" and isinstance(data.get("run"), dict):
                                data = {**data, "run": {
                                    key: value for key, value in data["run"].items()
                                    if key in {"id", "project_id", "mode", "title", "status", "session_id",
                                               "session_seq", "created_at", "updated_at", "workflow_version",
                                               "trigger_model", "trigger_reasoning_effort"}
                                }}
                            data_json = json.dumps(data, ensure_ascii=False)
                            yield f"event: {item['event']}\ndata: {data_json}\n\n"
                        else:
                            yield ": keepalive\n\n"
                    except asyncio.CancelledError:
                        get_task.cancel()
                        stop_task.cancel()
                        raise
            finally:
                event_bus.unsubscribe(sub_id)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream; charset=utf-8",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ------------------------------------------------------------------
    # Safe Actions & Workspace Diff
    # ------------------------------------------------------------------

    async def api_human_message(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        dispatcher: RpcDispatcher = request.app.state.dispatcher
        board: BoardService = request.app.state.board
        try:
            body = await _parse_json_body(request)
            raw_body = body.get("body_md")
            if raw_body is None:
                raw_body = body.get("message") if body.get("message") is not None else body.get("text")
            if not isinstance(raw_body, str) or not raw_body.strip():
                raise ValueError("Human message 'body_md' must be a non-empty string")

            channel = str(body.get("channel") or "human").strip() or "human"
            summary = str(body.get("summary") or "").strip()
            mentions = body.get("mentions")
            if mentions is not None and not isinstance(mentions, list):
                raise ValueError("'mentions' must be a list of strings")

            pointer = await asyncio.to_thread(
                dispatcher.dispatch,
                "board_post",
                {
                    "run_id": run_id,
                    "sender": "human",
                    "sender_role": "human",
                    "channel": channel,
                    "msg_type": "human",
                    "summary": summary,
                    "body_md": raw_body,
                    "mentions": mentions,
                },
            )
            full_msg = await asyncio.to_thread(board.get_message, int(pointer["seq"]))
            return JSONResponse(
                {
                    "ok": True,
                    "seq": pointer["seq"],
                    "pointer": pointer,
                    "message": full_msg,
                }
            )
        except Exception as exc:
            return _map_exception_to_response(exc)

    async def api_workspace_diff(request: Request) -> JSONResponse:
        workspace_id = request.path_params["workspace_id"]
        database: Database = request.app.state.db
        workspace_mgr: WorkspaceManager = request.app.state.workspace_mgr
        try:
            ws = await asyncio.to_thread(database.get_workspace, workspace_id)
            if ws is None:
                raise NotFoundError(f"Workspace not found: {workspace_id}")
            ws_path = Path(ws["path"]) if ws.get("path") else None
            dir_exists = bool(ws_path is not None and ws_path.exists())
            manifest = ws.get("snapshot_manifest")
            has_archive = isinstance(manifest, dict) and isinstance(manifest.get("diff_archive"), dict) and bool(
                manifest.get("diff_archive")
            )
            if ws["status"] == "cleaned" or (not dir_exists and (ws["status"] == "merged" or has_archive)):
                return JSONResponse(_build_archived_workspace_diff(ws))
            diff_data = await asyncio.to_thread(workspace_mgr.workspace_diff, workspace_id)
            file_statuses = diff_data.get("file_statuses", [])
            files = diff_data.get("files") or []
            enriched = {
                "status": ws["status"],
                "merged_commit": ws.get("merged_commit"),
                "merged_target_commit": ws.get("merged_target_commit"),
                **diff_data,
                "status_files": file_statuses,
                "unmerged_count": len(files),
                "archived": False,
                "archive_missing": False,
            }
            return JSONResponse(enriched)
        except Exception as exc:
            return _map_exception_to_response(exc)

    async def api_workspace_merge_preview(request: Request) -> JSONResponse:
        workspace_id = request.path_params["workspace_id"]
        dispatcher: RpcDispatcher = request.app.state.dispatcher
        try:
            body = await _parse_json_body(request, allow_empty=True)
            result = await asyncio.to_thread(
                dispatcher.dispatch,
                "workspace_merge_preview",
                {
                    "workspace_id": workspace_id,
                    "target_branch": body.get("target_branch"),
                },
            )
            return JSONResponse(result)
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _update_run_status_sync(
        state: Any,
        run_id: str,
        rpc_args: dict[str, Any],
    ) -> dict[str, Any]:
        # Unlike the run_update RPC, a manual close only acts on a run that is still active (409 otherwise).
        result = state.dispatcher.close_active_run(rpc_args)
        updated_run = state.db.get_run(run_id)
        run_payload = updated_run if updated_run is not None else {
            k: v
            for k, v in result.items()
            if k not in {"cli_executables", "residuals", "stopped_workers", "resolved_controls"}
        }
        payload: dict[str, Any] = {
            "ok": True,
            "run": run_payload,
            "residuals": result.get("residuals") or {},
            "stopped_workers": result.get("stopped_workers") or [],
        }
        if "resolved_controls" in result:
            payload["resolved_controls"] = result["resolved_controls"]
        return payload

    async def api_run_status(request: Request) -> JSONResponse:
        """Human-confirmed closeout of a still-active run to 'archived' or 'failed'."""
        run_id = request.path_params["run_id"]
        try:
            body = await _parse_json_body(request)
            raw_status = body.get("status")
            if not isinstance(raw_status, str) or raw_status.strip() not in ALLOWED_MANUAL_RUN_STATUSES:
                raise ValueError("Run status update only allows 'archived' or 'failed'")
            if body.get("confirm") is not True:
                raise ValueError("Run status update requires explicit confirmation (confirm=true)")
            raw_reason = body.get("reason")
            if raw_reason is not None and not isinstance(raw_reason, str):
                raise ValueError("'reason' must be a string")
            clean_reason = raw_reason.strip() if isinstance(raw_reason, str) else ""
            force_resolve_controls = _parse_bool_flag(body, "force_resolve_controls", False)
            confirm_workers_stopped = _parse_bool_flag(body, "confirm_workers_stopped", False)

            rpc_args: dict[str, Any] = {
                "run_id": run_id,
                "status": raw_status.strip(),
                "force_resolve_controls": force_resolve_controls,
                "confirm_workers_stopped": confirm_workers_stopped,
            }
            for field in ("expected_working_workers", "expected_pending_control_ids"):
                if field in body:
                    rpc_args[field] = body[field]
            if clean_reason:
                rpc_args["reason"] = clean_reason

            payload = await asyncio.to_thread(
                _update_run_status_sync, request.app.state, run_id, rpc_args
            )
            return JSONResponse(payload)
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _clear_ended_run_worker_sync(state: Any, worker_id: str, body: dict[str, Any]) -> dict[str, Any] | None:
        """Record-only 'stopped' for a leftover member of a finished run; None means use the control path."""
        worker = state.db.get_worker(worker_id)
        if worker is None:
            raise NotFoundError(f"Worker not found: {worker_id}")
        run = state.db.get_run(worker["run_id"])
        if run is None or run["status"] not in ENDED_RUN_STATUSES:
            return None
        if body.get("confirm") is not True:
            # A stale console view's plain 暂停 lands here: say the run ended (like the control path) rather
            # than asking for a confirm=true the button cannot send. The record-only clear needs confirm=true.
            ended = {"completed": "完成", "archived": "归档", "failed": "失败"}.get(run["status"], "结束")
            raise ValueError(
                f"Run is not active (任务已{ended}，请刷新页面；仅更新登记请使用「标记已停止」，"
                "该操作需 confirm=true)"
            )
        updated, message = state.db.mark_ended_run_worker_stopped(
            worker_id, reason=body.get("reason"), expected_updated_at=body.get("expected_updated_at"),
        )
        updated = {**updated, "post_close_spawn_unconfirmed": False}
        state.event_bus.publish("worker_updated", {"run_id": updated["run_id"], "worker": updated}, run_id=updated["run_id"])
        state.event_bus.publish("board_message", {"run_id": updated["run_id"], "message": message}, run_id=updated["run_id"])
        return {"ok": True, "worker": updated, "record_only": True, "workspace_preserved": True,
                "audit_seq": message["seq"]}

    async def api_worker_status(request: Request) -> JSONResponse:
        worker_id = request.path_params["worker_id"]
        state = request.app.state
        try:
            body = await _parse_json_body(request)
            next_status = body.get("status")
            if not isinstance(next_status, str) or next_status.strip() not in ALLOWED_MANUAL_WORKER_STATUSES:
                raise ValueError("Worker control only allows 'stopped' or 'killed'")
            if next_status.strip() == "stopped":
                # A finished run has no coordinator to deliver a control; clear the stale record instead.
                cleared = await asyncio.to_thread(_clear_ended_run_worker_sync, state, worker_id, body)
                if cleared is not None:
                    return JSONResponse(cleared)
            control = await asyncio.to_thread(
                state.db.request_worker_control, worker_id, next_status.strip()
            )
            state.event_bus.publish(
                "worker_control_updated",
                {"run_id": control["run_id"], "control_request": control},
                run_id=control["run_id"],
            )
            return JSONResponse(
                {"ok": True, "control_request": control, "workspace_preserved": True},
                status_code=202,
            )
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _record_worker_heartbeat_sync(
        state: Any,
        run_id: str,
        worker_name: str,
        current_task: str | None,
    ) -> dict[str, Any]:
        updated = state.db.update_worker_heartbeat(
            run_id=run_id,
            worker_name=worker_name,
            current_task=(current_task.strip() or None) if current_task is not None else None,
            require_working=True,
        )
        state.event_bus.publish(
            "worker_updated",
            {"run_id": run_id, "worker": updated},
            run_id=run_id,
        )
        return {"ok": True, "worker": updated}

    async def api_worker_heartbeat(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        worker_name = request.path_params["worker_name"]
        try:
            body = await _parse_json_body(request, allow_empty=True)
            raw_task = body.get("current_task")
            if raw_task is not None and not isinstance(raw_task, str):
                raise ValueError("current_task must be a string")
            res = await asyncio.to_thread(
                _record_worker_heartbeat_sync,
                request.app.state,
                run_id,
                worker_name,
                raw_task,
            )
            return JSONResponse(res)
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _cleanup_workspace_guarded_sync(state: Any, workspace_id: str) -> dict[str, Any]:
        database: Database = state.db
        workspace_mgr: WorkspaceManager = state.workspace_mgr
        event_bus: EventBus = state.event_bus

        ws = database.get_workspace(workspace_id)
        if ws is None:
            raise NotFoundError(f"Workspace not found: {workspace_id}")
        if ws["status"] != "merged":
            raise WorkspaceCleanupGuardError(
                f"Refusing cleanup for workspace {workspace_id}: status is {ws['status']!r}, must be 'merged'"
            )
        # The manager checks the live checkout under its project lock, including Git retention proofs.
        res = workspace_mgr.workspace_cleanup(workspace_id, force=False)
        updated_ws = database.get_workspace(workspace_id)
        compact_ws = _compact_workspace_payload(updated_ws) if updated_ws is not None else None
        if compact_ws is not None:
            event_bus.publish(
                "workspace_updated",
                {"run_id": compact_ws["run_id"], "workspace": compact_ws},
                run_id=compact_ws["run_id"],
            )
        return {
            "ok": True,
            "workspace": compact_ws,
            "result": res,
            "message": "Merged clean workspace directory removed.",
        }

    async def api_workspace_cleanup(request: Request) -> JSONResponse:
        workspace_id = request.path_params["workspace_id"]
        try:
            # Consume optional JSON body safely, never honoring any force flag.
            await _parse_json_body(request, allow_empty=True)
            payload = await asyncio.to_thread(
                _cleanup_workspace_guarded_sync, request.app.state, workspace_id
            )
            return JSONResponse(payload)
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _discard_workspace_sync(state: Any, workspace_id: str, reason: str) -> dict[str, Any]:
        result = state.workspace_mgr.workspace_discard(workspace_id, reason)
        ws = state.db.get_workspace(workspace_id)
        if ws is not None:
            ws = {k: v for k, v in ws.items() if k not in {"snapshot_manifest", "snapshot_manifest_json"}}
            if getattr(state, "event_bus", None) is not None:
                state.event_bus.publish("workspace_updated", {"run_id": ws["run_id"], "workspace": ws}, run_id=ws["run_id"])
        return {**result, "workspace": ws}

    async def api_workspace_discard(request: Request) -> JSONResponse:
        """Human-confirmed discard of a clean, never-merged workspace of a finished run."""
        workspace_id = request.path_params["workspace_id"]
        try:
            body = await _parse_json_body(request, allow_empty=True)
            if body.get("confirm") is not True:
                raise ValueError("Discard requires explicit human confirmation (confirm=true)")
            reason = body.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                reason = "Confirmed in the dashboard storage panel"
            payload = await asyncio.to_thread(_discard_workspace_sync, request.app.state, workspace_id, reason)
            return JSONResponse(payload)
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _validate_explorer_target(state: Any, workspace_id: str) -> Path:
        database: Database = state.db
        ws = database.get_workspace(workspace_id)
        if ws is None:
            raise NotFoundError(f"Workspace not found: {workspace_id}")
        if ws["status"] == "cleaned":
            raise WorkspaceConflictError(f"Workspace {workspace_id} has already been cleaned")

        raw_path = Path(ws["path"])
        ws_path = raw_path.resolve(strict=False)
        if not ws_path.exists() or not ws_path.is_dir():
            raise FileNotFoundError(f"Workspace directory does not exist: {ws_path}")

        run = database.get_run(ws["run_id"])
        project = database.get_project(run["project_id"]) if run else None
        roots = [project["root_path"], run["execution_root"]] if project else []
        manifest = ws["snapshot_manifest"]
        if isinstance(manifest, dict) and manifest.get("project_root"):
            # Existing workspaces may be anchored at an explicit source or Git toplevel.
            roots.append(manifest["project_root"])
        allowed_parents = [
            Path(root).resolve(strict=False) / WORKSPACES_DIRNAME for root in roots if root
        ]
        if not any(parent in ws_path.parents for parent in allowed_parents):
            raise PermissionError(
                f"Refusing to open non-workspace directory outside {WORKSPACES_DIRNAME}: {ws_path}"
            )

        return ws_path

    async def api_workspace_open_explorer(request: Request) -> JSONResponse:
        workspace_id = request.path_params["workspace_id"]
        state = request.app.state
        try:
            await _parse_json_body(request, allow_empty=True)
            target_dir = await asyncio.to_thread(_validate_explorer_target, state, workspace_id)
            accepted = await _launch_explorer(target_dir, state.directory_opener_tasks)
            return JSONResponse(
                {
                    "ok": accepted,
                    "status": "accepted" if accepted else "pending",
                    "workspace_id": workspace_id,
                    "path": str(target_dir),
                },
                status_code=200 if accepted else 202,
            )
        except PermissionError as exc:
            return _json_error(403, str(exc), error_type="PermissionError")
        except Exception as exc:
            return _map_exception_to_response(exc)

    # ------------------------------------------------------------------
    # Storage Inspection & Safe GC
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_bool_flag(body: dict[str, Any], key: str, default: bool) -> bool:
        if key not in body or body[key] is None:
            return default
        value = body[key]
        if type(value) is not bool:
            raise ValueError(f"'{key}' must be a boolean")
        return value

    async def api_storage(request: Request) -> JSONResponse:
        state = request.app.state
        try:
            report = await asyncio.to_thread(
                gc.collect_storage_report, state.db, state.settings
            )
            return JSONResponse(report)
        except Exception as exc:
            return _map_exception_to_response(exc)

    def _run_storage_gc_sync(
        state: Any,
        *,
        clean_results: bool,
        clean_workspaces: bool,
        include_all_completed: bool,
        dry_run: bool,
    ) -> dict[str, Any]:
        result = gc.run_gc(
            state.db,
            state.workspace_mgr,
            state.settings,
            clean_results=clean_results,
            clean_workspaces=clean_workspaces,
            include_all_completed=include_all_completed,
            dry_run=dry_run,
        )
        if not dry_run:
            _publish_gc_events(state.db, state.event_bus, result)
        return result

    async def api_storage_gc(request: Request) -> JSONResponse:
        try:
            body = await _parse_json_body(request, allow_empty=True)
            clean_results = _parse_bool_flag(body, "clean_results", True)
            clean_workspaces = _parse_bool_flag(body, "clean_workspaces", True)
            include_all_completed = _parse_bool_flag(body, "include_all_completed", True)
            dry_run = _parse_bool_flag(body, "dry_run", False)
            result = await asyncio.to_thread(
                _run_storage_gc_sync,
                request.app.state,
                clean_results=clean_results,
                clean_workspaces=clean_workspaces,
                include_all_completed=include_all_completed,
                dry_run=dry_run,
            )
            return JSONResponse(result)
        except Exception as exc:
            return _map_exception_to_response(exc)

    # ------------------------------------------------------------------
    # Explicit Forbidden Dangerous Endpoints Guard
    # ------------------------------------------------------------------

    async def api_forbidden_operation(request: Request) -> JSONResponse:
        return _json_error(
            403,
            f"Operation {request.method} {request.url.path} is explicitly forbidden: git push, reset --hard, and unmerged force-delete are disabled.",
            error_type="ForbiddenOperationError",
        )

    routes = [
        Route("/", web_index, methods=["GET"]),
        Route("/boost", web_index, methods=["GET"]),
        Route("/teamwork", web_index, methods=["GET"]),
        Route("/swarm", web_index, methods=["GET"]),
        Route("/styles.css", web_styles, methods=["GET"]),
        Route("/app.js", web_app_js, methods=["GET"]),
        Route("/mascot-sprites.js", web_mascot_sprites_js, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/tools", api_tools, methods=["GET"]),
        Route("/api/rpc", api_rpc, methods=["POST"]),
        Route("/api/storage", api_storage, methods=["GET"]),
        Route("/api/storage/gc", api_storage_gc, methods=["POST"]),
        Route("/api/projects", api_projects, methods=["GET"]),
        Route("/api/codex/catalog", api_codex_catalog, methods=["GET"]),
        Route("/api/sessions", api_sessions, methods=["GET"]),
        Route("/api/runs", api_runs, methods=["GET"]),
        Route("/api/runs/{run_id}", api_run, methods=["GET"]),
        Route("/api/runs/{run_id}/snapshot", api_run_snapshot, methods=["GET"]),
        Route("/api/runs/{run_id}/messages", api_run_messages, methods=["GET"]),
        Route("/api/runs/{run_id}/export", api_run_export, methods=["GET"]),
        Route("/api/runs/{run_id}/status", api_run_status, methods=["POST"]),
        Route("/api/runs/{run_id}/human-message", api_human_message, methods=["POST"]),
        Route("/api/runs/{run_id}/workers/{worker_name}/heartbeat", api_worker_heartbeat, methods=["POST"]),
        Route("/api/events", api_events, methods=["GET"]),
        Route("/api/workspaces/{workspace_id}/diff", api_workspace_diff, methods=["GET"]),
        Route("/api/workspaces/{workspace_id}/merge-preview", api_workspace_merge_preview, methods=["POST"]),
        Route("/api/workspaces/{workspace_id}/cleanup", api_workspace_cleanup, methods=["POST"]),
        Route("/api/workspaces/{workspace_id}/discard", api_workspace_discard, methods=["POST"]),
        Route("/api/workspaces/{workspace_id}/open-explorer", api_workspace_open_explorer, methods=["POST"]),
        Route("/api/workers/{worker_id}/status", api_worker_status, methods=["POST"]),
        # Explicitly disallowed dangerous operations
        Route("/api/git/push", api_forbidden_operation, methods=["POST", "PUT", "DELETE"]),
        Route("/api/git/reset", api_forbidden_operation, methods=["POST", "PUT", "DELETE"]),
        Route("/api/workspaces/{workspace_id}/push", api_forbidden_operation, methods=["POST"]),
        Route("/api/workspaces/{workspace_id}/reset", api_forbidden_operation, methods=["POST"]),
        Route("/api/workspaces/{workspace_id}/force-delete", api_forbidden_operation, methods=["POST", "DELETE"]),
        Route("/api/workspaces/{workspace_id}", api_forbidden_operation, methods=["DELETE"]),
    ]

    return Starlette(debug=False, routes=routes, lifespan=lifespan)


def _run_gc_cli(
    cfg: Settings,
    *,
    dry_run: bool,
    include_all_completed: bool,
    vacuum: bool = False,
) -> dict[str, Any]:
    """Execute one-shot safe garbage collection on cfg.data_dir (offline or online WAL)."""
    if dry_run and not cfg.db_path.exists():
        return gc._empty_dry_run_without_db(cfg)
    require_runtime_schema(cfg.db_path)
    has_existing_schema = False
    if cfg.db_path.exists():
        with codex_bridge.readonly_snapshot(cfg.db_path) as conn:
            has_existing_schema = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
                ).fetchone()
            )
    with Database(cfg.db_path, settings=cfg, init_schema=not has_existing_schema) as db:
        ws_mgr = WorkspaceManager(db, cfg)
        report = gc.run_gc(
            db,
            ws_mgr,
            cfg,
            include_all_completed=include_all_completed,
            dry_run=dry_run,
        )
    if vacuum and not dry_run:
        report["vacuum"] = _offline_vacuum(cfg)
    return report


def _offline_vacuum(cfg: Settings) -> dict[str, Any]:
    """`--gc --vacuum`: VACUUM only while no daemon owns this data dir (never under a live service)."""
    if cfg.pid_path.exists():
        try:
            owner = json.loads(cfg.pid_path.read_text(encoding="utf-8"))
            if schema_upgrade._pid_alive(int(owner.get("pid", -1))):
                return {"vacuumed": False, "reason": "daemon is running; stop it before --gc --vacuum"}
        except (OSError, ValueError, TypeError):
            pass
    return schema_upgrade.vacuum_if_worthwhile(cfg.db_path, force=True)


def run_daemon(settings: Settings | None = None) -> None:
    """Start the singleton Uvicorn daemon server blocking until shutdown."""
    cfg = settings or get_settings()
    _configure_daemon_logging(cfg)
    app = create_app(cfg, start_watchdog=True, manage_pid_file=True)
    logger.info("Starting tri-orchestrator daemon at %s (data_dir=%s)", cfg.base_url, cfg.data_dir)
    config = uvicorn.Config(
        app,
        host=cfg.host,
        port=cfg.port,
        log_config=None,
        access_log=False,
        log_level="warning",
    )
    # Bind before lifespan can replace the live owner's PID file.
    family = socket.AF_INET6 if ":" in cfg.host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((cfg.host, cfg.port))
        server = uvicorn.Server(config)
        server.run(sockets=[listener])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="tri-orchestrator singleton HTTP/SSE daemon")
    parser.add_argument("--host", default=None, help="Bind host (default TRI_ORCH_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default TRI_ORCH_PORT or 18790)")
    parser.add_argument("--data-dir", default=None, help="Runtime data directory override")
    parser.add_argument(
        "--gc",
        action="store_true",
        help="Run safe garbage collection once against cfg.data_dir, print JSON report, and exit",
    )
    parser.add_argument(
        "--gc-dry-run",
        action="store_true",
        help="Preview GC deletions without deleting files or updating state.db (requires --gc)",
    )
    parser.add_argument(
        "--vacuum",
        action="store_true",
        help="With --gc and the daemon stopped: VACUUM state.db afterwards (requires --gc)",
    )
    parser.add_argument(
        "--gc-all-completed",
        action="store_true",
        help="Include clean merged workspaces from completed/archived runs regardless of retention age (requires --gc)",
    )
    args = parser.parse_args(argv)
    if not args.gc and (args.gc_dry_run or args.gc_all_completed or args.vacuum):
        parser.error("--gc-dry-run, --gc-all-completed and --vacuum require --gc")

    cfg = get_settings(data_dir=args.data_dir)
    if args.host is not None or args.port is not None:
        cfg = dataclasses.replace(
            cfg,
            host=args.host if args.host is not None else cfg.host,
            port=args.port if args.port is not None else cfg.port,
        )
    if args.gc:
        report = _run_gc_cli(
            cfg,
            dry_run=bool(args.gc_dry_run),
            include_all_completed=bool(args.gc_all_completed),
            vacuum=bool(args.vacuum),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    run_daemon(cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
