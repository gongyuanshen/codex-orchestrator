"""High-intensity unit tests for Batch 0 (P1-1/P1-2), Red-to-Green verification,
challenge_runner slice preparation & report anti-forgery, and admission contracts.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap
from typing import Any

import pytest

from orchestrator.admission import (
    FROZEN_PACKET_PRODUCER,
    detect_readonly_ownership_conflicts,
    find_readonly_path_violations,
    find_readonly_violations,
    readonly_ownership_overlap,
    readonly_scopes,
    validate_interface_contract_dependencies,
)
from orchestrator.artifacts import (
    INVALIDATION_CONTENT_CHANGED,
    INVALIDATION_DEPENDENCY_CHANGED,
    INVALIDATION_RECEIPT_MISSING,
    capture_content,
    capture_evidence,
    diagnose_content_drift,
    diagnose_dependency_drift,
    diagnose_evidence_manifest,
    diagnose_verification_invalidation,
    digest,
    evidence_current,
)
from orchestrator.challenge_runner import (
    BUILTIN_CHALLENGE_SCHEMA,
    EVIDENCE_LEVEL,
    ChallengeValidationError,
    prepare_challenge_turn,
    run_challenge,
    should_prepare_challenge,
    validate_challenge_report_file,
)
from orchestrator.config import Settings
from orchestrator.db import Database
from orchestrator.verify_runner import (
    collect,
    extract_repro_baseline,
    has_fail_before_fix_commands,
    validate_manifest,
    validate_receipt,
)
from orchestrator.workspace_mgr import WorkspaceConflictError, WorkspaceManager


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_verify_manifest(
    tmp_path: Path,
    *,
    code: str = "print('ok')",
    cwd: str | None = None,
    expectation: str | None = None,
    extra_commands: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    source_dir = tmp_path / "source_tree"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")

    cmd: dict[str, Any] = {
        "id": "cmd_primary",
        "argv": [sys.executable, "-c", code],
        "cwd": str(source_dir) if cwd is None else cwd,
        "timeout_sec": 10,
        "env_keys": [],
        "criteria": ["criterion_add"],
    }
    if expectation is not None:
        cmd["expectation"] = expectation

    commands = [cmd]
    if extra_commands:
        commands.extend(extra_commands)

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "evidence_level": "local_collector_v1",
        "run_id": "run_unit_01",
        "step_id": "step_unit_01",
        "artifact_id": "art_unit_01",
        "scope": "candidate",
        "packet_version": 1,
        "attempt": 1,
        "contract_revision": 1,
        "verifier": "verifier-main",
        "verifier_agent_id": "agent_verifier_01",
        "artifact": capture_content(source_dir),
        "commands": commands,
    }
    manifest_path = tmp_path / "verify_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest, manifest_path, source_dir


def _make_fake_codex_for_challenge(bin_dir: Path) -> Path:
    """Create a cross-platform fake codex CLI emitting deterministic findings across slices."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    impl_py = bin_dir / "_fake_codex_challenge.py"
    impl_py.write_text(
        textwrap.dedent(
            """
            import json
            import sys

            prompt = sys.stdin.read()
            if "Slice ID: spec_and_edge_cases" in prompt:
                payload = {
                    "findings": [
                        {
                            "severity": "critical",
                            "category": "boundary_crash",
                            "file": "src/calc.py",
                            "line": 2,
                            "criterion_id": "Handles empty and negative inputs safely",
                            "title": "Empty payload causes unhandled crash",
                            "evidence": "calc(None) raises TypeError without guard",
                            "counterexample": "calc(None)",
                        },
                        {
                            "severity": "medium",
                            "category": "precision_note",
                            "file": "src/calc.py",
                            "line": 3,
                            "criterion_id": "Handles empty and negative inputs safely",
                            "title": "Large integer latency note",
                            "evidence": "10**6 digits takes >5ms",
                            "counterexample": "10**1000000",
                        },
                        {
                            "severity": "info",
                            "category": "style_observation",
                            "file": "src/calc.py",
                            "line": null_line if False else None,
                            "criterion_id": "Preserves deterministic output",
                            "title": "Docstring omits return unit",
                            "evidence": "Function docstring has no unit note",
                            "counterexample": None,
                        },
                    ],
                    "summary": "Spec slice found 1 critical, 1 medium, 1 info issue.",
                    "verdict": "FAIL",
                }
            else:
                payload = {
                    "findings": [
                        {
                            "severity": "high",
                            "category": "concurrency_hazard",
                            "file": "src/calc.py",
                            "line": 5,
                            "criterion_id": "Preserves deterministic output",
                            "title": "Shared mutable accumulator across concurrent calls",
                            "evidence": "Global list mutated without lock",
                            "counterexample": "parallel map over 4 threads",
                        },
                        {
                            "severity": "low",
                            "category": "cleanup_hint",
                            "file": "src/calc.py",
                            "line": 1,
                            "criterion_id": "Preserves deterministic output",
                            "title": "Unused temporary buffer allocation",
                            "evidence": "Allocated list is immediately copied",
                            "counterexample": None,
                        },
                    ],
                    "summary": "Regression slice found 1 high and 1 low issue.",
                    "verdict": "FAIL",
                }
            sys.stdout.write(json.dumps(payload, ensure_ascii=False))
            """
        ).lstrip(),
        encoding="utf-8",
    )

    if os.name == "nt":
        wrapper = bin_dir / "codex.cmd"
        wrapper.write_text(
            f'@echo off\r\nchcp 65001 >nul\r\n"{sys.executable}" "{impl_py}" %*\r\nexit /b %errorlevel%\r\n',
            encoding="utf-8",
        )
        return wrapper

    wrapper = bin_dir / "codex"
    wrapper.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{impl_py}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return wrapper


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    _git(repo_dir, "config", "user.name", "Unit Tester")
    _git(repo_dir, "config", "user.email", "unit@example.com")
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Main Repo\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "init")
    return repo_dir


# ---------------------------------------------------------------------------
# 1. P1-1 verify_runner.validate_manifest positive & negative cases
# ---------------------------------------------------------------------------


def test_p1_1_validate_manifest_accepts_absolute_existing_cwd_and_expectations(tmp_path: Path) -> None:
    alt_cwd = tmp_path / "runner_workdir"
    alt_cwd.mkdir()
    second_cmd = {
        "id": "cmd_secondary",
        "argv": [sys.executable, "-c", "print('second')"],
        "cwd": str(alt_cwd),
        "timeout_sec": 5,
        "env_keys": [],
        "criteria": ["criterion_second"],
        "expectation": "fail_before_fix",
        "parallel_group": "grp_a",
    }
    manifest, _, source_dir = _make_verify_manifest(
        tmp_path,
        cwd=str(source_dir := (tmp_path / "source_tree")),
        expectation="pass",
        extra_commands=[second_cmd],
    )
    assert source_dir.is_dir()
    validate_manifest(manifest)
    assert has_fail_before_fix_commands(manifest) is True


@pytest.mark.parametrize(
    "bad_cwd",
    [
        ".",
        "source_tree",
        "./source_tree",
        "../outside",
        r"sub\relative_dir",
        "",
        "   ",
    ],
)
def test_p1_1_validate_manifest_rejects_relative_or_blank_cwd_with_exact_diagnostic(
    tmp_path: Path, bad_cwd: str
) -> None:
    manifest, _, _ = _make_verify_manifest(tmp_path)
    second_cmd = {
        "id": "pytest_suite",
        "argv": [sys.executable, "-c", "print('hi')"],
        "cwd": bad_cwd,
        "timeout_sec": 5,
        "env_keys": [],
        "criteria": ["criterion_suite"],
    }
    manifest["commands"].append(second_cmd)

    with pytest.raises(ValueError) as exc_info:
        validate_manifest(manifest)

    msg = str(exc_info.value)
    assert "prepare stage" in msg
    assert "verification_commands[1].cwd" in msg
    assert "pytest_suite.cwd" in msg
    assert "must be an absolute path" in msg
    assert "expected an absolute directory path" in msg


def test_p1_1_validate_manifest_rejects_nonexistent_cwd_and_invalid_command_fields(tmp_path: Path) -> None:
    missing_dir = (tmp_path / "nonexistent_verify_dir").resolve()
    manifest, _, _ = _make_verify_manifest(tmp_path, cwd=str(missing_dir))

    with pytest.raises(ValueError) as exc_info:
        validate_manifest(manifest)
    msg = str(exc_info.value)
    assert "prepare stage" in msg
    assert "verification_commands[0].cwd" in msg
    assert "cwd does not exist" in msg
    assert "expected an existing absolute directory path" in msg

    # Unexpected extra key / missing required key must report stage & field location
    bad_fields_manifest, _, _ = _make_verify_manifest(tmp_path)
    bad_fields_manifest["commands"][0][" bogus_key "] = True
    del bad_fields_manifest["commands"][0]["criteria"]
    with pytest.raises(ValueError) as schema_exc:
        validate_manifest(bad_fields_manifest)
    schema_msg = str(schema_exc.value)
    assert "prepare stage" in schema_msg
    assert "verification_commands[0]" in schema_msg
    assert "missing=['criteria']" in schema_msg
    assert "unexpected=[' bogus_key ']" in schema_msg

    # Invalid expectation enum value must report stage & verification_commands[0].expectation
    bad_exp_manifest, _, _ = _make_verify_manifest(tmp_path, expectation="sometimes_fails")
    with pytest.raises(ValueError) as exp_exc:
        validate_manifest(bad_exp_manifest)
    exp_msg = str(exp_exc.value)
    assert "prepare stage" in exp_msg
    assert "verification_commands[0].expectation" in exp_msg


# ---------------------------------------------------------------------------
# 2. Red-to-Green expectation="fail_before_fix" positive & negative cases
# ---------------------------------------------------------------------------


def test_red_to_green_fail_before_fix_collects_valid_repro_baseline_and_blocks_pass_impersonation(
    tmp_path: Path,
) -> None:
    manifest, manifest_path, _ = _make_verify_manifest(
        tmp_path,
        code="import sys; sys.stderr.write('AssertionError: bug reproduced\\n'); raise SystemExit(3)",
        expectation="fail_before_fix",
    )
    out_dir = tmp_path / "repro_receipt_out"
    receipt = collect(manifest_path, out_dir)
    receipt_path = out_dir / "receipt.json"

    assert receipt["status"] == "finished"
    cmd_rec = receipt["commands"][0]
    assert cmd_rec["command_id"] == "cmd_primary"
    assert cmd_rec["expectation"] == "fail_before_fix"
    assert cmd_rec["expectation_met"] is True
    assert cmd_rec["exit_code"] == 3
    assert isinstance(cmd_rec["duration_ms"], int) and cmd_rec["duration_ms"] >= 0

    expected_sha = hashlib.sha256(receipt_path.read_bytes()).hexdigest()

    # Validate extraction both with frozen manifest and standalone from receipt_path
    baseline_with_manifest = extract_repro_baseline(receipt_path, manifest, check_current_tree=True)
    baseline_standalone = extract_repro_baseline(receipt_path)
    for baseline in (baseline_with_manifest, baseline_standalone):
        assert baseline["receipt_file"] == str(receipt_path.resolve())
        assert baseline["sha256"] == expected_sha
        assert baseline["manifest_digest"] == digest(manifest)
        assert baseline["command_id"] == "cmd_primary"
        assert baseline["exit_code"] == 3
        assert baseline["expectation"] == "fail_before_fix"
        assert baseline["captured_at"] == receipt["ended_at"]
        assert len(baseline["commands"]) == 1
        assert baseline["commands"][0]["duration_ms"] == cmd_rec["duration_ms"]

    # Normal receipt check for baseline collection succeeds when forbid_fail_before_fix=False
    evidence = validate_receipt(manifest, receipt_path, require_success=True, forbid_fail_before_fix=False)
    assert receipt_path.resolve() in evidence

    # Must strictly reject using a fail_before_fix baseline receipt to impersonate a PASS gate!
    with pytest.raises(ValueError, match="fail_before_fix"):
        validate_receipt(manifest, receipt_path, require_success=True, forbid_fail_before_fix=True)
    with pytest.raises(ValueError, match="fail_before_fix"):
        validate_receipt(manifest, receipt_path, require_success=False, forbid_fail_before_fix=True)


def test_red_to_green_extract_repro_baseline_rejects_vacuous_exit_zero(tmp_path: Path) -> None:
    manifest, manifest_path, _ = _make_verify_manifest(
        tmp_path,
        code="print('vacuous green test that never reproduced the bug')",
        expectation="fail_before_fix",
    )
    out_dir = tmp_path / "vacuous_repro_out"
    receipt = collect(manifest_path, out_dir)
    receipt_path = out_dir / "receipt.json"

    assert receipt["status"] == "finished"
    assert receipt["commands"][0]["exit_code"] == 0
    assert receipt["commands"][0]["expectation_met"] is False

    # Both manifest-bound and manifest-free extract_repro_baseline must raise ValueError!
    with pytest.raises(ValueError):
        extract_repro_baseline(receipt_path, manifest)
    with pytest.raises(ValueError, match="fail_before_fix"):
        extract_repro_baseline(receipt_path)

    # Also reject extracting a repro_baseline from a regular expectation="pass" receipt
    pass_manifest, pass_manifest_path, _ = _make_verify_manifest(
        tmp_path / "normal_pass_case",
        code="print('ok')",
        expectation="pass",
    )
    pass_out = tmp_path / "normal_pass_case" / "out"
    collect(pass_manifest_path, pass_out)
    with pytest.raises(ValueError, match="fail_before_fix"):
        extract_repro_baseline(pass_out / "receipt.json", pass_manifest)


# ---------------------------------------------------------------------------
# 3. P1-2 artifacts.py invalidation diagnostics
# ---------------------------------------------------------------------------


def test_p1_2_artifacts_invalidation_receipt_missing_content_changed_and_dependency_changed(
    tmp_path: Path,
) -> None:
    # Prepare real verification receipt + captured source tree + upstream contract file
    manifest, manifest_path, source_dir = _make_verify_manifest(tmp_path)
    contract_file = source_dir / "api_contract.py"
    contract_file.write_text("SCHEMA_VER = 'v1'\n", encoding="utf-8")
    contract_sha_v1 = hashlib.sha256(contract_file.read_bytes()).hexdigest()

    frozen_descriptor = capture_content(source_dir)
    manifest["artifact"] = frozen_descriptor
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    out_dir = tmp_path / "persistent_receipts"
    collect(manifest_path, out_dir)
    receipt_path = out_dir / "receipt.json"
    ev_manifest = capture_evidence([str(receipt_path), str(out_dir / "0000.stdout")])

    recorded_deps = {
        "step_upstream_1": {
            "packet_version": 1,
            "contract_revision": 1,
            "attempt": 1,
            "wave_handoff_digest": digest({"step_key": "m1_api", "v": 1}),
        }
    }
    current_steps_ok = {
        "step_upstream_1": {
            "id": "step_upstream_1",
            "step_key": "m1_api",
            "state": "done",
            "packet_version": 1,
            "contract_revision": 1,
            "attempt": 1,
            "checkpoint": {"wave_handoff_pack": {"step_key": "m1_api", "v": 1}},
        }
    }
    recorded_contracts = {"api_contract.py": contract_sha_v1}

    # Baseline: everything current
    assert evidence_current(ev_manifest) is True
    healthy = diagnose_verification_invalidation(
        evidence_manifest=ev_manifest,
        descriptor=frozen_descriptor,
        recorded_dependencies=recorded_deps,
        current_steps_by_id=current_steps_ok,
        recorded_contract_digests=recorded_contracts,
        root=source_dir,
    )
    assert healthy["ok"] is True
    assert healthy["categories"] == []
    assert healthy["primary_category"] is None

    # (A) INVALIDATION_RECEIPT_MISSING: receipt tampered first, then deleted
    orig_receipt_bytes = receipt_path.read_bytes()
    receipt_path.write_bytes(orig_receipt_bytes + b"\n")
    tampered_diag = diagnose_evidence_manifest(ev_manifest)
    assert tampered_diag["ok"] is False
    assert tampered_diag["category"] == INVALIDATION_RECEIPT_MISSING
    assert str(receipt_path.resolve()) in tampered_diag["tampered_files"]
    assert evidence_current(ev_manifest) is False

    receipt_path.unlink()
    missing_diag = diagnose_evidence_manifest(ev_manifest)
    assert missing_diag["ok"] is False
    assert missing_diag["category"] == INVALIDATION_RECEIPT_MISSING
    assert str(receipt_path.resolve()) in missing_diag["missing_receipt_files"]
    assert diagnose_evidence_manifest([])["category"] == INVALIDATION_RECEIPT_MISSING

    # Restore receipt and isolate (B) INVALIDATION_CONTENT_CHANGED
    receipt_path.write_bytes(orig_receipt_bytes)
    assert diagnose_evidence_manifest(ev_manifest)["ok"] is True

    (source_dir / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    (source_dir / "extra.py").write_text("EXTRA = True\n", encoding="utf-8")
    content_diag = diagnose_content_drift(frozen_descriptor)
    assert content_diag["ok"] is False
    assert content_diag["category"] == INVALIDATION_CONTENT_CHANGED
    assert content_diag["modified_paths"] == ["calc.py"]
    assert content_diag["added_paths"] == ["extra.py"]
    assert content_diag["changed_paths"] == ["calc.py", "extra.py"]

    only_content_report = diagnose_verification_invalidation(
        evidence_manifest=ev_manifest,
        descriptor=frozen_descriptor,
        recorded_dependencies=recorded_deps,
        current_steps_by_id=current_steps_ok,
        recorded_contract_digests=recorded_contracts,
        root=source_dir,
    )
    assert only_content_report["ok"] is False
    assert only_content_report["categories"] == [INVALIDATION_CONTENT_CHANGED]
    assert only_content_report["primary_category"] == INVALIDATION_CONTENT_CHANGED

    # (C) INVALIDATION_DEPENDENCY_CHANGED: upstream step reopened/re-merged + contract file drifted
    contract_file.write_text("SCHEMA_VER = 'v2_breaking'\n", encoding="utf-8")
    drifted_steps = {
        "step_upstream_1": {
            "id": "step_upstream_1",
            "step_key": "m1_api",
            "state": "implementing",
            "packet_version": 2,
            "contract_revision": 1,
            "attempt": 2,
            "checkpoint": {"wave_handoff_pack": {"step_key": "m1_api", "v": 2}},
        }
    }
    dep_diag = diagnose_dependency_drift(
        recorded_dependencies=recorded_deps,
        current_steps_by_id=drifted_steps,
        recorded_contract_digests=recorded_contracts,
        root=source_dir,
    )
    assert dep_diag["ok"] is False
    assert dep_diag["category"] == INVALIDATION_DEPENDENCY_CHANGED
    assert dep_diag["changed_contract_files"] == ["api_contract.py"]
    assert len(dep_diag["stale_dependencies"]) == 1
    changed_fields = dep_diag["stale_dependencies"][0]["changed_fields"]
    assert "packet_version" in changed_fields
    assert "attempt" in changed_fields
    assert "wave_handoff_digest" in changed_fields

    # Combined 3-way invalidation report preserves deterministic category separation
    receipt_path.unlink()
    combined = diagnose_verification_invalidation(
        evidence_manifest=ev_manifest,
        descriptor=frozen_descriptor,
        recorded_dependencies=recorded_deps,
        current_steps_by_id=drifted_steps,
        recorded_contract_digests=recorded_contracts,
        root=source_dir,
    )
    assert combined["ok"] is False
    assert combined["categories"] == [
        INVALIDATION_RECEIPT_MISSING,
        INVALIDATION_CONTENT_CHANGED,
        INVALIDATION_DEPENDENCY_CHANGED,
    ]
    assert combined["primary_category"] == INVALIDATION_RECEIPT_MISSING


# ---------------------------------------------------------------------------
# 4. Phase 1 (2.3) challenge_runner slice templates & report anti-forgery
# ---------------------------------------------------------------------------


def test_challenge_prepare_turn_boost_2_slices_and_high_complexity_4_slices(tmp_path: Path) -> None:
    assert should_prepare_challenge("boost", "normal") is True
    assert should_prepare_challenge("boost", "low") is True
    assert should_prepare_challenge("teamwork", "normal") is False
    assert should_prepare_challenge("swarm", "normal") is False
    assert should_prepare_challenge("teamwork", "high") is True
    assert should_prepare_challenge("swarm", "high") is True

    target_dir = tmp_path / "candidate_ws"
    (target_dir / "src").mkdir(parents=True)
    (target_dir / "src" / "calc.py").write_text("def calc(x):\n    return x\n", encoding="utf-8")
    state_dir = tmp_path / "tri_state"

    # Non-boost normal complexity returns None without writing files
    skipped = prepare_challenge_turn(
        state_dir=state_dir,
        target_dir=target_dir,
        artifact_id="art_skip",
        criteria=["Criterion A"],
        mode="teamwork",
        complexity="normal",
    )
    assert skipped is None
    assert not (state_dir / "challenge-receipts" / "art_skip").exists()

    # Boost default normal complexity -> 2 slices persisted under <state_dir>/challenge-receipts/<artifact_id>/
    boost_prep = prepare_challenge_turn(
        state_dir=state_dir,
        target_dir=target_dir,
        artifact_id="art_boost_norm",
        criteria=["Handles empty and negative inputs safely", "Preserves deterministic output"],
        run_id="run_boost_1",
        step_id="step_boost_1",
        packet_version=1,
        attempt=1,
        contract_revision=0,
        mode="boost",
        complexity="normal",
        scoped_paths=["src/calc.py"],
    )
    assert boost_prep is not None
    expected_manifest_file = (
        state_dir / "challenge-receipts" / "art_boost_norm" / "challenge_manifest.json"
    ).resolve()
    assert Path(boost_prep["challenge_manifest_path"]).resolve() == expected_manifest_file
    assert expected_manifest_file.is_file()
    persisted_boost = json.loads(expected_manifest_file.read_text(encoding="utf-8"))
    assert [s["slice_id"] for s in persisted_boost["slices"]] == [
        "spec_and_edge_cases",
        "regression_and_resource_safety",
    ]
    assert persisted_boost["max_workers"] == 2
    argv_tpl = boost_prep["challenge_argv_template"]
    assert argv_tpl[1:] == [
        "--manifest",
        str(expected_manifest_file),
        "--output",
        boost_prep["challenge_report_path"],
    ]

    # High complexity -> expands to 4 slices
    high_prep = prepare_challenge_turn(
        state_dir=state_dir,
        target_dir=target_dir,
        artifact_id="art_boost_high",
        criteria=["Handles empty and negative inputs safely"],
        mode="boost",
        complexity="high",
        scoped_paths=["src/calc.py"],
    )
    assert high_prep is not None
    high_manifest_file = Path(high_prep["challenge_manifest_path"])
    assert high_manifest_file.is_file()
    persisted_high = json.loads(high_manifest_file.read_text(encoding="utf-8"))
    assert len(persisted_high["slices"]) == 4
    assert [s["slice_id"] for s in persisted_high["slices"]] == [
        "spec_and_edge_cases",
        "regression_and_resource_safety",
        "security_and_isolation_boundaries",
        "state_invariants_and_idempotency",
    ]
    assert persisted_high["max_workers"] == 4


def test_validate_challenge_report_file_partitioning_and_anti_forgery(tmp_path: Path) -> None:
    assert "findings" in BUILTIN_CHALLENGE_SCHEMA["properties"]

    target_dir = tmp_path / "candidate_ws"
    (target_dir / "src").mkdir(parents=True)
    calc_file = target_dir / "src" / "calc.py"
    calc_file.write_text(
        "def calc(x):\n    return x + 1\n\nCACHE = []\nCACHE.append(1)\n",
        encoding="utf-8",
    )
    state_dir = tmp_path / "tri_state"
    fake_codex = _make_fake_codex_for_challenge(tmp_path / "fake_bin")

    criteria = [
        "Handles empty and negative inputs safely",
        "Preserves deterministic output",
    ]
    artifact_v1 = capture_content(target_dir)
    artifact_v1_digest = digest(artifact_v1)

    prepared = prepare_challenge_turn(
        state_dir=state_dir,
        target_dir=target_dir,
        artifact_id="art_cand_v1",
        criteria=criteria,
        run_id="run_c1",
        step_id="step_c1",
        packet_version=1,
        attempt=1,
        contract_revision=0,
        mode="boost",
        complexity="normal",
        scoped_paths=["src/calc.py"],
        artifact_descriptor=artifact_v1,
    )
    assert prepared is not None

    report_path = Path(prepared["challenge_report_path"])
    digest_path = Path(prepared["challenge_digest_path"])
    raw_report = run_challenge(
        Path(prepared["challenge_manifest_path"]),
        report_path,
        digest_path=digest_path,
        codex_bin=str(fake_codex),
    )
    assert raw_report["evidence_level"] == EVIDENCE_LEVEL == "challenge_fanout_v1"
    assert report_path.is_file() and digest_path.is_file()

    # Positive validation: critical/high -> blocking_findings; medium/low/info -> advisory_findings
    validated = validate_challenge_report_file(
        report_path,
        expected_target_dir=target_dir,
        expected_artifact_id="art_cand_v1",
        expected_artifact_digest=artifact_v1_digest,
        artifact_descriptor=artifact_v1,
        expected_run_id="run_c1",
        expected_step_id="step_c1",
        expected_packet_version=1,
        expected_attempt=1,
        expected_contract_revision=0,
        step_criteria=criteria,
    )
    assert validated["evidence_level"] == "challenge_fanout_v1"
    assert len(validated["findings"]) == 5
    assert all(f["source"] == "challenge_fanout_v1" for f in validated["findings"])
    assert all(f["id"].startswith("chf_") for f in validated["findings"])
    assert {f["severity"] for f in validated["blocking_findings"]} == {"critical", "high"}
    assert all(f["blocking"] is True and f["status"] == "open" for f in validated["blocking_findings"])
    assert {f["severity"] for f in validated["advisory_findings"]} == {"medium", "low", "info"}
    assert all(f["blocking"] is False and f["status"] == "noted" for f in validated["advisory_findings"])

    # Negative 1: artifact_id mismatch must raise ChallengeValidationError
    with pytest.raises(ChallengeValidationError, match="artifact_id"):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v2_other",
            artifact_descriptor=artifact_v1,
        )

    # Negative 2: .sha256 mismatch (corrupted .sha256 or edited JSON body) must raise ChallengeValidationError
    orig_sha_text = digest_path.read_text(encoding="ascii")
    digest_path.write_text("0" * 64, encoding="ascii")
    with pytest.raises(ChallengeValidationError, match="SHA-256 mismatch"):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v1",
        )
    digest_path.write_text(orig_sha_text, encoding="ascii")

    orig_report_bytes = report_path.read_bytes()
    forged_obj = json.loads(orig_report_bytes.decode("utf-8"))
    forged_obj["findings"] = []
    report_path.write_text(json.dumps(forged_obj, indent=2), encoding="utf-8")
    with pytest.raises(ChallengeValidationError, match="SHA-256 mismatch"):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v1",
        )

    # Deleting .sha256 companion file must always raise ChallengeValidationError
    digest_path.unlink()
    with pytest.raises(ChallengeValidationError):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v1",
        )

    # Empty bindings={} when expected_artifact_id is required must raise ChallengeValidationError
    unbound_obj = json.loads(orig_report_bytes.decode("utf-8"))
    unbound_obj["bindings"] = {}
    unbound_bytes = (json.dumps(unbound_obj, sort_keys=True, indent=2) + "\n").encode("utf-8")
    report_path.write_bytes(unbound_bytes)
    digest_path.write_text(hashlib.sha256(unbound_bytes).hexdigest(), encoding="ascii")
    with pytest.raises(ChallengeValidationError, match="artifact_id"):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v1",
        )

    # Restore genuine report + .sha256, then verify mismatched expected_artifact_digest is rejected
    report_path.write_bytes(orig_report_bytes)
    digest_path.write_text(orig_sha_text, encoding="ascii")
    with pytest.raises(ChallengeValidationError):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v1",
            expected_artifact_digest="f" * 64,
        )

    # Negative 3: Tampering source code after scan and trying to reuse the old report!
    calc_file.write_text("def calc(x):\n    return x + 999  # sneaky post-challenge edit\n", encoding="utf-8")
    artifact_v2 = capture_content(target_dir)

    # (3a) Live tree check without descriptor
    with pytest.raises(ChallengeValidationError):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v1",
        )
    # (3b) Live tree check even when caller passes pre-tamper expected_artifact_digest!
    with pytest.raises(ChallengeValidationError):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            expected_artifact_id="art_cand_v1",
            expected_artifact_digest=artifact_v1_digest,
        )
    # (3c) Re-captured v2 candidate artifact trying to reuse old v1 challenge report
    with pytest.raises(ChallengeValidationError):
        validate_challenge_report_file(
            report_path,
            expected_target_dir=target_dir,
            artifact_descriptor=artifact_v2,
            expected_artifact_digest=digest(artifact_v2),
        )


# ---------------------------------------------------------------------------
# 5. Admission boundary unit tests
# ---------------------------------------------------------------------------


def test_admission_readonly_conflicts_and_violations_windows_case_parent_child_and_glob(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    (project / "src" / "core" / "sub").mkdir(parents=True)
    (project / "src" / "core" / "auth.py").write_text("AUTH = 1\n", encoding="utf-8")
    (project / "src" / "core" / "sub" / "token.py").write_text("TOK = 1\n", encoding="utf-8")
    (project / "src" / "features").mkdir(parents=True)
    (project / "src" / "features" / "orders.py").write_text("ORD = 1\n", encoding="utf-8")
    (project / "migrations" / "nested").mkdir(parents=True)
    (project / "migrations" / "0001_initial.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (project / "config" / "prod").mkdir(parents=True)

    shared_ro = [
        "src/core/auth.py",
        "src/core/sub",
        "migrations/*.sql",
        "config/**/*.yaml",
        "*.lock",
    ]

    # 1) Windows case-folding: SRC/Core/Auth.py vs src/core/auth.py
    assert readonly_ownership_overlap(project, ["SRC/Core/Auth.py"], ["src/core/auth.py"]) == (
        "src/core/auth.py",
        "src/core/auth.py",
    )

    # 2) detect_readonly_ownership_conflicts across case-folding, parent-child, and glob scopes
    #    Note: *.lock and migrations/*.sql must catch matching files/dirs without false-flagging
    #    unrelated files like src/features/orders.py or migrations/notes.txt!
    file_ownership = {
        "coder-case": [r"SRC\Core\Auth.py"],
        "coder-parent": ["src/core"],
        "coder-child": ["src/core/sub/token.py"],
        "coder-glob-sql": ["migrations/0002_add_index.sql"],
        "coder-glob-dir": ["migrations"],
        "coder-glob-lock": ["uv.lock"],
        "coder-clean": ["src/features/orders.py", "migrations/notes.txt"],
    }
    steps = [
        {"id": "s_case", "step_key": "m1_case", "owner": "coder-case"},
        {"id": "s_parent", "step_key": "m1_parent", "owner": "coder-parent"},
        {"id": "s_child", "step_key": "m1_child", "owner": "coder-child"},
        {"id": "s_glob_sql", "step_key": "m1_glob_sql", "owner": "coder-glob-sql"},
        {"id": "s_glob_dir", "step_key": "m1_glob_dir", "owner": "coder-glob-dir"},
        {"id": "s_glob_lock", "step_key": "m1_glob_lock", "owner": "coder-glob-lock"},
        {"id": "s_clean", "step_key": "m1_clean", "owner": "coder-clean"},
        {"id": "s_final", "step_key": "__final_integration__", "kind": "final_integration", "owner": "coder-case"},
    ]
    conflicts = detect_readonly_ownership_conflicts(project, file_ownership, shared_ro, steps=steps)
    by_owner = {c["owner"]: c for c in conflicts}
    assert set(by_owner) == {
        "coder-case",
        "coder-parent",
        "coder-child",
        "coder-glob-sql",
        "coder-glob-dir",
        "coder-glob-lock",
    }
    assert all(c["reason"] == "readonly_path_conflict" for c in conflicts)
    assert by_owner["coder-case"]["step_id"] == "s_case"
    assert by_owner["coder-case"]["step_key"] == "m1_case"
    assert "coder-clean" not in by_owner

    # 3) find_readonly_violations (and alias find_readonly_path_violations)
    changed_paths = [
        r"SRC\Core\Auth.py",
        "src/core/sub/deep/helper.py",
        "MIGRATIONS/0001_Initial.SQL",
        "migrations/README.md",
        "migrations/nested/0002_sub.sql",
        "config/app.yaml",
        "config/prod/database.YAML",
        "src/features/orders.py",
    ]
    violations = find_readonly_violations(project, changed_paths, shared_ro)
    assert violations == find_readonly_path_violations(project, changed_paths, shared_ro)
    folded_violations = {v.replace("\\", "/").casefold() for v in violations}
    assert folded_violations == {
        "src/core/auth.py",
        "src/core/sub/deep/helper.py",
        "migrations/0001_initial.sql",
        "config/app.yaml",
        "config/prod/database.yaml",
    }


def test_admission_validate_interface_contract_dependencies_multihop_frozen_and_missing() -> None:
    steps = [
        {"id": "id_m1", "step_key": "m1_schema", "dependencies": []},
        {"id": "id_m2", "step_key": "m2_service", "dependencies": ["id_m1"]},  # via step_id
        {"id": "id_m3", "step_key": "m3_api", "dependencies": ["m2_service"]},  # via step_key
        {"id": "id_m4_ok", "step_key": "m4_ui_chained", "dependencies": ["id_m3"]},  # 3-hop ancestor!
        {"id": "id_m4_bad", "step_key": "m4_ui_parallel", "dependencies": []},
    ]
    contracts = [
        # Satisfied via 3-hop indirect dependency chain (m1_schema -> m2_service -> m3_api -> m4_ui_chained)
        {
            "id": "contract_db_types",
            "producer_step_key": "m1_schema",
            "consumer_step_keys": ["m4_ui_chained"],
        },
        # Exempted: frozen_packet sentinel and empty producer_step_key
        {
            "id": "contract_pre_frozen",
            "producer_step_key": FROZEN_PACKET_PRODUCER,
            "consumer_step_keys": ["m4_ui_parallel"],
        },
        {
            "id": "contract_empty_producer",
            "producer_step_key": "   ",
            "consumer_step_keys": ["m4_ui_parallel"],
        },
        # Unmet: m4_ui_parallel has no direct or indirect dependency on m3_api
        {
            "id": "contract_orders_http",
            "producer_step_key": "m3_api",
            "consumer_step_keys": ["m4_ui_chained", "m4_ui_parallel"],
        },
        # Missing producer step altogether
        {
            "id": "contract_missing_prod",
            "producer_step_key": "m0_nonexistent_producer",
            "consumer_step_keys": ["m4_ui_chained"],
        },
    ]

    mismatches = validate_interface_contract_dependencies(contracts, steps)
    assert len(mismatches) == 2
    by_cid = {m["contract_id"]: m for m in mismatches}

    unmet = by_cid["contract_orders_http"]
    assert unmet["reason"] == "unmet_interface_producer_dependency"
    assert unmet["producer_step_key"] == "m3_api"
    assert unmet["consumer_step_key"] == "m4_ui_parallel"
    assert unmet["step_id"] == "id_m4_bad"
    assert unmet["producer_step_id"] == "id_m3"
    assert unmet["missing_producer_step"] is False

    missing_prod = by_cid["contract_missing_prod"]
    assert missing_prod["reason"] == "unmet_interface_producer_dependency"
    assert missing_prod["producer_step_key"] == "m0_nonexistent_producer"
    assert missing_prod["consumer_step_key"] == "m4_ui_chained"
    assert missing_prod["step_id"] == "id_m4_ok"
    assert missing_prod["missing_producer_step"] is True
    assert "producer_step_id" not in missing_prod


# ---------------------------------------------------------------------------
# 6. workspace_mgr.py P1-2 preview/merge alignment & readonly guard unit tests
# ---------------------------------------------------------------------------


def test_workspace_mgr_p1_2_dirty_main_repo_never_says_clean_and_blocks_merge_safely(
    tmp_path: Path,
) -> None:
    from orchestrator.workflow import WorkflowService

    repo = _init_git_repo(tmp_path / "repo")
    settings = Settings(data_dir=tmp_path / "data", port_range=(18910, 18930))
    db = Database.from_settings(settings)
    with db:
        run = db.create_run(mode="swarm", title="P1-2 preview/merge test", project_root=repo)
        db.connect().execute("UPDATE runs SET workflow_version=2 WHERE id=?", (run["id"],))
        mgr = WorkspaceManager(db, settings)

        ws = mgr.workspace_create(run["id"], "coder-1", copy_env=False)
        wid = ws["id"]
        ws_dir = Path(ws["path"])

        # Candidate workspace commits an isolated change to app.py and reaches ready_to_merge
        (ws_dir / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(ws_dir, "add", "app.py")
        _git(ws_dir, "commit", "-m", "update VALUE")

        db.save_task_packet(
            run["id"],
            title="Update VALUE",
            goal="Update app.py VALUE to 2",
            file_ownership={"coder-1": ["app.py"]},
            acceptance_criteria=["VALUE updated"],
        )
        db.upsert_worker(run["id"], "coder-1", role="coder", agent_id="/root/coder-1")
        db.upsert_worker(run["id"], "verifier", role="verifier", agent_id="/root/verifier")
        wf = WorkflowService(db)
        step = wf.step_save(run["id"], "impl", "coder-1", "verifier", workspace_id=wid)
        for act in ("dispatch", "accept", "submit"):
            step = wf.step_advance(step["id"], act, step["revision"])
        cand_art = wf.capture(step["id"], "candidate")
        ev_file = tmp_path / "p1_2_ev.txt"
        ev_file.write_text("verified candidate", encoding="utf-8")
        wf.record(
            step["id"],
            cand_art["id"],
            "verifier",
            "PASS",
            [{"criterion": "VALUE updated", "status": "PASS"}],
            [str(ev_file)],
            "candidate",
        )

        # Clean main repo before dirtying -> preview reports ready / Clean merge preview
        clean_preview = mgr.workspace_merge_preview(wid)
        assert clean_preview["has_conflicts"] is False
        assert clean_preview["dirty_main_repo"] is False
        assert clean_preview["can_merge"] is True
        assert clean_preview["merge_blocked"] is False
        assert clean_preview["merge_state"] == "ready"
        assert "Clean merge preview" in clean_preview["summary"]

        # User edits an UNRELATED file + adds untracked file in main repo (0 overlap, dirty_main_repo=True)
        user_edit = "# Main Repo\nUser unsaved local note\n"
        (repo / "README.md").write_text(user_edit, encoding="utf-8")
        (repo / "scratch_user.txt").write_text("do not delete me\n", encoding="utf-8")

        preview = mgr.workspace_merge_preview(wid)
        review = mgr.workspace_diff(wid, include_review=True)

        assert preview["has_conflicts"] is False
        assert preview["conflict_files"] == []
        assert preview["dirty_main_repo"] is True
        assert set(preview["dirty_main_files"]) >= {"README.md", "scratch_user.txt"}
        assert preview["can_merge"] is False
        assert preview["merge_blocked"] is True
        assert preview["merge_state"] == "blocked"
        assert "Clean merge preview" not in preview["summary"]
        assert any(b["kind"] == "dirty_main_repo" for b in preview["blockers"])
        assert len(preview["suggested_actions"]) >= 1
        assert review["merge_preview"]["merge_state"] == "blocked"
        assert review["merge_preview"]["can_merge"] is False

        # Actual gated merge must reject with 409 WorkspaceConflictError without touching user edits!
        with pytest.raises(WorkspaceConflictError, match="uncommitted changes"):
            mgr.workspace_merge(wid)
        assert (repo / "README.md").read_text(encoding="utf-8") == user_edit
        assert (repo / "scratch_user.txt").read_text(encoding="utf-8") == "do not delete me\n"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

        # Restore clean main repo -> merge succeeds and idempotent reconcile verifies without replay
        (repo / "README.md").write_text("# Main Repo\n", encoding="utf-8")
        (repo / "scratch_user.txt").unlink()
        merged_res = mgr.workspace_merge(wid)
        assert merged_res["merged"] is True
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

        rec_inspect = mgr.inspect_merge_reconciliation(wid)
        assert rec_inspect["state"] == "already_recorded_and_verified"
        assert rec_inspect["can_reconcile"] is True
        assert rec_inspect["already_merged"] is True

        rec_res = mgr.workspace_merge(wid, reconcile=True)
        assert rec_res["reconciled"] is True
        assert rec_res["already_merged"] is True


def test_workspace_mgr_p1_2_shared_readonly_paths_blocked_in_diff_preview_and_merge(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path / "repo_ro")
    settings = Settings(data_dir=tmp_path / "data_ro", port_range=(18931, 18950))
    db = Database.from_settings(settings)
    with db:
        run = db.create_run(mode="teamwork", title="P1-2 readonly merge block", project_root=repo)
        db.save_task_packet(
            run["id"],
            title="Readonly guard",
            goal="Protect README.md",
            file_ownership={"coder-1": ["app.py"]},
            acceptance_criteria=["app updated"],
            shared_readonly_paths=["readme.md"],  # case-folded against README.md
        )
        db.connect().execute("UPDATE runs SET workflow_version=0 WHERE id=?", (run["id"],))
        mgr = WorkspaceManager(db, settings)

        ws = mgr.workspace_create(run["id"], "coder-1", copy_env=False)
        wid = ws["id"]
        ws_dir = Path(ws["path"])

        (ws_dir / "README.md").write_text("# Unauthorized readonly edit\n", encoding="utf-8")
        _git(ws_dir, "add", "README.md")
        _git(ws_dir, "commit", "-m", "touch readonly")

        diff_review = mgr.workspace_diff(wid, include_review=True)
        assert diff_review["has_readonly_violations"] is True
        assert diff_review["readonly_violations"] == ["README.md"]
        assert diff_review["merge_preview"]["has_readonly_violations"] is True
        assert diff_review["merge_preview"]["can_merge"] is False
        assert any(
            b["kind"] == "shared_readonly_violation"
            for b in diff_review["merge_preview"]["blockers"]
        )

        with pytest.raises(WorkspaceConflictError, match="Shared read-only path modified"):
            mgr.workspace_merge(wid)
        assert (repo / "README.md").read_text(encoding="utf-8") == "# Main Repo\n"


def test_workspace_mgr_p1_2_uncertain_snapshot_merge_reconciles_applied_and_blocks_unapplied(
    tmp_path: Path,
) -> None:
    from orchestrator.workflow import WorkflowService

    proj = tmp_path / "snap_reconcile_proj"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data_snap_rec", port_range=(18951, 18970))
    db = Database.from_settings(settings)
    with db:
        run = db.create_run(mode="swarm", title="P1-2 snapshot reconcile", project_root=proj)
        db.connect().execute("UPDATE runs SET workflow_version=2 WHERE id=?", (run["id"],))
        mgr = WorkspaceManager(db, settings)
        ws = mgr.workspace_create(run["id"], "coder-snap", copy_env=False)
        wid = ws["id"]
        ws_dir = Path(ws["path"])
        (ws_dir / "app.py").write_text("VALUE = 42\n", encoding="utf-8")

        db.save_task_packet(
            run["id"],
            title="Snapshot reconcile",
            goal="Verify uncertain merge reconciliation",
            file_ownership={"coder-snap": ["app.py"]},
            acceptance_criteria=["VALUE=42"],
        )
        db.upsert_worker(run["id"], "coder-snap", role="coder", agent_id="/root/coder-snap")
        db.upsert_worker(run["id"], "verifier", role="verifier", agent_id="/root/verifier")
        wf = WorkflowService(db)
        step = wf.step_save(run["id"], "snap_step", "coder-snap", "verifier", workspace_id=wid)
        for act in ("dispatch", "accept", "submit"):
            step = wf.step_advance(step["id"], act, step["revision"])
        cand_art = wf.capture(step["id"], "candidate")
        ev_file = tmp_path / "snap_ev.txt"
        ev_file.write_text("ok", encoding="utf-8")
        wf.record(
            step["id"],
            cand_art["id"],
            "verifier",
            "PASS",
            [{"criterion": "VALUE=42", "status": "PASS"}],
            [str(ev_file)],
            "candidate",
        )

        before_hash = hashlib.sha256((proj / "app.py").read_bytes()).hexdigest()
        desired_hash = hashlib.sha256((ws_dir / "app.py").read_bytes()).hexdigest()
        wf.begin_merge(
            step["id"],
            {
                "merge_id": "merge_interrupted_01",
                "workspace_id": wid,
                "mode": "snapshot",
                "project_root": str(proj.resolve()),
                "source_manifest": {"app.py": desired_hash},
                "before_manifest": {"app.py": before_hash},
                "desired_manifest": {"app.py": desired_hash},
                "operations": ["app.py"],
                "strategy": "merge",
            },
        )
        wf.mark_merge_uncertain(step["id"], "Simulated crash before merge receipt persisted")

        # Target still has pre-merge bytes -> state='not_applied', can_reconcile=False, reconcile=True blocked
        insp_unapplied = mgr.inspect_merge_reconciliation(wid)
        assert insp_unapplied["state"] == "not_applied"
        assert insp_unapplied["can_reconcile"] is False
        with pytest.raises(WorkspaceConflictError, match="not_applied"):
            mgr.workspace_merge(wid, reconcile=True)

        # Target already has desired bytes -> state='applied_pending_receipt', reconcile=True certifies without replay
        (proj / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        preview_pending = mgr.workspace_merge_preview(wid)
        assert preview_pending["merge_state"] == "applied_pending_reconcile"
        assert preview_pending["can_merge"] is False

        insp_applied = mgr.inspect_merge_reconciliation(wid)
        assert insp_applied["state"] == "applied_pending_receipt"
        assert insp_applied["can_reconcile"] is True

        certified = mgr.workspace_merge(wid, reconcile=True)
        assert certified["merged"] is True
        assert certified["reconciled"] is True
        assert db.get_workspace(wid)["status"] == "merged"

