# tests/test_architecture.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""AST-enforced architectural invariants for the 8-layer unidirectional DAG."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "yquant"
REPO_ROOT = Path(__file__).resolve().parents[1]

# Strict downward-only internal package dependencies per layer.
_ALLOWED_DEPS = {
    "core": {"core"},
    "profiles": {"core", "profiles"},
    "data": {"core", "data"},
    "risk": {"core", "profiles", "risk"},
    "strategy": {"core", "profiles", "data", "strategy"},
    "engine": {"core", "profiles", "data", "risk", "strategy", "engine"},
    "execution": {"core", "profiles", "data", "risk", "strategy", "execution"},
    "interfaces": {
        "core",
        "profiles",
        "data",
        "risk",
        "strategy",
        "engine",
        "execution",
        "interfaces",
    },
}

_FORBIDDEN_STRATEGY_EXTERNAL = {"httpx", "requests", "urllib", "yquoter"}


def _collect_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
    return imports


def test_layered_dag_boundaries():
    """Verify every one of the 8 Python layers exists and respects downward-only imports."""
    for layer, allowed_layers in _ALLOWED_DEPS.items():
        layer_dir = SRC_ROOT / layer
        assert layer_dir.is_dir(), f"Expected layer directory missing: {layer_dir}"
        for py_file in layer_dir.rglob("*.py"):
            for mod in _collect_imports(py_file):
                if not mod.startswith("yquant"):
                    continue
                parts = mod.split(".")
                if len(parts) < 2:
                    continue
                target_layer = parts[1]
                if target_layer in _ALLOWED_DEPS:
                    assert target_layer in allowed_layers, (
                        f"DAG violation: {py_file.relative_to(SRC_ROOT)} imports '{mod}' "
                        f"(layer '{layer}' may only depend on {sorted(allowed_layers)})"
                    )


def test_bundled_skill_matches_repo_root_skill_byte_for_byte():
    """Repo-root skills/yquant/ and package-bundled copy must never drift."""
    root_skill = REPO_ROOT / "skills" / "yquant"
    pkg_skill = SRC_ROOT / "interfaces" / "skills" / "yquant"
    assert root_skill.is_dir() and pkg_skill.is_dir()

    root_files = sorted(p.relative_to(root_skill) for p in root_skill.rglob("*") if p.is_file())
    pkg_files = sorted(p.relative_to(pkg_skill) for p in pkg_skill.rglob("*") if p.is_file())
    assert root_files == pkg_files
    for rel in root_files:
        assert (root_skill / rel).read_bytes() == (pkg_skill / rel).read_bytes(), (
            f"Skill parity drift detected in {rel}"
        )


def test_only_data_layer_wraps_yquoter_directly():
    """Only data/ (and interfaces/ status checks) may import yquoter."""
    for layer_dir in SRC_ROOT.iterdir():
        if not layer_dir.is_dir() or layer_dir.name in {"data", "interfaces", "__pycache__"}:
            continue
        for py_file in layer_dir.rglob("*.py"):
            for mod in _collect_imports(py_file):
                assert not mod.startswith("yquoter"), (
                    f"Layer '{layer_dir.name}' ({py_file.relative_to(SRC_ROOT)}) must not "
                    f"import yquoter directly: '{mod}'"
                )


def test_builtin_strategies_have_no_network_imports():
    """Built-in strategies must rely solely on PIT StrategyContext, never direct network I/O."""
    builtins_dir = SRC_ROOT / "strategy" / "builtins"
    if not builtins_dir.is_dir():
        return
    for py_file in builtins_dir.rglob("*.py"):
        for mod in _collect_imports(py_file):
            top = mod.split(".")[0]
            assert top not in _FORBIDDEN_STRATEGY_EXTERNAL, (
                f"PIT isolation violation in {py_file.relative_to(SRC_ROOT)}: imports '{mod}'"
            )


def test_import_yquant_has_no_cwd_side_effects(tmp_path):
    """Bare ``import yquant`` must not create files or directories in cwd."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_ROOT.parent)
    result = subprocess.run(
        [sys.executable, "-c", "import yquant; print(yquant.__version__)"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() != ""
    assert list(tmp_path.iterdir()) == [], f"Unexpected cwd side effects: {list(tmp_path.iterdir())}"
