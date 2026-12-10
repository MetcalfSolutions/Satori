"""Unit and CLI tests for scripts/validate_lib and scripts/validate_skill.py."""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import subprocess
import sys

import pytest

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "scripts"))

from validate_lib.checks import (  # noqa: E402
    check_cloud_sync_markers_parity,
    check_contract_separation,
    check_crisis_sources,
    check_ecosystem_parser,
    check_install_command,
    check_size_budgets,
    check_stale_versions,
    check_validator_checks_reconciliation,
)
from validate_lib.context import ValidationContext  # noqa: E402
from validate_lib.runner import ALL_CHECKS, run_validation  # noqa: E402


def _write_json(path: pathlib.Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _write_text(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_base_workspace(tmp_path: pathlib.Path, version: str = "6.8.0") -> pathlib.Path:
    _write_json(tmp_path / "package.json", {"name": "@metcalfsolutions/satori", "version": version})
    _write_json(
        tmp_path / "facts.json",
        {
            "version": version,
            "budgets": {
                "skill_entry_max_bytes": 8000,
                "compact_spine_max_bytes": 12000,
                "reference_rule_ceiling_bytes": 24000,
                "compact_prompt_max_chars": 7800,
            },
            "crisis_governance": {"staleness_warning_days": 120},
            "evaluated_results": {"validator_checks_total": len(ALL_CHECKS)},
        },
    )
    _write_json(
        tmp_path / "contracts" / "repo-contract.json",
        {
            "manifests": ["plugin.json"],
            "category_a_pointer_stubs": ["AGENTS.md"],
            "category_b_skill_mirrors": [".agents/skills/satori/SKILL.md"],
            "harness_dirs": [".claude", ".agents"],
            "cloud_sync_markers": ["onedrive", "dropbox"],
            "crisis_doc_targets": ["SKILL.md"],
            "canonical_install_command": "npx skills add metcalfsolutions/satori",
            "install_command_scan_targets": ["README.md"],
            "stale_scan_targets": ["README.md"],
            "stale_version_allowlist": [r"SATORI_NOTE\s+v?6\.5"],
            "pointer_scan_targets": ["README.md"],
            "em_dash_targets": ["README.md"],
            "banned_terms": ["Clinically informed"],
            "immovables_targets": ["README.md"],
            "supply_chain_files": ["SECURITY.md"],
            "appendix_b_reports": ["trigger_benchmark_report.json"],
            "archive_specs": {
                "full": {"filename_template": "SatoriSkill-Full-v{version}.zip", "files": []},
                "compact": {"filename_template": "SatoriSkill-Compact-v{version}.zip", "files": []},
                "compat": {"filename_template": "SatoriSkill-v{version}.zip", "files": []},
            },
            "manifest_sync_rules": {
                "short_description_bounds": {"min": 1, "max": 255},
                "marketplace_files": [],
                "plugin_interface_manifests": [],
                "soul_integrity_manifest": "openclaw.plugin.json",
                "soul_integrity_target": "references/SOUL.md",
            },
        },
    )
    return tmp_path


def test_contract_separation_rejects_duplicate_keys(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)
    ctx_ok = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res_ok = check_contract_separation(ctx_ok)
    assert res_ok.passed, res_ok.errors

    # Add a key that collides with facts.json ("budgets")
    contract_path = root / "contracts" / "repo-contract.json"
    bad_contract = json.loads(contract_path.read_text(encoding="utf-8"))
    bad_contract["budgets"] = {"skill_entry_max_bytes": 8000}
    _write_json(contract_path, bad_contract)

    ctx_bad = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res_bad = check_contract_separation(ctx_bad)
    assert not res_bad.passed
    assert any("budgets" in err for err in res_bad.errors)


def test_stale_versions_uses_dynamic_major_scope_and_allowlist(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path, version="6.8.0")
    _write_text(
        root / "README.md",
        "Satori v6.8.0 with SATORI_NOTE v6.5 and Python 3.11.2 and Node 22.1.0.\n",
    )
    ctx = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res = check_stale_versions(ctx)
    assert res.passed, res.errors

    # Stale 6.7.1 should fail when package.json is 6.8.0
    _write_text(root / "README.md", "Satori v6.7.1 is old.\n")
    res_stale = check_stale_versions(ctx)
    assert not res_stale.passed
    assert any("6.7.1" in err for err in res_stale.errors)

    # Dynamic major version: 8.1.0 should catch 8.0.0 without any hardcoded regex edit
    root2 = _make_base_workspace(tmp_path / "v8", version="8.1.0")
    _write_text(root2 / "README.md", "Satori v8.0.0 is old.\n")
    ctx_v8 = ValidationContext(root=root2, today=dt.date(2026, 12, 10))
    res_v8 = check_stale_versions(ctx_v8)
    assert not res_v8.passed
    assert any("8.0.0" in err for err in res_v8.errors)


def test_cloud_sync_markers_parity_across_python_and_node(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)
    _write_text(
        root / "scripts" / "satori_memory.py",
        'CLOUD_SYNC_MARKERS = ("onedrive", "dropbox")\n',
    )
    _write_text(
        root / "scripts" / "cli.js",
        "const CLOUD_SYNC_MARKERS = ['onedrive', 'dropbox'];\n",
    )
    ctx = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res = check_cloud_sync_markers_parity(ctx)
    assert res.passed, res.errors

    # Drift in cli.js
    _write_text(
        root / "scripts" / "cli.js",
        "const CLOUD_SYNC_MARKERS = ['onedrive'];\n",
    )
    res_drift = check_cloud_sync_markers_parity(ctx)
    assert not res_drift.passed
    assert any("CLOUD_SYNC_MARKERS" in err for err in res_drift.errors)


def test_install_command_enforces_canonical_lowercase(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)
    _write_text(root / "README.md", "Install via `npx skills add metcalfsolutions/satori`.\n")
    ctx = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res = check_install_command(ctx)
    assert res.passed, res.errors

    _write_text(root / "README.md", "Install via `npx skills add MetcalfSolutions/Satori`.\n")
    res_bad = check_install_command(ctx)
    assert not res_bad.passed
    assert any("metcalfsolutions/satori" in err.lower() for err in res_bad.errors)


def test_validator_checks_reconciliation(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)
    ctx = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res = check_validator_checks_reconciliation(ctx)
    assert res.passed, res.errors

    facts_path = root / "facts.json"
    facts_data = json.loads(facts_path.read_text(encoding="utf-8"))
    facts_data["evaluated_results"]["validator_checks_total"] = 999
    _write_json(facts_path, facts_data)

    ctx_bad = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res_bad = check_validator_checks_reconciliation(ctx_bad)
    assert not res_bad.passed
    assert any("validator_checks_total" in err for err in res_bad.errors)


def test_crisis_sources_uses_injected_today(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)
    _write_json(
        root / "references" / "crisis-sources.json",
        {
            "lastVerified": "2026-10-01",
            "requiredTokensInDocs": ["988"],
            "regions": [
                {
                    "id": "US",
                    "name": "United States",
                    "emergency": "911",
                    "callLines": [{"name": "988 Lifeline", "number": "988", "availability": "24/7", "last_verified": "2026-10-01"}],
                    "textLines": [],
                }
            ],
        },
    )
    _write_text(
        root / "SKILL.md",
        "<!-- crisis:compact:start -->\n- **US** (`911`): Call **988**.\n<!-- crisis:compact:end -->\n",
    )
    ctx_fresh = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    assert check_crisis_sources(ctx_fresh).passed

    ctx_stale = ValidationContext(root=root, today=dt.date(2027, 6, 1))
    res_stale = check_crisis_sources(ctx_stale)
    assert not res_stale.passed
    assert any("stale" in err.lower() for err in res_stale.errors)


def test_crisis_sources_exact_parity_passes_after_sync_and_fails_on_drift(tmp_path: pathlib.Path) -> None:
    import crisis_sync

    root = _make_base_workspace(tmp_path)
    contract_path = root / "contracts" / "repo-contract.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    contract["crisis_doc_targets"] = ["SKILL.md", "references/clinical-spine.md"]
    _write_json(contract_path, contract)

    _write_json(
        root / "references" / "crisis-sources.json",
        {
            "lastVerified": "2026-10-20",
            "requiredTokensInDocs": ["988", "741741", "findahelpline.com"],
            "regions": [
                {
                    "id": "US",
                    "name": "United States",
                    "emergency": "911",
                    "callLines": [
                        {
                            "name": "988 Suicide & Crisis Lifeline",
                            "number": "988",
                            "availability": "24/7, free",
                            "last_verified": "2026-10-20",
                        }
                    ],
                    "textLines": [
                        {
                            "name": "Crisis Text Line (US)",
                            "number": "741741",
                            "instruction": "Text HOME to 741741",
                            "last_verified": "2026-10-20",
                        }
                    ],
                },
                {
                    "id": "GLOBAL",
                    "name": "Global & International Directories",
                    "emergency": "Local Emergency Services",
                    "callLines": [],
                    "textLines": [],
                    "directories": ["https://findahelpline.com"],
                },
            ],
        },
    )
    _write_text(
        root / "SKILL.md",
        "Header\n    <!-- crisis:compact:start -->\nstale\n    <!-- crisis:compact:end -->\nFooter\n",
    )
    _write_text(
        root / "references" / "clinical-spine.md",
        "Header\n   <!-- crisis:full:start -->\nstale\n   <!-- crisis:full:end -->\nFooter\n",
    )

    changed = crisis_sync.sync_crisis_targets(root, write=True)
    assert set(changed) == {"SKILL.md", "references/clinical-spine.md"}

    ctx = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res_ok = check_crisis_sources(ctx)
    assert res_ok.passed, res_ok.errors

    # Manual edit inside rendered block causes exact-parity failure
    skill_text = (root / "SKILL.md").read_text(encoding="utf-8")
    _write_text(root / "SKILL.md", skill_text.replace("Text HOME to 741741", "Text HOME to 741741 "))
    res_drift = check_crisis_sources(ctx)
    assert not res_drift.passed
    assert any("parity" in err.lower() or "drift" in err.lower() for err in res_drift.errors)

    # Removing markers also fails validation
    _write_text(root / "SKILL.md", "Call 988 or 741741 or https://findahelpline.com\n")
    res_no_markers = check_crisis_sources(ctx)
    assert not res_no_markers.passed
    assert any("marker" in err.lower() for err in res_no_markers.errors)


def test_ecosystem_parser_uses_injected_subprocess_runner(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)

    def fake_ok(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="Found 1 skill\n", stderr="")

    ctx_ok = ValidationContext(root=root, today=dt.date(2026, 12, 10), run_subprocess=fake_ok)
    assert check_ecosystem_parser(ctx_ok).passed

    def fake_fail(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="YAML parse error")

    ctx_fail = ValidationContext(root=root, today=dt.date(2026, 12, 10), run_subprocess=fake_fail)
    res_fail = check_ecosystem_parser(ctx_fail)
    assert not res_fail.passed
    assert any("YAML parse error" in err for err in res_fail.errors)


def test_size_budgets_enforces_compact_char_and_byte_caps(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)
    _write_text(root / "SKILL.md", "ok\n")
    _write_text(root / "references" / "core-compact.md", "ok\n")
    # 7,799 characters, but 3-byte UTF-8 em-dashes push byte length > 7,800 bytes
    _write_text(root / "compact" / "SKILL.md", ("a" * 7790) + ("—" * 9))

    ctx = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    res = check_size_budgets(ctx)
    assert not res.passed
    assert any("byte ceiling exceeded" in err for err in res.errors)


def test_runner_supports_single_check_and_verbose(tmp_path: pathlib.Path) -> None:
    root = _make_base_workspace(tmp_path)
    ctx = ValidationContext(root=root, today=dt.date(2026, 12, 10))
    out = run_validation(ctx, check_id="contract_separation", verbose=True)
    assert out["status"] == "PASSED"
    assert out["checks_total"] == 1
    assert out["checks_passed"] == 1
    assert out["errors"] == []
    assert out["version"] == "v6.8.0"
    assert len(out["checks"]) == 1
    assert out["checks"][0]["id"] == "contract_separation"


def test_validate_skill_cli_flags_and_json_contract() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "validate_skill.py"), "--check", "contract_separation", "--verbose"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PASSED"
    assert payload["checks_passed"] == 1
    assert payload["checks_total"] == 1
    assert payload["errors"] == []
    assert "version" in payload
    assert payload["checks"][0]["id"] == "contract_separation"

    bad = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "validate_skill.py"), "--check", "nonexistent_check"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    bad_payload = json.loads(bad.stdout)
    assert bad_payload["status"] == "FAILED"
