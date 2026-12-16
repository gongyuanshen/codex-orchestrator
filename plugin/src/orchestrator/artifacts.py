"""Backend-owned content captures, using the existing workspace scan boundary."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path, PurePosixPath
from typing import Any

INVALIDATION_RECEIPT_MISSING = 'receipt_missing'
INVALIDATION_CONTENT_CHANGED = 'content_changed'
INVALIDATION_DEPENDENCY_CHANGED = 'dependency_changed'
INVALIDATION_CATEGORIES: tuple[str, ...] = (
    INVALIDATION_RECEIPT_MISSING,
    INVALIDATION_CONTENT_CHANGED,
    INVALIDATION_DEPENDENCY_CHANGED,
)


class CaptureDeadlineExceeded(RuntimeError):
    """Raised when a bounded content capture exceeds its monotonic deadline."""


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise CaptureDeadlineExceeded('Content capture exceeded deadline')


# 64 KiB: a deadline is checked between chunks, so a large file cannot overrun it by a full MiB read.
_BOUNDED_HASH_CHUNK = 1 << 16


def _sha256_file_bounded(path: Path, deadline: float | None) -> str:
    """Same digest as workspace_mgr._sha256_file, checking ``deadline`` between 64 KiB chunks."""
    h = hashlib.sha256()
    with path.open('rb') as fh:
        while True:
            _check_deadline(deadline)
            chunk = fh.read(_BOUNDED_HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def git(root: Path, *args: str, timeout: float | None = None) -> str:
    flags = int(getattr(subprocess, 'CREATE_NO_WINDOW', 0)) if os.name == 'nt' else 0
    p = subprocess.run(
        ['git', '-C', str(root), *args],
        capture_output=True,
        check=True,
        stdin=subprocess.DEVNULL,
        creationflags=flags,
        timeout=timeout,
    )
    return p.stdout.decode('utf-8').strip()


def _is_dir_excluded(rel_posix: str, triignore: Any) -> bool:
    parts = PurePosixPath(rel_posix).parts
    for idx in range(1, len(parts) + 1):
        if triignore.matches('/'.join(parts[:idx]), is_dir=True):
            return True
    return False


def capture_content(root: Path, *, paths: list[str] | None = None,
                    mode: str = 'snapshot', baseline: dict | None = None,
                    deadline: float | None = None) -> dict[str, Any]:
    from orchestrator.workspace_mgr import (
        _scan_snapshot_files,
        _snapshot_entries,
        _is_reparse_or_symlink,
        _sha256_file,
        _read_triignore,
        _parse_triignore,
        ENV_FILENAMES,
        SNAPSHOT_EXCLUDE_DIRS,
    )
    _check_deadline(deadline)
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Artifact scope root must be a directory')
    triignore = _parse_triignore(_read_triignore(root))
    # Bounded captures also check the deadline inside a single large file, not only between files.
    hash_file = _sha256_file if deadline is None else (lambda path: _sha256_file_bounded(path, deadline))

    def scan_directory(directory: Path, prefix: str) -> dict[str, str]:
        entries = _snapshot_entries(directory, ENV_FILENAMES, triignore, prefix=prefix,
                                    check_deadline=lambda: _check_deadline(deadline))
        return {rel: hash_file(Path(entry.path)) for rel, entry in entries if not entry.is_dir(follow_symlinks=False)}
    manifest = {}
    normalized = None
    if paths is not None:
        if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not p.strip() for p in paths):
            raise ValueError('Artifact scope paths must be a nonempty list of relative paths')
        normalized = []
        selected = {}
        for raw in paths:
            _check_deadline(deadline)
            relative = Path(raw)
            if relative.is_absolute() or '..' in relative.parts or relative == Path('.'):
                raise ValueError(f'Artifact scope escapes project: {raw}')
            target = root / relative
            if any(part in SNAPSHOT_EXCLUDE_DIRS for part in relative.parts) or (len(relative.parts) == 1 and relative.name in ENV_FILENAMES):
                raise ValueError(f'Artifact scope is excluded from source scanning: {raw}')
            if not target.resolve(strict=False).is_relative_to(root):
                raise ValueError(f'Artifact scope escapes project: {raw}')
            if any(_is_reparse_or_symlink(part) for part in (target, *target.parents) if part != root and part.is_relative_to(root)):
                raise ValueError(f'Artifact scope contains a symbolic link: {raw}')
            name = relative.as_posix()
            normalized.append(name)
            if target.is_dir():
                matches = {} if _is_dir_excluded(name, triignore) else scan_directory(target, name + '/')
            elif target.is_file():
                _check_deadline(deadline)
                matches = {} if triignore.is_rel_path_excluded(name) else {name: hash_file(target)}
            elif target.exists():
                raise ValueError(f'Artifact scope is not a regular file or directory: {raw}')
            else:
                matches = {}
            selected.update(matches or {name: None})
        manifest = selected
        normalized = sorted(set(normalized))
    elif deadline is None:
        manifest = _scan_snapshot_files(root, exclude_root_files=ENV_FILENAMES, triignore=triignore)
    else:
        manifest = scan_directory(root, '')
    result = {'root': str(root), 'mode': mode, 'paths': normalized,
              'manifest': dict(sorted(manifest.items())), 'baseline_digest': digest(baseline or {})}
    if mode == 'git_clone':
        def _git_bounded(*git_args: str) -> str:
            if deadline is None:
                return git(root, *git_args)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureDeadlineExceeded('Content capture exceeded deadline')
            try:
                return git(root, *git_args, timeout=remaining)
            except subprocess.TimeoutExpired as exc:
                raise CaptureDeadlineExceeded('Content capture exceeded deadline') from exc

        if _git_bounded('status', '--porcelain'):
            raise ValueError('Git candidate must have a clean working tree')
        result['source_commit'] = _git_bounded('rev-parse', 'HEAD')
        result['branch'] = _git_bounded('rev-parse', '--abbrev-ref', 'HEAD')
    return result


def recapture(descriptor: dict[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
    result = capture_content(
        Path(descriptor['root']),
        paths=descriptor['paths'],
        mode=descriptor['mode'],
        deadline=deadline,
    )
    # The baseline is immutable metadata, not the WorkspaceManager's later merge baseline.
    result['baseline_digest'] = descriptor['baseline_digest']
    return result


def capture_evidence(paths: list[str]) -> list[dict[str, str]]:
    if not isinstance(paths, list) or not paths:
        raise ValueError('Verification requires actual evidence files')
    result = []
    for raw in paths:
        path = Path(raw).resolve(strict=True)
        if not path.is_file():
            raise ValueError(f'Evidence must be a file: {path}')
        result.append({'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    return result


def diagnose_evidence_manifest(
    manifest: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Classify receipt/evidence file validity (P1-2 ``receipt_missing`` diagnostic)."""
    if not isinstance(manifest, Sequence) or not manifest:
        return {
            'ok': False,
            'category': INVALIDATION_RECEIPT_MISSING,
            'missing_files': [],
            'missing_receipt_files': [],
            'tampered_files': [],
            'issues': [{'reason': 'empty_evidence_manifest'}],
            'detail': 'Verification evidence manifest is missing or empty; re-run verification into persistent tri_state/.',
        }

    missing_files: list[str] = []
    missing_receipt_files: list[str] = []
    tampered_files: list[str] = []
    issues: list[dict[str, Any]] = []

    for item in manifest:
        if not isinstance(item, Mapping) or not isinstance(item.get('path'), str) or not isinstance(item.get('sha256'), str):
            issues.append({'reason': 'malformed_evidence_item', 'item': dict(item) if isinstance(item, Mapping) else repr(item)})
            continue
        raw_path = item['path']
        path = Path(raw_path)
        is_receipt = item.get('kind') == 'verification_receipt' or path.name == 'receipt.json'
        try:
            exists_regular = path.is_file()
        except OSError:
            exists_regular = False
        if not exists_regular:
            missing_files.append(raw_path)
            if is_receipt:
                missing_receipt_files.append(raw_path)
            issues.append({
                'path': raw_path,
                'kind': 'verification_receipt' if is_receipt else (item.get('kind') or 'evidence'),
                'reason': 'missing',
            })
            continue
        try:
            resolved = path.resolve(strict=True)
            if resolved != path:
                tampered_files.append(raw_path)
                issues.append({
                    'path': raw_path,
                    'kind': 'verification_receipt' if is_receipt else (item.get('kind') or 'evidence'),
                    'reason': 'redirected_path',
                })
                continue
            live_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            missing_files.append(raw_path)
            if is_receipt:
                missing_receipt_files.append(raw_path)
            issues.append({
                'path': raw_path,
                'kind': 'verification_receipt' if is_receipt else (item.get('kind') or 'evidence'),
                'reason': 'unreadable',
                'error': str(exc),
            })
            continue
        if live_sha != item['sha256']:
            tampered_files.append(raw_path)
            issues.append({
                'path': raw_path,
                'kind': 'verification_receipt' if is_receipt else (item.get('kind') or 'evidence'),
                'reason': 'sha256_mismatch',
                'expected_sha256': item['sha256'],
                'actual_sha256': live_sha,
            })

    ok = not issues
    if ok:
        detail = 'All verification receipts and evidence files are present and match recorded SHA-256 digests.'
    else:
        parts: list[str] = []
        if missing_receipt_files:
            parts.append(f"receipt missing ({len(missing_receipt_files)}): {', '.join(missing_receipt_files[:5])}")
        other_missing = [p for p in missing_files if p not in set(missing_receipt_files)]
        if other_missing:
            parts.append(f"evidence output missing ({len(other_missing)}): {', '.join(other_missing[:5])}")
        if tampered_files:
            parts.append(f"receipt/evidence modified ({len(tampered_files)}): {', '.join(tampered_files[:5])}")
        if not parts:
            parts.append('malformed evidence manifest entry')
        detail = '; '.join(parts)
    return {
        'ok': ok,
        'category': None if ok else INVALIDATION_RECEIPT_MISSING,
        'missing_files': missing_files,
        'missing_receipt_files': missing_receipt_files,
        'tampered_files': tampered_files,
        'issues': issues,
        'detail': detail,
    }


def diagnose_content_drift(
    descriptor: Mapping[str, Any],
    live_descriptor: Mapping[str, Any] | None = None,
    *,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Classify source content drift vs frozen artifact descriptor (P1-2 ``content_changed`` diagnostic)."""
    manifest_file = descriptor.get('verification_manifest_path')
    if isinstance(manifest_file, str) and manifest_file.strip():
        mpath = Path(manifest_file)
        if not mpath.is_file():
            return {
                'ok': False,
                'category': INVALIDATION_RECEIPT_MISSING,
                'changed_paths': [],
                'added_paths': [],
                'modified_paths': [],
                'deleted_paths': [],
                'source_commit_changed': False,
                'missing_manifest_path': manifest_file,
                'detail': f'Frozen verification manifest is missing: {manifest_file}',
            }
        expected_mdigest = descriptor.get('verification_manifest_digest')
        if isinstance(expected_mdigest, str) and expected_mdigest:
            try:
                loaded_manifest = json.loads(mpath.read_text(encoding='utf-8'))
                if digest(loaded_manifest) != expected_mdigest:
                    return {
                        'ok': False,
                        'category': INVALIDATION_RECEIPT_MISSING,
                        'changed_paths': [],
                        'added_paths': [],
                        'modified_paths': [],
                        'deleted_paths': [],
                        'source_commit_changed': False,
                        'tampered_manifest_path': manifest_file,
                        'detail': f'Frozen verification manifest digest changed on disk: {manifest_file}',
                    }
            except (OSError, ValueError) as exc:
                return {
                    'ok': False,
                    'category': INVALIDATION_RECEIPT_MISSING,
                    'changed_paths': [],
                    'added_paths': [],
                    'modified_paths': [],
                    'deleted_paths': [],
                    'source_commit_changed': False,
                    'tampered_manifest_path': manifest_file,
                    'detail': f'Frozen verification manifest unreadable: {manifest_file} ({exc})',
                }

    try:
        live = (
            dict(live_descriptor)
            if live_descriptor is not None
            else recapture(dict(descriptor), deadline=deadline)
        )
    except CaptureDeadlineExceeded:
        raise
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        return {
            'ok': False,
            'category': INVALIDATION_CONTENT_CHANGED,
            'changed_paths': [],
            'added_paths': [],
            'modified_paths': [],
            'deleted_paths': [],
            'source_commit_changed': False,
            'error': str(exc),
            'detail': f'Content changed or working tree invalid: {exc}',
        }

    before_map = descriptor.get('manifest') if isinstance(descriptor.get('manifest'), Mapping) else {}
    after_map = live.get('manifest') if isinstance(live.get('manifest'), Mapping) else {}
    added_paths: list[str] = []
    modified_paths: list[str] = []
    deleted_paths: list[str] = []
    for rel in sorted(set(before_map) | set(after_map)):
        b_val = before_map.get(rel)
        a_val = after_map.get(rel)
        if b_val == a_val:
            continue
        if b_val is None and a_val is not None:
            added_paths.append(rel)
        elif b_val is not None and a_val is None:
            deleted_paths.append(rel)
        else:
            modified_paths.append(rel)
    changed_paths = sorted(set(added_paths) | set(modified_paths) | set(deleted_paths))
    commit_changed = (
        descriptor.get('mode') == 'git_clone'
        and 'source_commit' in descriptor
        and 'source_commit' in live
        and descriptor.get('source_commit') != live.get('source_commit')
    )
    ok = not changed_paths and not commit_changed
    if ok:
        detail = 'Source tree content matches captured artifact.'
    else:
        parts = []
        if changed_paths:
            preview = ', '.join(changed_paths[:10])
            suffix = f' (+{len(changed_paths) - 10} more)' if len(changed_paths) > 10 else ''
            parts.append(f'content changed in {len(changed_paths)} file(s): {preview}{suffix}')
        if commit_changed:
            parts.append(
                f"git commit changed ({descriptor.get('source_commit')} -> {live.get('source_commit')})"
            )
        detail = '; '.join(parts)
    return {
        'ok': ok,
        'category': None if ok else INVALIDATION_CONTENT_CHANGED,
        'changed_paths': changed_paths,
        'added_paths': added_paths,
        'modified_paths': modified_paths,
        'deleted_paths': deleted_paths,
        'source_commit_changed': commit_changed,
        'detail': detail,
    }


def diagnose_dependency_drift(
    *,
    recorded_dependencies: Mapping[str, Mapping[str, Any]] | None = None,
    current_steps_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    recorded_contract_digests: Mapping[str, str | None] | None = None,
    current_contract_digests: Mapping[str, str | None] | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Classify upstream step or contract file drift (P1-2 ``dependency_changed`` diagnostic)."""
    stale_dependencies: list[dict[str, Any]] = []
    if isinstance(recorded_dependencies, Mapping) and recorded_dependencies:
        steps_lookup = current_steps_by_id if isinstance(current_steps_by_id, Mapping) else {}
        for dep_id in sorted(recorded_dependencies):
            frozen = recorded_dependencies[dep_id]
            if not isinstance(frozen, Mapping):
                continue
            current_step = steps_lookup.get(dep_id)
            if not isinstance(current_step, Mapping):
                stale_dependencies.append({
                    'dependency_id': dep_id,
                    'reason': 'dependency_missing',
                })
                continue
            changed_fields: list[str] = []
            if current_step.get('state') is not None and current_step.get('state') != 'done':
                changed_fields.append(f"state={current_step.get('state')!r}")
            for field in ('packet_version', 'contract_revision', 'attempt', 'owner_agent_id', 'verifier_agent_id'):
                if field in frozen and field in current_step and current_step[field] != frozen[field]:
                    changed_fields.append(field)
            if 'handoff_digest' in frozen and isinstance(current_step.get('checkpoint'), Mapping):
                live_h_digest = digest(current_step['checkpoint'].get('handoff'))
                if live_h_digest != frozen['handoff_digest']:
                    changed_fields.append('handoff_digest')
            if 'wave_handoff_digest' in frozen and isinstance(current_step.get('checkpoint'), Mapping):
                live_wh_digest = digest(current_step['checkpoint'].get('wave_handoff_pack'))
                if live_wh_digest != frozen['wave_handoff_digest']:
                    changed_fields.append('wave_handoff_digest')
            if changed_fields:
                stale_dependencies.append({
                    'dependency_id': dep_id,
                    'step_key': current_step.get('step_key'),
                    'reason': 'dependency_contract_or_delivery_changed',
                    'changed_fields': changed_fields,
                })

    changed_contract_files: list[str] = []
    if isinstance(recorded_contract_digests, Mapping) and recorded_contract_digests:
        resolved_root = root.resolve(strict=False) if root is not None else None
        for rel_key in sorted(recorded_contract_digests):
            expected_hash = recorded_contract_digests[rel_key]
            if isinstance(current_contract_digests, Mapping) and rel_key in current_contract_digests:
                actual_hash = current_contract_digests[rel_key]
            elif resolved_root is not None:
                candidate_file = (resolved_root / Path(rel_key)).resolve(strict=False)
                if not candidate_file.is_relative_to(resolved_root) or not candidate_file.is_file():
                    actual_hash = None
                else:
                    actual_hash = hashlib.sha256(candidate_file.read_bytes()).hexdigest()
            else:
                continue
            if actual_hash != expected_hash:
                changed_contract_files.append(rel_key)

    ok = not stale_dependencies and not changed_contract_files
    if ok:
        detail = 'All upstream dependencies and interface contract digests remain current.'
    else:
        parts = []
        if stale_dependencies:
            labels = [
                f"{item.get('step_key') or item['dependency_id']}({','.join(item.get('changed_fields') or [item['reason']])})"
                for item in stale_dependencies
            ]
            parts.append(f"upstream dependency changed: {', '.join(labels)}")
        if changed_contract_files:
            parts.append(f"upstream contract file digest changed: {', '.join(changed_contract_files)}")
        detail = '; '.join(parts)
    return {
        'ok': ok,
        'category': None if ok else INVALIDATION_DEPENDENCY_CHANGED,
        'stale_dependencies': stale_dependencies,
        'changed_contract_files': changed_contract_files,
        'detail': detail,
    }


def diagnose_verification_invalidation(
    *,
    evidence_manifest: Sequence[Mapping[str, Any]] | None = None,
    descriptor: Mapping[str, Any] | None = None,
    live_descriptor: Mapping[str, Any] | None = None,
    recorded_dependencies: Mapping[str, Mapping[str, Any]] | None = None,
    current_steps_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    recorded_contract_digests: Mapping[str, str | None] | None = None,
    current_contract_digests: Mapping[str, str | None] | None = None,
    root: Path | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Unified P1-2 verification invalidation report separating receipt_missing, content_changed, and dependency_changed."""
    categories: list[str] = []
    details: list[str] = []

    receipt_check = (
        diagnose_evidence_manifest(evidence_manifest)
        if evidence_manifest is not None
        else None
    )
    if receipt_check is not None and not receipt_check['ok']:
        cat = receipt_check['category'] or INVALIDATION_RECEIPT_MISSING
        if cat not in categories:
            categories.append(cat)
        details.append(f'[{cat}] {receipt_check["detail"]}')

    content_check = (
        diagnose_content_drift(descriptor, live_descriptor, deadline=deadline)
        if descriptor is not None
        else None
    )
    if content_check is not None and not content_check['ok']:
        cat = content_check['category'] or INVALIDATION_CONTENT_CHANGED
        if cat not in categories:
            categories.append(cat)
        details.append(f'[{cat}] {content_check["detail"]}')

    has_dep_inputs = (
        recorded_dependencies is not None
        or recorded_contract_digests is not None
    )
    dependency_check = (
        diagnose_dependency_drift(
            recorded_dependencies=recorded_dependencies,
            current_steps_by_id=current_steps_by_id,
            recorded_contract_digests=recorded_contract_digests,
            current_contract_digests=current_contract_digests,
            root=root,
        )
        if has_dep_inputs
        else None
    )
    if dependency_check is not None and not dependency_check['ok']:
        cat = dependency_check['category'] or INVALIDATION_DEPENDENCY_CHANGED
        if cat not in categories:
            categories.append(cat)
        details.append(f'[{cat}] {dependency_check["detail"]}')

    ok = not categories
    return {
        'ok': ok,
        'categories': categories,
        'primary_category': categories[0] if categories else None,
        'receipt_check': receipt_check,
        'content_check': content_check,
        'dependency_check': dependency_check,
        'summary': 'Verification evidence is current.' if ok else ' | '.join(details),
    }


def evidence_current(manifest: list[dict[str, str]]) -> bool:
    return bool(diagnose_evidence_manifest(manifest)['ok'])
