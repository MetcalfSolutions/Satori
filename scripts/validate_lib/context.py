"""Injectable validation context and structured check result."""

from __future__ import annotations

import datetime as dt
import hashlib
import pathlib
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable

from validate_lib.contract import load_json, load_repo_contract


@dataclass
class CheckResult:
    """Outcome of a single composable validation check."""

    id: str
    passed: bool
    errors: list[str] = field(default_factory=list)

    @classmethod
    def from_errors(cls, check_id: str, errors: list[str]) -> CheckResult:
        return cls(id=check_id, passed=len(errors) == 0, errors=errors)


def _default_run_subprocess(
    cmd: list[str],
    *,
    cwd: pathlib.Path,
    capture_output: bool = True,
    text: bool = True,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=capture_output,
        text=text,
        timeout=timeout,
    )


@dataclass
class ValidationContext:
    """Injectable environment for pure repository validation checks."""

    root: pathlib.Path
    today: dt.date = field(default_factory=dt.date.today)
    run_subprocess: Callable[..., subprocess.CompletedProcess[Any]] = _default_run_subprocess
    _contract_cache: dict[str, Any] | None = field(default=None, init=False, repr=False)
    _facts_cache: dict[str, Any] | None = field(default=None, init=False, repr=False)
    _package_cache: dict[str, Any] | None = field(default=None, init=False, repr=False)

    @property
    def contract(self) -> dict[str, Any]:
        if self._contract_cache is None:
            self._contract_cache = load_repo_contract(self.root)
        return self._contract_cache

    @property
    def facts(self) -> dict[str, Any]:
        if self._facts_cache is None:
            facts_path = self.root / "facts.json"
            self._facts_cache = load_json(facts_path) if facts_path.exists() else {}
        return self._facts_cache

    @property
    def package(self) -> dict[str, Any]:
        if self._package_cache is None:
            pkg_path = self.root / "package.json"
            self._package_cache = load_json(pkg_path) if pkg_path.exists() else {}
        return self._package_cache

    @property
    def canonical_version(self) -> str:
        ver = self.package.get("version") or self.facts.get("version") or "0.0.0"
        return str(ver)

    def path(self, rel: str) -> pathlib.Path:
        return self.root / rel

    def paths(self, rels: list[str]) -> list[pathlib.Path]:
        return [self.root / rel for rel in rels]

    def rel(self, path: pathlib.Path) -> str:
        try:
            return str(path.resolve().relative_to(self.root.resolve()))
        except ValueError:
            return str(path)

    def sha256_file(self, path: pathlib.Path) -> str:
        return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()

    def sha256_raw_file(self, path: pathlib.Path) -> str:
        """Hash raw file bytes without newline normalization (for binary release archives)."""
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def is_gitignored(self, path: pathlib.Path) -> bool:
        """Return True if *path* is gitignored local state."""
        try:
            rel = self.rel(path)
            res = self.run_subprocess(
                ["git", "check-ignore", "-q", rel],
                cwd=self.root,
                capture_output=True,
                text=True,
            )
            return res.returncode == 0
        except Exception:
            return False
