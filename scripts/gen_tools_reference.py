#!/usr/bin/env python3
"""Render docs/tools/reference.md from the tool registry (offline, no network).

Every registered tool (raster tools included, whether or not ``raster.enabled`` is set)
gets a section: title, description, surface, transports, annotations, upstream
endpoints, an input table built from the pydantic validation schema (by alias: the names
clients send) and a table of result fields from the serialization schema, without the
common envelope. Tools are sorted by name, so the output is deterministic.

``generated.at`` is kept from the existing file while the body is unchanged, so the drift
check is stable; when the body changes it becomes today's date (UTC midnight) unless
``--generated-at`` is given.

Adapted from idss-mesa/ameriflux-mcp ``scripts/gen_tools_reference.py`` (MIT; see NOTICE).
Needs only the standard library and the rgis_mcp package.

Usage: python scripts/gen_tools_reference.py [--check] [--generated-at ISO]
"""

from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "docs" / "tools" / "reference.md"
sys.path.insert(0, str(ROOT / "src"))

from rgis_mcp import tools as _tools  # noqa: E402,F401  (registration side effects)
from rgis_mcp.registry import ToolSpec, get_registered_tools  # noqa: E402

#: The family page that describes each tool surface (relative to docs/tools/).
FAMILY_PAGES: dict[str, str] = {
    "core": "resources-and-prompts.md",
    "places": "places.md",
    "discovery": "discovery.md",
    "metadata": "datasets.md",
    "maps": "maps.md",
    "features": "features.md",
    "raster": "roadmap.md",
}
#: Result fields every tool shares; described once in the intro.
ENVELOPE = frozenset({"resolved", "notes", "nextSteps", "source"})


def _ref_name(schema: dict[str, Any]) -> str | None:
    ref = schema.get("$ref")
    return ref.rsplit("/", 1)[-1] if isinstance(ref, str) else None


def _type(schema: dict[str, Any], defs: dict[str, Any]) -> str:
    if "$ref" in schema:
        name = _ref_name(schema) or "object"
        target = defs.get(name, {})
        if "enum" in target:
            return " \\| ".join(f"`{v}`" for v in target["enum"])
        return name
    if "anyOf" in schema:
        parts = [_type(s, defs) for s in schema["anyOf"] if s.get("type") != "null"]
        nullable = any(s.get("type") == "null" for s in schema["anyOf"])
        return " \\| ".join(parts) + (" \\| null" if nullable else "")
    if "enum" in schema:
        return " \\| ".join(f"`{v}`" for v in schema["enum"])
    if "const" in schema:
        return f"`{schema['const']}`"
    kind = schema.get("type")
    if kind == "array":
        items = schema.get("items")
        if isinstance(items, dict):
            return f"array of {_type(items, defs)}"
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list):
            return "[" + ", ".join(_type(s, defs) for s in prefix) + "]"
        return "array"
    if (
        kind == "object"
        and "additionalProperties" in schema
        and isinstance(schema["additionalProperties"], dict)
    ):
        return f"object of {_type(schema['additionalProperties'], defs)}"
    return str(kind or "any")


def _constraints(schema: dict[str, Any]) -> str:
    target = schema
    if "anyOf" in schema:
        non_null = [s for s in schema["anyOf"] if s.get("type") != "null"]
        target = non_null[0] if len(non_null) == 1 else schema
    bits = []
    for key, label in (
        ("minimum", ">="),
        ("exclusiveMinimum", ">"),
        ("maximum", "<="),
        ("exclusiveMaximum", "<"),
        ("minLength", "min length"),
        ("maxLength", "max length"),
        ("minItems", "min items"),
        ("maxItems", "max items"),
    ):
        if key in target:
            bits.append(f"{label} {target[key]}")
    if "pattern" in target:
        bits.append(f"pattern `{target['pattern']}`")
    return "; ".join(bits)


def _cell(text: Any) -> str:
    return " ".join(str(text).replace("|", "\\|").split())


def _default(schema: dict[str, Any]) -> str:
    if "default" not in schema:
        return ""
    value = schema["default"]
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'`"{value}"`'
    return f"`{value}`"


def _transports(spec: ToolSpec) -> str:
    return ", ".join(sorted(spec.transports))


def _default_state(spec: ToolSpec) -> str:
    if spec.needs_raster:
        return "off (`raster.enabled`), stdio only"
    if spec.transports == frozenset({"stdio"}):
        return "on, stdio only"
    return "on"


def _intro(specs: list[ToolSpec]) -> str:
    listed = [s for s in specs if not s.needs_raster]
    optional = [s for s in specs if s.needs_raster]
    extra = (
        f" ({len(optional)} more, off by default, need `raster.enabled` and stdio)"
        if optional
        else ""
    )
    return (
        "Generated from the tool registry by `scripts/gen_tools_reference.py`; do not edit by "
        f"hand. {len(listed)} tools are listed by default{extra}. Inputs are snake_case "
        "(camelCase is accepted too) and outputs are camelCase. Every tool has an "
        "`outputSchema`. Every result also carries the envelope `resolved`, `notes`, "
        "`nextSteps` and `source`, and a failure returns `structuredContent.error` with a "
        "stable `code` (see [Troubleshooting](../guides/troubleshooting.md)). Tools still to "
        "come are on the [roadmap](roadmap.md).\n"
    )


def render() -> str:
    """The page body (everything after the frontmatter). Deterministic."""
    specs = get_registered_tools()
    lines: list[str] = ["# Tool reference\n", _intro(specs)]
    lines.append("| Tool | Title | Page | Transports | Default |\n| --- | --- | --- | --- | --- |")
    for spec in specs:
        page = FAMILY_PAGES.get(spec.surface, "roadmap.md")
        lines.append(
            f"| [`{spec.name}`](#{spec.name}) | {_cell(spec.title)} | "
            f"[{spec.surface}]({page}) | {_transports(spec)} | {_default_state(spec)} |"
        )
    lines.append("")
    for spec in specs:
        in_schema = spec.input_model.model_json_schema(by_alias=True, mode="validation")
        out_schema = spec.output_model.model_json_schema(by_alias=True, mode="serialization")
        in_defs = in_schema.get("$defs", {})
        out_defs = out_schema.get("$defs", {})
        required = set(in_schema.get("required", []))
        page = FAMILY_PAGES.get(spec.surface, "roadmap.md")
        lines.append(f"## {spec.name}\n")
        lines.append(f"**{spec.title}.** {spec.description}\n")
        hints = ", ".join(
            f"{name}={str(value).lower()}"
            for name, value in (
                ("readOnly", spec.read_only),
                ("destructive", spec.destructive),
                ("idempotent", spec.idempotent),
                ("openWorld", spec.open_world),
            )
        )
        lines.append("| | |\n| --- | --- |")
        lines.append(f"| Surface | `{spec.surface}` (see [{page}]({page})) |")
        lines.append(f"| Transports | {_transports(spec)} |")
        lines.append(f"| Default | {_default_state(spec)} |")
        lines.append(f"| Annotations | {hints} |")
        if spec.supports_mrtr:
            lines.append("| Multi round-trip | may return `input_required` |")
        endpoints = "<br>".join(f"`{e}`" for e in spec.endpoints) or "none"
        lines.append(f"| Upstream endpoints | {endpoints} |")
        lines.append("")
        props = in_schema.get("properties", {})
        lines.append("**Inputs**\n")
        if props:
            lines.append(
                "| Name | Type | Required | Default | Description |\n| --- | --- | --- | --- | --- |"
            )
            for name, schema in props.items():
                desc = schema.get("description", "")
                extra = _constraints(schema)
                if extra:
                    desc = f"{desc} ({extra})" if desc else extra
                lines.append(
                    f"| `{name}` | {_cell(_type(schema, in_defs))} | "
                    f"{'yes' if name in required else ''} | {_cell(_default(schema))} | "
                    f"{_cell(desc)} |"
                )
        else:
            lines.append("None.")
        lines.append("")
        out_props = {k: v for k, v in out_schema.get("properties", {}).items() if k not in ENVELOPE}
        lines.append("**Result fields** (besides the common envelope)\n")
        lines.append("| Field | Type | Description |\n| --- | --- | --- |")
        for name, schema in out_props.items():
            lines.append(
                f"| `{name}` | {_cell(_type(schema, out_defs))} | "
                f"{_cell(schema.get('description', ''))} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


FRONT = """---
title: "Tool reference"
description: "Every rgis-mcp tool with its inputs, result fields, upstream endpoints, \
transports and annotations, generated from the tool registry."
type: MCP Tool Reference
tags:
  - tools
  - reference
  - generated
generated:
  by: "process:gen_tools_reference"
  at: "{at}"
sources:
  - id: registry
    resource: "https://github.com/idss-mesa/rgis-mcp/tree/main/src/rgis_mcp/tools"
    title: "rgis-mcp tool registry"
    author: "team:idss-mesa"
status: stable
---

"""

_EXISTING = re.compile(r"^---\n.*?\n  at: \"([^\"]+)\"\n.*?\n---\n\n(.*)$", re.DOTALL)


def existing() -> tuple[str | None, str | None]:
    """``(generated.at, body)`` of the current file, or ``(None, None)``."""
    if not TARGET.exists():
        return None, None
    m = _EXISTING.match(TARGET.read_text(encoding="utf-8"))
    return (m.group(1), m.group(2)) if m else (None, None)


def build(generated_at: str | None = None) -> str:
    """The full file text: frontmatter plus :func:`render`."""
    body = render()
    old_at, old_body = existing()
    if generated_at:
        at = generated_at
    elif old_body == body and old_at:
        at = old_at
    else:
        at = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT00:00:00Z")
    return FRONT.format(at=at) + body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the file is out of date")
    parser.add_argument("--generated-at", default=None, help="ISO 8601 value for generated.at")
    args = parser.parse_args(argv)
    if args.check:
        _, old_body = existing()
        if old_body != render():
            print(
                "docs/tools/reference.md is out of date; run: "
                "uv run python scripts/gen_tools_reference.py"
            )
            return 1
        print("docs/tools/reference.md is up to date")
        return 0
    text = build(args.generated_at)
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(text, encoding="utf-8")
    print(f"wrote {TARGET.relative_to(ROOT)} ({len(get_registered_tools())} tools)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
