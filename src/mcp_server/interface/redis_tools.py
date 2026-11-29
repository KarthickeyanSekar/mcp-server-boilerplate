"""MCP adapter for the Redis tools (decision 0007): typed, read-only, bounded.

Registered only when MCP_REDIS_TOOLS_ENABLED=true.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from ..application.keyspace_service import KeyspaceService
from .mcp_tools import READ_ONLY, _run_tool

UNAVAILABLE = "Redis is not reachable right now. Check that it is running, then retry in a few seconds."
REDIS_TOOLS = ["redis_info", "redis_scan_keys", "redis_key_info", "redis_get", "redis_hgetall",
               "redis_lrange", "redis_xrange"]

Key = Annotated[str, Field(min_length=1, max_length=512, description="Full key name, including any prefix.")]


class KeyInfoOut(BaseModel):
    key: str
    type: str
    ttl_s: int | None = Field(description="Seconds until expiry; null = never expires.")
    size: int = Field(description="Bytes for a string, element count otherwise.")


class StringOut(BaseModel):
    key: str
    value: str
    binary: bool
    truncated: bool
    length: int
    ttl_s: int | None


class HashOut(BaseModel):
    key: str
    fields: dict[str, str]
    total_fields: int
    truncated: bool


class ListOut(BaseModel):
    key: str
    items: list[str]
    start: int
    length: int
    truncated: bool


class StreamEntryOut(BaseModel):
    id: str
    fields: dict[str, str]


class StreamOut(BaseModel):
    key: str
    entries: list[StreamEntryOut]
    length: int
    next_start: str | None = Field(description="Pass as start to read the next page; null = no more.")


class ScanOut(BaseModel):
    keys: list[str]
    next_cursor: int = Field(description="Pass as cursor to continue; 0 = scan complete.")
    truncated: bool


class StatusOut(BaseModel):
    mode: str
    key_prefix: str
    max_results: int
    connected: bool
    server_version: str | None
    tools: list[str]


def register_redis_tools(mcp: MCPServer, service: KeyspaceService) -> None:
    async def run(tool, args, coro, ctx):
        return await _run_tool(tool, args, coro, ctx, unavailable_message=UNAVAILABLE)

    @mcp.tool(annotations=READ_ONLY)
    async def redis_info(ctx: Context | None = None) -> StatusOut:
        """Show this server's Redis access: mode (read-only or read-write), key prefix, result cap,
        whether Redis is reachable, and which Redis tools exist. Use it first when unsure what you
        may do, or to explain a refused call to the user."""
        async def go():
            return StatusOut(**asdict(await service.status()))
        return await run("redis_info", {}, go(), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def redis_scan_keys(
        pattern: Annotated[str | None, Field(max_length=512, description=(
            "Glob pattern, e.g. 'user:*'. Must start with the key prefix shown by redis_info. "
            "Omit to list all keys under the prefix."))] = None,
        cursor: Annotated[int, Field(ge=0, description="0 to start; then next_cursor from the last call.")] = 0,
        ctx: Context | None = None,
    ) -> ScanOut:
        """Find keys matching a pattern, a page at a time (uses SCAN, never KEYS). Use this when you
        don't know the exact key name. Keep calling with next_cursor until it is 0 if you need all keys."""
        async def go():
            return ScanOut(**asdict(await service.scan_keys(pattern, cursor)))
        return await run("redis_scan_keys", {"pattern": pattern, "cursor": cursor}, go(), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def redis_key_info(key: Key, ctx: Context | None = None) -> KeyInfoOut:
        """Get a key's type, TTL and size without reading its value. Use it to check whether a key
        exists, when it expires (e.g. a stale cache entry), or which read tool fits its type."""
        async def go():
            return KeyInfoOut(**asdict(await service.key_info(key)))
        return await run("redis_key_info", {"key": key}, go(), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def redis_get(key: Key, ctx: Context | None = None) -> StringOut:
        """Read a string value and its TTL. Only for string keys; for other types the error names
        the right tool. Long values are truncated (truncated=true)."""
        async def go():
            return StringOut(**asdict(await service.get(key)))
        return await run("redis_get", {"key": key}, go(), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def redis_hgetall(key: Key, ctx: Context | None = None) -> HashOut:
        """Read the fields of a hash, up to the result cap. total_fields shows the real size;
        truncated=true means some fields were left out."""
        async def go():
            return HashOut(**asdict(await service.hgetall(key)))
        return await run("redis_hgetall", {"key": key}, go(), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def redis_lrange(
        key: Key,
        start: Annotated[int, Field(ge=0, description="Index of the first item (0 = head).")] = 0,
        count: Annotated[int, Field(ge=1, le=1000, description="Items to return; capped by the server.")] = 20,
        ctx: Context | None = None,
    ) -> ListOut:
        """Read a range of items from a list, e.g. to see what is waiting in a queue. length is the
        full list length; page through it by raising start."""
        async def go():
            return ListOut(**asdict(await service.lrange(key, start, count)))
        return await run("redis_lrange", {"key": key, "start": start, "count": count}, go(), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def redis_xrange(
        key: Key,
        start: Annotated[str, Field(max_length=64, pattern=r"^(-|\+|\(?\d+(-\d+)?)$",
                                    description="'-' for the oldest entry, an entry ID, or next_start.")] = "-",
        end: Annotated[str, Field(max_length=64, pattern=r"^(-|\+|\(?\d+(-\d+)?)$",
                                  description="'+' for the newest entry, or an entry ID.")] = "+",
        count: Annotated[int, Field(ge=1, le=1000, description="Entries to return; capped by the server.")] = 20,
        ctx: Context | None = None,
    ) -> StreamOut:
        """Read entries from a stream in ID order. Use next_start to read the next page."""
        async def go():
            return StreamOut(**asdict(await service.xrange(key, start, end, count)))
        return await run("redis_xrange", {"key": key, "start": start, "end": end, "count": count}, go(), ctx)
