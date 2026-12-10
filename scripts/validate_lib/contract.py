"""Loaders for declarative repository contracts and JSON metadata."""

from __future__ import annotations

import json
import pathlib
from typing import Any


def load_json(path: pathlib.Path) -> dict[str, Any]:
    """Load and parse a JSON object from *path*."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def load_repo_contract(root: pathlib.Path) -> dict[str, Any]:
    """Load ``contracts/repo-contract.json`` relative to *root*."""
    return load_json(root / "contracts" / "repo-contract.json")
