"""Persisted Route A contracts; host dispatch remains the native coordinator's job."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from orchestrator.artifacts import (
    CaptureDeadlineExceeded,
    _check_deadline,
    capture_content,
    capture_evidence,
    digest,
    evidence_current,
    recapture,
)
from orchestrator.db import Database, NotFoundError, resolve_execution_root
from orchestrator.manifest_store import ManifestBlobError, is_ref as is_manifest_ref, same_manifest
from orchestrator.admission import ownership_scopes, overlap, contains
from orchestrator.workspace_mgr import _BATCH_READERS, WorkspaceManager, watch_snapshot
from orchestrator.native_actions import ACKED_NATIVE_FAILURE_SQL, PENDING_HUMAN_SQL, unresolved_native_failures

EXECUTION_KINDS = frozenset({'native', 'coordinator_local'})

# Run-level final integration gate (integration_gate="run_final", the default for runs created by 1.0.5+).
# Each step is accepted on its own delivery (candidate PASS; a merged workspace step reuses it with its merge
# proof), and one independent verification of the whole merged tree against every criterion closes the run,
# so a later merge no longer invalidates the acceptance of earlier steps.  Runs created before keep
# integration_gate="per_step" (absent metadata): every step's integrated PASS is rechecked at closeout.
INTEGRATION_GATES = ('run_final', 'per_step')
INTEGRATION_KIND = 'integration'
FINAL_INTEGRATION_KEY = 'final-integration'
INTEGRATION_OWNER = 'coordinator'
INTEGRATION_ACTIONS = frozenset({'complete', 'reverify', 'observe'})


def run_integration_gate(run: Mapping[str, Any] | None) -> str:
    """The run's frozen integration gate; anything but an explicit run_final is the legacy per-step gate."""
    if not run:
        return 'per_step'
    meta = run.get('metadata')
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = None
    return 'run_final' if isinstance(meta, dict) and meta.get('integration_gate') == 'run_final' else 'per_step'


def is_integration_step(step: Mapping[str, Any]) -> bool:
    return step.get('kind') == INTEGRATION_KIND


def final_integration_required(run: Mapping[str, Any] | None, steps: list[dict]) -> bool:
    """run_final runs with more than one step, or any workspace step, close on one whole-tree verification.

    A single workspace-less step keeps its own gate: its candidate was already verified on the live tree.
    """
    if run is None or run.get('workflow_version') != 5 or run_integration_gate(run) != 'run_final':
        return False
    members = [s for s in steps if not is_integration_step(s)]
    return len(members) >= 2 or any(s.get('workspace_id') for s in members)


def final_verify_hint(verifier: str | None = None) -> str:
    who = f'verifier="{verifier}"' if verifier else 'verifier=<an independent verifier, not a step author>'
    return (f'workflow_prepare_dispatch(dispatch_action="request_final_verify", {who}, verifier_task_name=...) -> '
            'workflow_verifier_turn(scope="integrated", verification_commands covering every acceptance criterion) PASS')

MAX_REWORKS = 3
STEP_ACTIONS = frozenset({'dispatch', 'accept', 'submit', 'challenge', 'start_rework',
                          'begin_integrated_review', 'complete', 'handoff', 'ack_handoff',
                          'reconcile', 'observe', 'reverify', 'local_revision_boundary'})

# Observability only: groups step states into the phases a coordinator waits on.
STAGE_ORDER = ('dispatch', 'author', 'candidate_review', 'rework', 'merge',
               'integrated_review', 'handoff', 'decision')
STAGE_OF_STATE = {
    'planned': 'dispatch', 'dispatched': 'dispatch',
    'implementing': 'author',
    'candidate_review': 'candidate_review',
    'rework': 'rework',
    'ready_to_merge': 'merge', 'integrating': 'merge', 'reconciliation_required': 'merge',
    'integrated_review': 'integrated_review',
    'handoff': 'handoff',
    'needs_decision': 'decision',
}


def stage_timings(steps: list[dict], transitions: list[dict]) -> dict:
    """Per-stage elapsed seconds reconstructed from the workflow transition log.

    Every ``WorkflowService._set`` appends ``"<step_key>: <state>"`` to the ``workflow`` channel, so
    the log also covers runs created before this projection existed.  Values are derived only from
    stored timestamps (no wall clock), so the projection is stable between transitions.  It is a
    dashboard aid and never participates in a gate.
    """
    by_key: dict[str, list[tuple[float, str]]] = {step['step_key']: [] for step in steps}
    for row in transitions:
        key, sep, state = str(row['summary']).rpartition(': ')
        if not sep or key not in by_key:
            continue
        if state == 'saved':
            # Saving a repair contract preserves rework; other revisions reset to planned.
            if not by_key[key] or by_key[key][-1][1] not in {'planned', 'rework'}:
                by_key[key].append((float(row['created_at']), 'planned'))
        elif state in STAGE_OF_STATE or state == 'done':
            by_key[key].append((float(row['created_at']), state))
    totals = dict.fromkeys(STAGE_ORDER, 0.0)
    projected: list[dict] = []
    first_at: float | None = None
    last_at: float | None = None
    for step in steps:
        entries = by_key[step['step_key']]
        stages = dict.fromkeys(STAGE_ORDER, 0.0)
        for (at, state), (next_at, _) in zip(entries, entries[1:]):
            stage = STAGE_OF_STATE.get(state)
            if stage is not None:
                stages[stage] += max(0.0, next_at - at)
        for stage, seconds in stages.items():
            totals[stage] += seconds
        current_stage = current_since = done_at = None
        if entries:
            first_at = entries[0][0] if first_at is None else min(first_at, entries[0][0])
            last_at = entries[-1][0] if last_at is None else max(last_at, entries[-1][0])
            at, state = entries[-1]
            if state == 'done':
                done_at = at
            else:
                current_stage, current_since = STAGE_OF_STATE.get(state), at
        projected.append({
            'step_id': step['id'], 'step_key': step['step_key'], 'transitions': len(entries),
            'stages_sec': {stage: round(seconds, 1) for stage, seconds in stages.items() if seconds},
            'current_stage': current_stage, 'current_since': current_since, 'done_at': done_at,
        })
    return {
        'source': 'workflow_transition_log',
        'stage_order': list(STAGE_ORDER),
        'totals_sec': {stage: round(seconds, 1) for stage, seconds in totals.items() if seconds},
        'logged_span_sec': round(last_at - first_at, 1) if first_at is not None and last_at is not None else 0.0,
        'first_at': first_at,
        'last_at': last_at,
        'steps': projected,
    }

ENV_PROFILES: dict[str, tuple[str, ...]] = {
    'none': (),
    'windows_minimal_py': (
        'SYSTEMROOT',
        'SystemRoot',
        'COMSPEC',
        'PATHEXT',
        'PATH',
        'TEMP',
        'TMP',
        'USERPROFILE',
        'PYTHONUTF8',
        'PYTHONIOENCODING',
    ),
    'posix_minimal_py': (
        'PATH',
        'HOME',
        'TMPDIR',
        'LANG',
        'LC_ALL',
        'PYTHONUTF8',
        'PYTHONIOENCODING',
    ),
}


class WorkflowConflictError(ValueError):
    """The persisted revision, approved artifact or required gate is not current."""


class StaleVerificationEvidence(WorkflowConflictError):
    """The recorded evidence or approved tree no longer matches the captured bytes."""


STALE_EVIDENCE_PREFIX = 'Approved artifact or evidence is stale'


def is_stale_evidence(exc: BaseException) -> bool:
    """True for stale evidence, including a stale reused candidate behind an integrated gate."""
    return isinstance(exc, StaleVerificationEvidence) or isinstance(exc.__cause__, StaleVerificationEvidence)


def stale_evidence_recovery(entries: list[dict]) -> str:
    """Exact per-step recovery for steps whose integrated PASS went stale (a done step must reopen first)."""
    parts = []
    for entry in entries:
        if entry.get('kind') == INTEGRATION_KIND:
            parts.append(f'{entry["step_key"]}: {final_verify_hint(entry["verifier"])}')
            continue
        fresh = (f'workflow_prepare_dispatch(dispatch_action="request_verify", step_id="{entry["step_id"]}") -> '
                 f'workflow_verifier_turn(scope="integrated") PASS by {entry["verifier"]}')
        if entry['state'] == 'done':
            fresh = (f'workflow_step_advance(step_id="{entry["step_id"]}", action="reverify", '
                     f'expected_revision={entry["revision"]}) -> {fresh}')
        parts.append(f'{entry["step_key"]}: {fresh}')
    return '; '.join(parts)


def stale_evidence_message(entries: list[dict]) -> str:
    """Name every stale step (with drift when known) and its exact recovery; the gate itself is unchanged."""
    names = []
    for entry in entries:
        detail = f'{entry["step_key"]} ({entry["step_id"]}, {entry["state"]}'
        changed = entry.get('changed_paths') or []
        if changed:
            more = entry.get('changed_count', len(changed)) - min(len(changed), 5)
            detail += '; changed: ' + ', '.join(changed[:5]) + (f' +{more} more' if more > 0 else '')
        names.append(detail + ')')
    if all(entry.get('kind') == INTEGRATION_KIND for entry in entries):
        why = ('The final integration PASS no longer matches the live tree or evidence files (the tree changed after '
               'it was verified)')
    else:
        why = ('Their integrated PASS no longer matches the live tree or evidence files (a per-step workspace '
               'integrated scope is the whole tree, so any later merge makes it stale)')
    return (f'{STALE_EVIDENCE_PREFIX} for step(s): {"; ".join(names)}. {why}. '
            f'Recover each: {stale_evidence_recovery(entries)}; then workflow_closeout_run.')


SETTLED_WORK_PREFIX = 'Missing workflow steps or unresolved inbox work'
FINAL_INTEGRATION_PREFIX = 'Final integration verification required'
_INBOX_ROLE = {'task': 'owner', 'rework': 'owner', 'review': 'verifier'}


def unresolved_work_message(run_id: str, rows: list[dict], now: float | None = None) -> str:
    """Name each step, worker and inbox message that keeps completion blocked, plus the recovery options."""
    ts = time.time() if now is None else now
    names = []
    for row in rows[:5]:
        worker = f'@{row["recipient"]}'
        if row.get('worker_status'):
            worker += f' ({row["worker_status"]}'
            if row['worker_status'] == 'working' and row.get('last_heartbeat_at') is not None:
                age = max(0, int(ts - row['last_heartbeat_at']))
                expired = age > (row.get('stall_threshold_sec') or 0)
                worker += f', heartbeat {age}s ago' + (' (expired)' if expired else '')
            worker += ')'
        holder = f'{_INBOX_ROLE.get(row["kind"], "recipient")} {worker} holds inbox {row["kind"]} {row["id"]} ({row["status"]})'
        if row.get('step_key'):
            names.append(f'step {row["step_key"]} ({row["step_id"]}, {row["state"]}) {holder}')
        else:
            names.append(holder)
    if len(rows) > 5:
        names.append(f'+{len(rows) - 5} more')
    pending = any(row['status'] == 'pending' for row in rows)
    roles = {_INBOX_ROLE.get(row['kind']) for row in rows}
    submit = ' / '.join(tool for role, tool in (('owner', 'workflow_author_turn phase="submit"'),
                                                ('verifier', 'workflow_verifier_turn phase="record"')) if role in roles)
    return (
        f'{SETTLED_WORK_PREFIX}: {"; ".join(names)}. Check the host first (native list_agents / wait_agent, then '
        'workflow_step_advance(action="observe")). If the subagent is alive, wait or nudge it to submit'
        + (f' ({submit})' if submit else '')
        + ('; a pending message is not accepted yet: deliver its wake if board_status lists it in next_actions, '
           'otherwise wait for the recipient' if pending else '')
        + '. If it ended, re-dispatch the step to the same original agent (native followup_task on its thread; never '
        'replace its identity). If the work is abandoned, archive the run instead: tool_advanced(tool="run_update", '
        f'arguments={{"run_id": "{run_id}", "status": "archived", "reason": "..."}}), passing '
        'confirm_workers_stopped=True (with expected_working_workers={worker_id: updated_at}) only after the host '
        'confirms the working members ended. Never open a new run on the same root to work around it.'
    )


_SQL = '''
CREATE TABLE IF NOT EXISTS workflow_steps (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), step_key TEXT NOT NULL,
 kind TEXT NOT NULL, owner TEXT NOT NULL, verifier TEXT NOT NULL,
 owner_agent_id TEXT NOT NULL, verifier_agent_id TEXT NOT NULL,
 workspace_id TEXT REFERENCES workspaces(id), packet_version INTEGER NOT NULL,
 dependencies_json TEXT NOT NULL, criteria_json TEXT NOT NULL,
 state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 0,
 contract_revision INTEGER NOT NULL DEFAULT 0,
 checkpoint_json TEXT NOT NULL DEFAULT '{}', handoff_required INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE(run_id,step_key)
);
CREATE TABLE IF NOT EXISTS workflow_artifacts (
 id TEXT PRIMARY KEY, step_id TEXT NOT NULL REFERENCES workflow_steps(id),
 scope TEXT NOT NULL, packet_version INTEGER NOT NULL, attempt INTEGER NOT NULL,
 descriptor_json TEXT NOT NULL, digest TEXT NOT NULL, created_at REAL NOT NULL,
 contract_revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS verification_records (
 id TEXT PRIMARY KEY, step_id TEXT NOT NULL REFERENCES workflow_steps(id),
 artifact_id TEXT NOT NULL REFERENCES workflow_artifacts(id), key TEXT NOT NULL,
 packet_version INTEGER NOT NULL, attempt INTEGER NOT NULL,
 verifier TEXT NOT NULL, verifier_agent_id TEXT NOT NULL, verdict TEXT NOT NULL,
 criteria_results_json TEXT NOT NULL, evidence_manifest_json TEXT NOT NULL,
 request_digest TEXT NOT NULL, created_at REAL NOT NULL, UNIQUE(step_id,key)
);
CREATE TABLE IF NOT EXISTS inbox_messages (
 id TEXT PRIMARY KEY, board_seq INTEGER NOT NULL UNIQUE REFERENCES board_messages(seq),
 run_id TEXT NOT NULL REFERENCES runs(id), sender TEXT NOT NULL, recipient TEXT NOT NULL,
 key TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('task','rework','review','result','notice')),
 summary TEXT NOT NULL, body_md TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','accepted','completed','failed','cancelled')),
 receipts_json TEXT NOT NULL DEFAULT '[]', recipient_agent_id TEXT,
 step_id TEXT REFERENCES workflow_steps(id),
 step_packet_version INTEGER, step_attempt INTEGER, step_contract_revision INTEGER,
 UNIQUE(run_id,sender,key),
 FOREIGN KEY(run_id,recipient) REFERENCES workers(run_id,name)
);
CREATE INDEX IF NOT EXISTS idx_workflow_run ON workflow_steps(run_id);
CREATE INDEX IF NOT EXISTS idx_verification_step ON verification_records(step_id,created_at);
CREATE INDEX IF NOT EXISTS idx_inbox_pending ON inbox_messages(run_id,recipient,board_seq)
 WHERE status IN ('pending','accepted');
'''


def install_schema(conn: sqlite3.Connection) -> None:
    for statement in _SQL.split(';'):
        if statement.strip():
            conn.execute(statement)


def _id(prefix: str) -> str:
    return prefix + '_' + uuid.uuid4().hex[:16]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def uncovered_criteria_from(packet_row: Mapping[str, Any] | None, step_rows: list[dict[str, Any]]) -> list[str]:
    """Packet acceptance criteria not covered by any decodable step (plan_readiness and hook share this).

    ``packet_row`` carries the latest task packet's ``acceptance_criteria_json``; ``step_rows`` carry raw
    ``criteria_json`` / ``dependencies_json`` columns plus either ``checkpoint_json`` or an already
    decoded ``_cp_ok`` flag.  A step whose JSON columns cannot be decoded covers nothing (plan_readiness
    reports it as corrupt_step_record).
    """
    if packet_row is None:
        return []
    try:
        raw_criteria = json.loads(packet_row['acceptance_criteria_json'] or '[]')
    except (TypeError, ValueError):
        raw_criteria = []
    if not isinstance(raw_criteria, list):
        raw_criteria = []
    packet_criteria = {c for c in raw_criteria if isinstance(c, str) and c.strip()}
    covered: set[str] = set()
    for row in step_rows:
        if row.get('kind') == INTEGRATION_KIND:
            continue  # the final review checks every criterion; it does not plan any of them
        try:
            step_criteria = json.loads(row['criteria_json'])
            json.loads(row['dependencies_json'])
            if '_cp_ok' in row:
                if not row['_cp_ok']:
                    continue
            else:
                json.loads(row['checkpoint_json'])
        except (TypeError, ValueError, KeyError):
            continue
        if isinstance(step_criteria, list):
            covered.update(c for c in step_criteria if c in packet_criteria)
    return sorted(packet_criteria - covered)


@dataclass(frozen=True)
class StaleScan:
    """stale_scan() result: ``complete`` is False when a deadline cut the scan short."""
    entries: list[dict]
    complete: bool


class StaleEntries(list):
    """stale_completion_evidence() result: a plain list of entries that also carries ``complete``."""

    def __init__(self, entries: list[dict] = (), complete: bool = True):
        super().__init__(entries)
        self.complete = complete


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    for key in tuple(result):
        if key.endswith('_json'):
            result[key[:-5]] = json.loads(result.pop(key))
    if 'step_key' in result and isinstance(result.get('checkpoint'), dict):
        result['execution_kind'] = result['checkpoint'].get('execution_kind', 'native')
    return result


class WorkflowService:
    def __init__(self, db: Database):
        self.db = db
        self.workspaces = WorkspaceManager(db)
        self._commit_reads: dict[str, dict] = {}
        self._commit_checks: dict[tuple[str, str], tuple[dict, dict]] | None = None

    @contextmanager
    def snapshot_transaction(
        self, run_id: str, roots: Iterable[Path], *, steps: Iterable[dict] = (),
        approvals: Iterable[tuple[dict, str]] = (),
    ) -> Iterator[tuple[sqlite3.Connection, WorkflowService]]:
        """Walk local trees off-lock, then verify the live bytes immediately before commit."""
        gate = WorkflowService(self.db)
        with ExitStack() as stack:
            # Only the workers, never their file results, survive from preparation to commit.
            @cache
            def readers():
                from concurrent.futures import ProcessPoolExecutor
                return stack.enter_context(ProcessPoolExecutor(_BATCH_READERS))

            gate._commit_checks = {}
            stack.callback(setattr, gate, '_commit_checks', None)
            stack.callback(gate._commit_reads.clear)
            watched = {}
            # Without a local subtree notification, retain the in-transaction content check.
            for root in sorted(set(roots)):
                if self.db.db_path.is_relative_to(root):
                    continue
                stack.enter_context(self.workspaces.snapshot_mutation_lock(run_id, root))
                window = stack.enter_context(watch_snapshot(root, readers=readers))
                if window is not None:
                    watched[root] = window
                    gate._commit_reads[str(root)] = capture_content(root, _window=window)

            # Parse receipts against this read window, not the earlier status/preflight scan.
            if watched:
                with self.db.read_snapshot():
                    for step, scope in approvals:
                        gate._valid_verification(step, scope)

            with self.db.transaction() as conn:
                for step in steps:
                    if gate.get_step(step['id']) != step:
                        raise WorkflowConflictError(f"Step {step['id']} changed during snapshot inspection")
                yield conn, gate
                for root, window in watched.items():
                    # Ignored outputs may change too. Only a fresh SHA-256 comparison can clear the signal.
                    if window.changed() and capture_content(root, _window=window) != gate._commit_reads[str(root)]:
                        raise WorkflowConflictError(f'Snapshot changed during commit: {root}')
                for root, window in watched.items():
                    if changed_file := window.first_changed_file(gate._commit_reads[str(root)]['manifest']):
                        raise WorkflowConflictError(f'Snapshot changed during commit: {changed_file}')
                for verification, artifact in gate._commit_checks.values():
                    if not evidence_current(verification['evidence_manifest']):
                        raise StaleVerificationEvidence(STALE_EVIDENCE_PREFIX)
                    if 'verification_manifest' in artifact['descriptor']:
                        from orchestrator.verify_runner import validate_manifest
                        try:
                            validate_manifest(artifact['descriptor']['verification_manifest'])
                        except (OSError, ValueError) as exc:
                            raise WorkflowConflictError(f'Verification inputs changed before commit: {exc}') from exc
                for root, window in watched.items():
                    if window.changed():
                        raise WorkflowConflictError(f'Snapshot still changing during commit: {root}')

    def _live_manifest(self, root: Path) -> dict:
        if str(root) in self._commit_reads:
            return self._commit_reads[str(root)]['manifest']
        return capture_content(root)['manifest']

    def _decode(self, row: sqlite3.Row, *, expand: bool = True) -> dict[str, Any]:
        """Decode a step/artifact row; gate readers (expand=True) get every manifest reference as its dict."""
        result = _decode(row)
        if expand:
            store = self.db.manifests
            if isinstance(result.get('checkpoint'), dict):
                result['checkpoint'] = store.expand('checkpoint', result['checkpoint'])
            if isinstance(result.get('descriptor'), dict):
                result['descriptor'] = store.expand('descriptor', result['descriptor'])
        return result

    _LIGHT_CHECKPOINT_SQL = (
        "CASE WHEN json_valid(checkpoint_json) THEN json_remove(checkpoint_json, "
        "'$.admission.base_manifest', '$.merge.before_manifest', '$.merge.desired_manifest', "
        "'$.merge.observed_before_manifest', '$.merge.after_manifest', '$.merge.source_manifest', "
        "'$.merge.proof.target_manifest', '$.merge.proof.source_manifest', "
        "'$.merge_history', '$.descriptor.manifest') ELSE checkpoint_json END AS checkpoint_json"
    )

    _LIGHT_STEP_COLS = (
        "id, run_id, step_key, kind, owner, verifier, owner_agent_id, verifier_agent_id, "
        "workspace_id, packet_version, dependencies_json, criteria_json, state, attempt, "
        "revision, contract_revision, " + _LIGHT_CHECKPOINT_SQL + ", handoff_required, created_at, updated_at"
    )

    def _steps(self, run_id: str) -> list[dict]:
        with self.db.read_connection() as conn:
            return [self._decode(row) for row in conn.execute(
                'SELECT * FROM workflow_steps WHERE run_id=? ORDER BY created_at,id', (run_id,))]

    def _steps_light(self, run_id: str) -> list[dict]:
        """Like _steps(), stripping giant per-file hash maps from checkpoint_json in SQLite."""
        with self.db.read_connection() as conn:
            return [_decode(row) for row in conn.execute(
                f'SELECT {self._LIGHT_STEP_COLS} FROM workflow_steps WHERE run_id=? ORDER BY created_at,id',
                (run_id,),
            )]

    def _frozen_source_root(self, step: dict) -> Path | None:
        checkpoint = step['checkpoint']
        if 'source_root' in checkpoint:
            return Path(checkpoint['source_root'])
        admission = checkpoint.get('admission')
        if admission is not None and 'source_root' in admission:
            return Path(admission['source_root'])
        if not step['workspace_id'] and (admission is not None or 'original_bindings' in checkpoint):
            # Historical workspace-free steps used project coordinates even before admission snapshots.
            return self.workspaces.registered_project_root(step['run_id'])
        return None

    def _source_root(self, step: dict) -> Path:
        frozen = self._frozen_source_root(step)
        if step['workspace_id']:
            workspace = self.db.get_workspace(step['workspace_id'])
            if workspace is None:
                raise NotFoundError(f'Workspace not found: {step["workspace_id"]}')
            source = self.workspaces.workspace_source_root(workspace)
            if frozen is not None and source != frozen:
                raise WorkflowConflictError(f'Workspace source root {source} differs from frozen root {frozen}; reconciliation required')
            return source
        if frozen is not None:
            return frozen
        run_id = step['run_id']
        if self._run(run_id, active=False)['workflow_version'] < 4:
            # workflow1 did not store admission or binding checkpoints.
            return self.workspaces.registered_project_root(run_id)
        return self.workspaces.run_source_root(run_id)

    @staticmethod
    def _require_workspace_source(source_root: Path, expected: Path) -> None:
        if source_root != expected:
            raise ValueError(f'Workspace source root {source_root} does not match expected source root {expected}')

    def _scopes(self, step: dict) -> list[str]:
        packet = self._packet(step)
        return ownership_scopes(self._source_root(step), packet['file_ownership'][step['owner']])

    def _ancestors(self, step: dict) -> set[str]:
        result, pending = set(), list(step['dependencies'])
        while pending:
            identity = pending.pop()
            if identity not in result:
                result.add(identity)
                pending.extend(self.get_step(identity)['dependencies'])
        return result

    def _quiescent(self, step: dict, after: float) -> None:
        observation = step['checkpoint'].get('native_observations', {}).get(step['owner_agent_id'])
        after = max(after, step['checkpoint'].get('owner_last_dispatch_at', 0))
        if (not observation or observation['state'] not in {'idle', 'interrupted'}
                or observation['observed_at'] < after):
            raise WorkflowConflictError('Current original-author native idle/interrupted observation required; ended identity needs decision')

    def _revision_boundary(self, step: dict) -> None:
        if step['checkpoint'].get('execution_kind', 'native') != 'coordinator_local':
            self._quiescent(step, step['checkpoint'].get('owner_last_dispatch_at', step['created_at']))
            return
        self._bindings(step, dispatch=True, allow_lazy_verifier=True)
        boundary = step['checkpoint'].get('local_revision_boundary')
        if (not boundary or boundary['agent_id'] != step['owner_agent_id']
                or any(boundary[key] != step[key] for key in ('revision', 'packet_version', 'contract_revision', 'attempt'))
                or boundary['content_digest'] != digest(capture_content(self._source_root(step))['manifest'])):
            raise WorkflowConflictError('Fresh current local_revision_boundary required before revising coordinator-local work')

    def _admit(self, step: dict, *, first: bool) -> None:
        """Called only inside step_advance's BEGIN IMMEDIATE admission transaction."""
        source_root = self._source_root(step)
        if first and step['workspace_id'] and self._frozen_source_root(step) is None:
            self._require_workspace_source(source_root, self.workspaces.run_source_root(step['run_id']))
        scopes = self._scopes(step)
        ancestors = self._ancestors(step)
        for other in self._steps(step['run_id']):
            if other['id'] == step['id'] or is_integration_step(other):
                continue
            if other['state'] == 'planned':
                # A revised contract may no longer describe the old native writer's scope.
                if 'original_bindings' in other['checkpoint']:
                    self._quiescent(other, other['checkpoint'].get('owner_last_dispatch_at', other['created_at']))
                continue
            if self._source_root(other) != source_root:
                raise WorkflowConflictError('Workflow steps use different source roots; reconciliation required')
            conflict = overlap(scopes, self._scopes(other))
            if not conflict:
                continue
            if other['id'] not in ancestors:
                # An explicitly revised chain must revalidate its predecessor before
                # the paused original successor consumes its remaining rework budget.
                if (other['state'] == 'rework' and other['checkpoint'].get('admission_revision_required')
                        and step['id'] in self._ancestors(other)):
                    self._quiescent(other, other['checkpoint']['last_failure_at'])
                    continue
                raise WorkflowConflictError(f'Concurrent ownership conflict with {other["step_key"]}: {conflict}')
            if first and other['state'] != 'done':
                raise WorkflowConflictError('Overlapping dependency is not complete')
            self._quiescent(other, other['checkpoint'].get('completion_at', other['created_at']))
        if first:
            dependencies = {}
            for identity in sorted(ancestors):
                parent = self.get_step(identity)
                if parent['state'] != 'done':
                    raise WorkflowConflictError('A dependency is not complete')
                artifact = self._valid_verification(parent, 'integrated')
                with self.db.read_connection() as conn:
                    record = conn.execute('SELECT id FROM verification_records WHERE artifact_id=? AND verdict=\'PASS\' ORDER BY created_at DESC LIMIT 1', (artifact['id'],)).fetchone()
                dependencies[identity] = {
                    **{key: parent[key] for key in ('packet_version', 'contract_revision', 'attempt', 'owner_agent_id', 'verifier_agent_id')},
                    'artifact_id': artifact['id'], 'verification_id': record['id'],
                    'handoff_digest': digest(parent['checkpoint'].get('handoff'))}
            step['checkpoint']['admission'] = {
                'packet_version': step['packet_version'], 'contract_revision': step['contract_revision'],
                'execution_kind': step['checkpoint'].get('execution_kind', 'native'),
                'dependencies': dependencies, 'allowed_scopes': scopes,
                'source_root': str(source_root), 'base_manifest': self._live_manifest(source_root),
                'prior_merge_ids': sorted(merge['merge_id'] for current in self._steps(step['run_id'])
                    for merge in current['checkpoint'].get('merge_history', []))}
        else:
            admission = step['checkpoint'].get('admission')
            if (not admission or any(admission[key] != step[key] for key in ('packet_version', 'contract_revision'))
                    or admission.get('execution_kind', 'native') != step['checkpoint'].get('execution_kind', 'native')
                    or ('source_root' in admission and Path(admission['source_root']) != source_root)
                    or admission['allowed_scopes'] != scopes or set(admission['dependencies']) != ancestors):
                raise WorkflowConflictError('Missing or changed dependency admission; reconciliation required')
            for identity, frozen in admission['dependencies'].items():
                parent = self.get_step(identity)
                self._packet(parent)
                self._bindings(parent)
                if any(parent[key] != frozen[key] for key in ('packet_version', 'contract_revision', 'attempt', 'owner_agent_id', 'verifier_agent_id')):
                    raise WorkflowConflictError('Dependency contract changed; reconciliation required')
                if digest(parent['checkpoint'].get('handoff')) != frozen['handoff_digest']:
                    raise WorkflowConflictError('Dependency handoff changed; reconciliation required')
                verification = self._verification(frozen['verification_id'])
                if verification['artifact_id'] != frozen['artifact_id'] or not evidence_current(verification['evidence_manifest']):
                    raise WorkflowConflictError('Dependency admission evidence changed; reconciliation required')
            if admission['dependencies']:
                self._admitted_manifest(step)

    def _admitted_manifest(self, step: dict) -> dict:
        admission = step['checkpoint']['admission']
        current = admission['base_manifest']
        history = [(owner, merge) for owner in self._steps(step['run_id'])
                   for merge in owner['checkpoint'].get('merge_history', [])
                   if merge['merge_id'] not in admission['prior_merge_ids']]
        for owner, merge in sorted(history, key=lambda item: item[1]['completed_at']):
            if (merge['before_manifest'] != current or not merge.get('proof')
                    or any(merge[key] != owner[key] for key in ('packet_version', 'contract_revision', 'owner_agent_id'))):
                raise WorkflowConflictError('Missing or changed merge chain proof; reconciliation required')
            self._bindings(owner)
            after = merge['after_manifest']
            changed = {p for p in set(current) | set(after) if current.get(p) != after.get(p)}
            if merge['allowed_scopes'] != self._scopes(owner) or any(not contains(merge['allowed_scopes'], p) for p in changed):
                raise WorkflowConflictError('Merge chain exceeds admitted ownership; reconciliation required')
            if merge['proof']['mode'] == 'snapshot' and merge['proof']['target_manifest'] != after:
                raise WorkflowConflictError('Merge proof does not certify its recorded target')
            current = after
        if self._live_manifest(self._source_root(step)) != current:
            raise WorkflowConflictError('Foreign changes or missing merge chain proof; reconciliation required')
        return current

    def plan_readiness(self, run_id: str) -> dict:
        with self.db.read_connection() as conn:
            started_snapshot = False
            if not conn.in_transaction:
                conn.execute('BEGIN DEFERRED;')
                started_snapshot = True
            try:
                run_row = conn.execute('SELECT * FROM runs WHERE id = ?;', (run_id,)).fetchone()
                packet_row = conn.execute(
                    'SELECT * FROM task_packets WHERE run_id = ? ORDER BY version DESC LIMIT 1;',
                    (run_id,),
                ).fetchone()
                step_rows = conn.execute(
                    f'SELECT {self._LIGHT_STEP_COLS} FROM workflow_steps WHERE run_id = ? ORDER BY created_at, id;',
                    (run_id,),
                ).fetchall()
                ws_cols = (
                    "id, run_id, worker_name, mode, path, branch_name, base_commit, "
                    "CASE WHEN json_valid(snapshot_manifest_json) "
                    "THEN json_remove(snapshot_manifest_json, '$.files') "
                    "ELSE snapshot_manifest_json END AS snapshot_manifest_json, "
                    "assigned_port, status, created_at, updated_at"
                )
                ws_rows = conn.execute(
                    f'SELECT {ws_cols} FROM workspaces WHERE run_id = ?;',
                    (run_id,),
                ).fetchall()
                project_row = (
                    conn.execute('SELECT * FROM projects WHERE id = ?;', (run_row['project_id'],)).fetchone()
                    if run_row is not None else None
                )
                extra_ws_ids = {
                    row['workspace_id']
                    for row in step_rows
                    if row['workspace_id']
                } - {row['id'] for row in ws_rows}
                if extra_ws_ids:
                    placeholders = ','.join('?' for _ in extra_ws_ids)
                    ws_rows = list(ws_rows) + list(conn.execute(
                        f'SELECT {ws_cols} FROM workspaces WHERE id IN ({placeholders});',
                        tuple(extra_ws_ids),
                    ).fetchall())
            finally:
                if started_snapshot and conn.in_transaction:
                    conn.execute('ROLLBACK;')

        contract_mismatches: list[dict[str, Any]] = []
        stale_steps: list[dict[str, Any]] = []

        if run_row is None:
            contract_mismatches.append({'reason': 'run_not_found', 'run_id': run_id})
            return {
                'ready': False,
                'uncovered_criteria': [],
                'ownership_conflicts': [],
                'contract_mismatches': contract_mismatches,
                'stale_steps': stale_steps,
            }

        run = dict(run_row)
        project_root = (
            Path(project_row['root_path']).resolve(strict=False)
            if project_row is not None and project_row['root_path']
            else None
        )

        packet: dict[str, Any] | None = None
        packet_criteria: list[str] = []
        file_ownership: dict[str, Any] | None = None
        if packet_row is not None:
            packet = dict(packet_row)
            try:
                raw_criteria = json.loads(packet.get('acceptance_criteria_json') or '[]')
            except (TypeError, ValueError):
                raw_criteria = []
                contract_mismatches.append({'reason': 'invalid_task_packet_criteria'})
            if isinstance(raw_criteria, list):
                packet_criteria = [c for c in raw_criteria if isinstance(c, str) and c.strip()]
            else:
                contract_mismatches.append({'reason': 'invalid_task_packet_criteria'})
            try:
                raw_ownership = json.loads(packet.get('file_ownership_json') or '{}')
            except (TypeError, ValueError):
                raw_ownership = None
                contract_mismatches.append({'reason': 'invalid_task_packet_ownership'})
            file_ownership = raw_ownership if isinstance(raw_ownership, dict) else None

        steps: list[dict[str, Any]] = []
        for row in step_rows:
            try:
                steps.append(_decode(row))
            except (TypeError, ValueError, KeyError) as exc:
                contract_mismatches.append({
                    'step_id': row['id'],
                    'step_key': row['step_key'],
                    'reason': 'corrupt_step_record',
                    'detail': str(exc),
                })

        workspaces_by_id: dict[str, dict[str, Any]] = {}
        for row in ws_rows:
            ws_dict = dict(row)
            try:
                ws_dict['snapshot_manifest'] = json.loads(ws_dict.get('snapshot_manifest_json') or '{}')
            except (TypeError, ValueError):
                ws_dict['snapshot_manifest'] = {}
            workspaces_by_id[ws_dict['id']] = ws_dict

        steps_by_id = {step['id']: step for step in steps}
        packet_criteria_set = set(packet_criteria)

        for step in steps:
            step_criteria = step.get('criteria') if isinstance(step.get('criteria'), list) else []
            if packet is None:
                entry = {
                    'step_id': step['id'],
                    'step_key': step['step_key'],
                    'reason': 'missing_task_packet',
                    'step_packet_version': step['packet_version'],
                    'current_packet_version': None,
                }
                stale_steps.append(entry)
                contract_mismatches.append(dict(entry))
            else:
                if step['packet_version'] != packet['version']:
                    entry = {
                        'step_id': step['id'],
                        'step_key': step['step_key'],
                        'reason': 'packet_version_mismatch',
                        'step_packet_version': step['packet_version'],
                        'current_packet_version': packet['version'],
                    }
                    stale_steps.append(entry)
                    contract_mismatches.append(dict(entry))
                missing_criteria = sorted(set(step_criteria) - packet_criteria_set)
                if missing_criteria:
                    contract_mismatches.append({
                        'step_id': step['id'],
                        'step_key': step['step_key'],
                        'reason': 'missing_criteria',
                        'criteria': missing_criteria,
                    })
                owner_paths = file_ownership.get(step['owner']) if isinstance(file_ownership, dict) else None
                if is_integration_step(step):
                    pass  # verifier-only: it owns no paths and edits nothing
                elif (
                    not isinstance(owner_paths, list)
                    or not owner_paths
                    or any(not isinstance(p, str) or not p.strip() for p in owner_paths)
                ):
                    contract_mismatches.append({
                        'step_id': step['id'],
                        'step_key': step['step_key'],
                        'owner': step['owner'],
                        'reason': 'missing_owner_ownership',
                    })

            if step.get('workspace_id') and step['workspace_id'] not in workspaces_by_id:
                contract_mismatches.append({
                    'step_id': step['id'],
                    'step_key': step['step_key'],
                    'workspace_id': step['workspace_id'],
                    'reason': 'missing_workspace',
                })

            deps = step.get('dependencies') if isinstance(step.get('dependencies'), list) else []
            for dep_id in deps:
                if dep_id not in steps_by_id:
                    contract_mismatches.append({
                        'step_id': step['id'],
                        'step_key': step['step_key'],
                        'dependency_id': dep_id,
                        'reason': 'missing_dependency',
                    })

        uncovered = uncovered_criteria_from(packet_row, [dict(row) for row in step_rows])
        conflicts: list[dict[str, Any]] = []

        if len(steps) > 1 and run['workflow_version'] in {4, 5}:
            run_root_cache: list[Path | None] = []

            def _snapshot_run_root() -> Path | None:
                if run_root_cache:
                    return run_root_cache[0]
                if project_root is None:
                    run_root_cache.append(None)
                    return None
                try:
                    execution = Path(run['execution_root']).resolve(strict=False) if run.get('execution_root') else None
                    if execution is not None:
                        execution = Path(resolve_execution_root(str(execution), project_root))
                    is_git, repo_root, _, has_head = self.workspaces._detect_git_repo(project_root)
                    resolved = repo_root if (is_git and has_head) else (execution or project_root)
                except (OSError, ValueError, WorkflowConflictError, NotFoundError):
                    resolved = None
                run_root_cache.append(resolved)
                return resolved

            def _snapshot_source_root(step: dict[str, Any]) -> Path | None:
                cp = step['checkpoint'] if isinstance(step.get('checkpoint'), dict) else {}
                admission = cp.get('admission') if isinstance(cp.get('admission'), dict) else None
                frozen: Path | None = None
                if 'source_root' in cp and cp['source_root']:
                    frozen = Path(cp['source_root'])
                elif admission is not None and admission.get('source_root'):
                    frozen = Path(admission['source_root'])
                elif not step.get('workspace_id') and (admission is not None or 'original_bindings' in cp):
                    frozen = project_root

                if step.get('workspace_id'):
                    ws = workspaces_by_id.get(step['workspace_id'])
                    if ws is None:
                        return None
                    manifest = ws.get('snapshot_manifest') or {}
                    if isinstance(manifest, dict) and manifest.get('project_root'):
                        source = Path(manifest['project_root']).resolve(strict=False)
                    elif project_root is not None:
                        source = project_root
                        if ws.get('mode') == 'git_clone':
                            try:
                                is_git, repo_root, _, _ = self.workspaces._detect_git_repo(project_root)
                                if is_git:
                                    source = repo_root
                            except OSError:
                                pass
                    else:
                        contract_mismatches.append({
                            'step_id': step['id'],
                            'step_key': step['step_key'],
                            'workspace_id': step['workspace_id'],
                            'reason': 'missing_project_root',
                        })
                        return None
                    if frozen is not None and source != frozen:
                        contract_mismatches.append({
                            'step_id': step['id'],
                            'step_key': step['step_key'],
                            'reason': 'workspace_source_root_mismatch',
                            'workspace_source_root': str(source),
                            'frozen_source_root': str(frozen),
                        })
                        return None
                    return source

                if frozen is not None:
                    return frozen
                resolved = _snapshot_run_root()
                if resolved is None:
                    contract_mismatches.append({
                        'step_id': step['id'],
                        'step_key': step['step_key'],
                        'reason': 'missing_source_root',
                    })
                return resolved

            def _snapshot_ancestors(step_id: str) -> set[str]:
                result: set[str] = set()
                pending = list(steps_by_id[step_id].get('dependencies') or [])
                while pending:
                    dep_id = pending.pop()
                    if dep_id in result:
                        continue
                    result.add(dep_id)
                    dep_step = steps_by_id.get(dep_id)
                    if dep_step is not None:
                        pending.extend(dep_step.get('dependencies') or [])
                return result

            roots: dict[str, Path | None] = {step['id']: _snapshot_source_root(step) for step in steps}
            ancestors_map: dict[str, set[str]] = {step['id']: _snapshot_ancestors(step['id']) for step in steps}
            scopes_map: dict[str, list[str] | None] = {}

            for step in steps:
                root = roots[step['id']]
                owner_paths = file_ownership.get(step['owner']) if isinstance(file_ownership, dict) else None
                if (
                    is_integration_step(step)
                    or root is None
                    or not isinstance(owner_paths, list)
                    or not owner_paths
                    or any(not isinstance(p, str) or not p.strip() for p in owner_paths)
                ):
                    scopes_map[step['id']] = None
                    continue
                try:
                    scopes_map[step['id']] = ownership_scopes(root, owner_paths)
                except (OSError, ValueError) as exc:
                    scopes_map[step['id']] = None
                    contract_mismatches.append({
                        'step_id': step['id'],
                        'step_key': step['step_key'],
                        'owner': step['owner'],
                        'reason': 'invalid_ownership_scope',
                        'detail': str(exc),
                    })

            for index, step in enumerate(steps):
                for other in steps[index + 1:]:
                    root, other_root = roots[step['id']], roots[other['id']]
                    if root is None or other_root is None:
                        continue
                    if root != other_root:
                        conflicts.append({'step_id': step['id'], 'other_step_id': other['id'],
                                          'paths': [str(root), str(other_root)], 'reason': 'different_source_roots'})
                        continue
                    if other['id'] in ancestors_map[step['id']] or step['id'] in ancestors_map[other['id']]:
                        continue
                    left_scopes = scopes_map[step['id']]
                    right_scopes = scopes_map[other['id']]
                    if left_scopes is None or right_scopes is None:
                        continue
                    conflict = overlap(left_scopes, right_scopes)
                    if conflict:
                        conflicts.append({'step_id': step['id'], 'other_step_id': other['id'], 'paths': list(conflict)})

        ready = (
            bool(steps)
            and packet is not None
            and not uncovered
            and not conflicts
            and not contract_mismatches
            and not stale_steps
        )
        return {
            'ready': ready,
            'uncovered_criteria': uncovered,
            'ownership_conflicts': conflicts,
            'contract_mismatches': contract_mismatches,
            'stale_steps': stale_steps,
        }

    def _handoff_facts(self, run_id: str, *, steps: list[dict] | None = None) -> dict:
        with self.db.read_connection() as conn:
            artifacts = [dict(row) for row in conn.execute('SELECT a.id,a.digest FROM workflow_artifacts a JOIN workflow_steps s ON a.step_id=s.id WHERE s.run_id=? ORDER BY a.id', (run_id,))]
            verifications = [dict(row) for row in conn.execute('SELECT v.id,v.artifact_id,v.request_digest FROM verification_records v JOIN workflow_steps s ON v.step_id=s.id WHERE s.run_id=? ORDER BY v.id', (run_id,))]
            inbox = [dict(row) for row in conn.execute("SELECT id,status FROM inbox_messages WHERE run_id=? AND kind!='notice' AND status IN ('pending','accepted') ORDER BY id", (run_id,))]
            actions = [dict(row) for row in conn.execute(f"""SELECT n.action_id,n.status,n.revision,n.source_digest FROM native_actions n
                LEFT JOIN inbox_messages m ON n.source_type='inbox' AND m.id=n.source_id
                WHERE n.run_id=? AND n.status NOT IN ('confirmed','cancelled') AND (m.kind IS NULL OR m.kind!='notice')
                AND NOT ({ACKED_NATIVE_FAILURE_SQL})
                ORDER BY n.action_id""", (run_id,))]
        packet = self.db.get_task_packet(run_id)
        step_rows = self._steps_light(run_id) if steps is None else steps
        return {'packet_id': packet['id'] if packet else None,
            'steps': [{**{key: s[key] for key in ('id', 'packet_version', 'contract_revision', 'attempt', 'owner_agent_id', 'verifier_agent_id')},
                'state': 'accepted' if s['state'] in {'handoff', 'done'} else s['state'],
                'native_states': {agent: observation['state'] for agent, observation in s['checkpoint'].get('native_observations', {}).items()}}
                for s in step_rows],
            'bindings': [{'name': w['name'], 'agent_id': w['agent_id'], 'status': w['status']} for w in self.db.list_workers(run_id=run_id)],
            'artifacts': artifacts, 'verifications': verifications, 'inbox': inbox,
            'controls': [{'id': c['id'], 'status': c['status']} for c in self.db.list_worker_controls(run_id) if c['status'] == 'pending'],
            'native_actions': actions}

    def resume_context(self, run_id: str) -> dict:
        run = self.db.get_run(run_id)
        wf_ver = run['workflow_version'] if run else 0
        steps = self._steps_light(run_id)
        facts = self._handoff_facts(run_id, steps=steps)
        workers = {worker['name']: worker for worker in self.db.list_workers(run_id=run_id)}
        binding_issues = []
        for step in steps:
            for role in ('verifier',) if is_integration_step(step) else ('owner', 'verifier'):
                worker = workers.get(step[role])
                expected_aid = step[role + '_agent_id']
                if wf_ver == 5 and expected_aid == '':
                    if not worker or worker['agent_id'] is not None or worker['status'] in {'stopped', 'killed'}:
                        binding_issues.append({'step_id': step['id'], 'agent_id': expected_aid,
                            'role': role, 'decision_required': True})
                    continue
                observation = step['checkpoint'].get('native_observations', {}).get(expected_aid)
                if (not worker or worker['agent_id'] != expected_aid or worker['status'] in {'stopped', 'killed'}
                        or observation and observation['state'] == 'ended'):
                    binding_issues.append({'step_id': step['id'], 'agent_id': expected_aid,
                        'role': role, 'decision_required': True})
        return {'facts_digest': digest(facts), 'frozen_packet_id': facts['packet_id'],
            'binding_issues': binding_issues,
            'milestones': [{'step_id': s['id'], 'step_key': s['step_key'], 'state': s['state'],
                'owner_agent_id': s['owner_agent_id'], 'verifier_agent_id': s['verifier_agent_id'],
                'attempt': s['attempt']} for s in steps],
            'artifact_refs': facts['artifacts'], 'verification_refs': facts['verifications'],
            'unresolved': {key: facts[key] for key in ('inbox', 'controls', 'native_actions')},
            'handoffs': [{'step_id': s['id'], 'digest': s['checkpoint']['handoff']['digest'],
                'recipient_agent_id': s['checkpoint']['handoff']['pack']['recipient_agent_id'],
                'current': s['checkpoint']['handoff']['pack']['facts_digest'] == digest(facts),
                'acknowledged': s['checkpoint'].get('handoff_ack', {}).get('digest') == s['checkpoint']['handoff']['digest']}
                for s in steps if 'pack' in s['checkpoint'].get('handoff', {})],
            'lifecycle_authority': 'original_root_coordinator',
            'forbidden_actions': ['replace_original_bindings', 'replay_uncertain_native_actions', 'resume_stopped_members']}

    def _run(self, run_id: str, *, active: bool = True) -> dict:
        run = self.db.get_run(run_id)
        if run is None:
            raise NotFoundError(f'Run not found: {run_id}')
        if run['workflow_version'] == 0:
            raise WorkflowConflictError('Legacy run has no structured workflow; create a new continuation run')
        if run['workflow_version'] not in {1, 2, 3, 4, 5}:
            raise WorkflowConflictError('Unsupported workflow version')
        if active and run['status'] != 'active':
            raise WorkflowConflictError('Workflow run is not active')
        return run

    def get_step(self, step_id: str) -> dict:
        with self.db.read_connection() as conn:
            row = conn.execute('SELECT * FROM workflow_steps WHERE id=?', (step_id,)).fetchone()
        if row is None:
            raise NotFoundError(f'Workflow step not found: {step_id}')
        return self._decode(row)

    def _worker(self, run_id: str, name: str) -> dict:
        worker = self.db.get_worker_by_name(run_id, name)
        if worker is None:
            raise NotFoundError(f'Worker not found: {name}')
        if not worker['agent_id']:
            raise WorkflowConflictError(f'Worker {name} has no actual native agent binding')
        return worker

    def _require_no_fenced_spawn(self, run_id: str, *worker_names: str) -> None:
        names = tuple({n for n in worker_names if n})
        if not names:
            return
        placeholders = ','.join('?' for _ in names)
        with self.db.read_connection() as conn:
            fenced = conn.execute(
                f"SELECT action_id, status FROM native_actions WHERE run_id=? AND recipient IN ({placeholders}) "
                "AND action_type='spawn_agent' AND status IN ('claimed','invoking','needs_reconciliation') LIMIT 1",
                (run_id, *names),
            ).fetchone()
        if fenced is not None:
            raise WorkflowConflictError(
                f"Step is fenced by in-flight/uncertain spawn_agent ({fenced['action_id']}: {fenced['status']}); reconcile first"
            )

    def _bindings(
        self,
        step: dict,
        *,
        dispatch: bool = False,
        allow_pre_spawn_owner: bool = False,
        allow_lazy_verifier: bool = False,
    ) -> None:
        run = self.db.get_run(step['run_id'])
        wf_ver = run['workflow_version'] if run else 0
        if is_integration_step(step):
            self._integration_bindings(step, dispatch=dispatch, allow_lazy_verifier=allow_lazy_verifier)
            return
        if wf_ver != 5:
            owner = self._worker(step['run_id'], step['owner'])
            verifier = self._worker(step['run_id'], step['verifier'])
            if owner['agent_id'] != step['owner_agent_id'] or verifier['agent_id'] != step['verifier_agent_id']:
                raise WorkflowConflictError('Workflow owner/verifier binding changed; explicitly revise the step')
            if owner['agent_id'] == verifier['agent_id'] or owner['name'] == verifier['name']:
                raise WorkflowConflictError('Author and verifier must be different native agents')
            if dispatch and (owner['status'] in {'stopped', 'killed'} or verifier['status'] in {'stopped', 'killed'}):
                raise WorkflowConflictError('A paused or terminated worker cannot be dispatched automatically')
            if any(x['status'] == 'pending' for x in self.db.list_worker_controls(step['run_id'])):
                raise WorkflowConflictError('Acknowledge pending controls before workflow progress')
            return

        owner = self.db.get_worker_by_name(step['run_id'], step['owner'])
        if owner is None:
            raise NotFoundError(f"Worker not found: {step['owner']}")
        verifier = self.db.get_worker_by_name(step['run_id'], step['verifier'])
        if verifier is None:
            raise NotFoundError(f"Worker not found: {step['verifier']}")
        if owner['name'] == verifier['name']:
            raise WorkflowConflictError('Author and verifier must be different native agents')
        with self.db.read_connection() as conn:
            fenced = conn.execute(
                "SELECT action_id FROM native_actions WHERE run_id=? AND recipient IN (?,?) AND status='needs_reconciliation' LIMIT 1",
                (step['run_id'], step['owner'], step['verifier']),
            ).fetchone()
        if fenced is not None:
            raise WorkflowConflictError(
                f"Step requires native reconciliation ({fenced['action_id']}) before workflow progress"
            )

        if allow_pre_spawn_owner and not step['owner_agent_id']:
            self._require_no_fenced_spawn(step['run_id'], step['owner'])
            if owner['agent_id'] is not None or not owner.get('pending_agent_path'):
                raise WorkflowConflictError(
                    f"Worker {step['owner']} requires a native agent binding or pre-spawn task_name"
                )
            expected_owner_path = step['checkpoint'].get('pending_owner_path')
            if expected_owner_path and expected_owner_path != owner['pending_agent_path']:
                raise WorkflowConflictError('Workflow owner pre-spawn path changed; explicitly revise the step')
        else:
            if not owner['agent_id'] or not step['owner_agent_id']:
                raise WorkflowConflictError(f"Worker {step['owner']} has no actual native agent binding")
            if owner['agent_id'] != step['owner_agent_id']:
                raise WorkflowConflictError('Workflow owner/verifier binding changed; explicitly revise the step')

        if allow_lazy_verifier and not step['verifier_agent_id']:
            if verifier['agent_id'] is not None:
                raise WorkflowConflictError('Workflow owner/verifier binding changed; explicitly revise the step')
        else:
            if not verifier['agent_id'] or not step['verifier_agent_id']:
                raise WorkflowConflictError(f"Worker {step['verifier']} has no actual native agent binding")
            if verifier['agent_id'] != step['verifier_agent_id']:
                raise WorkflowConflictError('Workflow owner/verifier binding changed; explicitly revise the step')

        owner_anchor = owner['agent_id'] or owner.get('pending_agent_path')
        verifier_anchor = verifier['agent_id'] or verifier.get('pending_agent_path')
        if owner_anchor and verifier_anchor and owner_anchor == verifier_anchor:
            raise WorkflowConflictError('Author and verifier must be different native agents')

        if dispatch and (owner['status'] in {'stopped', 'killed'} or verifier['status'] in {'stopped', 'killed'}):
            raise WorkflowConflictError('A paused or terminated worker cannot be dispatched automatically')
        if any(x['status'] == 'pending' for x in self.db.list_worker_controls(step['run_id'])):
            raise WorkflowConflictError('Acknowledge pending controls before workflow progress')

    def _integration_bindings(self, step: dict, *, dispatch: bool = False, allow_lazy_verifier: bool = False) -> None:
        """The final integration step has no author: only its independent verifier binding is checked."""
        verifier = self.db.get_worker_by_name(step['run_id'], step['verifier'])
        if verifier is None:
            raise NotFoundError(f"Worker not found: {step['verifier']}")
        with self.db.read_connection() as conn:
            fenced = conn.execute(
                "SELECT action_id FROM native_actions WHERE run_id=? AND recipient=? AND status='needs_reconciliation' LIMIT 1",
                (step['run_id'], step['verifier']),
            ).fetchone()
        if fenced is not None:
            raise WorkflowConflictError(
                f"Step requires native reconciliation ({fenced['action_id']}) before workflow progress"
            )
        if allow_lazy_verifier and not step['verifier_agent_id']:
            if verifier['agent_id'] is not None:
                raise WorkflowConflictError('Workflow owner/verifier binding changed; explicitly revise the step')
        else:
            if not verifier['agent_id'] or not step['verifier_agent_id']:
                raise WorkflowConflictError(f"Worker {step['verifier']} has no actual native agent binding")
            if verifier['agent_id'] != step['verifier_agent_id']:
                raise WorkflowConflictError('Workflow owner/verifier binding changed; explicitly revise the step')
        if dispatch and verifier['status'] in {'stopped', 'killed'}:
            raise WorkflowConflictError('A paused or terminated worker cannot be dispatched automatically')
        if any(x['status'] == 'pending' for x in self.db.list_worker_controls(step['run_id'])):
            raise WorkflowConflictError('Acknowledge pending controls before workflow progress')

    def _packet(self, step: dict) -> dict:
        packet = self.db.get_task_packet(step['run_id'])
        if packet is None or packet['version'] != step['packet_version']:
            raise WorkflowConflictError('Task packet changed; revise and reverify the step')
        if not set(step['criteria']) <= set(self._criteria(packet['acceptance_criteria'])):
            raise WorkflowConflictError('Step criteria no longer match the task packet')
        return packet

    @staticmethod
    def _criteria(criteria: Any) -> list[str]:
        if not isinstance(criteria, list) or not criteria or any(not isinstance(x, str) or not x.strip() for x in criteria):
            raise ValueError('Acceptance criteria must be a nonempty list of strings')
        if len(set(criteria)) != len(criteria):
            raise ValueError('Acceptance criteria must be unique')
        return criteria

    @staticmethod
    def _owned_paths(packet: dict, owner: str) -> list[str]:
        ownership = packet['file_ownership']
        paths = ownership.get(owner) if isinstance(ownership, dict) else None
        if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not p.strip() for p in paths):
            raise ValueError('Freeze a nonempty file ownership scope for the author before capturing a delivery')
        result = []
        for raw in paths:
            path = Path(raw)
            if path.is_absolute() or '..' in path.parts:
                raise ValueError('File ownership scope must stay inside the project')
            # Glob ownership requires its containing directory, including later additions.
            prefix = []
            for part in path.parts:
                if any(c in part for c in '*?['):
                    break
                prefix.append(part)
            result.append(Path(*prefix).as_posix() if prefix else '.')
        return sorted(set(result))

    @staticmethod
    def _covers(required: list[str], paths: list[str] | None) -> bool:
        if paths is None:
            return True
        scopes = [Path(p).as_posix() for p in paths]
        return all(any(need == scope or need.startswith(scope + '/') for scope in scopes) for need in required)

    def _candidate_for_integration(self, step: dict) -> dict:
        with self.db.read_connection() as conn:
            row = conn.execute('''SELECT a.* FROM workflow_artifacts a JOIN verification_records v ON a.id=v.artifact_id
                WHERE a.step_id=? AND a.scope='candidate' AND a.packet_version=? AND a.attempt=?
                AND a.contract_revision=? AND v.verdict='PASS' AND v.verifier_agent_id=? ORDER BY v.created_at DESC LIMIT 1''',
                (step['id'], step['packet_version'], step['attempt'], step['contract_revision'], step['verifier_agent_id'])).fetchone()
        if row is None:
            raise WorkflowConflictError('Integrated verification requires a matching approved candidate')
        return self._decode(row)

    def _required_capture_scope(self, step: dict, scope: str) -> list[str]:
        if is_integration_step(step):
            self._packet(step)
            return ['.']
        packet = self._packet(step)
        required = self._owned_paths(packet, step['owner'])
        if scope == 'integrated':
            candidate = self._candidate_for_integration(step)['descriptor']
            if candidate['paths'] is None:
                if step['workspace_id'] and self._run_final(step):
                    # The merge is proven to stay inside ownership, so the step's own integrated scope is its
                    # owned paths; the run-level final integration gate covers the whole tree.
                    return required
                return ['.']
            required.extend(candidate['paths'])
            required.extend(candidate['manifest'])
        return sorted(set(required))

    def _run_final(self, step: dict) -> bool:
        run = self.db.get_run(step['run_id'])
        return bool(run) and run['workflow_version'] == 5 and run_integration_gate(run) == 'run_final'

    def default_capture_paths(self, step: dict, scope: str, paths: list[str] | None) -> list[str] | None:
        """run_final workspace steps capture their integrated scope as their owned paths unless told otherwise."""
        if (paths is not None or scope != 'integrated' or not step['workspace_id'] or is_integration_step(step)
                or not self._run_final(step)):
            return paths
        required = self._required_capture_scope(step, 'integrated')
        return None if '.' in required else required

    def _log(self, step: dict, action: str, detail: str = '') -> None:
        self.db.insert_board_message(step['run_id'], sender='workflow', channel='workflow',
                                     summary=f'{step["step_key"]}: {action}',
                                     body_md=detail or f'State {step["state"]}; attempt {step["attempt"]}; revision {step["revision"]}')

    def step_save(self, run_id: str, step_key: str, owner: str, verifier: str,
                  workspace_id: str | None = None, dependencies: list[str] | None = None,
                  kind: str = 'task', step_id: str | None = None, expected_revision: int | None = None,
                  handoff_required: bool | None = None, criteria: list[str] | None = None,
                  complexity: str = 'normal', execution_kind: str = 'native') -> dict:
        if not all(isinstance(v, str) and v.strip() for v in (run_id, step_key, owner, verifier)):
            raise ValueError('Workflow identifiers must be nonempty strings')
        if owner == verifier:
            raise ValueError('Author and verifier must be different workers')
        if kind not in {'task', 'milestone'} or (handoff_required is not None and type(handoff_required) is not bool):
            raise ValueError('Invalid workflow kind or handoff flag')
        if complexity not in {'normal', 'high'}:
            raise ValueError('Complexity must be normal or high')
        if execution_kind not in EXECUTION_KINDS:
            raise ValueError('execution_kind must be native or coordinator_local')
        dependencies = [] if dependencies is None else dependencies
        if not isinstance(dependencies, list) or any(not isinstance(x, str) for x in dependencies) or len(set(dependencies)) != len(dependencies):
            raise ValueError('Dependencies must be unique step IDs')
        with self.db.transaction() as conn:
            run = self._run(run_id)
            if execution_kind == 'coordinator_local' and (run['workflow_version'] not in {4, 5} or run['mode'] != 'boost' or workspace_id is not None):
                raise WorkflowConflictError('Coordinator-local execution requires workflow4/5 Boost without a workspace')
            packet = self.db.get_task_packet(run_id)
            if packet is None:
                raise WorkflowConflictError('Freeze a task packet before creating workflow steps')
            packet_criteria = self._criteria(packet['acceptance_criteria'])
            criteria = self._criteria(criteria if criteria is not None else packet_criteria)
            if not set(criteria) <= set(packet_criteria):
                raise ValueError('Step criteria must come from the frozen task packet')
            self._owned_paths(packet, owner)
            old = self.get_step(step_id) if step_id else None
            if old is not None and is_integration_step(old):
                raise WorkflowConflictError(
                    'The final integration step is managed by request_final_verify and cannot be saved directly')
            if old is None and step_key == FINAL_INTEGRATION_KEY and run['workflow_version'] == 5:
                raise ValueError(f'step_key {FINAL_INTEGRATION_KEY!r} is reserved for the final integration step')
            if run['workflow_version'] == 5:
                self._require_no_fenced_spawn(run_id, owner, verifier)
                author = self.db.get_worker_by_name(run_id, owner)
                if author is None:
                    raise NotFoundError(f'Worker not found: {owner}')
                gate = self.db.get_worker_by_name(run_id, verifier)
                if gate is None:
                    raise NotFoundError(f'Worker not found: {verifier}')
                if execution_kind == 'coordinator_local':
                    if not author['agent_id']:
                        raise WorkflowConflictError(f'Worker {owner} has no actual native agent binding')
                elif not author['agent_id'] and not author.get('pending_agent_path'):
                    raise WorkflowConflictError(f'Worker {owner} requires an agent_id or pre-spawn task_name')
                author_anchor = author['agent_id'] or author.get('pending_agent_path')
                gate_anchor = gate['agent_id'] or gate.get('pending_agent_path')
                if author_anchor and gate_anchor and author_anchor == gate_anchor:
                    raise ValueError('Author and verifier must be different native agents')
                author_aid = author['agent_id'] or ''
                gate_aid = gate['agent_id'] or ''
                for peer in self._steps(run_id):
                    if old and peer['id'] == old['id']:
                        continue
                    frozen_v = peer['checkpoint'].get('frozen_verifier_binding')
                    if frozen_v and frozen_v.get('verifier') == verifier and gate_aid != frozen_v.get('verifier_agent_id'):
                        raise WorkflowConflictError('Executed work must retain its original author and verifier bindings')
            else:
                author = self._worker(run_id, owner)
                gate = self._worker(run_id, verifier)
                if author['agent_id'] == gate['agent_id']:
                    raise ValueError('Author and verifier must be different native agents')
                author_aid = author['agent_id']
                gate_aid = gate['agent_id']
            workspace = None
            if workspace_id:
                workspace = self.db.get_workspace(workspace_id)
                if workspace is None or workspace['run_id'] != run_id or workspace['worker_name'] != owner:
                    raise ValueError('Workspace must belong to this run and author')
            if old and (old['run_id'] != run_id or old['step_key'] != step_key):
                raise ValueError('Cannot move or rename an existing workflow step')
            if old and old['revision'] != expected_revision:
                raise WorkflowConflictError('Workflow revision conflict')
            executed = bool(old and 'original_bindings' in old['checkpoint'])
            if run['workflow_version'] in {4, 5}:
                source_root = self._source_root(old) if executed else self.workspaces.run_source_root(run_id)
                if workspace is not None:
                    self._require_workspace_source(self.workspaces.workspace_source_root(workspace), source_root)
                ownership_scopes(source_root, packet['file_ownership'][owner])
            if old and run['workflow_version'] == 5:
                frozen_v = old['checkpoint'].get('frozen_verifier_binding')
                if frozen_v and (verifier != frozen_v.get('verifier') or gate_aid != frozen_v.get('verifier_agent_id')):
                    raise WorkflowConflictError('Executed work must retain its original author and verifier bindings')
            if old and run['workflow_version'] in {2, 3, 4, 5} and 'original_bindings' in old['checkpoint']:
                orig = old['checkpoint']['original_bindings']
                if run['workflow_version'] == 5:
                    if owner != orig['owner'] or verifier != orig['verifier']:
                        raise WorkflowConflictError('Executed work must retain its original author and verifier bindings')
                    if orig['owner_agent_id'] and author_aid != orig['owner_agent_id']:
                        raise WorkflowConflictError('Executed work must retain its original author and verifier bindings')
                    if orig['verifier_agent_id'] and gate_aid != orig['verifier_agent_id']:
                        raise WorkflowConflictError('Executed work must retain its original author and verifier bindings')
                else:
                    requested = {'owner': owner, 'verifier': verifier,
                                 'owner_agent_id': author_aid, 'verifier_agent_id': gate_aid}
                    if requested != orig:
                        raise WorkflowConflictError('Executed work must retain its original author and verifier bindings')
                if run['workflow_version'] in {4, 5}:
                    if execution_kind != old['checkpoint'].get('execution_kind', 'native'):
                        raise WorkflowConflictError('Executed work must retain its frozen execution_kind')
                    self._revision_boundary(old)
            revising_rework = bool(old and old['state'] == 'rework' and run['workflow_version'] in {4, 5})
            if old and old['state'] in {'integrating', 'reconciliation_required', 'needs_decision', 'rework'} and not revising_rework:
                raise WorkflowConflictError('Resolve the current operation or rework before revising its contract')
            sid = step_id or _id('step')
            for dependency in dependencies:
                parent = self.get_step(dependency)
                if parent['run_id'] != run_id:
                    raise ValueError('Dependencies must belong to the same run')
                if is_integration_step(parent):
                    raise ValueError('A member step cannot depend on final integration')
                seen = set()
                pending = [dependency]
                while pending:
                    current = pending.pop()
                    if current == sid:
                        raise ValueError('Workflow dependency cycle')
                    if current not in seen:
                        seen.add(current)
                        pending.extend(self.get_step(current)['dependencies'])
            now = time.time()
            # Revise explicitly, retaining retry budget and old immutable verification records.
            if handoff_required is None:
                handoff_required = bool(run['mode'] == 'teamwork' and kind == 'milestone')
            values = (kind, owner, verifier, author_aid, gate_aid, workspace_id,
                      packet['version'], _json(dependencies), _json(criteria), int(handoff_required), now)
            if old:
                checkpoint = old['checkpoint']
                checkpoint.pop('challenge', None)
                if run['workflow_version'] in {4, 5}:
                    checkpoint['source_root'] = str(source_root)
                    checkpoint['complexity'] = complexity
                    checkpoint['execution_kind'] = execution_kind
                    checkpoint.pop('admission', None)
                    checkpoint.pop('local_revision_boundary', None)
                    if revising_rework:
                        checkpoint['admission_revision_required'] = True
                if run['workflow_version'] == 5:
                    if not author_aid and author.get('pending_agent_path'):
                        checkpoint['pending_owner_path'] = author['pending_agent_path']
                    else:
                        checkpoint.pop('pending_owner_path', None)
                    if not gate_aid and gate.get('pending_agent_path'):
                        checkpoint['pending_verifier_path'] = gate['pending_agent_path']
                    elif gate_aid:
                        checkpoint.pop('pending_verifier_path', None)
                conn.execute('''UPDATE workflow_steps SET kind=?,owner=?,verifier=?,owner_agent_id=?,verifier_agent_id=?,
                                workspace_id=?,packet_version=?,dependencies_json=?,criteria_json=?,handoff_required=?,updated_at=?,
                                state='planned',checkpoint_json=?,revision=revision+1,contract_revision=contract_revision+1 WHERE id=?''',
                             (*values, self.db.dump_checkpoint(conn, checkpoint), sid))
                if revising_rework:
                    conn.execute("UPDATE workflow_steps SET state='rework' WHERE id=?", (sid,))
            else:
                conn.execute('''INSERT INTO workflow_steps
                    (id,run_id,step_key,kind,owner,verifier,owner_agent_id,verifier_agent_id,workspace_id,packet_version,
                     dependencies_json,criteria_json,handoff_required,updated_at,created_at,state)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'planned')''', (sid, run_id, step_key, *values, now))
                if run['workflow_version'] in {4, 5}:
                    init_cp: dict[str, Any] = {
                        'complexity': complexity, 'execution_kind': execution_kind, 'source_root': str(source_root),
                    }
                    if run['workflow_version'] == 5:
                        if not author_aid and author.get('pending_agent_path'):
                            init_cp['pending_owner_path'] = author['pending_agent_path']
                        if not gate_aid and gate.get('pending_agent_path'):
                            init_cp['pending_verifier_path'] = gate['pending_agent_path']
                        if gate_aid:
                            init_cp['frozen_verifier_binding'] = {'verifier': verifier, 'verifier_agent_id': gate_aid}
                    conn.execute('UPDATE workflow_steps SET checkpoint_json=? WHERE id=?',
                                 (self.db.dump_checkpoint(conn, init_cp), sid))
            step = self.get_step(sid)
            self._log(step, 'saved')
            return step

    def _set(self, step: dict, state: str, checkpoint: dict | None = None, attempt: int | None = None) -> dict:
        with self.db.transaction() as conn:
            checkpoint = step['checkpoint'] if checkpoint is None else checkpoint
            if state != step['state'] and self.db.get_run(step['run_id'])['workflow_version'] in {4, 5}:
                checkpoint['state_entered_at'] = time.time()
            changed = conn.execute('''UPDATE workflow_steps SET state=?,checkpoint_json=?,attempt=?,
                revision=revision+1,updated_at=? WHERE id=? AND revision=?''',
                (state, self.db.dump_checkpoint(conn, checkpoint),
                 step['attempt'] if attempt is None else attempt, time.time(), step['id'], step['revision']))
            if changed.rowcount != 1:
                raise WorkflowConflictError('Workflow revision conflict')
            updated = self.get_step(step['id'])
            self._log(updated, state)
            return updated

    def step_advance(self, step_id: str, action: str, expected_revision: int,
                     evidence: str | None = None, agent_id: str | None = None,
                     observation: dict | None = None, artifact_id: str | None = None,
                     recipient_agent_id: str | None = None, handoff_digest: str | None = None,
                     next_responsibility: str | None = None, forbidden_actions: list[str] | None = None,
                     decision_seqs: list[int] | None = None) -> dict:
        if action not in STEP_ACTIONS or type(expected_revision) is not int:
            raise ValueError('Invalid workflow action or expected_revision')
        if action in {'handoff', 'ack_handoff'} and any(
                not isinstance(value, str) or not value.strip() for value in (agent_id, evidence)):
            raise ValueError('Handoff sender/recipient binding and evidence must be nonblank strings')
        with self.db.transaction():
            step = self.get_step(step_id)
            run = self._run(step['run_id'])
            if step['revision'] != expected_revision:
                raise WorkflowConflictError('Workflow revision conflict')
            if is_integration_step(step) and action not in INTEGRATION_ACTIONS:
                raise WorkflowConflictError(
                    f'The final integration step only supports {sorted(INTEGRATION_ACTIONS)}; '
                    'use request_final_verify to (re)request its review')
            if action != 'local_revision_boundary':
                self._packet(step)
            allow_pre_spawn = action == 'dispatch' and step['checkpoint'].get('execution_kind', 'native') == 'native'
            allow_lazy_ver = action in {'dispatch', 'accept', 'submit', 'local_revision_boundary', 'observe'}
            self._bindings(
                step,
                dispatch=action in {'dispatch', 'start_rework', 'accept', 'local_revision_boundary'},
                allow_pre_spawn_owner=allow_pre_spawn,
                allow_lazy_verifier=allow_lazy_ver,
            )
            state = step['state']
            checkpoint = step['checkpoint']
            if action == 'local_revision_boundary':
                observation = checkpoint.get('native_observations', {}).get(step['owner_agent_id'])
                packet = self.db.get_task_packet(step['run_id'])
                if (run['workflow_version'] not in {4, 5} or run['mode'] != 'boost' or step['workspace_id'] is not None
                        or checkpoint.get('execution_kind') != 'coordinator_local' or 'original_bindings' not in checkpoint
                        or not step['owner_agent_id'] or agent_id != step['owner_agent_id']
                        or not isinstance(evidence, str) or not evidence.strip()
                        or observation and observation['state'] == 'ended'
                        or not packet or packet['version'] != step['packet_version']
                        or state in {'integrating', 'reconciliation_required', 'needs_decision'}):
                    raise WorkflowConflictError('Local revision boundary requires current original local owner, completed-phase evidence and live binding')
                boundary = {key: step[key] for key in ('packet_version', 'contract_revision', 'attempt')}
                boundary.update(revision=step['revision'] + 1, agent_id=agent_id, evidence=evidence,
                    content_digest=digest(capture_content(self._source_root(step))['manifest']), recorded_at=time.time())
                checkpoint['local_revision_boundary'] = boundary
                checkpoint.setdefault('local_revision_boundaries', []).append(boundary)
                return self._set(step, state, checkpoint)
            if action == 'observe':
                if not isinstance(observation, dict) or set(observation) != {'agent_id', 'state', 'observed_at', 'evidence'}:
                    raise ValueError('Observation requires agent_id/state/observed_at/evidence')
                bound_agents = {aid for aid in (step['owner_agent_id'], step['verifier_agent_id']) if aid}
                if observation['agent_id'] not in bound_agents:
                    raise WorkflowConflictError('Observation agent binding does not match this step')
                if observation['state'] not in {'running', 'idle', 'interrupted', 'ended'} or not isinstance(observation['evidence'], str) or not observation['evidence'].strip():
                    raise ValueError('Invalid native observation state/evidence')
                at = observation['observed_at']
                if type(at) not in (float, int) or not math.isfinite(at) or at <= 0 or at > time.time() + 5:
                    raise ValueError('Invalid native observation timestamp')
                checkpoint['native_observation'] = observation
                if run['workflow_version'] in {4, 5}:
                    previous = checkpoint.get('native_observations', {}).get(observation['agent_id'])
                    if previous and observation['observed_at'] <= previous['observed_at']:
                        raise WorkflowConflictError('Native observation must be newer than the previous observation')
                    checkpoint.setdefault('native_observations', {})[observation['agent_id']] = observation
                return self._set(step, state, checkpoint)
            if run['workflow_version'] in {4, 5} and action in {'dispatch', 'accept', 'start_rework'}:
                local = checkpoint.get('execution_kind', 'native') == 'coordinator_local'
                if local and action in {'dispatch', 'start_rework'}:
                    owner_observation = checkpoint.get('native_observations', {}).get(step['owner_agent_id'])
                    if (not step['owner_agent_id'] or agent_id != step['owner_agent_id']
                            or not isinstance(evidence, str) or not evidence.strip()
                            or owner_observation and owner_observation['state'] == 'ended'):
                        raise WorkflowConflictError('Coordinator-local boundary requires original identity and completed-phase evidence; ended identity needs decision')
                    checkpoint.setdefault('coordinator_local_boundaries', []).append({
                        'action': action, 'agent_id': agent_id, 'evidence': evidence,
                        'attempt': step['attempt'] + int(action == 'start_rework'), 'recorded_at': time.time()})
                self._admit(step, first=action == 'dispatch' or (action == 'start_rework' and checkpoint.get('admission_revision_required', False)))
                checkpoint.pop('admission_revision_required', None)
                if action == 'start_rework' and not local:
                    self._quiescent(step, checkpoint['last_failure_at'])
            elif action == 'dispatch' or (run['workflow_version'] in {2, 3} and action in {'accept', 'start_rework'}):
                for dependency in step['dependencies']:
                    parent = self.get_step(dependency)
                    if parent['state'] != 'done':
                        raise WorkflowConflictError('A dependency is not complete')
                    self._valid_verification(parent, 'integrated')
            if action == 'dispatch' and state == 'planned':
                if run['workflow_version'] in {2, 3, 4, 5}:
                    checkpoint.setdefault('original_bindings', {key: step[key] for key in
                        ('owner', 'verifier', 'owner_agent_id', 'verifier_agent_id')})
                if run['workflow_version'] in {4, 5}:
                    checkpoint['owner_last_dispatch_at'] = time.time()
                return self._set(step, 'dispatched', checkpoint)
            if action == 'accept' and state == 'dispatched':
                return self._set(step, 'implementing')
            if action == 'submit' and state == 'implementing':
                checkpoint.pop('challenge', None)
                return self._set(step, 'candidate_review', checkpoint)
            if action == 'challenge' and state == 'candidate_review':
                if not step['verifier_agent_id'] or agent_id != step['verifier_agent_id'] or not isinstance(evidence, str) or not evidence.strip():
                    raise WorkflowConflictError('Independent verifier challenge evidence and binding required')
                challenge = {'agent_id': agent_id, 'evidence': evidence, 'attempt': step['attempt']}
                if run['workflow_version'] in {2, 3, 4, 5}:
                    if not isinstance(artifact_id, str) or not artifact_id.strip():
                        raise WorkflowConflictError('Challenge requires an exact candidate artifact_id')
                    artifact = self._artifact(artifact_id)
                    if (artifact['step_id'] != step_id or artifact['scope'] != 'candidate'
                            or any(artifact[key] != step[key] for key in
                                   ('packet_version', 'attempt', 'contract_revision'))
                            or not self._artifact_current(artifact)):
                        raise WorkflowConflictError('Challenge artifact is not the current candidate delivery')
                    challenge.update({key: step[key] for key in ('packet_version', 'contract_revision')})
                    challenge['artifact_id'] = artifact_id
                checkpoint['challenge'] = challenge
                return self._set(step, state, checkpoint)
            if action == 'start_rework' and state == 'rework' and step['attempt'] < MAX_REWORKS:
                checkpoint.pop('challenge', None)
                checkpoint.pop('handoff', None)
                if run['workflow_version'] in {4, 5}:
                    checkpoint['owner_last_dispatch_at'] = time.time()
                return self._set(step, 'implementing', checkpoint, step['attempt'] + 1)
            if action == 'begin_integrated_review' and state == 'ready_to_merge' and not step['workspace_id']:
                try:
                    candidate = self._valid_verification(step, 'candidate')
                except StaleVerificationEvidence:
                    if run['workflow_version'] != 5:
                        raise
                    checkpoint.pop('integrated_reuse', None)
                    return self._set(step, 'integrated_review', checkpoint)
                if run['workflow_version'] == 5:
                    reuse = self._integrated_reuse_basis(step, candidate)
                    if reuse is not None:
                        checkpoint['integrated_reuse'] = reuse
                        checkpoint.setdefault('integrated_reuse_history', []).append(reuse)
                        return self._set(step, 'integrated_review', checkpoint)
                return self._set(step, 'integrated_review')
            if action == 'complete' and state == 'integrated_review':
                self._valid_verification(step, 'integrated')
                if run['workflow_version'] in {4, 5}:
                    checkpoint['completion_at'] = time.time()
                return self._set(step, 'handoff' if step['handoff_required'] else 'done', checkpoint)
            if action == 'reverify' and state == 'done':
                checkpoint.pop('integrated_reuse', None)
                # A fresh capture is required even when an earlier integrated PASS is byte-identical.
                checkpoint['integrated_generation'] = checkpoint.get('integrated_generation', 0) + 1
                return self._set(step, 'integrated_review', checkpoint)
            if action == 'handoff' and state == 'handoff':
                if run['workflow_version'] in {2, 3, 4, 5}:
                    if (not isinstance(recipient_agent_id, str) or not recipient_agent_id.strip()
                            or recipient_agent_id == agent_id):
                        raise WorkflowConflictError('Handoff requires a distinct intended recipient_agent_id')
                    self._valid_verification(step, 'integrated')
                if run['workflow_version'] in {4, 5}:
                    if not isinstance(next_responsibility, str) or not next_responsibility.strip():
                        raise ValueError('Handoff requires next_responsibility')
                    if not isinstance(forbidden_actions, list) or any(not isinstance(x, str) or not x.strip() for x in forbidden_actions):
                        raise ValueError('Handoff requires forbidden_actions strings')
                    if not isinstance(decision_seqs, list) or any(type(x) is not int or x <= 0 for x in decision_seqs):
                        raise ValueError('Handoff requires decision_seqs')
                    for seq in decision_seqs:
                        message = self.db.get_board_message(seq)
                        if not message or message['run_id'] != step['run_id']:
                            raise ValueError('Handoff decision seq belongs to another run')
                    facts = self._handoff_facts(step['run_id'])
                    pack = {'step_id': step_id, 'sender_agent_id': agent_id,
                        'recipient_agent_id': recipient_agent_id, 'frozen_requirements': self._packet(step),
                        'milestone': step['step_key'], 'facts': facts, 'facts_digest': digest(facts),
                        'decision_seqs': decision_seqs, 'next_responsibility': next_responsibility,
                        'forbidden_actions': forbidden_actions, 'evidence_ref': evidence}
                    handoff = {'pack': pack, 'digest': digest(pack)}
                    checkpoint['handoff'] = handoff
                    checkpoint.setdefault('handoff_history', []).append(handoff)
                    checkpoint.pop('handoff_ack', None)
                    return self._set(step, state, checkpoint)
                checkpoint['handoff'] = {'sender_agent_id': agent_id, 'evidence': evidence,
                                          'packet_version': step['packet_version']}
                if run['workflow_version'] in {2, 3, 4, 5}:
                    checkpoint['handoff'].update({'recipient_agent_id': recipient_agent_id,
                        'attempt': step['attempt'], 'contract_revision': step['contract_revision']})
                return self._set(step, state, checkpoint)
            if action == 'ack_handoff' and state == 'handoff':
                handoff = checkpoint.get('handoff')
                if run['workflow_version'] in {4, 5}:
                    if (not handoff or handoff_digest != handoff['digest'] or digest(handoff['pack']) != handoff_digest
                            or agent_id != handoff['pack']['recipient_agent_id']
                            or handoff['pack']['facts_digest'] != digest(self._handoff_facts(step['run_id']))):
                        raise WorkflowConflictError('Handoff digest, intended recipient or current facts changed')
                    self._valid_verification(step, 'integrated')
                    checkpoint['handoff_ack'] = {'digest': handoff_digest, 'agent_id': agent_id, 'evidence': evidence}
                    checkpoint.setdefault('handoff_ack_history', []).append(checkpoint['handoff_ack'])
                    return self._set(step, 'done', checkpoint)
                if not handoff or agent_id == handoff['sender_agent_id']:
                    raise WorkflowConflictError('Handoff requires confirmation by a different actual coordinator')
                if run['workflow_version'] in {2, 3, 4, 5} and (
                        agent_id != handoff['recipient_agent_id'] or any(
                            handoff[key] != step[key] for key in ('packet_version', 'attempt', 'contract_revision'))):
                    raise WorkflowConflictError('Handoff ACK does not match the intended recipient/current delivery')
                self._valid_verification(step, 'integrated')
                checkpoint['handoff']['recipient_agent_id'] = agent_id
                checkpoint['handoff']['receipt'] = evidence
                return self._set(step, 'done', checkpoint)
            if action == 'reconcile':
                raise WorkflowConflictError('Use explicit workspace merge reconciliation against actual target content; no state-only success')
            raise WorkflowConflictError(f'Action {action} is not permitted from {state}')

    def verification_target(self, step: dict, scope: str) -> tuple[Path, dict | None]:
        source = self._source_root(step)
        if scope == 'candidate' and step['workspace_id']:
            workspace = self.db.get_workspace(step['workspace_id'])
            return Path(workspace['path']), workspace
        return source, None

    def capture(self, step_id: str, scope: str = 'candidate', paths: list[str] | None = None,
                verification_commands: list[dict] | None = None, env_profile: str = 'none',
                max_parallel: int | None = None) -> dict:
        if scope not in {'candidate', 'integrated'}:
            raise ValueError('Artifact scope must be candidate or integrated')
        if env_profile not in ENV_PROFILES:
            raise ValueError(f'Invalid env_profile {env_profile!r}; expected one of {sorted(ENV_PROFILES)}')
        if max_parallel is not None and (type(max_parallel) is not int or max_parallel < 1):
            raise ValueError('max_parallel must be a positive integer')
        resolved_commands: list[dict] | None = None
        if verification_commands is not None:
            if not isinstance(verification_commands, list):
                raise ValueError('commands must be nonempty')
            profile_keys = ENV_PROFILES[env_profile]
            resolved_commands = []
            for cmd in verification_commands:
                if not isinstance(cmd, dict):
                    resolved_commands.append(cmd)
                    continue
                cmd_copy = dict(cmd)
                if profile_keys:
                    raw_keys = cmd_copy.get('env_keys')
                    if raw_keys is None:
                        raw_keys = []
                    if isinstance(raw_keys, list):
                        cmd_copy['env_keys'] = list(dict.fromkeys([*raw_keys, *profile_keys]))
                resolved_commands.append(cmd_copy)
        with self.db.transaction() as conn:
            step = self.get_step(step_id)
            run = self._run(step['run_id'])
            self._packet(step)
            self._bindings(step)
            paths = self.default_capture_paths(step, scope, paths)
            root, ws = self.verification_target(step, scope)
            mode, baseline = 'snapshot', {}
            if ws is not None:
                mode, baseline = ws['mode'], ws['snapshot_manifest'].get('files', {})
                # A merge may affect any source path, so its candidate gate covers the full source scan.
                if paths is not None:
                    raise ValueError('Workspace candidates capture the complete workspace, not a partial scope')
            identity = _id('artifact')
            if run['workflow_version'] in {3, 4, 5}:
                if resolved_commands is None:
                    raise ValueError('workflow3 requires verification_commands')
                from orchestrator.verify_runner import validate_manifest, validate_evidence_path
                if paths is not None and (not isinstance(paths, list) or not paths or any(
                        not isinstance(path, str) or not path.strip() for path in paths)):
                    raise ValueError('Artifact scope paths must be a nonempty list of relative paths')
                manifest_path = self.db.db_path.parent / 'verification-manifests' / (identity + '.json')
                validate_evidence_path(manifest_path.resolve(), {'root': str(root), 'paths': paths})
            elif resolved_commands is not None or env_profile != 'none' or max_parallel is not None:
                raise ValueError('verification_commands requires workflow3')
            descriptor = capture_content(root, paths=paths, mode=mode, baseline=baseline)
            required = self._required_capture_scope(step, scope)
            if not self._covers(required, descriptor['paths']):
                raise WorkflowConflictError('Artifact scope does not cover the frozen author/candidate scope')
            if run['workflow_version'] in {3, 4, 5}:
                manifest = {'schema_version': 1, 'evidence_level': 'local_collector_v1',
                    'run_id': run['id'], 'step_id': step_id, 'artifact_id': identity,
                    'scope': scope, 'packet_version': step['packet_version'],
                    'attempt': step['attempt'], 'contract_revision': step['contract_revision'],
                    'verifier': step['verifier'], 'verifier_agent_id': step['verifier_agent_id'],
                    'artifact': dict(descriptor), 'commands': resolved_commands}
                if max_parallel is not None:
                    manifest['max_parallel'] = max_parallel
                validate_manifest(manifest)
                if {criterion for cmd in resolved_commands for criterion in cmd['criteria']} != set(step['criteria']):
                    raise ValueError('verification_commands must cover exactly the step criteria')
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                with manifest_path.open('x', encoding='utf-8') as stream:
                    stream.write(_json(manifest))
                descriptor['verification_manifest'] = manifest
                descriptor['verification_manifest_path'] = str(manifest_path.resolve())
                descriptor['verification_manifest_digest'] = digest(manifest)
            if scope == 'integrated' and step['checkpoint'].get('integrated_generation'):
                descriptor['integrated_generation'] = step['checkpoint']['integrated_generation']
            descriptor['required_paths'] = required
            descriptor['workspace_id'] = step['workspace_id'] if scope == 'candidate' else None
            if scope == 'integrated' and step['workspace_id']:
                merge = step['checkpoint'].get('merge', {})
                if not merge.get('proof'):
                    raise WorkflowConflictError('Integrated capture requires actual merge proof')
                descriptor['merge_proof_digest'] = digest(merge['proof'])
            self._insert_artifact(conn, identity, step, scope, descriptor)
            return self._artifact(identity)

    def _insert_artifact(self, conn: sqlite3.Connection, identity: str, step: dict, scope: str,
                         descriptor: dict) -> None:
        """Insert an artifact row (capture and workflow_verifier_turn share this).

        The stored digest is always computed over the expanded descriptor, so it is the same value
        the inline format produced; only the persisted text references the content-addressed manifest.
        """
        conn.execute('''INSERT INTO workflow_artifacts VALUES(?,?,?,?,?,?,?,?,?)''',
                     (identity, step['id'], scope, step['packet_version'], step['attempt'],
                      self.db.dump_descriptor(conn, descriptor), digest(descriptor), time.time(),
                      step['contract_revision']))

    def _artifact(self, artifact_id: str) -> dict:
        with self.db.read_connection() as conn:
            row = conn.execute('SELECT * FROM workflow_artifacts WHERE id=?', (artifact_id,)).fetchone()
        if row is None:
            raise NotFoundError(f'Artifact not found: {artifact_id}')
        result = self._decode(row)
        if 'verification_manifest' in result['descriptor']:
            result['manifest_path'] = result['descriptor']['verification_manifest_path']
            result['manifest_digest'] = result['descriptor']['verification_manifest_digest']
        return result

    def _recapture(
        self,
        descriptor: dict,
        recaptures: dict | None = None,
        *,
        deadline: float | None = None,
    ) -> dict:
        """Share only an exact scope, either in a guarded commit or in a single read-only pass."""
        if (descriptor['mode'] == 'snapshot' and descriptor['paths'] is None
                and descriptor['root'] in self._commit_reads):
            return {**self._commit_reads[descriptor['root']], 'baseline_digest': descriptor['baseline_digest']}
        if recaptures is None:
            return recapture(descriptor, deadline=deadline)
        paths = descriptor['paths']
        key = (descriptor['root'], None if paths is None else tuple(paths), descriptor['mode'])
        if key not in recaptures:
            recaptures[key] = recapture(descriptor, deadline=deadline)
        return {**recaptures[key], 'baseline_digest': descriptor['baseline_digest']}

    def _artifact_current(
        self,
        artifact: dict,
        recaptures: dict | None = None,
        *,
        deadline: float | None = None,
    ) -> bool:
        descriptor = artifact['descriptor']
        try:
            current = self._recapture(descriptor, recaptures, deadline=deadline)
        except (FileNotFoundError, ValueError):
            return False
        current['workspace_id'] = descriptor['workspace_id']
        current['required_paths'] = descriptor['required_paths']
        if 'integrated_generation' in descriptor:
            current['integrated_generation'] = descriptor['integrated_generation']
        if 'merge_proof_digest' in descriptor:
            current['merge_proof_digest'] = descriptor['merge_proof_digest']
        for key in ('verification_manifest', 'verification_manifest_path', 'verification_manifest_digest'):
            if key in descriptor:
                current[key] = descriptor[key]
        if 'verification_manifest' in descriptor:
            try:
                self._frozen_manifest(artifact)
            except (ValueError, OSError):
                return False
        return digest(current) == artifact['digest']

    @staticmethod
    def _frozen_manifest(artifact: dict) -> dict:
        descriptor = artifact['descriptor']
        manifest = descriptor['verification_manifest']
        encoded = _json(manifest).encode('utf-8')
        if hashlib.sha256(encoded).hexdigest() != descriptor['verification_manifest_digest']:
            raise ValueError('Frozen verification manifest digest mismatch')
        path = Path(descriptor['verification_manifest_path'])
        if path.read_bytes() != encoded:
            raise ValueError('Frozen verification manifest file changed')
        for key in ('artifact_id', 'step_id', 'scope', 'packet_version', 'attempt', 'contract_revision'):
            expected = artifact['id'] if key == 'artifact_id' else artifact[key]
            if manifest[key] != expected:
                raise ValueError('Frozen verification manifest binding mismatch: ' + key)
        return manifest

    def _receipt_evidence(
        self,
        artifact: dict,
        receipt_files: list[str],
        *,
        require_success: bool,
        recapture_fn: Any = None,
    ) -> list[str]:
        from orchestrator.verify_runner import validate_receipt
        if not isinstance(receipt_files, list) or not receipt_files or any(not isinstance(p, str) for p in receipt_files):
            raise ValueError('workflow3 requires receipt_files')
        manifest = self._frozen_manifest(artifact)
        if self._commit_reads and recapture_fn is None:
            recapture_fn = self._recapture
        paths = [artifact['descriptor']['verification_manifest_path']]
        for receipt in receipt_files:
            paths.extend(str(p) for p in validate_receipt(
                manifest, Path(receipt), require_success=require_success, recapture_fn=recapture_fn))
        return list(dict.fromkeys(paths))

    def review(self, step_id: str, expected_revision: int, agent_id: str, criterion: str, evidence: str) -> dict:
        with self.db.transaction():
            step = self.get_step(step_id)
            run = self._run(step['run_id'])
            self._packet(step)
            self._bindings(step)
            if run['workflow_version'] not in {4, 5} or step['checkpoint'].get('complexity') != 'high':
                raise WorkflowConflictError('Challenger findings require frozen high complexity workflow4/5')
            if step['revision'] != expected_revision:
                raise WorkflowConflictError('Workflow revision conflict')
            if criterion not in step['criteria']:
                raise WorkflowConflictError('Finding must map to an existing criterion; revise new requirements explicitly')
            if not isinstance(evidence, str) or not evidence.strip():
                raise ValueError('Finding requires evidence')
            if agent_id in {step['owner_agent_id'], step['verifier_agent_id']} or not any(
                    w['agent_id'] == agent_id for w in self.db.list_workers(run_id=step['run_id'])):
                raise WorkflowConflictError('Challenger must be a registered independent native agent')
            if step['state'] not in {'candidate_review', 'integrated_review', 'done', 'handoff', 'ready_to_merge'}:
                raise WorkflowConflictError('Challenger finding requires a delivered candidate or integrated artifact')
            finding = {'id': _id('finding'), 'criterion': criterion, 'evidence': evidence,
                'agent_id': agent_id, 'attempt': step['attempt'], 'created_at': time.time(), 'status': 'open'}
            step['checkpoint'].setdefault('findings', []).append(finding)
            state = step['state']
            if state in {'done', 'handoff'}:
                state = 'integrated_review'
            elif state == 'ready_to_merge':
                state = 'candidate_review'
            self._set(step, state)
            return finding

    def record(self, step_id: str, artifact_id: str, verifier: str, verdict: str,
                criteria_results: list[dict], evidence_files: list[str], key: str, receipt_files: list[str] | None = None,
                review_dimensions: dict | None = None, resolved_finding_ids: list[str] | None = None,
                dismissed_finding_ids: list[str] | None = None) -> dict:
        if verdict not in {'PASS', 'FAIL'} or not isinstance(key, str) or not key.strip():
            raise ValueError('Verification requires PASS/FAIL and a nonempty stable key')
        request = {'artifact_id': artifact_id, 'verifier': verifier, 'verdict': verdict,
                   'criteria_results': criteria_results, 'evidence_files': evidence_files}
        if receipt_files is not None:
            request['receipt_files'] = receipt_files
        if review_dimensions is not None:
            request['review_dimensions'] = review_dimensions
        if resolved_finding_ids is not None:
            request['resolved_finding_ids'] = resolved_finding_ids
        if dismissed_finding_ids is not None:
            request['dismissed_finding_ids'] = dismissed_finding_ids
        request_digest = digest(request)
        with self.db.transaction() as conn:
            existing = conn.execute('SELECT * FROM verification_records WHERE step_id=? AND key=?', (step_id, key)).fetchone()
            if existing:
                if existing['request_digest'] != request_digest:
                    raise WorkflowConflictError('Verification key already has different content')
                return _decode(existing)
            step = self.get_step(step_id)
            run = self._run(step['run_id'])
            self._packet(step)
            self._bindings(step)
            if verifier != step['verifier']:
                raise WorkflowConflictError('Only the bound independent verifier can record this gate')
            artifact = self._artifact(artifact_id)
            if (artifact['step_id'] != step_id or artifact['packet_version'] != step['packet_version']
                    or artifact['attempt'] != step['attempt'] or artifact['contract_revision'] != step['contract_revision']):
                raise WorkflowConflictError('Verification artifact belongs to another delivery')
            if artifact['scope'] == 'integrated' and artifact['descriptor'].get('integrated_generation') != step['checkpoint'].get('integrated_generation'):
                raise WorkflowConflictError('Reverify requires a fresh integrated capture')
            required_state = 'candidate_review' if artifact['scope'] == 'candidate' else 'integrated_review'
            if step['state'] != required_state:
                raise WorkflowConflictError(f'Verification is not allowed from {step["state"]}')
            if run['mode'] == 'boost' and artifact['scope'] == 'candidate':
                challenge = step['checkpoint'].get('challenge')
                if not challenge:
                    raise WorkflowConflictError('Independent challenge must be recorded before Boost candidate acceptance')
                if run['workflow_version'] in {2, 3, 4, 5} and (
                        challenge['agent_id'] != step['verifier_agent_id']
                        or challenge['artifact_id'] != artifact_id
                        or any(challenge[key] != step[key] for key in ('packet_version', 'attempt', 'contract_revision'))):
                    raise WorkflowConflictError('Independent challenge does not bind this exact candidate delivery')
            if not isinstance(criteria_results, list) or any(not isinstance(x, dict) or set(x) != {'criterion', 'status'} or x['status'] not in {'PASS', 'FAIL', 'NOT_RUN'} for x in criteria_results):
                raise ValueError('Invalid criteria results')
            if len(criteria_results) != len(step['criteria']) or {x['criterion'] for x in criteria_results} != set(step['criteria']):
                raise ValueError('Verification criteria are missing or duplicated')
            if verdict == 'PASS' and any(x['status'] != 'PASS' for x in criteria_results):
                raise ValueError('A PASS requires every criterion to pass')
            if review_dimensions is not None:
                if run['workflow_version'] not in {4, 5} or not isinstance(review_dimensions, dict) or set(review_dimensions) != {'specification', 'code', 'stress', 'evidence'} or any(
                        value not in {'PASS', 'FAIL', 'NOT_RUN'} for value in review_dimensions.values()):
                    raise ValueError('Review dimensions require workflow4/5 specification/code/stress/evidence statuses')
                if verdict == 'PASS' and 'FAIL' in review_dimensions.values():
                    raise WorkflowConflictError('Failed review dimension blocks PASS')
            if run['workflow_version'] in {4, 5} and step['checkpoint'].get('complexity') == 'high':
                if review_dimensions is None or (verdict == 'PASS' and any(value != 'PASS' for value in review_dimensions.values())):
                    raise WorkflowConflictError('High complexity requires all review dimensions and an actual PASS for each')
            resolutions = [] if resolved_finding_ids is None else resolved_finding_ids
            dismissals = [] if dismissed_finding_ids is None else dismissed_finding_ids
            for ids in (resolutions, dismissals):
                if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids) or len(ids) != len(set(ids)):
                    raise ValueError('Finding IDs must be unique strings')
            if set(resolutions) & set(dismissals):
                raise ValueError('Finding cannot be both resolved and dismissed')
            findings = step['checkpoint'].get('findings', [])
            unresolved = [f for f in findings if f['status'] == 'open']
            closing = set(resolutions) | set(dismissals)
            if closing and (verdict != 'PASS' or not closing <= {f['id'] for f in unresolved}):
                raise WorkflowConflictError('Only current original-verifier PASS may resolve open mapped findings')
            if verdict == 'PASS' and {f['id'] for f in unresolved} != closing:
                raise WorkflowConflictError('Unresolved challenger findings block PASS')
            if any(f['id'] in dismissals and f.get('fail_verification_id') for f in findings):
                raise WorkflowConflictError('A substantiated FAIL cannot be dismissed or bypass its rework budget')
            if any(f['id'] in resolutions and (not f.get('fail_verification_id') or step['attempt'] <= f['attempt']) for f in findings):
                raise WorkflowConflictError('Confirmed finding requires original-verifier FAIL and same-author budgeted rework')
            if run['workflow_version'] in {3, 4, 5}:
                receipt_paths = self._receipt_evidence(artifact, receipt_files, require_success=verdict == 'PASS')
            elif receipt_files is not None:
                raise ValueError('receipt_files requires workflow3')
            else:
                receipt_paths = []
            manifest = capture_evidence(evidence_files + receipt_paths)
            receipts = {str(Path(p).resolve()) for p in (receipt_files or [])}
            for item in manifest:
                if item['path'] in receipts:
                    item['kind'] = 'verification_receipt'
            if not self._artifact_current(artifact):
                raise WorkflowConflictError('Verification artifact changed after capture')
            identity = _id('verification')
            conn.execute('''INSERT INTO verification_records VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                         (identity, step_id, artifact_id, key, step['packet_version'], step['attempt'],
                          verifier, step['verifier_agent_id'], verdict, _json(criteria_results),
                          _json(manifest), request_digest, time.time()))
            if review_dimensions is not None:
                step['checkpoint'].setdefault('review_dimensions', {})[identity] = review_dimensions
            for finding in unresolved:
                if verdict == 'FAIL' and any(x['criterion'] == finding['criterion'] and x['status'] == 'FAIL' for x in criteria_results):
                    finding['fail_verification_id'] = identity
                elif finding['id'] in resolutions:
                    finding.update(status='resolved', resolution_verification_id=identity)
                elif finding['id'] in dismissals:
                    finding.update(status='dismissed', resolution_verification_id=identity)
            if verdict == 'FAIL':
                if run['workflow_version'] in {4, 5}:
                    step['checkpoint']['last_failure_at'] = time.time()
                if is_integration_step(step):
                    # No author to rework: the coordinator fixes the tree through a repair step, then
                    # re-requests the final verification; the FAIL stays the latest record until then.
                    self._set(step, 'integrated_review')
                else:
                    self._set(step, 'rework' if step['attempt'] < MAX_REWORKS else 'needs_decision')
            elif artifact['scope'] == 'candidate':
                self._set(step, 'ready_to_merge')
            else:
                self._set(step, 'integrated_review')
            record = self._verification(identity)
            if self._commit_checks is not None:
                self._commit_checks[step_id, artifact['scope']] = (record, artifact)
            return record

    def _verification(self, identity: str) -> dict:
        with self.db.read_connection() as conn:
            row = conn.execute('SELECT * FROM verification_records WHERE id=?', (identity,)).fetchone()
        if row is None:
            raise NotFoundError(f'Verification not found: {identity}')
        return _decode(row)

    def recorded_integrated_gate(self, step: dict, checkpoint: dict) -> str | None:
        """Cheap scheduling hint, not acceptance: complete always rehashes live evidence."""
        if any(f['status'] == 'open' for f in checkpoint.get('findings', [])):
            return None
        with self.db.read_connection() as conn:
            row = conn.execute('''SELECT v.verdict,v.verifier_agent_id,
                json_extract(a.descriptor_json,'$.integrated_generation') AS generation
                FROM verification_records v JOIN workflow_artifacts a ON a.id=v.artifact_id
                WHERE v.step_id=? AND a.scope='integrated' AND v.packet_version=? AND v.attempt=? AND a.contract_revision=?
                ORDER BY v.created_at DESC,v.rowid DESC LIMIT 1''',
                (step['id'], step['packet_version'], step['attempt'], step['contract_revision'])).fetchone()
        if row:
            if (row['verdict'] == 'PASS' and row['generation'] == checkpoint.get('integrated_generation')
                    and row['verifier_agent_id'] == step['verifier_agent_id']):
                return 'verified'
            return None
        reuse = checkpoint.get('integrated_reuse')
        if reuse and all(reuse[k] == step[k] for k in ('attempt', 'packet_version', 'contract_revision', 'verifier_agent_id')):
            return 'reused'
        return None

    def _latest_verification(self, step: dict, scope: str) -> dict | None:
        with self.db.read_connection() as conn:
            row = conn.execute('''SELECT v.* FROM verification_records v JOIN workflow_artifacts a ON a.id=v.artifact_id
                WHERE v.step_id=? AND a.scope=? AND v.packet_version=? AND v.attempt=? AND a.contract_revision=?
                ORDER BY v.created_at DESC,v.rowid DESC LIMIT 1''', (step['id'], scope, step['packet_version'],
                step['attempt'], step['contract_revision'])).fetchone()
        return None if row is None else _decode(row)

    def _valid_verification(
        self,
        step: dict,
        scope: str,
        *,
        recaptures: dict | None = None,
        deadline: float | None = None,
    ) -> dict:
        self._packet(step)
        self._bindings(step)
        if any(f['status'] == 'open' for f in step['checkpoint'].get('findings', [])):
            raise WorkflowConflictError('Unresolved challenger findings block acceptance')
        v = self._latest_verification(step, scope)
        if v is not None:
            if v['verdict'] != 'PASS' or v['verifier_agent_id'] != step['verifier_agent_id']:
                raise WorkflowConflictError('The current independent verification is not PASS')
            artifact = self._artifact(v['artifact_id'])
            if scope == 'integrated' and artifact['descriptor'].get('integrated_generation') != step['checkpoint'].get('integrated_generation'):
                raise WorkflowConflictError('No current integrated independent PASS after reverify')
            if not self._covers(self._required_capture_scope(step, scope), artifact['descriptor']['paths']):
                raise WorkflowConflictError('Approved artifact scope does not cover the current delivery')
            if {x['criterion'] for x in v['criteria_results']} != set(step['criteria']):
                raise WorkflowConflictError('The verified criteria do not match the current contract')
            # Only identical rows in this inspection can share parsing. The transaction still
            # reloads the approval and bindings; the tree and raw evidence are rehashed at commit.
            descriptor = artifact['descriptor']
            guarded = (descriptor['mode'] == 'snapshot' and descriptor['paths'] is None
                       and descriptor['root'] in self._commit_reads)
            key = step['id'], scope
            if guarded and self._commit_checks is not None and key in self._commit_checks:
                if self._commit_checks[key] != (v, artifact):
                    raise WorkflowConflictError('Approved verification changed during commit')
                return artifact
            if not evidence_current(v['evidence_manifest']) or not self._artifact_current(artifact, recaptures, deadline=deadline):
                raise StaleVerificationEvidence(STALE_EVIDENCE_PREFIX)
            if self.db.get_run(step['run_id'])['workflow_version'] in {3, 4, 5}:
                receipts = [item['path'] for item in v['evidence_manifest'] if item.get('kind') == 'verification_receipt']
                # Advisory/bounded callers share one scan per capture scope and honour the deadline
                # (CaptureDeadlineExceeded propagates); the authoritative gates keep the plain recapture.
                recapture_fn = (
                    (lambda art: self._recapture(art, recaptures, deadline=deadline))
                    if recaptures is not None or deadline is not None else None
                )
                try:
                    paths = self._receipt_evidence(artifact, receipts, require_success=True,
                                                   recapture_fn=recapture_fn)
                except (ValueError, OSError) as exc:
                    raise WorkflowConflictError('Approved receipt is stale: ' + str(exc)) from exc
                if not set(paths) <= {item['path'] for item in v['evidence_manifest']}:
                    raise WorkflowConflictError('Receipt outputs are missing from original evidence chain')
            if self._commit_checks is not None:
                self._commit_checks[key] = (v, artifact)
            return artifact
        if scope == 'integrated' and step['checkpoint'].get('integrated_reuse'):
            return self._reused_integrated(step, recaptures=recaptures, deadline=deadline)
        raise WorkflowConflictError(f'No current {scope} independent PASS for this contract')

    # ------------------------------------------------------------------
    # Workspace-less integrated reuse (workflow5).
    #
    # Without an isolated workspace the candidate was captured from the very tree an integrated
    # capture would read, so a second verifier round re-checks identical content.  When the
    # approved candidate artifact still matches the current tree and covers the integrated scope,
    # its PASS stands in for the integrated PASS.  The basis is frozen in the checkpoint and fully
    # re-validated at every use: any later edit makes the candidate stale and the integrated gate
    # falls back to requiring a real integrated verification.  An explicit integrated verification
    # recorded for the current attempt always takes precedence over reuse.
    # ------------------------------------------------------------------
    def _candidate_pass_record(self, step: dict, artifact: dict) -> dict:
        with self.db.read_connection() as conn:
            row = conn.execute('''SELECT * FROM verification_records WHERE step_id=? AND artifact_id=?
                AND verdict='PASS' AND packet_version=? AND attempt=? AND verifier_agent_id=?
                ORDER BY created_at DESC LIMIT 1''', (step['id'], artifact['id'], step['packet_version'],
                step['attempt'], step['verifier_agent_id'])).fetchone()
        if row is None:
            raise WorkflowConflictError('Integrated reuse requires the current candidate PASS record')
        return _decode(row)

    def _reuse_eligible(self, step: dict, candidate: dict) -> bool:
        if step['workspace_id'] or candidate['scope'] != 'candidate' or candidate['descriptor'].get('workspace_id'):
            return False
        try:
            same_root = Path(candidate['descriptor']['root']).resolve() == self._source_root(step).resolve()
        except (KeyError, OSError, ValueError, WorkflowConflictError):
            return False
        return same_root and self._covers(self._required_capture_scope(step, 'integrated'),
                                          candidate['descriptor']['paths'])

    def _integrated_reuse_basis(self, step: dict, candidate: dict) -> dict | None:
        if not self._reuse_eligible(step, candidate):
            return None
        record = self._candidate_pass_record(step, candidate)
        return {
            'candidate_artifact_id': candidate['id'],
            'candidate_verification_id': record['id'],
            'candidate_digest': candidate['digest'],
            'packet_version': step['packet_version'],
            'attempt': step['attempt'],
            'contract_revision': step['contract_revision'],
            'verifier_agent_id': step['verifier_agent_id'],
            'basis': 'workspace-less step: candidate artifact is current on the integrated source tree',
            'recorded_at': time.time(),
        }

    def _reused_integrated(
        self,
        step: dict,
        *,
        recaptures: dict | None = None,
        deadline: float | None = None,
    ) -> dict:
        reuse = step['checkpoint']['integrated_reuse']
        if any(reuse.get(key) != step[key] for key in
               ('packet_version', 'attempt', 'contract_revision', 'verifier_agent_id')):
            raise WorkflowConflictError('No current integrated independent PASS (reuse basis is for another delivery)')
        if reuse.get('merge_id') is not None:
            return self._merge_reused_integrated(step, reuse)
        try:
            candidate = self._valid_verification(step, 'candidate', recaptures=recaptures, deadline=deadline)
        except WorkflowConflictError as exc:
            raise WorkflowConflictError(
                'No current integrated independent PASS: reused candidate PASS is no longer current '
                f'({exc}); capture and verify scope="integrated"') from exc
        if (candidate['id'] != reuse['candidate_artifact_id'] or candidate['digest'] != reuse['candidate_digest']
                or not self._reuse_eligible(step, candidate)
                or self._candidate_pass_record(step, candidate)['id'] != reuse['candidate_verification_id']):
            raise WorkflowConflictError('No current integrated independent PASS: reuse basis does not match the current candidate')
        return candidate

    def integrated_reuse_current(self, step: dict) -> bool:
        """Read-only projection helper: is the frozen reuse basis still valid right now?"""
        if not step['checkpoint'].get('integrated_reuse'):
            return False
        try:
            self._reused_integrated(step)
        except (WorkflowConflictError, NotFoundError, ValueError, OSError):
            return False
        return True

    # ------------------------------------------------------------------
    # Stale completion evidence (observability; the gates above stay authoritative).
    #
    # Workspace-step integrated scope is the whole tree, so any later merge invalidates the integrated
    # PASS of every earlier done step.  These helpers only name the affected steps and the recovery;
    # they rehash live trees, so call them outside write transactions.
    # ------------------------------------------------------------------
    STALE_CHECK_STATES = ('done', 'integrated_review')
    STALE_PATHS_LIMIT = 20

    def _integrated_drift(
        self,
        step: dict,
        recaptures: dict | None = None,
        *,
        deadline: float | None = None,
    ) -> list[str]:
        """Best-effort paths whose live bytes differ from the approved integrated (or reused) artifact."""
        try:
            record = self._latest_verification(step, 'integrated')
            if record is not None:
                artifact = self._artifact(record['artifact_id'])
            elif (step['checkpoint'].get('integrated_reuse') or {}).get('candidate_artifact_id'):
                artifact = self._artifact(step['checkpoint']['integrated_reuse']['candidate_artifact_id'])
            else:
                return []
            before = artifact['descriptor']['manifest']
            after = self._recapture(artifact['descriptor'], recaptures, deadline=deadline)['manifest']
        except Exception:  # advisory detail only
            return []
        return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))

    def _manifest_value(self, value: Any) -> Any:
        """Expand one manifest value read without expansion (reference -> dict; inline unchanged)."""
        if is_manifest_ref(value):
            return self.db.manifests.get(value['$manifest'], expected_count=value['n'])
        return value

    @classmethod
    def _stale_entry(cls, step: dict, changed_paths: list[str] | None = None) -> dict:
        entry = {'step_id': step['id'], **{key: step[key] for key in ('step_key', 'state', 'revision', 'verifier')}}
        if is_integration_step(step):
            entry['kind'] = INTEGRATION_KIND
        if changed_paths is not None:
            entry['changed_paths'] = changed_paths[:cls.STALE_PATHS_LIMIT]
            entry['changed_count'] = len(changed_paths)
        return entry

    def stale_entries(self, steps: list[dict], recaptures: dict | None = None) -> list[dict]:
        """Describe steps whose integrated gate already raised stale evidence (one rescan shared by all)."""
        recaptures = {} if recaptures is None else recaptures
        return [self._stale_entry(step, self._integrated_drift(step, recaptures)) for step in steps]

    def stale_completion_evidence(
        self,
        run_id: str,
        *,
        exclude: frozenset[str] | set[str] = frozenset(),
        deadline: float | None = None,
    ) -> list[dict]:
        """stale_scan() entries (see there), as a list that also carries the scan's ``complete`` flag."""
        scan = self.stale_scan(run_id, exclude=exclude, deadline=deadline)
        return StaleEntries(scan.entries, complete=scan.complete)

    def stale_scan(
        self,
        run_id: str,
        *,
        exclude: frozenset[str] | set[str] = frozenset(),
        deadline: float | None = None,
    ) -> StaleScan:
        """Non-raising: done/integrated_review steps whose recorded integrated PASS no longer matches live bytes.

        First runs a fast DB-only pass (zero disk tree walk) over STALE_CHECK_STATES steps to catch
        tampered receipt files and earlier whole-tree snapshot artifacts whose recorded manifest already
        differs from a newer integrated artifact on the same (root, mode). Then runs the live gate check
        sharing one scan per capture scope; if ``deadline`` is exceeded during live recapture, returns
        the already-proven stale entries cleanly without raising.

        The whole scan honours ``deadline`` (hook callers): if it has already passed, or passes during
        the DB-only pass, nothing is proven and [] is returned (the closeout/complete gates still 409
        with the full stale list), so this advisory check never pushes a hook past its client timeout;
        the live pass re-checks it before every step.

        ``complete`` is False when the deadline cut the scan short (on entry, during the DB-only pass,
        or during the live pass); the entries are then only the already-proven stale steps.
        """
        def expired() -> bool:
            return deadline is not None and time.monotonic() >= deadline

        if expired():
            return StaleScan([], False)
        all_steps = self._steps_light(run_id)
        # run_final: a done step was accepted on its own delivery; only the final integration gate (and steps
        # still awaiting completion) are checked against the live tree.
        final = final_integration_required(self.db.get_run(run_id), all_steps)
        candidates = [
            step for step in all_steps
            if step['state'] in self.STALE_CHECK_STATES and step['id'] not in exclude
            and not (final and step['state'] == 'done' and not is_integration_step(step))
        ]
        if not candidates:
            return StaleScan([], True)

        # Pass 1: fast DB-only pass (zero disk tree walk).
        artifact_rows: dict[str, tuple[dict, dict, int]] = {}
        # Values are inline manifests or content-addressed references (compared by digest, expanded only
        # when they differ, to name the changed paths).
        newest_whole_tree: dict[tuple[str, str], tuple[tuple[float, int], Any]] = {}
        with self.db.read_connection() as conn:
            for step in all_steps:
                if step['state'] not in self.STALE_CHECK_STATES:
                    continue
                if expired():
                    return StaleScan([], False)
                try:
                    self._packet(step)
                    self._bindings(step)
                except Exception:
                    continue
                if any(f['status'] == 'open' for f in step['checkpoint'].get('findings', [])):
                    continue
                v = self._latest_verification(step, 'integrated')
                if v is None or v['verdict'] != 'PASS' or v['verifier_agent_id'] != step['verifier_agent_id']:
                    continue
                row = conn.execute(
                    "SELECT rowid AS _art_rowid, id, step_id, scope, packet_version, attempt, "
                    "CASE WHEN json_valid(descriptor_json) THEN json_remove(descriptor_json, '$.verification_manifest') "
                    "ELSE descriptor_json END AS descriptor_json, digest, created_at, contract_revision "
                    "FROM workflow_artifacts WHERE id=?",
                    (v['artifact_id'],),
                ).fetchone()
                if row is None:
                    continue
                art_rowid = int(row['_art_rowid'])
                artifact = _decode(row)
                descriptor = artifact['descriptor']
                if descriptor.get('integrated_generation') != step['checkpoint'].get('integrated_generation'):
                    continue
                if {x['criterion'] for x in v['criteria_results']} != set(step['criteria']):
                    continue
                if descriptor.get('paths') is None:
                    has_candidate = conn.execute(
                        '''SELECT 1 FROM workflow_artifacts a JOIN verification_records vr ON a.id=vr.artifact_id
                           WHERE a.step_id=? AND a.scope='candidate' AND a.packet_version=? AND a.attempt=?
                           AND a.contract_revision=? AND vr.verdict='PASS' AND vr.verifier_agent_id=? LIMIT 1''',
                        (step['id'], step['packet_version'], step['attempt'],
                         step['contract_revision'], step['verifier_agent_id']),
                    ).fetchone()
                    if has_candidate is None:
                        continue
                else:
                    try:
                        if not self._covers(self._required_capture_scope(step, 'integrated'), descriptor['paths']):
                            continue
                    except Exception:
                        continue
                artifact_rows[step['id']] = (v, artifact, art_rowid)
                if descriptor.get('paths') is None and descriptor.get('mode') == 'snapshot':
                    scope_key = (descriptor['root'], descriptor['mode'])
                    order = (float(artifact['created_at']), art_rowid)
                    prev = newest_whole_tree.get(scope_key)
                    if prev is None or order > prev[0]:
                        newest_whole_tree[scope_key] = (order, descriptor['manifest'])

        # Past this point the DB-only proofs are kept even if the live pass below runs out of time.
        db_proven: dict[str, dict] = {}
        db_proven_keys: dict[str, tuple[str, tuple[str, ...] | None, str]] = {}
        for step in candidates:
            info = artifact_rows.get(step['id'])
            if info is None:
                continue
            v, artifact, art_rowid = info
            descriptor = artifact['descriptor']
            changed_paths: list[str] | None = None
            if descriptor.get('paths') is None and descriptor.get('mode') == 'snapshot':
                newest = newest_whole_tree.get((descriptor['root'], descriptor['mode']))
                if newest is not None and (float(artifact['created_at']), art_rowid) < newest[0]:
                    before = descriptor['manifest']
                    after = newest[1]
                    if not same_manifest(before, after):
                        try:
                            before = self._manifest_value(before)
                            after = self._manifest_value(after)
                            changed_paths = sorted(
                                p for p in set(before) | set(after) if before.get(p) != after.get(p)
                            )
                        except ManifestBlobError:
                            changed_paths = []  # advisory detail only: the digests already differ
            try:
                evidence_ok = evidence_current(v['evidence_manifest'])
            except OSError:
                evidence_ok = False
            if not evidence_ok or changed_paths is not None:
                db_proven[step['id']] = self._stale_entry(
                    step, changed_paths if changed_paths is not None else []
                )
                paths = descriptor.get('paths')
                db_proven_keys[step['id']] = (
                    descriptor['root'],
                    None if paths is None else tuple(paths),
                    descriptor['mode'],
                )

        # Pass 2: live verification for remaining steps first (populates recaptures cache), then
        # refresh db_proven steps against cached recaptures (or unbounded when deadline is None).
        recaptures: dict = {}
        live_stale: dict[str, dict] = {}
        checked_live: set[str] = set()
        remaining = [step for step in candidates if step['id'] not in db_proven]
        proven_steps = [step for step in candidates if step['id'] in db_proven]
        complete = True
        try:
            for step in remaining:
                _check_deadline(deadline)
                try:
                    self._valid_verification(step, 'integrated', recaptures=recaptures, deadline=deadline)
                except CaptureDeadlineExceeded:
                    raise
                except WorkflowConflictError as exc:
                    if is_stale_evidence(exc):
                        live_stale[step['id']] = self._stale_entry(
                            step, self._integrated_drift(step, recaptures, deadline=deadline)
                        )
                except Exception:  # advisory only: other failures surface at the authoritative gates
                    pass
                checked_live.add(step['id'])
            for step in proven_steps:
                if deadline is not None and db_proven_keys.get(step['id']) not in recaptures:
                    continue
                _check_deadline(deadline)
                try:
                    self._valid_verification(step, 'integrated', recaptures=recaptures, deadline=deadline)
                except CaptureDeadlineExceeded:
                    raise
                except WorkflowConflictError as exc:
                    if is_stale_evidence(exc):
                        live_stale[step['id']] = self._stale_entry(
                            step, self._integrated_drift(step, recaptures, deadline=deadline)
                        )
                except Exception:  # advisory only: other failures surface at the authoritative gates
                    pass
                checked_live.add(step['id'])
        except CaptureDeadlineExceeded:
            complete = False

        stale: list[dict] = []
        for step in candidates:
            sid = step['id']
            if sid in checked_live:
                if sid in live_stale:
                    stale.append(live_stale[sid])
            elif sid in db_proven:
                stale.append(db_proven[sid])
        return StaleScan(stale, complete)

    def find_step_for_workspace(self, workspace_id: str) -> dict | None:
        ws = self.db.get_workspace(workspace_id)
        if ws is None:
            raise NotFoundError(f'Workspace not found: {workspace_id}')
        run = self.db.get_run(ws['run_id'])
        if run['workflow_version'] == 0:
            return None
        self._run(ws['run_id'], active=False)
        with self.db.read_connection() as conn:
            rows = conn.execute('SELECT * FROM workflow_steps WHERE workspace_id=?', (workspace_id,)).fetchall()
        if len(rows) != 1:
            raise WorkflowConflictError('A strict workspace requires exactly one owning workflow step')
        return self._decode(rows[0])

    def require_candidate(self, workspace_id: str, *, source_commit: str | None = None,
                           manifest: dict | None = None) -> dict | None:
        step = self.find_step_for_workspace(workspace_id)
        if step is None:
            return None
        self._run(step['run_id'])
        self._bindings(step, dispatch=True)
        if step['state'] != 'ready_to_merge':
            raise WorkflowConflictError('Candidate is not ready to merge')
        artifact = self._valid_verification(step, 'candidate', recaptures={} if manifest is not None else None)
        descriptor = artifact['descriptor']
        if source_commit is not None and descriptor.get('source_commit') != source_commit:
            raise WorkflowConflictError('Fetched source commit is not the approved candidate')
        if manifest is not None and descriptor['manifest'] != manifest:
            raise WorkflowConflictError('Source manifest is not the approved candidate')
        return step

    def begin_merge(self, step_id: str, checkpoint: dict) -> dict:
        with self.db.transaction():
            step = self.get_step(step_id)
            if not isinstance(checkpoint, dict) or not checkpoint.get('merge_id'):
                raise ValueError('Merge checkpoint requires a unique merge_id')
            self.require_candidate(step['workspace_id'], manifest=checkpoint.get('source_manifest'),
                                   source_commit=checkpoint.get('source_commit'))
            data = step['checkpoint']
            if self.db.get_run(step['run_id'])['workflow_version'] in {4, 5}:
                admission = data.get('admission')
                if admission and admission['dependencies']:
                    self._admitted_manifest(step)
                source_root = self._source_root(step)
                checkpoint['observed_before_manifest'] = self._live_manifest(source_root)
                if checkpoint['mode'] == 'snapshot':
                    before, after = checkpoint['observed_before_manifest'], checkpoint['desired_manifest']
                    if before != checkpoint['before_manifest']:
                        raise WorkflowConflictError(
                            'Snapshot target differs from its verified scan before apply; check .triignore or concurrent edits')
                    changes = {p for p in set(before) | set(after) if before.get(p) != after.get(p)}
                else:
                    from orchestrator.artifacts import git
                    changes = git(source_root, '-c', 'core.quotePath=false',
                        'diff', '--name-only', checkpoint['target_before_commit'], checkpoint['desired_tree']).splitlines()
                if any(not contains(self._scopes(step), p) for p in changes):
                    raise WorkflowConflictError('Planned merge exceeds frozen ownership')
            data['merge'] = checkpoint
            return self._set(step, 'integrating', data)

    def finish_merge(self, step_id: str, proof: dict) -> dict:
        with self.db.transaction():
            step = self.get_step(step_id)
            self._run(step['run_id'])
            self._packet(step)
            self._bindings(step)
            if step['state'] not in {'integrating', 'reconciliation_required'}:
                raise WorkflowConflictError('No pending merge checkpoint')
            checkpoint = step['checkpoint']
            if not proof.get('merge_id') or proof['merge_id'] != checkpoint['merge']['merge_id']:
                raise WorkflowConflictError('Merge proof does not match the pending operation')
            checkpoint['merge']['proof'] = proof
            checkpoint['merge'].pop('error', None)
            if self.db.get_run(step['run_id'])['workflow_version'] in {4, 5}:
                before = checkpoint['merge']['observed_before_manifest']
                root = self._source_root(step)
                after = self._live_manifest(root)
                if proof['mode'] == 'snapshot' and proof['target_manifest'] != after:
                    raise WorkflowConflictError('Actual target changed after merge proof capture; reconciliation required')
                if proof['mode'] == 'git_clone':
                    from orchestrator.artifacts import git
                    if git(root, 'status', '--porcelain') or git(root, 'rev-parse', 'HEAD') != proof['target_commit'] or git(root, 'rev-parse', 'HEAD^{tree}') != proof['target_tree']:
                        raise WorkflowConflictError('Actual Git target changed after merge proof capture; reconciliation required')
                changes = {p for p in set(before) | set(after) if before.get(p) != after.get(p)}
                if any(not contains(self._scopes(step), p) for p in changes):
                    raise WorkflowConflictError('Actual merge exceeds frozen ownership')
                checkpoint.setdefault('merge_history', []).append({
                    **{key: step[key] for key in ('packet_version', 'contract_revision', 'attempt', 'owner_agent_id')},
                    'merge_id': proof['merge_id'], 'before_manifest': before,
                    'after_manifest': after, 'proof': proof, 'allowed_scopes': self._scopes(step), 'completed_at': time.time()})
            checkpoint.pop('integrated_reuse', None)
            if self._run_final(step):
                reuse = self._merge_reuse_basis(step, proof)
                checkpoint['integrated_reuse'] = reuse
                checkpoint.setdefault('integrated_reuse_history', []).append(reuse)
            return self._set(step, 'integrated_review', checkpoint)

    def _merge_reuse_basis(self, step: dict, proof: dict) -> dict:
        candidate = self._candidate_for_integration(step)
        record = self._candidate_pass_record(step, candidate)
        return {
            'candidate_artifact_id': candidate['id'],
            'candidate_verification_id': record['id'],
            'candidate_digest': candidate['digest'],
            'packet_version': step['packet_version'],
            'attempt': step['attempt'],
            'contract_revision': step['contract_revision'],
            'verifier_agent_id': step['verifier_agent_id'],
            'merge_id': proof['merge_id'],
            'merge_proof_digest': digest(proof),
            'basis': ('workspace step (integration_gate=run_final): approved candidate merged within ownership; '
                      'the run-level final integration gate verifies the whole tree'),
            'recorded_at': time.time(),
        }

    def _merge_reused_integrated(self, step: dict, reuse: dict) -> dict:
        """DB-only: the current candidate PASS and the merge proof that landed it stand in for the step's gate.

        Live bytes are the final integration gate's job (it re-verifies the whole merged tree at closeout),
        so later merges of other steps never invalidate this acceptance.
        """
        if not self._run_final(step):
            raise WorkflowConflictError('No current integrated independent PASS (merge reuse needs integration_gate=run_final)')
        proof = (step['checkpoint'].get('merge') or {}).get('proof')
        if not proof or proof.get('merge_id') != reuse.get('merge_id') or digest(proof) != reuse.get('merge_proof_digest'):
            raise WorkflowConflictError('No current integrated independent PASS: merge proof changed; capture and verify scope="integrated"')
        latest = self._latest_verification(step, 'candidate')
        if (latest is None or latest['id'] != reuse['candidate_verification_id'] or latest['verdict'] != 'PASS'
                or latest['verifier_agent_id'] != step['verifier_agent_id']):
            raise WorkflowConflictError('No current integrated independent PASS: reuse basis does not match the current candidate')
        artifact = self._artifact(reuse['candidate_artifact_id'])
        if artifact['digest'] != reuse['candidate_digest'] or artifact['step_id'] != step['id']:
            raise WorkflowConflictError('No current integrated independent PASS: reuse basis does not match the current candidate')
        if {x['criterion'] for x in latest['criteria_results']} != set(step['criteria']):
            raise WorkflowConflictError('The verified criteria do not match the current contract')
        return artifact

    def mark_merge_uncertain(self, step_id: str, error: str) -> dict:
        with self.db.transaction():
            step = self.get_step(step_id)
            checkpoint = step['checkpoint']
            if not checkpoint.get('merge'):
                raise WorkflowConflictError('Missing merge checkpoint')
            if step['state'] not in {'integrating', 'reconciliation_required'}:
                raise WorkflowConflictError('No in-flight merge to mark uncertain')
            checkpoint['merge']['error'] = error
            return self._set(step, 'reconciliation_required', checkpoint)

    def require_integrated(self, workspace_id: str) -> None:
        step = self.find_step_for_workspace(workspace_id)
        if step is not None:
            run = self._run(step['run_id'])
            if run['workflow_version'] == 5 and run_integration_gate(run) == 'run_final':
                raise WorkflowConflictError('Keep the original workspace for possible final integration rework until closeout')
            if step['state'] not in {'integrated_review', 'handoff', 'done'}:
                raise WorkflowConflictError('Workspace requires final integrated acceptance before cleanup')
            self._valid_verification(step, 'integrated')

    require_cleanup = require_integrated

    @staticmethod
    def require_resolved_native_failures(conn: sqlite3.Connection, run_id: str) -> None:
        failures = unresolved_native_failures(conn, run_id)
        if failures:
            failed = failures[0]
            raise WorkflowConflictError(
                f"Unresolved native failure {failed['action_id']} ({failed['action_type']} for @{failed['recipient']}); "
                "check the host and record how it was handled with native_action_update(action='ack_failure') before completion"
            )

    @staticmethod
    def require_handled_human_messages(conn: sqlite3.Connection, run_id: str) -> None:
        msg = conn.execute(PENDING_HUMAN_SQL + " LIMIT 1", (run_id,)).fetchone()
        if msg:
            raise WorkflowConflictError(
                f"Unresolved human message #{msg['source_id']}; check its delivery record and handle it before completion"
            )

    def require_settled_work(self, run_id: str) -> None:
        with self.db.read_connection() as conn:
            native = conn.execute('''SELECT action_id,status FROM native_actions WHERE run_id=?
                AND status IN ('claimed','invoking','needs_reconciliation') ORDER BY updated_at,action_id LIMIT 1''',
                (run_id,)).fetchone()
            if native:
                raise WorkflowConflictError(f"Unsettled native action {native['action_id']} ({native['status']})")
            self.require_resolved_native_failures(conn, run_id)
            unresolved = [dict(row) for row in conn.execute('''SELECT m.id,m.recipient,m.kind,m.status,m.step_id,
                s.step_key,s.state,w.status AS worker_status,w.last_heartbeat_at,w.stall_threshold_sec
                FROM inbox_messages m LEFT JOIN workflow_steps s ON s.id=m.step_id
                LEFT JOIN workers w ON w.run_id=m.run_id AND w.name=m.recipient
                WHERE m.run_id=? AND (m.status='accepted' OR (m.status='pending' AND m.kind!='notice'))
                ORDER BY m.board_seq''', (run_id,))]
            if unresolved:
                raise WorkflowConflictError(unresolved_work_message(run_id, unresolved))
            if conn.execute("SELECT 1 FROM worker_controls WHERE run_id=? AND status='pending' LIMIT 1", (run_id,)).fetchone():
                raise WorkflowConflictError('Acknowledge pending controls before completion')
            self.require_handled_human_messages(conn, run_id)

    def completion_steps(self, run_id: str) -> list[dict]:
        self.require_settled_work(run_id)
        steps = self._steps(run_id)
        if not steps:
            raise WorkflowConflictError(f'{SETTLED_WORK_PREFIX}: this run has no workflow steps')
        return steps

    # ------------------------------------------------------------------
    # Run-level final integration gate (integration_gate="run_final").
    # ------------------------------------------------------------------
    @staticmethod
    def _integration_ready(run: dict, step: dict) -> bool:
        """A member state eligible for the final integration precheck."""
        return step['state'] in {'done', 'integrated_review'} or (
            step['state'] == 'ready_to_merge' and not step['workspace_id'] and run['workflow_version'] == 5)

    def ensure_final_integration(self, run_id: str, verifier: str) -> dict:
        """Create (or refresh) the final integration step in integrated_review for ``verifier``.

        Called by request_final_verify once every step is merged; the review itself runs through the normal
        verifier turn with scope="integrated" over the whole tree and every acceptance criterion.
        """
        if not isinstance(verifier, str) or not verifier.strip():
            raise ValueError('request_final_verify requires the independent verifier name')
        with self.db.transaction() as conn:
            run = self._run(run_id)
            if run['workflow_version'] != 5 or run_integration_gate(run) != 'run_final':
                raise WorkflowConflictError(
                    'This run uses per-step integrated gates (integration_gate="per_step", e.g. created before 1.0.5): '
                    'request_verify each step\'s integrated review instead of request_final_verify')
            packet = self.db.get_task_packet(run_id)
            if packet is None:
                raise WorkflowConflictError('Freeze a task packet before the final integration verification')
            criteria = self._criteria(packet['acceptance_criteria'])
            steps = self._steps(run_id)
            members = [s for s in steps if not is_integration_step(s)]
            if not members:
                raise WorkflowConflictError(f'{SETTLED_WORK_PREFIX}: this run has no workflow steps')
            if {c for s in members for c in s['criteria']} != set(criteria):
                raise WorkflowConflictError('Workflow steps do not cover all frozen acceptance criteria')
            not_ready = [s for s in members if not self._integration_ready(run, s)]
            if not_ready:
                names = ', '.join(f'{s["step_key"]} ({s["id"]}, state={s["state"]!r})' for s in not_ready[:5])
                raise WorkflowConflictError(
                    'Final integration verification runs after every step is merged and accepted; not ready: ' + names)
            recaptures: dict = {}
            for member in members:
                if member['state'] == 'done':
                    continue
                try:
                    if member['state'] == 'ready_to_merge':
                        candidate = self._valid_verification(member, 'candidate', recaptures=recaptures)
                        if not self._reuse_eligible(member, candidate):
                            raise WorkflowConflictError('Candidate is not reusable; request_verify for integrated review')
                    else:
                        self._valid_verification(member, 'integrated', recaptures=recaptures)
                except WorkflowConflictError as exc:
                    raise WorkflowConflictError(f'Step {member["step_key"]} ({member["id"]}): {exc}') from exc
            authors = sorted({s['owner'] for s in members})
            if verifier == INTEGRATION_OWNER or verifier in authors:
                raise WorkflowConflictError(
                    f'The final integration verifier must be independent of every step author ({", ".join(authors)}); '
                    'pick a verifier worker (an existing step verifier is fine)')
            gate = self.db.get_worker_by_name(run_id, verifier)
            if gate is None:
                raise NotFoundError(f'Worker not found: {verifier}')
            self._require_no_fenced_spawn(run_id, verifier)
            gate_aid = gate['agent_id'] or ''
            if gate_aid and any(gate_aid == s['owner_agent_id'] for s in members):
                raise WorkflowConflictError('The final integration verifier must be a different native agent from every author')
            dependencies = [s['id'] for s in members]
            now = time.time()
            existing = next((s for s in steps if is_integration_step(s)), None)
            if existing is None:
                if any(s['step_key'] == FINAL_INTEGRATION_KEY for s in members):
                    raise WorkflowConflictError(f'step_key {FINAL_INTEGRATION_KEY!r} is already used by another step')
                sid = _id('step')
                checkpoint: dict[str, Any] = {
                    'source_root': str(self.workspaces.run_source_root(run_id)),
                    'execution_kind': 'native', 'complexity': 'normal',
                    'integration': {'created_at': now}, 'state_entered_at': now,
                }
                if not gate_aid and gate.get('pending_agent_path'):
                    checkpoint['pending_verifier_path'] = gate['pending_agent_path']
                conn.execute('''INSERT INTO workflow_steps
                    (id,run_id,step_key,kind,owner,verifier,owner_agent_id,verifier_agent_id,workspace_id,packet_version,
                     dependencies_json,criteria_json,state,checkpoint_json,handoff_required,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,NULL,?,?,?,'integrated_review',?,0,?,?)''',
                    (sid, run_id, FINAL_INTEGRATION_KEY, INTEGRATION_KIND, INTEGRATION_OWNER, verifier, '', gate_aid,
                     packet['version'], _json(dependencies), _json(criteria),
                     self.db.dump_checkpoint(conn, checkpoint), now, now))
                step = self.get_step(sid)
                self._log(step, 'integrated_review')
                return step
            checkpoint = existing['checkpoint']
            changed = (existing['packet_version'] != packet['version'] or existing['criteria'] != criteria
                       or existing['dependencies'] != dependencies or existing['verifier'] != verifier
                       or (existing['verifier_agent_id'] or gate_aid) and existing['verifier_agent_id'] != gate_aid)
            if not changed and existing['state'] == 'integrated_review':
                return existing
            if existing['state'] == 'done':
                # Same as reverify: a fresh whole-tree capture is required.
                checkpoint['integrated_generation'] = checkpoint.get('integrated_generation', 0) + 1
            checkpoint['state_entered_at'] = now
            checkpoint.pop('pending_verifier_path', None)
            if not gate_aid and gate.get('pending_agent_path'):
                checkpoint['pending_verifier_path'] = gate['pending_agent_path']
            checkpoint.setdefault('integration', {})['refreshed_at'] = now
            conn.execute('''UPDATE workflow_steps SET verifier=?,verifier_agent_id=?,packet_version=?,dependencies_json=?,
                criteria_json=?,state='integrated_review',checkpoint_json=?,revision=revision+1,
                contract_revision=contract_revision+?,updated_at=? WHERE id=? AND revision=?''',
                (verifier, gate_aid, packet['version'], _json(dependencies), _json(criteria),
                 self.db.dump_checkpoint(conn, checkpoint), int(bool(changed)), now, existing['id'], existing['revision']))
            step = self.get_step(existing['id'])
            self._log(step, 'integrated_review')
            return step

    def final_integration_problem(self, run: dict, steps: list[dict]) -> str | None:
        """Why a run_final run cannot close on its final integration step yet (None when it is in place)."""
        if not final_integration_required(run, steps):
            return None
        members = [s for s in steps if not is_integration_step(s)]
        integration = next((s for s in steps if is_integration_step(s)), None)
        if integration is None:
            return (f'{FINAL_INTEGRATION_PREFIX}: every step is accepted on its own delivery; before closeout an '
                    f'independent verifier checks the whole merged tree against every criterion: {final_verify_hint()}')
        if integration['dependencies'] != [s['id'] for s in members]:
            return (f'{FINAL_INTEGRATION_PREFIX}: steps changed after the final integration review was requested; '
                    f're-request it: {final_verify_hint(integration["verifier"])}')
        return None

    def require_completion(self, run_id: str) -> None:
        run = self._run(run_id)
        steps = self.completion_steps(run_id)
        criteria = set(self._criteria(self.db.get_task_packet(run_id)['acceptance_criteria']))
        final = final_integration_required(run, steps)
        problem = self.final_integration_problem(run, steps)
        if problem:
            raise WorkflowConflictError(problem)
        covered = set()
        stale: list[dict] = []
        for step in steps:
            if step['state'] != 'done':
                raise WorkflowConflictError(f'Workflow step is not complete: {step["step_key"]} ({step["id"]}, '
                                            f'state={step["state"]!r}, owner @{step["owner"]})')
            if final and not is_integration_step(step):
                # Accepted when it completed; the final integration gate rechecks the whole live tree.
                covered.update(step['criteria'])
                continue
            try:
                self._valid_verification(step, 'integrated')
            except WorkflowConflictError as exc:
                if not is_stale_evidence(exc):
                    raise
                stale.append(self._stale_entry(step))
            if not is_integration_step(step):
                covered.update(step['criteria'])
        if stale:
            # No extra rescans for changed paths inside the run_update write transaction; the RPC adds them after rollback.
            raise StaleVerificationEvidence(stale_evidence_message(stale))
        if covered != criteria:
            raise WorkflowConflictError('Workflow steps do not cover all frozen acceptance criteria')

    def summary(self, run_id: str) -> dict:
        run = self.db.get_run(run_id)
        if run is None:
            raise NotFoundError(f'Run not found: {run_id}')
        with self.db.read_connection() as conn:
            steps = [_decode(r) for r in conn.execute('SELECT * FROM workflow_steps WHERE run_id=? ORDER BY created_at', (run_id,))]
            records = [_decode(r) for r in conn.execute('''SELECT v.* FROM verification_records v JOIN workflow_steps s
                ON s.id=v.step_id WHERE s.run_id=? ORDER BY v.created_at''', (run_id,))]
            artifacts = [dict(r) for r in conn.execute('''SELECT a.id,a.step_id,a.scope,a.digest,a.created_at,a.contract_revision,
                CASE WHEN json_valid(a.descriptor_json) THEN json_extract(a.descriptor_json,'$.integrated_generation') END AS integrated_generation,
                CASE WHEN json_valid(a.descriptor_json) THEN json_type(a.descriptor_json,'$.verification_manifest') ELSE NULL END AS _has_vm,
                CASE WHEN json_valid(a.descriptor_json) THEN json_array_length(a.descriptor_json,'$.verification_manifest.commands') ELSE NULL END AS _vm_cmd_count
                FROM workflow_artifacts a
                JOIN workflow_steps s ON s.id=a.step_id WHERE s.run_id=? ORDER BY a.created_at''', (run_id,))]
            transitions = [dict(r) for r in conn.execute('''SELECT seq,summary,created_at FROM board_messages
                WHERE run_id=? AND sender='workflow' AND channel='workflow' ORDER BY seq''', (run_id,))]
        for artifact in artifacts:
            has_vm = artifact.pop('_has_vm')
            vm_cmd_count = artifact.pop('_vm_cmd_count')
            if run['workflow_version'] in {3, 4, 5} and has_vm is not None:
                artifact['evidence_level'] = 'local_collector_v1'
                artifact['verification_command_count'] = int(vm_cmd_count or 0)
        from orchestrator.board import _strip_step_manifests
        compact_steps = [_strip_step_manifests(s) for s in steps]
        # Dashboard reads stored observations only; gate use rehashes actual artifacts and evidence.
        blockers = [{'step_id': s['id'], 'state': s['state']} for s in compact_steps if s['state'] != 'done']
        return {'steps': compact_steps, 'verifications': records, 'artifacts': artifacts,
                'blockers': blockers, 'max_reworks': MAX_REWORKS,
                'workflow_version': run['workflow_version'], 'artifact_validity': 'checked_at_gate_use',
                'stage_timings': stage_timings(steps, transitions)}
