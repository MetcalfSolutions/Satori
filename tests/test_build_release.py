"""Unit and integration tests for scripts/build_release.py."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import sys
import zipfile

import pytest

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "scripts"))

import build_release  # noqa: E402


def _write_json(path: pathlib.Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _write_text(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_release_workspace(tmp_path: pathlib.Path, version: str = "6.8.0") -> pathlib.Path:
    _write_json(tmp_path / "package.json", {"name": "@metcalfsolutions/satori", "version": version})
    _write_json(
        tmp_path / "facts.json",
        {
            "version": "6.7.1",
            "last_updated": "2026-01-01",
            "editions": {
                "full_zip": "dist/SatoriSkill-Full-v6.7.1.zip",
                "compact_zip": "dist/SatoriSkill-Compact-v6.7.1.zip",
            },
        },
    )
    _write_json(
        tmp_path / "contracts" / "repo-contract.json",
        {
            "manifests": [
                "plugin.json",
                "openclaw.plugin.json",
                "marketplace.json",
            ],
            "category_b_skill_mirrors": [
                ".agents/skills/satori/SKILL.md",
            ],
            "archive_specs": {
                "full": {
                    "filename_template": "SatoriSkill-Full-v{version}.zip",
                    "files": [
                        {"src": "SKILL.md", "arc": "SKILL.md"},
                        {"src": "README.md", "arc": "README.md"},
                    ],
                    "include_references_dir": True,
                },
                "compact": {
                    "filename_template": "SatoriSkill-Compact-v{version}.zip",
                    "files": [
                        {"src": "compact/SKILL.md", "arc": "SKILL.md"},
                        {"src": "README.md", "arc": "README.md"},
                    ],
                    "include_references_dir": False,
                },
                "compat": {
                    "filename_template": "SatoriSkill-v{version}.zip",
                    "files": [
                        {"src": "SKILL.md", "arc": "SKILL.md"},
                        {"src": "README.md", "arc": "README.md"},
                    ],
                    "include_references_dir": True,
                },
            },
            "manifest_sync_rules": {
                "short_description_bounds": {"min": 1, "max": 255},
                "marketplace_files": [],
                "plugin_interface_manifests": ["plugin.json"],
                "soul_integrity_manifest": "openclaw.plugin.json",
                "soul_integrity_target": "references/SOUL.md",
            },
        },
    )
    _write_json(
        tmp_path / "plugin.json",
        {
            "name": "satori",
            "version": "6.7.1",
            "interface": {
                "shortDescription": "Satori v6.7.1 wisdom companion.",
                "longDescription": "Satori v6.7.1 long description.",
            },
        },
    )
    _write_json(
        tmp_path / "openclaw.plugin.json",
        {
            "name": "satori",
            "version": "6.7.1",
            "integrity": {"algorithm": "sha256", "files": {"references/SOUL.md": "old"}},
        },
    )
    _write_json(
        tmp_path / "marketplace.json",
        {
            "name": "satori",
            "version": "6.7.1",
            "download": {"url": "old", "filename": "old.zip"},
            "installMethods": [{"platform": "claude.ai", "description": "old", "steps": []}],
        },
    )
    _write_text(tmp_path / "SKILL.md", "# Satori\nDO NOT ACTIVATE for coding.\nVersion: v6.8.0\n")
    _write_text(tmp_path / "compact" / "SKILL.md", "# Satori Compact\nDO NOT ACTIVATE for coding.\n")
    _write_text(tmp_path / "README.md", "# Satori v6.8.0\n")
    _write_text(tmp_path / "references" / "SOUL.md", "# Soul Constitution\nImmutable.\n")
    _write_text(
        tmp_path / "docs" / "sitemap.xml",
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url><loc>https://metcalf.solutions/satori/</loc><lastmod>2026-01-01</lastmod></url>\n"
        "</urlset>\n",
    )
    return tmp_path


def test_sync_fails_fast_without_package_version(tmp_path: pathlib.Path) -> None:
    root = _make_release_workspace(tmp_path)
    _write_json(root / "package.json", {"name": "@metcalfsolutions/satori"})
    with pytest.raises(ValueError, match="version"):
        build_release.main(["--sync"], root=root, today=dt.date(2026, 12, 10))


def test_sync_fails_fast_on_missing_or_out_of_bounds_short_description(tmp_path: pathlib.Path) -> None:
    root = _make_release_workspace(tmp_path)
    # Out-of-bounds (> 255 chars)
    _write_json(
        root / "plugin.json",
        {
            "name": "satori",
            "version": "6.7.1",
            "interface": {"shortDescription": "x" * 256},
        },
    )
    with pytest.raises(ValueError, match="shortDescription"):
        build_release.main(["--sync"], root=root, today=dt.date(2026, 12, 10))

    # Missing shortDescription
    _write_json(
        root / "plugin.json",
        {
            "name": "satori",
            "version": "6.7.1",
            "interface": {},
        },
    )
    with pytest.raises(ValueError, match="shortDescription"):
        build_release.main(["--sync"], root=root, today=dt.date(2026, 12, 10))


def test_sync_updates_targets_without_building_zips(tmp_path: pathlib.Path) -> None:
    root = _make_release_workspace(tmp_path, version="6.8.0")
    rc = build_release.main(["--sync"], root=root, today=dt.date(2026, 12, 10))
    assert rc == 0

    # No dist/ zips built during --sync
    assert not (root / "dist").exists() or not list((root / "dist").glob("*.zip"))

    # Manifests updated
    plugin = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["version"] == "6.8.0"
    assert "v6.8.0" in plugin["interface"]["shortDescription"]

    # facts.json updated
    facts = json.loads((root / "facts.json").read_text(encoding="utf-8"))
    assert facts["version"] == "6.8.0"
    assert facts["last_updated"] == "2026-12-10"
    assert facts["editions"]["full_zip"] == "dist/SatoriSkill-Full-v6.8.0.zip"
    assert facts["editions"]["compact_zip"] == "dist/SatoriSkill-Compact-v6.8.0.zip"

    # sitemap.xml <lastmod> updated
    sitemap = (root / "docs" / "sitemap.xml").read_text(encoding="utf-8")
    assert "<lastmod>2026-12-10</lastmod>" in sitemap

    # Category B mirror synced
    assert (root / ".agents" / "skills" / "satori" / "SKILL.md").read_bytes() == (
        root / "SKILL.md"
    ).read_bytes()

    # OpenClaw SOUL.md SHA-256 updated
    expected_soul = hashlib.sha256((root / "references" / "SOUL.md").read_bytes()).hexdigest()
    openclaw = json.loads((root / "openclaw.plugin.json").read_text(encoding="utf-8"))
    assert openclaw["integrity"]["files"]["references/SOUL.md"] == expected_soul


def test_full_build_creates_zips_sums_and_synthetic_upgrade_report(tmp_path: pathlib.Path) -> None:
    root = _make_release_workspace(tmp_path, version="6.8.0")
    rc = build_release.main([], root=root, today=dt.date(2026, 12, 10))
    assert rc == 0

    full_zip = root / "dist" / "SatoriSkill-Full-v6.8.0.zip"
    compact_zip = root / "dist" / "SatoriSkill-Compact-v6.8.0.zip"
    compat_zip = root / "dist" / "SatoriSkill-v6.8.0.zip"
    sums_file = root / "dist" / "SHA256SUMS.txt"
    report_file = root / "evals" / "upgrade_test_report.json"

    assert full_zip.exists()
    assert compact_zip.exists()
    assert compat_zip.exists()
    assert sums_file.exists()
    assert report_file.exists()

    with zipfile.ZipFile(full_zip, "r") as zf:
        assert "SKILL.md" in zf.namelist()
        assert "references/SOUL.md" in zf.namelist()

    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["status"] == "PASSED"
    assert report["target_version"] == "6.8.0"
    assert report["baseline_version"] == "6.7.0"


def test_package_json_exposes_distinct_sync_and_build_scripts() -> None:
    pkg = json.loads((ROOT_DIR / "package.json").read_text(encoding="utf-8"))
    scripts = pkg["scripts"]
    assert scripts["sync"] == "python scripts/build_release.py --sync"
    assert scripts["build"] == "python scripts/build_release.py"
