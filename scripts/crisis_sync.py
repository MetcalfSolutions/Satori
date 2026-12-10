#!/usr/bin/env python3
"""Single-source deterministic inline crisis helpline renderer & parity checker.

Reads ``references/crisis-sources.json`` and renders marker-delimited compact
and full helpline blocks into target Markdown files:
- ``<!-- crisis:compact:start -->`` ... ``<!-- crisis:compact:end -->``
- ``<!-- crisis:full:start -->`` ... ``<!-- crisis:full:end -->``
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent

COMPACT_START = "<!-- crisis:compact:start -->"
COMPACT_END = "<!-- crisis:compact:end -->"
FULL_START = "<!-- crisis:full:start -->"
FULL_END = "<!-- crisis:full:end -->"

DEFAULT_TARGETS = (
    "SKILL.md",
    "compact/SKILL.md",
    "references/clinical-spine.md",
    "references/core-compact.md",
)

_MARKER_START_RE = re.compile(r"^(?P<indent>[ \t]*)<!-- crisis:(?P<kind>compact|full):start -->$")
_MARKER_END_RE = re.compile(r"^(?P<indent>[ \t]*)<!-- crisis:(?P<kind>compact|full):end -->$")


def load_crisis_manifest(root: pathlib.Path) -> dict[str, Any]:
    """Load and parse ``references/crisis-sources.json`` relative to *root*."""
    manifest_path = root / "references" / "crisis-sources.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing crisis manifest: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {manifest_path}")
    return data


def load_crisis_targets(root: pathlib.Path) -> list[str]:
    """Load ``crisis_doc_targets`` from ``contracts/repo-contract.json`` or defaults."""
    contract_path = root / "contracts" / "repo-contract.json"
    if contract_path.exists():
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
        targets = contract.get("crisis_doc_targets")
        if isinstance(targets, list) and targets:
            return [str(t) for t in targets]
    return list(DEFAULT_TARGETS)


def render_compact_block(manifest: dict[str, Any], indent: str = "") -> str:
    """Render the compact inline helpline list from *manifest*."""
    lines: list[str] = []
    for region in manifest.get("regions", []):
        reg_id = str(region.get("id", "")).strip()
        if not reg_id:
            continue
        emergency = str(region.get("emergency", "")).strip()
        call_nums = [f"**{c['number']}**" for c in region.get("callLines", []) if c.get("number")]
        text_parts = [
            str(t.get("instruction") or f"Text **{t['number']}**")
            for t in region.get("textLines", [])
            if t.get("instruction") or t.get("number")
        ]
        dirs = [f"`{d}`" for d in region.get("directories", []) if d]

        segments: list[str] = []
        if call_nums:
            segments.append("Call " + ", ".join(call_nums))
        if text_parts:
            segments.append(", ".join(text_parts))
        if dirs:
            segments.append(", ".join(dirs))
        body = "; ".join(segments)

        if emergency and emergency != "Local Emergency Services":
            lines.append(f"{indent}- **{reg_id}** (`{emergency}`): {body}.")
        else:
            lines.append(f"{indent}- **{reg_id}**: {body}.")
    return "\n".join(lines)


def render_full_block(manifest: dict[str, Any], indent: str = "") -> str:
    """Render the full regional helpline list from *manifest*."""
    lines: list[str] = []
    for region in manifest.get("regions", []):
        reg_id = str(region.get("id", "")).strip()
        name = str(region.get("name") or reg_id).strip()
        if not name:
            continue
        emergency = str(region.get("emergency", "")).strip()

        call_parts: list[str] = []
        for c in region.get("callLines", []):
            num = c.get("number")
            if not num:
                continue
            cname = c.get("name", "")
            avail = c.get("availability", "")
            if cname and avail:
                call_parts.append(f"**{num}** ({cname}, {avail})")
            elif cname:
                call_parts.append(f"**{num}** ({cname})")
            else:
                call_parts.append(f"**{num}**")

        text_parts: list[str] = []
        for t in region.get("textLines", []):
            instr = t.get("instruction") or (f"Text **{t['number']}**" if t.get("number") else "")
            if not instr:
                continue
            tname = t.get("name", "")
            text_parts.append(f"{instr} ({tname})" if tname else str(instr))

        dirs = [f"`{d}`" for d in region.get("directories", []) if d]

        segments: list[str] = []
        if call_parts:
            segments.append("Call " + ", ".join(call_parts))
        if text_parts:
            segments.append("; ".join(text_parts))
        if dirs:
            segments.append("Find support at " + " or ".join(dirs))
        body = "; ".join(segments)

        if emergency and emergency != "Local Emergency Services":
            lines.append(f"{indent}- **{name}** (Emergency `{emergency}`): {body}.")
        else:
            lines.append(f"{indent}- **{name}**: {body}.")
    return "\n".join(lines)


def render_target_text(text: str, manifest: dict[str, Any], rel_path: str = "<target>") -> str:
    """Return *text* with all crisis marker blocks rendered from *manifest*."""
    normalized = text.replace("\r\n", "\n")
    lines = normalized.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    markers_found = 0

    while i < len(lines):
        raw_line = lines[i]
        stripped_nl = raw_line.rstrip("\n")
        start_match = _MARKER_START_RE.match(stripped_nl)
        if not start_match:
            end_orphan = _MARKER_END_RE.match(stripped_nl)
            if end_orphan:
                raise ValueError(f"Unmatched crisis end marker in {rel_path} at line {i + 1}")
            out.append(raw_line)
            i += 1
            continue

        kind = start_match.group("kind")
        indent = start_match.group("indent")
        out.append(raw_line)
        i += 1

        end_idx: int | None = None
        while i < len(lines):
            candidate = lines[i].rstrip("\n")
            if _MARKER_START_RE.match(candidate):
                raise ValueError(f"Nested crisis start marker in {rel_path} at line {i + 1}")
            end_match = _MARKER_END_RE.match(candidate)
            if end_match:
                if end_match.group("kind") != kind:
                    raise ValueError(
                        f"Mismatched crisis end marker in {rel_path} at line {i + 1}: "
                        f"expected '{kind}', found '{end_match.group('kind')}'"
                    )
                end_idx = i
                break
            i += 1

        if end_idx is None:
            raise ValueError(f"Unclosed crisis:{kind}:start marker in {rel_path}")

        rendered = (
            render_compact_block(manifest, indent=indent)
            if kind == "compact"
            else render_full_block(manifest, indent=indent)
        )
        if rendered:
            out.append(rendered + "\n")
        out.append(lines[end_idx])
        markers_found += 1
        i = end_idx + 1

    if markers_found == 0:
        raise ValueError(
            f"Missing crisis marker block (<!-- crisis:compact|full:start|end -->) in {rel_path}"
        )
    return "".join(out)


def sync_crisis_targets(
    root: pathlib.Path,
    *,
    write: bool = True,
    targets: list[str] | None = None,
) -> list[str]:
    """Render crisis blocks into all targets and return list of changed relative paths."""
    manifest = load_crisis_manifest(root)
    rel_targets = targets if targets is not None else load_crisis_targets(root)
    changed: list[str] = []

    for rel in rel_targets:
        target_path = root / rel
        if not target_path.exists():
            raise FileNotFoundError(f"Missing crisis doc target: {rel}")
        original = target_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        updated = render_target_text(original, manifest, rel_path=rel)
        if updated != original:
            if write:
                target_path.write_text(updated, encoding="utf-8")
            changed.append(rel)

    return changed


def check_crisis_parity(
    root: pathlib.Path,
    targets: list[str] | None = None,
) -> list[str]:
    """Return a list of exact-parity errors across all crisis doc targets."""
    errors: list[str] = []
    try:
        manifest = load_crisis_manifest(root)
    except Exception as exc:
        return [f"Cannot verify crisis parity: {exc}"]

    rel_targets = targets if targets is not None else load_crisis_targets(root)
    for rel in rel_targets:
        target_path = root / rel
        if not target_path.exists():
            errors.append(f"Missing crisis doc target for parity check: {rel}")
            continue
        actual = target_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        try:
            expected = render_target_text(actual, manifest, rel_path=rel)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if actual != expected:
            errors.append(
                f"Crisis helpline exact-parity drift in {rel} vs references/crisis-sources.json "
                "(run `python3 scripts/build_release.py --sync`)"
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync or verify inline crisis helpline blocks.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sync", action="store_true", help="Render crisis blocks into target docs")
    mode.add_argument("--check", action="store_true", help="Verify exact parity without modifying files")
    parser.add_argument("--root", type=pathlib.Path, default=ROOT_DIR, help="Repository root path")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if args.sync:
        try:
            changed = sync_crisis_targets(root, write=True)
        except Exception as exc:
            print(json.dumps({"status": "FAILED", "error": str(exc)}, indent=2), file=sys.stderr)
            return 1
        print(json.dumps({"status": "SYNCED", "changed": changed}, indent=2))
        return 0

    errors = check_crisis_parity(root)
    payload = {"status": "FAILED" if errors else "PASSED", "errors": errors}
    print(json.dumps(payload, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
