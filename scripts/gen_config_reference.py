#!/usr/bin/env python3
"""Render the settings table in docs/getting-started/configuration.md.

Walks ``rgis_mcp.config.Config`` and writes one row per setting (YAML path, environment
variable ``RGIS_MCP_<SECTION>__<FIELD>``, type, default and description) between the
``BEGIN GENERATED CONFIG`` and ``END GENERATED CONFIG`` markers. Nested sections such as
``cache.ttl_s`` recurse (``cache.ttl_s.search`` / ``RGIS_MCP_CACHE__TTL_S__SEARCH``).
Deterministic: no timestamps inside the block.

Adapted from idss-mesa/ameriflux-mcp ``scripts/gen_config_reference.py`` (MIT; see NOTICE),
without its identity and profile branches. Needs only the standard library and the
rgis_mcp package.

Usage: python scripts/gen_config_reference.py [--check]
"""

from __future__ import annotations

import argparse
import sys
import types
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "docs" / "getting-started" / "configuration.md"
BEGIN = "<!-- BEGIN GENERATED CONFIG (scripts/gen_config_reference.py; do not edit) -->"
END = "<!-- END GENERATED CONFIG -->"
sys.path.insert(0, str(ROOT / "src"))

from pydantic import BaseModel  # noqa: E402

from rgis_mcp.config import ENV_DELIM, ENV_PREFIX, Config  # noqa: E402


def _type_name(annotation: Any) -> str:
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        return " \\| ".join(_type_name(a) for a in get_args(annotation))
    if origin is Literal:
        return " \\| ".join(f"`{a}`" for a in get_args(annotation))
    if origin is list:
        return f"list[{_type_name(get_args(annotation)[0])}]"
    if origin is dict:
        key, value = get_args(annotation)
        return f"map[{_type_name(key)}, {_type_name(value)}]"
    if annotation is type(None):
        return "null"
    return str(getattr(annotation, "__name__", annotation))


def _default(field: Any) -> str:
    value = field.default_factory() if field.default_factory is not None else field.default
    if value is None:
        return "unset"
    if isinstance(value, bool):
        return "`true`" if value else "`false`"
    if isinstance(value, list):
        return "`[" + ", ".join(str(v) for v in value) + "]`"
    return f"`{value}`"


def _submodel(annotation: Any) -> type[BaseModel] | None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def rows(model: type[BaseModel], path: tuple[str, ...] = ()) -> list[str]:
    """One table row per leaf setting, depth first in declaration order."""
    out: list[str] = []
    for name, field in model.model_fields.items():
        sub = _submodel(field.annotation)
        if sub is not None:
            out.extend(rows(sub, (*path, name)))
            continue
        dotted = ".".join((*path, name))
        env = ENV_PREFIX + ENV_DELIM.join(p.upper() for p in (*path, name))
        desc = " ".join((field.description or "").replace("|", "\\|").split())
        out.append(
            f"| `{dotted}` | `{env}` | {_type_name(field.annotation)} | {_default(field)} "
            f"| {desc} |"
        )
    return out


def render() -> str:
    """The generated block, markers included."""
    header = (
        "| Setting (YAML path) | Environment variable | Type | Default | Description |\n"
        "| --- | --- | --- | --- | --- |"
    )
    body = rows(Config)
    count = f"{len(body)} settings, generated from `src/rgis_mcp/config.py`."
    return f"{BEGIN}\n\n{count}\n\n{header}\n" + "\n".join(body) + f"\n\n{END}"


def updated(text: str) -> str:
    """``text`` with the block between the markers replaced by :func:`render`."""
    start, end = text.find(BEGIN), text.find(END)
    if start < 0 or end < start:
        raise ValueError(f"markers missing in {TARGET.relative_to(ROOT)}")
    return text[:start] + render() + text[end + len(END) :]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the table is stale")
    args = parser.parse_args(argv)
    text = TARGET.read_text(encoding="utf-8")
    try:
        new = updated(text)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.check:
        if new != text:
            print(
                "the configuration table is out of date; run: "
                "uv run python scripts/gen_config_reference.py"
            )
            return 1
        print("the configuration table is up to date")
        return 0
    TARGET.write_text(new, encoding="utf-8")
    print(f"wrote the configuration table ({len(rows(Config))} settings)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
