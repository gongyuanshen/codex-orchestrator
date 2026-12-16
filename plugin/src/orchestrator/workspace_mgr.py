"""Isolated workspace manager for git clone --local and non-git snapshot fallback."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Executor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache, cached_property
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from orchestrator.config import Settings
from orchestrator.db import Database, NotFoundError, resolve_execution_root

logger = logging.getLogger(__name__)

try:
    import _winapi
except ImportError:  # pragma: no cover - non-Windows fallback
    _winapi = None  # type: ignore[assignment]

VALID_DEP_MODES = frozenset({"none", "link_ro_cache", "fresh_venv_uv", "copy"})
VALID_MERGE_STRATEGIES = frozenset({"merge", "cherry-pick"})
VALID_GIT_BACKENDS = frozenset({"auto", "clone", "worktree"})
WORKTREE_COPY_HINT = "Make the ignore rule available to the linked checkout (for example, commit it) or use git_backend='clone'."

WORKSPACES_DIRNAME = ".swarm-workspaces"
EXCLUDE_ENTRY = ".swarm-workspaces/"
TRIIGNORE_FILENAME = ".triignore"
SNAPSHOT_EXCLUDE_DIRS = frozenset(
    {
        WORKSPACES_DIRNAME,
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "bin",
        "obj",
        "dist",
        "build",
        "out",
        "target",
        ".tox",
        ".nox",
        ".coverage",
        "htmlcov",
        ".gradle",
        ".next",
        ".nuxt",
        ".turbo",
        ".parcel-cache",
    }
)
ENV_FILENAMES = (".env", ".env.local")
DEP_DIRNAMES = (".venv", "node_modules")

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


class WorkspaceError(RuntimeError):
    """Base error for isolated workspace operations."""


class WorkspaceCleanupGuardError(WorkspaceError):
    """Raised when workspace_cleanup refuses deletion of an unmerged or dirty workspace."""


class WorkspaceConflictError(WorkspaceError):
    """Raised when a merge or state transition fails due to conflicts or dirty state."""


class WorkspaceGitError(WorkspaceError):
    """Raised when a git subprocess returns an unexpected failure."""


def _subprocess_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


def _run_cmd(
    args: list[str],
    *,
    cwd: Path | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess safely on Windows with UTF-8 output decoding."""
    proc = subprocess.run(
        args,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        creationflags=_subprocess_flags(),
    )
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip()
        raise WorkspaceGitError(f"Command {' '.join(args)} failed ({proc.returncode}): {msg}")
    return proc


def _run_git(
    repo_dir: Path,
    *args: str,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return _run_cmd(["git", "-C", str(repo_dir), *args], check=check)


def _run_git_readonly(
    repo_dir: Path,
    *args: str,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Read-only git query disabling optional index.lock refreshes and fsmonitor on Windows."""
    return _run_cmd(
        ["git", "--no-optional-locks", "-C", str(repo_dir), "-c", "core.fsmonitor=false", *args],
        check=check,
    )


def _sanitize_segment(raw: str, fallback: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("-", raw.strip()).strip("-.")
    # Prevent git ref rules issues such as '..' or '.lock' suffix.
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "-")
    if cleaned.endswith(".lock"):
        cleaned = cleaned[:-5] + "-lock"
    return cleaned or fallback


def _short_run_id(run_id: str) -> str:
    s = _sanitize_segment(run_id, "run")
    if s.startswith("run_") and len(s) > 4:
        return s[:12]
    return s[:12]


def _win32_sha256(path: str) -> str:
    import win32file

    # Open only for the duration of the read: even a delete-shared handle can block an editor's replace.
    try:
        handle = win32file.CreateFile(
            path, win32file.GENERIC_READ,
            win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE | win32file.FILE_SHARE_DELETE,
            None, win32file.OPEN_EXISTING, win32file.FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        try:
            h = hashlib.sha256()
            while True:
                code, chunk = win32file.ReadFile(handle, 65536)
                if code:
                    raise OSError(None, "Incomplete synchronous snapshot read", path, code)
                h.update(chunk)
                if len(chunk) < 65536:
                    return h.hexdigest()
        finally:
            handle.Close()
    except win32file.error as exc:
        raise OSError(None, exc.strerror, path, exc.winerror) from exc


def _sha256_file(path: Path) -> str:
    if os.name == "nt":
        return _win32_sha256(str(path))
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _hardlink_or_copy(src: str, dst: str) -> str:
    """Link file as hardlink when possible on same volume, falling back to copy2."""
    try:
        os.link(src, dst)
        return dst
    except OSError:
        return shutil.copy2(src, dst)


def _unlink_reparse_point(path: Path) -> bool:
    """Safely remove a directory junction or symlink without deleting target contents."""
    try:
        is_junction = hasattr(path, "is_junction") and path.is_junction()
    except OSError:
        is_junction = False
    if is_junction:
        os.rmdir(path)
        return True
    if path.is_symlink():
        try:
            path.unlink()
        except IsADirectoryError:
            os.rmdir(path)
        return True
    return False


def _onexc_remove_readonly(func: Any, path: str, exc: BaseException) -> None:
    """Clear Windows read-only attribute (e.g. .git/objects/*) before retrying deletion."""
    p = Path(path)
    try:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    try:
        if p.parent.exists():
            os.chmod(p.parent, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    except OSError:
        pass
    func(path)


def _rmtree_safe(root: Path) -> None:
    """Remove a directory tree cleanly on Windows without following junctions or failing on readonly files."""
    if not root.exists() and not root.is_symlink():
        return
    if _unlink_reparse_point(root):
        return

    # Pre-detach any dependency junctions/symlinks so rmtree never recurses into shared caches.
    for dep_name in DEP_DIRNAMES:
        dep_path = root / dep_name
        if dep_path.is_symlink() or (hasattr(dep_path, "is_junction") and dep_path.is_junction()):
            _unlink_reparse_point(dep_path)

    for attempt in range(6):
        if not root.exists() and not root.is_symlink():
            return
        try:
            shutil.rmtree(root, onexc=_onexc_remove_readonly)
            return
        except PermissionError:
            if attempt >= 5:
                raise
            time.sleep(0.05 * (attempt + 1))
        except OSError as exc:
            if getattr(exc, "winerror", None) in {5, 32, 145} and attempt < 5:
                time.sleep(0.05 * (attempt + 1))
                continue
            raise


def _append_git_exclude_entries(git_dir: Path, entries: list[str]) -> Path:
    """Idempotently append exclude rules to <git_dir>/info/exclude without touching .gitignore."""
    exclude_path = git_dir / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    if exclude_path.exists():
        existing_text = exclude_path.read_text(encoding="utf-8", errors="replace")
    else:
        existing_text = ""

    existing_lines = {line.strip().rstrip("/") for line in existing_text.splitlines() if line.strip()}
    missing = [e for e in entries if e.strip().rstrip("/") not in existing_lines]
    if missing:
        prefix = ""
        if existing_text and not existing_text.endswith(("\n", "\r")):
            prefix = "\n"
        new_text = existing_text + prefix + "\n".join(missing) + "\n"
        exclude_path.write_text(new_text, encoding="utf-8")
    return exclude_path


def _read_text_lines_or_binary(path: Path, expected: str | None = None) -> tuple[list[str] | None, bool]:
    """Return (lines, is_binary) for unified diff generation."""
    # Scan with bounded memory before decoding; APK/build artifacts can be huge.
    with path.open("rb") as stream:
        binary = any(b"\x00" in chunk for chunk in iter(lambda: stream.read(64 * 1024), b""))
        stream.seek(0)
        if binary:
            # None denotes an absent file, not an existing binary file.
            if expected is not None and hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise WorkspaceConflictError(f"File changed during snapshot diff: {path}")
            return [], True
        raw = stream.read()
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise WorkspaceConflictError(f"File changed during snapshot diff: {path}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    return text.splitlines(keepends=True), False


def _synthesize_unified_diff(
    rel_path: str,
    old_lines: list[str] | None,
    new_lines: list[str] | None,
    *,
    is_binary: bool = False,
) -> str:
    """Build git-style unified diff text for snapshot or untracked files."""
    if old_lines is None and new_lines is None:
        return ""
    if old_lines is None:
        header = f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\n"
        fromfile = "/dev/null"
        tofile = f"b/{rel_path}"
        old_seq: list[str] = []
        new_seq = new_lines or []
    elif new_lines is None:
        header = f"diff --git a/{rel_path} b/{rel_path}\ndeleted file mode 100644\n"
        fromfile = f"a/{rel_path}"
        tofile = "/dev/null"
        old_seq = old_lines
        new_seq = []
    else:
        header = f"diff --git a/{rel_path} b/{rel_path}\n"
        fromfile = f"a/{rel_path}"
        tofile = f"b/{rel_path}"
        old_seq = old_lines
        new_seq = new_lines

    if is_binary:
        return header + f"Binary files {fromfile} and {tofile} differ\n"

    diff_lines = list(
        difflib.unified_diff(
            old_seq,
            new_seq,
            fromfile=fromfile,
            tofile=tofile,
            lineterm="\n",
        )
    )
    if not diff_lines:
        return ""
    # difflib may omit trailing newline on lines without EOL; normalize cleanly.
    normalized = [line if line.endswith("\n") else f"{line}\n" for line in diff_lines]
    return header + "".join(normalized)


DIFF_ARCHIVE_VERSION = 1
DIFF_ARCHIVE_DEFAULT_MAX_BYTES = 256 * 1024
DIFF_ARCHIVE_MAX_FILE_STATUSES = 500


def _diff_archive_max_bytes() -> int:
    """Return UTF-8 byte cap for stored diff archive text (default 256 KiB; 0 omits diff body)."""
    raw = os.environ.get("TRI_ORCH_DIFF_ARCHIVE_MAX_BYTES", "").strip()
    if not raw:
        return DIFF_ARCHIVE_DEFAULT_MAX_BYTES
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning(
            "Invalid TRI_ORCH_DIFF_ARCHIVE_MAX_BYTES=%r; using default %d",
            raw,
            DIFF_ARCHIVE_DEFAULT_MAX_BYTES,
        )
        return DIFF_ARCHIVE_DEFAULT_MAX_BYTES


def _count_diff_lines(diff_text: str) -> tuple[int, int]:
    """Count unified diff added/deleted lines (+ excluding +++, - excluding ---)."""
    added = 0
    deleted = 0
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            deleted += 1
    return added, deleted


def _truncate_diff_utf8(diff_text: str, max_bytes: int) -> tuple[str, int, bool]:
    """Truncate unified diff text by UTF-8 byte length at a clean newline boundary."""
    if not diff_text:
        return "", 0, False
    if max_bytes <= 0:
        return "", 0, True
    raw = diff_text.encode("utf-8")
    if len(raw) <= max_bytes:
        return diff_text, len(raw), False
    prefix = raw[:max_bytes]
    nl = prefix.rfind(b"\n")
    cut = prefix[: nl + 1] if nl != -1 else b""
    return cut.decode("utf-8"), len(cut), True


def _error_diff_archive(
    *,
    source: str,
    mode: str,
    capture_error: str,
    base_commit: str | None = None,
    merged_commit: str | None = None,
    merged_target_commit: str | None = None,
    commits_ahead: int = 0,
) -> dict[str, Any]:
    """Construct a fail-open error archive without calling diff/build helpers."""
    return {
        "version": DIFF_ARCHIVE_VERSION,
        "source": source,
        "captured_at": float(time.time()),
        "mode": mode,
        "base_commit": base_commit,
        "merged_commit": merged_commit,
        "merged_target_commit": merged_target_commit,
        "commits_ahead": int(commits_ahead or 0),
        "total_files": 0,
        "file_statuses": [],
        "file_statuses_truncated": False,
        "added_lines": 0,
        "deleted_lines": 0,
        "diff": "",
        "truncated": False,
        "diff_bytes": 0,
        "capture_error": str(capture_error),
    }


def _build_diff_archive(
    *,
    source: str,
    mode: str,
    file_statuses: Iterable[dict[str, Any]] = (),
    diff: str = "",
    base_commit: str | None = None,
    merged_commit: str | None = None,
    merged_target_commit: str | None = None,
    commits_ahead: int = 0,
    total_files: int | None = None,
    captured_at: float | None = None,
    max_bytes: int | None = None,
    capture_error: str | None = None,
) -> dict[str, Any]:
    """Build schema-11-compatible snapshot_manifest['diff_archive'] dict with hard limits."""
    normalized_statuses: list[dict[str, str]] = [
        {"path": str(item.get("path", "")), "status": str(item.get("status", ""))}
        for item in file_statuses
        if isinstance(item, dict) and item.get("path") is not None
    ]
    actual_total_files = (
        max(len(normalized_statuses), int(total_files))
        if total_files is not None
        else len(normalized_statuses)
    )
    file_statuses_truncated = (
        len(normalized_statuses) > DIFF_ARCHIVE_MAX_FILE_STATUSES
        or actual_total_files > DIFF_ARCHIVE_MAX_FILE_STATUSES
    )
    capped_statuses = normalized_statuses[:DIFF_ARCHIVE_MAX_FILE_STATUSES]

    diff_text = diff if isinstance(diff, str) else str(diff or "")
    added_lines, deleted_lines = _count_diff_lines(diff_text)
    limit = _diff_archive_max_bytes() if max_bytes is None else max(0, int(max_bytes))
    stored_diff, diff_bytes, truncated = _truncate_diff_utf8(diff_text, limit)

    archive: dict[str, Any] = {
        "version": DIFF_ARCHIVE_VERSION,
        "source": source,
        "captured_at": float(time.time() if captured_at is None else captured_at),
        "mode": mode,
        "base_commit": base_commit,
        "merged_commit": merged_commit,
        "merged_target_commit": merged_target_commit,
        "commits_ahead": int(commits_ahead or 0),
        "total_files": actual_total_files,
        "file_statuses": capped_statuses,
        "file_statuses_truncated": file_statuses_truncated,
        "added_lines": added_lines,
        "deleted_lines": deleted_lines,
        "diff": stored_diff,
        "truncated": truncated,
        "diff_bytes": diff_bytes,
    }
    if capture_error is not None:
        archive["capture_error"] = str(capture_error)
    return archive


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        if hasattr(path, "is_junction") and path.is_junction():
            return True
        reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse_attr:
            st = path.lstat()
            if getattr(st, "st_file_attributes", 0) & reparse_attr:
                return True
    except OSError:
        return False
    return False


def _seg_glob_to_regex(segment: str) -> str:
    """Convert a single path-segment glob pattern into a regex fragment."""
    out: list[str] = []
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and segment[j] in ("!", "^"):
                j += 1
            if j < n and segment[j] == "]":
                j += 1
            while j < n and segment[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(ch))
                i += 1
            else:
                inner = segment[i + 1 : j]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                out.append(f"[{inner}]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    return "".join(out)


def _compile_path_glob(pattern: str, *, case_insensitive: bool | None = None) -> re.Pattern[str]:
    raw_segments = [s for s in pattern.split("/") if s]
    segments: list[str] = []
    for seg in raw_segments:
        if seg == "**" and segments and segments[-1] == "**":
            continue
        segments.append(seg)

    parts_re: list[str] = ["^"]
    n = len(segments)
    for idx, seg in enumerate(segments):
        if seg == "**":
            if n == 1:
                parts_re.append(".+")
            elif idx == 0:
                parts_re.append("(?:.+/)?")
            elif idx == n - 1:
                parts_re.append("/.+")
            else:
                parts_re.append("/(?:.+/)?")
        else:
            if idx > 0 and segments[idx - 1] != "**":
                parts_re.append("/")
            parts_re.append(_seg_glob_to_regex(seg))
    parts_re.append("$")
    use_ci = (os.name == "nt") if case_insensitive is None else bool(case_insensitive)
    flags = re.IGNORECASE if use_ci else 0
    return re.compile("".join(parts_re), flags)


def _normalize_rel_contract_path(root: Path | None, raw: str) -> str | None:
    """Normalize a relative contract/changed path to case-folded POSIX form without escaping root."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    win_path = PureWindowsPath(text)
    if win_path.is_absolute() or win_path.drive or ".." in win_path.parts:
        return None
    parts = [p for p in win_path.parts if p and p != "."]
    if not parts:
        return "."
    if root is not None and not any(any(ch in part for ch in "*?[") for part in parts):
        try:
            resolved_root = root.resolve(strict=False)
            target = resolved_root.joinpath(*parts).resolve(strict=False)
            if not target.is_relative_to(resolved_root):
                return None
            rel = target.relative_to(resolved_root).as_posix()
            return "." if rel in ("", ".") else rel.casefold()
        except OSError:
            pass
    return "/".join(parts).replace("\\", "/").strip("/").casefold() or "."


def find_readonly_path_violations(
    root: Path | None,
    changed_paths: Iterable[str],
    shared_readonly_paths: Iterable[str] | None,
) -> list[str]:
    """Return sorted changed relative paths touching any entry in ``shared_readonly_paths``.

    Enforces case-folding, parent/child directory containment, root-relative normalization, and
    wildcard/glob rules (e.g. ``migrations/*.sql``, ``src/**``), while also consulting any helper
    exposed by ``orchestrator.admission``.
    """
    if not shared_readonly_paths:
        return []
    raw_rules = [r.strip() for r in shared_readonly_paths if isinstance(r, str) and r.strip()]
    if not raw_rules:
        return []
    candidates = [p for p in dict.fromkeys(changed_paths) if isinstance(p, str) and p.strip()]
    if not candidates:
        return []

    exact_or_dir_scopes: list[str] = []
    glob_matchers: list[re.Pattern[str]] = []
    for raw_rule in raw_rules:
        has_glob = any(ch in raw_rule for ch in "*?[")
        if has_glob:
            norm_glob = raw_rule.replace("\\", "/").strip()
            while norm_glob.startswith("./"):
                norm_glob = norm_glob[2:]
            norm_glob = norm_glob.strip("/")
            if not norm_glob:
                continue
            glob_matchers.append(_compile_path_glob(norm_glob, case_insensitive=True))
            if norm_glob.endswith("/**"):
                prefix = norm_glob[:-3].strip("/")
                if prefix and not any(ch in prefix for ch in "*?["):
                    exact_or_dir_scopes.append(prefix.casefold())
        else:
            norm = _normalize_rel_contract_path(root, raw_rule)
            if norm is not None:
                exact_or_dir_scopes.append(norm)

    violated: set[str] = set()
    # Delegate to orchestrator.admission helper when available so admission & merge stay unified.
    if root is not None:
        try:
            from orchestrator import admission as _admission

            for helper_name in (
                "find_readonly_path_violations",
                "readonly_path_violations",
                "touched_readonly_paths",
                "check_readonly_path_violations",
            ):
                helper = getattr(_admission, helper_name, None)
                if callable(helper):
                    delegated = helper(root, candidates, raw_rules)
                    if isinstance(delegated, (list, tuple, set, frozenset)):
                        for item in delegated:
                            if isinstance(item, str) and item in candidates:
                                violated.add(item)
                            elif isinstance(item, dict) and isinstance(item.get("path"), str):
                                violated.add(item["path"])
                    break
        except Exception:
            pass

    for orig_path in candidates:
        norm_path = _normalize_rel_contract_path(root, orig_path)
        if norm_path is None:
            norm_path = orig_path.replace("\\", "/").strip("/").casefold()
        if any(
            scope == "."
            or norm_path == scope
            or norm_path.startswith(scope + "/")
            or scope.startswith(norm_path + "/")
            for scope in exact_or_dir_scopes
        ):
            violated.add(orig_path)
            continue
        if glob_matchers:
            posix_path = orig_path.replace("\\", "/").strip("/")
            parts = [seg for seg in posix_path.split("/") if seg and seg != "."]
            prefixes = ["/".join(parts[:idx]) for idx in range(1, len(parts) + 1)]
            if any(rx.match(candidate_rel) for rx in glob_matchers for candidate_rel in prefixes):
                violated.add(orig_path)

    return sorted(violated)


@dataclass(frozen=True, slots=True)
class _TriIgnoreRule:
    pattern: str
    dir_only: bool
    anchored: bool
    has_slash: bool
    regex: re.Pattern[str] | None = None

    def matches(self, rel_posix: str, name: str, *, is_dir: bool) -> bool:
        if self.dir_only and not is_dir:
            return False
        if not self.has_slash and not self.anchored:
            return fnmatch.fnmatch(name, self.pattern)
        if self.anchored and not self.has_slash:
            return "/" not in rel_posix and fnmatch.fnmatch(name, self.pattern)
        return self.regex is not None and bool(self.regex.match(rel_posix))


@dataclass(frozen=True, slots=True)
class _TriIgnoreMatcher:
    rules: tuple[_TriIgnoreRule, ...] = ()
    text: str = ""

    def matches(self, rel_posix: str, *, is_dir: bool) -> bool:
        if not self.rules:
            return False
        name = rel_posix.rsplit("/", 1)[-1]
        return any(rule.matches(rel_posix, name, is_dir=is_dir) for rule in self.rules)

    def is_rel_path_excluded(self, rel_posix: str) -> bool:
        parts = PurePosixPath(rel_posix).parts
        if any(part in SNAPSHOT_EXCLUDE_DIRS for part in parts[:-1]):
            return True
        if not self.rules:
            return False
        for idx in range(1, len(parts)):
            anc = "/".join(parts[:idx])
            if self.matches(anc, is_dir=True):
                return True
        return self.matches(rel_posix, is_dir=False)


def _read_triignore(project_root: Path) -> str:
    ignore_path = project_root / TRIIGNORE_FILENAME
    if not ignore_path.is_file() or _is_reparse_or_symlink(ignore_path):
        return ""
    return ignore_path.read_text(encoding="utf-8-sig", errors="replace")


def _parse_triignore(text: str) -> _TriIgnoreMatcher:
    rules: list[_TriIgnoreRule] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        pat = line.replace("\\", "/")
        dir_only = pat.endswith("/")
        pat = pat.rstrip("/")
        anchored = pat.startswith("/")
        pat = pat.lstrip("/")
        if not pat:
            continue
        has_slash = "/" in pat
        regex = _compile_path_glob(pat) if has_slash else None
        rules.append(
            _TriIgnoreRule(
                pattern=pat,
                dir_only=dir_only,
                anchored=anchored,
                has_slash=has_slash,
                regex=regex,
            )
        )
    return _TriIgnoreMatcher(tuple(rules), text)


def _snapshot_triignore(ws: dict[str, Any], project_root: Path) -> _TriIgnoreMatcher:
    manifest = ws.get("snapshot_manifest") or {}
    if "triignore" in manifest:
        return _parse_triignore(manifest["triignore"])
    # Older snapshots stored the ignore file's hash, not its text. Never trust changed rules.
    expected = (manifest.get("files") or {}).get(TRIIGNORE_FILENAME)
    if expected is None:
        return _TriIgnoreMatcher()
    for root in (Path(ws["path"]), project_root):
        path = root / TRIIGNORE_FILENAME
        if path.is_file() and not _is_reparse_or_symlink(path):
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == expected:
                return _parse_triignore(data.decode("utf-8-sig", errors="replace"))
    raise WorkspaceError(f"Cannot recover the original .triignore for snapshot {ws['id']} (SHA-256 {expected})")


def _filter_snapshot_baseline(
    baseline: dict[str, str],
    *,
    triignore: _TriIgnoreMatcher,
) -> dict[str, str]:
    """Drop historical baseline entries that now fall under snapshot exclusion rules."""
    if not baseline:
        return {}
    return {
        rel_path: file_hash
        for rel_path, file_hash in baseline.items()
        if not triignore.is_rel_path_excluded(rel_path)
    }


# Limit concurrent copy and hash work to large local Windows trees.
_BATCH_MIN_FILES = 20_000
_BATCH_WORKERS = 4
_readers: ContextVar[Callable[[], Executor] | None] = ContextVar("snapshot_readers", default=None)


@contextmanager
def snapshot_readers() -> Iterator[None]:
    """Keep only the workers, never file results, across the phases of one synchronous RPC."""
    if os.name != "nt" or _readers.get() is not None:
        yield
        return
    with ExitStack() as stack:
        @cache
        def pool() -> Executor:
            from concurrent.futures import ProcessPoolExecutor
            return stack.enter_context(ProcessPoolExecutor(_BATCH_WORKERS))

        token = _readers.set(pool)
        try:
            yield
        finally:
            _readers.reset(token)


def _fixed_drive(root: Path) -> bool:
    import win32file

    return win32file.GetDriveType(root.anchor) == win32file.DRIVE_FIXED


def _win32_hash_batch(prefix: str, names: list[str]) -> list[str]:
    return [_win32_sha256(prefix + name.replace("/", os.sep)) for name in names]


def _win32_hashes(root: Path, names: list[str]) -> Iterator[str]:
    prefix = os.path.join(str(root), "")
    readers = _readers.get()
    if readers is None or len(names) < _BATCH_MIN_FILES:
        for name in names:
            yield _win32_sha256(prefix + name.replace("/", os.sep))
        return
    size = (len(names) + _BATCH_WORKERS - 1) // _BATCH_WORKERS
    pool = readers()
    jobs = [pool.submit(_win32_hash_batch, prefix, names[i:i + size]) for i in range(0, len(names), size)]
    for job in jobs:
        yield from job.result()


@dataclass(frozen=True)
class _SnapshotWindow:
    root: Path
    changed: Callable[[], bool]

    def first_changed_file(self, files: dict[str, str]) -> str | None:
        # Existing writers, hard links and mapped writes can be invisible to directory notifications.
        for (rel, expected), actual in zip(files.items(), _win32_hashes(self.root, list(files)), strict=True):
            if actual != expected:
                return str(self.root / rel)
        return None


@contextmanager
def watch_snapshot(root: Path) -> Iterator[_SnapshotWindow | None]:
    """Watch for new paths while independently rechecking all included bytes."""
    if os.name != "nt" or not _fixed_drive(root):
        yield None
        return
    import win32con
    import win32event
    import win32file

    flags = (win32con.FILE_NOTIFY_CHANGE_FILE_NAME | win32con.FILE_NOTIFY_CHANGE_DIR_NAME
             | win32con.FILE_NOTIFY_CHANGE_ATTRIBUTES | win32con.FILE_NOTIFY_CHANGE_SIZE
             | win32con.FILE_NOTIFY_CHANGE_LAST_WRITE)
    identity = root.stat()
    handle = win32file.FindFirstChangeNotification(str(root), True, flags)

    def changed() -> bool:
        if not os.path.samestat(identity, root.stat()):
            raise WorkspaceConflictError(f"Snapshot directory replaced during inspection: {root}")
        if win32event.WaitForSingleObject(handle, 0) == win32con.WAIT_TIMEOUT:
            return False
        win32file.FindNextChangeNotification(handle)
        return True

    try:
        yield _SnapshotWindow(root, changed)
    finally:
        win32file.FindCloseChangeNotification(handle)


def _entry_is_alias(entry: os.DirEntry[str]) -> bool:
    if entry.is_symlink():
        return True
    if os.name == "nt":
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return False


def _snapshot_entries(
    root: Path, exclude_root_files: Iterable[str], triignore: _TriIgnoreMatcher,
    *, prefix: str = "", check_deadline: Callable[[], None] | None = None,
) -> Iterator[tuple[str, os.DirEntry[str]]]:
    """Share the exact traversal boundary for sizing, copying and hashing, including empty dirs."""
    excluded = frozenset(exclude_root_files)
    pending = [(str(root), prefix)]
    while pending:
        directory, prefix = pending.pop()
        if check_deadline is not None:
            check_deadline()
        if prefix and _is_reparse_or_symlink(Path(directory)):
            raise WorkspaceConflictError(f"Directory changed to an alias during snapshot: {directory}")
        children = []
        # DirEntry carries the Windows attributes; never use size/mtime as a content digest.
        with os.scandir(directory) as entries:
            for entry in entries:
                if check_deadline is not None:
                    check_deadline()
                if _entry_is_alias(entry):
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if is_dir and entry.name in SNAPSHOT_EXCLUDE_DIRS:
                    continue
                if not is_dir and not prefix and entry.name in excluded:
                    continue
                relative = prefix + entry.name
                if triignore.matches(relative, is_dir=is_dir):
                    continue
                if is_dir:
                    children.append((entry.path, relative + "/"))
                yield relative, entry
        pending.extend(reversed(children))


def _scan_snapshot_files(
    root: Path,
    *,
    exclude_root_files: Iterable[str] = frozenset(),
    triignore: _TriIgnoreMatcher | None = None,
) -> dict[str, str]:
    """Walk root and hash every included file. Incomplete enumerations must fail the gate."""
    matcher = triignore if triignore is not None else _parse_triignore(_read_triignore(root))
    files = ((rel, entry) for rel, entry in _snapshot_entries(root, exclude_root_files, matcher)
             if not entry.is_dir(follow_symlinks=False))
    if _readers.get() is not None and _fixed_drive(root):
        names = [rel for rel, _ in files]
        return dict(zip(names, _win32_hashes(root, names), strict=True))
    return {rel: _sha256_file(Path(entry.path)) for rel, entry in files}


def _estimate_snapshot_size(
    root: Path,
    *,
    copy_env: bool,
    triignore: _TriIgnoreMatcher,
) -> tuple[int, int]:
    total_bytes = file_count = 0
    for _, entry in _snapshot_entries(root, () if copy_env else ENV_FILENAMES, triignore):
        if not entry.is_dir(follow_symlinks=False):
            total_bytes += entry.stat(follow_symlinks=False).st_size
            file_count += 1
    return total_bytes, file_count


def _copy_snapshot_files(
    root: Path, checkout: Path, *, copy_env: bool, triignore: _TriIgnoreMatcher, estimated_files: int,
) -> Iterator[tuple[str, int, str | None]]:
    def files() -> Iterator[tuple[str, Path, Path]]:
        for name, entry in _snapshot_entries(root, () if copy_env else ENV_FILENAMES, triignore):
            dest = checkout / name
            if entry.is_dir(follow_symlinks=False):
                dest.mkdir()
            else:
                yield name, Path(entry.path), dest

    def copy(item: tuple[str, Path, Path]) -> tuple[str, int, str | None]:
        name, source, dest = item
        # An enumerated file can turn into a link while its copy is still queued.
        shutil.copy2(source, dest, follow_symlinks=False)
        copied = dest.lstat()
        if stat.S_ISLNK(copied.st_mode) or (
            os.name == "nt" and copied.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise WorkspaceConflictError(f"File changed to an alias during checkout: {source}")
        return name, copied.st_size, None if name in ENV_FILENAMES else _sha256_file(dest)

    if os.name != "nt" or estimated_files < _BATCH_MIN_FILES or not (_fixed_drive(root) and _fixed_drive(checkout)):
        yield from map(copy, files())
        return

    from concurrent.futures import ThreadPoolExecutor
    from itertools import batched

    # Bound queued paths and join every writer before the caller can roll back the checkout.
    with ThreadPoolExecutor(_BATCH_WORKERS) as pool:
        for batch in batched(files(), 256):
            yield from pool.map(copy, batch)


@dataclass(frozen=True)
class _SnapshotComparison:
    root: Path
    baseline: dict[str, str]
    files: dict[str, str]
    triignore: _TriIgnoreMatcher

    @cached_property
    def root_files(self) -> dict[str, str]:
        # One comparison lives for one read only. Cleanup needs no main-tree comparison.
        return _scan_snapshot_files(self.root, exclude_root_files=ENV_FILENAMES, triignore=self.triignore)


@dataclass(frozen=True, slots=True)
class _WorkspaceSource:
    root: Path
    placement_root: Path
    env_roots: tuple[Path, ...]
    git_common_dir: Path | None
    use_git_clone: bool


@dataclass(frozen=True, slots=True)
class PreparedWorkspaceCheckout:
    """Uncommitted physical workspace checkout created outside any DB write lock."""

    run_id: str
    worker_name: str
    ws_dir: Path
    mode: str
    branch_name: str | None
    base_commit: str | None
    snapshot_manifest: dict[str, Any]
    source_root: Path
    placement_root: Path
    use_linked_worktree: bool
    created_worktree_commit: str | None
    workspaces_parent_existed_before: bool
    copied_bytes: int | None = None
    file_count: int | None = None


class WorkspaceManager:
    """Manages isolated worker workspaces (git clone --local or non-git snapshot) and safe merges."""

    _project_locks_guard = threading.Lock()
    _project_locks: dict[str, threading.RLock] = {}

    def __init__(self, db: Database, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings or db.settings
        self._lock = threading.RLock()
        self._in_flight_ws_dirs: set[str] = set()
        self._in_flight_branches: set[str] = set()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_workspace(self, workspace_id: str) -> dict[str, Any]:
        ws = self.db.get_workspace(workspace_id)
        if ws is None:
            raise NotFoundError(f"Workspace not found: {workspace_id}")
        return ws

    def _run_project(self, run_id: str) -> tuple[dict[str, Any], Path]:
        run = self.db.get_run(run_id)
        if run is None:
            raise NotFoundError(f"Run not found: {run_id}")
        project = self.db.get_project(run["project_id"])
        if project is None:
            raise NotFoundError(f"Project not found: {run['project_id']}")
        return run, Path(project["root_path"]).resolve(strict=False)

    def registered_project_root(self, run_id: str) -> Path:
        return self._run_project(run_id)[1]

    def _resolve_workspace_source(
        self, run_id: str, project_root: str | Path | None = None
    ) -> _WorkspaceSource:
        run, registered = self._run_project(run_id)
        override = Path(project_root).resolve(strict=False) if project_root is not None else None
        execution = Path(run["execution_root"]).resolve(strict=False) if run["execution_root"] else None
        if execution and (override is None or override == execution):
            execution = Path(resolve_execution_root(str(execution), registered))
        else:
            execution = None
        # A committed Git workspace keeps repository coordinates; otherwise copy only the slice.
        git_probe_root = registered if override is None or override == execution else override
        is_git, repo_root, git_common_dir, has_head = self._detect_git_repo(git_probe_root)
        use_git_clone = is_git and has_head
        root = repo_root if use_git_clone else execution or override or registered
        return _WorkspaceSource(
            root=root,
            placement_root=execution or root,
            env_roots=tuple(dict.fromkeys((execution or git_probe_root, git_probe_root, repo_root))),
            git_common_dir=git_common_dir,
            use_git_clone=use_git_clone,
        )

    def run_source_root(self, run_id: str) -> Path:
        """Return the source/merge coordinates for a run's workflow, before any scan."""
        return self._resolve_workspace_source(run_id).root

    def workspace_source_root(self, ws: dict[str, Any]) -> Path:
        manifest = ws.get("snapshot_manifest") or {}
        if isinstance(manifest, dict) and manifest.get("project_root"):
            return Path(manifest["project_root"]).resolve(strict=False)
        root = self.registered_project_root(ws["run_id"])
        # If project_root is a subdirectory of a git repo, map to git toplevel for git operations.
        if ws["mode"] == "git_clone":
            top = _run_git(root, "rev-parse", "--show-toplevel")
            if top.returncode == 0 and top.stdout.strip():
                return Path(top.stdout.strip()).resolve(strict=False)
        return root

    def _workspace_mutation_lock(self, ws: dict[str, Any], root: Path) -> threading.RLock:
        if ws["mode"] == "snapshot":
            return self.snapshot_mutation_lock(ws["run_id"], root)
        return self._project_lock(root)

    def snapshot_mutation_lock(self, run_id: str, root: Path) -> threading.RLock:
        # A parent snapshot and a slice can write the same physical file.
        project = self.registered_project_root(run_id)
        return self._project_lock(project if root.is_relative_to(project) else root)

    def _project_lock(self, root: Path) -> threading.RLock:
        key = os.path.normcase(str(root.resolve()))
        with self._project_locks_guard:
            return self._project_locks.setdefault(key, threading.RLock())

    def _find_workspace_step_safe(self, workspace_id: str) -> dict[str, Any] | None:
        """Return decoded owning workflow step for workspace_id when one exists, or None."""
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_steps WHERE workspace_id = ? ORDER BY created_at DESC;",
                (workspace_id,),
            ).fetchall()
        if len(rows) != 1:
            return None
        row = dict(rows[0])
        decoded: dict[str, Any] = {}
        for key, value in row.items():
            if key.endswith("_json"):
                try:
                    decoded[key[:-5]] = json.loads(value or "null")
                except (TypeError, ValueError):
                    decoded[key[:-5]] = {} if key == "checkpoint_json" else []
            else:
                decoded[key] = value
        if isinstance(decoded.get("checkpoint"), dict):
            try:
                decoded["checkpoint"] = self.db.manifests.expand("checkpoint", decoded["checkpoint"])
            except Exception:
                pass
        return decoded

    def _task_packet_for_workspace(
        self,
        ws: dict[str, Any],
        *,
        step: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        run_id = ws["run_id"]
        resolved_step = step if step is not None else self._find_workspace_step_safe(ws["id"])
        pkt_ver = resolved_step.get("packet_version") if isinstance(resolved_step, dict) else None
        packet = (
            self.db.get_task_packet(run_id, version=int(pkt_ver))
            if isinstance(pkt_ver, int) and pkt_ver > 0
            else None
        )
        if packet is None:
            packet = self.db.get_task_packet(run_id)
        return packet

    def _shared_readonly_paths_for_workspace(
        self,
        ws: dict[str, Any],
        *,
        step: dict[str, Any] | None = None,
    ) -> list[str]:
        packet = self._task_packet_for_workspace(ws, step=step)
        raw_paths: Any = None
        if isinstance(packet, dict):
            raw_paths = packet.get("shared_readonly_paths")
        if not isinstance(raw_paths, list):
            run = self.db.get_run(ws["run_id"])
            meta = run.get("metadata") if isinstance(run, dict) else None
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except ValueError:
                    meta = None
            if isinstance(meta, dict):
                contracts = meta.get("packet_contracts")
                if isinstance(contracts, dict) and isinstance(packet, dict):
                    ver_entry = contracts.get(str(packet.get("version")))
                    if isinstance(ver_entry, dict):
                        raw_paths = ver_entry.get("shared_readonly_paths")
                if not isinstance(raw_paths, list):
                    raw_paths = meta.get("shared_readonly_paths")
        if not isinstance(raw_paths, list):
            return []
        return [p.strip() for p in raw_paths if isinstance(p, str) and p.strip()]

    def _workspace_readonly_violations(
        self,
        ws: dict[str, Any],
        root: Path,
        changed_paths: Iterable[str],
        *,
        step: dict[str, Any] | None = None,
        shared_readonly_paths: Iterable[str] | None = None,
    ) -> list[str]:
        effective_ro = (
            list(shared_readonly_paths)
            if shared_readonly_paths is not None
            else self._shared_readonly_paths_for_workspace(ws, step=step)
        )
        if not effective_ro:
            return []
        return find_readonly_path_violations(root, changed_paths, effective_ro)

    def _require_no_readonly_violations(
        self,
        ws: dict[str, Any],
        root: Path,
        changed_paths: Iterable[str],
        *,
        step: dict[str, Any] | None = None,
        shared_readonly_paths: Iterable[str] | None = None,
    ) -> None:
        violations = self._workspace_readonly_violations(
            ws,
            root,
            changed_paths,
            step=step,
            shared_readonly_paths=shared_readonly_paths,
        )
        if violations:
            raise WorkspaceConflictError(
                f"Shared read-only path modified: {', '.join(violations)}"
            )

    def _compute_criteria_coverage(
        self,
        ws: dict[str, Any],
        step: dict[str, Any] | None,
        *,
        override: bool | None = None,
    ) -> dict[str, Any]:
        packet = self._task_packet_for_workspace(ws, step=step)
        raw_pkt = packet.get("acceptance_criteria") if isinstance(packet, dict) else []
        pkt_criteria = [
            c.strip()
            for c in (raw_pkt if isinstance(raw_pkt, list) else [])
            if isinstance(c, str) and c.strip()
        ]
        raw_step = step.get("criteria") if isinstance(step, dict) else []
        step_criteria = [
            c.strip()
            for c in (raw_step if isinstance(raw_step, list) else [])
            if isinstance(c, str) and c.strip()
        ]
        pkt_set = set(pkt_criteria)
        step_set = set(step_criteria)
        uncovered = sorted(pkt_set - step_set)
        computed = bool(pkt_set) and not uncovered
        if override is not None:
            full = bool(override) and (computed if pkt_set else True)
        else:
            full = computed
        return {
            "criteria_full_coverage": full,
            "uncovered_criteria": uncovered,
            "step_criteria_count": len(step_set),
            "packet_criteria_count": len(pkt_set),
        }

    def _persist_step_merge_equivalence_in_tx(
        self,
        conn: Any,
        step_id: str,
        merge_equivalence: dict[str, Any],
    ) -> None:
        row = conn.execute(
            "SELECT checkpoint_json FROM workflow_steps WHERE id = ?;",
            (step_id,),
        ).fetchone()
        if row is None:
            return
        try:
            cp = json.loads(row["checkpoint_json"] or "{}")
        except (TypeError, ValueError):
            cp = {}
        if not isinstance(cp, dict):
            cp = {}
        cp = self.db.manifests.expand("checkpoint", cp)
        cp["merge_equivalence"] = merge_equivalence
        conn.execute(
            "UPDATE workflow_steps SET checkpoint_json = ? WHERE id = ?;",
            (self.db.dump_checkpoint(conn, cp), step_id),
        )

    def _build_git_merge_equivalence(
        self,
        *,
        ws: dict[str, Any],
        step: dict[str, Any],
        merge_id: str,
        base_commit: str | None,
        head_before_merge: str | None,
        dirty_main_before: bool,
        dirty_main_after: bool,
        target_commit: str,
        merged_tree_sha: str,
        candidate_artifact: dict[str, Any] | None,
        candidate_commit: str | None,
        candidate_tree_sha: str | None,
        criteria_override: bool | None = None,
    ) -> dict[str, Any]:
        from orchestrator.artifacts import digest as _artifact_digest

        cov = self._compute_criteria_coverage(ws, step, override=criteria_override)
        head_matches_base = bool(base_commit and head_before_merge == base_commit)
        clean_before = not dirty_main_before
        clean_after = not dirty_main_after
        tree_matches = bool(
            merged_tree_sha and candidate_tree_sha and merged_tree_sha == candidate_tree_sha
        )
        reasons: list[str] = []
        if not head_matches_base:
            reasons.append("main_repo_advanced_since_base_commit")
        if not clean_before:
            reasons.append("dirty_main_repo_before_merge")
        if not tree_matches:
            reasons.append("merged_tree_sha_differs_from_candidate_tree_sha")
        if not clean_after:
            reasons.append("dirty_main_repo_after_merge")
        if not cov["criteria_full_coverage"]:
            reasons.append("incomplete_acceptance_criteria_coverage")

        ok = (
            head_matches_base
            and clean_before
            and clean_after
            and tree_matches
            and cov["criteria_full_coverage"]
        )
        manifest = ws.get("snapshot_manifest")
        git_backend = (
            "worktree"
            if isinstance(manifest, dict) and manifest.get("git_backend") == "worktree"
            else "clone"
        )
        cand_manifest = (
            (candidate_artifact.get("descriptor") or {}).get("manifest")
            if isinstance(candidate_artifact, dict)
            else None
        )
        cand_manifest_digest = (
            _artifact_digest(dict(sorted(cand_manifest.items())))
            if isinstance(cand_manifest, dict)
            else None
        )
        return {
            "single_workspace_equivalence_proof": ok,
            "eligible": ok,
            "mode": "git_clone",
            "git_backend": git_backend,
            "workspace_id": ws["id"],
            "step_id": step["id"],
            "merge_id": merge_id,
            "candidate_artifact_id": candidate_artifact["id"] if isinstance(candidate_artifact, dict) else None,
            "candidate_artifact_digest": candidate_artifact["digest"] if isinstance(candidate_artifact, dict) else None,
            "candidate_manifest_digest": cand_manifest_digest,
            "head_matches_base_commit": head_matches_base,
            "clean_main_repo_before_merge": clean_before,
            "clean_main_repo_after_merge": clean_after,
            "dirty_main_repo": bool(dirty_main_before),
            "tree_sha_matches_candidate": tree_matches,
            "base_commit": base_commit,
            "head_before_merge": head_before_merge,
            "target_commit": target_commit,
            "merged_tree_sha": merged_tree_sha,
            "candidate_commit": candidate_commit,
            "candidate_tree_sha": candidate_tree_sha,
            **cov,
            "reasons": reasons,
            "basis": (
                "single-workspace clean fast-forward: merged tree matches approved candidate artifact"
                if ok
                else None
            ),
            "recorded_at": time.time(),
        }

    def _build_snapshot_merge_equivalence(
        self,
        *,
        ws: dict[str, Any],
        step: dict[str, Any],
        merge_id: str,
        external_drift_files: list[str],
        post_merge_manifest: dict[str, str],
        candidate_artifact: dict[str, Any] | None,
        criteria_override: bool | None = None,
    ) -> dict[str, Any]:
        from orchestrator.artifacts import digest as _artifact_digest

        cov = self._compute_criteria_coverage(ws, step, override=criteria_override)
        zero_drift = len(external_drift_files) == 0
        sorted_target = dict(sorted(post_merge_manifest.items()))
        target_manifest_digest = _artifact_digest(sorted_target)

        cand_manifest_digest: str | None = None
        digest_matches = False
        if isinstance(candidate_artifact, dict) and isinstance(candidate_artifact.get("descriptor"), dict):
            descriptor = candidate_artifact["descriptor"]
            raw_cand_manifest = descriptor.get("manifest")
            if isinstance(raw_cand_manifest, dict):
                sorted_cand = dict(sorted(raw_cand_manifest.items()))
                cand_manifest_digest = _artifact_digest(sorted_cand)
                reconstructed = {**descriptor, "manifest": sorted_target}
                digest_matches = (
                    sorted_target == sorted_cand
                    and _artifact_digest(reconstructed) == candidate_artifact.get("digest")
                )

        reasons: list[str] = []
        if not zero_drift:
            reasons.append("external_baseline_drift_before_merge")
        if not digest_matches:
            reasons.append("merged_manifest_differs_from_candidate_digest")
        if not cov["criteria_full_coverage"]:
            reasons.append("incomplete_acceptance_criteria_coverage")

        ok = zero_drift and digest_matches and cov["criteria_full_coverage"]
        return {
            "single_workspace_equivalence_proof": ok,
            "eligible": ok,
            "mode": "snapshot",
            "git_backend": None,
            "workspace_id": ws["id"],
            "step_id": step["id"],
            "merge_id": merge_id,
            "candidate_artifact_id": candidate_artifact["id"] if isinstance(candidate_artifact, dict) else None,
            "candidate_artifact_digest": candidate_artifact["digest"] if isinstance(candidate_artifact, dict) else None,
            "zero_external_drift_before_merge": zero_drift,
            "external_drift_files": list(external_drift_files),
            "target_matches_candidate_digest": digest_matches,
            "target_manifest_digest": target_manifest_digest,
            "candidate_manifest_digest": cand_manifest_digest,
            **cov,
            "reasons": reasons,
            "basis": (
                "single-workspace clean fast-forward: merged tree matches approved candidate artifact"
                if ok
                else None
            ),
            "recorded_at": time.time(),
        }

    def verify_post_merge_equivalence(
        self,
        workspace_or_step: str | dict[str, Any],
        *,
        candidate_artifact: dict[str, Any] | None = None,
        recaptures: dict[Any, Any] | None = None,
        commit_reads: dict[str, Any] | None = None,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        """Live closeout helper: verify 0 post-merge tampering or external drift on main repo."""
        from orchestrator.artifacts import capture_content, digest as _artifact_digest

        if isinstance(workspace_or_step, str):
            ws = self.db.get_workspace(workspace_or_step)
            if ws is not None:
                step = self._find_workspace_step_safe(ws["id"])
            else:
                from orchestrator.workflow import WorkflowService

                step = WorkflowService(self.db).get_step(workspace_or_step)
                ws = self._require_workspace(step["workspace_id"]) if step.get("workspace_id") else None
        elif isinstance(workspace_or_step, dict) and "step_key" in workspace_or_step:
            step = workspace_or_step
            ws = self._require_workspace(step["workspace_id"]) if step.get("workspace_id") else None
        elif isinstance(workspace_or_step, dict):
            ws = workspace_or_step
            step = self._find_workspace_step_safe(ws["id"])
        else:
            raise ValueError("workspace_or_step must be a workspace_id, step_id, workspace dict, or step dict")

        if ws is None or step is None:
            return {
                "valid": False,
                "drifted": False,
                "changed_paths": [],
                "reason": "missing_workspace_or_step",
                "mode": ws["mode"] if ws else None,
            }

        checkpoint = step.get("checkpoint") if isinstance(step.get("checkpoint"), dict) else {}
        eq = checkpoint.get("merge_equivalence") if isinstance(checkpoint, dict) else None
        if not isinstance(eq, dict) or not eq.get("single_workspace_equivalence_proof"):
            return {
                "valid": False,
                "drifted": False,
                "changed_paths": [],
                "reason": "equivalence_proof_not_established",
                "mode": ws["mode"],
            }

        root = self.workspace_source_root(ws).resolve(strict=False)
        if candidate_artifact is None and eq.get("candidate_artifact_id"):
            from orchestrator.workflow import WorkflowService

            try:
                candidate_artifact = WorkflowService(self.db)._artifact(str(eq["candidate_artifact_id"]))
            except Exception:
                candidate_artifact = None

        def _live_root_manifest() -> dict[str, str]:
            root_str = str(root)
            if isinstance(commit_reads, dict) and root_str in commit_reads:
                cached = commit_reads[root_str]
                if isinstance(cached, dict) and isinstance(cached.get("manifest"), dict):
                    return dict(sorted(cached["manifest"].items()))
            recapture_mode = "git_clone" if ws["mode"] == "git_clone" else "snapshot"
            key = (root_str, None, recapture_mode)
            if isinstance(recaptures, dict):
                snap_key = (root_str, None, "snapshot")
                if key not in recaptures and snap_key in recaptures:
                    return dict(sorted(recaptures[snap_key]["manifest"].items()))
                if key not in recaptures:
                    recaptures[key] = capture_content(root, mode="snapshot", deadline=deadline)
                return dict(sorted(recaptures[key]["manifest"].items()))
            return dict(sorted(capture_content(root, mode="snapshot", deadline=deadline)["manifest"].items()))

        if ws["mode"] == "git_clone":
            porcelain = _run_git_readonly(
                root, "-c", "core.quotepath=false", "status", "--porcelain", "-uall"
            )
            dirty_paths: list[str] = []
            if porcelain.returncode == 0:
                for line in porcelain.stdout.splitlines():
                    if not line:
                        continue
                    entry = line[3:] if len(line) > 3 else line.strip()
                    if " -> " in entry:
                        entry = entry.split(" -> ", 1)[1]
                    dirty_paths.append(entry)
            head_proc = _run_git_readonly(root, "rev-parse", "HEAD")
            tree_proc = _run_git_readonly(root, "rev-parse", "HEAD^{tree}")
            actual_head = head_proc.stdout.strip() if head_proc.returncode == 0 else None
            actual_tree = tree_proc.stdout.strip() if tree_proc.returncode == 0 else None
            expected_commit = eq.get("target_commit")
            expected_tree = eq.get("merged_tree_sha") or eq.get("candidate_tree_sha")

            changed_set: set[str] = set(dirty_paths)
            if expected_commit and actual_head and actual_head != expected_commit:
                diff_p = _run_git_readonly(
                    root,
                    "-c",
                    "core.quotepath=false",
                    "diff",
                    "--name-only",
                    str(expected_commit),
                    actual_head,
                )
                if diff_p.returncode == 0:
                    changed_set.update(ln for ln in diff_p.stdout.splitlines() if ln)

            # Also verify live content bytes of tracked/managed files so same-mtime edits cannot hide,
            # while ignoring worktree '.git' pointer files and .gitignore-excluded untracked files.
            merge_history = checkpoint.get("merge_history") if isinstance(checkpoint, dict) else None
            expected_manifest: dict[str, str] | None = None
            from_root_history = False
            if isinstance(merge_history, list) and merge_history:
                last_merge = merge_history[-1]
                if isinstance(last_merge, dict) and isinstance(last_merge.get("after_manifest"), dict):
                    expected_manifest = dict(sorted(last_merge["after_manifest"].items()))
                    from_root_history = True
            if expected_manifest is None and isinstance(candidate_artifact, dict):
                raw_cm = (candidate_artifact.get("descriptor") or {}).get("manifest")
                if isinstance(raw_cm, dict):
                    expected_manifest = {
                        k: v for k, v in sorted(raw_cm.items()) if k != ".git"
                    }

            manifest_mismatch = False
            if expected_manifest is not None:
                live_m = _live_root_manifest()
                if from_root_history:
                    compare_keys = set(expected_manifest) | set(live_m)
                else:
                    tracked_proc = _run_git_readonly(
                        root, "-c", "core.quotepath=false", "ls-files"
                    )
                    if tracked_proc.returncode == 0:
                        compare_keys = {
                            ln for ln in tracked_proc.stdout.splitlines() if ln and ln in expected_manifest
                        } | set(expected_manifest)
                    else:
                        compare_keys = set(expected_manifest)
                diff_keys = [p for p in compare_keys if expected_manifest.get(p) != live_m.get(p)]
                if diff_keys:
                    manifest_mismatch = True
                    changed_set.update(diff_keys)
            elif eq.get("target_manifest_digest"):
                live_m = _live_root_manifest()
                if _artifact_digest(live_m) != eq["target_manifest_digest"]:
                    manifest_mismatch = True

            drifted = bool(
                dirty_paths
                or porcelain.returncode != 0
                or actual_head != expected_commit
                or actual_tree != expected_tree
                or manifest_mismatch
            )
            reason: str | None = None
            if drifted:
                if dirty_paths:
                    reason = "main_repo_has_uncommitted_changes_after_merge"
                elif actual_head != expected_commit:
                    reason = "main_repo_head_moved_after_merge"
                elif actual_tree != expected_tree:
                    reason = "main_repo_tree_sha_changed_after_merge"
                else:
                    reason = "main_repo_file_bytes_tampered_after_merge"
            return {
                "valid": not drifted,
                "drifted": drifted,
                "changed_paths": sorted(changed_set),
                "reason": reason,
                "mode": "git_clone",
                "target_commit": expected_commit,
                "actual_commit": actual_head,
                "expected_tree_sha": expected_tree,
                "actual_tree_sha": actual_tree,
            }

        # Snapshot mode
        live_manifest = _live_root_manifest()
        live_digest = _artifact_digest(live_manifest)
        expected_manifest = None
        if isinstance(candidate_artifact, dict) and isinstance(candidate_artifact.get("descriptor"), dict):
            raw_cm = candidate_artifact["descriptor"].get("manifest")
            if isinstance(raw_cm, dict):
                expected_manifest = dict(sorted(raw_cm.items()))
        if expected_manifest is None:
            proof = ((checkpoint.get("merge") or {}).get("proof") if isinstance(checkpoint, dict) else None) or {}
            if isinstance(proof.get("target_manifest"), dict):
                expected_manifest = dict(sorted(proof["target_manifest"].items()))

        changed_paths: list[str] = []
        drifted = False
        if expected_manifest is not None:
            if live_manifest != expected_manifest:
                drifted = True
                changed_paths = sorted(
                    p for p in set(expected_manifest) | set(live_manifest)
                    if expected_manifest.get(p) != live_manifest.get(p)
                )
        if eq.get("target_manifest_digest") and live_digest != eq["target_manifest_digest"]:
            drifted = True
        if (
            not drifted
            and isinstance(candidate_artifact, dict)
            and isinstance(candidate_artifact.get("descriptor"), dict)
        ):
            reconstructed = {**candidate_artifact["descriptor"], "manifest": live_manifest}
            if _artifact_digest(reconstructed) != candidate_artifact.get("digest"):
                drifted = True

        return {
            "valid": not drifted,
            "drifted": drifted,
            "changed_paths": changed_paths,
            "reason": "main_repo_snapshot_drifted_after_merge" if drifted else None,
            "mode": "snapshot",
            "target_manifest_digest": eq.get("target_manifest_digest"),
            "actual_manifest_digest": live_digest,
        }

    def inspect_merge_reconciliation(self, workspace_id: str) -> dict[str, Any]:
        """Read-only reconciliation inspection comparing actual target state with merge records."""
        ws = self._require_workspace(workspace_id)
        root = self.workspace_source_root(ws)
        run = self.db.get_run(ws["run_id"])
        if run is None:
            raise NotFoundError(f"Run not found: {ws['run_id']}")
        if run["workflow_version"] == 0:
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "workspace_status": ws["status"],
                "state": "legacy_no_checkpoint",
                "can_reconcile": False,
                "already_merged": ws["status"] == "merged",
                "reason": "Legacy workflow_version=0 workspace has no structured merge checkpoint",
            }
        step = self._find_workspace_step_safe(workspace_id)
        if step is None:
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "workspace_status": ws["status"],
                "state": "no_owning_step",
                "can_reconcile": False,
                "already_merged": ws["status"] == "merged",
                "reason": "Workspace has no owning workflow step",
            }

        cp_merge = (step.get("checkpoint") or {}).get("merge") if isinstance(step.get("checkpoint"), dict) else None
        if not isinstance(cp_merge, dict) or cp_merge.get("workspace_id") != ws["id"]:
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "workspace_status": ws["status"],
                "step_id": step["id"],
                "step_state": step["state"],
                "state": "no_checkpoint",
                "can_reconcile": False,
                "already_merged": False,
                "reason": "No merge checkpoint recorded for this workspace yet",
            }

        proof = cp_merge.get("proof") if isinstance(cp_merge.get("proof"), dict) else None
        if ws["mode"] == "snapshot":
            triignore = _snapshot_triignore(ws, root)
            current = _scan_snapshot_files(root, exclude_root_files=ENV_FILENAMES, triignore=triignore)
            if ws["status"] == "merged" and proof is not None and step["state"] in {"integrated_review", "handoff", "done"}:
                matches_proof = current == proof.get("target_manifest")
                return {
                    "workspace_id": workspace_id,
                    "mode": "snapshot",
                    "workspace_status": ws["status"],
                    "step_id": step["id"],
                    "step_state": step["state"],
                    "merge_id": cp_merge.get("merge_id"),
                    "state": "already_recorded_and_verified" if matches_proof else "recorded_but_target_drifted",
                    "can_reconcile": matches_proof,
                    "already_merged": True,
                    "reason": (
                        "Merge receipt is already recorded and target content matches original merge proof"
                        if matches_proof
                        else "Merge receipt is recorded, but current target files differ from original merge proof"
                    ),
                }
            if current == cp_merge.get("desired_manifest"):
                return {
                    "workspace_id": workspace_id,
                    "mode": "snapshot",
                    "workspace_status": ws["status"],
                    "step_id": step["id"],
                    "step_state": step["state"],
                    "merge_id": cp_merge.get("merge_id"),
                    "state": "applied_pending_receipt",
                    "can_reconcile": step["state"] in {"integrating", "reconciliation_required"},
                    "already_merged": False,
                    "reason": "Target files match desired merge manifest; call workspace_merge(reconcile=True) to certify without replaying writes",
                }
            if current == cp_merge.get("before_manifest"):
                return {
                    "workspace_id": workspace_id,
                    "mode": "snapshot",
                    "workspace_status": ws["status"],
                    "step_id": step["id"],
                    "step_state": step["state"],
                    "merge_id": cp_merge.get("merge_id"),
                    "state": "not_applied",
                    "can_reconcile": False,
                    "already_merged": False,
                    "reason": "Target files still match pre-merge baseline; merge has not taken effect",
                }
            return {
                "workspace_id": workspace_id,
                "mode": "snapshot",
                "workspace_status": ws["status"],
                "step_id": step["id"],
                "step_state": step["state"],
                "merge_id": cp_merge.get("merge_id"),
                "state": "partially_applied_or_changed",
                "can_reconcile": False,
                "already_merged": False,
                "reason": "Target files differ from both pre-merge and desired manifests; inspect manually without replaying writes",
            }

        # git_clone mode
        current_branch = self._current_branch_or_head(root)
        expected_branch = cp_merge.get("target_branch")
        dirty = bool(_run_git(root, "status", "--porcelain").stdout.strip())
        head = _run_git(root, "rev-parse", "HEAD").stdout.strip()
        tree = _run_git(root, "rev-parse", "HEAD^{tree}").stdout.strip()
        if ws["status"] == "merged" and proof is not None and step["state"] in {"integrated_review", "handoff", "done"}:
            matches_proof = (
                not dirty
                and head == proof.get("target_commit")
                and tree == proof.get("target_tree")
            )
            return {
                "workspace_id": workspace_id,
                "mode": "git_clone",
                "workspace_status": ws["status"],
                "step_id": step["id"],
                "step_state": step["state"],
                "merge_id": cp_merge.get("merge_id"),
                "state": "already_recorded_and_verified" if matches_proof else "recorded_but_target_drifted",
                "can_reconcile": matches_proof,
                "already_merged": True,
                "reason": (
                    "Merge receipt is already recorded and Git HEAD/tree match original merge proof"
                    if matches_proof
                    else "Merge receipt is recorded, but Git working tree or HEAD differs from original merge proof"
                ),
            }
        if expected_branch and expected_branch != "HEAD" and current_branch != expected_branch:
            return {
                "workspace_id": workspace_id,
                "mode": "git_clone",
                "workspace_status": ws["status"],
                "step_id": step["id"],
                "step_state": step["state"],
                "merge_id": cp_merge.get("merge_id"),
                "state": "branch_mismatch",
                "can_reconcile": False,
                "already_merged": False,
                "reason": f"Git target branch is {current_branch!r}, expected {expected_branch!r}",
            }
        if dirty:
            return {
                "workspace_id": workspace_id,
                "mode": "git_clone",
                "workspace_status": ws["status"],
                "step_id": step["id"],
                "step_state": step["state"],
                "merge_id": cp_merge.get("merge_id"),
                "state": "target_dirty",
                "can_reconcile": False,
                "already_merged": False,
                "reason": "Git target working tree has uncommitted changes; inspect manually without discarding user edits",
            }
        before_commit = cp_merge.get("target_before_commit")
        is_ancestor = (
            _run_git(root, "merge-base", "--is-ancestor", str(before_commit), head).returncode == 0
            if before_commit and head
            else False
        )
        if tree == cp_merge.get("desired_tree") and is_ancestor:
            return {
                "workspace_id": workspace_id,
                "mode": "git_clone",
                "workspace_status": ws["status"],
                "step_id": step["id"],
                "step_state": step["state"],
                "merge_id": cp_merge.get("merge_id"),
                "state": "applied_pending_receipt",
                "can_reconcile": step["state"] in {"integrating", "reconciliation_required"},
                "already_merged": False,
                "reason": "Git target tree matches desired merge tree; call workspace_merge(reconcile=True) to certify without replaying commits",
            }
        state_code = "not_applied" if head == before_commit else "partially_applied_or_changed"
        return {
            "workspace_id": workspace_id,
            "mode": "git_clone",
            "workspace_status": ws["status"],
            "step_id": step["id"],
            "step_state": step["state"],
            "merge_id": cp_merge.get("merge_id"),
            "state": state_code,
            "can_reconcile": False,
            "already_merged": False,
            "reason": f"Git target ({state_code}) does not match desired merge tree; inspect manually without replaying commits",
        }

    @staticmethod
    def _detect_git_repo(project_root: Path) -> tuple[bool, Path, Path | None, bool]:
        """Return (is_git_worktree, repo_root, git_common_dir, has_head_commit)."""
        probe = _run_git(project_root, "rev-parse", "--is-inside-work-tree")
        if probe.returncode != 0 or probe.stdout.strip().lower() != "true":
            return False, project_root, None, False

        top_proc = _run_git(project_root, "rev-parse", "--show-toplevel")
        repo_root = (
            Path(top_proc.stdout.strip()).resolve(strict=False)
            if top_proc.returncode == 0 and top_proc.stdout.strip()
            else project_root
        )
        git_dir_proc = _run_git(repo_root, "rev-parse", "--git-common-dir")
        if git_dir_proc.returncode == 0 and git_dir_proc.stdout.strip():
            raw_git_dir = Path(git_dir_proc.stdout.strip())
            git_dir = (
                raw_git_dir.resolve(strict=False)
                if raw_git_dir.is_absolute()
                else (repo_root / raw_git_dir).resolve(strict=False)
            )
        else:
            git_dir = repo_root / ".git"

        head_proc = _run_git(repo_root, "rev-parse", "--verify", "HEAD")
        has_head = head_proc.returncode == 0 and bool(head_proc.stdout.strip())
        return True, repo_root, git_dir, has_head

    @staticmethod
    def _current_branch_or_head(repo_root: Path) -> str:
        proc = _run_git(repo_root, "symbolic-ref", "--short", "HEAD")
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
        return "HEAD"

    @staticmethod
    def _git_identity_args(repo_root: Path) -> list[str]:
        """Return -c user.name/email overrides only when repo has no git identity configured."""
        args: list[str] = []
        name_proc = _run_git(repo_root, "config", "user.name")
        email_proc = _run_git(repo_root, "config", "user.email")
        if name_proc.returncode != 0 or not name_proc.stdout.strip():
            args.extend(["-c", "user.name=tri-orchestrator"])
        if email_proc.returncode != 0 or not email_proc.stdout.strip():
            args.extend(["-c", "user.email=orchestrator@localhost"])
        return args

    @staticmethod
    def _copy_git_identity(src_repo: Path, dst_repo: Path) -> None:
        for key in ("user.name", "user.email"):
            proc = _run_git(src_repo, "config", "--get", key)
            if proc.returncode == 0 and proc.stdout.strip():
                _run_git(dst_repo, "config", key, proc.stdout.strip())

    @staticmethod
    def _is_git_tracked(repo_dir: Path, rel_path: str) -> bool:
        proc = _run_git(repo_dir, "ls-files", "--error-unmatch", rel_path)
        return proc.returncode == 0

    @staticmethod
    def _is_git_ignored(repo_dir: Path, rel_path: str) -> bool:
        proc = _run_git(repo_dir, "check-ignore", "-q", rel_path)
        return proc.returncode == 0

    @staticmethod
    def _validate_worktree_copy_rules(repo_dir: Path, paths: list[str]) -> None:
        for path in paths:
            tracked = _run_git(repo_dir, "ls-tree", "--name-only", "HEAD", "--", path.rstrip("/"), check=True)
            if tracked.stdout.strip():
                continue
            ignored = _run_git(repo_dir, "check-ignore", "--no-index", "-q", "--", path)
            if ignored.returncode == 1:
                raise WorkspaceError(f"Git worktree cannot copy unignored local path {path!r}. {WORKTREE_COPY_HINT}")
            if ignored.returncode != 0:
                raise WorkspaceGitError(f"Git could not check ignore rules for {path!r}: {ignored.stderr.strip()}")

    @staticmethod
    def _append_workspace_excludes(ws_dir: Path, entries: list[str]) -> None:
        git_dir = ws_dir / ".git"
        if git_dir.is_file():
            raise WorkspaceError(f"Git worktree cannot copy unignored local paths {entries!r}. {WORKTREE_COPY_HINT}")
        _append_git_exclude_entries(git_dir, entries)

    def _copy_git_env_files(
        self,
        source_roots: tuple[Path, ...],
        ws_dir: Path,
    ) -> None:
        excludes_to_add: list[str] = []
        for fname in ENV_FILENAMES:
            src_file: Path | None = None
            for root in source_roots:
                candidate = root / fname
                if candidate.is_file():
                    src_file = candidate
                    break
            if src_file is None:
                continue
            dst_file = ws_dir / fname
            if self._is_git_tracked(ws_dir, fname):
                # Already checked out from tracked git history; do not overwrite or exclude.
                continue
            shutil.copy2(src_file, dst_file)
            if not self._is_git_ignored(ws_dir, fname):
                excludes_to_add.append(fname)
        if excludes_to_add:
            self._append_workspace_excludes(ws_dir, excludes_to_add)

    def _apply_dep_mode(
        self,
        source_root: Path,
        ws_dir: Path,
        dep_mode: str,
        *,
        is_git: bool,
    ) -> list[str]:
        if dep_mode == "none":
            return []

        created_deps: list[str] = []
        excludes_to_add: list[str] = []

        if dep_mode == "fresh_venv_uv":
            dst_venv = ws_dir / ".venv"
            if not dst_venv.exists():
                uv_bin = shutil.which("uv")
                if uv_bin:
                    proc = _run_cmd([uv_bin, "venv", str(dst_venv)], cwd=ws_dir)
                    if proc.returncode != 0:
                        _run_cmd([sys.executable, "-m", "venv", str(dst_venv)], cwd=ws_dir, check=True)
                else:
                    _run_cmd([sys.executable, "-m", "venv", str(dst_venv)], cwd=ws_dir, check=True)
                created_deps.append(".venv")
                if is_git and not self._is_git_tracked(ws_dir, ".venv") and not self._is_git_ignored(ws_dir, ".venv"):
                    excludes_to_add.append(".venv/")

        elif dep_mode in {"link_ro_cache", "copy"}:
            for dep_name in DEP_DIRNAMES:
                src_dep = source_root / dep_name
                if not src_dep.is_dir():
                    continue
                dst_dep = ws_dir / dep_name
                if dst_dep.exists() or dst_dep.is_symlink():
                    continue

                if dep_mode == "copy":
                    shutil.copytree(src_dep, dst_dep, symlinks=True)
                else:
                    # Windows-safe link strategy: Junction -> Directory Symlink -> Hardlink/Copy fallback.
                    linked = False
                    if os.name == "nt" and _winapi is not None and hasattr(_winapi, "CreateJunction"):
                        try:
                            _winapi.CreateJunction(str(src_dep), str(dst_dep))
                            linked = True
                        except OSError:
                            linked = False
                    if not linked:
                        try:
                            os.symlink(str(src_dep), str(dst_dep), target_is_directory=True)
                            linked = True
                        except OSError:
                            linked = False
                    if not linked:
                        shutil.copytree(
                            src_dep,
                            dst_dep,
                            copy_function=_hardlink_or_copy,
                            symlinks=True,
                        )

                created_deps.append(dep_name)
                if (
                    is_git
                    and not self._is_git_tracked(ws_dir, dep_name)
                    and not self._is_git_ignored(ws_dir, dep_name)
                ):
                    excludes_to_add.append(f"{dep_name}/")

        if is_git and excludes_to_add:
            self._append_workspace_excludes(ws_dir, excludes_to_add)
        return created_deps

    def _allocate_workspace_dir_and_branch(
        self,
        base_root: Path,
        run_id: str,
        worker_name: str,
    ) -> tuple[Path, str]:
        run_short = _short_run_id(run_id)
        safe_worker = _sanitize_segment(worker_name, "worker")
        workspaces_root = base_root / WORKSPACES_DIRNAME
        workspaces_root.mkdir(parents=True, exist_ok=True)

        candidate_name = f"{run_short}-{safe_worker}"
        candidate_dir = workspaces_root / candidate_name
        branch_name = f"swarm/{run_short}/{safe_worker}"
        suffix = 2
        while (
            candidate_dir.exists()
            or candidate_dir.is_symlink()
            or os.path.normcase(str(candidate_dir.resolve(strict=False))) in self._in_flight_ws_dirs
            or branch_name in self._in_flight_branches
        ):
            candidate_name = f"{run_short}-{safe_worker}-{suffix}"
            candidate_dir = workspaces_root / candidate_name
            branch_name = f"swarm/{run_short}/{safe_worker}-{suffix}"
            suffix += 1
        return candidate_dir, branch_name

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @staticmethod
    def _uses_git_worktree(ws: dict[str, Any]) -> bool:
        if ws["mode"] != "git_clone":
            return False
        manifest = ws["snapshot_manifest"]
        if isinstance(manifest, dict) and manifest.get("git_backend") == "worktree":
            return True
        if (Path(ws["path"]) / ".git").is_file():
            raise WorkspaceCleanupGuardError(f"Linked worktree at {ws['path']} has missing or invalid backend metadata")
        return False

    @staticmethod
    def _require_retained_commit(root: Path, commit: str, label: str) -> None:
        refs = _run_git(root, "for-each-ref", "--format=%(refname)", f"--contains={commit}",
                        "refs/heads", "refs/tags")
        # Other managed worktree branches may disappear in the same GC pass.
        if refs.returncode or not any(not r.startswith("refs/heads/swarm/") for r in refs.stdout.splitlines()):
            detail = refs.stderr.strip() or "no retained local branch or tag contains it"
            raise WorkspaceCleanupGuardError(f"{label} ({commit}) is not intact on a retained ref: {detail}")

    def _require_preserved_clone_refs(self, ws: dict[str, Any]) -> None:
        if self._uses_git_worktree(ws):
            return  # Its branches and stash already live in the source repository.
        path, root = Path(ws["path"]), self.workspace_source_root(ws)
        branches = _run_git(path, "for-each-ref", "--format=%(refname)%09%(objectname)",
                            "refs/heads", check=True).stdout.splitlines()
        stashes = _run_git(path, "stash", "list", "--format=%gd%x09%H", check=True).stdout.splitlines()
        source_stashes = (set(_run_git(root, "stash", "list", "--format=%H", check=True).stdout.splitlines())
                          if stashes else set())
        for entry in [*stashes, *branches]:
            ref, commit = entry.split("\t", 1)
            if ref == f"refs/heads/{ws['branch_name']}" or commit in source_stashes:
                continue  # HEAD has a separate base/merge proof (including cherry-picks).
            self._require_retained_commit(root, commit, f"Cannot prove clone {ref} is preserved")

    def _fetch_workspace_branch_to_ref(
        self,
        repo_root: Path,
        ws: dict[str, Any],
        ws_path: Path,
        ws_branch: str,
        target_ref: str,
    ) -> None:
        if self._uses_git_worktree(ws):
            _run_git(repo_root, "update-ref", target_ref, f"refs/heads/{ws_branch}", check=True)
        else:
            _run_git(
                repo_root,
                "fetch",
                "--no-tags",
                "--force",
                str(ws_path),
                f"{ws_branch}:{target_ref}",
                check=True,
            )

    @staticmethod
    def _registered_worktree(repo_root: Path, ws_path: Path) -> list[str] | None:
        proc = _run_git(repo_root, "worktree", "list", "--porcelain", "-z", check=True)
        expected_path = os.path.normcase(os.path.normpath(ws_path))
        for record in proc.stdout.split("\0\0"):
            first, *fields = record.split("\0")
            if first.startswith("worktree ") and os.path.normcase(os.path.normpath(first[9:])) == expected_path:
                return fields
        return None

    @staticmethod
    def _check_worktree_branch_tip(repo_root: Path, branch_name: str, expected_commit: str) -> bool:
        tip = _run_git(repo_root, "branch", "--format=%(objectname)", "--list", branch_name, check=True).stdout.strip()
        if tip and tip != expected_commit:
            raise WorkspaceCleanupGuardError(
                f"Refusing to remove worktree branch {branch_name!r}: tip {tip} differs from expected commit {expected_commit}"
            )
        return bool(tip)

    def _worktree_cleanup_preflight(self, repo_root: Path, ws_path: Path, branch_name: str, expected_commit: str) -> bool:
        registration = self._registered_worktree(repo_root, ws_path)
        if registration is not None:
            if f"branch refs/heads/{branch_name}" not in registration:
                raise WorkspaceCleanupGuardError(f"Worktree at {ws_path} is not on expected branch {branch_name!r}")
            if any(field == "locked" or field.startswith("locked ") for field in registration):
                raise WorkspaceCleanupGuardError(f"Worktree at {ws_path} is locked")
        elif ws_path.exists() or _is_reparse_or_symlink(ws_path):
            raise WorkspaceCleanupGuardError(f"Directory at {ws_path} is not a registered worktree")
        self._check_worktree_branch_tip(repo_root, branch_name, expected_commit)
        return registration is not None

    def _detach_git_worktree_safe(self, repo_root: Path, ws_path: Path, branch_name: str, expected_commit: str) -> None:
        if self._worktree_cleanup_preflight(repo_root, ws_path, branch_name, expected_commit):
            _run_git(repo_root, "worktree", "remove", "--force", str(ws_path), check=True)
        if self._check_worktree_branch_tip(repo_root, branch_name, expected_commit):
            # Keep Git's protections for checked-out branches and in-progress worktree operations.
            _run_git(repo_root, "branch", "-D", branch_name, check=True)

    def remove_workspace_checkout(self, ws: dict[str, Any]) -> None:
        """Remove the physical checkout, including linked Git resources; caller owns authorization and DB state."""
        ws_path = Path(ws["path"])
        if self._uses_git_worktree(ws):
            self._detach_git_worktree_safe(
                self.workspace_source_root(ws), ws_path, ws["branch_name"], ws["merged_commit"] or ws["base_commit"]
            )
        else:
            _rmtree_safe(ws_path)

    def cleanup_prepared_workspace(self, prepared: PreparedWorkspaceCheckout) -> None:
        """Idempotently remove an uncommitted checkout created by prepare_workspace_checkout."""
        if prepared.created_worktree_commit is not None and prepared.branch_name is not None:
            self._detach_git_worktree_safe(
                prepared.source_root,
                prepared.ws_dir,
                prepared.branch_name,
                prepared.created_worktree_commit,
            )
        elif not prepared.use_linked_worktree:
            _rmtree_safe(prepared.ws_dir)

        if not prepared.workspaces_parent_existed_before:
            parent = prepared.ws_dir.parent
            if parent.name == WORKSPACES_DIRNAME and parent.is_dir():
                try:
                    parent.rmdir()
                except OSError:
                    pass

    def prepare_workspace_checkout(
        self,
        run_id: str,
        worker_name: str,
        project_root: str | Path | None = None,
        copy_env: bool = True,
        dep_mode: str = "none",
        git_backend: str = "auto",
    ) -> PreparedWorkspaceCheckout:
        """Phase 1 (outside DB write lock): prepare physical git/snapshot checkout and hashes."""
        if type(copy_env) is not bool:
            raise ValueError("copy_env must be a boolean")
        if dep_mode not in VALID_DEP_MODES:
            raise ValueError(
                f"Invalid dep_mode {dep_mode!r}; expected one of {sorted(VALID_DEP_MODES)}"
            )
        if git_backend not in VALID_GIT_BACKENDS:
            raise ValueError(
                f"Invalid git_backend {git_backend!r}; expected one of {sorted(VALID_GIT_BACKENDS)}"
            )
        effective_git_backend = (
            (os.environ.get("TRI_ORCH_GIT_BACKEND", "clone").strip().lower() or "clone")
            if git_backend == "auto"
            else git_backend
        )
        if effective_git_backend not in {"clone", "worktree"}:
            raise ValueError(
                f"Invalid effective git_backend {effective_git_backend!r}; expected 'clone' or 'worktree'"
            )
        if not worker_name or not worker_name.strip():
            raise ValueError("worker_name must be a non-empty string")

        source = self._resolve_workspace_source(run_id, project_root)
        base_root = source.root
        if not base_root.is_dir():
            raise FileNotFoundError(f"Source root directory does not exist: {base_root}")
        if not source.placement_root.is_dir():
            raise FileNotFoundError(f"Execution root directory does not exist: {source.placement_root}")
        use_git_clone = source.use_git_clone
        use_linked_worktree = use_git_clone and effective_git_backend == "worktree"
        copy_paths: list[str] = []
        if use_linked_worktree:
            if copy_env:
                copy_paths.extend(name for name in ENV_FILENAMES if any((root / name).is_file() for root in source.env_roots))
            if dep_mode == "fresh_venv_uv":
                copy_paths.append(".venv/")
            elif dep_mode in {"link_ro_cache", "copy"}:
                copy_paths.extend(f"{name}/" for name in DEP_DIRNAMES if (base_root / name).is_dir())
            self._validate_worktree_copy_rules(base_root, copy_paths)

        triignore_text = ""
        triignore = _TriIgnoreMatcher()
        if not use_git_clone:
            triignore_text = _read_triignore(base_root)
            triignore = _parse_triignore(triignore_text)
            estimated_bytes, estimated_files = _estimate_snapshot_size(
                base_root,
                copy_env=copy_env,
                triignore=triignore,
            )
            max_snapshot_mb = int(self.settings.max_snapshot_mb)
            if max_snapshot_mb > 0:
                limit_bytes = max_snapshot_mb * 1024 * 1024
                if estimated_bytes > limit_bytes:
                    estimated_mb = estimated_bytes / (1024 * 1024)
                    raise WorkspaceError(
                        f"Snapshot workspace size {estimated_mb:.2f} MB ({estimated_files} files) "
                        f"exceeds max_snapshot_mb={max_snapshot_mb} MB ({limit_bytes} bytes) "
                        f"for source root {base_root}. Suggestions: initialize a Git repository (git init), "
                        "narrow execution_root, configure .triignore exclusions, or adjust "
                        "TRI_ORCH_MAX_SNAPSHOT_MB (0 = unlimited)."
                    )

        workspaces_root = source.placement_root / WORKSPACES_DIRNAME
        with self._lock:
            if source.git_common_dir is not None:
                _append_git_exclude_entries(source.git_common_dir, [EXCLUDE_ENTRY])
            workspaces_parent_existed_before = workspaces_root.exists()
            ws_dir, branch_name = self._allocate_workspace_dir_and_branch(
                source.placement_root, run_id, worker_name
            )
            ws_dir_key = os.path.normcase(str(ws_dir.resolve(strict=False)))
            self._in_flight_ws_dirs.add(ws_dir_key)
            self._in_flight_branches.add(branch_name)

        created_worktree_commit: str | None = None
        try:
            if use_git_clone:
                if use_linked_worktree:
                    with self._lock:
                        if self._registered_worktree(base_root, ws_dir) is not None:
                            raise WorkspaceGitError(f"Git already has a registered worktree at {ws_dir}")
                        start_commit = _run_git(base_root, "rev-parse", "HEAD", check=True).stdout.strip()
                        _run_git(base_root, "branch", "--no-track", branch_name, start_commit, check=True)
                        created_worktree_commit = start_commit
                        _run_git(base_root, "worktree", "add", str(ws_dir), branch_name, check=True)
                    self._validate_worktree_copy_rules(ws_dir, copy_paths)
                    git_manifest: dict[str, Any] = {
                        "project_root": str(base_root),
                        "git_backend": "worktree",
                    }
                else:
                    _run_cmd(
                        ["git", "clone", "--local", str(base_root), str(ws_dir)],
                        check=True,
                    )
                    _run_git(ws_dir, "checkout", "-b", branch_name, check=True)
                    self._copy_git_identity(base_root, ws_dir)
                    git_manifest = {"project_root": str(base_root)}
                base_commit = _run_git(ws_dir, "rev-parse", "HEAD", check=True).stdout.strip()

                if copy_env:
                    self._copy_git_env_files(source.env_roots, ws_dir)
                self._apply_dep_mode(base_root, ws_dir, dep_mode, is_git=True)

                return PreparedWorkspaceCheckout(
                    run_id=run_id,
                    worker_name=worker_name,
                    ws_dir=ws_dir,
                    mode="git_clone",
                    branch_name=branch_name,
                    base_commit=base_commit,
                    snapshot_manifest=git_manifest,
                    source_root=base_root,
                    placement_root=source.placement_root,
                    use_linked_worktree=use_linked_worktree,
                    created_worktree_commit=created_worktree_commit,
                    workspaces_parent_existed_before=workspaces_parent_existed_before,
                )

            ws_dir.mkdir(parents=True, exist_ok=True)
            baseline_files: dict[str, str] = {}
            copied_bytes = 0
            file_count = 0

            for rel_posix, size, digest in _copy_snapshot_files(
                base_root, ws_dir, copy_env=copy_env, triignore=triignore, estimated_files=estimated_files,
            ):
                copied_bytes += size
                file_count += 1
                if digest is not None:
                    baseline_files[rel_posix] = digest

            self._apply_dep_mode(base_root, ws_dir, dep_mode, is_git=False)

            manifest = {
                "project_root": str(base_root),
                "copy_env": bool(copy_env),
                "files": baseline_files,
                "triignore": triignore_text,
                "copied_bytes": copied_bytes,
                "file_count": file_count,
            }
            return PreparedWorkspaceCheckout(
                run_id=run_id,
                worker_name=worker_name,
                ws_dir=ws_dir,
                mode="snapshot",
                branch_name=None,
                base_commit=None,
                snapshot_manifest=manifest,
                source_root=base_root,
                placement_root=source.placement_root,
                use_linked_worktree=False,
                created_worktree_commit=None,
                workspaces_parent_existed_before=workspaces_parent_existed_before,
                copied_bytes=copied_bytes,
                file_count=file_count,
            )
        except BaseException:
            if created_worktree_commit is not None:
                self._detach_git_worktree_safe(base_root, ws_dir, branch_name, created_worktree_commit)
            elif not use_linked_worktree:
                _rmtree_safe(ws_dir)
            if not workspaces_parent_existed_before and workspaces_root.is_dir():
                try:
                    workspaces_root.rmdir()
                except OSError:
                    pass
            raise
        finally:
            with self._lock:
                self._in_flight_ws_dirs.discard(ws_dir_key)
                self._in_flight_branches.discard(branch_name)

    def commit_workspace_record(
        self,
        prepared: PreparedWorkspaceCheckout,
        *,
        workspace_id: str | None = None,
        auto_allocate_port: bool = True,
        assigned_port: int | None = None,
        cleanup_on_error: bool = True,
    ) -> dict[str, Any]:
        """Phase 2 (short DB tx): persist workspace record & allocate port; clean checkout on error."""
        try:
            with self.db.transaction() as conn:
                if workspace_id is not None:
                    if conn.execute(
                        "SELECT 1 FROM workspaces WHERE id = ?;", (workspace_id,)
                    ).fetchone():
                        raise ValueError(f"Workspace ID already exists: {workspace_id}")
                ws_record = self.db.create_workspace(
                    prepared.run_id,
                    prepared.worker_name,
                    path=prepared.ws_dir,
                    mode=prepared.mode,
                    branch_name=prepared.branch_name,
                    base_commit=prepared.base_commit,
                    assigned_port=assigned_port,
                    auto_allocate_port=auto_allocate_port,
                    snapshot_manifest=prepared.snapshot_manifest,
                    workspace_id=workspace_id,
                )
        except BaseException:
            if cleanup_on_error:
                self.cleanup_prepared_workspace(prepared)
            raise

        if prepared.copied_bytes is not None:
            ws_record["copied_bytes"] = prepared.copied_bytes
        if prepared.file_count is not None:
            ws_record["file_count"] = prepared.file_count
        return ws_record

    def workspace_create(
        self,
        run_id: str,
        worker_name: str,
        project_root: str | Path | None = None,
        copy_env: bool = True,
        dep_mode: str = "none",
        git_backend: str = "auto",
    ) -> dict[str, Any]:
        """Create an isolated git clone --local (or git worktree / non-git snapshot) workspace and allocate a port."""
        prepared = self.prepare_workspace_checkout(
            run_id,
            worker_name,
            project_root=project_root,
            copy_env=copy_env,
            dep_mode=dep_mode,
            git_backend=git_backend,
        )
        return self.commit_workspace_record(prepared)

    def checkout_status(self, workspace_id: str) -> dict[str, Any]:
        """Check just the live checkout against its recorded baseline, never a previous inspection."""
        return self.workspace_status(workspace_id, include_root=False)

    def workspace_status(self, workspace_id: str, *, include_root: bool = True) -> dict[str, Any]:
        """Inspect current git or snapshot status of a workspace."""
        ws = self._require_workspace(workspace_id)
        ws_path = Path(ws["path"])
        exists = ws_path.exists() and ws_path.is_dir()

        if ws["status"] == "cleaned" or not exists:
            return {
                "workspace_id": workspace_id,
                "run_id": ws["run_id"],
                "worker_name": ws["worker_name"],
                "mode": ws["mode"],
                "status": ws["status"],
                "path": ws["path"],
                "branch_name": ws["branch_name"],
                "base_commit": ws["base_commit"],
                "assigned_port": ws["assigned_port"],
                "exists": exists,
                "dirty": False,
                "has_uncommitted_changes": False,
                "commits_ahead": 0,
                "uncommitted_files": [],
                "committed_files": [],
                "changed_files": [],
                "porcelain": "",
                "porcelain_lines": [],
            }

        if ws["mode"] == "git_clone":
            porcelain_proc = _run_git(
                ws_path, "-c", "core.quotepath=false", "status", "--porcelain", "-uall", check=True
            )
            # Never strip the entire stdout or leading ' M ' status flag on line 1 will break.
            raw_lines = [ln for ln in porcelain_proc.stdout.splitlines() if ln]
            uncommitted_files: list[str] = []
            for line in raw_lines:
                entry = line[3:] if len(line) > 3 else line.strip()
                if " -> " in entry:
                    entry = entry.split(" -> ", 1)[1]
                uncommitted_files.append(entry)

            base_commit = ws["base_commit"]
            commits_ahead = 0
            committed_files: list[str] = []
            if base_commit:
                cnt_proc = _run_git(ws_path, "rev-list", "--count", f"{base_commit}..HEAD")
                if cnt_proc.returncode == 0 and cnt_proc.stdout.strip().isdigit():
                    commits_ahead = int(cnt_proc.stdout.strip())
                cf_proc = _run_git(
                    ws_path,
                    "-c",
                    "core.quotepath=false",
                    "diff",
                    "--name-only",
                    f"{base_commit}..HEAD",
                )
                if cf_proc.returncode == 0:
                    committed_files = [ln for ln in cf_proc.stdout.splitlines() if ln]

            changed_files = sorted(set(committed_files) | set(uncommitted_files))
            dirty = len(uncommitted_files) > 0
            return {
                "workspace_id": workspace_id,
                "run_id": ws["run_id"],
                "worker_name": ws["worker_name"],
                "mode": ws["mode"],
                "status": ws["status"],
                "path": ws["path"],
                "branch_name": ws["branch_name"],
                "base_commit": base_commit,
                "assigned_port": ws["assigned_port"],
                "exists": True,
                "dirty": dirty,
                "has_uncommitted_changes": dirty,
                "commits_ahead": commits_ahead,
                "uncommitted_files": uncommitted_files,
                "committed_files": committed_files,
                "changed_files": changed_files,
                "porcelain": porcelain_proc.stdout,
                "porcelain_lines": raw_lines,
            }

        if include_root:
            return self._snapshot_status(ws, self._compare_snapshot(ws))
        # A file added in an already enumerated directory must not be swept by rmtree.
        with watch_snapshot(ws_path) as window:
            comparison = self._compare_snapshot(ws)
            status = self._snapshot_status(ws, comparison, include_root=False)
            if window is not None and (window.first_changed_file(comparison.files) or window.changed()):
                raise WorkspaceConflictError(f"Checkout changed during cleanup inspection: {ws_path}")
            return status

    def _compare_snapshot(self, ws: dict[str, Any]) -> _SnapshotComparison:
        manifest = ws.get("snapshot_manifest") or {}
        project_root = self.workspace_source_root(ws)
        triignore = _snapshot_triignore(ws, project_root)
        baseline = _filter_snapshot_baseline(manifest.get("files") or {}, triignore=triignore)
        files = _scan_snapshot_files(Path(ws["path"]), exclude_root_files=ENV_FILENAMES, triignore=triignore)
        return _SnapshotComparison(project_root, baseline, files, triignore)

    @staticmethod
    def _snapshot_status(ws: dict[str, Any], snapshot: _SnapshotComparison, *, include_root: bool = True) -> dict[str, Any]:
        workspace_id = ws["id"]
        baseline, ws_files = snapshot.baseline, snapshot.files
        added = sorted(p for p in ws_files if p not in baseline)
        deleted = sorted(p for p in baseline if p not in ws_files)
        modified = sorted(p for p in ws_files if p in baseline and ws_files[p] != baseline[p])
        changed_files = sorted(set(added) | set(modified) | set(deleted))
        dirty = len(changed_files) > 0
        porcelain_lines = (
            [f"A  {p}" for p in added]
            + [f"M  {p}" for p in modified]
            + [f"D  {p}" for p in deleted]
        )

        result = {
            "workspace_id": workspace_id,
            "run_id": ws["run_id"],
            "worker_name": ws["worker_name"],
            "mode": ws["mode"],
            "status": ws["status"],
            "path": ws["path"],
            "branch_name": None,
            "base_commit": None,
            "assigned_port": ws["assigned_port"],
            "exists": True,
            "dirty": dirty,
            "has_uncommitted_changes": dirty,
            "commits_ahead": 1 if (dirty and ws["status"] != "merged") else 0,
            "uncommitted_files": changed_files,
            "committed_files": [],
            "changed_files": changed_files,
            "added_files": added,
            "modified_files": modified,
            "deleted_files": deleted,
            "porcelain": "\n".join(porcelain_lines),
            "porcelain_lines": porcelain_lines,
        }
        if include_root:
            root_files = snapshot.root_files
            result["root_changed_files"] = sorted(
                p for p in baseline.keys() | root_files.keys() if root_files.get(p) != baseline.get(p)
            )
        return result

    def workspace_diff(self, workspace_id: str, *, include_review: bool = False) -> dict[str, Any]:
        """Optionally include status and merge preview from this same read, never a previous RPC."""
        if type(include_review) is not bool:
            raise ValueError("include_review must be a boolean")
        ws = self._require_workspace(workspace_id)
        ws_path = Path(ws["path"])
        if not ws_path.exists():
            raise FileNotFoundError(f"Workspace directory missing: {ws_path}")

        if ws["mode"] == "git_clone":
            status_info = self.workspace_status(workspace_id)
            base_ref = ws["base_commit"] or "HEAD"
            diff_proc = _run_git(
                ws_path, "-c", "core.quotepath=false", "diff", "--no-color", base_ref, check=True
            )
            ns_proc = _run_git(
                ws_path, "-c", "core.quotepath=false", "diff", "--name-status", base_ref, check=True
            )
            untracked_proc = _run_git(
                ws_path,
                "-c",
                "core.quotepath=false",
                "ls-files",
                "--others",
                "--exclude-standard",
                check=True,
            )

            file_statuses: list[dict[str, str]] = []
            files: list[str] = []
            for line in ns_proc.stdout.splitlines():
                if not line.strip():
                    continue
                parts = line.split("\t")
                code = parts[0].strip()
                fpath = parts[-1].strip()
                files.append(fpath)
                file_statuses.append({"path": fpath, "status": code})

            chunks = [diff_proc.stdout] if diff_proc.stdout else []
            for rel_path in untracked_proc.stdout.splitlines():
                if not rel_path:
                    continue
                full_file = ws_path / rel_path
                if full_file.is_file():
                    if rel_path not in files:
                        files.append(rel_path)
                        file_statuses.append({"path": rel_path, "status": "A"})
                    lines, is_bin = _read_text_lines_or_binary(full_file)
                    chunk = _synthesize_unified_diff(rel_path, None, lines, is_binary=is_bin)
                    if chunk:
                        chunks.append(chunk)

            diff_text = "".join(chunks)
            repo_root = self.workspace_source_root(ws)
            readonly_violations = self._workspace_readonly_violations(ws, repo_root, files)
            summary = f"{len(files)} file(s) changed, {status_info['commits_ahead']} commit(s) ahead"
            if readonly_violations:
                summary += f"; BLOCKED: Shared read-only path modified ({', '.join(readonly_violations)})"
            result = {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "branch_name": ws["branch_name"],
                "base_commit": ws["base_commit"],
                "files": files,
                "file_statuses": file_statuses,
                "diff": diff_text,
                "commits_ahead": status_info["commits_ahead"],
                "dirty": status_info["dirty"],
                "readonly_violations": readonly_violations,
                "has_readonly_violations": bool(readonly_violations),
                "summary": summary,
            }
            if include_review:
                result.update(status=status_info, merge_preview=self.workspace_merge_preview(workspace_id))
            return result

        snapshot = self._compare_snapshot(ws)
        status_info = self._snapshot_status(ws, snapshot)
        files = status_info["changed_files"]
        file_statuses = []
        diff_chunks: list[str] = []

        for rel_path in files:
            b_hash = snapshot.baseline.get(rel_path)
            w_hash = snapshot.files.get(rel_path)
            r_hash = snapshot.root_files.get(rel_path)
            w_lines = r_lines = None
            w_bin = r_bin = False
            if w_hash is not None:
                w_lines, w_bin = _read_text_lines_or_binary(ws_path / rel_path, w_hash)
            elif (ws_path / rel_path).is_file():
                raise WorkspaceConflictError(f"File changed during snapshot diff: {rel_path}")
            if b_hash is not None:
                root_file = snapshot.root / rel_path
                if r_hash is not None:
                    r_lines, r_bin = _read_text_lines_or_binary(root_file, r_hash)
                elif root_file.is_file():
                    raise WorkspaceConflictError(f"File changed during snapshot diff: {root_file}")
                else:
                    r_lines = []
            code = "A" if b_hash is None else "D" if w_hash is None else "M"
            chunk = _synthesize_unified_diff(rel_path, r_lines, w_lines, is_binary=w_bin or r_bin)
            if code == "M" and r_hash != b_hash:
                chunk = f"# Note: {rel_path} also modified in project root since snapshot\n" + chunk
            file_statuses.append({"path": rel_path, "status": code})
            if chunk:
                diff_chunks.append(chunk)

        readonly_violations = self._workspace_readonly_violations(ws, snapshot.root, files)
        summary = f"{len(files)} file(s) changed in snapshot"
        if readonly_violations:
            summary += f"; BLOCKED: Shared read-only path modified ({', '.join(readonly_violations)})"
        result = {
            "workspace_id": workspace_id,
            "mode": ws["mode"],
            "branch_name": None,
            "base_commit": None,
            "files": files,
            "file_statuses": file_statuses,
            "diff": "".join(diff_chunks),
            "commits_ahead": status_info["commits_ahead"],
            "dirty": status_info["dirty"],
            "readonly_violations": readonly_violations,
            "has_readonly_violations": bool(readonly_violations),
            "summary": summary,
        }
        if include_review:
            result.update(
                status=status_info,
                merge_preview=self._snapshot_preview(ws, snapshot, files, readonly_violations=readonly_violations),
            )
        return result

    def _finalize_merge_preview(
        self,
        *,
        ws: dict[str, Any],
        root: Path,
        target_branch: str | None,
        conflict_files: list[str],
        files_changed: list[str],
        all_workspace_changes: list[str],
        dirty_workspace: bool,
        uncommitted_workspace_files: list[str],
        workspace_branch_mismatch: str | None,
        dirty_main_repo: bool,
        dirty_main_files: list[str],
        readonly_violations: list[str],
        info_messages: list[str],
        snapshot_root_changed_files: list[str] | None = None,
        precomputed_root_files: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Shared precondition evaluator aligning merge_preview, workspace_diff(include_review=True) and workspace_merge."""
        from orchestrator.admission import contains, ownership_scopes

        workspace_id = ws["id"]
        mode = ws["mode"]
        has_conflicts = len(conflict_files) > 0
        messages = list(info_messages)
        blockers: list[dict[str, Any]] = []
        suggested_actions: list[str] = []

        run = self.db.get_run(ws["run_id"])
        wf_ver = int(run["workflow_version"]) if isinstance(run, dict) and run.get("workflow_version") is not None else 0
        step = self._find_workspace_step_safe(workspace_id) if wf_ver > 0 else None

        def _add_blocker(kind: str, reason: str, files: list[str] | None = None, actions: list[str] | None = None) -> None:
            entry: dict[str, Any] = {"kind": kind, "reason": reason}
            if files:
                entry["files"] = list(files)
            if actions:
                entry["actions"] = list(actions)
                for act in actions:
                    if act not in suggested_actions:
                        suggested_actions.append(act)
            blockers.append(entry)

        if has_conflicts:
            _add_blocker(
                "file_conflict",
                f"File-level merge conflicts on {len(conflict_files)} file(s): {', '.join(conflict_files)}",
                files=conflict_files,
                actions=[
                    "Resolve overlapping edits between the main repository and the candidate workspace without discarding user changes"
                ],
            )

        if readonly_violations:
            ro_msg = f"Shared read-only path modified: {', '.join(readonly_violations)}"
            if ro_msg not in messages:
                messages.append(ro_msg)
            _add_blocker(
                "shared_readonly_violation",
                ro_msg,
                files=readonly_violations,
                actions=[
                    "Revert changes to shared_readonly_paths in the candidate workspace and re-run verification before merging"
                ],
            )

        if dirty_main_repo:
            unrelated_dirty = sorted(set(dirty_main_files) - set(conflict_files))
            dirty_list_preview = ", ".join(dirty_main_files[:8])
            if len(dirty_main_files) > 8:
                dirty_list_preview += f" (+{len(dirty_main_files) - 8} more)"
            if not has_conflicts:
                dirty_msg = (
                    f"No file conflicts, but merge is currently blocked: merge policy requires a clean main repository "
                    f"(暂不可合入：无文件冲突，但当前合入策略要求干净主仓库；主仓存在未提交文件：{dirty_list_preview})"
                )
            else:
                dirty_msg = f"Main repository has uncommitted changes ({dirty_list_preview})"
            if dirty_msg not in messages:
                messages.append(dirty_msg)
            _add_blocker(
                "dirty_main_repo",
                dirty_msg,
                files=unrelated_dirty or dirty_main_files,
                actions=[
                    "Inspect `git status` in the main repository",
                    "Commit or `git stash` your local main-repository edits (or remove temporary untracked files) before calling `workspace_merge`; never auto-discard user edits",
                ],
            )

        if mode == "git_clone":
            if workspace_branch_mismatch:
                if workspace_branch_mismatch not in messages:
                    messages.append(workspace_branch_mismatch)
                _add_blocker(
                    "workspace_branch_changed",
                    workspace_branch_mismatch,
                    actions=[f"Switch candidate workspace back to branch {ws['branch_name']!r} before merging"],
                )
            if dirty_workspace:
                ws_dirty_msg = (
                    f"Candidate workspace has {len(uncommitted_workspace_files)} uncommitted file(s) not on branch "
                    f"({', '.join(uncommitted_workspace_files[:8])})"
                )
                if ws_dirty_msg not in messages:
                    messages.append(ws_dirty_msg)
                _add_blocker(
                    "dirty_workspace",
                    ws_dirty_msg,
                    files=uncommitted_workspace_files,
                    actions=[
                        "Commit intended workspace changes (and re-verify candidate) or remove scratch untracked files in the workspace before merging"
                    ],
                )

        if wf_ver in {4, 5} and step is not None and all_workspace_changes:
            cp = step.get("checkpoint") if isinstance(step.get("checkpoint"), dict) else {}
            admission = cp.get("admission") if isinstance(cp, dict) else None
            allowed_scopes: list[str] | None = None
            if isinstance(admission, dict) and isinstance(admission.get("allowed_scopes"), list):
                allowed_scopes = [str(s) for s in admission["allowed_scopes"]]
            else:
                packet = self._task_packet_for_workspace(ws, step=step)
                ownership = packet.get("file_ownership") if isinstance(packet, dict) else None
                owner_paths = ownership.get(step.get("owner")) if isinstance(ownership, dict) else None
                if isinstance(owner_paths, list):
                    try:
                        allowed_scopes = ownership_scopes(root, owner_paths)
                    except Exception:
                        allowed_scopes = None
            if allowed_scopes is not None:
                out_of_scope = sorted(p for p in all_workspace_changes if not contains(allowed_scopes, p))
                if out_of_scope:
                    own_msg = f"Planned merge exceeds frozen file_ownership: {', '.join(out_of_scope)}"
                    if own_msg not in messages:
                        messages.append(own_msg)
                    _add_blocker(
                        "ownership_exceeded",
                        own_msg,
                        files=out_of_scope,
                        actions=[
                            "Revert out-of-scope file edits in the candidate workspace or explicitly revise task_packet file_ownership"
                        ],
                    )

        reconcile_status: dict[str, Any] | None = None
        already_merged = False
        awaiting_verification = False
        if wf_ver > 0:
            if step is not None and step["state"] in {"integrating", "reconciliation_required"}:
                if mode == "snapshot" and precomputed_root_files is not None:
                    cp_merge = (step.get("checkpoint") or {}).get("merge") or {}
                    if precomputed_root_files == cp_merge.get("desired_manifest"):
                        rec_state = "applied_pending_receipt"
                        can_rec = True
                    elif precomputed_root_files == cp_merge.get("before_manifest"):
                        rec_state = "not_applied"
                        can_rec = False
                    else:
                        rec_state = "partially_applied_or_changed"
                        can_rec = False
                    reconcile_status = {
                        "state": rec_state,
                        "can_reconcile": can_rec,
                        "merge_id": cp_merge.get("merge_id"),
                    }
                else:
                    reconcile_status = self.inspect_merge_reconciliation(workspace_id)
                rec_state = str(reconcile_status.get("state") or "reconciliation_required")
                rec_msg = (
                    f"Uncertain merge in state {step['state']!r} ({rec_state}): "
                    "requires explicit workspace_merge(reconcile=True) without replaying writes"
                )
                if rec_msg not in messages:
                    messages.append(rec_msg)
                _add_blocker(
                    "reconciliation_required",
                    rec_msg,
                    actions=[
                        "Call `workspace_merge(workspace_id=..., reconcile=True)` to verify target state and record receipt if already applied, or inspect manually if partially applied"
                    ],
                )
            elif ws["status"] == "merged" and step is not None and step["state"] in {"integrated_review", "handoff", "done"}:
                already_merged = True
            elif step is None:
                awaiting_verification = True
                _add_blocker(
                    "no_owning_step",
                    "Workspace has no bound workflow step yet",
                    actions=["Bind and verify the workflow step before calling `workspace_merge`"],
                )
            elif step["state"] != "ready_to_merge":
                awaiting_verification = True
                _add_blocker(
                    "awaiting_candidate_pass",
                    f"Step {step['step_key']!r} is in state {step['state']!r}; independent candidate PASS ('ready_to_merge') is required before `workspace_merge`",
                    actions=["Complete independent candidate verification (`workflow_verifier_turn` PASS) before calling `workspace_merge`"],
                )

        hard_blocked = any(
            b["kind"]
            in {
                "file_conflict",
                "shared_readonly_violation",
                "dirty_main_repo",
                "dirty_workspace",
                "workspace_branch_changed",
                "ownership_exceeded",
                "reconciliation_required",
            }
            for b in blockers
        )

        if has_conflicts:
            merge_state = "conflict"
            can_merge = False
        elif reconcile_status is not None:
            merge_state = (
                "applied_pending_reconcile"
                if reconcile_status.get("state") == "applied_pending_receipt"
                else "reconciliation_required"
            )
            can_merge = False
        elif hard_blocked:
            merge_state = "blocked"
            can_merge = False
        elif already_merged:
            merge_state = "already_merged"
            can_merge = False
        elif awaiting_verification:
            merge_state = "awaiting_verification"
            can_merge = False
        else:
            merge_state = "ready"
            can_merge = True

        summary_parts: list[str] = []
        if has_conflicts:
            label = "conflicting file(s)" if mode == "git_clone" else "overlapping file(s)"
            summary_parts.append(
                f"CONFLICT: {len(conflict_files)} {label}: {', '.join(conflict_files)}"
            )
            if readonly_violations:
                summary_parts.append(f"Shared read-only path modified: {', '.join(readonly_violations)}")
            if dirty_main_repo:
                summary_parts.append("main repository also has uncommitted changes")
        elif hard_blocked:
            reasons_short: list[str] = []
            if readonly_violations:
                reasons_short.append(f"Shared read-only path modified ({', '.join(readonly_violations)})")
            if dirty_main_repo:
                reasons_short.append(
                    "current merge policy requires a clean main repository (暂不可合入：无文件冲突，但当前合入策略要求干净主仓库)"
                )
            if workspace_branch_mismatch:
                reasons_short.append(workspace_branch_mismatch)
            if mode == "git_clone" and dirty_workspace:
                reasons_short.append(
                    f"candidate workspace has {len(uncommitted_workspace_files)} uncommitted file(s) not on branch"
                )
            for b in blockers:
                if b["kind"] in {"ownership_exceeded", "reconciliation_required"}:
                    reasons_short.append(str(b["reason"]))
            summary_parts.append("MERGE BLOCKED (no file conflicts): " + "; ".join(reasons_short))
            if suggested_actions:
                summary_parts.append("Next: " + suggested_actions[0])
        elif already_merged:
            summary_parts.append(
                f"Already merged ({len(files_changed)} file(s) changed; workspace status='merged')"
            )
        elif awaiting_verification:
            target_desc = f" onto {target_branch}" if mode == "git_clone" and target_branch else ""
            step_desc = f"step state={step['state']!r}" if step is not None else "no workflow step bound"
            summary_parts.append(
                f"No file conflicts and main repository is clean{target_desc} ({len(files_changed)} file(s) changed); "
                f"temporarily not mergeable until candidate PASS ({step_desc})"
            )
        else:
            if mode == "git_clone":
                summary_parts.append(
                    f"Clean merge preview onto {target_branch} ({len(files_changed)} file(s) changed)"
                )
            else:
                summary_parts.append(
                    f"Clean snapshot merge preview ({len(files_changed)} file(s) changed)"
                )
                if snapshot_root_changed_files:
                    summary_parts.append(
                        f"Note: main directory has {len(snapshot_root_changed_files)} non-overlapping change(s) since snapshot baseline (full-tree final verification required)"
                    )

        preview_payload: dict[str, Any] = {
            "workspace_id": workspace_id,
            "mode": mode,
            "target_branch": target_branch if mode == "git_clone" else None,
            "has_conflicts": has_conflicts,
            "conflict_files": conflict_files,
            "files_changed": files_changed,
            "dirty_workspace": dirty_workspace,
            "dirty_main_repo": dirty_main_repo,
            "dirty_main_files": dirty_main_files,
            "readonly_violations": readonly_violations,
            "has_readonly_violations": bool(readonly_violations),
            "can_merge": can_merge,
            "merge_blocked": bool(not can_merge and not already_merged),
            "merge_state": merge_state,
            "blockers": blockers,
            "suggested_actions": suggested_actions,
            "messages": messages,
            "summary": "; ".join(summary_parts),
        }
        if snapshot_root_changed_files is not None:
            preview_payload["root_changed_files"] = snapshot_root_changed_files
            preview_payload["main_repo_drifted"] = bool(snapshot_root_changed_files)
        if reconcile_status is not None:
            preview_payload["reconcile_status"] = reconcile_status
        return preview_payload

    def workspace_merge_preview(
        self,
        workspace_id: str,
        target_branch: str | None = None,
    ) -> dict[str, Any]:
        """Perform non-destructive conflict and merge-gate preview without mutating main repo working tree."""
        ws = self._require_workspace(workspace_id)
        ws_path = Path(ws["path"])
        if not ws_path.exists():
            raise FileNotFoundError(f"Workspace directory missing: {ws_path}")

        if ws["mode"] == "git_clone":
            with self._lock:
                repo_root = self.workspace_source_root(ws)
                resolved_target = target_branch or self._current_branch_or_head(repo_root)
                ws_branch = ws["branch_name"]
                if not ws_branch:
                    raise WorkspaceError(f"Workspace {workspace_id} has no branch_name")

                ws_status = self.workspace_status(workspace_id)
                actual_ws_branch = (
                    self._current_branch_or_head(ws_path) if (ws_path / ".git").exists() else ws_branch
                )
                branch_mismatch = (
                    f"Candidate workspace is on {actual_ws_branch!r}, expected branch {ws_branch!r}"
                    if actual_ws_branch != ws_branch
                    else None
                )
                preview_ref = f"refs/swarm-preview/{_sanitize_segment(workspace_id, uuid.uuid4().hex[:8])}"
                conflict_files: list[str] = []
                files_changed: list[str] = []
                branch_diff_from_base: list[str] = []
                info_messages: list[str] = []

                try:
                    self._fetch_workspace_branch_to_ref(
                        repo_root, ws, ws_path, ws_branch, preview_ref
                    )

                    diff_proc = _run_git(
                        repo_root,
                        "-c",
                        "core.quotepath=false",
                        "diff",
                        "--name-only",
                        f"{resolved_target}...{preview_ref}",
                    )
                    if diff_proc.returncode == 0:
                        files_changed = [ln for ln in diff_proc.stdout.splitlines() if ln]

                    if ws.get("base_commit"):
                        base_diff_proc = _run_git(
                            repo_root,
                            "-c",
                            "core.quotepath=false",
                            "diff",
                            "--name-only",
                            f"{ws['base_commit']}..{preview_ref}",
                        )
                        if base_diff_proc.returncode == 0:
                            branch_diff_from_base = [ln for ln in base_diff_proc.stdout.splitlines() if ln]

                    mt_proc = _run_git(
                        repo_root,
                        "merge-tree",
                        "--write-tree",
                        "--name-only",
                        "-z",
                        resolved_target,
                        preview_ref,
                    )
                    if mt_proc.returncode in (0, 1):
                        if mt_proc.returncode == 1:
                            raw = mt_proc.stdout
                            if "\x00\x00" in raw:
                                header_part, msg_part = raw.split("\x00\x00", 1)
                            else:
                                header_part, msg_part = raw, ""
                            tokens = [t for t in header_part.split("\x00") if t]
                            # First token is resulting tree OID; remaining tokens are conflicting paths.
                            if len(tokens) > 1:
                                conflict_files.extend(tokens[1:])
                            if msg_part:
                                info_messages = [
                                    m.strip() for m in msg_part.split("\x00") if m.strip()
                                ]
                    else:
                        # Fallback for older git versions without --write-tree.
                        mb_proc = _run_git(repo_root, "merge-base", resolved_target, preview_ref)
                        if mb_proc.returncode == 0 and mb_proc.stdout.strip():
                            merge_base = mb_proc.stdout.strip()
                            legacy_proc = _run_git(
                                repo_root, "merge-tree", merge_base, resolved_target, preview_ref
                            )
                            if "changed in both" in legacy_proc.stdout or "<<<" in legacy_proc.stdout:
                                for line in legacy_proc.stdout.splitlines():
                                    if line.startswith("  our ") or line.startswith("  their "):
                                        parts = line.split(maxsplit=3)
                                        if len(parts) == 4:
                                            conflict_files.append(parts[3].strip())
                                info_messages.append("Detected conflict via legacy git merge-tree")
                        else:
                            raise WorkspaceGitError(
                                f"git merge-tree failed: {(mt_proc.stderr or mt_proc.stdout).strip()}"
                            )

                    # Also detect uncommitted files in main repo overlapping with files_changed.
                    main_porcelain = _run_git(
                        repo_root, "-c", "core.quotepath=false", "status", "--porcelain", "-uall"
                    )
                    main_dirty_files_set: set[str] = set()
                    for line in main_porcelain.stdout.splitlines():
                        if not line:
                            continue
                        entry = line[3:] if len(line) > 3 else line.strip()
                        if " -> " in entry:
                            entry = entry.split(" -> ", 1)[1]
                        main_dirty_files_set.add(entry)
                    dirty_overlaps = sorted(main_dirty_files_set & set(files_changed))
                    if dirty_overlaps:
                        conflict_files.extend(dirty_overlaps)
                        info_messages.append(
                            f"Main repo has uncommitted edits overlapping: {', '.join(dirty_overlaps)}"
                        )
                finally:
                    _run_git(repo_root, "update-ref", "-d", preview_ref)

                dedup_conflicts = sorted(set(conflict_files))
                dirty_main_sorted = sorted(main_dirty_files_set)
                all_ws_changes = sorted(
                    set(files_changed)
                    | set(branch_diff_from_base)
                    | set(ws_status.get("changed_files") or [])
                )
                readonly_violations = self._workspace_readonly_violations(
                    ws, repo_root, all_ws_changes
                )
                return self._finalize_merge_preview(
                    ws=ws,
                    root=repo_root,
                    target_branch=resolved_target,
                    conflict_files=dedup_conflicts,
                    files_changed=files_changed,
                    all_workspace_changes=all_ws_changes,
                    dirty_workspace=bool(ws_status["dirty"]),
                    uncommitted_workspace_files=list(ws_status.get("uncommitted_files") or []),
                    workspace_branch_mismatch=branch_mismatch,
                    dirty_main_repo=bool(dirty_main_sorted),
                    dirty_main_files=dirty_main_sorted,
                    readonly_violations=readonly_violations,
                    info_messages=info_messages,
                )

        snapshot = self._compare_snapshot(ws)
        changed = self._snapshot_status(ws, snapshot, include_root=False)["changed_files"]
        return self._snapshot_preview(ws, snapshot, changed)

    def _snapshot_preview(
        self,
        ws: dict[str, Any],
        snapshot: _SnapshotComparison,
        files_changed: list[str],
        *,
        readonly_violations: list[str] | None = None,
    ) -> dict[str, Any]:
        conflict_files = [
            p
            for p in files_changed
            if snapshot.root_files.get(p) != snapshot.baseline.get(p)
            and snapshot.files.get(p) != snapshot.root_files.get(p)
        ]
        root_changed_files = sorted(
            p
            for p in snapshot.baseline.keys() | snapshot.root_files.keys()
            if snapshot.root_files.get(p) != snapshot.baseline.get(p)
        )
        resolved_ro = (
            readonly_violations
            if readonly_violations is not None
            else self._workspace_readonly_violations(ws, snapshot.root, files_changed)
        )
        return self._finalize_merge_preview(
            ws=ws,
            root=snapshot.root,
            target_branch=None,
            conflict_files=conflict_files,
            files_changed=files_changed,
            all_workspace_changes=files_changed,
            dirty_workspace=bool(files_changed),
            uncommitted_workspace_files=[],
            workspace_branch_mismatch=None,
            dirty_main_repo=False,
            dirty_main_files=[],
            readonly_violations=resolved_ro,
            info_messages=[],
            snapshot_root_changed_files=root_changed_files,
            precomputed_root_files=snapshot.root_files,
        )

    @staticmethod
    def _merge_manifest_with_diff_archive(
        ws: dict[str, Any],
        diff_archive: dict[str, Any],
        **extra: Any,
    ) -> dict[str, Any]:
        existing = ws.get("snapshot_manifest")
        base = dict(existing) if isinstance(existing, dict) else {}
        base.update(extra)
        base["diff_archive"] = diff_archive
        return base

    def _capture_snapshot_diff_archive(
        self,
        workspace_id: str,
        *,
        changes: list[str],
        baseline: dict[str, str],
        approved: dict[str, str],
        before: dict[str, str],
        source_dir: Path,
        before_dir: Path,
        source: str,
    ) -> dict[str, Any]:
        """Fail-open snapshot diff archive capture; never raises to callers."""
        try:
            file_statuses: list[dict[str, str]] = []
            diff_chunks: list[str] = []
            errors: list[str] = []

            for rel_path in changes:
                b_hash = baseline.get(rel_path)
                w_hash = approved.get(rel_path)
                r_hash = before.get(rel_path)
                code = "A" if b_hash is None else "D" if w_hash is None else "M"
                file_statuses.append({"path": rel_path, "status": code})

                try:
                    w_lines = r_lines = None
                    w_bin = r_bin = False
                    if w_hash is not None:
                        w_lines, w_bin = _read_text_lines_or_binary(source_dir / rel_path, w_hash)
                    if b_hash is not None:
                        if r_hash is not None:
                            r_lines, r_bin = _read_text_lines_or_binary(before_dir / rel_path, r_hash)
                        else:
                            r_lines = []
                    chunk = _synthesize_unified_diff(
                        rel_path,
                        r_lines,
                        w_lines,
                        is_binary=w_bin or r_bin,
                    )
                    if chunk:
                        diff_chunks.append(chunk)
                except Exception as exc:
                    logger.warning(
                        "Failed to capture snapshot diff entry %r for %s (%s): %s",
                        rel_path,
                        workspace_id,
                        source,
                        exc,
                    )
                    errors.append(f"{rel_path}: {type(exc).__name__}: {exc}")

            capture_error: str | None = None
            if errors:
                head = "; ".join(errors[:3])
                if len(errors) > 3:
                    head += f" (+{len(errors) - 3} more)"
                capture_error = head

            return _build_diff_archive(
                source=source,
                mode="snapshot",
                file_statuses=file_statuses,
                diff="".join(diff_chunks),
                base_commit=None,
                merged_commit=None,
                merged_target_commit=None,
                commits_ahead=0,
                total_files=len(changes),
                capture_error=capture_error,
            )
        except Exception as exc:
            logger.warning(
                "Failed to capture snapshot diff archive for %s (%s): %s",
                workspace_id,
                source,
                exc,
            )
            return _error_diff_archive(
                source=source,
                mode="snapshot",
                capture_error=f"{type(exc).__name__}: {exc}",
            )

    def _capture_git_diff_archive(
        self,
        repo_dir: Path,
        *,
        source: str,
        base_commit: str | None,
        merged_commit: str | None,
        merged_target_commit: str | None,
        diff_from: str | None = None,
        diff_to: str | None = None,
        commits_ahead: int | None = None,
    ) -> dict[str, Any]:
        """Fail-open git diff archive capture; never raises to callers."""
        from_ref = diff_from or base_commit
        to_ref = diff_to or merged_commit or merged_target_commit
        resolved_commits_ahead = int(commits_ahead) if commits_ahead is not None else 0
        try:
            if not from_ref or not to_ref:
                return _build_diff_archive(
                    source=source,
                    mode="git_clone",
                    base_commit=base_commit,
                    merged_commit=merged_commit,
                    merged_target_commit=merged_target_commit,
                    commits_ahead=resolved_commits_ahead,
                )

            if commits_ahead is None:
                cnt_proc = _run_git(repo_dir, "rev-list", "--count", f"{from_ref}..{to_ref}")
                if cnt_proc.returncode == 0 and cnt_proc.stdout.strip().isdigit():
                    resolved_commits_ahead = int(cnt_proc.stdout.strip())

            ns_proc = _run_git(
                repo_dir,
                "-c",
                "core.quotepath=false",
                "diff",
                "--name-status",
                f"{from_ref}..{to_ref}",
                check=True,
            )
            diff_proc = _run_git(
                repo_dir,
                "-c",
                "core.quotepath=false",
                "diff",
                "--no-color",
                f"{from_ref}..{to_ref}",
                check=True,
            )
            file_statuses: list[dict[str, str]] = []
            for line in ns_proc.stdout.splitlines():
                if not line.strip():
                    continue
                parts = line.split("\t")
                code = parts[0].strip()
                fpath = parts[-1].strip()
                if fpath:
                    file_statuses.append({"path": fpath, "status": code})

            return _build_diff_archive(
                source=source,
                mode="git_clone",
                file_statuses=file_statuses,
                diff=diff_proc.stdout or "",
                base_commit=base_commit,
                merged_commit=merged_commit,
                merged_target_commit=merged_target_commit,
                commits_ahead=resolved_commits_ahead,
            )
        except Exception as exc:
            logger.warning(
                "Failed to capture git diff archive (%s) in %s (%s..%s): %s",
                source,
                repo_dir,
                from_ref,
                to_ref,
                exc,
            )
            return _error_diff_archive(
                source=source,
                mode="git_clone",
                capture_error=f"{type(exc).__name__}: {exc}",
                base_commit=base_commit,
                merged_commit=merged_commit,
                merged_target_commit=merged_target_commit,
                commits_ahead=resolved_commits_ahead,
            )

    def _capture_pre_cleanup_diff_archive(self, ws: dict[str, Any]) -> dict[str, Any]:
        """Fail-open fallback capture for merged workspaces missing diff_archive before cleanup."""
        mode = ws["mode"]
        ws_path = Path(ws["path"])
        base_commit = ws.get("base_commit")
        merged_commit = ws.get("merged_commit")
        merged_target_commit = ws.get("merged_target_commit")
        try:
            if mode == "git_clone":
                if (ws_path / ".git").exists():
                    return self._capture_git_diff_archive(
                        ws_path,
                        source="pre_cleanup",
                        base_commit=base_commit,
                        merged_commit=merged_commit,
                        merged_target_commit=merged_target_commit,
                        diff_from=base_commit,
                        diff_to=merged_commit or "HEAD",
                    )
                if base_commit and merged_commit:
                    return self._capture_git_diff_archive(
                        self.workspace_source_root(ws),
                        source="pre_cleanup",
                        base_commit=base_commit,
                        merged_commit=merged_commit,
                        merged_target_commit=merged_target_commit,
                        diff_from=base_commit,
                        diff_to=merged_commit,
                    )
                return _build_diff_archive(
                    source="pre_cleanup",
                    mode="git_clone",
                    base_commit=base_commit,
                    merged_commit=merged_commit,
                    merged_target_commit=merged_target_commit,
                )

            snapshot = self._compare_snapshot(ws)
            changes = sorted(
                p for p in set(snapshot.baseline) | set(snapshot.files)
                if snapshot.baseline.get(p) != snapshot.files.get(p)
            )
            before = snapshot.root_files if changes else {}
            return self._capture_snapshot_diff_archive(
                ws["id"],
                changes=changes,
                baseline=snapshot.baseline,
                approved=snapshot.files,
                before=before,
                source_dir=ws_path,
                before_dir=snapshot.root,
                source="pre_cleanup",
            )
        except Exception as exc:
            logger.warning("Pre-cleanup diff archive capture failed for %s: %s", ws.get("id"), exc)
            return _error_diff_archive(
                source="pre_cleanup",
                mode=mode,
                capture_error=f"{type(exc).__name__}: {exc}",
                base_commit=base_commit,
                merged_commit=merged_commit,
                merged_target_commit=merged_target_commit,
            )

    def _prepare_pre_cleanup_manifest(
        self,
        ws: dict[str, Any],
        ws_path: Path,
    ) -> dict[str, Any] | None:
        """If a workspace lacks diff_archive and its dir still exists, capture pre_cleanup archive."""
        manifest = ws.get("snapshot_manifest")
        existing = manifest if isinstance(manifest, dict) else {}
        existing_archive = existing.get("diff_archive")
        if isinstance(existing_archive, dict) and existing_archive:
            return None
        if not ws_path.exists() or not ws_path.is_dir() or _is_reparse_or_symlink(ws_path):
            return None
        try:
            fallback_archive = self._capture_pre_cleanup_diff_archive(ws)
        except Exception as exc:
            logger.warning("Pre-cleanup diff archive wrapper failed for %s: %s", ws.get("id"), exc)
            fallback_archive = _error_diff_archive(
                source="pre_cleanup",
                mode=ws["mode"],
                capture_error=f"{type(exc).__name__}: {exc}",
                base_commit=ws.get("base_commit"),
                merged_commit=ws.get("merged_commit"),
                merged_target_commit=ws.get("merged_target_commit"),
            )
        return self._merge_manifest_with_diff_archive(ws, fallback_archive)

    def workspace_merge(
        self,
        workspace_id: str,
        target_branch: str | None = None,
        strategy: str = "merge",
        reconcile: bool = False,
        *,
        complete_step: bool = False,
        discard_bakeoff_peers: bool = False,
        bakeoff_peer_workspace_ids: Iterable[str] | None = None,
        criteria_covers_packet: bool | None = None,
    ) -> dict[str, Any]:
        """Gate every new-workflow merge at the shared mutation boundary."""
        if type(reconcile) is not bool:
            raise ValueError("reconcile must be a boolean")
        if type(complete_step) is not bool:
            raise ValueError("complete_step must be a boolean")
        if type(discard_bakeoff_peers) is not bool:
            raise ValueError("discard_bakeoff_peers must be a boolean")
        if criteria_covers_packet is not None and type(criteria_covers_packet) is not bool:
            raise ValueError("criteria_covers_packet must be a boolean or None")
        if strategy not in VALID_MERGE_STRATEGIES:
            raise ValueError(f"Invalid merge strategy: {strategy!r}")
        ws = self._require_workspace(workspace_id)
        root = self.workspace_source_root(ws)
        # Shared across plugin managers; external editors are detected, not locked.
        with self._workspace_mutation_lock(ws, root):
            run = self.db.get_run(ws["run_id"])
            if run is None:
                raise NotFoundError(f"Run not found: {ws['run_id']}")
            if run["workflow_version"] == 0:
                if reconcile:
                    raise WorkspaceConflictError("Legacy workspace has no merge checkpoint")
                return self._workspace_merge_legacy(workspace_id, target_branch, strategy)
            from orchestrator.workflow import WorkflowService
            service = WorkflowService(self.db)
            step = service.find_step_for_workspace(workspace_id)
            if reconcile:
                res = self._reconcile_merge(
                    service,
                    step,
                    ws,
                    root,
                    criteria_covers_packet=criteria_covers_packet,
                )
            else:
                if step["state"] in {"integrating", "reconciliation_required"}:
                    raise WorkspaceConflictError(
                        "Uncertain merge requires explicit reconcile=True to verify actual target state without replaying writes"
                    )
                if not Path(ws["path"]).is_dir():
                    raise FileNotFoundError(f"Workspace directory missing: {ws['path']}")
                if ws["mode"] == "git_clone":
                    res = self._merge_git_gated(
                        service,
                        ws,
                        root,
                        target_branch,
                        strategy,
                        criteria_covers_packet=criteria_covers_packet,
                    )
                else:
                    res = self._merge_snapshot_gated(
                        service,
                        ws,
                        root,
                        strategy,
                        criteria_covers_packet=criteria_covers_packet,
                    )

            if res.get("merged"):
                if complete_step and step is not None:
                    refreshed_step = service.get_step(step["id"])
                    if refreshed_step["state"] == "integrated_review":
                        advanced_step = service.step_advance(
                            refreshed_step["id"],
                            "complete",
                            refreshed_step["revision"],
                        )
                        res["step"] = advanced_step
                        res["step_completed"] = advanced_step["state"] == "done"
                if discard_bakeoff_peers or bakeoff_peer_workspace_ids is not None:
                    peer_ids = self._resolve_bakeoff_peer_workspace_ids(
                        run,
                        winning_workspace_id=workspace_id,
                        explicit_peer_ids=bakeoff_peer_workspace_ids,
                    )
                    discarded_peers: list[dict[str, Any]] = []
                    for peer_ws_id in peer_ids:
                        discarded_peers.append(
                            self.archive_bakeoff_runner_up(
                                peer_ws_id,
                                winning_workspace_id=workspace_id,
                                reason=f"Superseded by winning workspace {workspace_id} in bake-off",
                            )
                        )
                    res["discarded_bakeoff_workspaces"] = discarded_peers
            return res

    @staticmethod
    def _merge_file(root: Path, relative: str) -> Path:
        path = root / relative
        if Path(relative).is_absolute() or ".." in Path(relative).parts:
            raise WorkspaceConflictError(f"Invalid merge path: {relative!r}")
        current = path
        while current != root:
            if _is_reparse_or_symlink(current):
                raise WorkspaceConflictError(f"Merge path became a filesystem alias: {current}")
            current = current.parent
        if not path.resolve().is_relative_to(root.resolve()):
            raise WorkspaceConflictError(f"Merge path escapes project: {relative}")
        return path

    @staticmethod
    def _replace_merge_file(source: Path, target: Path) -> None:
        """Atomic per-file replacement; a persistent checkpoint covers the whole apply."""
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.tri-merge-{uuid.uuid4().hex}.tmp")
        try:
            with source.open("rb") as src, temp.open("xb") as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            shutil.copystat(source, temp)
            os.replace(temp, target)
        finally:
            if temp.exists():
                temp.unlink()

    @snapshot_readers()
    def _merge_snapshot_gated(
        self,
        service: Any,
        ws: dict[str, Any],
        root: Path,
        strategy: str,
        *,
        criteria_covers_packet: bool | None = None,
    ) -> dict[str, Any]:
        source = Path(ws["path"])
        manifest = ws.get("snapshot_manifest") or {}
        triignore = _snapshot_triignore(ws, root)
        baseline = _filter_snapshot_baseline(dict(manifest.get("files") or {}), triignore=triignore)
        excluded = frozenset(ENV_FILENAMES)
        approved = _scan_snapshot_files(source, exclude_root_files=excluded, triignore=triignore)
        before = _scan_snapshot_files(root, exclude_root_files=excluded, triignore=triignore)
        step = service.require_candidate(ws["id"], manifest=approved)
        changes = sorted(p for p in set(baseline) | set(approved)
                         if baseline.get(p) != approved.get(p))
        self._require_no_readonly_violations(ws, root, changes, step=step)
        conflicts = [p for p in changes if before.get(p) != baseline.get(p)
                     and before.get(p) != approved.get(p)]
        if conflicts:
            raise WorkspaceConflictError(f"Snapshot merge conflicts: {conflicts}")
        external_drift_files = sorted(
            p for p in set(baseline) | set(before) if baseline.get(p) != before.get(p)
        )
        if "triignore" in manifest and _read_triignore(root) != triignore.text:
            if TRIIGNORE_FILENAME not in external_drift_files:
                external_drift_files.append(TRIIGNORE_FILENAME)
                external_drift_files.sort()
        candidate_verification = service._latest_verification(step, "candidate")
        candidate_artifact = (
            service._artifact(candidate_verification["artifact_id"])
            if candidate_verification is not None
            else None
        )
        desired = dict(before)
        for rel in changes:
            if rel in approved:
                desired[rel] = approved[rel]
            else:
                desired.pop(rel, None)
        merge_id = "merge_" + uuid.uuid4().hex
        staging_parent = self.settings.data_dir / "merge-staging"
        staging = staging_parent / merge_id
        begun_merge = False
        merge_finished = False
        try:
            (staging / "source").mkdir(parents=True, exist_ok=False)
            (staging / "before").mkdir()
            for rel in changes:
                if rel in approved:
                    staged = staging / "source" / rel
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self._merge_file(source, rel), staged)
                    if _sha256_file(staged) != approved[rel]:
                        raise WorkspaceConflictError(f"Candidate changed while staging: {rel}")
                if rel in before:
                    backup = staging / "before" / rel
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self._merge_file(root, rel), backup)
                    if _sha256_file(backup) != before[rel]:
                        raise WorkspaceConflictError(f"Target changed while staging: {rel}")
            diff_archive = self._capture_snapshot_diff_archive(
                ws["id"],
                changes=changes,
                baseline=baseline,
                approved=approved,
                before=before,
                source_dir=staging / "source",
                before_dir=staging / "before",
                source="merge",
            )
            checkpoint = {"merge_id": merge_id, "workspace_id": ws["id"], "mode": "snapshot",
                          "project_root": str(root), "source_manifest": approved,
                          "before_manifest": before, "desired_manifest": desired,
                          "operations": changes, "staging_dir": str(staging), "strategy": strategy}
            guarded = self.db.get_run(ws["run_id"])["workflow_version"] == 5
            # Staging is not authority: re-read both sides before persisting the apply checkpoint.
            with service.snapshot_transaction(
                ws["run_id"], [source, root] if guarded else [], steps=[step], approvals=[(step, "candidate")],
            ) as (_, gate):
                if self._require_workspace(ws["id"]) != ws:
                    raise WorkspaceConflictError("Workspace changed during merge preparation")
                if "triignore" not in manifest:
                    # The merge may overwrite the last copy of the original rules in a legacy snapshot.
                    ws = self.db.update_workspace(ws["id"], snapshot_manifest={**manifest, "triignore": triignore.text})
                pending = gate.begin_merge(step["id"], checkpoint)
            begun_merge = True
            for rel in changes:
                target = self._merge_file(root, rel)
                observed = _sha256_file(target) if target.is_file() else None
                if observed != before.get(rel):
                    raise WorkspaceConflictError(f"Target changed before apply: {rel}")
                if rel in approved:
                    staged = staging / "source" / rel
                    if _sha256_file(staged) != approved[rel]:
                        raise WorkspaceConflictError(f"Staged candidate changed: {rel}")
                    self._replace_merge_file(staged, target)
                elif target.exists():
                    target.unlink()
            after_scan = _scan_snapshot_files(root, exclude_root_files=excluded, triignore=triignore)
            if after_scan != desired:
                raise WorkspaceConflictError("Snapshot target differs from approved merge result")
            # Off-lock (tx_depth == 0): if .triignore itself changed, scan once with live .triignore to match capture_content.
            if approved.get(TRIIGNORE_FILENAME) != baseline.get(TRIIGNORE_FILENAME):
                live_post_manifest = _scan_snapshot_files(
                    root,
                    exclude_root_files=excluded,
                    triignore=_parse_triignore(_read_triignore(root)),
                )
            else:
                live_post_manifest = after_scan
            merge_equivalence = self._build_snapshot_merge_equivalence(
                ws=ws,
                step=step,
                merge_id=merge_id,
                external_drift_files=external_drift_files,
                post_merge_manifest=live_post_manifest,
                candidate_artifact=candidate_artifact,
                criteria_override=criteria_covers_packet,
            )
            proof = {
                "merge_id": merge_id,
                "mode": "snapshot",
                "project_root": str(root),
                "source_manifest": approved,
                "target_manifest": desired,
                "merge_equivalence": merge_equivalence,
            }
            # The post-apply proof is a separate phase; no pre-merge hash may certify the result.
            with service.snapshot_transaction(ws["run_id"], [root] if guarded else [], steps=[pending]) as (conn, gate):
                if self._require_workspace(ws["id"]) != ws:
                    raise WorkspaceConflictError("Workspace changed during merge apply")
                self.db.update_workspace(
                    ws["id"],
                    status="merged",
                    snapshot_manifest=self._merge_manifest_with_diff_archive(
                        ws,
                        diff_archive,
                        files=approved,
                        triignore=triignore.text,
                    ),
                )
                finished_step = gate.finish_merge(step["id"], proof)
                if finished_step["checkpoint"].get("merge_equivalence") != merge_equivalence:
                    self._persist_step_merge_equivalence_in_tx(conn, step["id"], merge_equivalence)
            merge_finished = True
            return {"workspace_id": ws["id"], "mode": "snapshot", "merged": True,
                    "has_conflicts": False, "status": "merged", "target_branch": None,
                    "strategy": strategy, "commits_merged": [], "files_changed": changes,
                    "conflict_files": [], "merge_id": merge_id,
                    "merge_equivalence": merge_equivalence,
                    "message": f"Applied and read back {len(changes)} approved snapshot changes"}
        except BaseException as exc:
            if begun_merge and not merge_finished:
                service.mark_merge_uncertain(step["id"], f"{type(exc).__name__}: {exc}")
            raise
        finally:
            if merge_finished or not begun_merge:
                _rmtree_safe(staging)
                if staging_parent.is_dir():
                    try:
                        staging_parent.rmdir()
                    except OSError:
                        pass

    def _merge_git_gated(
        self,
        service: Any,
        ws: dict[str, Any],
        root: Path,
        target_branch: str | None,
        strategy: str,
        *,
        criteria_covers_packet: bool | None = None,
    ) -> dict[str, Any]:
        from orchestrator.artifacts import digest as _artifact_digest

        source = Path(ws["path"])
        if self.workspace_status(ws["id"])["dirty"]:
            raise WorkspaceConflictError("Candidate workspace has uncommitted changes")
        if self._current_branch_or_head(source) != ws["branch_name"]:
            raise WorkspaceConflictError("Candidate workspace branch changed")
        dirty_main_before = bool(_run_git(root, "status", "--porcelain", "-uall", check=True).stdout.strip())
        if dirty_main_before:
            raise WorkspaceConflictError("Target repository has uncommitted changes")
        branch = self._current_branch_or_head(root)
        target = target_branch or branch
        head_before = _run_git(root, "rev-parse", "HEAD", check=True).stdout.strip()
        ref = "refs/swarm-merge/" + uuid.uuid4().hex
        try:
            self._fetch_workspace_branch_to_ref(root, ws, source, ws["branch_name"], ref)
            commit = _run_git(root, "rev-parse", ref, check=True).stdout.strip()
            step = service.require_candidate(ws["id"], source_commit=commit)
            before = _run_git(root, "rev-parse", target, check=True).stdout.strip()
            preview = _run_git(root, "merge-tree", "--write-tree", before, ref)
            if preview.returncode != 0:
                raise WorkspaceConflictError(f"Git merge preview failed: {preview.stdout} {preview.stderr}")
            desired_tree = preview.stdout.splitlines()[0].strip()
            base_commit = ws.get("base_commit")
            planned_changes_set: set[str] = set(
                ln
                for ln in _run_git(
                    root, "-c", "core.quotepath=false", "diff", "--name-only", before, desired_tree, check=True
                ).stdout.splitlines()
                if ln
            )
            if base_commit:
                base_diff = _run_git(
                    root, "-c", "core.quotepath=false", "diff", "--name-only", base_commit, ref
                )
                if base_diff.returncode == 0:
                    planned_changes_set.update(ln for ln in base_diff.stdout.splitlines() if ln)
            self._require_no_readonly_violations(ws, root, sorted(planned_changes_set), step=step)
            commits = _run_git(root, "rev-list", "--reverse", f"{before}..{ref}", check=True).stdout.splitlines()
            if strategy == "cherry-pick" and _run_git(root, "rev-list", "--merges", f"{before}..{ref}", check=True).stdout.strip():
                raise WorkspaceConflictError("Cherry-pick requires no source-only merge commits")
            candidate_verification = service._latest_verification(step, "candidate")
            candidate_artifact = (
                service._artifact(candidate_verification["artifact_id"])
                if candidate_verification is not None
                else None
            )
            candidate_commit = (
                (candidate_artifact.get("descriptor") or {}).get("source_commit")
                if isinstance(candidate_artifact, dict)
                else None
            ) or commit
            cand_tree_proc = _run_git(root, "rev-parse", f"{candidate_commit}^{{tree}}")
            candidate_tree_sha = (
                cand_tree_proc.stdout.strip()
                if cand_tree_proc.returncode == 0 and cand_tree_proc.stdout.strip()
                else None
            )
            merge_id = "merge_" + uuid.uuid4().hex
            checkpoint = {"merge_id": merge_id, "workspace_id": ws["id"], "mode": "git_clone",
                          "project_root": str(root), "source_commit": commit,
                          "target_before_commit": before, "head_before_commit": head_before,
                          "target_branch": target, "desired_tree": desired_tree, "strategy": strategy}
            service.begin_merge(step["id"], checkpoint)
            merge_finished = False
            try:
                if self._current_branch_or_head(root) != branch or _run_git(root, "rev-parse", target, check=True).stdout.strip() != before:
                    raise WorkspaceConflictError("Git target moved after merge preparation")
                if target != branch and target != "HEAD":
                    _run_git(root, "checkout", target, check=True)
                if commits:
                    args = ("merge", "-m", f"Merge approved workspace {ws['worker_name']}", ref) if strategy == "merge" else ("cherry-pick", *commits)
                    proc = _run_git(root, *self._git_identity_args(root), *args)
                    if proc.returncode:
                        abort = _run_git(root, "merge" if strategy == "merge" else "cherry-pick", "--abort")
                        raise WorkspaceConflictError(f"Git {strategy} failed: {proc.stderr or proc.stdout}; abort={abort.returncode}")
                actual_tree = _run_git(root, "rev-parse", "HEAD^{tree}", check=True).stdout.strip()
                dirty_main_after = bool(_run_git(root, "status", "--porcelain", "-uall", check=True).stdout.strip())
                if actual_tree != desired_tree or dirty_main_after:
                    raise WorkspaceConflictError("Git target differs from approved merge tree")
                target_commit = _run_git(root, "rev-parse", "HEAD", check=True).stdout.strip()
                effective_head_before = head_before if before == head_before else before
                merge_equivalence = self._build_git_merge_equivalence(
                    ws=ws,
                    step=step,
                    merge_id=merge_id,
                    base_commit=base_commit,
                    head_before_merge=effective_head_before,
                    dirty_main_before=dirty_main_before,
                    dirty_main_after=dirty_main_after,
                    target_commit=target_commit,
                    merged_tree_sha=actual_tree,
                    candidate_artifact=candidate_artifact,
                    candidate_commit=candidate_commit,
                    candidate_tree_sha=candidate_tree_sha,
                    criteria_override=criteria_covers_packet,
                )
                proof = {
                    "merge_id": merge_id,
                    "mode": "git_clone",
                    "project_root": str(root),
                    "source_commit": commit,
                    "target_commit": target_commit,
                    "target_tree": actual_tree,
                    "merge_equivalence": merge_equivalence,
                }
                diff_archive = self._capture_git_diff_archive(
                    root,
                    source="merge",
                    base_commit=base_commit,
                    merged_commit=commit,
                    merged_target_commit=target_commit,
                    diff_from=base_commit or before,
                    diff_to=commit if base_commit else target_commit,
                    commits_ahead=None if base_commit else len(commits),
                )
                merged_manifest = self._merge_manifest_with_diff_archive(ws, diff_archive)
                with self.db.transaction() as conn:
                    self.db.update_workspace(
                        ws["id"],
                        status="merged",
                        merged_commit=commit,
                        merged_target_commit=target_commit,
                        snapshot_manifest=merged_manifest,
                    )
                    finished_step = service.finish_merge(step["id"], proof)
                    merge_hist = finished_step["checkpoint"].get("merge_history") or []
                    if merge_hist and isinstance(merge_hist[-1].get("after_manifest"), dict):
                        merge_equivalence["target_manifest_digest"] = _artifact_digest(
                            dict(sorted(merge_hist[-1]["after_manifest"].items()))
                        )
                    if finished_step["checkpoint"].get("merge_equivalence") != merge_equivalence:
                        self._persist_step_merge_equivalence_in_tx(conn, step["id"], merge_equivalence)
                merge_finished = True
                return {"workspace_id": ws["id"], "mode": "git_clone", "merged": True,
                        "has_conflicts": False, "status": "merged", "target_branch": target,
                        "strategy": strategy, "commits_merged": commits,
                        "files_changed": _run_git(
                            root, "-c", "core.quotepath=false", "diff", "--name-only", before, "HEAD", check=True
                        ).stdout.splitlines(),
                        "conflict_files": [], "merge_id": merge_id,
                        "merge_equivalence": merge_equivalence,
                        "message": "Merged and read back the approved candidate"}
            except BaseException as exc:
                if merge_finished:
                    logger.exception(
                        "Post-merge step failed after git merge finished for workspace %s (step %s)",
                        ws["id"],
                        step["id"],
                    )
                else:
                    service.mark_merge_uncertain(step["id"], f"{type(exc).__name__}: {exc}")
                raise
        finally:
            _run_git(root, "update-ref", "-d", ref)

    def _reconcile_merge(
        self,
        service: Any,
        step: dict[str, Any] | None,
        ws: dict[str, Any],
        root: Path,
        *,
        criteria_covers_packet: bool | None = None,
    ) -> dict[str, Any]:
        from orchestrator.artifacts import digest as _artifact_digest

        if step is None:
            raise WorkspaceConflictError("No owning workflow step or uncertain merge checkpoint to reconcile")
        checkpoint = step["checkpoint"].get("merge")
        if not checkpoint or checkpoint.get("workspace_id") != ws["id"] or Path(checkpoint["project_root"]).resolve() != root.resolve():
            raise WorkspaceConflictError("No uncertain merge checkpoint to reconcile or checkpoint identity mismatch")

        existing_proof = checkpoint.get("proof") if isinstance(checkpoint.get("proof"), dict) else None
        if ws["status"] == "merged" and existing_proof is not None and step["state"] in {"integrated_review", "handoff", "done"}:
            if ws["mode"] == "snapshot":
                triignore = _snapshot_triignore(ws, root)
                current = _scan_snapshot_files(root, exclude_root_files=ENV_FILENAMES, triignore=triignore)
                if current != existing_proof.get("target_manifest"):
                    raise WorkspaceConflictError(
                        "Merge receipt already recorded, but current snapshot target differs from original merge proof; inspect manually without replaying writes"
                    )
            else:
                if _run_git(root, "status", "--porcelain", check=True).stdout.strip():
                    raise WorkspaceConflictError(
                        "Merge receipt already recorded, but Git target has uncommitted changes; inspect manually without discarding user edits"
                    )
                head = _run_git(root, "rev-parse", "HEAD", check=True).stdout.strip()
                tree = _run_git(root, "rev-parse", "HEAD^{tree}", check=True).stdout.strip()
                if head != existing_proof.get("target_commit") or tree != existing_proof.get("target_tree"):
                    raise WorkspaceConflictError(
                        "Merge receipt already recorded, but Git target HEAD/tree differs from original merge proof; inspect manually without replaying commits"
                    )
            existing_eq = step["checkpoint"].get("merge_equivalence") or existing_proof.get("merge_equivalence")
            return {
                "workspace_id": ws["id"],
                "mode": ws["mode"],
                "merged": True,
                "has_conflicts": False,
                "status": "merged",
                "reconciled": True,
                "already_merged": True,
                "merge_id": checkpoint["merge_id"],
                "merge_equivalence": existing_eq,
                "message": "Existing merged target and receipt verified; no files or commits replayed",
            }

        if step["state"] not in {"integrating", "reconciliation_required"}:
            raise WorkspaceConflictError("No uncertain merge checkpoint to reconcile")

        candidate_verification = service._latest_verification(step, "candidate")
        candidate_artifact = (
            service._artifact(candidate_verification["artifact_id"])
            if candidate_verification is not None
            else None
        )
        proof: dict[str, Any] = {"merge_id": checkpoint["merge_id"], "mode": ws["mode"], "project_root": str(root)}
        if ws["mode"] == "snapshot":
            triignore = _snapshot_triignore(ws, root)
            current = _scan_snapshot_files(root, exclude_root_files=ENV_FILENAMES, triignore=triignore)
            if current != checkpoint["desired_manifest"]:
                state = "not_applied" if current == checkpoint["before_manifest"] else "partially_applied_or_changed"
                raise WorkspaceConflictError(f"Merge reconciliation needs a decision: {state}; no files replayed")
            baseline = _filter_snapshot_baseline(
                dict((ws.get("snapshot_manifest") or {}).get("files") or {}),
                triignore=triignore,
            )
            before_manifest = checkpoint.get("before_manifest") or {}
            external_drift_files = sorted(
                p for p in set(baseline) | set(before_manifest)
                if baseline.get(p) != before_manifest.get(p)
            )
            approved_manifest = checkpoint.get("source_manifest") or {}
            if approved_manifest.get(TRIIGNORE_FILENAME) != baseline.get(TRIIGNORE_FILENAME):
                live_post_manifest = _scan_snapshot_files(
                    root,
                    exclude_root_files=ENV_FILENAMES,
                    triignore=_parse_triignore(_read_triignore(root)),
                )
            else:
                live_post_manifest = current
            merge_equivalence = self._build_snapshot_merge_equivalence(
                ws=ws,
                step=step,
                merge_id=checkpoint["merge_id"],
                external_drift_files=external_drift_files,
                post_merge_manifest=live_post_manifest,
                candidate_artifact=candidate_artifact,
                criteria_override=criteria_covers_packet,
            )
            proof.update(
                source_manifest=checkpoint["source_manifest"],
                target_manifest=current,
                merge_equivalence=merge_equivalence,
            )
            reconcile_extra: dict[str, Any] = {
                "files": checkpoint["source_manifest"],
                "triignore": triignore.text,
            }
            staging_dir = checkpoint.get("staging_dir")
            if staging_dir and (Path(staging_dir) / "source").is_dir():
                reconcile_archive = self._capture_snapshot_diff_archive(
                    ws["id"],
                    changes=list(checkpoint.get("operations") or []),
                    baseline=baseline,
                    approved=checkpoint["source_manifest"],
                    before=checkpoint["before_manifest"],
                    source_dir=Path(staging_dir) / "source",
                    before_dir=Path(staging_dir) / "before",
                    source="merge",
                )
                updates: dict[str, Any] = {
                    "snapshot_manifest": self._merge_manifest_with_diff_archive(
                        ws, reconcile_archive, **reconcile_extra
                    )
                }
            else:
                updates = {"snapshot_manifest": {**(ws.get("snapshot_manifest") or {}), **reconcile_extra}}
        else:
            if self._current_branch_or_head(root) != checkpoint["target_branch"] and checkpoint["target_branch"] != "HEAD":
                raise WorkspaceConflictError("Git target branch differs from merge checkpoint")
            if _run_git(root, "status", "--porcelain", check=True).stdout.strip():
                raise WorkspaceConflictError("Git target is dirty; reconciliation cannot certify merge")
            tree = _run_git(root, "rev-parse", "HEAD^{tree}", check=True).stdout.strip()
            if tree != checkpoint["desired_tree"]:
                raise WorkspaceConflictError("Git target differs from desired merge tree; no commits replayed")
            head = _run_git(root, "rev-parse", "HEAD", check=True).stdout.strip()
            if _run_git(root, "merge-base", "--is-ancestor", checkpoint["target_before_commit"], head).returncode:
                raise WorkspaceConflictError("Git target no longer descends from merge checkpoint")
            base_commit = ws.get("base_commit")
            cand_commit = (
                (candidate_artifact.get("descriptor") or {}).get("source_commit")
                if isinstance(candidate_artifact, dict)
                else None
            ) or checkpoint.get("source_commit")
            cand_tree_proc = _run_git(root, "rev-parse", f"{cand_commit}^{{tree}}") if cand_commit else None
            cand_tree_sha = (
                cand_tree_proc.stdout.strip()
                if cand_tree_proc is not None and cand_tree_proc.returncode == 0 and cand_tree_proc.stdout.strip()
                else None
            )
            head_before = checkpoint.get("head_before_commit") or checkpoint.get("target_before_commit")
            merge_equivalence = self._build_git_merge_equivalence(
                ws=ws,
                step=step,
                merge_id=checkpoint["merge_id"],
                base_commit=base_commit,
                head_before_merge=head_before,
                dirty_main_before=False,
                dirty_main_after=False,
                target_commit=head,
                merged_tree_sha=tree,
                candidate_artifact=candidate_artifact,
                candidate_commit=cand_commit,
                candidate_tree_sha=cand_tree_sha,
                criteria_override=criteria_covers_packet,
            )
            proof.update(
                source_commit=checkpoint["source_commit"],
                target_commit=head,
                target_tree=tree,
                merge_equivalence=merge_equivalence,
            )
            ws_path = Path(ws["path"])
            use_ws_repo = bool(base_commit) and (ws_path / ".git").exists()
            reconcile_archive = self._capture_git_diff_archive(
                ws_path if use_ws_repo else root,
                source="merge",
                base_commit=base_commit,
                merged_commit=checkpoint["source_commit"],
                merged_target_commit=head,
                diff_from=base_commit if use_ws_repo else checkpoint["target_before_commit"],
                diff_to=checkpoint["source_commit"] if use_ws_repo else head,
            )
            updates = {
                "merged_commit": checkpoint["source_commit"],
                "merged_target_commit": head,
                "snapshot_manifest": self._merge_manifest_with_diff_archive(ws, reconcile_archive),
            }
        guarded = ws["mode"] == "snapshot" and self.db.get_run(ws["run_id"])["workflow_version"] == 5
        if guarded:
            with service.snapshot_transaction(ws["run_id"], [root], steps=[step]) as (conn, gate):
                self.db.update_workspace(ws["id"], status="merged", **updates)
                finished_step = gate.finish_merge(step["id"], proof)
                if finished_step["checkpoint"].get("merge_equivalence") != merge_equivalence:
                    self._persist_step_merge_equivalence_in_tx(conn, step["id"], merge_equivalence)
        else:
            with self.db.transaction() as conn:
                self.db.update_workspace(ws["id"], status="merged", **updates)
                finished_step = service.finish_merge(step["id"], proof)
                merge_hist = finished_step["checkpoint"].get("merge_history") or []
                if ws["mode"] == "git_clone" and merge_hist and isinstance(merge_hist[-1].get("after_manifest"), dict):
                    merge_equivalence["target_manifest_digest"] = _artifact_digest(
                        dict(sorted(merge_hist[-1]["after_manifest"].items()))
                    )
                if finished_step["checkpoint"].get("merge_equivalence") != merge_equivalence:
                    self._persist_step_merge_equivalence_in_tx(conn, step["id"], merge_equivalence)
        if ws["mode"] == "snapshot" and checkpoint.get("staging_dir"):
            reconciled_staging = Path(checkpoint["staging_dir"])
            reconciled_parent = reconciled_staging.parent
            _rmtree_safe(reconciled_staging)
            if reconciled_parent.is_dir():
                try:
                    reconciled_parent.rmdir()
                except OSError:
                    pass
        return {"workspace_id": ws["id"], "mode": ws["mode"], "merged": True,
                "has_conflicts": False, "status": "merged", "reconciled": True,
                "merge_id": checkpoint["merge_id"], "merge_equivalence": merge_equivalence,
                "message": "Existing target verified; no files or commits replayed"}

    def _workspace_merge_legacy(
        self,
        workspace_id: str,
        target_branch: str | None = None,
        strategy: str = "merge",
    ) -> dict[str, Any]:
        """Merge or cherry-pick a workspace cleanly back into the main repo, aborting on conflict."""
        if strategy not in VALID_MERGE_STRATEGIES:
            raise ValueError(
                f"Invalid merge strategy {strategy!r}; expected one of {sorted(VALID_MERGE_STRATEGIES)}"
            )

        ws = self._require_workspace(workspace_id)
        ws_path = Path(ws["path"])
        if not ws_path.exists():
            raise FileNotFoundError(f"Workspace directory missing: {ws_path}")

        if ws["mode"] == "git_clone":
            with self._lock:
                ws_status = self.workspace_status(workspace_id)
                if ws_status["dirty"]:
                    raise WorkspaceConflictError(
                        f"Workspace {workspace_id} has uncommitted changes; commit or discard before merging"
                    )

                repo_root = self.workspace_source_root(ws)
                ws_branch = ws["branch_name"]
                if not ws_branch:
                    raise WorkspaceError(f"Workspace {workspace_id} has no branch_name")

                actual_branch = self._current_branch_or_head(ws_path)
                if actual_branch != ws_branch:
                    raise WorkspaceConflictError(
                        f"Workspace {workspace_id} is on {actual_branch!r}; expected branch {ws_branch!r}"
                    )

                current_branch = self._current_branch_or_head(repo_root)
                resolved_target = target_branch or current_branch

                if resolved_target != current_branch and resolved_target != "HEAD":
                    dirty_main = _run_git(repo_root, "status", "--porcelain")
                    if dirty_main.stdout.strip():
                        raise WorkspaceConflictError(
                            f"Main repository has uncommitted changes; cannot switch to {resolved_target}"
                        )
                    _run_git(repo_root, "checkout", resolved_target, check=True)

                merge_ref = f"refs/swarm-merge/{_sanitize_segment(workspace_id, uuid.uuid4().hex[:8])}"
                identity_args = self._git_identity_args(repo_root)
                commits_to_apply: list[str] = []
                files_changed: list[str] = []

                try:
                    before_commit = _run_git(repo_root, "rev-parse", "HEAD", check=True).stdout.strip()
                    self._fetch_workspace_branch_to_ref(
                        repo_root, ws, ws_path, ws_branch, merge_ref
                    )
                    # Proof refers to the fetched source, never a later mutable workspace HEAD.
                    source_commit = _run_git(repo_root, "rev-parse", merge_ref, check=True).stdout.strip()
                    diff_proc = _run_git(
                        repo_root,
                        "-c",
                        "core.quotepath=false",
                        "diff",
                        "--name-only",
                        f"{resolved_target}...{merge_ref}",
                    )
                    if diff_proc.returncode == 0:
                        files_changed = [ln for ln in diff_proc.stdout.splitlines() if ln]
                    ro_check_files = set(files_changed)
                    if ws.get("base_commit"):
                        base_diff_proc = _run_git(
                            repo_root,
                            "-c",
                            "core.quotepath=false",
                            "diff",
                            "--name-only",
                            f"{ws['base_commit']}..{merge_ref}",
                        )
                        if base_diff_proc.returncode == 0:
                            ro_check_files.update(ln for ln in base_diff_proc.stdout.splitlines() if ln)
                    self._require_no_readonly_violations(ws, repo_root, sorted(ro_check_files))

                    rev_args = ["--reverse", f"{resolved_target}..{merge_ref}"]
                    if strategy == "cherry-pick":
                        merges = _run_git(
                            repo_root, "rev-list", "--merges", f"{resolved_target}..{merge_ref}", check=True
                        )
                        if merges.stdout.strip():
                            raise WorkspaceConflictError(
                                "Cherry-pick cannot preserve source-only merge commits; use strategy='merge'"
                            )
                        if ws["merged_commit"] and ws["merged_target_commit"]:
                            # Only skip history certified by a prior merge into this target lineage.
                            source_diverged = _run_git(
                                repo_root, "rev-list", "-1", ws["merged_commit"], "--not", merge_ref, check=True
                            ).stdout.strip()
                            target_diverged = _run_git(
                                repo_root, "rev-list", "-1", ws["merged_target_commit"], "--not", resolved_target, check=True
                            ).stdout.strip()
                            if not source_diverged and not target_diverged:
                                rev_args.append(f"^{ws['merged_commit']}")
                    rev_proc = _run_git(repo_root, "rev-list", *rev_args, check=True)
                    commits_to_apply = [ln.strip() for ln in rev_proc.stdout.splitlines() if ln.strip()]

                    if not commits_to_apply:
                        target_commit = _run_git(repo_root, "rev-parse", "HEAD", check=True).stdout.strip()
                        base_commit = ws.get("base_commit")
                        diff_archive = self._capture_git_diff_archive(
                            repo_root,
                            source="merge",
                            base_commit=base_commit,
                            merged_commit=source_commit,
                            merged_target_commit=target_commit,
                            diff_from=base_commit or before_commit,
                            diff_to=source_commit if base_commit else target_commit,
                            commits_ahead=None if base_commit else 0,
                        )
                        self.db.update_workspace(
                            workspace_id,
                            status="merged",
                            merged_commit=source_commit,
                            merged_target_commit=target_commit,
                            snapshot_manifest=self._merge_manifest_with_diff_archive(ws, diff_archive),
                        )
                        return {
                            "workspace_id": workspace_id,
                            "mode": ws["mode"],
                            "merged": True,
                            "has_conflicts": False,
                            "status": "merged",
                            "target_branch": resolved_target,
                            "strategy": strategy,
                            "commits_merged": [],
                            "files_changed": files_changed,
                            "conflict_files": [],
                            "message": f"Already up to date on {resolved_target}",
                        }

                    if strategy == "cherry-pick" and len(commits_to_apply) > 1:
                        preflight = _run_git(
                            repo_root,
                            "merge-tree",
                            "--write-tree",
                            "--name-only",
                            "-z",
                            resolved_target,
                            merge_ref,
                        )
                        if preflight.returncode == 1:
                            header_part = preflight.stdout.split("\x00\x00", 1)[0]
                            tokens = [t for t in header_part.split("\x00") if t]
                            conflict_files = sorted(set(tokens[1:])) if len(tokens) > 1 else files_changed
                            self.db.update_workspace(workspace_id, status="conflict")
                            return {
                                "workspace_id": workspace_id,
                                "mode": ws["mode"],
                                "merged": False,
                                "has_conflicts": True,
                                "status": "conflict",
                                "target_branch": resolved_target,
                                "strategy": strategy,
                                "commits_merged": [],
                                "files_changed": files_changed,
                                "conflict_files": conflict_files,
                                "message": "cherry-pick aborted before applying commits due to conflict",
                            }

                    if strategy == "merge":
                        op_proc = _run_git(
                            repo_root,
                            *identity_args,
                            "merge",
                            "-m",
                            f"Merge workspace {ws['worker_name']} ({ws_branch})",
                            merge_ref,
                        )
                    else:
                        op_proc = _run_git(
                            repo_root,
                            *identity_args,
                            "cherry-pick",
                            *commits_to_apply,
                        )

                    if op_proc.returncode != 0:
                        unmerged_proc = _run_git(
                            repo_root,
                            "-c",
                            "core.quotepath=false",
                            "diff",
                            "--name-only",
                            "--diff-filter=U",
                        )
                        conflict_files = [
                            ln for ln in unmerged_proc.stdout.splitlines() if ln
                        ]
                        abort_cmd = "merge" if strategy == "merge" else "cherry-pick"
                        _run_git(repo_root, abort_cmd, "--abort")
                        if not conflict_files:
                            # Fallback if aborted due to overlapping untracked/dirty local file.
                            conflict_files = files_changed
                        self.db.update_workspace(workspace_id, status="conflict")
                        err_detail = (op_proc.stderr or op_proc.stdout or "").strip()
                        return {
                            "workspace_id": workspace_id,
                            "mode": ws["mode"],
                            "merged": False,
                            "has_conflicts": True,
                            "status": "conflict",
                            "target_branch": resolved_target,
                            "strategy": strategy,
                            "commits_merged": [],
                            "files_changed": files_changed,
                            "conflict_files": sorted(set(conflict_files)),
                            "message": f"{strategy} aborted due to conflict: {err_detail}",
                        }

                    target_commit = _run_git(repo_root, "rev-parse", "HEAD", check=True).stdout.strip()
                    base_commit = ws.get("base_commit")
                    diff_archive = self._capture_git_diff_archive(
                        repo_root,
                        source="merge",
                        base_commit=base_commit,
                        merged_commit=source_commit,
                        merged_target_commit=target_commit,
                        diff_from=base_commit or before_commit,
                        diff_to=source_commit if base_commit else target_commit,
                        commits_ahead=None if base_commit else len(commits_to_apply),
                    )
                    self.db.update_workspace(
                        workspace_id,
                        status="merged",
                        merged_commit=source_commit,
                        merged_target_commit=target_commit,
                        snapshot_manifest=self._merge_manifest_with_diff_archive(ws, diff_archive),
                    )
                    return {
                        "workspace_id": workspace_id,
                        "mode": ws["mode"],
                        "merged": True,
                        "has_conflicts": False,
                        "status": "merged",
                        "target_branch": resolved_target,
                        "strategy": strategy,
                        "commits_merged": commits_to_apply,
                        "files_changed": files_changed,
                        "conflict_files": [],
                        "message": f"Merged {len(commits_to_apply)} commit(s) into {resolved_target}",
                    }
                finally:
                    _run_git(repo_root, "update-ref", "-d", merge_ref)

        # Snapshot mode 3-way merge
        with self._lock:
            manifest = ws.get("snapshot_manifest") or {}
            project_root = self.workspace_source_root(ws)
            triignore = _snapshot_triignore(ws, project_root)
            baseline: dict[str, str] = _filter_snapshot_baseline(
                dict(manifest.get("files") or {}),
                triignore=triignore,
            )
            exclude_env = frozenset(ENV_FILENAMES)
            ws_files = _scan_snapshot_files(ws_path, exclude_root_files=exclude_env, triignore=triignore)
            root_files = _scan_snapshot_files(project_root, exclude_root_files=exclude_env, triignore=triignore)

            all_paths = sorted(set(baseline) | set(ws_files) | set(root_files))
            files_changed: list[str] = []
            conflict_files: list[str] = []
            ops: list[tuple[str, str]] = []

            for rel_path in all_paths:
                b = baseline.get(rel_path)
                w = ws_files.get(rel_path)
                r = root_files.get(rel_path)
                if w == b:
                    continue
                files_changed.append(rel_path)
                if r != b and w != r:
                    conflict_files.append(rel_path)
                elif w is None:
                    ops.append(("delete", rel_path))
                else:
                    ops.append(("write", rel_path))

            self._require_no_readonly_violations(ws, project_root, files_changed)

            if conflict_files:
                self.db.update_workspace(workspace_id, status="conflict")
                return {
                    "workspace_id": workspace_id,
                    "mode": ws["mode"],
                    "merged": False,
                    "has_conflicts": True,
                    "status": "conflict",
                    "target_branch": None,
                    "strategy": strategy,
                    "commits_merged": [],
                    "files_changed": files_changed,
                    "conflict_files": conflict_files,
                    "message": f"Snapshot merge aborted due to conflict on: {', '.join(conflict_files)}",
                }

            diff_archive = self._capture_snapshot_diff_archive(
                workspace_id,
                changes=files_changed,
                baseline=baseline,
                approved=ws_files,
                before=root_files,
                source_dir=ws_path,
                before_dir=project_root,
                source="merge",
            )

            for kind, rel_path in ops:
                target_file = project_root / rel_path
                if kind == "delete":
                    if target_file.exists():
                        target_file.unlink()
                else:
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ws_path / rel_path, target_file)

            new_manifest = {
                **manifest,
                "project_root": str(project_root),
                "copy_env": bool(manifest.get("copy_env", True)),
                "files": ws_files,
                "triignore": triignore.text,
                "diff_archive": diff_archive,
            }
            self.db.update_workspace(
                workspace_id,
                status="merged",
                snapshot_manifest=new_manifest,
            )
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "merged": True,
                "has_conflicts": False,
                "status": "merged",
                "target_branch": None,
                "strategy": strategy,
                "commits_merged": [],
                "files_changed": files_changed,
                "conflict_files": [],
                "message": f"Applied {len(ops)} snapshot file change(s) cleanly",
            }

    def workspace_cleanup(
        self, workspace_id: str, force: bool = False,
    ) -> dict[str, Any]:
        ws = self._require_workspace(workspace_id)
        with self._workspace_mutation_lock(ws, self.workspace_source_root(ws)):
            return self._workspace_cleanup_locked(workspace_id, force)

    def _workspace_cleanup_locked(
        self,
        workspace_id: str,
        force: bool = False,
    ) -> dict[str, Any]:
        """Remove only clean merged workspaces, with persisted source-commit proof for Git clones."""
        del force  # Strict safety guard: never allow bypassing unmerged or dirty checks.
        with self._lock:
            ws = self._require_workspace(workspace_id)
            ws_path = Path(ws["path"])

            if ws["status"] == "cleaned" and not ws_path.exists() and not _is_reparse_or_symlink(ws_path):
                return {
                    "workspace_id": workspace_id,
                    "cleaned": True,
                    "already_cleaned": True,
                    "status": "cleaned",
                    "path": ws["path"],
                }

            if ws["status"] != "merged":
                raise WorkspaceCleanupGuardError(
                    f"Refusing cleanup for workspace {workspace_id}: status is {ws['status']!r}, must be 'merged'"
                )

            run = self.db.get_run(ws["run_id"])
            if run is None:
                raise NotFoundError(f"Run not found: {ws['run_id']}")

            if run["status"] == "active":
                if working := self._working_workspace_guard(ws):
                    raise WorkspaceCleanupGuardError(working)
                if run["workflow_version"] != 0:
                    from orchestrator.workflow import WorkflowService
                    WorkflowService(self.db).require_integrated(workspace_id)

                is_empty_git_shell = (
                    ws["mode"] == "git_clone"
                    and ws_path.is_dir()
                    and not (ws_path / ".git").exists()
                    and not any(ws_path.iterdir())
                )
                if not is_empty_git_shell:
                    status_info = self.checkout_status(workspace_id)
                    if status_info["dirty"] or status_info["has_uncommitted_changes"]:
                        raise WorkspaceCleanupGuardError(
                            f"Refusing cleanup for workspace {workspace_id}: workspace has uncommitted changes ({status_info['uncommitted_files']})"
                        )

                if ws["mode"] == "git_clone":
                    if not ws["merged_commit"] or not ws["merged_target_commit"]:
                        raise WorkspaceCleanupGuardError(
                            f"Refusing cleanup for workspace {workspace_id}: missing merged commit proof; merge again"
                        )
                    self._require_retained_commit(self.workspace_source_root(ws), ws["merged_target_commit"], "Merged target commit")
                    if ws_path.exists():
                        if (ws_path / ".git").exists():
                            actual_branch = self._current_branch_or_head(ws_path)
                            if actual_branch != ws["branch_name"]:
                                raise WorkspaceCleanupGuardError(
                                    f"Refusing cleanup for workspace {workspace_id}: on {actual_branch!r}, "
                                    f"expected branch {ws['branch_name']!r}"
                                )
                            current_head = _run_git(ws_path, "rev-parse", "HEAD", check=True).stdout.strip()
                            if current_head != ws["merged_commit"]:
                                raise WorkspaceCleanupGuardError(
                                    f"Refusing cleanup for workspace {workspace_id}: HEAD {current_head} "
                                    f"differs from merged commit {ws['merged_commit']}; merge again"
                                )
                            self._require_preserved_clone_refs(ws)
                        elif any(ws_path.iterdir()):
                            raise WorkspaceCleanupGuardError(
                                f"Refusing cleanup for workspace {workspace_id}: missing .git metadata in non-empty directory"
                            )
            elif run["status"] in {"completed", "archived", "failed"}:
                safety = self.workspace_gc_safety(workspace_id)
                if not safety["safe_to_clean"]:
                    raise WorkspaceCleanupGuardError(
                        f"Refusing cleanup for workspace {workspace_id}: {safety['reason']}"
                    )
            else:
                raise WorkspaceCleanupGuardError(
                    f"Refusing cleanup for workspace {workspace_id}: unsupported run status {run['status']!r}"
                )

            cleaned_manifest = self._prepare_pre_cleanup_manifest(ws, ws_path)
            self.remove_workspace_checkout(ws)
            parent = ws_path.parent
            if parent.name == WORKSPACES_DIRNAME and parent.exists():
                try:
                    parent.rmdir()
                except OSError:
                    pass

            if cleaned_manifest is not None:
                self.db.update_workspace(workspace_id, status="cleaned", snapshot_manifest=cleaned_manifest)
            else:
                self.db.update_workspace(workspace_id, status="cleaned")
            return {
                "workspace_id": workspace_id,
                "cleaned": True,
                "already_cleaned": False,
                "status": "cleaned",
                "path": ws["path"],
            }

    def workspace_gc_safety(self, workspace_id: str) -> dict[str, Any]:
        """Statically inspect whether a non-active workspace is safe for GC reclamation.

        Enforces the same static safety guards as ``workspace_cleanup`` (merged status,
        +A:0 / ~M:0 / -D:0, and Git merged-commit proof + branch/HEAD invariants)
        without bypassing ``WorkspaceCleanupGuardError`` boundaries.
        """
        return self._workspace_gc_safety(self._require_workspace(workspace_id), self.checkout_status)

    def workspace_storage_checks(
        self, ws: dict[str, Any], *, gc_details: bool = False,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Read-only verdicts for one storage inventory row, never used as removal authority."""
        if ws["status"] == "merged":
            return self._workspace_gc_safety(ws, self.checkout_status), None
        # GC and explicit discard have different guard reasons but inspect the same checkout.
        read_status = cache(self.checkout_status)
        discard = self._workspace_discard_check(ws, read_status)
        if ws["mode"] == "snapshot" and "added_count" in discard and not gc_details:
            return None, discard
        return self._workspace_gc_safety(ws, read_status), discard

    def _working_workspace_guard(self, ws: dict[str, Any]) -> str | None:
        with self.db.read_connection() as conn:
            worker = conn.execute("""SELECT name FROM workers WHERE run_id=? AND status='working'
                AND (name=? OR workspace_id=?) ORDER BY name LIMIT 1""",
                (ws["run_id"], ws["worker_name"], ws["id"])).fetchone()
            if worker:
                return (f"Worker {worker['name']} is still recorded as working; confirm it ended "
                        "and record worker_status_update(status='stopped') before cleanup")
            candidates = conn.execute(
                """SELECT name, updated_at FROM workers
                WHERE run_id=? AND status!='killed' AND (name=? OR workspace_id=?)
                ORDER BY name""",
                (ws["run_id"], ws["worker_name"], ws["id"]),
            ).fetchall()
            for candidate in candidates:
                if self.db._post_close_confirmed_spawn_ts(
                    conn, ws["run_id"], candidate["name"], float(candidate["updated_at"])
                ) is not None:
                    return (
                        f"Worker {candidate['name']} had a spawn confirmed after the run ended and has not "
                        "been confirmed stopped; confirm it ended, then use 标记已停止 on that member in the "
                        "console (or record worker_status_update(status='stopped')) before cleanup"
                    )
        return None

    def _workspace_gc_safety(
        self, ws: dict[str, Any], read_status: Callable[[str], dict[str, Any]],
    ) -> dict[str, Any]:
        workspace_id = ws["id"]
        ws_path = Path(ws["path"])
        is_reparse = _is_reparse_or_symlink(ws_path)
        exists = ws_path.exists() or is_reparse

        if ws["status"] == "cleaned":
            if not exists:
                return {
                    "workspace_id": workspace_id,
                    "mode": ws["mode"],
                    "status": ws["status"],
                    "exists": False,
                    "safe_to_clean": True,
                    "reason": "Already cleaned",
                    "added_count": 0,
                    "modified_count": 0,
                    "deleted_count": 0,
                    "added_files": [],
                    "modified_files": [],
                    "deleted_files": [],
                }
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": True,
                "safe_to_clean": False,
                "reason": "Workspace status is 'cleaned' in DB, but directory still exists on disk",
                "added_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "added_files": [],
                "modified_files": [],
                "deleted_files": [],
            }

        unsafe_reason = self._working_workspace_guard(ws) if ws["status"] == "merged" else None
        if is_reparse:
            unsafe_reason = "Workspace path is a symlink or junction; refusing automatic cleanup"
        elif unsafe_reason is None and ws["status"] == "merged" and ws["mode"] == "git_clone":
            try:
                if not ws["merged_commit"] or not ws["merged_target_commit"]:
                    raise WorkspaceCleanupGuardError("Missing merged commit proof; merge again")
                self._require_retained_commit(self.workspace_source_root(ws), ws["merged_target_commit"], "Merged target commit")
                if self._uses_git_worktree(ws):
                    self._worktree_cleanup_preflight(
                        self.workspace_source_root(ws), ws_path, ws["branch_name"], ws["merged_commit"]
                    )
            except WorkspaceCleanupGuardError as exc:
                unsafe_reason = str(exc)

        if unsafe_reason is not None:
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": exists,
                "safe_to_clean": False,
                "reason": unsafe_reason,
                "added_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "added_files": [],
                "modified_files": [],
                "deleted_files": [],
            }

        if not exists:
            if ws["status"] != "merged":
                return {
                    "workspace_id": workspace_id,
                    "mode": ws["mode"],
                    "status": ws["status"],
                    "exists": False,
                    "safe_to_clean": False,
                    "reason": f"Workspace directory missing on disk and status is {ws['status']!r}, not 'merged'",
                    "added_count": 0,
                    "modified_count": 0,
                    "deleted_count": 0,
                    "added_files": [],
                    "modified_files": [],
                    "deleted_files": [],
                }
            if ws["mode"] == "git_clone" and (not ws["merged_commit"] or not ws["merged_target_commit"]):
                return {
                    "workspace_id": workspace_id,
                    "mode": ws["mode"],
                    "status": ws["status"],
                    "exists": False,
                    "safe_to_clean": False,
                    "reason": "Missing merged commit proof; merge again",
                    "added_count": 0,
                    "modified_count": 0,
                    "deleted_count": 0,
                    "added_files": [],
                    "modified_files": [],
                    "deleted_files": [],
                }
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": False,
                "safe_to_clean": True,
                "reason": "Merged workspace directory already absent on disk",
                "added_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "added_files": [],
                "modified_files": [],
                "deleted_files": [],
            }

        if ws["mode"] == "snapshot":
            try:
                status_info = read_status(workspace_id)
            except (WorkspaceError, OSError, NotFoundError) as exc:
                logger.warning("Snapshot GC inspection failed for %s: %s", workspace_id, exc)
                return {
                    "workspace_id": workspace_id,
                    "mode": ws["mode"],
                    "status": ws["status"],
                    "exists": True,
                    "safe_to_clean": False,
                    "reason": f"Snapshot inspection error: {exc}",
                    "added_count": 0,
                    "modified_count": 0,
                    "deleted_count": 0,
                    "added_files": [],
                    "modified_files": [],
                    "deleted_files": [],
                }
            added_files = list(status_info.get("added_files") or [])
            modified_files = list(status_info.get("modified_files") or [])
            deleted_files = list(status_info.get("deleted_files") or [])
            if ws["status"] != "merged":
                safe = False
                reason = (
                    f"Workspace status is {ws['status']!r}, not 'merged' "
                    f"(+A:{len(added_files)}, ~M:{len(modified_files)})"
                )
            elif added_files or modified_files or deleted_files or status_info.get("dirty"):
                safe = False
                reason = (
                    f"Unmerged snapshot changes (+A:{len(added_files)}, "
                    f"~M:{len(modified_files)}, -D:{len(deleted_files)})"
                )
            else:
                safe = True
                reason = "Merged snapshot workspace is clean (+A:0, ~M:0)"
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": True,
                "safe_to_clean": safe,
                "reason": reason,
                "added_count": len(added_files),
                "modified_count": len(modified_files),
                "deleted_count": len(deleted_files),
                "added_files": added_files,
                "modified_files": modified_files,
                "deleted_files": deleted_files,
            }

        # git_clone mode
        is_empty_git_shell = (
            ws_path.is_dir()
            and not (ws_path / ".git").exists()
            and not any(ws_path.iterdir())
        )
        if is_empty_git_shell:
            if ws["status"] != "merged":
                safe = False
                reason = f"Workspace status is {ws['status']!r}, not 'merged'"
            elif not ws["merged_commit"] or not ws["merged_target_commit"]:
                safe = False
                reason = "Missing merged commit proof; merge again"
            else:
                safe = True
                reason = "Merged empty git_clone shell is clean (+A:0, ~M:0)"
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": True,
                "safe_to_clean": safe,
                "reason": reason,
                "added_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "added_files": [],
                "modified_files": [],
                "deleted_files": [],
            }

        if not (ws_path / ".git").exists():
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": True,
                "safe_to_clean": False,
                "reason": "Missing .git metadata in non-empty directory",
                "added_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "added_files": [],
                "modified_files": [],
                "deleted_files": [],
            }

        try:
            status_info = read_status(workspace_id)
            added_set: set[str] = set()
            modified_set: set[str] = set()
            deleted_set: set[str] = set()

            for line in status_info.get("porcelain_lines") or []:
                code = line[:2]
                entry = line[3:] if len(line) > 3 else line.strip()
                if " -> " in entry:
                    entry = entry.split(" -> ", 1)[1]
                if code == "??" or ("A" in code and "D" not in code):
                    added_set.add(entry)
                elif "D" in code:
                    deleted_set.add(entry)
                else:
                    modified_set.add(entry)

            actual_branch = self._current_branch_or_head(ws_path)
            current_head = _run_git(ws_path, "rev-parse", "HEAD", check=True).stdout.strip()
            ref_commit = ws["merged_commit"] or ws["base_commit"]
            if ref_commit and current_head != ref_commit:
                diff_ns = _run_git(
                    ws_path,
                    "-c",
                    "core.quotepath=false",
                    "diff",
                    "--name-status",
                    f"{ref_commit}..HEAD",
                )
                if diff_ns.returncode == 0:
                    for ln in diff_ns.stdout.splitlines():
                        if not ln.strip():
                            continue
                        parts = ln.split("\t")
                        st_code = parts[0].strip()
                        fpath = parts[-1].strip()
                        if st_code.startswith("A"):
                            added_set.add(fpath)
                        elif st_code.startswith("D"):
                            deleted_set.add(fpath)
                        else:
                            modified_set.add(fpath)

            added_files = sorted(added_set)
            modified_files = sorted(modified_set)
            deleted_files = sorted(deleted_set)

            if ws["status"] != "merged":
                safe = False
                reason = (
                    f"Workspace status is {ws['status']!r}, not 'merged' "
                    f"(+A:{len(added_files)}, ~M:{len(modified_files)})"
                )
            elif not ws["merged_commit"] or not ws["merged_target_commit"]:
                safe = False
                reason = "Missing merged commit proof; merge again"
            elif actual_branch != ws["branch_name"]:
                safe = False
                reason = f"Workspace is on {actual_branch!r}, expected branch {ws['branch_name']!r}"
            elif current_head != ws["merged_commit"]:
                safe = False
                reason = (
                    f"HEAD {current_head} differs from merged commit {ws['merged_commit']}; "
                    "merge again"
                )
            elif (
                status_info.get("dirty")
                or status_info.get("has_uncommitted_changes")
                or added_files
                or modified_files
                or deleted_files
            ):
                safe = False
                reason = (
                    f"Workspace has unmerged/uncommitted changes (+A:{len(added_files)}, "
                    f"~M:{len(modified_files)}, -D:{len(deleted_files)})"
                )
            else:
                self._require_preserved_clone_refs(ws)
                safe = True
                reason = "Merged git_clone workspace is clean (+A:0, ~M:0)"

            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": True,
                "safe_to_clean": safe,
                "reason": reason,
                "added_count": len(added_files),
                "modified_count": len(modified_files),
                "deleted_count": len(deleted_files),
                "added_files": added_files,
                "modified_files": modified_files,
                "deleted_files": deleted_files,
            }
        except (WorkspaceError, OSError) as exc:
            logger.warning("Git GC inspection failed for %s: %s", workspace_id, exc)
            return {
                "workspace_id": workspace_id,
                "mode": ws["mode"],
                "status": ws["status"],
                "exists": True,
                "safe_to_clean": False,
                "reason": f"Git inspection error: {exc}",
                "added_count": 0,
                "modified_count": 0,
                "deleted_count": 0,
                "added_files": [],
                "modified_files": [],
                "deleted_files": [],
            }

    def workspace_gc_cleanup(self, workspace_id: str) -> dict[str, Any]:
        """Reclaim a non-active merged workspace after verifying all static cleanup guards."""
        ws = self._require_workspace(workspace_id)
        with self._workspace_mutation_lock(ws, self.workspace_source_root(ws)):
            with self._lock:
                ws = self._require_workspace(workspace_id)
                ws_path = Path(ws["path"])
                if ws["status"] == "cleaned" and not ws_path.exists() and not _is_reparse_or_symlink(ws_path):
                    return {
                        "workspace_id": workspace_id,
                        "cleaned": True,
                        "already_cleaned": True,
                        "status": "cleaned",
                        "path": ws["path"],
                    }

                run = self.db.get_run(ws["run_id"])
                if run is None:
                    raise NotFoundError(f"Run not found: {ws['run_id']}")
                if not (
                    run["status"] in {"completed", "archived"}
                    or (run["status"] == "failed" and ws["status"] == "merged")
                ):
                    raise WorkspaceCleanupGuardError(
                        f"Refusing GC cleanup for workspace {workspace_id}: run status is {run['status']!r}"
                    )

                safety = self.workspace_gc_safety(workspace_id)
                if not safety["safe_to_clean"]:
                    raise WorkspaceCleanupGuardError(
                        f"Refusing GC cleanup for workspace {workspace_id}: {safety['reason']}"
                    )

                cleaned_manifest = self._prepare_pre_cleanup_manifest(ws, ws_path)
                self.remove_workspace_checkout(ws)
                parent = ws_path.parent
                if parent.name == WORKSPACES_DIRNAME and parent.exists():
                    try:
                        parent.rmdir()
                    except OSError:
                        pass

                if cleaned_manifest is not None:
                    self.db.update_workspace(workspace_id, status="cleaned", snapshot_manifest=cleaned_manifest)
                else:
                    self.db.update_workspace(workspace_id, status="cleaned")
                return {
                    "workspace_id": workspace_id,
                    "cleaned": True,
                    "already_cleaned": False,
                    "status": "cleaned",
                    "path": ws["path"],
                }

    # ------------------------------------------------------------------
    # v0.6.11: discard clean, never-merged workspaces of finished runs.
    #
    # ``workspace_cleanup`` / GC only reclaim *merged* workspaces, so a workspace whose author never
    # started (cancelled dispatch) or never wrote anything stays on disk forever once its run fails
    # or is archived.  Discard is the narrow complement: the run must be finished, the checkout must
    # be byte-identical to its baseline (+A:0 / ~M:0 / -D:0, Git HEAD at the base commit, branch
    # unchanged), no native wake for its author may be unresolved, and a bound author must not be
    # recorded as still working.  Any change at all keeps the "unmerged work is never deleted" rule.
    # ------------------------------------------------------------------
    _DISCARD_RUN_STATUSES = frozenset({"failed", "archived", "completed"})
    _DISCARDABLE_WS_STATUSES = frozenset({"active", "verified", "conflict"})

    def _unresolved_actions_for(self, ws: dict[str, Any]) -> list[dict[str, Any]]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT action_id, recipient, action_type, status, snapshot_json FROM native_actions "
                "WHERE run_id=? AND status IN ('claimed','invoking','needs_reconciliation')",
                (ws["run_id"],),
            ).fetchall()
        result = []
        for row in rows:
            try:
                snapshot = json.loads(row["snapshot_json"] or "{}")
            except (TypeError, ValueError):
                snapshot = {}
            if row["recipient"] == ws["worker_name"] or snapshot.get("dispatch_workspace_id") == ws["id"]:
                result.append({
                    "action_id": row["action_id"],
                    "recipient": row["recipient"],
                    "action_type": row["action_type"],
                    "status": row["status"],
                })
        return result

    def workspace_discard_check(self, workspace_id: str) -> dict[str, Any]:
        """Read-only: may this workspace be discarded?  Never mutates disk or state.db."""
        return self._workspace_discard_check(self._require_workspace(workspace_id), self.checkout_status)

    def _workspace_discard_check(
        self, ws: dict[str, Any], read_status: Callable[[str], dict[str, Any]],
    ) -> dict[str, Any]:
        workspace_id = ws["id"]
        ws_path = Path(ws["path"])
        is_reparse = _is_reparse_or_symlink(ws_path)
        exists = ws_path.exists() or is_reparse
        base = {
            "workspace_id": workspace_id,
            "run_id": ws["run_id"],
            "worker_name": ws["worker_name"],
            "mode": ws["mode"],
            "status": ws["status"],
            "path": ws["path"],
            "exists": bool(exists),
            "unresolved_actions": [],
        }

        def verdict(ok: bool, reason: str, **extra: Any) -> dict[str, Any]:
            return {**base, **extra, "discardable": ok, "reason": reason}

        if ws["status"] == "cleaned":
            if exists:
                return verdict(False, "Status is 'cleaned' but the directory still exists; inspect it manually")
            return verdict(True, "Already discarded or cleaned", already_cleaned=True)
        if ws["status"] == "merged":
            return verdict(False, "Workspace is merged; use workspace_cleanup / GC instead")
        if ws["status"] not in self._DISCARDABLE_WS_STATUSES:
            return verdict(False, f"Workspace status {ws['status']!r} cannot be discarded")
        run = self.db.get_run(ws["run_id"])
        if run is None:
            return verdict(False, f"Run not found: {ws['run_id']}")
        if run["status"] not in self._DISCARD_RUN_STATUSES:
            return verdict(False, f"Run status is {run['status']!r}; discard only applies to failed, archived or completed runs")
        if is_reparse:
            return verdict(False, "Workspace path is a symlink or junction; refusing automatic removal")
        unresolved = self._unresolved_actions_for(ws)
        if unresolved:
            return verdict(
                False,
                f"{len(unresolved)} native action(s) for this workspace are unresolved; reconcile them first "
                "(list_agents observation, then native_action_update(action='reconcile'))",
                unresolved_actions=unresolved,
            )
        if working := self._working_workspace_guard(ws):
            return verdict(False, working)

        try:
            if self._uses_git_worktree(ws):
                self._worktree_cleanup_preflight(self.workspace_source_root(ws), ws_path, ws["branch_name"], ws["base_commit"])
        except (WorkspaceError, WorkspaceCleanupGuardError, OSError, subprocess.CalledProcessError) as exc:
            return verdict(False, f"Worktree cleanup preflight: {exc}")

        if not exists:
            return verdict(True, "Directory already absent; only the record remains",
                           added_count=0, modified_count=0, deleted_count=0)

        try:
            status_info = read_status(workspace_id)
        except (WorkspaceError, WorkspaceCleanupGuardError, OSError, NotFoundError) as exc:
            return verdict(False, f"Inspection error: {exc}")
        if ws["mode"] == "snapshot":
            added = list(status_info.get("added_files") or [])
            modified = list(status_info.get("modified_files") or [])
            deleted = list(status_info.get("deleted_files") or [])
            counts = {"added_count": len(added), "modified_count": len(modified), "deleted_count": len(deleted)}
            if added or modified or deleted or status_info.get("dirty"):
                return verdict(
                    False,
                    f"Snapshot has changes (+A:{len(added)}, ~M:{len(modified)}, -D:{len(deleted)}); "
                    "never discard unmerged work",
                    **counts,
                )
            return verdict(True, "Snapshot is identical to its baseline (+A:0, ~M:0, -D:0)", **counts)

        # git_clone (clone or linked worktree)
        if not (ws_path / ".git").exists():
            if any(ws_path.iterdir()):
                return verdict(False, "Missing .git metadata in a non-empty directory")
            return verdict(True, "Empty git_clone shell", added_count=0, modified_count=0, deleted_count=0)
        try:
            actual_branch = self._current_branch_or_head(ws_path)
            head = _run_git(ws_path, "rev-parse", "HEAD", check=True).stdout.strip()
        except (WorkspaceError, OSError, subprocess.CalledProcessError) as exc:
            return verdict(False, f"Git inspection error: {exc}")
        changed = list(status_info.get("uncommitted_files") or [])
        counts = {"added_count": 0, "modified_count": len(changed), "deleted_count": 0,
                  "commits_ahead": int(status_info.get("commits_ahead") or 0)}
        if not ws["base_commit"]:
            return verdict(False, "Missing base commit; cannot prove the clone is unchanged", **counts)
        if actual_branch != ws["branch_name"]:
            return verdict(False, f"Workspace is on {actual_branch!r}, expected {ws['branch_name']!r}", **counts)
        if head != ws["base_commit"] or counts["commits_ahead"]:
            return verdict(
                False,
                f"HEAD {head} has commits beyond base {ws['base_commit']}; never discard unmerged work",
                **counts,
            )
        if changed or status_info.get("dirty"):
            return verdict(
                False,
                f"Working tree has {len(changed)} uncommitted change(s); never discard unmerged work",
                **counts,
            )
        try:
            self._require_preserved_clone_refs(ws)
        except (WorkspaceError, OSError) as exc:
            return verdict(False, f"Git inspection error: {exc}", **counts)
        return verdict(True, "Git checkout is at its base commit with a clean tree", **counts)

    def workspace_discard(self, workspace_id: str, reason: str) -> dict[str, Any]:
        """Remove a clean, never-merged workspace of a finished run and mark it ``cleaned``."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("workspace_discard requires a nonblank reason")
        ws = self._require_workspace(workspace_id)
        with self._workspace_mutation_lock(ws, self.workspace_source_root(ws)):
            with self._lock:
                check = self.workspace_discard_check(workspace_id)
                if check.get("already_cleaned"):
                    return {**check, "discarded": True, "already_cleaned": True}
                if not check["discardable"]:
                    raise WorkspaceCleanupGuardError(
                        f"Refusing discard for workspace {workspace_id}: {check['reason']}"
                    )
                ws = self._require_workspace(workspace_id)
                ws_path = Path(ws["path"])
                self.remove_workspace_checkout(ws)
                parent = ws_path.parent
                if parent.name == WORKSPACES_DIRNAME and parent.exists():
                    try:
                        parent.rmdir()
                    except OSError:
                        pass
                try:
                    discard_archive = _build_diff_archive(
                        source="discarded_clean",
                        mode=ws["mode"],
                        base_commit=ws.get("base_commit"),
                        merged_commit=None,
                        merged_target_commit=None,
                        commits_ahead=0,
                    )
                except Exception as exc:
                    logger.warning("Failed to build discard diff archive for %s: %s", workspace_id, exc)
                    discard_archive = _error_diff_archive(
                        source="discarded_clean",
                        mode=ws["mode"],
                        capture_error=f"{type(exc).__name__}: {exc}",
                        base_commit=ws.get("base_commit"),
                        merged_commit=None,
                        merged_target_commit=None,
                        commits_ahead=0,
                    )
                discard_manifest = self._merge_manifest_with_diff_archive(ws, discard_archive)
                self.db.update_workspace(workspace_id, status="cleaned", snapshot_manifest=discard_manifest)
                self.db.insert_board_message(
                    ws["run_id"],
                    sender="orchestrator",
                    channel="main",
                    msg_type="info",
                    summary=f"workspace_discard {workspace_id}",
                    body_md=(
                        f"Discarded clean, never-merged workspace `{workspace_id}` "
                        f"(@{ws['worker_name']}, {ws['mode']}).\n\n"
                        f"- Basis: {check['reason']}\n- Reason: {reason.strip()}\n- Path: `{ws['path']}`"
                    ),
                )
                return {**check, "discarded": True, "already_cleaned": False, "status": "cleaned",
                        "discard_reason": reason.strip()}

    # ------------------------------------------------------------------
    # Phase 1 (2.4): Best-of-2 Bake-off runner-up diff archival & cleanup
    # ------------------------------------------------------------------

    def _resolve_bakeoff_peer_workspace_ids(
        self,
        run: dict[str, Any],
        *,
        winning_workspace_id: str,
        explicit_peer_ids: Iterable[str] | None = None,
    ) -> list[str]:
        if explicit_peer_ids is not None:
            return [
                wid.strip()
                for wid in dict.fromkeys(explicit_peer_ids)
                if isinstance(wid, str) and wid.strip() and wid.strip() != winning_workspace_id
            ]
        meta = run.get("metadata")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = None
        bakeoff = meta.get("boost_bakeoff") if isinstance(meta, dict) else None
        peer_ids: list[str] = []
        if isinstance(bakeoff, dict):
            raw_ws_ids = bakeoff.get("workspace_ids")
            if isinstance(raw_ws_ids, list):
                for wid in raw_ws_ids:
                    if isinstance(wid, str) and wid.strip() and wid.strip() != winning_workspace_id:
                        peer_ids.append(wid.strip())
            raw_variants = bakeoff.get("variants") or bakeoff.get("steps")
            if isinstance(raw_variants, list):
                for item in raw_variants:
                    if isinstance(item, dict):
                        wid = item.get("workspace_id")
                        if isinstance(wid, str) and wid.strip() and wid.strip() != winning_workspace_id:
                            peer_ids.append(wid.strip())
            raw_step_keys = bakeoff.get("step_keys") or bakeoff.get("step_ids")
            if not peer_ids and isinstance(raw_step_keys, list):
                keys_set = {str(k) for k in raw_step_keys if isinstance(k, str)}
                with self.db.read_connection() as conn:
                    rows = conn.execute(
                        "SELECT id, step_key, workspace_id FROM workflow_steps WHERE run_id = ? AND workspace_id IS NOT NULL;",
                        (run["id"],),
                    ).fetchall()
                for row in rows:
                    if (row["id"] in keys_set or row["step_key"] in keys_set) and row["workspace_id"] != winning_workspace_id:
                        peer_ids.append(str(row["workspace_id"]))
        return list(dict.fromkeys(peer_ids))

    def _capture_bakeoff_runner_up_diff_archive(self, ws: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """Fail-open full diff archive (source='bakeoff_runner_up') + detected git HEAD commit."""
        mode = ws["mode"]
        ws_path = Path(ws["path"])
        base_commit = ws.get("base_commit")
        head_commit: str | None = None
        try:
            if mode == "git_clone":
                if ws_path.is_dir() and (ws_path / ".git").exists():
                    head_proc = _run_git(ws_path, "rev-parse", "HEAD")
                    if head_proc.returncode == 0 and head_proc.stdout.strip():
                        head_commit = head_proc.stdout.strip()
                    base_ref = base_commit or head_commit or "HEAD"
                    commits_ahead = 0
                    if base_commit and head_commit:
                        cnt_proc = _run_git(ws_path, "rev-list", "--count", f"{base_commit}..{head_commit}")
                        if cnt_proc.returncode == 0 and cnt_proc.stdout.strip().isdigit():
                            commits_ahead = int(cnt_proc.stdout.strip())
                    diff_proc = _run_git(
                        ws_path, "-c", "core.quotepath=false", "diff", "--no-color", base_ref, check=True
                    )
                    ns_proc = _run_git(
                        ws_path, "-c", "core.quotepath=false", "diff", "--name-status", base_ref, check=True
                    )
                    untracked_proc = _run_git(
                        ws_path,
                        "-c",
                        "core.quotepath=false",
                        "ls-files",
                        "--others",
                        "--exclude-standard",
                        check=True,
                    )
                    file_statuses: list[dict[str, str]] = []
                    seen_files: set[str] = set()
                    for line in ns_proc.stdout.splitlines():
                        if not line.strip():
                            continue
                        parts = line.split("\t")
                        code = parts[0].strip()
                        fpath = parts[-1].strip()
                        if fpath:
                            seen_files.add(fpath)
                            file_statuses.append({"path": fpath, "status": code})
                    chunks = [diff_proc.stdout] if diff_proc.stdout else []
                    for rel_path in untracked_proc.stdout.splitlines():
                        if not rel_path:
                            continue
                        full_file = ws_path / rel_path
                        if full_file.is_file():
                            if rel_path not in seen_files:
                                seen_files.add(rel_path)
                                file_statuses.append({"path": rel_path, "status": "A"})
                            lines, is_bin = _read_text_lines_or_binary(full_file)
                            chunk = _synthesize_unified_diff(rel_path, None, lines, is_binary=is_bin)
                            if chunk:
                                chunks.append(chunk)
                    return (
                        _build_diff_archive(
                            source="bakeoff_runner_up",
                            mode="git_clone",
                            file_statuses=file_statuses,
                            diff="".join(chunks),
                            base_commit=base_commit,
                            merged_commit=head_commit,
                            merged_target_commit=None,
                            commits_ahead=commits_ahead,
                        ),
                        head_commit,
                    )
                if self._uses_git_worktree(ws) and ws.get("branch_name"):
                    repo_root = self.workspace_source_root(ws)
                    tip_proc = _run_git(
                        repo_root, "branch", "--format=%(objectname)", "--list", ws["branch_name"]
                    )
                    if tip_proc.returncode == 0 and tip_proc.stdout.strip():
                        head_commit = tip_proc.stdout.strip()
                    if base_commit and head_commit:
                        return (
                            self._capture_git_diff_archive(
                                repo_root,
                                source="bakeoff_runner_up",
                                base_commit=base_commit,
                                merged_commit=head_commit,
                                merged_target_commit=None,
                                diff_from=base_commit,
                                diff_to=head_commit,
                            ),
                            head_commit,
                        )
                return (
                    _build_diff_archive(
                        source="bakeoff_runner_up",
                        mode="git_clone",
                        base_commit=base_commit,
                        merged_commit=head_commit,
                        merged_target_commit=None,
                    ),
                    head_commit,
                )

            if not ws_path.is_dir():
                return (
                    _build_diff_archive(
                        source="bakeoff_runner_up",
                        mode="snapshot",
                    ),
                    None,
                )
            snapshot = self._compare_snapshot(ws)
            changes = sorted(
                p
                for p in set(snapshot.baseline) | set(snapshot.files)
                if snapshot.baseline.get(p) != snapshot.files.get(p)
            )
            before = snapshot.root_files if changes else {}
            return (
                self._capture_snapshot_diff_archive(
                    ws["id"],
                    changes=changes,
                    baseline=snapshot.baseline,
                    approved=snapshot.files,
                    before=before,
                    source_dir=ws_path,
                    before_dir=snapshot.root,
                    source="bakeoff_runner_up",
                ),
                None,
            )
        except Exception as exc:
            logger.warning("Bake-off runner-up diff archive capture failed for %s: %s", ws.get("id"), exc)
            return (
                _error_diff_archive(
                    source="bakeoff_runner_up",
                    mode=mode,
                    capture_error=f"{type(exc).__name__}: {exc}",
                    base_commit=base_commit,
                    merged_commit=head_commit,
                    merged_target_commit=None,
                ),
                head_commit,
            )

    def archive_bakeoff_runner_up(
        self,
        workspace_id: str,
        *,
        winning_workspace_id: str | None = None,
        reason: str = "Superseded bake-off runner-up",
    ) -> dict[str, Any]:
        """Archive a bake-off runner-up workspace's diff (source='bakeoff_runner_up') and safely remove its checkout."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("archive_bakeoff_runner_up requires a nonblank reason")
        ws = self._require_workspace(workspace_id)
        root = self.workspace_source_root(ws)
        with self._workspace_mutation_lock(ws, root):
            with self._lock:
                ws = self._require_workspace(workspace_id)
                ws_path = Path(ws["path"])
                is_reparse = _is_reparse_or_symlink(ws_path)
                exists = ws_path.exists() or is_reparse

                if ws["status"] == "cleaned" and not exists:
                    manifest = ws.get("snapshot_manifest")
                    existing_archive = (
                        manifest.get("diff_archive") if isinstance(manifest, dict) else None
                    )
                    return {
                        "workspace_id": workspace_id,
                        "run_id": ws["run_id"],
                        "worker_name": ws["worker_name"],
                        "mode": ws["mode"],
                        "cleaned": True,
                        "already_cleaned": True,
                        "status": "cleaned",
                        "archive_source": (
                            existing_archive.get("source")
                            if isinstance(existing_archive, dict)
                            else "bakeoff_runner_up"
                        ),
                        "winning_workspace_id": winning_workspace_id,
                    }

                if ws["status"] == "merged":
                    raise WorkspaceCleanupGuardError(
                        f"Refusing runner-up discard for workspace {workspace_id}: workspace is already 'merged'"
                    )
                if is_reparse:
                    raise WorkspaceCleanupGuardError(
                        f"Refusing runner-up cleanup for workspace {workspace_id}: path is a symlink or junction"
                    )
                unresolved = self._unresolved_actions_for(ws)
                if unresolved:
                    raise WorkspaceCleanupGuardError(
                        f"Refusing runner-up cleanup for workspace {workspace_id}: "
                        f"{len(unresolved)} native action(s) are unresolved"
                    )
                if working := self._working_workspace_guard(ws):
                    raise WorkspaceCleanupGuardError(
                        f"Refusing runner-up cleanup for workspace {workspace_id}: {working}"
                    )

                runner_up_archive, head_commit = self._capture_bakeoff_runner_up_diff_archive(ws)
                if winning_workspace_id:
                    runner_up_archive["winning_workspace_id"] = winning_workspace_id

                if self._uses_git_worktree(ws):
                    expected_tip = head_commit
                    if not expected_tip and ws.get("branch_name"):
                        tip_proc = _run_git(
                            root, "branch", "--format=%(objectname)", "--list", ws["branch_name"]
                        )
                        if tip_proc.returncode == 0 and tip_proc.stdout.strip():
                            expected_tip = tip_proc.stdout.strip()
                    self._detach_git_worktree_safe(
                        root,
                        ws_path,
                        ws["branch_name"],
                        expected_tip or ws["base_commit"] or "",
                    )
                else:
                    _rmtree_safe(ws_path)

                parent = ws_path.parent
                if parent.name == WORKSPACES_DIRNAME and parent.exists():
                    try:
                        parent.rmdir()
                    except OSError:
                        pass

                archived_manifest = self._merge_manifest_with_diff_archive(ws, runner_up_archive)
                self.db.update_workspace(
                    workspace_id,
                    status="cleaned",
                    snapshot_manifest=archived_manifest,
                )
                return {
                    "workspace_id": workspace_id,
                    "run_id": ws["run_id"],
                    "worker_name": ws["worker_name"],
                    "mode": ws["mode"],
                    "cleaned": True,
                    "already_cleaned": False,
                    "status": "cleaned",
                    "archive_source": "bakeoff_runner_up",
                    "winning_workspace_id": winning_workspace_id,
                    "discard_reason": reason.strip(),
                    "diff_archive_summary": {
                        "source": "bakeoff_runner_up",
                        "total_files": runner_up_archive["total_files"],
                        "added_lines": runner_up_archive["added_lines"],
                        "deleted_lines": runner_up_archive["deleted_lines"],
                        "commits_ahead": runner_up_archive["commits_ahead"],
                    },
                }

    discard_bakeoff_runner_up = archive_bakeoff_runner_up
