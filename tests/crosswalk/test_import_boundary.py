"""D8: ``rgis_mcp.crosswalk`` imports only the stdlib, pydantic and its own modules.

It moves to an ``rgis-crosswalk`` package in rgis-stac (v0.4), so it must not reach into
the rest of rgis-mcp (not even ``rgis_mcp.sanitize``: callers pass ``clean``).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import rgis_mcp.crosswalk

PACKAGE = Path(rgis_mcp.crosswalk.__file__).resolve().parent
THIRD_PARTY_ALLOWED = frozenset({"pydantic", "pydantic_core", "typing_extensions"})


def _modules() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def _violations(tree: ast.AST) -> list[str]:
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                # Relative imports must stay inside the package (crosswalk has no subpackages).
                if node.level > 1:
                    bad.append(f"relative import level {node.level}")
                continue
            names = [node.module or ""]
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "__import__":
            bad.append("__import__ call")
            continue
        else:
            continue
        for name in names:
            top = name.split(".")[0]
            if name == "rgis_mcp.crosswalk" or name.startswith("rgis_mcp.crosswalk."):
                continue
            if top in sys.stdlib_module_names or top in THIRD_PARTY_ALLOWED:
                continue
            bad.append(name)
    return bad


def test_crosswalk_has_modules() -> None:
    names = {p.name for p in _modules()}
    assert {"__init__.py", "stac.py", "citation.py"} <= names


def test_crosswalk_imports_are_pure() -> None:
    problems = {
        str(path.relative_to(PACKAGE)): v
        for path in _modules()
        if (v := _violations(ast.parse(path.read_text("utf-8"), filename=str(path))))
    }
    assert not problems, problems


def test_checker_catches_violations() -> None:
    source = (
        "import httpx\n"
        "from rgis_mcp.sanitize import sanitize\n"
        "from rgis_mcp import crosswalk\n"
        "from .. import server\n"
        "import importlib, json\n"
        "from rgis_mcp.crosswalk.stac import to_item\n"
        "__import__('os')\n"
    )
    found = _violations(ast.parse(source))
    assert found == [
        "httpx",
        "rgis_mcp.sanitize",
        "rgis_mcp",
        "relative import level 2",
        "__import__ call",
    ]
