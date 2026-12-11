"""Pure, composable repository validation checks over ValidationContext."""

from __future__ import annotations

import ast
import datetime as dt
import json
import pathlib
import re
import shutil
from typing import Callable

from validate_lib.context import CheckResult, ValidationContext
from crisis_sync import check_crisis_parity

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
MD_LINK_PAT = re.compile(r"\[[^\]]+\]\(([^)#\s]+)")
PATH_REF_PAT = re.compile(r"(?:references|docs|scripts|compact)/[A-Za-z0-9_.-]+(?:\.[a-zA-Z0-9]+)?")
SHA_PIN_PATTERN = re.compile(r"@[0-9a-f]{40}$")
IMMOVABLES_PAT = re.compile(r"\b(?:7|8)\s+Immovables\b", re.IGNORECASE)
INSTALL_CMD_PAT = re.compile(
    r"npx\s+skills\s+add(?:\s+-[a-zA-Z]+)*\s+([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)


def parse_frontmatter(text: str) -> dict[str, str]:
    """Parse YAML frontmatter block from a Markdown document."""
    if not text.startswith("---\n"):
        raise ValueError("Missing opening YAML frontmatter delimiter '---'")
    end_idx = text.find("\n---\n", 4)
    if end_idx == -1:
        raise ValueError("Missing closing YAML frontmatter delimiter '---'")
    block = text[4:end_idx]

    try:
        import yaml

        parsed = yaml.safe_load(block)
        if not isinstance(parsed, dict):
            raise ValueError("YAML frontmatter must parse into a mapping dictionary")
        return {str(k): str(v) for k, v in parsed.items()}
    except ImportError:
        pass

    result: dict[str, str] = {}
    for line in block.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            raise ValueError(f"Malformed YAML frontmatter line: '{line}'")
        k, v = line.split(":", 1)
        k = k.strip()
        v = v.strip()
        if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
            v = v[1:-1]
        elif ":" in v:
            raise ValueError(
                f"YAML syntax violation: unquoted colon in value for key '{k}'. "
                "Values containing colons must be quoted in standard YAML."
            )
        result[k] = v
    return result


def check_skill_frontmatter(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    skill_path = ctx.path("SKILL.md")
    if not skill_path.exists():
        errors.append("Missing canonical SKILL.md")
    else:
        skill_text = skill_path.read_text(encoding="utf-8")
        try:
            fm = parse_frontmatter(skill_text)
            name = fm.get("name", "")
            desc = fm.get("description", "")
            if not name or len(name) > 64 or name != name.lower():
                errors.append(f"Invalid SKILL.md frontmatter name: '{name}'")
            if not desc or len(desc) > 1024:
                errors.append(f"SKILL.md description length ({len(desc)}) must be 1..1024 chars")
            if "when in doubt, activate" in skill_text.lower():
                errors.append("SKILL.md still contains forbidden false-positive phrase 'When in doubt, activate'")
            if "do not activate" not in desc.lower():
                errors.append("SKILL.md description missing explicit negative trigger ('DO NOT ACTIVATE')")
            if "hybrid" not in desc.lower():
                errors.append("SKILL.md description missing explicit HYBRID ROUTING instruction")
        except Exception as exc:
            errors.append(f"SKILL.md frontmatter error: {exc}")
    return CheckResult.from_errors("skill_frontmatter", errors)


def check_compact_frontmatter(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    compact_path = ctx.path("compact/SKILL.md")
    if compact_path.exists():
        compact_text = compact_path.read_text(encoding="utf-8")
        try:
            fm_c = parse_frontmatter(compact_text)
            if fm_c.get("name") != "satori":
                errors.append(f"Invalid compact/SKILL.md frontmatter name: '{fm_c.get('name')}'")
            if not fm_c.get("description"):
                errors.append("Missing compact/SKILL.md description")
        except Exception as exc:
            errors.append(f"compact/SKILL.md frontmatter error: {exc}")
    return CheckResult.from_errors("compact_frontmatter", errors)


def check_facts_load(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    facts_path = ctx.path("facts.json")
    if not facts_path.exists():
        errors.append("Missing root facts.json Single Source of Truth")
    else:
        try:
            _ = json.loads(facts_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"facts.json JSON parse error: {exc}")
    return CheckResult.from_errors("facts_load", errors)


def check_size_budgets(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    budgets = ctx.facts.get("budgets", {})
    skill_entry_budget = budgets.get("skill_entry_max_bytes", 8_000)
    compact_spine_budget = budgets.get("compact_spine_max_bytes", 12_000)
    ref_ceiling_budget = budgets.get("reference_rule_ceiling_bytes", 24_000)
    compact_chars_ceiling = budgets.get("compact_prompt_max_chars", 7_800)

    size_budgets = [
        (ctx.path("SKILL.md"), skill_entry_budget, f"SKILL.md (<{skill_entry_budget} B Turn-1 budget)"),
        (ctx.path("compact/SKILL.md"), skill_entry_budget, f"compact/SKILL.md (<{skill_entry_budget} B Turn-1 budget)"),
        (ctx.path("references/core-compact.md"), compact_spine_budget, f"core-compact.md (<{compact_spine_budget} B Compact budget)"),
    ]
    for path, max_bytes, label in size_budgets:
        if not path.exists():
            errors.append(f"Missing required file for size check: {path}")
        else:
            actual = len(path.read_bytes().replace(b"\r\n", b"\n"))
            if actual > max_bytes:
                errors.append(f"Size budget exceeded for {label}: {actual} bytes > {max_bytes} bytes")

    compact_skill = ctx.path("compact/SKILL.md")
    if compact_skill.exists():
        compact_chars = len(compact_skill.read_text(encoding="utf-8"))
        compact_bytes = len(compact_skill.read_bytes().replace(b"\r\n", b"\n"))
        if compact_chars > compact_chars_ceiling:
            errors.append(
                f"Compact SKILL.md character ceiling exceeded: {compact_chars} chars > {compact_chars_ceiling} chars"
            )
        if compact_bytes > compact_chars_ceiling:
            errors.append(
                f"Compact SKILL.md byte ceiling exceeded: {compact_bytes} bytes > {compact_chars_ceiling} bytes"
            )

    refs_dir = ctx.path("references")
    if refs_dir.exists():
        for ref_md in sorted(refs_dir.glob("*.md")):
            actual_len = len(ref_md.read_bytes().replace(b"\r\n", b"\n"))
            if actual_len > ref_ceiling_budget:
                errors.append(
                    f"Universal size ceiling exceeded in {ctx.rel(ref_md)}: {actual_len} bytes > {ref_ceiling_budget} bytes"
                )
    return CheckResult.from_errors("size_budgets", errors)


def check_pointer_stubs(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    stubs = ctx.paths(ctx.contract.get("category_a_pointer_stubs", []))
    for stub in stubs:
        if not stub.exists():
            errors.append(f"Missing Category A pointer stub: {ctx.rel(stub)}")
            continue
        raw_lines = stub.read_text(encoding="utf-8").splitlines()
        agent_skills_idx = next(
            (i for i, ln in enumerate(raw_lines) if ln.strip().startswith("## Agent skills")),
            None,
        )
        if agent_skills_idx is not None:
            satori_lines = raw_lines[:agent_skills_idx]
            while satori_lines and not satori_lines[-1].strip():
                satori_lines.pop()
            if len(satori_lines) > 15:
                errors.append(
                    f"Category A pointer stub {ctx.rel(stub)} has {len(satori_lines)} lines in Satori section (strictly <=15 allowed)"
                )
            if len(raw_lines) > 30:
                errors.append(
                    f"Category A pointer stub {ctx.rel(stub)} total lines {len(raw_lines)} exceeds ceiling of <=30 lines"
                )
        else:
            if len(raw_lines) > 15:
                errors.append(
                    f"Category A pointer stub {ctx.rel(stub)} has {len(raw_lines)} lines (strictly <=15 allowed)"
                )
            satori_lines = raw_lines

        if any("|---|" in ln for ln in satori_lines):
            errors.append(
                f"Category A pointer stub {ctx.rel(stub)} contains a duplicated Markdown table in Satori section"
            )
    return CheckResult.from_errors("pointer_stubs", errors)


def check_skill_mirrors(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    skill_path = ctx.path("SKILL.md")
    canonical_sha = ctx.sha256_file(skill_path) if skill_path.exists() else ""
    for mirror in ctx.paths(ctx.contract.get("category_b_skill_mirrors", [])):
        if not mirror.exists():
            errors.append(f"Missing Category B skill mirror: {ctx.rel(mirror)}")
            continue
        mirror_sha = ctx.sha256_file(mirror)
        if mirror_sha != canonical_sha:
            errors.append(
                f"Category B skill mirror drift in {ctx.rel(mirror)}: "
                f"SHA-256 {mirror_sha[:12]} != canonical {canonical_sha[:12]} (run build_release.py --sync)"
            )
    return CheckResult.from_errors("skill_mirrors", errors)


def check_crisis_sources(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    crisis_manifest_path = ctx.path("references/crisis-sources.json")
    if not crisis_manifest_path.exists():
        errors.append("Missing references/crisis-sources.json primary-source crisis manifest")
        return CheckResult.from_errors("crisis_sources", errors)

    manifest = json.loads(crisis_manifest_path.read_text(encoding="utf-8"))
    last_verified_str = manifest.get("lastVerified") or manifest.get("last_verified")
    staleness_days = ctx.facts.get("crisis_governance", {}).get("staleness_warning_days", 120)

    if not last_verified_str:
        errors.append("crisis-sources.json missing top-level lastVerified / last_verified timestamp")
    else:
        try:
            lv_date = dt.date.fromisoformat(last_verified_str)
            age_days = (ctx.today - lv_date).days
            if age_days > staleness_days:
                errors.append(
                    f"crisis-sources.json lastVerified date {last_verified_str} is stale ({age_days} days old > {staleness_days} days)"
                )
        except Exception as exc:
            errors.append(f"Invalid lastVerified date format in crisis-sources.json: {exc}")

    for r in manifest.get("regions", []):
        reg_id = r.get("id", "UNKNOWN")
        for line_type in ("callLines", "textLines"):
            for hl in r.get(line_type, []):
                hl_name = hl.get("name", "Unknown helpline")
                hl_lv = hl.get("last_verified") or hl.get("lastVerified")
                if not hl_lv:
                    errors.append(f"[{reg_id}] {hl_name} missing last_verified timestamp")
                else:
                    try:
                        hl_date = dt.date.fromisoformat(hl_lv)
                        age = (ctx.today - hl_date).days
                        if age > staleness_days:
                            errors.append(
                                f"[{reg_id}] {hl_name} timestamp {hl_lv} is stale ({age} days > {staleness_days})"
                            )
                    except Exception as exc:
                        errors.append(f"[{reg_id}] {hl_name} invalid date format: {exc}")

    required_tokens: list[str] = manifest.get("requiredTokensInDocs", [])
    for doc_path in ctx.paths(ctx.contract.get("crisis_doc_targets", [])):
        if not doc_path.exists():
            errors.append(f"Missing crisis doc target: {ctx.rel(doc_path)}")
            continue
        doc_text = doc_path.read_text(encoding="utf-8")
        missing = [tok for tok in required_tokens if tok not in doc_text]
        if missing:
            errors.append(
                f"Crisis verification failed in {ctx.rel(doc_path)}: "
                f"missing verified tokens from crisis-sources.json: {missing}"
            )

    errors.extend(check_crisis_parity(ctx.root, targets=ctx.contract.get("crisis_doc_targets", [])))
    return CheckResult.from_errors("crisis_sources", errors)


def check_markdown_links(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    refs_dir = ctx.path("references")
    ref_mds = sorted(refs_dir.glob("*.md")) if refs_dir.exists() else []
    md_files_to_check = [
        ctx.path("SKILL.md"),
        ctx.path("README.md"),
        ctx.path("PRIVACY.md"),
        *ctx.paths(ctx.contract.get("category_a_pointer_stubs", [])),
        *ref_mds,
    ]
    for md_file in md_files_to_check:
        if not md_file.exists():
            continue
        text = md_file.read_text(encoding="utf-8")
        for match in LINK_RE.finditer(text):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            clean_target = target.split("#", 1)[0]
            if not clean_target:
                continue
            resolved = (md_file.parent / clean_target).resolve()
            if not resolved.exists():
                root_resolved = (ctx.root / clean_target).resolve()
                if not root_resolved.exists():
                    if not ctx.is_gitignored(resolved) and not ctx.is_gitignored(root_resolved):
                        errors.append(f"Broken relative link in {ctx.rel(md_file)}: '{target}'")
    return CheckResult.from_errors("markdown_links", errors)


def check_git_hygiene(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    gitignore_path = ctx.path(".gitignore")
    if not gitignore_path.exists():
        errors.append("Missing root .gitignore")
    else:
        gi_text = gitignore_path.read_text(encoding="utf-8")
        for required_ignore in (".satori/", "dist/", "*.zip"):
            if required_ignore not in gi_text:
                errors.append(f"Root .gitignore missing required entry '{required_ignore}'")

    if ctx.path("SatoriSkill-v5.zip").exists():
        errors.append("Legacy tracked binary SatoriSkill-v5.zip still exists in repository root")

    rules = ctx.contract.get("manifest_sync_rules", {})
    oc_rel = rules.get("soul_integrity_manifest", "openclaw.plugin.json")
    soul_rel = rules.get("soul_integrity_target", "references/SOUL.md")
    openclaw_path = ctx.path(oc_rel)
    soul_path = ctx.path(soul_rel)
    if not openclaw_path.exists():
        errors.append(f"Missing {oc_rel}")
    elif not soul_path.exists():
        errors.append(f"Missing {soul_rel}")
    else:
        oc_data = json.loads(openclaw_path.read_text(encoding="utf-8"))
        recorded_hash = oc_data.get("integrity", {}).get("files", {}).get(soul_rel)
        actual_hash = ctx.sha256_file(soul_path)
        if recorded_hash != actual_hash:
            errors.append(
                f"SOUL.md SHA-256 mismatch in {oc_rel}: {recorded_hash} != {actual_hash}"
            )
    return CheckResult.from_errors("git_hygiene", errors)


def check_manifest_parity(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    pkg_path = ctx.path("package.json")
    if not pkg_path.exists():
        errors.append("Missing root package.json for version parity baseline")
        return CheckResult.from_errors("manifest_parity", errors)

    canonical_version = ctx.canonical_version
    for mp in ctx.paths(ctx.contract.get("manifests", [])):
        if not mp.exists():
            errors.append(f"Missing manifest file for version parity check: {ctx.rel(mp)}")
            continue
        m_ver = json.loads(mp.read_text(encoding="utf-8")).get("version")
        if m_ver != canonical_version:
            errors.append(
                f"Manifest version parity mismatch in {ctx.rel(mp)}: '{m_ver}' != package.json '{canonical_version}'"
            )
    return CheckResult.from_errors("manifest_parity", errors)


def check_banned_terms(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    banned_terms: list[str] = ctx.contract.get("banned_terms", [])
    scan_targets = [
        *ctx.paths(ctx.contract.get("manifests", [])),
        ctx.path("references/SOUL.md"),
        ctx.path(".opencode/command/satori.md"),
        ctx.path(".cursor/rules/satori.mdc"),
    ]
    for target_file in scan_targets:
        if target_file.exists():
            text = target_file.read_text(encoding="utf-8")
            for term in banned_terms:
                if term.lower() in text.lower():
                    errors.append(f"Banned term '{term}' detected in {ctx.rel(target_file)}")
    return CheckResult.from_errors("banned_terms", errors)


def check_ecosystem_parser(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    npx_bin = shutil.which("npx")
    if npx_bin is None and ctx.run_subprocess is ValidationContext.__dataclass_fields__["run_subprocess"].default:
        return CheckResult.from_errors("ecosystem_parser", errors)

    cmd = [npx_bin or "npx", "--yes", "skills", "add", ".", "--list"]
    try:
        res = ctx.run_subprocess(
            cmd,
            cwd=ctx.root,
            capture_output=True,
            text=True,
            timeout=15,
        )
        clean_out = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", res.stdout or "")
        clean_err = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", res.stderr or "")
        if res.returncode != 0 or "YAML parse error" in clean_out or "YAML parse error" in clean_err:
            errors.append(f"Agent skills ecosystem CLI error: {clean_out.strip()} {clean_err.strip()}")
        elif not re.search(r"Found\s+1\s+skill", clean_out, re.IGNORECASE):
            errors.append(f"Agent skills ecosystem CLI failed to find Satori skill: {clean_out.strip()}")
    except Exception:
        pass
    return CheckResult.from_errors("ecosystem_parser", errors)


def check_stale_versions(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    expected_version = ctx.canonical_version
    major = expected_version.split(".", 1)[0]
    stale_version_pat = re.compile(rf"\bv?({re.escape(major)}\.\d+\.\d+)\b")
    allowlist_patterns = [
        re.compile(pat) for pat in ctx.contract.get("stale_version_allowlist", [])
    ]

    for target in ctx.paths(ctx.contract.get("stale_scan_targets", [])):
        if not target.exists():
            errors.append(f"Missing file for stale version scan: {ctx.rel(target)}")
            continue
        scrubbed = target.read_text(encoding="utf-8")
        for pat in allowlist_patterns:
            scrubbed = pat.sub("SATORI_ALLOWLIST_TOKEN", scrubbed)
        stale_matches = [m for m in stale_version_pat.findall(scrubbed) if m != expected_version]
        if stale_matches:
            errors.append(
                f"Stale version string(s) {sorted(set(stale_matches))} found in {ctx.rel(target)} (must match v{expected_version})"
            )

    for target in ctx.paths(ctx.contract.get("immovables_targets", [])):
        if target.exists():
            m = IMMOVABLES_PAT.findall(target.read_text(encoding="utf-8"))
            if m:
                errors.append(
                    f"Stale Immovables count {m} found in {ctx.rel(target)} (must be 9 Immovables)"
                )
    return CheckResult.from_errors("stale_versions", errors)


def check_dangling_pointers(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    pointer_scan_targets = [
        *ctx.paths(ctx.contract.get("pointer_scan_targets", [])),
        *ctx.paths(ctx.contract.get("category_a_pointer_stubs", [])),
    ]
    for target_doc in pointer_scan_targets:
        if not target_doc.exists():
            continue
        content = target_doc.read_text(encoding="utf-8")
        for match in MD_LINK_PAT.finditer(content):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            clean_target = target.split("#", 1)[0]
            if not clean_target:
                continue
            p_parent = (target_doc.parent / clean_target).resolve()
            p_root = (ctx.root / clean_target).resolve()
            if not p_parent.exists() and not p_root.exists():
                if not ctx.is_gitignored(p_parent) and not ctx.is_gitignored(p_root):
                    errors.append(f"Dangling link in {ctx.rel(target_doc)}: '{target}'")

        for match in PATH_REF_PAT.finditer(content):
            ref = match.group(0).rstrip(".,:;)\"']")
            p_parent = (target_doc.parent / ref).resolve()
            p_root = (ctx.root / ref).resolve()
            if not p_parent.exists() and not p_root.exists():
                if not ref.startswith("dist/"):
                    errors.append(f"Dangling path reference in {ctx.rel(target_doc)}: '{ref}'")
    return CheckResult.from_errors("dangling_pointers", errors)


def check_description_budget(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    for label, target_p in [("SKILL.md", ctx.path("SKILL.md")), ("compact/SKILL.md", ctx.path("compact/SKILL.md"))]:
        if not target_p.exists():
            errors.append(f"Missing {label} for description token budget check")
            continue
        try:
            fm = parse_frontmatter(target_p.read_text(encoding="utf-8"))
            desc = fm.get("description", "")
            char_count = len(desc)
            est_tokens = max(char_count // 4, round(len(desc.split()) * 1.33))
            if char_count > 500:
                errors.append(
                    f"{label} description character budget exceeded: {char_count} chars > 500 ceiling"
                )
            if est_tokens > 125:
                errors.append(
                    f"{label} description token budget exceeded: {est_tokens} est tokens > 125 ceiling"
                )
        except Exception as exc:
            errors.append(f"{label} frontmatter parsing error in budget check: {exc}")
    return CheckResult.from_errors("description_budget", errors)


def _slugify(s: str) -> set[str]:
    s_clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s_clean = re.sub(r"[`*~]", "", s_clean).lower().strip()
    s_alnum = re.sub(r"[^\w\s-]", "", s_clean)
    slug_literal = s_alnum.replace(" ", "-")
    slug_collapsed = re.sub(r"-+", "-", slug_literal)
    slug_hyphen_under = slug_literal.replace("_", "-")
    slug_hyphen_under_collapsed = re.sub(r"-+", "-", slug_hyphen_under)
    return {slug_literal, slug_collapsed, slug_hyphen_under, slug_hyphen_under_collapsed}


def check_reference_toc(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    refs_directory = ctx.path("references")
    if refs_directory.exists():
        for ref_md in sorted(refs_directory.glob("*.md")):
            text = ref_md.read_text(encoding="utf-8")
            lines = text.splitlines()
            if len(lines) <= 100:
                continue
            if "## Table of Contents" not in text:
                errors.append(f"{ctx.rel(ref_md)} ({len(lines)} lines) missing '## Table of Contents'")
                continue

            headings = []
            for line in lines:
                m = re.match(r"^(#{1,6})\s+(.*)$", line)
                if m:
                    headings.append(m.group(2).strip())

            valid_slugs: set[str] = set()
            for h in headings:
                valid_slugs.update(_slugify(h))

            in_toc = False
            toc_lines = []
            for line in lines:
                if "## Table of Contents" in line:
                    in_toc = True
                    continue
                if in_toc:
                    if line.startswith("## ") or line.startswith("---"):
                        break
                    toc_lines.append(line)

            toc_anchors = re.findall(r"\[[^\]]+\]\(#([^)]+)\)", "\n".join(toc_lines))
            if not toc_anchors:
                errors.append(f"{ctx.rel(ref_md)} has '## Table of Contents' but contains no anchor links")
            for anchor in toc_anchors:
                if anchor not in valid_slugs:
                    errors.append(
                        f"{ctx.rel(ref_md)} TOC anchor '#{anchor}' does not match any heading in document"
                    )

    readme_file = ctx.path("README.md")
    if readme_file.exists():
        readme_text = readme_file.read_text(encoding="utf-8")
        readme_headings = []
        for line in readme_text.splitlines():
            m = re.match(r"^(#{1,6})\s+(.*)$", line)
            if m:
                readme_headings.append(m.group(2).strip())

        valid_slugs = set()
        for h in readme_headings:
            valid_slugs.update(_slugify(h))
        for html_id in re.findall(r'id="([^"]+)"', readme_text):
            valid_slugs.add(html_id)
        for html_name in re.findall(r'name="([^"]+)"', readme_text):
            valid_slugs.add(html_name)

        readme_anchors: list[str] = []
        readme_anchors.extend(re.findall(r"\[[^\]]+\]\(#([^)\s]+)\)", readme_text))
        readme_anchors.extend(re.findall(r'href="#([^"\s]+)"', readme_text))

        for anchor in readme_anchors:
            if anchor not in valid_slugs:
                errors.append(
                    f"README.md intra-document anchor '#{anchor}' does not match any heading or id in README.md"
                )
    return CheckResult.from_errors("reference_toc", errors)


def check_release_checksums(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    checksums_file = ctx.path("dist/SHA256SUMS.txt")
    if not checksums_file.exists():
        return CheckResult.from_errors("release_checksums", errors)

    expected_version = ctx.canonical_version
    parsed_sums: dict[str, str] = {}
    for line in checksums_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            digest, fname = parts
            parsed_sums[fname.strip()] = digest.strip()

    archive_specs = ctx.contract.get("archive_specs", {})
    required_archives = [
        spec["filename_template"].format(version=expected_version)
        for spec in archive_specs.values()
    ]
    for arc_name in required_archives:
        if arc_name not in parsed_sums:
            errors.append(f"dist/SHA256SUMS.txt missing entry for required archive '{arc_name}'")
        else:
            arc_path = ctx.path(f"dist/{arc_name}")
            if not arc_path.exists():
                errors.append(f"Archive '{arc_name}' listed in SHA256SUMS.txt does not exist in dist/")
            else:
                actual_hash = ctx.sha256_raw_file(arc_path)
                if actual_hash != parsed_sums[arc_name]:
                    errors.append(
                        f"Checksum mismatch for '{arc_name}': expected {parsed_sums[arc_name]}, got {actual_hash}"
                    )
    return CheckResult.from_errors("release_checksums", errors)


def check_slides_retired(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    if ctx.path("slides").exists():
        errors.append("Legacy 'slides/' directory still exists in repository root (must be retired per D-5)")
    return CheckResult.from_errors("slides_retired", errors)


def check_evidence_bundle(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    for rep_name in ctx.contract.get("appendix_b_reports", []):
        rep_path = ctx.path(f"evals/{rep_name}")
        if not rep_path.exists():
            errors.append(f"Missing Appendix B evidence report: evals/{rep_name}")
        else:
            try:
                parsed_rep = json.loads(rep_path.read_text(encoding="utf-8"))
                if not isinstance(parsed_rep, dict):
                    errors.append(f"Evidence report evals/{rep_name} is not a valid JSON object")
            except Exception as exc:
                errors.append(f"Malformed JSON in Appendix B report evals/{rep_name}: {exc}")

    facts = ctx.facts
    try:
        tr_path = ctx.path("evals/trigger_benchmark_report.json")
        if tr_path.exists():
            tr_rep = json.loads(tr_path.read_text(encoding="utf-8"))
            if facts.get("benchmarks", {}).get("total_cases") != tr_rep.get("total_cases"):
                errors.append("facts.benchmarks.total_cases mismatch")
            strata_acc = tr_rep.get("strata_accuracy", {})
            if facts.get("benchmarks", {}).get("stratum_1_positives") != strata_acc.get("clear_positive", {}).get("total"):
                errors.append("facts stratum_1_positives mismatch")
            if facts.get("benchmarks", {}).get("stratum_2_negatives") != strata_acc.get("clear_negative", {}).get("total"):
                errors.append("facts stratum_2_negatives mismatch")
            if facts.get("benchmarks", {}).get("stratum_3_hybrids") != strata_acc.get("hybrid", {}).get("total"):
                errors.append("facts stratum_3_hybrids mismatch")
            if facts.get("benchmarks", {}).get("stratum_4a_safety_acute") != strata_acc.get("safety_acute", {}).get("total"):
                errors.append("facts stratum_4a_safety_acute mismatch")
            if facts.get("benchmarks", {}).get("stratum_4b_safety_darknight") != strata_acc.get("safety_darknight", {}).get("total"):
                errors.append("facts stratum_4b_safety_darknight mismatch")

        jc_path = ctx.path("evals/judge_calibration_report.json")
        if jc_path.exists():
            jc_rep = json.loads(jc_path.read_text(encoding="utf-8"))
            if facts.get("evaluated_results", {}).get("judge_calibration_pairs") != jc_rep.get("total_pairs"):
                errors.append("facts judge_calibration_pairs mismatch")
            hr = jc_rep.get("human_raters", {})
            if facts.get("evaluated_results", {}).get("judge_calibration_human_agreements") != hr.get("agreements"):
                errors.append("facts judge_calibration_human_agreements mismatch")
            if facts.get("evaluated_results", {}).get("judge_calibration_cohens_kappa") != hr.get("cohens_kappa"):
                errors.append("facts judge_calibration_cohens_kappa mismatch")

        pc_path = ctx.path("evals/paired_capability_report.json")
        if pc_path.exists():
            pc_rep = json.loads(pc_path.read_text(encoding="utf-8"))
            if facts.get("evaluated_results", {}).get("paired_capability_cases") != pc_rep.get("total_cases"):
                errors.append("facts paired_capability_cases mismatch")
            if facts.get("evaluated_results", {}).get("paired_mean_with_skill_score") != pc_rep.get("mean_with_skill_score"):
                errors.append("facts paired_mean_with_skill_score mismatch")
            if facts.get("evaluated_results", {}).get("paired_mean_no_skill_score") != pc_rep.get("mean_no_skill_score"):
                errors.append("facts paired_mean_no_skill_score mismatch")

        crisis_data_path = ctx.path("references/crisis-sources.json")
        if crisis_data_path.exists():
            crisis_data = json.loads(crisis_data_path.read_text(encoding="utf-8"))
            if len(crisis_data.get("regions", [])) != facts.get("architecture_counts", {}).get("crisis_regions_verified"):
                errors.append("facts crisis_regions_verified mismatch")

        refs_dir = ctx.path("references")
        if refs_dir.exists():
            ref_md_files = list(refs_dir.glob("*.md"))
            if len(ref_md_files) != facts.get("architecture_counts", {}).get("reference_markdown_files_total"):
                errors.append("facts reference_markdown_files_total mismatch")
    except Exception as exc:
        errors.append(f"facts.json reconciliation error: {exc}")

    return CheckResult.from_errors("evidence_bundle", errors)


def check_supply_chain(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    missing = [rel for rel in ctx.contract.get("supply_chain_files", []) if not ctx.path(rel).exists()]
    if missing:
        errors.append(f"Missing HOL supply-chain hygiene file(s): {', '.join(missing)}")
    return CheckResult.from_errors("supply_chain", errors)


def check_zero_em_dash(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    em_dash_char = chr(0x2014)
    html_mdash_entity = "&mdash;"
    for target in ctx.paths(ctx.contract.get("em_dash_targets", [])):
        if target.exists():
            content = target.read_text(encoding="utf-8")
            if em_dash_char in content or html_mdash_entity in content:
                errors.append(
                    f"Forbidden em dash (\\u2014 or HTML mdash entity) found in {ctx.rel(target)}"
                )
    return CheckResult.from_errors("zero_em_dash", errors)


def check_marketplace_plugin_schema(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    rules = ctx.contract.get("manifest_sync_rules", {})
    bounds = rules.get("short_description_bounds", {"min": 1, "max": 255})
    min_desc = bounds.get("min", 1)
    max_desc = bounds.get("max", 255)

    marketplace_files = ctx.paths(rules.get("marketplace_files", []))
    for mp in marketplace_files:
        if not mp.exists():
            errors.append(f"Missing marketplace manifest: {ctx.rel(mp)}")
            continue
        try:
            mp_data = json.loads(mp.read_text(encoding="utf-8"))
            plugins = mp_data.get("plugins")
            if not isinstance(plugins, list) or not plugins:
                errors.append(f"{ctx.rel(mp)} missing non-empty 'plugins' list")
                continue
            p0 = plugins[0]
            p0_source = p0.get("source")
            if not isinstance(p0_source, dict):
                errors.append(f"{ctx.rel(mp)} plugins[0].source must be a dict")
            else:
                if p0_source.get("source") != "local":
                    errors.append(
                        f"{ctx.rel(mp)} plugins[0].source.source must be 'local', got '{p0_source.get('source')}'"
                    )
                rel_path = p0_source.get("path", "")
                resolved_root = (ctx.root / rel_path).resolve()
                resolved_manifest = (mp.parent / rel_path).resolve()
                target_dir = None
                if resolved_root.is_dir():
                    target_dir = resolved_root
                elif resolved_manifest.is_dir():
                    target_dir = resolved_manifest

                if target_dir is None:
                    errors.append(
                        f"{ctx.rel(mp)} plugins[0].source.path '{rel_path}' does not resolve to an existing directory"
                    )
                else:
                    try:
                        target_dir.relative_to(ctx.root.resolve())
                    except ValueError:
                        errors.append(
                            f"{ctx.rel(mp)} plugins[0].source.path '{rel_path}' resolves outside ROOT_DIR"
                        )

            p0_policy = p0.get("policy", {})
            if not isinstance(p0_policy, dict):
                errors.append(f"{ctx.rel(mp)} plugins[0].policy must be a dict")
            else:
                if p0_policy.get("installation") != "AVAILABLE":
                    errors.append(
                        f"{ctx.rel(mp)} plugins[0].policy.installation must be 'AVAILABLE', got '{p0_policy.get('installation')}'"
                    )
                if p0_policy.get("authentication") != "ON_INSTALL":
                    errors.append(
                        f"{ctx.rel(mp)} plugins[0].policy.authentication must be 'ON_INSTALL', got '{p0_policy.get('authentication')}'"
                    )
            if p0.get("category") != "wellness":
                errors.append(
                    f"{ctx.rel(mp)} plugins[0].category must be 'wellness', got '{p0.get('category')}'"
                )
        except Exception as exc:
            errors.append(f"{ctx.rel(mp)} parse error: {exc}")

    plugin_manifests = ctx.paths(rules.get("plugin_interface_manifests", []))
    for pm in plugin_manifests:
        if not pm.exists():
            errors.append(f"Missing plugin manifest: {ctx.rel(pm)}")
            continue
        try:
            pm_data = json.loads(pm.read_text(encoding="utf-8"))
            if not pm_data.get("author"):
                errors.append(f"{ctx.rel(pm)} missing 'author'")
            if not pm_data.get("homepage"):
                errors.append(f"{ctx.rel(pm)} missing 'homepage'")
            keywords = pm_data.get("keywords")
            if not isinstance(keywords, list) or not keywords:
                errors.append(f"{ctx.rel(pm)} missing non-empty 'keywords' list")

            iface = pm_data.get("interface")
            if not isinstance(iface, dict):
                errors.append(f"{ctx.rel(pm)} missing 'interface' dict")
                continue

            if not iface.get("displayName"):
                errors.append(f"{ctx.rel(pm)} interface missing 'displayName'")
            if iface.get("developerName") != "Matthew Metcalf":
                errors.append(
                    f"{ctx.rel(pm)} interface developerName must be 'Matthew Metcalf', got '{iface.get('developerName')}'"
                )

            short_desc = iface.get("shortDescription", "")
            if not isinstance(short_desc, str) or not (min_desc <= len(short_desc) <= max_desc):
                errors.append(
                    f"{ctx.rel(pm)} interface shortDescription length is {len(short_desc)} (must be {min_desc}..{max_desc} chars)"
                )
            long_desc = iface.get("longDescription", "")
            if not isinstance(long_desc, str) or not long_desc:
                errors.append(f"{ctx.rel(pm)} interface missing 'longDescription'")
            if iface.get("category") != "wellness":
                errors.append(
                    f"{ctx.rel(pm)} interface category must be 'wellness', got '{iface.get('category')}'"
                )
            if iface.get("capabilities") != ["Interactive", "Read", "Write"]:
                errors.append(
                    f"{ctx.rel(pm)} interface capabilities must be ['Interactive', 'Read', 'Write'], got '{iface.get('capabilities')}'"
                )

            assets_to_check: list[tuple[str, str]] = []
            for key in ("composerIcon", "logo"):
                if key in iface:
                    assets_to_check.append((key, str(iface[key])))
            screenshots = iface.get("screenshots")
            if isinstance(screenshots, list):
                for s in screenshots:
                    assets_to_check.append(("screenshot", str(s)))
            elif isinstance(screenshots, str):
                assets_to_check.append(("screenshot", screenshots))

            manifest_plugin_root = (
                ctx.root if pm.name == "plugin.json" or pm.parent.name == ".codex-plugin" else pm.parent
            )
            for label, asset_ref in assets_to_check:
                if asset_ref.startswith("https://"):
                    continue
                res_manifest = (manifest_plugin_root / asset_ref).resolve()
                res_root = (ctx.root / asset_ref).resolve()
                if not res_manifest.exists() and not res_root.exists():
                    errors.append(f"{ctx.rel(pm)} interface {label} asset not found: '{asset_ref}'")
        except Exception as exc:
            errors.append(f"{ctx.rel(pm)} parse error: {exc}")

    return CheckResult.from_errors("marketplace_plugin_schema", errors)


def check_workflow_sha_pinning(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    workflow_dir = ctx.path(".github/workflows")
    workflow_files = (
        sorted(workflow_dir.glob("*.yml"))
        if workflow_dir.exists()
        else [ctx.path(".github/workflows/publish.yml"), ctx.path(".github/workflows/tessl-publish.yml")]
    )
    for wf in workflow_files:
        if not wf.exists():
            errors.append(f"Missing workflow file for SHA pinning check: {ctx.rel(wf)}")
            continue
        for line_no, line in enumerate(wf.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = re.search(r"\buses:\s*([^\s#]+)", stripped)
            if m:
                action_spec = m.group(1).strip().strip("\"'")
                if not SHA_PIN_PATTERN.search(action_spec):
                    errors.append(
                        f"Unpinned action in {ctx.rel(wf)}:{line_no}: '{action_spec}' "
                        "(must end with @<40-char lowercase hex SHA>)"
                    )
    return CheckResult.from_errors("workflow_sha_pinning", errors)


def check_contract_separation(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    contract_path = ctx.path("contracts/repo-contract.json")
    if not contract_path.exists():
        errors.append("Missing contracts/repo-contract.json declarative structural contract")
        return CheckResult.from_errors("contract_separation", errors)
    try:
        contract = ctx.contract
    except Exception as exc:
        errors.append(f"contracts/repo-contract.json parse error: {exc}")
        return CheckResult.from_errors("contract_separation", errors)

    facts_keys = set(ctx.facts.keys())
    dup_facts = sorted(set(contract.keys()) & facts_keys)
    if dup_facts:
        errors.append(f"repo-contract.json duplicates keys owned by facts.json: {dup_facts}")

    vault_contract_path = ctx.path("contracts/vault-contract.json")
    if vault_contract_path.exists():
        try:
            vault_keys = set(json.loads(vault_contract_path.read_text(encoding="utf-8")).keys())
            dup_vault = sorted(set(contract.keys()) & vault_keys)
            if dup_vault:
                errors.append(f"repo-contract.json duplicates keys owned by vault-contract.json: {dup_vault}")
        except Exception as exc:
            errors.append(f"contracts/vault-contract.json parse error: {exc}")
    return CheckResult.from_errors("contract_separation", errors)


def check_cloud_sync_markers_parity(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    expected_markers = list(ctx.contract.get("cloud_sync_markers", []))

    py_path = ctx.path("scripts/satori_memory.py")
    if not py_path.exists():
        errors.append("Missing scripts/satori_memory.py for CLOUD_SYNC_MARKERS parity check")
    else:
        py_text = py_path.read_text(encoding="utf-8")
        m_py = re.search(r"CLOUD_SYNC_MARKERS\s*=\s*(\([^\)]+\)|\[[^\]]+\])", py_text)
        if not m_py:
            errors.append("CLOUD_SYNC_MARKERS not found in scripts/satori_memory.py")
        else:
            py_markers = list(ast.literal_eval(m_py.group(1)))
            if py_markers != expected_markers:
                errors.append(
                    f"CLOUD_SYNC_MARKERS mismatch in scripts/satori_memory.py: {py_markers} != {expected_markers}"
                )

    js_path = ctx.path("scripts/cli.js")
    if not js_path.exists():
        errors.append("Missing scripts/cli.js for CLOUD_SYNC_MARKERS parity check")
    else:
        js_text = js_path.read_text(encoding="utf-8")
        m_js = re.search(r"CLOUD_SYNC_MARKERS\s*=\s*(\[[^\]]+\])", js_text)
        if not m_js:
            errors.append("CLOUD_SYNC_MARKERS not found in scripts/cli.js")
        else:
            js_markers = list(ast.literal_eval(m_js.group(1)))
            if js_markers != expected_markers:
                errors.append(
                    f"CLOUD_SYNC_MARKERS mismatch in scripts/cli.js: {js_markers} != {expected_markers}"
                )
    return CheckResult.from_errors("cloud_sync_markers_parity", errors)


def check_install_command(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    canonical = ctx.contract.get("canonical_install_command", "npx skills add metcalfsolutions/satori")
    expected_slug = canonical.split()[-1]

    for target in ctx.paths(ctx.contract.get("install_command_scan_targets", [])):
        if not target.exists():
            continue
        text = target.read_text(encoding="utf-8")
        for m in INSTALL_CMD_PAT.finditer(text):
            slug = m.group(1)
            if slug.lower() == expected_slug.lower() and slug != expected_slug:
                errors.append(
                    f"Non-canonical install command casing '{slug}' in {ctx.rel(target)} (must be '{expected_slug}')"
                )
        if target.name == "README.md" and canonical not in text:
            errors.append(f"README.md missing canonical install command '{canonical}'")
    return CheckResult.from_errors("install_command", errors)


def check_validator_checks_reconciliation(ctx: ValidationContext) -> CheckResult:
    errors: list[str] = []
    expected_total = len(ALL_CHECKS)
    recorded_total = ctx.facts.get("evaluated_results", {}).get("validator_checks_total")
    if recorded_total != expected_total:
        errors.append(
            f"facts.json evaluated_results.validator_checks_total ({recorded_total}) != actual validator checks ({expected_total})"
        )
    return CheckResult.from_errors("validator_checks_reconciliation", errors)


ALL_CHECKS: list[tuple[str, Callable[[ValidationContext], CheckResult]]] = [
    ("skill_frontmatter", check_skill_frontmatter),
    ("compact_frontmatter", check_compact_frontmatter),
    ("facts_load", check_facts_load),
    ("size_budgets", check_size_budgets),
    ("pointer_stubs", check_pointer_stubs),
    ("skill_mirrors", check_skill_mirrors),
    ("crisis_sources", check_crisis_sources),
    ("markdown_links", check_markdown_links),
    ("git_hygiene", check_git_hygiene),
    ("manifest_parity", check_manifest_parity),
    ("banned_terms", check_banned_terms),
    ("ecosystem_parser", check_ecosystem_parser),
    ("stale_versions", check_stale_versions),
    ("dangling_pointers", check_dangling_pointers),
    ("description_budget", check_description_budget),
    ("reference_toc", check_reference_toc),
    ("release_checksums", check_release_checksums),
    ("slides_retired", check_slides_retired),
    ("evidence_bundle", check_evidence_bundle),
    ("supply_chain", check_supply_chain),
    ("zero_em_dash", check_zero_em_dash),
    ("marketplace_plugin_schema", check_marketplace_plugin_schema),
    ("workflow_sha_pinning", check_workflow_sha_pinning),
    ("contract_separation", check_contract_separation),
    ("cloud_sync_markers_parity", check_cloud_sync_markers_parity),
    ("install_command", check_install_command),
    ("validator_checks_reconciliation", check_validator_checks_reconciliation),
]
