"""Message board (#seq, channels, @mentions, read cursors) and worker state machine."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from orchestrator.config import Settings
from orchestrator.manifest_store import file_count
from orchestrator.db import (
    VALID_MSG_TYPES,
    VALID_WORKER_ROLES,
    VALID_WORKER_STATUSES,
    Database,
    NotFoundError,
    _run_from_row,
)

ALL_CHANNELS_CURSOR = "__all__"
_MENTION_RE = re.compile(r"(?:^|(?<![A-Za-z0-9_]))@([A-Za-z0-9_][A-Za-z0-9_.-]*)")


def extract_mentions(
    *texts: str,
    explicit_mentions: list[str] | None = None,
) -> list[str]:
    """Extract deduplicated @mentions from text blocks merged with explicit mentions."""
    seen: set[str] = set()
    ordered: list[str] = []

    def _add(raw: str) -> None:
        cleaned = raw.lstrip("@").strip().rstrip(".")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)

    if explicit_mentions:
        for item in explicit_mentions:
            if isinstance(item, str):
                _add(item)

    for text in texts:
        if not text:
            continue
        for match in _MENTION_RE.finditer(text):
            _add(match.group(1))

    return ordered


def _derive_summary(summary: str, body_md: str, max_len: int = 160) -> str:
    cleaned = summary.strip()
    if cleaned:
        return cleaned
    for line in body_md.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            if len(stripped) <= max_len:
                return stripped
            return stripped[: max_len - 3].rstrip() + "..."
    return ""


def _strip_raw_json_fields(obj: dict[str, Any] | None) -> dict[str, Any] | None:
    if obj is None:
        return None
    return {k: v for k, v in obj.items() if not k.endswith("_json")}


def _compact_action_item(item: dict[str, Any]) -> dict[str, Any]:
    src = item.get("source") if isinstance(item.get("source"), dict) else {}
    compact: dict[str, Any] = {
        "run_id": item["run_id"],
        "source_type": item["source_type"],
        "source_id": item["source_id"],
        "source_digest": item["source_digest"],
        "recipient": item["recipient"],
        "agent_id": item.get("agent_id"),
        "action_type": item["action_type"],
    }
    if item.get("pending_agent_path"):
        compact["pending_agent_path"] = item["pending_agent_path"]
    for field in ("summary", "step_id", "kind", "status", "requested_status"):
        if field in src and src[field] is not None:
            compact[field] = src[field]
    return compact


def _compact_native_projection(native: dict[str, Any]) -> dict[str, Any]:
    compact_next = [_compact_action_item(item) for item in native.get("next_actions", [])]
    compact_groups = [
        {
            **{k: v for k, v in grp.items() if k != "members"},
            "members": [_compact_action_item(m) for m in grp.get("members", [])],
        }
        for grp in native.get("next_action_groups", [])
    ]
    compact_clarify = [
        {k: v for k, v in item.items() if k != "body_md" and not k.endswith("_json")}
        for item in native.get("needs_clarification", [])
    ]
    compact_recovery_groups = []
    for grp in native.get("native_action_groups", []):
        cleaned_members = []
        for m in grp.get("members", []):
            m_copy = {k: v for k, v in m.items() if k != "snapshot" and not k.endswith("_json")}
            snap = m.get("snapshot")
            if isinstance(snap, dict):
                snap_copy = dict(snap)
                if isinstance(snap_copy.get("source"), dict):
                    snap_copy["source"] = {
                        sk: sv
                        for sk, sv in snap_copy["source"].items()
                        if sk != "body_md" and not sk.endswith("_json")
                    }
                m_copy["snapshot"] = snap_copy
            cleaned_members.append(m_copy)
        compact_recovery_groups.append(
            {**{k: v for k, v in grp.items() if k != "members"}, "members": cleaned_members}
        )
    return {
        **native,
        "next_actions": compact_next,
        "next_action_groups": compact_groups,
        "needs_clarification": compact_clarify,
        "native_action_groups": compact_recovery_groups,
    }


# Keys inside step checkpoints that contain giant per-file hash maps.
_MANIFEST_KEYS = frozenset({
    'base_manifest', 'desired_manifest', 'observed_before_manifest',
    'before_manifest', 'after_manifest', 'target_manifest', 'source_manifest',
})


def _strip_manifest_dict(mapping: dict[str, Any]) -> dict[str, Any]:
    out = dict(mapping)
    for k in _MANIFEST_KEYS:
        manifest = out.get(k)
        if isinstance(manifest, dict):
            out[k + '_file_count'] = file_count(manifest)
            del out[k]
    return out


def _strip_step_manifests(step: dict[str, Any]) -> dict[str, Any]:
    """Strip giant per-file SHA-256 maps from a step while preserving summary fields."""
    cp = step.get('checkpoint')
    if not isinstance(cp, dict):
        return step
    result = dict(step)
    cleaned_cp = dict(cp)

    # Strip admission manifests
    admission = cleaned_cp.get('admission')
    if isinstance(admission, dict):
        cleaned_cp['admission'] = _strip_manifest_dict(admission)

    # Strip merge manifests while preserving merge.proof summary
    merge = cleaned_cp.get('merge')
    if isinstance(merge, dict):
        merge_clean = _strip_manifest_dict(merge)
        if isinstance(merge_clean.get('proof'), dict):
            merge_clean['proof'] = _strip_manifest_dict(merge_clean['proof'])
        cleaned_cp['merge'] = merge_clean

    # Strip merge_history bloat while preserving count
    history = cleaned_cp.get('merge_history')
    if isinstance(history, list):
        cleaned_cp['merge_history_count'] = len(history)
        del cleaned_cp['merge_history']

    # Strip handoff.pack while preserving handoff.digest and summary metadata
    handoff = cleaned_cp.get('handoff')
    if isinstance(handoff, dict):
        handoff_clean = dict(handoff)
        if 'pack' in handoff_clean:
            pack = handoff_clean.pop('pack')
            handoff_clean['pack_digest'] = handoff_clean.get('digest', '')
            if isinstance(pack, dict):
                for summary_key in ('sender_agent_id', 'recipient_agent_id', 'facts_digest', 'next_responsibility'):
                    if summary_key in pack and summary_key not in handoff_clean:
                        handoff_clean[summary_key] = pack[summary_key]
        cleaned_cp['handoff'] = handoff_clean

    handoff_hist = cleaned_cp.get('handoff_history')
    if isinstance(handoff_hist, list):
        cleaned_cp['handoff_history_count'] = len(handoff_hist)
        del cleaned_cp['handoff_history']

    # Strip descriptor manifest from steps checkpoint
    descriptor = cleaned_cp.get('descriptor')
    if isinstance(descriptor, dict):
        descriptor_clean = dict(descriptor)
        manifest = descriptor_clean.get('manifest')
        if isinstance(manifest, dict):
            descriptor_clean['manifest_file_count'] = file_count(manifest)
            del descriptor_clean['manifest']
        cleaned_cp['descriptor'] = descriptor_clean

    result['checkpoint'] = cleaned_cp
    return result


def _strip_artifact_manifests(artifact: dict[str, Any]) -> dict[str, Any]:
    """Strip full per-file SHA-256 maps from RPC artifact projections while keeping digests and commands."""
    result = dict(artifact)
    descriptor = result.get('descriptor')
    if isinstance(descriptor, dict):
        desc_clean = dict(descriptor)
        manifest = desc_clean.get('manifest')
        if isinstance(manifest, dict):
            desc_clean['manifest_file_count'] = file_count(manifest)
            del desc_clean['manifest']
        vm = desc_clean.get('verification_manifest')
        if isinstance(vm, dict):
            vm_clean = dict(vm)
            vm_art = vm_clean.get('artifact')
            if isinstance(vm_art, dict) and isinstance(vm_art.get('manifest'), dict):
                vm_art_clean = dict(vm_art)
                vm_art_clean['manifest_file_count'] = file_count(vm_art_clean['manifest'])
                del vm_art_clean['manifest']
                vm_clean['artifact'] = vm_art_clean
            desc_clean['verification_manifest'] = vm_clean
        result['descriptor'] = desc_clean
    return result


def _compact_finding_item(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    return {
        k: v
        for k, v in item.items()
        if k not in {'evidence', 'counterexample', 'dismissal_reason'}
    }


def _compact_step_for_status(step: dict[str, Any]) -> dict[str, Any]:
    """Strip manifests AND verbose challenge/finding/diff_archive prose for compact board_status."""
    stripped = _strip_step_manifests(step)
    cp = stripped.get('checkpoint')
    if not isinstance(cp, dict):
        return stripped
    out = dict(stripped)
    cleaned_cp = dict(cp)
    findings = cleaned_cp.get('findings')
    if isinstance(findings, list):
        cleaned_cp['findings'] = [_compact_finding_item(f) for f in findings]
    challenge = cleaned_cp.get('challenge')
    if isinstance(challenge, dict):
        cleaned_cp['challenge'] = {
            k: v for k, v in challenge.items() if k != 'evidence'
        }
    if 'challenge_history' in cleaned_cp and isinstance(cleaned_cp['challenge_history'], list):
        cleaned_cp['challenge_history_count'] = len(cleaned_cp.pop('challenge_history'))
    if 'repro_baseline_history' in cleaned_cp and isinstance(cleaned_cp['repro_baseline_history'], list):
        cleaned_cp['repro_baseline_history_count'] = len(cleaned_cp.pop('repro_baseline_history'))
    repro = cleaned_cp.get('repro_baseline')
    if isinstance(repro, dict) and 'commands' in repro:
        repro_clean = dict(repro)
        cmds = repro_clean.pop('commands', None)
        if isinstance(cmds, list):
            repro_clean['command_count'] = len(cmds)
        cleaned_cp['repro_baseline'] = repro_clean
    cleaned_cp.pop('diff_archive', None)
    out['checkpoint'] = cleaned_cp
    return out


def _strip_workflow_manifests(wf_summary: dict[str, Any]) -> dict[str, Any]:
    """Strip manifests and long prose from workflow summary steps for compact coordinator status."""
    result = dict(wf_summary)
    if 'steps' in result:
        result['steps'] = [_compact_step_for_status(s) for s in result['steps']]
    # Stage timings are a dashboard aid; keep compact coordinator polls small.
    result.pop('stage_timings', None)
    return result


def _native_plan(
    run: dict, packet: dict | None, workflow: dict, progress: dict, controls: list[dict],
) -> dict[str, Any]:
    """Project this poll into Codex update_plan arguments, never into workflow evidence."""
    from orchestrator.workflow import final_integration_required, is_integration_step, is_superseded_step

    steps = workflow["steps"]
    members = [s for s in steps if not is_integration_step(s) and not is_superseded_step(s)]
    final = next((s for s in steps if is_integration_step(s)), None)
    readiness = progress["plan_readiness"]
    stale = {s["step_id"] for s in readiness["stale_steps"]}
    states = ["planned" if s["id"] in stale else s["state"] for s in members]
    total, done = len(states), states.count("done")
    registered = (packet is not None and packet["status"] in {"active", "frozen"}
                  and bool(packet["acceptance_criteria"]) and bool(packet["file_ownership"]))
    ready = registered and readiness["ready"] and total > 0
    has_workspace = any(s["workspace_id"] for s in members)
    rows = [("登记任务范围和验收项", registered)]
    if run["mode"] == "teamwork":
        rows.extend((f"里程碑：{s['step_key']}", state == "done") for s, state in zip(members, states, strict=True))
        if not ready:
            rows.append(("补齐里程碑与验收项", False))
    else:
        candidate_passed = {"ready_to_merge", "integrating", "integrated_review", "handoff", "done"}
        submitted = sum(state in candidate_passed or state == "candidate_review" for state in states)
        implementation = "实现并提交工作"
        if run["mode"] == "swarm":
            implementation = f"并行实现（已提交 {submitted}/{total}）" if total else "并行实现"
        rows.append((implementation, ready and submitted == total))
        rows.append(("独立验收候选结果", ready and all(state in candidate_passed for state in states)))
        if has_workspace:
            rows.append(("依次合入并确认交付", ready and done == total))

    # classify_run can say completed before the final review even exists.
    closed = run["status"] == "completed"
    close = "整轮集成验收并关单" if final_integration_required(run, steps) else "复核结果并关单"
    rows.append((close, closed))
    plan = []
    select_current = run["status"] == "active"
    for label, finished in rows:
        status = "completed" if finished else "pending"
        if select_current and not finished:
            status = "in_progress"
            select_current = False
        plan.append({"step": label, "status": status})

    notes = [f"已完成 {done}/{total} 项工作"] if members else ["尚未登记工作项"]
    if run["status"] != "active":
        notes.append({"completed": "已关单", "archived": "已归档", "failed": "运行失败"}[run["status"]])
    else:
        if any(c["status"] == "pending" for c in controls):
            notes.append("有待处理的控制请求")
        if stale or readiness["ownership_conflicts"] or readiness["contract_mismatches"]:
            notes.append("需核对任务版本和文件归属")
        if members and readiness["uncovered_criteria"]:
            notes.append("仍有验收项未分配")
        if progress["blockers"]:
            notes.append("阻塞：" + "、".join(sorted({b["kind"] for b in progress["blockers"]})))
        if "rework" in states:
            notes.append("等待原作者返工")
        if "handoff" in states:
            notes.append("等待交接确认")
        if final:
            latest = next((v for v in reversed(workflow["verifications"]) if v["step_id"] == final["id"]), None)
            if latest and latest["verdict"] == "FAIL":
                notes.append("上次整轮验收未通过")
            elif latest:
                notes.append("已记录整轮验收回执，关单时复核")
            else:
                notes.append("整轮验收待回执")
    return {"plan": plan, "explanation": "；".join(notes)}


def _enrich_worker_core(w: dict[str, Any], run: dict[str, Any], ts: float) -> dict[str, Any]:
    """Worker plus heartbeat age and stall flag (shared by board_status and the hook projection)."""
    hb_age = round(max(0.0, ts - float(w["last_heartbeat_at"])), 3)
    is_stalled = run["status"] == "active" and (
        w["status"] == "working"
        and (ts - float(w["last_heartbeat_at"])) > float(w["stall_threshold_sec"])
    )
    return {**w, "heartbeat_age_sec": hb_age, "is_stalled": is_stalled}


# Small checkpoint keys the Stop/UserPromptSubmit/SessionStart hook (classify_run, stuck-step and
# stale-fingerprint logic) reads; the giant per-file manifests are never decoded on that path.
HOOK_CHECKPOINT_KEYS = (
    "execution_kind",
    "state_entered_at",
    "owner_last_dispatch_at",
    "native_observations",
    "findings",
    "integrated_generation",
    "integrated_reuse",
)
_FP_CHECKPOINT_KEYS = ("findings", "integrated_generation", "integrated_reuse")
_HOOK_STEP_COLS = (
    "id, run_id, step_key, kind, owner, verifier, owner_agent_id, verifier_agent_id, "
    "workspace_id, packet_version, dependencies_json, criteria_json, state, attempt, "
    "revision, contract_revision, created_at"
)
# A canonical JSON object goes through SQLite's json_each; anything else (corrupt text, JSON5,
# non-object JSON) yields the sentinel key so Python decodes the raw text exactly like the old path.
_CP_INVALID_SENTINEL = "__tri_orch_checkpoint_not_an_object__"
_CP_SUBSET_SQL = (
    "SELECT j.key, j.value, j.type FROM json_each(("
    "SELECT CASE WHEN json_valid(checkpoint_json) AND json_type(checkpoint_json) = 'object' "
    "THEN checkpoint_json ELSE json_object(?, 1) END FROM workflow_steps WHERE id = ?)) j "
    "WHERE j.key IN (?, " + ", ".join("?" for _ in HOOK_CHECKPOINT_KEYS) + ")"
)


def _json_each_value(value: Any, kind: str) -> Any:
    if kind in ("object", "array"):
        return json.loads(value)
    if kind == "null":
        return None
    if kind == "true":
        return True
    if kind == "false":
        return False
    return value


def _checkpoint_subset(conn: Any, step_id: str) -> tuple[dict[str, Any] | None, bool, str | None, Any]:
    """Return (subset, decodable, raw_text_if_not_an_object, decoded_non_object).

    subset is None when the checkpoint is not a canonical JSON object; then ``raw`` carries the stored
    text (for classify_run to raise exactly as before) and ``decoded`` its Python value when decodable.
    """
    rows = conn.execute(
        _CP_SUBSET_SQL, (_CP_INVALID_SENTINEL, step_id, _CP_INVALID_SENTINEL, *HOOK_CHECKPOINT_KEYS)
    ).fetchall()
    if not any(row[0] == _CP_INVALID_SENTINEL for row in rows):
        subset: dict[str, Any] = {}
        for key, value, kind in rows:
            subset[key] = _json_each_value(value, kind)
        return subset, True, None, None
    raw = conn.execute("SELECT checkpoint_json FROM workflow_steps WHERE id = ?", (step_id,)).fetchone()[0]
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError):
        return None, False, raw, None
    if isinstance(decoded, dict):
        # JSON5-ish text SQLite rejects but Python accepts (e.g. NaN): same keys as the old decode.
        return {k: decoded[k] for k in HOOK_CHECKPOINT_KEYS if k in decoded}, True, None, None
    return None, True, raw, decoded


def _fp_step_tuple(row: Any, subset: dict[str, Any] | None, raw: str | None) -> list[Any]:
    from orchestrator.native_actions import digest as native_digest

    marker = (
        native_digest({k: subset[k] for k in _FP_CHECKPOINT_KEYS if k in subset})
        if subset is not None
        else native_digest(["raw", raw])
    )
    return [
        row["id"], row["state"], row["revision"], row["attempt"], row["packet_version"],
        row["contract_revision"], row["verifier_agent_id"], marker,
    ]


def _fp_counters(conn: Any, run_id: str) -> tuple[int, int, int]:
    vr_max = conn.execute(
        "SELECT COALESCE(MAX(v.rowid), 0) FROM verification_records v "
        "JOIN workflow_steps s ON s.id = v.step_id WHERE s.run_id = ?",
        (run_id,),
    ).fetchone()[0]
    art = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(a.rowid), 0) FROM workflow_artifacts a "
        "JOIN workflow_steps s ON s.id = a.step_id WHERE s.run_id = ?",
        (run_id,),
    ).fetchone()
    return int(vr_max), int(art[0]), int(art[1])


def _stale_fingerprint(run_status: str, packet_version: int | None, step_tuples: list[list[Any]],
                       counters: tuple[int, int, int]) -> str:
    from orchestrator.native_actions import digest as native_digest

    vr_max, art_count, art_max = counters
    return native_digest([run_status, packet_version, step_tuples, vr_max, art_count, art_max])[:32]


class BoardService:
    """High-level message board and worker lifecycle service backed by SQLite WAL."""

    def __init__(self, db: Database, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings or db.settings

    # ------------------------------------------------------------------
    # Message Board
    # ------------------------------------------------------------------

    def board_post(
        self,
        run_id: str,
        sender: str,
        summary: str = "",
        body_md: str = "",
        channel: str = "main",
        sender_role: str = "",
        mentions: list[str] | None = None,
        msg_type: str = "info",
    ) -> dict[str, Any]:
        """Persist a board message and return a compact pointer without full body_md.

        ``msg_type='human'`` is reserved for real human operator messages
        (``sender='human'``); coordinator notes must use ``msg_type='info'``
        (or another non-human type) so they never enter ``needs_clarification``.
        """
        if msg_type not in VALID_MSG_TYPES:
            raise ValueError(
                f"Invalid msg_type {msg_type!r}; expected one of {sorted(VALID_MSG_TYPES)}"
            )
        sender_clean = sender.strip()
        if not sender_clean:
            raise ValueError("sender must be a non-empty string")
        sender_role_clean = sender_role.strip()
        if msg_type == "human" and (
            sender_clean.lower() == "coordinator"
            or sender_role_clean.lower() == "coordinator"
        ):
            raise ValueError(
                "sender='coordinator' cannot post msg_type='human' "
                "(reserved for real human messages); use msg_type='info' instead."
            )

        resolved_channel = channel.strip() or "main"
        resolved_summary = _derive_summary(summary, body_md)
        resolved_mentions = extract_mentions(
            resolved_summary, body_md, explicit_mentions=mentions
        )

        msg = self.db.insert_board_message(
            run_id,
            sender=sender_clean,
            sender_role=sender_role_clean,
            channel=resolved_channel,
            mentions=resolved_mentions,
            msg_type=msg_type,
            summary=resolved_summary,
            body_md=body_md,
        )
        return {
            "seq": msg["seq"],
            "run_id": msg["run_id"],
            "channel": msg["channel"],
            "mentions": msg["mentions"],
            "summary": msg["summary"],
        }

    def get_message(self, seq: int) -> dict[str, Any] | None:
        """Fetch a complete board message record by seq."""
        return self.db.get_board_message(seq)

    def board_read(
        self,
        run_id: str,
        *,
        since_seq: int | None = None,
        channel: str | None = None,
        mention: str | None = None,
        reader_name: str | None = None,
        advance_cursor: bool = False,
        limit: int | None = 100,
    ) -> dict[str, Any]:
        """Incrementally read board messages and optionally advance the reader's cursor."""
        if self.db.get_run(run_id) is None:
            raise NotFoundError(f"Run not found: {run_id}")

        norm_channel = channel.strip() if channel else None
        is_all_channels = norm_channel in (None, "", "all")
        query_channel = None if is_all_channels else norm_channel
        cursor_channel = ALL_CHANNELS_CURSOR if is_all_channels else str(norm_channel)
        reader = reader_name.strip() if reader_name else None

        if since_seq is not None:
            effective_since = max(0, int(since_seq))
        elif reader:
            channel_cur = self.db.get_read_cursor(run_id, reader, cursor_channel)
            all_cur = (
                channel_cur
                if is_all_channels
                else self.db.get_read_cursor(run_id, reader, ALL_CHANNELS_CURSOR)
            )
            effective_since = max(channel_cur, all_cur)
        else:
            effective_since = 0

        messages = self.db.query_board_messages(
            run_id,
            since_seq=effective_since,
            channel=query_channel,
            mention=mention,
            limit=limit,
        )

        cursor_seq = effective_since
        if reader:
            if advance_cursor and messages:
                cursor_seq = self.db.set_read_cursor(
                    run_id, reader, cursor_channel, messages[-1]["seq"]
                )
            else:
                cursor_seq = self.db.get_read_cursor(run_id, reader, cursor_channel)

        return {
            "run_id": run_id,
            "channel": "all" if is_all_channels else str(norm_channel),
            "since_seq": effective_since,
            "cursor_seq": cursor_seq,
            "last_seq": messages[-1]["seq"] if messages else effective_since,
            "count": len(messages),
            "messages": messages,
        }

    def board_channel_list(self, run_id: str) -> dict[str, Any]:
        """List channels and message counts for run_id (always including 'main')."""
        if self.db.get_run(run_id) is None:
            raise NotFoundError(f"Run not found: {run_id}")

        channels = self.db.list_channels(run_id)
        if not any(ch["channel"] == "main" for ch in channels):
            channels.insert(
                0,
                {
                    "channel": "main",
                    "message_count": 0,
                    "latest_seq": 0,
                    "last_message_at": None,
                },
            )
        return {"run_id": run_id, "channels": channels}

    def board_status(
        self,
        run_id: str,
        *,
        reader_name: str | None = None,
        now: float | None = None,
        compact: bool = False,
        include_workspaces: bool | None = None,
        controls_only: bool = False,
    ) -> dict[str, Any]:
        """Return run summary: workers, stall flags, channels, and unread counts."""
        run = self.db.get_run(run_id)
        if run is None:
            raise NotFoundError(f"Run not found: {run_id}")

        # Fast path for control pollers: return only run, workers, and control_requests (zero os.walk).
        if controls_only:
            workers = self.db.list_workers(run_id=run_id)
            controls = self.db.list_worker_controls(run_id)
            return {
                "run_id": run_id,
                "run": run,
                "workers": workers,
                "control_requests": controls,
            }

        ts = float(now) if now is not None else time.time()
        workers = self.db.list_workers(run_id=run_id)
        # File manifests belong to merge/diff operations, not status transport.
        workspaces = [
            {key: value for key, value in ws.items()
             if key not in {"snapshot_manifest", "snapshot_manifest_json", "diff_archive"}}
            for ws in self.db.list_workspaces(run_id=run_id, include_files=False)
        ]
        latest_task_packet = self.db.get_task_packet(run_id)

        # A reader may advance while we count; the totals and mentions must use the same cursors.
        with self.db.read_snapshot() as conn:
            channels_info = self.board_channel_list(run_id)["channels"]
            cursors = self.db.list_read_cursors(run_id)
            latest_seq = max(ch["latest_seq"] for ch in channels_info)
            mentions = dict(conn.execute("""
                SELECT j.value, COUNT(DISTINCT m.seq)
                FROM board_messages m CROSS JOIN json_each(m.mentions_json) j
                LEFT JOIN read_cursors a ON a.run_id=m.run_id AND a.reader_name=j.value AND a.channel=?
                LEFT JOIN read_cursors c ON c.run_id=m.run_id AND c.reader_name=j.value AND c.channel=m.channel
                WHERE m.run_id=? AND m.seq<=? AND m.mentions_json!='[]'
                  AND m.seq>COALESCE(a.last_seq,0) AND m.seq>COALESCE(c.last_seq,0)
                GROUP BY j.value
            """, (ALL_CHANNELS_CURSOR, run_id, latest_seq)))

        # Most channels are either untouched or fully read. Only partial cursors need an index count.
        partial: dict[tuple[str, int], int] = {}

        def _compute_reader_unread(target_reader: str) -> dict[str, Any]:
            all_cur = cursors.get((target_reader, ALL_CHANNELS_CURSOR), 0)
            by_channel: dict[str, int] = {}
            for ch in channels_info:
                name = ch["channel"]
                cursor = max(all_cur, cursors.get((target_reader, name), 0))
                if cursor == 0:
                    by_channel[name] = ch["message_count"]
                elif cursor >= ch["latest_seq"]:
                    by_channel[name] = 0
                else:
                    key = name, cursor
                    if key not in partial:
                        with self.db.read_connection() as conn:
                            partial[key] = conn.execute(
                                "SELECT COUNT(*) FROM board_messages WHERE run_id=? AND channel=? AND seq>? AND seq<=?",
                                (run_id, name, cursor, ch["latest_seq"]),
                            ).fetchone()[0]
                    by_channel[name] = partial[key]
            return {
                "total": sum(by_channel.values()),
                "by_channel": by_channel,
                "mentions": mentions.get(target_reader, 0),
            }

        ws_by_id = {ws["id"]: ws for ws in workspaces}
        ws_by_worker: dict[str, dict[str, Any]] = {}
        for ws in workspaces:
            if ws["status"] != "cleaned":
                ws_by_worker[ws["worker_name"]] = ws

        unread_by_worker: dict[str, dict[str, Any]] = {}
        enriched_workers: list[dict[str, Any]] = []
        stalled_workers: list[str] = []

        for w in workers:
            core = _enrich_worker_core(w, run, ts)
            if core["is_stalled"]:
                stalled_workers.append(w["name"])

            worker_unread = _compute_reader_unread(w["name"])
            unread_by_worker[w["name"]] = worker_unread

            ws = (
                ws_by_id.get(w["workspace_id"])
                if w["workspace_id"]
                else None
            ) or ws_by_worker.get(w["name"])

            enriched_workers.append(
                {
                    **core,
                    "unread_count": worker_unread["total"],
                    "unread_mentions": worker_unread["mentions"],
                    "unread_by_channel": worker_unread["by_channel"],
                    "assigned_port": ws["assigned_port"] if ws else None,
                    "workspace_status": ws["status"] if ws else None,
                    "workspace_path": ws["path"] if ws else None,
                }
            )

        effective_reader = (reader_name.strip() if reader_name else "") or "coordinator"
        reader_unread = _compute_reader_unread(effective_reader)
        enriched_channels = [
            {
                **ch,
                "unread_count": reader_unread["by_channel"].get(ch["channel"], 0),
            }
            for ch in channels_info
        ]

        from orchestrator.workflow import WorkflowService
        with self.db.read_connection() as conn:
            inbox_rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM inbox_messages WHERE run_id=? GROUP BY status",
                (run_id,),
            ).fetchall()
            blocking = conn.execute(
                "SELECT COUNT(*) FROM inbox_messages WHERE run_id=? "
                "AND (status='accepted' OR (status='pending' AND kind!='notice'))",
                (run_id,),
            ).fetchone()[0]
        counts = dict.fromkeys(('pending', 'accepted', 'completed', 'failed', 'cancelled'), 0)
        counts.update({row['status']: row['n'] for row in inbox_rows})

        from orchestrator.native_actions import NativeActionStore
        from orchestrator.watchdog import classify_run
        native = NativeActionStore(self.db).project(run_id)
        wf_service = WorkflowService(self.db)
        workflow_summary = wf_service.summary(run_id)
        plan_readiness = wf_service.plan_readiness(run_id)
        resume_ctx = wf_service.resume_context(run_id)
        progress_status = classify_run(self.db, run_id, now=ts, precomputed_native=native, precomputed_readiness=plan_readiness)
        controls = self.db.list_worker_controls(run_id)

        if compact:
            compact_native = _compact_native_projection(native)
            compact_workers = [_strip_raw_json_fields(w) for w in enriched_workers]
            # Strip giant per-file hash manifests from workflow summary to cut token bloat.
            compact_workflow = _strip_workflow_manifests(workflow_summary)
            payload: dict[str, Any] = {
                "native_plan": _native_plan(run, latest_task_packet, compact_workflow, progress_status, controls),
                "native_actions": compact_native,
                "run": _strip_raw_json_fields(run),
                "run_id": run_id,
                "workflow": compact_workflow,
                "plan_readiness": plan_readiness,
                "resume_context": resume_ctx,
                "progress_status": progress_status,
                "inbox": {"counts": counts, "blocking_count": blocking},
                "latest_seq": latest_seq,
                "reader_name": effective_reader,
                "unread_total": reader_unread["total"],
                "unread_by_channel": reader_unread["by_channel"],
                "unread_by_worker": unread_by_worker,
                "channels": enriched_channels,
                "control_requests": controls,
                "workers": compact_workers,
                "stalled_workers": stalled_workers,
                "latest_task_packet": _strip_raw_json_fields(latest_task_packet),
            }
            # Include CLI executables in compact status.
            try:
                from orchestrator.rpc_handlers import _discover_cli_executables
                payload["cli_executables"] = _discover_cli_executables()
            except ImportError:
                pass
            if include_workspaces is True:
                payload["workspaces"] = [_strip_raw_json_fields(ws) for ws in workspaces]
            from orchestrator.native_actions import digest as _state_digest
            payload["state_digest"] = _state_digest([
                run["status"],
                latest_seq,
                blocking,
                len(controls),
                [(s["id"], s["state"], s["revision"]) for s in compact_workflow.get("steps", [])],
            ])[:16]
            return payload

        result: dict[str, Any] = {
            **native,
            "native_actions": native,
            "run": run,
            "run_id": run_id,
            "workflow": workflow_summary,
            "plan_readiness": plan_readiness,
            "resume_context": resume_ctx,
            "progress_status": progress_status,
            "inbox": {"counts": counts, "blocking_count": blocking},
            "latest_seq": latest_seq,
            "reader_name": effective_reader,
            "unread_total": reader_unread["total"],
            "unread_by_channel": reader_unread["by_channel"],
            "unread_by_worker": unread_by_worker,
            "channels": enriched_channels,
            "control_requests": controls,
            "workers": enriched_workers,
            "stalled_workers": stalled_workers,
            "latest_task_packet": latest_task_packet,
        }
        if include_workspaces is not False:
            result["workspaces"] = workspaces
        return result

    # ------------------------------------------------------------------
    # Hook projection (Stop / UserPromptSubmit / SessionStart fast path)
    # ------------------------------------------------------------------

    def hook_projection(self, run_id: str, *, now: float | None = None) -> dict[str, Any]:
        """The subset of board_status(compact=True) the session hook reads, without decoding manifests.

        Step rows, verification ids/verdicts, the latest seq, native projection, workers, control
        requests, uncovered criteria and progress_status match board_status(compact=True) field for
        field; step checkpoints carry only HOOK_CHECKPOINT_KEYS.  Also returns ``stale_fingerprint``,
        a digest of every DB fact the stale-evidence scan depends on (the advisory cache key).
        """
        from orchestrator.native_actions import NativeActionStore
        from orchestrator.watchdog import classify_run
        from orchestrator.workflow import uncovered_criteria_from

        t0 = time.perf_counter()
        ts = float(now) if now is not None else time.time()
        with self.db.read_snapshot() as conn:
            run_row = conn.execute("SELECT * FROM runs WHERE id = ?;", (run_id,)).fetchone()
            if run_row is None:
                raise NotFoundError(f"Run not found: {run_id}")
            run = _run_from_row(run_row)
            packet_row = conn.execute(
                "SELECT version, acceptance_criteria_json FROM task_packets "
                "WHERE run_id = ? ORDER BY version DESC LIMIT 1;",
                (run_id,),
            ).fetchone()
            # Same WHERE / ORDER BY as WorkflowService.summary() so ties keep the same order.
            step_rows = conn.execute(
                f"SELECT {_HOOK_STEP_COLS} FROM workflow_steps WHERE run_id=? ORDER BY created_at",
                (run_id,),
            ).fetchall()
            subsets = [_checkpoint_subset(conn, row["id"]) for row in step_rows]
            verifications = [
                {"id": r["id"], "verdict": r["verdict"]}
                for r in conn.execute(
                    "SELECT v.id, v.verdict FROM verification_records v JOIN workflow_steps s "
                    "ON s.id=v.step_id WHERE s.run_id=? ORDER BY v.created_at",
                    (run_id,),
                )
            ]
            latest_seq = int(conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM board_messages WHERE run_id = ?;", (run_id,)
            ).fetchone()[0])
            counters = _fp_counters(conn, run_id)

        workers_raw = self.db.list_workers(run_id=run_id)
        controls = self.db.list_worker_controls(run_id)
        native = NativeActionStore(self.db).project(run_id)

        steps: list[dict[str, Any]] = []
        classify_steps: list[dict[str, Any]] = []
        uncovered_rows: list[dict[str, Any]] = []
        fp_steps: list[list[Any]] = []
        for row, (subset, cp_ok, raw, decoded) in zip(step_rows, subsets):
            base = dict(row)
            step = {k: v for k, v in base.items() if not k.endswith("_json")}
            for col in ("dependencies_json", "criteria_json"):
                try:
                    step[col[:-5]] = json.loads(base[col])
                except (TypeError, ValueError):
                    step[col[:-5]] = None
            step["checkpoint"] = subset if subset is not None else decoded
            steps.append(step)
            classify_steps.append({
                **base,
                "checkpoint_json": json.dumps(subset, ensure_ascii=False) if subset is not None else raw,
            })
            uncovered_rows.append({**base, "_cp_ok": cp_ok})
            fp_steps.append(_fp_step_tuple(row, subset, raw))
        classify_steps.sort(key=lambda s: (s["created_at"], s["id"]))

        uncovered = uncovered_criteria_from(packet_row, uncovered_rows)
        progress_status = classify_run(
            self.db,
            run_id,
            now=ts,
            precomputed_native=native,
            precomputed_readiness={"uncovered_criteria": uncovered},
            precomputed_steps=classify_steps,
            precomputed_workers=workers_raw,
        )
        packet_version = int(packet_row["version"]) if packet_row is not None else None
        return {
            "run_id": run_id,
            "run": _strip_raw_json_fields(run),
            "latest_task_packet": {"version": packet_version} if packet_row is not None else None,
            "latest_seq": latest_seq,
            "control_requests": controls,
            "workers": [_strip_raw_json_fields(_enrich_worker_core(w, run, ts)) for w in workers_raw],
            "native_actions": _compact_native_projection(native),
            "workflow": {"steps": steps, "verifications": verifications},
            "plan_readiness": {"uncovered_criteria": uncovered},
            "progress_status": progress_status,
            "stale_fingerprint": _stale_fingerprint(run["status"], packet_version, fp_steps, counters),
            "computed_at": ts,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def stale_fingerprint(self, run_id: str) -> str | None:
        """hook_projection()'s stale_fingerprint alone (no native/worker projection); None if no run."""
        with self.db.read_snapshot() as conn:
            run_row = conn.execute("SELECT status FROM runs WHERE id = ?;", (run_id,)).fetchone()
            if run_row is None:
                return None
            packet_row = conn.execute(
                "SELECT version FROM task_packets WHERE run_id = ? ORDER BY version DESC LIMIT 1;",
                (run_id,),
            ).fetchone()
            step_rows = conn.execute(
                f"SELECT {_HOOK_STEP_COLS} FROM workflow_steps WHERE run_id=? ORDER BY created_at",
                (run_id,),
            ).fetchall()
            fp_steps = []
            for row in step_rows:
                subset, _ok, raw, _decoded = _checkpoint_subset(conn, row["id"])
                fp_steps.append(_fp_step_tuple(row, subset, raw))
            counters = _fp_counters(conn, run_id)
        packet_version = int(packet_row["version"]) if packet_row is not None else None
        return _stale_fingerprint(run_row["status"], packet_version, fp_steps, counters)

    # ------------------------------------------------------------------
    # Worker State Machine
    # ------------------------------------------------------------------

    def worker_register(
        self,
        run_id: str,
        name: str,
        role: str,
        *,
        agent_id: str | None = None,
        task_name: str | None = None,
        pending_agent_path: str | None = None,
        status: str = "waiting",
        workspace_id: str | None = None,
        current_task: str = "",
        stall_threshold_sec: int | None = None,
        heartbeat_at: float | None = None,
    ) -> dict[str, Any]:
        """Register or update a worker node for run_id."""
        if role not in VALID_WORKER_ROLES:
            raise ValueError(
                f"Invalid worker role {role!r}; expected one of {sorted(VALID_WORKER_ROLES)}"
            )
        if status not in VALID_WORKER_STATUSES:
            raise ValueError(
                f"Invalid worker status {status!r}; expected one of {sorted(VALID_WORKER_STATUSES)}"
            )
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("worker name must be non-empty")

        return self.db.upsert_worker(
            run_id,
            clean_name,
            role=role,
            agent_id=agent_id,
            task_name=task_name,
            pending_agent_path=pending_agent_path,
            status=status,
            workspace_id=workspace_id,
            current_task=current_task,
            stall_threshold_sec=stall_threshold_sec,
            heartbeat_at=heartbeat_at,
        )

    def worker_heartbeat(
        self,
        run_id: str | None = None,
        worker_name: str | None = None,
        *,
        worker_id: str | None = None,
        current_task: str | None = None,
        status: str | None = None,
        heartbeat_at: float | None = None,
    ) -> dict[str, Any]:
        """Record a worker heartbeat, refreshing last_heartbeat_at and clearing stalled_alerted."""
        return self.db.update_worker_heartbeat(
            worker_id=worker_id,
            run_id=run_id,
            worker_name=worker_name,
            current_task=current_task,
            status=status,
            heartbeat_at=heartbeat_at,
        )

    def worker_status_update(
        self,
        run_id: str | None = None,
        worker_name: str | None = None,
        status: str | None = None,
        *,
        worker_id: str | None = None,
        current_task: str | None = None,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        """Transition a worker among waiting | working | stopped | killed (killed is terminal)."""
        if status is None:
            raise ValueError("status is required")
        return self.db.update_worker_status(
            status=status,
            worker_id=worker_id,
            run_id=run_id,
            worker_name=worker_name,
            current_task=current_task,
            workspace_id=workspace_id,
        )
