"""Conservative ownership normalization shared by workflow admission and hints."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any

FROZEN_PACKET_PRODUCER = 'frozen_packet'
_FINAL_INTEGRATION_KINDS = frozenset({'final_integration'})
_FINAL_INTEGRATION_KEYS = frozenset({'__final_integration__'})


def _normalize_scope_entry(root: Path, raw: str, *, check_hardlinks: bool) -> str:
    if not isinstance(raw, str) or not raw.strip() or '\0' in raw:
        raise ValueError('Ownership paths must be non-empty relative strings')
    path = PureWindowsPath(raw)
    if path.is_absolute() or path.drive or '..' in path.parts:
        raise ValueError('Ownership paths must remain relative to the project')
    parts = []
    for part in path.parts:
        if any(char in part for char in '*?['):
            break
        if part.endswith((' ', '.')) or ':' in part:
            raise ValueError('Ambiguous Windows ownership path alias: ' + raw)
        parts.append(part)
    target = root.joinpath(*parts).resolve(strict=False)
    if not target.is_relative_to(root):
        raise ValueError('Ownership path alias escapes the project: ' + raw)
    if check_hardlinks:
        # Hard links are distinct pathnames for the same writable file identity.
        if target.is_file() and target.stat().st_nlink > 1:
            raise ValueError('Hard-linked ownership alias cannot be proven exclusive: ' + raw)
        if target.is_dir():
            from orchestrator.workspace_mgr import SNAPSHOT_EXCLUDE_DIRS
            for directory, dirs, files in os.walk(target, followlinks=False):
                dirs[:] = [name for name in dirs if name not in SNAPSHOT_EXCLUDE_DIRS]
                for name in files:
                    member = Path(directory) / name
                    if member.is_file() and member.stat().st_nlink > 1:
                        raise ValueError('Hard-linked ownership alias cannot be proven exclusive: ' + str(member))
    return target.relative_to(root).as_posix().casefold()


def _lexical_scope_entry(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or '\0' in raw:
        raise ValueError('Ownership paths must be non-empty relative strings')
    path = PureWindowsPath(raw)
    if path.is_absolute() or path.drive or '..' in path.parts:
        raise ValueError('Ownership paths must remain relative to the project')
    parts: list[str] = []
    for part in path.parts:
        if part in ('', '.'):
            continue
        if any(char in part for char in '*?['):
            break
        if part.endswith((' ', '.')) or ':' in part:
            raise ValueError('Ambiguous Windows ownership path alias: ' + raw)
        parts.append(part)
    return PurePosixPath(*parts).as_posix().casefold() if parts else '.'


def ownership_scopes(root: Path, paths: list[str]) -> list[str]:
    resolved_root = root.resolve(strict=True)
    result = [
        _normalize_scope_entry(resolved_root, raw, check_hardlinks=True)
        for raw in paths
    ]
    return sorted(set(result))


def readonly_scopes(root: Path | None, paths: Sequence[str] | None) -> list[str]:
    """Normalize ``shared_readonly_paths`` with case-folding, parent-child, and wildcard prefixes."""
    if not paths:
        return []
    if root is None:
        return sorted({_lexical_scope_entry(raw) for raw in paths})
    resolved_root = root.resolve(strict=True)
    return sorted({
        _normalize_scope_entry(resolved_root, raw, check_hardlinks=False)
        for raw in paths
    })


def overlap(left: list[str], right: list[str]) -> tuple[str, str] | None:
    for a in left:
        for b in right:
            if a == '.' or b == '.' or a == b or a.startswith(b + '/') or b.startswith(a + '/'):
                return a, b
    return None


def contains(scopes: list[str], path: str) -> bool:
    path = path.replace('\\', '/').casefold()
    return any(scope == '.' or path == scope or path.startswith(scope + '/') for scope in scopes)


def _parse_glob_segment_tokens(seg: str) -> list[tuple[Any, ...]]:
    tokens: list[tuple[Any, ...]] = []
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if ch == '*':
            if not tokens or tokens[-1] != ('*',):
                tokens.append(('*',))
            i += 1
        elif ch == '?':
            tokens.append(('?',))
            i += 1
        elif ch == '[':
            end = seg.find(']', i + 1)
            if end == -1:
                tokens.append(('lit', '['))
                i += 1
            else:
                body = seg[i + 1:end]
                negated = False
                if body.startswith(('!', '^')):
                    negated = True
                    body = body[1:]
                chars: set[str] = set()
                k = 0
                m = len(body)
                while k < m:
                    if k + 2 < m and body[k + 1] == '-':
                        start_ord = ord(body[k])
                        end_ord = ord(body[k + 2])
                        lo, hi = (start_ord, end_ord) if start_ord <= end_ord else (end_ord, start_ord)
                        for code_pt in range(lo, hi + 1):
                            chars.add(chr(code_pt))
                        k += 3
                    else:
                        chars.add(body[k])
                        k += 1
                if not chars and not negated:
                    tokens.append(('empty',))
                else:
                    tokens.append(('set', frozenset(chars), negated))
                i = end + 1
        else:
            tokens.append(('lit', ch))
            i += 1
    return tokens


def _glob_tokens_compatible(ta: tuple[Any, ...], tb: tuple[Any, ...]) -> bool:
    ka, kb = ta[0], tb[0]
    if ka == 'empty' or kb == 'empty':
        return False
    if ka == '?' or kb == '?':
        return True
    if ka == 'lit' and kb == 'lit':
        return ta[1] == tb[1]
    if ka == 'lit' and kb == 'set':
        return (ta[1] in tb[1]) != tb[2]
    if ka == 'set' and kb == 'lit':
        return (tb[1] in ta[1]) != ta[2]
    # Both are character sets
    ca, na = ta[1], ta[2]
    cb, nb = tb[1], tb[2]
    if not na and not nb:
        return bool(ca & cb)
    if not na and nb:
        return bool(ca - cb)
    if na and not nb:
        return bool(cb - ca)
    return True


def _segment_globs_intersect(seg_a: str, seg_b: str) -> bool:
    a = _parse_glob_segment_tokens(seg_a.casefold())
    b = _parse_glob_segment_tokens(seg_b.casefold())
    la, lb = len(a), len(b)
    visited: set[tuple[int, int]] = set()
    stack: list[tuple[int, int]] = [(0, 0)]
    while stack:
        i, j = stack.pop()
        if (i, j) in visited:
            continue
        visited.add((i, j))
        if i == la and j == lb:
            return True
        if i < la and a[i][0] == '*':
            stack.append((i + 1, j))
            if j < lb and b[j][0] != 'empty':
                stack.append((i, j + 1))
        if j < lb and b[j][0] == '*':
            stack.append((i, j + 1))
            if i < la and a[i][0] != 'empty':
                stack.append((i + 1, j))
        if i < la and j < lb and a[i][0] != '*' and b[j][0] != '*':
            if _glob_tokens_compatible(a[i], b[j]):
                stack.append((i + 1, j + 1))
    return False


def _path_globs_intersect(segs_a: tuple[str, ...], segs_b: tuple[str, ...]) -> bool:
    la, lb = len(segs_a), len(segs_b)
    visited: set[tuple[int, int]] = set()
    stack: list[tuple[int, int]] = [(0, 0)]
    while stack:
        i, j = stack.pop()
        if (i, j) in visited:
            continue
        visited.add((i, j))
        if i == la and j == lb:
            return True
        if i < la and segs_a[i] == '**':
            stack.append((i + 1, j))
            if j < lb:
                stack.append((i, j + 1))
        if j < lb and segs_b[j] == '**':
            stack.append((i, j + 1))
            if i < la:
                stack.append((i + 1, j))
        if i < la and j < lb and segs_a[i] != '**' and segs_b[j] != '**':
            if _segment_globs_intersect(segs_a[i], segs_b[j]):
                stack.append((i + 1, j + 1))
    return False


def _normalize_readonly_glob_rule(
    resolved_root: Path | None,
    raw: str,
) -> tuple[str, tuple[str, ...]]:
    if not isinstance(raw, str) or not raw.strip() or '\0' in raw:
        raise ValueError('Ownership paths must be non-empty relative strings')
    path = PureWindowsPath(raw.strip())
    if path.is_absolute() or path.drive or '..' in path.parts:
        raise ValueError('Ownership paths must remain relative to the project')
    clean_parts = [p for p in path.parts if p not in ('', '.')]
    prefix_parts: list[str] = []
    tail_start = len(clean_parts)
    for idx, part in enumerate(clean_parts):
        if any(ch in part for ch in '*?['):
            tail_start = idx
            break
        if part.endswith((' ', '.')) or ':' in part:
            raise ValueError('Ambiguous Windows ownership path alias: ' + raw)
        prefix_parts.append(part)
    if resolved_root is not None and prefix_parts:
        target = resolved_root.joinpath(*prefix_parts).resolve(strict=False)
        if not target.is_relative_to(resolved_root):
            raise ValueError('Ownership path alias escapes the project: ' + raw)
        rel_prefix = target.relative_to(resolved_root).as_posix().casefold()
        norm_prefix = [] if rel_prefix == '.' else rel_prefix.split('/')
    else:
        norm_prefix = [p.casefold() for p in prefix_parts]

    norm_tail: list[str] = []
    for part in clean_parts[tail_start:]:
        folded = part.casefold()
        if folded == '**' and norm_tail and norm_tail[-1] == '**':
            continue
        norm_tail.append(folded)
    all_segs = tuple([*norm_prefix, *norm_tail]) or ('**',)
    return '/'.join(all_segs), all_segs


def _prepare_readonly_matchers(
    resolved_root: Path | None,
    shared_readonly_paths: Sequence[str],
) -> tuple[list[str], list[tuple[str, tuple[str, ...]]]]:
    non_glob_raw: list[str] = []
    glob_rules: dict[str, tuple[str, ...]] = {}
    for raw in shared_readonly_paths:
        if not isinstance(raw, str) or not raw.strip() or '\0' in raw:
            raise ValueError('Ownership paths must be non-empty relative strings')
        if any(ch in raw for ch in '*?['):
            label, segs = _normalize_readonly_glob_rule(resolved_root, raw)
            glob_rules[label] = segs
        else:
            non_glob_raw.append(raw)
    non_glob_scopes = readonly_scopes(resolved_root, non_glob_raw) if non_glob_raw else []
    sorted_globs = [(k, glob_rules[k]) for k in sorted(glob_rules)]
    return non_glob_scopes, sorted_globs


def _owner_scopes_with_dir_hints(
    resolved_root: Path | None,
    raw_paths: Sequence[str],
) -> tuple[list[str], set[str]]:
    forced_dirs: set[str] = set()
    scopes: set[str] = set()
    for raw in raw_paths:
        is_dir_hint = any(ch in raw for ch in '*?[') or raw.strip().endswith(('/', '\\'))
        if resolved_root is None:
            sc = _lexical_scope_entry(raw)
        else:
            sc = _normalize_scope_entry(resolved_root, raw, check_hardlinks=True)
        scopes.add(sc)
        if is_dir_hint:
            forced_dirs.add(sc)
    return sorted(scopes), forced_dirs


def _match_owner_against_readonly(
    resolved_root: Path | None,
    owner_scopes_list: list[str],
    forced_dir_scopes: set[str],
    non_glob_ro_scopes: list[str],
    glob_ro_rules: list[tuple[str, tuple[str, ...]]],
) -> tuple[str, str] | None:
    if non_glob_ro_scopes:
        direct_hit = overlap(owner_scopes_list, non_glob_ro_scopes)
        if direct_hit is not None:
            return direct_hit
    if not glob_ro_rules:
        return None
    for o_scope in owner_scopes_list:
        if o_scope == '.':
            owner_pats: list[tuple[str, ...]] = [('**',)]
        else:
            o_segs = tuple(o_scope.split('/'))
            is_dir_scope = o_scope in forced_dir_scopes
            if not is_dir_scope:
                if resolved_root is not None and (resolved_root / o_scope).exists():
                    is_dir_scope = (resolved_root / o_scope).is_dir()
                else:
                    last_seg = o_segs[-1]
                    is_dir_scope = ('.' not in last_seg) or last_seg.startswith('.')
            owner_pats = [o_segs, (*o_segs, '**')] if is_dir_scope else [o_segs]
        for ro_label, ro_segs in glob_ro_rules:
            ro_pats = [ro_segs, (*ro_segs, '**')] if ro_segs[-1] != '**' else [ro_segs]
            if any(_path_globs_intersect(op, rp) for op in owner_pats for rp in ro_pats):
                return o_scope, ro_label
    return None


def readonly_ownership_overlap(
    root: Path,
    owner_paths: Sequence[str],
    shared_readonly_paths: Sequence[str] | None,
) -> tuple[str, str] | None:
    """Return ``(owner_scope, readonly_scope)`` if ``owner_paths`` overlaps ``shared_readonly_paths``."""
    if not shared_readonly_paths or not owner_paths:
        return None
    resolved_root = root.resolve(strict=True)
    owner_sc, forced_dirs = _owner_scopes_with_dir_hints(resolved_root, owner_paths)
    non_glob_ro, glob_ro = _prepare_readonly_matchers(resolved_root, shared_readonly_paths)
    return _match_owner_against_readonly(
        resolved_root, owner_sc, forced_dirs, non_glob_ro, glob_ro
    )


def _is_integration_step_like(step: Mapping[str, Any]) -> bool:
    return (
        step.get('kind') in _FINAL_INTEGRATION_KINDS
        or step.get('step_key') in _FINAL_INTEGRATION_KEYS
    )


def detect_readonly_ownership_conflicts(
    root: Path | None,
    file_ownership: Mapping[str, Sequence[str]] | None,
    shared_readonly_paths: Sequence[str] | None,
    *,
    steps: Sequence[Mapping[str, Any]] | None = None,
    capture_invalid_paths: bool = False,
) -> list[dict[str, Any]]:
    """Detect overlaps between ``file_ownership`` entries and ``shared_readonly_paths``.

    Returns structured conflict items with ``reason="readonly_path_conflict"`` suitable for
    ``plan_readiness`` and dispatch admission gates.
    """
    if not shared_readonly_paths or not isinstance(file_ownership, Mapping):
        return []
    conflicts: list[dict[str, Any]] = []
    try:
        resolved_root = root.resolve(strict=True) if root is not None else None
        non_glob_ro, glob_ro = _prepare_readonly_matchers(resolved_root, shared_readonly_paths)
    except (OSError, ValueError) as exc:
        if not capture_invalid_paths:
            raise
        return [{
            'reason': 'readonly_path_conflict',
            'detail': f'Invalid shared_readonly_paths: {exc}',
            'paths': list(shared_readonly_paths),
        }]
    if not non_glob_ro and not glob_ro:
        return []

    def _owner_scopes(raw_paths: Any) -> tuple[list[str], set[str]] | None:
        if (
            not isinstance(raw_paths, (list, tuple))
            or not raw_paths
            or any(not isinstance(p, str) or not p.strip() for p in raw_paths)
        ):
            return None
        return _owner_scopes_with_dir_hints(resolved_root, list(raw_paths))

    checked_owners: set[str] = set()
    if steps is not None:
        for step in steps:
            if not isinstance(step, Mapping) or _is_integration_step_like(step):
                continue
            owner = step.get('owner')
            if not isinstance(owner, str) or not owner.strip():
                continue
            checked_owners.add(owner)
            raw_paths = file_ownership.get(owner)
            try:
                parsed_owner = _owner_scopes(raw_paths)
            except (OSError, ValueError) as exc:
                if not capture_invalid_paths:
                    raise
                entry: dict[str, Any] = {
                    'reason': 'invalid_ownership_scope',
                    'owner': owner,
                    'detail': str(exc),
                }
                if step.get('id'):
                    entry['step_id'] = step['id']
                if step.get('step_key'):
                    entry['step_key'] = step['step_key']
                conflicts.append(entry)
                continue
            if not parsed_owner:
                continue
            owner_sc, forced_dirs = parsed_owner
            hit = _match_owner_against_readonly(
                resolved_root, owner_sc, forced_dirs, non_glob_ro, glob_ro
            )
            if hit is not None:
                entry = {
                    'reason': 'readonly_path_conflict',
                    'owner': owner,
                    'owner_scope': hit[0],
                    'readonly_scope': hit[1],
                    'paths': [hit[0], hit[1]],
                }
                if step.get('id'):
                    entry['step_id'] = step['id']
                if step.get('step_key'):
                    entry['step_key'] = step['step_key']
                conflicts.append(entry)

    for owner in sorted(file_ownership.keys()):
        if not isinstance(owner, str) or owner in checked_owners:
            continue
        raw_paths = file_ownership.get(owner)
        try:
            parsed_owner = _owner_scopes(raw_paths)
        except (OSError, ValueError) as exc:
            if not capture_invalid_paths:
                raise
            conflicts.append({
                'reason': 'invalid_ownership_scope',
                'owner': owner,
                'detail': str(exc),
            })
            continue
        if not parsed_owner:
            continue
        owner_sc, forced_dirs = parsed_owner
        hit = _match_owner_against_readonly(
            resolved_root, owner_sc, forced_dirs, non_glob_ro, glob_ro
        )
        if hit is not None:
            conflicts.append({
                'reason': 'readonly_path_conflict',
                'owner': owner,
                'owner_scope': hit[0],
                'readonly_scope': hit[1],
                'paths': [hit[0], hit[1]],
            })
    return conflicts


def _compile_readonly_glob(pattern: str) -> re.Pattern[str]:
    norm = pattern.replace('\\', '/').strip()
    while norm.startswith('./'):
        norm = norm[2:]
    norm = norm.strip('/')
    out: list[str] = ['^']
    i = 0
    n = len(norm)
    while i < n:
        ch = norm[i]
        if ch == '*':
            if i + 1 < n and norm[i + 1] == '*':
                if i + 2 < n and norm[i + 2] == '/':
                    out.append('(?:.+/)?')
                    i += 3
                    continue
                out.append('.*')
                i += 2
                continue
            out.append('[^/]*')
        elif ch == '?':
            out.append('[^/]')
        elif ch == '[':
            end = norm.find(']', i + 1)
            if end != -1:
                out.append(norm[i:end + 1])
                i = end + 1
                continue
            out.append(r'\[')
        else:
            out.append(re.escape(ch))
        i += 1
    out.append('$')
    return re.compile(''.join(out), re.IGNORECASE)


def find_readonly_violations(
    root: Path | None,
    changed_paths: Iterable[str],
    shared_readonly_paths: Sequence[str] | None,
) -> list[str]:
    """Return sorted changed relative file paths that touch ``shared_readonly_paths``."""
    if not shared_readonly_paths:
        return []
    resolved_root = root.resolve(strict=True) if root is not None else None
    non_glob_rules: list[str] = []
    glob_patterns: list[re.Pattern[str]] = []
    for raw_rule in shared_readonly_paths:
        if not isinstance(raw_rule, str) or not raw_rule.strip():
            continue
        clean_rule = raw_rule.strip()
        if any(ch in clean_rule for ch in '*?['):
            win_rule = PureWindowsPath(clean_rule)
            if win_rule.is_absolute() or win_rule.drive or '..' in win_rule.parts:
                raise ValueError('Ownership paths must remain relative to the project')
            glob_patterns.append(_compile_readonly_glob(clean_rule))
        else:
            non_glob_rules.append(clean_rule)

    ro_scopes = readonly_scopes(resolved_root, non_glob_rules) if non_glob_rules else []
    if not ro_scopes and not glob_patterns:
        return []

    violations: dict[str, str] = {}
    for raw_changed in changed_paths:
        if not isinstance(raw_changed, str) or not raw_changed.strip():
            continue
        kept_raw = raw_changed.strip()
        win_path = PureWindowsPath(kept_raw)
        if win_path.is_absolute() or win_path.drive or '..' in win_path.parts:
            violations.setdefault(kept_raw.replace('\\', '/').casefold(), kept_raw)
            continue
        if resolved_root is not None:
            resolved_target = resolved_root.joinpath(*win_path.parts).resolve(strict=False)
            if not resolved_target.is_relative_to(resolved_root):
                violations.setdefault(kept_raw.replace('\\', '/').casefold(), kept_raw)
                continue
            rel_posix = resolved_target.relative_to(resolved_root).as_posix()
        else:
            clean_parts = [p for p in win_path.parts if p not in ('', '.')]
            rel_posix = PurePosixPath(*clean_parts).as_posix() if clean_parts else '.'
        folded = rel_posix.casefold()
        hit = bool(ro_scopes and contains(ro_scopes, folded))
        if not hit and glob_patterns:
            parts = [seg for seg in rel_posix.split('/') if seg and seg != '.']
            prefixes = ['/'.join(parts[:idx]) for idx in range(1, len(parts) + 1)] or [rel_posix]
            hit = any(rx.match(candidate) for rx in glob_patterns for candidate in prefixes)
        if hit:
            violations.setdefault(folded, kept_raw)
    return [violations[k] for k in sorted(violations)]


find_readonly_path_violations = find_readonly_violations


def validate_interface_contract_dependencies(
    interface_contracts: Sequence[Mapping[str, Any]] | None,
    steps: Sequence[Mapping[str, Any]],
    *,
    frozen_sentinel: str = FROZEN_PACKET_PRODUCER,
) -> list[dict[str, Any]]:
    """Verify every consumer step transitively depends on its contract's ``producer_step_key``.

    Contracts with an empty ``producer_step_key`` or ``producer_step_key == "frozen_packet"``
    do not require a producer step dependency. Supports ``step["dependencies"]`` referencing
    either step ``id``s or ``step_key``s so both persisted steps and pre-save ``wave_items`` work.
    """
    if not interface_contracts:
        return []

    by_id: dict[str, Mapping[str, Any]] = {}
    by_key: dict[str, Mapping[str, Any]] = {}
    for step in steps:
        if not isinstance(step, Mapping) or _is_integration_step_like(step):
            continue
        sid = step.get('id')
        skey = step.get('step_key')
        if isinstance(sid, str) and sid.strip():
            by_id[sid.strip()] = step
        if isinstance(skey, str) and skey.strip():
            by_key[skey.strip()] = step

    ancestor_cache: dict[str, set[str]] = {}

    def _ancestor_keys_for(consumer_key: str) -> set[str]:
        if consumer_key in ancestor_cache:
            return ancestor_cache[consumer_key]
        consumer_step = by_key.get(consumer_key)
        if consumer_step is None:
            return set()
        found_keys: set[str] = set()
        visited_refs: set[str] = set()
        raw_deps = consumer_step.get('dependencies')
        pending = list(raw_deps) if isinstance(raw_deps, (list, tuple)) else []
        while pending:
            ref = pending.pop()
            if not isinstance(ref, str) or not ref.strip():
                continue
            clean_ref = ref.strip()
            if clean_ref in visited_refs:
                continue
            visited_refs.add(clean_ref)
            dep_step = by_id.get(clean_ref) or by_key.get(clean_ref)
            if dep_step is None:
                continue
            dep_key = dep_step.get('step_key')
            if isinstance(dep_key, str) and dep_key.strip():
                found_keys.add(dep_key.strip())
            nested = dep_step.get('dependencies')
            if isinstance(nested, (list, tuple)):
                pending.extend(nested)
        ancestor_cache[consumer_key] = found_keys
        return found_keys

    mismatches: list[dict[str, Any]] = []
    for index, contract in enumerate(interface_contracts):
        if not isinstance(contract, Mapping):
            continue
        raw_cid = contract.get('id')
        contract_id = (
            raw_cid.strip()
            if isinstance(raw_cid, str) and raw_cid.strip()
            else f'contract_{index + 1}'
        )
        raw_producer = contract.get('producer_step_key')
        producer_key = raw_producer.strip() if isinstance(raw_producer, str) else ''
        if not producer_key or producer_key == frozen_sentinel:
            continue
        raw_consumers = contract.get('consumer_step_keys')
        if not isinstance(raw_consumers, (list, tuple)):
            continue
        producer_step = by_key.get(producer_key)
        for raw_consumer in raw_consumers:
            if not isinstance(raw_consumer, str) or not raw_consumer.strip():
                continue
            consumer_key = raw_consumer.strip()
            if consumer_key == producer_key:
                continue
            consumer_step = by_key.get(consumer_key)
            if consumer_step is None:
                continue
            ancestors = _ancestor_keys_for(consumer_key)
            if producer_step is None or producer_key not in ancestors:
                entry: dict[str, Any] = {
                    'reason': 'unmet_interface_producer_dependency',
                    'contract_id': contract_id,
                    'producer_step_key': producer_key,
                    'consumer_step_key': consumer_key,
                    'step_key': consumer_key,
                    'missing_producer_step': producer_step is None,
                }
                if consumer_step.get('id'):
                    entry['step_id'] = consumer_step['id']
                if producer_step is not None and producer_step.get('id'):
                    entry['producer_step_id'] = producer_step['id']
                mismatches.append(entry)
    return mismatches
