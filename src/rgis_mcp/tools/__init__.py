"""Tool families. Importing this package registers every tool."""

from rgis_mcp.tools import (  # noqa: F401  (registration side effects)
    core,
    dataset,
    discovery,
    features,
    maps,
    places,
)
