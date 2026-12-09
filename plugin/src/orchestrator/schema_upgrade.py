"""Daemon-start schema upgrade (10 -> 11), manifest compaction scheduling and the VACUUM policy.

Order on daemon start (lifespan, before any request is served):

1. ``require_runtime_schema(auto_upgrade_from={10})`` says whether an automatic upgrade is due;
2. free-disk check, ``upgrade-progress.json`` (the shim waits up to 120 s while its pid lives);
3. SQLite backup-API copy to ``<data>/backups/schema10-to-11-<UTC>/state.db`` + ``backup.json``,
   verified with ``quick_check`` and its schema version;
4. ``Database(...)`` runs phase A (new tables, cursors, schema_migrations 11) in one transaction;
5. ``compact_manifests`` for a bounded budget; the rest continues in a background thread in
   ~100 ms batches;
6. when compaction is done and the freelist is large, VACUUM once (never while serving);
7. the progress file is removed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from orchestrator import __version__
from orchestrator.db import SCHEMA_VERSION, Database, SchemaUpgradeRequired, runtime_schema_version

logger = logging.getLogger(__name__)

AUTO_UPGRADE_FROM = frozenset({10})
PROGRESS_FILENAME = "upgrade-progress.json"
BACKUPS_DIRNAME = "backups"
BACKUP_MARKER = "backup.json"
MIB = 1 << 20
VACUUM_MIN_FREE_BYTES = 16 * MIB
VACUUM_MIN_FREE_RATIO = 0.25
UPGRADE_WAIT_SEC = 120.0


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def startup_compact_budget_sec() -> float:
    return max(0.0, _env_float("TRI_ORCH_STARTUP_COMPACT_SEC", 4.0))


def backup_retention_days() -> float:
    return max(0.0, _env_float("TRI_ORCH_UPGRADE_BACKUP_RETENTION_DAYS", 14.0))


# ----------------------------------------------------------------------
# Progress marker (read by the MCP shim while it waits for the daemon)
# ----------------------------------------------------------------------

def progress_path(data_dir: Path) -> Path:
    return Path(data_dir) / PROGRESS_FILENAME


def write_progress(data_dir: Path, phase: str, *, started_at: float | None = None) -> None:
    path = progress_path(data_dir)
    previous = read_progress(data_dir)
    started = started_at if started_at is not None else (
        float(previous["started_at"]) if previous and previous.get("pid") == os.getpid() else time.time()
    )
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps({"pid": os.getpid(), "phase": phase, "started_at": started}), encoding="utf-8")
    os.replace(temp, path)


def read_progress(data_dir: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(progress_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def clear_progress(data_dir: Path) -> None:
    try:
        progress = read_progress(data_dir)
        if progress is None or progress.get("pid") == os.getpid():
            progress_path(data_dir).unlink(missing_ok=True)
    except OSError:
        logger.warning("Unable to remove %s", progress_path(data_dir))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def upgrade_in_progress(data_dir: Path) -> dict[str, Any] | None:
    """The progress record when a live process is upgrading this data dir, else None."""
    progress = read_progress(data_dir)
    if not progress:
        return None
    try:
        pid = int(progress.get("pid", -1))
    except (TypeError, ValueError):
        return None
    return progress if _pid_alive(pid) else None


# ----------------------------------------------------------------------
# Backup
# ----------------------------------------------------------------------

def _db_files_bytes(db_path: Path) -> int:
    total = 0
    for candidate in (db_path, Path(f"{db_path}-wal")):
        try:
            total += candidate.stat().st_size
        except OSError:
            pass
    return total


def _free_bytes(path: Path) -> int:
    return int(shutil.disk_usage(path).free)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_database(db_path: Path, data_dir: Path, *, from_version: int, to_version: int,
                    label: str | None = None) -> Path:
    """Online SQLite backup of ``db_path`` into ``<data>/backups/<label>-<UTC>/state.db`` (verified)."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    root = Path(data_dir) / BACKUPS_DIRNAME
    root.mkdir(parents=True, exist_ok=True)
    name = f"{label or f'schema{from_version}-to-{to_version}'}-{stamp}"
    target_dir = root / name
    suffix = 1
    while target_dir.exists():
        suffix += 1
        target_dir = root / f"{name}-{suffix}"
    target_dir.mkdir()
    try:
        _write_verified_backup(db_path, target_dir, from_version=from_version, to_version=to_version)
    except BaseException:
        # Never leave a partial or unverified copy behind (it would also cost a full DB of disk per retry).
        discard_backup(target_dir, data_dir)
        raise
    return target_dir


def _write_verified_backup(db_path: Path, target_dir: Path, *, from_version: int, to_version: int) -> None:
    target = target_dir / "state.db"
    with closing(sqlite3.connect(str(db_path), timeout=30.0)) as src, closing(sqlite3.connect(str(target))) as dst:
        src.backup(dst)
        # The copy inherits WAL mode; switch it to a rollback journal so the read-only check below
        # does not leave empty -wal/-shm files next to the backup.
        dst.execute("PRAGMA journal_mode=DELETE")
    with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as check:
        result = check.execute("PRAGMA quick_check").fetchone()[0]
        version = check.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()[0]
    if result != "ok":
        raise SchemaUpgradeRequired(f"Pre-upgrade backup failed quick_check ({result}): {target}")
    if int(version) != int(from_version):
        raise SchemaUpgradeRequired(f"Pre-upgrade backup has schema {version}, expected {from_version}: {target}")
    marker = {
        "from_schema": int(from_version),
        "to_schema": int(to_version),
        "software_version": __version__,
        "source": str(db_path),
        "created_at": time.time(),
        "size": target.stat().st_size,
        "sha256": _sha256_file(target),
        "restore": "Stop the daemon, copy this state.db over the data dir's state.db and delete its -wal/-shm "
                   "(writes made after the upgrade are lost), then install the matching older release.",
    }
    (target_dir / BACKUP_MARKER).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")


def discard_backup(backup_dir: Path | str, data_dir: Path) -> bool:
    """Remove one backup directory written by this module (only directly under ``<data>/backups``)."""
    target = Path(backup_dir)
    root = Path(data_dir) / BACKUPS_DIRNAME
    try:
        if target.resolve().parent != root.resolve() or not target.is_dir():
            return False
        shutil.rmtree(target)
        return True
    except OSError as exc:
        logger.warning("Unable to remove the unused upgrade backup %s: %s", target, exc)
        return False


def abandon_auto_upgrade(db_path: Path, data_dir: Path, upgrade_info: dict[str, Any] | None) -> None:
    """Phase A failed: clear the marker and, while the DB is still at the old schema, drop the fresh backup.

    The database file is unchanged (phase A is one transaction), so that backup is redundant; keeping it
    would write another full copy on every retried start (e.g. while another process holds the write lock).
    """
    clear_progress(data_dir)
    if not upgrade_info or not upgrade_info.get("backup_dir"):
        return
    try:
        version = runtime_schema_version(db_path)
    except Exception:  # unreadable: keep the backup, it may be the only good copy
        return
    if version is not None and version == upgrade_info.get("from_schema") and version < SCHEMA_VERSION:
        if discard_backup(upgrade_info["backup_dir"], data_dir):
            logger.info("Schema upgrade did not start; removed its unused backup %s", upgrade_info["backup_dir"])


# scripts/upgrade.py keeps the full pre-upgrade copy and a full candidate copy, then compacts and VACUUMs it.
OFFLINE_UPGRADE_FACTOR = 2.5


def _mib(value: int | float) -> str:
    return f"{value / MIB:.0f} MiB"


def low_disk_message(version: int, data_dir: Path, *, db_bytes: int, free: int, needed: int) -> str:
    offline = int(OFFLINE_UPGRADE_FACTOR * db_bytes) + 64 * MIB
    return (
        f"Not enough free disk space for the automatic schema {version} -> {SCHEMA_VERSION} upgrade of "
        f"{Path(data_dir)}: {_mib(free)} free, {_mib(needed)} needed (a verified backup copy of the "
        f"{_mib(db_bytes)} database plus migration headroom). Free at least {_mib(needed - free)} on this "
        f"volume and start again. The offline scripts/upgrade.py path needs more, not less: about "
        f"{_mib(offline)} free on the volume holding its --backup-dir (a --backup-dir on another drive "
        f"leaves only the compacted result to write here)."
    )


def begin_auto_upgrade(db_path: Path, data_dir: Path) -> dict[str, Any]:
    """Steps 2-3: disk check, progress marker and verified backup (before phase A touches the file)."""
    version = runtime_schema_version(db_path)
    if version is None or version not in AUTO_UPGRADE_FROM:
        raise SchemaUpgradeRequired(f"Database schema {version} cannot be upgraded automatically")
    db_bytes = _db_files_bytes(db_path)
    needed = int(1.2 * db_bytes) + 64 * MIB
    free = _free_bytes(Path(data_dir))
    if free < needed:
        raise SchemaUpgradeRequired(low_disk_message(version, data_dir, db_bytes=db_bytes, free=free, needed=needed))
    started = time.time()
    write_progress(data_dir, "backup", started_at=started)
    try:
        backup_dir = backup_database(db_path, data_dir, from_version=version, to_version=SCHEMA_VERSION)
    except BaseException:
        clear_progress(data_dir)
        raise
    write_progress(data_dir, "migrate", started_at=started)
    logger.info("Schema %s backup written to %s; migrating to %s", version, backup_dir, SCHEMA_VERSION)
    return {"from_schema": version, "to_schema": SCHEMA_VERSION, "backup_dir": str(backup_dir), "started_at": started}


# ----------------------------------------------------------------------
# VACUUM policy
# ----------------------------------------------------------------------

def vacuum_if_worthwhile(db_path: Path, *, force: bool = False) -> dict[str, Any]:
    """VACUUM outside any transaction when the freelist is large; BUSY/other errors are logged and skipped."""
    try:
        with closing(sqlite3.connect(str(db_path), timeout=1.0, isolation_level=None)) as conn:
            page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
            page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
            freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            free_bytes = freelist * page_size
            effective = (page_count - freelist) * page_size
            info: dict[str, Any] = {
                "vacuumed": False, "freelist_bytes": free_bytes, "size_before": page_count * page_size,
            }
            if not force and (free_bytes < VACUUM_MIN_FREE_BYTES or freelist < VACUUM_MIN_FREE_RATIO * page_count):
                info["reason"] = "freelist below threshold"
                return info
            if _free_bytes(Path(db_path).parent) < 2 * effective + 64 * MIB:
                info["reason"] = "not enough free disk space"
                return info
            started = time.monotonic()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            info.update(
                vacuumed=True,
                size_after=int(conn.execute("PRAGMA page_count").fetchone()[0]) * page_size,
                elapsed_sec=round(time.monotonic() - started, 3),
            )
            return info
    except sqlite3.Error as exc:
        logger.warning("VACUUM skipped (%s); it will be retried on the next daemon start", exc)
        return {"vacuumed": False, "reason": f"{type(exc).__name__}: {exc}"}


# ----------------------------------------------------------------------
# Startup compaction + background continuation
# ----------------------------------------------------------------------

class BackgroundCompactor:
    """Finishes compact_manifests() after start-up in ~100 ms batches, pausing between batches."""

    def __init__(self, db: Database, *, batch_ms: float = 100.0, pause_sec: float = 0.05):
        self.db = db
        self.batch_ms = float(batch_ms)
        self.pause_sec = float(pause_sec)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.result: dict[str, Any] | None = None
        self.error: str | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="tri-manifest-compact", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self.result = self.db.compact_manifests(budget_sec=0.0, batch_ms=self.batch_ms)
                if self.result["done"]:
                    logger.info("Manifest compaction finished in the background")
                    return
                self._stop.wait(self.pause_sec)
        except Exception as exc:  # keep serving; the next start resumes from the cursor
            self.error = f"{type(exc).__name__}: {exc}"
            logger.warning("Background manifest compaction stopped: %s", self.error)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


def startup_maintenance(db: Database, data_dir: Path, *, budget_sec: float | None = None) -> dict[str, Any]:
    """Step 5-7: bounded compaction before serving, VACUUM when done and worthwhile, clear the marker."""
    try:
        budget = startup_compact_budget_sec() if budget_sec is None else budget_sec
        status = db.manifest_compaction_status()
        report: dict[str, Any] = {"compaction": status}
        if not status["done"]:
            if read_progress(data_dir):
                write_progress(data_dir, "compact")
            report["compaction"] = db.compact_manifests(budget_sec=budget)
        if report["compaction"]["done"] and not db._is_memory:
            report["vacuum"] = vacuum_if_worthwhile(db.db_path)
        return report
    finally:
        clear_progress(data_dir)
