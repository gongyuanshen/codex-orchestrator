"""Schema 11 content-addressed manifest store: encoding, expansion, strictness and failure modes."""

from __future__ import annotations

import importlib.util
import json
import random
import sqlite3
import string
from pathlib import Path

import pytest

from orchestrator import manifest_store as ms
from orchestrator.artifacts import digest
from orchestrator.board import _strip_artifact_manifests, _strip_step_manifests
from orchestrator.config import Settings
from orchestrator.db import Database

REPO = Path(__file__).resolve().parents[1]


def _upgrade_module():
    spec = importlib.util.spec_from_file_location("manifest_store_upgrade", REPO / "scripts" / "upgrade.py")
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def db(tmp_path):
    with Database(settings=Settings(data_dir=tmp_path / "data")) as database:
        yield database


def _manifest(rng: random.Random, files: int, *, unicode: bool = False, none_values: bool = False) -> dict:
    out = {}
    for index in range(files):
        stem = "".join(rng.choice(string.ascii_lowercase) for _ in range(8))
        name = f"src/{'模块' if unicode and index % 3 == 0 else 'pkg'}/{stem}_{index}.py"
        out[name] = None if none_values and index % 5 == 0 else "%064x" % rng.getrandbits(256)
    return out


def _random_checkpoint(rng: random.Random) -> dict:
    big, small = _manifest(rng, 40, unicode=True), _manifest(rng, 2)
    other = _manifest(rng, 30, none_values=True)
    proof = {"merge_id": "m1", "mode": "snapshot", "source_manifest": big, "target_manifest": other}
    return {
        "execution_kind": "native",
        "state_entered_at": 1.5,
        "findings": [{"id": "f", "status": "open"}],
        "admission": {"base_manifest": big, "dependencies": {}, "allowed_scopes": ["src"]},
        "merge": {"merge_id": "m1", "before_manifest": small, "desired_manifest": other,
                  "observed_before_manifest": {}, "source_manifest": big, "proof": proof},
        "merge_history": [
            {"merge_id": "m0", "before_manifest": other, "after_manifest": big, "proof": dict(proof)},
            {"merge_id": "m1", "before_manifest": big, "after_manifest": small, "proof": None},
        ],
        "descriptor": {"manifest": other, "root": "C:/x"},
        "integrated_generation": 2,
        "not_whitelisted_manifest": big,
    }


def test_random_round_trips_for_all_kinds(db):
    rng = random.Random(20261208)
    for _ in range(25):
        checkpoint = _random_checkpoint(rng)
        manifest = _manifest(rng, rng.randint(0, 60), unicode=True, none_values=True)
        descriptor = {"root": "/r", "mode": "snapshot", "paths": None, "manifest": manifest,
                      "verification_manifest": {"artifact": {"manifest": manifest, "root": "/r"},
                                                "commands": [{"id": "c"}]}}
        workspace = {"project_root": "/p", "files": _manifest(rng, rng.randint(0, 50)), "triignore": "x"}
        for kind, value in (("checkpoint", checkpoint), ("descriptor", descriptor), ("workspace", workspace)):
            with db.transaction() as conn:
                text = {"checkpoint": db.dump_checkpoint, "descriptor": db.dump_descriptor,
                        "workspace": db.dump_workspace_manifest}[kind](conn, value)
            stored = json.loads(text)
            for leaf in ms.iter_leaves(kind, stored):
                assert ms.is_ref(leaf) or not leaf or len(ms.canonical_text(leaf).encode()) < ms.INLINE_THRESHOLD_BYTES
            db.manifests.clear_cache()
            expanded = db.manifests.expand(kind, stored)
            assert expanded == value
            if kind != "workspace":
                assert ms.canonical_text(expanded) == ms.canonical_text(value)
    # Keys outside the whitelist always stay inline (and so do small manifests and the B-path keys).
    with db.transaction() as conn:
        stored = json.loads(db.dump_checkpoint(conn, _random_checkpoint(rng)))
    assert not ms.is_ref(stored["not_whitelisted_manifest"])
    if len(ms.canonical_text(checkpoint_small := {"a": "b"}).encode()) < ms.INLINE_THRESHOLD_BYTES:
        assert not ms.is_ref(stored["merge"]["before_manifest"])  # below the threshold
        with db.transaction() as conn:
            assert json.loads(db.dump_workspace_manifest(conn, {"files": checkpoint_small}))["files"] == checkpoint_small
    assert stored["merge"]["observed_before_manifest"] == {}
    assert stored["findings"] and stored["integrated_generation"] == 2 and stored["state_entered_at"] == 1.5


@pytest.mark.parametrize("value", [
    {"$manifest": "a" * 64},
    {"$manifest": "a" * 64, "n": 1, "x": 1},
    {"$manifest": "A" * 64, "n": 1},
    {"$manifest": "a" * 63, "n": 1},
    {"$manifest": "a" * 64, "n": True},
    {"$manifest": "a" * 64, "n": "1"},
    {"$manifest": "a" * 64, "n": 1.0},
    {"$manifest": 1, "n": 1},
    ["$manifest", "n"],
    "a" * 64,
])
def test_is_ref_is_strict(value):
    assert not ms.is_ref(value)


def test_is_ref_accepts_exact_shape():
    assert ms.is_ref({"$manifest": "0" * 64, "n": 0})
    assert ms.file_count({"$manifest": "0" * 64, "n": 7}) == 7
    assert ms.file_count({"a": "b"}) == 1 and ms.file_count("x") is None


def test_every_path_shares_one_blob_with_the_artifacts_digest(db):
    rng = random.Random(1)
    manifest = _manifest(rng, 50)
    checkpoint = {
        "admission": {"base_manifest": manifest},
        "merge": {**{k + "_manifest": manifest for k in ("before", "desired", "observed_before", "after", "source")},
                  "proof": {"source_manifest": manifest, "target_manifest": manifest}},
        "merge_history": [{"before_manifest": manifest, "after_manifest": manifest,
                           "proof": {"source_manifest": manifest, "target_manifest": manifest}}],
        "descriptor": {"manifest": manifest},
    }
    with db.transaction() as conn:
        stored = json.loads(db.dump_checkpoint(conn, checkpoint))
        stored_descriptor = json.loads(db.dump_descriptor(
            conn, {"manifest": manifest, "verification_manifest": {"artifact": {"manifest": manifest}}}))
    refs = ms.iter_leaves("checkpoint", stored) + ms.iter_leaves("descriptor", stored_descriptor)
    assert len(refs) == 15 and all(ms.is_ref(r) for r in refs)
    assert {r["$manifest"] for r in refs} == {digest(manifest)}
    with db.read_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM manifest_blobs").fetchone()[0] == 1
        row = conn.execute("SELECT digest, codec, file_count, raw_len FROM manifest_blobs").fetchone()
    assert tuple(row) == (digest(manifest), "zlib", 50, len(ms.canonical_text(manifest).encode()))
    assert ms.same_manifest(refs[0], manifest) and not ms.same_manifest(refs[0], {"x": "y"})
    assert ms.manifest_digest(manifest) == digest(manifest)


def _stored_ref(db, manifest):
    with db.transaction() as conn:
        return db.manifests.put(conn, manifest)


def test_tampered_blob_or_unknown_codec_fails_closed(db):
    manifest = _manifest(random.Random(2), 40)
    ref = _stored_ref(db, manifest)
    db.manifests.clear_cache()
    with db.transaction() as conn:
        conn.execute("UPDATE manifest_blobs SET body=? WHERE digest=?",
                     (__import__("zlib").compress(b'{"x":"y"}'), ref["$manifest"]))
    with pytest.raises(ms.ManifestBlobError, match="upgrade.py"):
        db.manifests.get(ref["$manifest"])
    with db.transaction() as conn:
        conn.execute("UPDATE manifest_blobs SET codec='lz4' WHERE digest=?", (ref["$manifest"],))
    with pytest.raises(ms.ManifestBlobError, match="Unknown codec"):
        db.manifests.expand("workspace", {"files": ref})
    with db.transaction() as conn:
        conn.execute("DELETE FROM manifest_blobs")
    with pytest.raises(ms.ManifestBlobError, match="Missing"):
        db.manifests.expand("descriptor", {"manifest": ref})
    assert isinstance(ms.ManifestBlobError("x"), ValueError)  # gates treat it as a conflict / stale


def test_lru_returns_copies_and_respects_its_budget(db):
    rng = random.Random(3)
    first, second = _manifest(rng, 30), _manifest(rng, 30)
    ref = _stored_ref(db, first)
    copy = db.manifests.get(ref["$manifest"])
    copy["evil"] = "x"
    copy.pop(next(iter(first)))
    assert db.manifests.get(ref["$manifest"]) == first
    db.manifests.max_entries = 40
    db.manifests.clear_cache()
    ref2 = _stored_ref(db, second)
    db.manifests.get(ref["$manifest"])
    assert db.manifests._cached_entries <= 40
    assert db.manifests.get(ref2["$manifest"]) == second


def test_put_requires_a_write_transaction(db):
    conn = db.connect()
    with pytest.raises(AssertionError, match="write transaction"):
        db.manifests.put(conn, _manifest(random.Random(4), 40))
    with pytest.raises(AssertionError):
        db.manifests.encode(conn, "workspace", {"files": _manifest(random.Random(4), 40)})


def test_strip_functions_count_references_like_inline(db):
    checkpoint = _random_checkpoint(random.Random(5))
    with db.transaction() as conn:
        stored = json.loads(db.dump_checkpoint(conn, checkpoint))
        descriptor = {"manifest": checkpoint["admission"]["base_manifest"], "root": "/r",
                      "verification_manifest": {"artifact": {"manifest": checkpoint["admission"]["base_manifest"]},
                                                "commands": []}}
        stored_descriptor = json.loads(db.dump_descriptor(conn, descriptor))
    assert ms.is_ref(stored["admission"]["base_manifest"])
    inline = _strip_step_manifests({"id": "s", "checkpoint": checkpoint})
    refs = _strip_step_manifests({"id": "s", "checkpoint": stored})
    assert json.dumps(inline, sort_keys=True) == json.dumps(refs, sort_keys=True)
    assert (json.dumps(_strip_artifact_manifests({"descriptor": descriptor}), sort_keys=True)
            == json.dumps(_strip_artifact_manifests({"descriptor": stored_descriptor}), sort_keys=True))


def test_upgrade_script_expander_agrees_with_the_package(db):
    upgrade = _upgrade_module()
    rng = random.Random(6)
    with db.transaction() as conn:
        values = {kind: json.loads(dump(conn, value)) for kind, dump, value in (
            ("checkpoint", db.dump_checkpoint, _random_checkpoint(rng)),
            ("descriptor", db.dump_descriptor, {"manifest": _manifest(rng, 40),
                                                "verification_manifest": {"artifact": {"manifest": _manifest(rng, 9)}}}),
            ("workspace", db.dump_workspace_manifest, {"files": _manifest(rng, 33), "triignore": ""}),
        )}
    assert {k for k, v in upgrade.MANIFEST_PATHS.items()} == set(ms.MANIFEST_PATHS)
    for kind in upgrade.MANIFEST_PATHS:
        assert sorted(upgrade.MANIFEST_PATHS[kind]) == sorted(ms.MANIFEST_PATHS[kind])
    with sqlite3.connect(db.db_path) as conn:
        reader = upgrade.BlobReader(conn)
        for kind, value in values.items():
            assert reader.expand(kind, value) == db.manifests.expand(kind, value)
        conn.execute("UPDATE manifest_blobs SET raw_len = raw_len + 1")
        with pytest.raises(upgrade.UpgradeError, match="digest mismatch"):
            upgrade.BlobReader(conn).expand("checkpoint", values["checkpoint"])
        conn.rollback()


def test_workspace_writers_parse_strings_and_keep_insertion_order(db):
    rng = random.Random(7)
    files = _manifest(rng, 40)
    run = db.create_run(mode="swarm", title="t", project_id=db.ensure_project(db.db_path.parent / "p")["id"])
    ws = db.create_workspace(run["id"], "w", path=db.db_path.parent / "ws", mode="snapshot",
                             snapshot_manifest=json.dumps({"project_root": "/p", "files": files}))
    stored = json.loads(ws["snapshot_manifest_json"])
    assert list(stored) == ["project_root", "files"] and ms.is_ref(stored["files"])
    assert ws["snapshot_manifest"] == {"project_root": "/p", "files": files}
    updated = db.update_workspace(ws["id"], status="merged")
    assert updated["snapshot_manifest_json"] == ws["snapshot_manifest_json"]
    light = db.list_workspaces(run_id=run["id"], include_files=False)[0]
    assert light["snapshot_manifest"] == {"project_root": "/p"}
    with pytest.raises(json.JSONDecodeError):
        db.update_workspace(ws["id"], snapshot_manifest="{not json")
