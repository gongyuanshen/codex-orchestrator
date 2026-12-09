"""Backend-owned content captures, using the existing workspace scan boundary."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any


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


def _scan_dir_under_root(
    root: Path,
    target: Path,
    *,
    triignore: Any,
    exclude_dirs: frozenset[str],
    is_reparse: Any,
    sha256_file: Any,
    deadline: float | None = None,
) -> dict[str, str]:
    """Walk target under root applying root-relative POSIX paths to root's triignore matcher."""
    _check_deadline(deadline)
    rel_target = target.relative_to(root).as_posix()
    if _is_dir_excluded(rel_target, triignore):
        return {}
    manifest: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(target):
        _check_deadline(deadline)
        parent = Path(dirpath)
        rel_dir = parent.relative_to(root).as_posix()
        kept_dirs: list[str] = []
        for idx, d in enumerate(sorted(dirnames)):
            if (idx & 63) == 0:
                _check_deadline(deadline)
            if d in exclude_dirs or is_reparse(parent / d):
                continue
            rel_d = f'{rel_dir}/{d}'
            if triignore.matches(rel_d, is_dir=True):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            _check_deadline(deadline)
            full_path = parent / fname
            if is_reparse(full_path):
                continue
            rel_posix = f'{rel_dir}/{fname}'
            if triignore.matches(rel_posix, is_dir=False):
                continue
            manifest[rel_posix] = sha256_file(full_path)
    return manifest


def _scan_snapshot_files_bounded(
    root: Path,
    *,
    exclude_root_files: Iterable[str],
    triignore: Any,
    exclude_dirs: frozenset[str],
    is_reparse: Any,
    sha256_file: Any,
    deadline: float,
) -> dict[str, str]:
    """Deadline-bounded mirror of workspace_mgr._scan_snapshot_files with identical exclusion rules."""
    _check_deadline(deadline)
    manifest: dict[str, str] = {}
    if not root.exists():
        return manifest
    excluded_root = frozenset(exclude_root_files)
    for dirpath, dirnames, filenames in os.walk(root):
        _check_deadline(deadline)
        parent = Path(dirpath)
        rel_dir = parent.relative_to(root)
        is_root = rel_dir == Path('.')
        rel_dir_posix = '' if is_root else rel_dir.as_posix()
        kept_dirs: list[str] = []
        for idx, d in enumerate(sorted(dirnames)):
            if (idx & 63) == 0:
                _check_deadline(deadline)
            if d in exclude_dirs or is_reparse(parent / d):
                continue
            rel_d = d if is_root else f'{rel_dir_posix}/{d}'
            if triignore.matches(rel_d, is_dir=True):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            _check_deadline(deadline)
            if is_root and fname in excluded_root:
                continue
            full_path = parent / fname
            if is_reparse(full_path):
                continue
            rel_posix = fname if is_root else f'{rel_dir_posix}/{fname}'
            if triignore.matches(rel_posix, is_dir=False):
                continue
            manifest[rel_posix] = sha256_file(full_path)
    return manifest


def capture_content(root: Path, *, paths: list[str] | None = None,
                    mode: str = 'snapshot', baseline: dict | None = None,
                    deadline: float | None = None) -> dict[str, Any]:
    from orchestrator.workspace_mgr import (
        _scan_snapshot_files,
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
                matches = _scan_dir_under_root(
                    root,
                    target,
                    triignore=triignore,
                    exclude_dirs=SNAPSHOT_EXCLUDE_DIRS,
                    is_reparse=_is_reparse_or_symlink,
                    sha256_file=hash_file,
                    deadline=deadline,
                )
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
        manifest = _scan_snapshot_files_bounded(
            root,
            exclude_root_files=ENV_FILENAMES,
            triignore=triignore,
            exclude_dirs=SNAPSHOT_EXCLUDE_DIRS,
            is_reparse=_is_reparse_or_symlink,
            sha256_file=hash_file,
            deadline=deadline,
        )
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


def evidence_current(manifest: list[dict[str, str]]) -> bool:
    for item in manifest:
        path = Path(item['path'])
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item['sha256']:
            return False
    return True
