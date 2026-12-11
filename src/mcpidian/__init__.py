"""mcpidian: generalized git-backed Obsidian & Quartz vault MCP server."""

from .server import Settings, create_server, main

__all__ = ["Settings", "create_server", "main"]
