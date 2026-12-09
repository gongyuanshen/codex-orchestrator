"""Content-addressed whole-tree manifest storage (schema 11).

Large per-file hash maps (``{relative_path: sha256}``) used to be stored inline, often several times
per row and again in every merge-history entry.  Since schema 11 each such map that is a non-empty
dict whose canonical JSON text is at least ``INLINE_THRESHOLD_BYTES`` long is stored once in
``manifest_blobs`` and replaced, at a fixed whitelist of JSON paths only, by a reference::

    {"$manifest": "<64 lowercase hex = artifacts.digest(manifest)>", "n": <file count>}

Gate readers always get the expanded dict (equal key-by-key to the old inline value), so every
stored digest stays valid and no gate changes.  Rows still in the inline format are returned as is.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterable
from typing import Any

def _threshold_from_env() -> int:
    # Test-only override (e.g. 1 = externalize every non-empty manifest to exercise references everywhere).
    raw = os.environ.get("TRI_ORCH_MANIFEST_INLINE_THRESHOLD", "").strip()
    try:
        return max(1, int(raw)) if raw else 1024
    except ValueError:
        return 1024


INLINE_THRESHOLD_BYTES = _threshold_from_env()
REF_KEY = "$manifest"
CODEC_ZLIB = "zlib"
CODEC_RAW = "raw"
_HEX64 = re.compile(r"[0-9a-f]{64}")

# JSON paths (per column kind) whose values may be externalized.  '*' walks every list item.
MANIFEST_PATHS: dict[str, tuple[tuple[str, ...], ...]] = {
    "checkpoint": (
        ("admission", "base_manifest"),
        ("merge", "before_manifest"),
        ("merge", "desired_manifest"),
        ("merge", "observed_before_manifest"),
        ("merge", "after_manifest"),
        ("merge", "source_manifest"),
        ("merge", "proof", "source_manifest"),
        ("merge", "proof", "target_manifest"),
        ("merge_history", "*", "before_manifest"),
        ("merge_history", "*", "after_manifest"),
        ("merge_history", "*", "proof", "source_manifest"),
        ("merge_history", "*", "proof", "target_manifest"),
        ("descriptor", "manifest"),
    ),
    "descriptor": (
        ("manifest",),
        ("verification_manifest", "artifact", "manifest"),
    ),
    "workspace": (("files",),),
}

# (table, column, kind) in compaction order.
MANIFEST_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("workflow_artifacts", "descriptor_json", "descriptor"),
    ("workspaces", "snapshot_manifest_json", "workspace"),
    ("workflow_steps", "checkpoint_json", "checkpoint"),
)

BLOBS_SQL = """
CREATE TABLE IF NOT EXISTS manifest_blobs (
    digest TEXT PRIMARY KEY,
    codec TEXT NOT NULL,
    raw_len INTEGER NOT NULL,
    file_count INTEGER NOT NULL,
    base_digest TEXT,
    created_at REAL NOT NULL,
    body BLOB NOT NULL
)
"""
COMPACTION_SQL = """
CREATE TABLE IF NOT EXISTS manifest_compaction (
    table_name TEXT PRIMARY KEY,
    last_rowid INTEGER NOT NULL DEFAULT 0,
    rows_rewritten INTEGER NOT NULL DEFAULT 0,
    started_at REAL,
    completed_at REAL
)
"""


class ManifestBlobError(ValueError):
    """A manifest reference cannot be resolved (missing blob, digest mismatch or unknown codec)."""


def _recovery_hint(digest_hex: str) -> str:
    return (f"manifest blob {digest_hex}: run scripts/upgrade.py verify, or stop the daemon and run "
            "scripts/upgrade.py downgrade --to-schema 10 from a backup")


def canonical_text(manifest: Any) -> str:
    """Exactly the text artifacts.digest() hashes."""
    return json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def is_ref(value: Any) -> bool:
    return (
        type(value) is dict
        and len(value) == 2
        and REF_KEY in value
        and "n" in value
        and type(value[REF_KEY]) is str
        and _HEX64.fullmatch(value[REF_KEY]) is not None
        and type(value["n"]) is int
    )


def file_count(value: Any) -> int | None:
    if is_ref(value):
        return int(value["n"])
    if isinstance(value, dict):
        return len(value)
    return None


def manifest_digest(value: Any) -> str:
    if is_ref(value):
        return value[REF_KEY]
    return hashlib.sha256(canonical_text(value).encode("utf-8")).hexdigest()


def same_manifest(a: Any, b: Any) -> bool:
    """Dict equality of two manifests, either of which may be a reference (digest comparison)."""
    if not is_ref(a) and not is_ref(b):
        return a == b
    return manifest_digest(a) == manifest_digest(b)


def _walk(node: Any, paths: list[tuple[str, ...]], leaf_fn: Callable[[Any], Any]) -> Any:
    """Return ``node`` with ``leaf_fn`` applied at ``paths``; only containers on a changed path are copied."""
    if isinstance(node, dict):
        groups: dict[str, list[tuple[str, ...]]] = {}
        for path in paths:
            if path and path[0] != "*":
                groups.setdefault(path[0], []).append(path[1:])
        out: dict[str, Any] | None = None
        for key, rests in groups.items():
            if key not in node:
                continue
            child = node[key]
            new = child
            deeper = [rest for rest in rests if rest]
            if deeper:
                new = _walk(new, deeper, leaf_fn)
            if any(not rest for rest in rests):
                new = leaf_fn(new)
            if new is not child:
                if out is None:
                    out = dict(node)
                out[key] = new
        return node if out is None else out
    if isinstance(node, list):
        deeper = [path[1:] for path in paths if path and path[0] == "*"]
        if not deeper:
            return node
        new_list: list[Any] | None = None
        for index, item in enumerate(node):
            new = _walk(item, [rest for rest in deeper if rest], leaf_fn)
            if new is not item:
                if new_list is None:
                    new_list = list(node)
                new_list[index] = new
        return node if new_list is None else new_list
    return node


def iter_leaves(kind: str, value: Any) -> list[Any]:
    """Every value present at a whitelisted path of ``value`` (inline dicts and references)."""
    found: list[Any] = []

    def _collect(leaf: Any) -> Any:
        found.append(leaf)
        return leaf

    _walk(value, list(MANIFEST_PATHS[kind]), _collect)
    return found


def inline_leaves(kind: str, value: Any) -> list[dict]:
    """Inline manifests at whitelisted paths that the encoder would externalize."""
    return [leaf for leaf in iter_leaves(kind, value) if _externalizable(leaf) is not None]


def _externalizable(leaf: Any) -> str | None:
    if not isinstance(leaf, dict) or not leaf or is_ref(leaf):
        return None
    text = canonical_text(leaf)
    if len(text) < INLINE_THRESHOLD_BYTES and len(text.encode("utf-8")) < INLINE_THRESHOLD_BYTES:
        return None
    return text


def put_text(conn: Any, text: str, count: int) -> dict:
    """Store canonical ``text`` (INSERT OR IGNORE) inside the caller's write transaction; return its ref."""
    if not conn.in_transaction:
        raise AssertionError("ManifestStore.put requires the caller's write transaction")
    raw = text.encode("utf-8")
    digest_hex = hashlib.sha256(raw).hexdigest()
    if conn.execute("SELECT 1 FROM manifest_blobs WHERE digest=?", (digest_hex,)).fetchone() is None:
        conn.execute(
            "INSERT OR IGNORE INTO manifest_blobs (digest, codec, raw_len, file_count, base_digest, created_at, body) "
            "VALUES (?, ?, ?, ?, NULL, ?, ?)",
            (digest_hex, CODEC_ZLIB, len(raw), int(count), time.time(), zlib.compress(raw, 6)),
        )
    return {REF_KEY: digest_hex, "n": int(count)}


def encode_value(conn: Any, kind: str, value: Any, *, on_put: Callable[[str, dict], None] | None = None) -> Any:
    """Replace large inline manifests at whitelisted paths by references (blobs written via ``conn``)."""
    if isinstance(value, (str, bytes, bytearray)):
        value = json.loads(value)

    def _leaf(leaf: Any) -> Any:
        text = _externalizable(leaf)
        if text is None:
            return leaf
        ref = put_text(conn, text, len(leaf))
        if on_put is not None:
            on_put(ref[REF_KEY], leaf)
        return ref

    return _walk(value, list(MANIFEST_PATHS[kind]), _leaf)


def _dump_canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _dump_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def dump_checkpoint(conn: Any, checkpoint: Any) -> str:
    """Canonical (workflow ``_json``) text of an encoded checkpoint, for static writers holding ``conn``."""
    return _dump_canonical(encode_value(conn, "checkpoint", checkpoint))


def decode_blob(digest_hex: str, codec: str, raw_len: int, count: int, body: bytes) -> dict:
    if codec == CODEC_ZLIB:
        try:
            raw = zlib.decompress(body)
        except zlib.error as exc:
            raise ManifestBlobError(f"Corrupt {_recovery_hint(digest_hex)}") from exc
    elif codec == CODEC_RAW:
        raw = bytes(body)
    else:
        raise ManifestBlobError(f"Unknown codec {codec!r} for {_recovery_hint(digest_hex)}")
    if len(raw) != raw_len or hashlib.sha256(raw).hexdigest() != digest_hex:
        raise ManifestBlobError(f"Digest mismatch for {_recovery_hint(digest_hex)}")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ManifestBlobError(f"Undecodable {_recovery_hint(digest_hex)}") from exc
    if not isinstance(manifest, dict) or len(manifest) != count:
        raise ManifestBlobError(f"File count mismatch for {_recovery_hint(digest_hex)}")
    return manifest


class ManifestStore:
    """Per-Database blob reader/writer with a small LRU of decoded manifests (sized by total entries)."""

    def __init__(self, db: Any, *, max_entries: int = 250_000):
        self.db = db
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, dict] = OrderedDict()
        self._cached_entries = 0

    # -- cache -----------------------------------------------------------
    def _remember(self, digest_hex: str, manifest: dict) -> None:
        size = len(manifest)
        if size > self.max_entries:
            return
        with self._lock:
            if digest_hex in self._cache:
                self._cache.move_to_end(digest_hex)
                return
            self._cache[digest_hex] = manifest
            self._cached_entries += size
            while self._cached_entries > self.max_entries and self._cache:
                _, old = self._cache.popitem(last=False)
                self._cached_entries -= len(old)

    def _cached(self, digest_hex: str) -> dict | None:
        with self._lock:
            manifest = self._cache.get(digest_hex)
            if manifest is not None:
                self._cache.move_to_end(digest_hex)
            return manifest

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._cached_entries = 0

    # -- blobs -----------------------------------------------------------
    def put(self, conn: Any, manifest: dict) -> dict:
        """Store ``manifest`` (inside the caller's write transaction) and return its reference."""
        if not isinstance(manifest, dict):
            raise TypeError("Only dict manifests can be stored")
        text = canonical_text(manifest)
        ref = put_text(conn, text, len(manifest))
        self._remember(ref[REF_KEY], dict(manifest))
        return ref

    def get(self, digest_hex: str, *, expected_count: int | None = None, use_cache: bool = True) -> dict:
        """Decoded manifest (a fresh shallow copy); verifies sha256 and file count when first loaded."""
        manifest = self._cached(digest_hex) if use_cache else None
        if manifest is None:
            row = self.db.connect().execute(
                "SELECT codec, raw_len, file_count, body FROM manifest_blobs WHERE digest=?", (digest_hex,)
            ).fetchone()
            if row is None:
                raise ManifestBlobError(f"Missing {_recovery_hint(digest_hex)}")
            manifest = decode_blob(digest_hex, row[0], int(row[1]), int(row[2]), row[3])
            self._remember(digest_hex, manifest)
        if expected_count is not None and len(manifest) != expected_count:
            raise ManifestBlobError(f"Reference count mismatch for {_recovery_hint(digest_hex)}")
        return dict(manifest)

    # -- row values ------------------------------------------------------
    def encode(self, conn: Any, kind: str, value: Any) -> Any:
        return encode_value(conn, kind, value, on_put=lambda d, m: self._remember(d, dict(m)))

    def expand(self, kind: str, value: Any, *, use_cache: bool = True) -> Any:
        """References at whitelisted paths become dicts; inline values are returned unchanged."""

        def _leaf(leaf: Any) -> Any:
            if is_ref(leaf):
                return self.get(leaf[REF_KEY], expected_count=leaf["n"], use_cache=use_cache)
            return leaf

        return _walk(value, list(MANIFEST_PATHS[kind]), _leaf)

    def referenced_digests(self, kind: str, value: Any) -> set[str]:
        return {leaf[REF_KEY] for leaf in iter_leaves(kind, value) if is_ref(leaf)}


def iter_refs_in_text(texts: Iterable[str | None]) -> set[str]:
    """Digests mentioned anywhere in raw column text (GC: over-matching only keeps extra blobs)."""
    found: set[str] = set()
    for text in texts:
        if text and REF_KEY in text:
            found.update(_REF_TEXT_RE.findall(text))
    return found


_REF_TEXT_RE = re.compile(r'"\$manifest":"([0-9a-f]{64})"')
