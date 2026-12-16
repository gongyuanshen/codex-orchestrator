"""Local command evidence collection, not a host identity attestation."""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import sys
import threading
import time
import urllib.request

from typing import Any

from orchestrator.artifacts import digest, recapture
from orchestrator.verify_process import ProcessFailure, run_owned

logger = logging.getLogger(__name__)
_KEEPALIVE_STOP_TIMEOUT_SEC = 2.0
ALLOWED_COMMAND_EXPECTATIONS: tuple[str, ...] = ('pass', 'fail_before_fix')


def command_expectation(command: Mapping[str, Any]) -> str:
    raw = command.get('expectation')
    return 'pass' if raw is None else str(raw)


def expectation_satisfied(expectation: str, exit_code: int | None) -> bool:
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        return False
    if expectation == 'pass':
        return exit_code == 0
    if expectation == 'fail_before_fix':
        return exit_code != 0
    return False


def has_fail_before_fix_commands(manifest: Mapping[str, Any]) -> bool:
    commands = manifest.get('commands')
    if not isinstance(commands, Sequence):
        return False
    return any(
        isinstance(cmd, Mapping) and command_expectation(cmd) == 'fail_before_fix'
        for cmd in commands
    )

ENV_PROFILE_KEYS: dict[str, tuple[str, ...]] = {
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

_OPTIONAL_PROFILE_ENV_KEYS_UPPER = frozenset({
    'COMSPEC',
    'PATHEXT',
    'TEMP',
    'TMP',
    'USERPROFILE',
    'HOME',
    'TMPDIR',
    'LANG',
    'LC_ALL',
    'PYTHONUTF8',
    'PYTHONIOENCODING',
})
_POSIX_OPTIONAL_PROFILE_ENV_KEYS = frozenset({
    'HOME',
    'TMPDIR',
    'LANG',
    'LC_ALL',
    'PYTHONUTF8',
    'PYTHONIOENCODING',
})


def lookup_env_value(
    key: str,
    environ: Mapping[str, str] | None = None,
    *,
    case_insensitive: bool | None = None,
) -> tuple[bool, str | None]:
    """Look up an environment variable (exact match first; case-insensitive on Windows)."""
    source = os.environ if environ is None else environ
    ignore_case = (os.name == 'nt') if case_insensitive is None else bool(case_insensitive)
    if key in source:
        return True, source[key]
    if ignore_case:
        target = key.upper()
        for env_key, env_val in source.items():
            if env_key.upper() == target:
                return True, env_val
    return False, None


def build_isolated_env(
    env_keys: Sequence[str],
    environ: Mapping[str, str] | None = None,
    *,
    case_insensitive: bool | None = None,
    command_id: str | None = None,
) -> dict[str, str]:
    """Filter `environ` strictly by `env_keys` allowlist without leaking or serializing values."""
    source = os.environ if environ is None else environ
    ignore_case = (os.name == 'nt') if case_insensitive is None else bool(case_insensitive)
    folded: dict[str, str] = {}
    if ignore_case:
        for env_key, env_val in source.items():
            folded.setdefault(env_key.upper(), env_val)

    isolated: dict[str, str] = {}
    seen_upper: set[str] = set()
    missing: list[str] = []
    for key in env_keys:
        if key in source:
            found, value = True, source[key]
        elif ignore_case and key.upper() in folded:
            found, value = True, folded[key.upper()]
        else:
            found, value = False, None

        if found and value is not None:
            if ignore_case:
                upper_key = key.upper()
                if upper_key not in seen_upper:
                    seen_upper.add(upper_key)
                    isolated[key] = value
            else:
                isolated[key] = value
        else:
            is_optional = (
                key.upper() in _OPTIONAL_PROFILE_ENV_KEYS_UPPER
                if ignore_case
                else key in _POSIX_OPTIONAL_PROFILE_ENV_KEYS
            )
            if not is_optional:
                missing.append(key)

    if missing:
        prefix = f'{command_id}: ' if command_id else ''
        raise ValueError(f'{prefix}required environment keys missing: {missing}')
    return isolated


def _now():
    return datetime.now(timezone.utc).isoformat()


def _absolute(raw, label):
    if not isinstance(raw, str) or not Path(raw).is_absolute():
        raise ValueError(f'{label} must be an absolute path')
    return Path(raw).resolve()


def validate_evidence_path(path: Path, artifact: dict):
    root = Path(artifact['root']).resolve()
    scopes = [root / p for p in artifact['paths']] if artifact['paths'] is not None else [root]
    if any(path == scope or path.is_relative_to(scope) or scope.is_relative_to(path) for scope in scopes):
        raise ValueError(f'Evidence path overlaps captured artifact scope: {path}')


def validate_manifest(manifest):
    if not isinstance(manifest, dict):
        raise ValueError('manifest must be an object')
    required = ('run_id', 'step_id', 'artifact_id', 'scope', 'packet_version', 'attempt', 'contract_revision', 'verifier', 'verifier_agent_id', 'artifact', 'commands')
    if any(key not in manifest for key in required):
        raise ValueError('manifest missing frozen binding fields')
    if manifest.get('schema_version') != 1 or manifest.get('evidence_level') != 'local_collector_v1':
        raise ValueError('unsupported manifest schema/evidence_level')
    if manifest['scope'] not in ('candidate', 'integrated'):
        raise ValueError('manifest scope must be candidate or integrated')
    for key in ('run_id', 'step_id', 'artifact_id', 'verifier', 'verifier_agent_id'):
        if not isinstance(manifest[key], str) or not manifest[key].strip():
            raise ValueError(f'{key} must be a nonempty string')
    for key in ('packet_version', 'attempt', 'contract_revision'):
        if type(manifest[key]) is not int or manifest[key] < 0:
            raise ValueError(f'{key} must be a nonnegative integer')
    artifact = manifest['artifact']
    if not isinstance(artifact, dict) or any(key not in artifact for key in ('root', 'paths', 'mode', 'manifest', 'baseline_digest')):
        raise ValueError('manifest artifact is not a capture_content snapshot')
    root = _absolute(artifact['root'], 'artifact.root')
    if not root.is_dir():
        raise ValueError('artifact root does not exist')
    paths = artifact['paths']
    if paths is not None and (not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not p or Path(p).is_absolute() or '..' in Path(p).parts or Path(p) == Path('.') for p in paths)):
        raise ValueError('invalid artifact paths')
    commands = manifest['commands']
    if not isinstance(commands, list) or not commands:
        raise ValueError('commands must be nonempty')
    if 'max_parallel' in manifest and manifest['max_parallel'] is not None:
        max_parallel = manifest['max_parallel']
        if type(max_parallel) is not int or max_parallel < 1:
            raise ValueError('max_parallel must be a positive integer')
    required_cmd_keys = {'id', 'argv', 'cwd', 'timeout_sec', 'env_keys', 'criteria'}
    allowed_cmd_keys = required_cmd_keys | {'parallel_group', 'expectation'}
    ids = set()
    for cmd_index, command in enumerate(commands):
        cmd_loc = f'verification_commands[{cmd_index}]'
        if not isinstance(command, dict):
            raise ValueError(
                f'prepare stage validation failed at {cmd_loc}: command fields differ from frozen schema '
                '(expected an object with id, argv, cwd, timeout_sec, env_keys, criteria)'
            )
        missing_keys = sorted(required_cmd_keys - set(command))
        extra_keys = sorted(set(command) - allowed_cmd_keys)
        if missing_keys or extra_keys:
            details = []
            if missing_keys:
                details.append(f'missing={missing_keys}')
            if extra_keys:
                details.append(f'unexpected={extra_keys}')
            raise ValueError(
                f"prepare stage validation failed at {cmd_loc}: command fields differ from frozen schema "
                f"({', '.join(details)}; required={sorted(required_cmd_keys)}, optional=['expectation', 'parallel_group'])"
            )
        identity = command['id']
        if not isinstance(identity, str) or not identity.strip() or identity in ids:
            raise ValueError('command ids must be unique nonempty strings')
        ids.add(identity)
        if 'parallel_group' in command and command['parallel_group'] is not None:
            group = command['parallel_group']
            if not isinstance(group, str) or not group.strip() or '\0' in group:
                raise ValueError(f'{identity}: parallel_group must be a nonempty string or null')
        if 'expectation' in command and command['expectation'] is not None:
            exp_val = command['expectation']
            if not isinstance(exp_val, str) or exp_val not in ALLOWED_COMMAND_EXPECTATIONS:
                raise ValueError(
                    f'prepare stage validation failed at {cmd_loc}.expectation ({identity}.expectation): '
                    f'expectation must be one of {list(ALLOWED_COMMAND_EXPECTATIONS)} (got {exp_val!r})'
                )
        argv = command['argv']
        if not isinstance(argv, list) or not argv or not argv[0] or any(not isinstance(a, str) or '\0' in a for a in argv):
            raise ValueError(f'{identity}: argv must be nonempty string array without NUL')
        raw_cwd = command['cwd']
        cwd_loc = f'{cmd_loc}.cwd ({identity}.cwd)'
        if not isinstance(raw_cwd, str) or not raw_cwd.strip() or '\0' in raw_cwd or not Path(raw_cwd).is_absolute():
            raise ValueError(
                f'prepare stage validation failed at {cwd_loc}: {identity}.cwd must be an absolute path '
                f'to the actual verification directory (got {raw_cwd!r}; expected an absolute directory path '
                f'such as {str(root)!r}, relative paths are never guessed)'
            )
        cwd = Path(raw_cwd).resolve()
        if not cwd.is_dir():
            raise ValueError(
                f'prepare stage validation failed at {cwd_loc}: {identity}: cwd does not exist '
                f'(got {raw_cwd!r}; expected an existing absolute directory path such as {str(root)!r})'
            )
        timeout = command['timeout_sec']
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(f'{identity}: timeout_sec must be finite and positive')
        for field in ('env_keys', 'criteria'):
            values = command[field]
            if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() or '\0' in v for v in values) or len(set(values)) != len(values) or (field == 'criteria' and not values):
                raise ValueError(f'{identity}: invalid {field}')
        if any('=' in key for key in command['env_keys']):
            raise ValueError(f'{identity}: invalid environment key')


def _command_batches(commands: Sequence[dict]) -> list[tuple[str | None, list[tuple[int, dict]]]]:
    """Group consecutive commands sharing a non-empty parallel_group; ungrouped commands act as serial barriers."""
    batches: list[tuple[str | None, list[tuple[int, dict]]]] = []
    for index, command in enumerate(commands):
        group = command.get('parallel_group')
        if group is not None and batches and batches[-1][0] == group:
            batches[-1][1].append((index, command))
        else:
            batches.append((group, [(index, command)]))
    return batches


class _HeartbeatKeepalive:
    """Periodic daemon-side worker heartbeat sender active only while collector commands are running."""

    def __init__(self, url: str, interval_sec: float, active_provider) -> None:
        self._url = url
        self._interval_sec = float(interval_sec)
        self._active_provider = active_provider
        self._stop = threading.Event()
        self._done = threading.Event()
        self._started_monotonic = time.monotonic()
        self._thread = threading.Thread(target=self._loop, name='verify-heartbeat', daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, deadline: float) -> None:
        self._stop.set()
        # Confirm the request has finished before interruptible Thread.join().
        while not self._done.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning('verify heartbeat request is still in flight at the shutdown deadline (%s)', self._url)
                return
            self._done.wait(min(0.1, remaining))
        self._thread.join(timeout=max(0, deadline - time.monotonic()))

    def _send_once(self) -> None:
        active = list(self._active_provider())
        if not active:
            return
        elapsed = round(max(0.0, time.monotonic() - self._started_monotonic), 1)
        summary = f"verify running ({len(active)}): {', '.join(active[:4])}"
        if len(active) > 4:
            summary += f" +{len(active) - 4} more"
        payload = json.dumps(
            {
                'current_task': summary[:200],
                'active_commands': active,
                'elapsed_sec': elapsed,
            },
            ensure_ascii=False,
        ).encode('utf-8')
        req = urllib.request.Request(
            self._url,
            data=payload,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5.0):
                pass
        except Exception as exc:
            logger.warning('verify keepalive heartbeat failed (%s): %s', self._url, exc)

    def _loop(self) -> None:
        try:
            while not self._stop.wait(self._interval_sec):
                self._send_once()
        finally:
            self._done.set()


def _write(path, value):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _log(path):
    sha = hashlib.sha256()
    size = 0
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            size += len(chunk)
            sha.update(chunk)
    return dict(path=str(path), bytes=size, sha256=sha.hexdigest())


def collect(
    manifest_path: Path,
    output_dir: Path,
    *,
    heartbeat_url: str | None = None,
    heartbeat_interval_sec: float = 60.0,
):
    manifest_path, output_dir = Path(manifest_path), Path(output_dir)
    if not manifest_path.is_absolute() or not output_dir.is_absolute():
        raise ValueError('manifest and output-dir must be absolute')
    if heartbeat_url is not None:
        if not isinstance(heartbeat_url, str) or not heartbeat_url.startswith(('http://', 'https://')):
            raise ValueError('heartbeat_url must be an http:// or https:// URL')
        if isinstance(heartbeat_interval_sec, bool) or not math.isfinite(float(heartbeat_interval_sec)) or float(heartbeat_interval_sec) <= 0:
            raise ValueError('heartbeat_interval_sec must be finite and positive')
    manifest_path, output_dir = manifest_path.resolve(strict=True), output_dir.resolve()
    manifest = json.loads(manifest_path.read_text('utf-8'))
    validate_manifest(manifest)
    validate_evidence_path(manifest_path, manifest['artifact'])
    validate_evidence_path(output_dir, manifest['artifact'])
    command_envs = [
        build_isolated_env(command['env_keys'], os.environ, command_id=command['id'])
        for command in manifest['commands']
    ]
    max_parallel = int(manifest.get('max_parallel') or 1)
    output_dir.mkdir(parents=True)  # Existing evidence directories are never reused.
    receipt_path = output_dir / 'receipt.json'
    receipt = dict(schema_version=1, evidence_level='local_collector_v1', manifest_digest=digest(manifest), status='running', started_at=_now(), ended_at=None, artifact_before_digest=None, artifact_after_digest=None, commands=[], error=None)
    receipt_lock = threading.Lock()
    start_order = threading.Condition(receipt_lock)
    cancel = threading.Event()
    active_ids: set[str] = set()

    def _active() -> list[str]:
        with receipt_lock:
            return sorted(active_ids)

    keepalive = _HeartbeatKeepalive(
        heartbeat_url,
        float(heartbeat_interval_sec),
        _active,
    ) if heartbeat_url else None

    def _persist() -> None:
        with receipt_lock:
            _write(receipt_path, receipt)

    def _cancel_running_commands() -> None:
        cancel.set()
        with start_order:
            start_order.notify_all()

    def _run_one(index: int, command: dict) -> None:
        out = output_dir / f'{index:04d}.stdout'
        err = output_dir / f'{index:04d}.stderr'
        command_error = None
        exit_code = ended_at = duration_ms = None
        exp = command_expectation(command)
        status = 'finished'
        with start_order:
            # Evidence is an ordered prefix, even when threads begin out of manifest order.
            start_order.wait_for(lambda: cancel.is_set() or index == len(receipt['commands']))
            if cancel.is_set():
                return
            current = dict(
                command_id=command['id'], expectation=exp, expectation_met=None,
                status='running', started_at=_now(), ended_at=None, duration_ms=None, exit_code=None,
                stdout=dict(path=str(out), bytes=None, sha256=None),
                stderr=dict(path=str(err), bytes=None, sha256=None),
            )
            receipt['commands'].append(current)
            start_order.notify_all()
        t0 = time.monotonic()
        try:
            with receipt_lock:
                _write(receipt_path, receipt)
                active_ids.add(command['id'])
            with out.open('xb') as stdout, err.open('xb') as stderr:
                exit_code = run_owned(command['argv'], command['cwd'], command_envs[index], command['timeout_sec'], stdout, stderr, cancel=cancel)
            ended_at = _now()
            duration_ms = int(round(max(0.0, time.monotonic() - t0) * 1000))
        except BaseException as exc:
            command_error = exc
            status = exc.status if isinstance(exc, ProcessFailure) else ('cancelled' if isinstance(exc, KeyboardInterrupt) else 'collection_failed')
            if isinstance(exc, ProcessFailure):
                exit_code = exc.exit_code
            raise
        finally:
            # Partial bytes remain evidence even when launch, wait, or collection fails.
            with receipt_lock:
                active_ids.discard(command['id'])
            try:
                captured_logs = {}
                for name, path in (('stdout', out), ('stderr', err)):
                    if path.is_file():
                        captured_logs[name] = _log(path)
                exp_met = (
                    expectation_satisfied(exp, exit_code)
                    if status == 'finished'
                    else None
                )
                with receipt_lock:
                    current.update(
                        captured_logs,
                        status=status,
                        ended_at=ended_at,
                        duration_ms=duration_ms,
                        exit_code=exit_code,
                        expectation_met=exp_met,
                    )
                    _write(receipt_path, receipt)
            except BaseException as capture_error:
                with receipt_lock:
                    current.update(status='collection_failed', ended_at=None, exit_code=exit_code, expectation_met=None)
                raise ProcessFailure('collection_failed', f'primary={command_error!r}; capture={capture_error!r}', exit_code) from capture_error

    _persist()
    if keepalive is not None:
        keepalive.start()
    try:
        receipt['artifact_before_digest'] = digest(recapture(manifest['artifact']))
        if receipt['artifact_before_digest'] != digest(manifest['artifact']):
            raise ProcessFailure('artifact_changed', 'source checkpoint differs before execution')
        _persist()
        for group, batch in _command_batches(manifest['commands']):
            if group is None or max_parallel <= 1 or len(batch) <= 1:
                for index, command in batch:
                    _run_one(index, command)
            else:
                futures = []
                interrupted = None
                workers = min(max_parallel, len(batch))
                jobs = iter(batch)
                pending = set()
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    while True:
                        try:
                            if interrupted is None:
                                for _ in range(workers - len(pending)):
                                    job = next(jobs, None)
                                    if job is None:
                                        break
                                    future = pool.submit(_run_one, *job)
                                    futures.append(future)
                                    pending.add(future)
                            if not pending:
                                break
                            # Admit more work only on the main thread, where console interrupts arrive.
                            time.sleep(0.02)
                            pending = {future for future in pending if not future.done()}
                        except KeyboardInterrupt as exc:
                            if interrupted is None:
                                interrupted = exc
                                _cancel_running_commands()
                if interrupted is not None:
                    failures = []
                    for future in futures:
                        failure = future.exception()
                        if isinstance(failure, ProcessFailure) and failure.status == 'cleanup_failed':
                            raise failure from interrupted
                        if failure is not None and not (
                            isinstance(failure, KeyboardInterrupt) or
                            isinstance(failure, ProcessFailure) and failure.status == 'cancelled'
                        ):
                            failures.append(failure)
                    if failures:
                        raise failures[0] from interrupted
                    raise interrupted
                for future in futures:
                    future.result()

        receipt['artifact_after_digest'] = digest(recapture(manifest['artifact']))
        if receipt['artifact_after_digest'] != digest(manifest['artifact']):
            raise ProcessFailure('artifact_changed', 'source checkpoint differs after execution')
        receipt['status'] = 'finished'
        receipt['ended_at'] = _now()
    except BaseException as exc:
        receipt['status'] = exc.status if isinstance(exc, ProcessFailure) else ('cancelled' if isinstance(exc, KeyboardInterrupt) else 'collection_failed')
        receipt['error'] = f'{type(exc).__name__}: {exc}'
        receipt['ended_at'] = None
    finally:
        if keepalive is not None:
            stop_deadline = time.monotonic() + _KEEPALIVE_STOP_TIMEOUT_SEC
            while True:
                try:
                    keepalive.stop(stop_deadline)
                    break
                except KeyboardInterrupt as exc:
                    if receipt['status'] == 'finished':
                        receipt.update(status='cancelled', ended_at=None, error=f'{type(exc).__name__}: {exc}')
    _persist()
    return receipt


def _timestamp(value, label):
    if not isinstance(value, str):
        raise ValueError(f'{label}: timestamp missing')
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f'{label}: invalid timestamp') from exc
    if result.tzinfo is None:
        raise ValueError(f'{label}: timezone missing')
    return result


def validate_receipt(
    manifest: dict,
    receipt_path: Path,
    *,
    require_success: bool,
    recapture_fn=None,
    check_current_tree: bool = True,
    forbid_fail_before_fix: bool = False,
):
    validate_manifest(manifest)
    path = Path(receipt_path)
    if not path.is_absolute():
        raise ValueError('receipt path must be absolute')
    path = path.resolve(strict=True)
    validate_evidence_path(path, manifest['artifact'])
    try:
        receipt = json.loads(path.read_text('utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'invalid receipt: {path}: {exc}') from exc
    if not isinstance(receipt, dict) or receipt.get('schema_version') != 1 or receipt.get('evidence_level') != 'local_collector_v1' or receipt.get('manifest_digest') != digest(manifest):
        raise ValueError('receipt manifest identity mismatch')
    start = _timestamp(receipt.get('started_at'), 'receipt.started_at')
    status = receipt.get('status')
    allowed = {'running', 'finished', 'startup_failed', 'timeout', 'cancelled', 'collection_failed', 'cleanup_failed', 'descendants_alive', 'artifact_changed'}
    if status not in allowed:
        raise ValueError('invalid receipt status')
    finished = status == 'finished'
    end = _timestamp(receipt.get('ended_at'), 'receipt.ended_at') if finished else None
    if finished:
        if end < start or receipt.get('error') is not None:
            raise ValueError('invalid finished receipt timing/error')
    elif receipt.get('ended_at') is not None:
        raise ValueError('incomplete receipt cannot have completion timestamp')
    commands = receipt.get('commands')
    if not isinstance(commands, list) or len(commands) > len(manifest['commands']):
        raise ValueError('receipt commands differ from manifest')
    evidence = [path]
    all_success = True
    unmet_reasons: list[str] = []
    previous_batch_end = start
    batches = _command_batches(manifest['commands'])
    batch_cursor = 0
    current_batch_index = -1
    current_batch_ends: list[datetime | None] = []
    batch_index_by_cmd: list[int] = []
    for b_idx, (_group, items) in enumerate(batches):
        for _cmd_idx, _cmd in items:
            batch_index_by_cmd.append(b_idx)

    for index, record in enumerate(commands):
        b_idx = batch_index_by_cmd[index]
        if b_idx != current_batch_index:
            if current_batch_index >= 0:
                if any(item is None for item in current_batch_ends):
                    previous_batch_end = None
                else:
                    previous_batch_end = max(current_batch_ends)  # type: ignore[type-var]
            current_batch_index = b_idx
            current_batch_ends = []
            batch_cursor = b_idx
        manifest_cmd = manifest['commands'][index]
        if not isinstance(record, dict) or record.get('command_id') != manifest_cmd['id']:
            raise ValueError('receipt command order/identity mismatch')
        expected_mode = command_expectation(manifest_cmd)
        if forbid_fail_before_fix and expected_mode == 'fail_before_fix':
            raise ValueError(
                f"command {manifest_cmd['id']!r} uses expectation='fail_before_fix', "
                "which is reserved for repro_baseline and cannot satisfy a PASS verification gate"
            )
        if 'expectation' in record and record['expectation'] is not None and record['expectation'] != expected_mode:
            raise ValueError('receipt command expectation differs from manifest')
        command_start = _timestamp(record.get('started_at'), 'command.started_at')
        if previous_batch_end is None or command_start < previous_batch_end or (end is not None and command_start > end) or record.get('status') not in allowed:
            raise ValueError('invalid command timing/status')
        command_finished = record['status'] == 'finished'
        code = record.get('exit_code')
        if code is not None and (not isinstance(code, int) or isinstance(code, bool)):
            raise ValueError('invalid command exit_code')
        if command_finished:
            command_end = _timestamp(record.get('ended_at'), 'command.ended_at')
            if code is None or command_end < command_start or (end is not None and command_end > end):
                raise ValueError('finished command lacks real exit/timestamps')
            current_batch_ends.append(command_end)
        elif record.get('ended_at') is not None:
            raise ValueError('incomplete command has completion timestamp')
        else:
            current_batch_ends.append(None)
        cmd_satisfied = command_finished and expectation_satisfied(expected_mode, code)
        if 'expectation_met' in record and record['expectation_met'] is not None:
            if not isinstance(record['expectation_met'], bool) or (command_finished and record['expectation_met'] != cmd_satisfied):
                raise ValueError('receipt command expectation_met mismatch')
        if not cmd_satisfied:
            unmet_reasons.append(
                f"{manifest_cmd['id']}(expectation={expected_mode!r}, status={record['status']!r}, exit_code={code!r})"
            )
        all_success = all_success and cmd_satisfied
        for name in ('stdout', 'stderr'):
            log = record.get(name)
            if not isinstance(log, dict) or set(log) != {'path', 'bytes', 'sha256'}:
                raise ValueError('invalid output record')
            output = _absolute(log['path'], 'output.path')
            if output.parent != path.parent or output.name != f'{index:04d}.{name}':
                raise ValueError('output path escapes collector directory or differs from command')
            if output.exists() and not output.is_file():
                raise ValueError('output path is not a regular file')
            if output.is_file():
                if log['bytes'] is None and log['sha256'] is None and not command_finished:
                    pass  # Forced collector death can leave raw files before digest capture.
                elif log != _log(output):
                    raise ValueError('output digest/size mismatch')
                evidence.append(output)
            elif log['bytes'] is not None or log['sha256'] is not None or command_finished:
                raise ValueError('recorded output is missing')
    del batch_cursor
    if finished and (len(commands) != len(manifest['commands']) or any(c['status'] != 'finished' for c in commands)):
        raise ValueError('finished receipt has incomplete commands')
    expected = digest(manifest['artifact'])
    if finished and (receipt.get('artifact_before_digest') != expected or receipt.get('artifact_after_digest') != expected):
        raise ValueError('source checkpoint mismatch')
    if require_success:
        if not finished or not all_success:
            detail = f": {', '.join(unmet_reasons)}" if unmet_reasons else ''
            raise ValueError(f'receipt does not prove complete successful command collection{detail}')
        if check_current_tree and digest((recapture_fn or recapture)(manifest['artifact'])) != expected:
            raise ValueError('current source checkpoint mismatch')
    return evidence


def extract_repro_baseline(
    receipt_path: Path | str,
    manifest: dict[str, Any] | None = None,
    *,
    check_current_tree: bool = False,
    recapture_fn=None,
) -> dict[str, Any]:
    """Validate a Red-to-Green reproduction baseline receipt and return SHA-256-bound metadata.

    Requires at least one finished command with ``expectation == "fail_before_fix"`` and a
    real non-zero exit code (``exit_code != 0``), rejecting vacuous exit-0 runs.
    """
    path = Path(receipt_path)
    if not path.is_absolute():
        raise ValueError('repro_baseline receipt path must be absolute')
    resolved_path = path.resolve(strict=True)
    if not resolved_path.is_file():
        raise ValueError(f'repro_baseline receipt file not found: {resolved_path}')

    if manifest is not None:
        if not has_fail_before_fix_commands(manifest):
            raise ValueError(
                "repro_baseline manifest must declare at least one command with expectation='fail_before_fix'"
            )
        validate_receipt(
            manifest,
            resolved_path,
            require_success=True,
            recapture_fn=recapture_fn,
            check_current_tree=check_current_tree,
        )
        raw_bytes = resolved_path.read_bytes()
        receipt = json.loads(raw_bytes.decode('utf-8'))
        target_records = [
            {**rec, 'expectation': command_expectation(manifest['commands'][idx])}
            for idx, rec in enumerate(receipt['commands'])
            if command_expectation(manifest['commands'][idx]) == 'fail_before_fix'
        ]
    else:
        raw_bytes = resolved_path.read_bytes()
        try:
            receipt = json.loads(raw_bytes.decode('utf-8'))
        except ValueError as exc:
            raise ValueError(f'invalid repro_baseline receipt JSON: {resolved_path}: {exc}') from exc
        if (
            not isinstance(receipt, dict)
            or receipt.get('schema_version') != 1
            or receipt.get('evidence_level') != 'local_collector_v1'
        ):
            raise ValueError('invalid repro_baseline receipt schema/evidence_level')
        if receipt.get('status') != 'finished' or receipt.get('error') is not None:
            raise ValueError(f"repro_baseline receipt is not finished (status={receipt.get('status')!r})")
        start = _timestamp(receipt.get('started_at'), 'receipt.started_at')
        end = _timestamp(receipt.get('ended_at'), 'receipt.ended_at')
        if end < start:
            raise ValueError('invalid finished receipt timing/error')
        before_d = receipt.get('artifact_before_digest')
        after_d = receipt.get('artifact_after_digest')
        if not isinstance(before_d, str) or not before_d or before_d != after_d:
            raise ValueError('repro_baseline source checkpoint mismatch during execution')
        commands = receipt.get('commands')
        if not isinstance(commands, list) or not commands:
            raise ValueError('repro_baseline receipt has no command records')
        target_records = []
        for idx, rec in enumerate(commands):
            if not isinstance(rec, dict) or rec.get('status') != 'finished':
                raise ValueError('repro_baseline receipt has incomplete command')
            cmd_id = rec.get('command_id')
            if not isinstance(cmd_id, str) or not cmd_id.strip():
                raise ValueError('repro_baseline command_id missing')
            code = rec.get('exit_code')
            if code is None or isinstance(code, bool) or not isinstance(code, int):
                raise ValueError('repro_baseline command lacks real integer exit_code')
            c_start = _timestamp(rec.get('started_at'), 'command.started_at')
            c_end = _timestamp(rec.get('ended_at'), 'command.ended_at')
            if c_start < start or c_end < c_start or c_end > end:
                raise ValueError('invalid command timing/status')
            for stream_name in ('stdout', 'stderr'):
                log = rec.get(stream_name)
                if not isinstance(log, dict) or set(log) != {'path', 'bytes', 'sha256'}:
                    raise ValueError('invalid output record')
                out_file = _absolute(log['path'], 'output.path')
                if out_file.parent != resolved_path.parent or out_file.name != f'{idx:04d}.{stream_name}':
                    raise ValueError('output path escapes collector directory or differs from command')
                if not out_file.is_file() or log != _log(out_file):
                    raise ValueError('output digest/size mismatch')
            rec_exp = rec.get('expectation') or 'fail_before_fix'
            if rec_exp not in ALLOWED_COMMAND_EXPECTATIONS:
                raise ValueError(f'invalid command expectation {rec_exp!r}')
            if not expectation_satisfied(rec_exp, code):
                raise ValueError(
                    f"repro_baseline command {cmd_id!r} failed expectation={rec_exp!r} with exit_code={code}"
                )
            if rec_exp == 'fail_before_fix':
                target_records.append({**rec, 'expectation': 'fail_before_fix'})
        if not target_records:
            raise ValueError(
                "repro_baseline receipt must contain at least one command with expectation='fail_before_fix'"
            )

    receipt_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    primary = target_records[0]
    return {
        'receipt_file': str(resolved_path),
        'sha256': receipt_sha256,
        'manifest_digest': receipt['manifest_digest'],
        'command_id': primary['command_id'],
        'exit_code': primary['exit_code'],
        'expectation': 'fail_before_fix',
        'captured_at': receipt['ended_at'],
        'commands': [
            {
                'command_id': rec['command_id'],
                'exit_code': rec['exit_code'],
                'expectation': rec['expectation'],
                'duration_ms': rec.get('duration_ms'),
            }
            for rec in target_records
        ],
    }


def main():
    import signal

    def cancel_signal(signum, frame):
        raise KeyboardInterrupt(f'collector received signal {signum}')

    signal.signal(signal.SIGBREAK if os.name == 'nt' else signal.SIGTERM, cancel_signal)
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--heartbeat-url', default=None, type=str)
    parser.add_argument('--heartbeat-interval-sec', default=60.0, type=float)
    args = parser.parse_args()
    try:
        receipt = collect(
            args.manifest,
            args.output_dir,
            heartbeat_url=args.heartbeat_url,
            heartbeat_interval_sec=args.heartbeat_interval_sec,
        )
    except (OSError, ValueError) as exc:
        print(json.dumps(dict(status='collection_failed', error=str(exc)[:1000]), ensure_ascii=True))
        return 1
    resolved_receipt = args.output_dir.resolve() / 'receipt.json'
    receipt_sha256 = hashlib.sha256(resolved_receipt.read_bytes()).hexdigest()
    print(json.dumps(dict(
        status=receipt['status'],
        receipt_path=str(resolved_receipt),
        receipt_sha256=receipt_sha256,
        manifest_digest=receipt['manifest_digest'],
    ), ensure_ascii=True))
    all_met = (
        receipt['status'] == 'finished'
        and bool(receipt['commands'])
        and all(
            expectation_satisfied(c.get('expectation') or 'pass', c['exit_code'])
            for c in receipt['commands']
        )
    )
    return 0 if all_met else 1


if __name__ == '__main__':
    sys.exit(main())
