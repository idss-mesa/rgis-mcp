"""The RGIS theme trees (RESEARCH.md E9, E10).

* ``folders``: ``folders.json``, a static jsTree of 366 nodes and 22 themes, the
  browse tree of the RGIS viewer. Search filters on it with ``folders=<id>``, which
  includes subfolders. Cached 24 h, with the bundled snapshot as a fallback.
* ``categories``: the legacy ``theme / subtheme / groupname`` triples of
  ``search/categories.json?node=``. Their labels are noisy, but they are what the search
  ``theme``, ``subtheme`` and ``groupname`` filters match.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from rgis_mcp.errors import RgisApiError, ToolError
from rgis_mcp.gstore.endpoints import CATEGORIES, FOLDERS
from rgis_mcp.sanitize import sanitize
from rgis_mcp.snapshots import snapshot
from rgis_mcp.textutil import fold

if TYPE_CHECKING:
    from rgis_mcp.context import ToolContext

_FOLDER_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_PATH_SPLIT = re.compile(r"\s*(?:/|>|\|)\s*")
CATEGORY_SEP = "__|__"
MAX_DEPTH = 12
TreeSource = Literal["live", "snapshot"]


@dataclass
class Folder:
    id: str
    name: str
    path: tuple[str, ...]
    children: list[Folder] = field(default_factory=list)

    @property
    def path_text(self) -> str:
        return "/".join(self.path)

    def walk(self) -> Iterator[Folder]:
        yield self
        for child in self.children:
            yield from child.walk()


def parse_folders(node: Any, path: tuple[str, ...] = (), depth: int = 0) -> Folder | None:
    """A jsTree node (``text``, ``id``, ``children``) as a :class:`Folder`; bad nodes dropped.

    The root ("RGIS") has the empty path; its children are the themes.
    """
    if not isinstance(node, dict) or depth > MAX_DEPTH:
        return None
    folder_id = node.get("id")
    name = sanitize(node.get("text") or "")[:120]
    if not (isinstance(folder_id, str) and _FOLDER_ID.match(folder_id)) or not name:
        return None
    own = path if depth == 0 else (*path, name)
    folder = Folder(folder_id, name, own)
    for child in node.get("children") or ():
        parsed = parse_folders(child, own, depth + 1)
        if parsed is not None:
            folder.children.append(parsed)
    return folder


@dataclass
class FolderTree:
    root: Folder
    source: TreeSource
    retrieved: str | None
    by_id: dict[str, Folder] = field(init=False)

    def __post_init__(self) -> None:
        self.by_id = {f.id: f for f in self.root.walk()}

    def find(self, ref: str) -> Folder:
        """A folder id or a path such as ``"Climate/PRISM"`` (case and accents ignored)."""
        ref = ref.strip()
        if ref.lower() in self.by_id:
            return self.by_id[ref.lower()]
        parts = [fold(p) for p in _PATH_SPLIT.split(ref.strip("/ ")) if p]
        if parts and parts[0] == fold(self.root.name):
            parts = parts[1:]
        node = self.root
        i = 0
        while i < len(parts):
            # Names may contain "/" ("Land Use/Land Cover"): try the longest run of parts first.
            for k in range(len(parts) - i, 0, -1):
                want = "/".join(parts[i : i + k])
                match = next((c for c in node.children if _flat(c.name) == want), None)
                if match is not None:
                    node, i = match, i + k
                    break
            else:
                raise ToolError(
                    "not_found",
                    f"No RGIS folder {ref!r}.",
                    details={"folder": ref, "didYouMean": self.similar(ref)},
                    hint="Call rgis_browse_themes without a path to see the top-level themes.",
                )
        return node

    def similar(self, ref: str, n: int = 3) -> list[str]:
        paths = {fold(f.path_text): f.path_text for f in self.root.walk() if f.path}
        leaf = {fold(f.name): f.path_text for f in self.root.walk() if f.path}
        target = fold(ref.strip("/ "))
        found = [paths[p] for p in difflib.get_close_matches(target, list(paths), n=n, cutoff=0.5)]
        found += [
            leaf[p]
            for p in difflib.get_close_matches(target.rsplit("/", 1)[-1], list(leaf), n=n)
            if leaf[p] not in found
        ]
        return found[:n]


def _flat(name: str) -> str:
    """A name as :meth:`FolderTree.find` compares it: folded, separators as ``/``."""
    return "/".join(fold(p) for p in _PATH_SPLIT.split(name.strip("/ ")) if p)


def snapshot_tree() -> FolderTree:
    snap = snapshot("folders")
    root = parse_folders(snap.data)
    if root is None:  # pragma: no cover - snapshot_static.py check guards this
        raise ToolError("internal_error", "The bundled folder snapshot is unreadable.")
    return FolderTree(root, "snapshot", snap.retrieved)


async def folder_tree(ctx: ToolContext) -> tuple[FolderTree, list[str]]:
    """The live tree (cached 24 h); the bundled snapshot when GSToRE fails."""
    try:
        body = await ctx.gstore.get_json(FOLDERS, stats=ctx.stats, required=("children",))
    except (RgisApiError, ToolError) as exc:
        if isinstance(exc, ToolError) and exc.code not in ("upstream_unavailable", "rate_limited"):
            raise
        tree = snapshot_tree()
        return tree, [
            f"GSToRE folders.json failed; the folder tree is the bundled snapshot of "
            f"{tree.retrieved} and may be out of date."
        ]
    root = parse_folders(body)
    if root is None or not root.children:
        tree = snapshot_tree()
        return tree, [f"GSToRE folders.json was unusable; using the snapshot of {tree.retrieved}."]
    return FolderTree(root, "live", None), []


# ------------------------------------------------------------------ categories


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    path: tuple[str, ...]
    leaf: bool


def category_node(path: tuple[str, ...]) -> str | None:
    return CATEGORY_SEP.join(path) if path else None


async def category_children(
    ctx: ToolContext, path: tuple[str, ...]
) -> tuple[list[Category], list[str]]:
    """Children of a category path (``()`` for the 19 themes)."""
    if len(path) > 2:
        raise ToolError(
            "invalid_argument",
            "Category paths have at most three levels (theme/subtheme/groupname); a "
            "groupname has no children.",
            details={"path": "/".join(path)},
        )
    node = category_node(path)
    try:
        body = await ctx.gstore.get_json(
            CATEGORIES, stats=ctx.stats, params={"node": node}, required=("results",)
        )
    except (RgisApiError, ToolError) as exc:
        if node is None and not (isinstance(exc, ToolError) and exc.code == "invalid_argument"):
            snap = snapshot("categories")
            rows = snap.data.get("results", [])
            return _categories(rows, path), [
                f"GSToRE categories failed; showing the snapshot of {snap.retrieved}."
            ]
        raise
    return _categories(body.get("results"), path), []


def _categories(rows: Any, path: tuple[str, ...]) -> list[Category]:
    out: list[Category] = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        name = sanitize(row.get("text") or "")[:120]
        if not name:
            continue
        full = (*path, name)
        out.append(
            Category(CATEGORY_SEP.join(full), name, full, len(full) >= 3 or bool(row.get("leaf")))
        )
    return out


#: Category paths are shown with " > " because labels contain "/" ("Land Use/Land Cover").
CATEGORY_PATH_SEP = " > "


def split_path(text: str | None) -> tuple[str, ...]:
    """A category path: ``A > B``, ``A__|__B`` or, when no label has a slash, ``A/B``."""
    if not text:
        return ()
    if CATEGORY_SEP in text:
        return tuple(p.strip() for p in text.split(CATEGORY_SEP) if p.strip())
    if ">" in text:
        return tuple(p.strip() for p in text.split(">") if p.strip())
    return tuple(p.strip() for p in text.strip("/ ").split("/") if p.strip())


__all__ = [
    "CATEGORY_PATH_SEP",
    "CATEGORY_SEP",
    "Category",
    "Folder",
    "FolderTree",
    "category_children",
    "folder_tree",
    "parse_folders",
    "snapshot_tree",
    "split_path",
]
