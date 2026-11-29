"""MCP adapter for the Redis tools (decision 0007): typed, bounded; writes are two-step (decision 0012).

Read tools are registered when MCP_REDIS_TOOLS_ENABLED=true; write tools only in readwrite mode.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..application.keyspace_service import KeyspaceService
from ..application.keyspace_writes import KeyspaceWriteService
from .mcp_tools import READ_ONLY, _run_tool

UNAVAILABLE = "Redis is not reachable right now. Check that it is running, then retry in a few seconds."
audit_log = logging.getLogger("mcp_server.audit")
REDIS_WRITE_TOOLS = ["redis_set", "redis_hset", "redis_del"]
# Writes change data (destructive) but repeating one is harmless (idempotent, decision 0012).
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
Confirmation = Annotated[str | None, Field(max_length=128, description=(
    "Omit on the first call: you get a dry run with a preview and a confirmation. After the user "
    "agrees, call again with exactly the same arguments plus that confirmation to apply it."))]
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


class WriteOut(BaseModel):
    operation: str
    key: str
    applied: bool = Field(description="false = dry run: nothing was written yet.")
    before: str | None = Field(description="Current value (preview); null = missing.")
    after: str | None = Field(description="Value after the write; null = deleted.")
    confirmation: str | None = Field(description="Pass back, with the same arguments, to apply this change.")
    expires_in_s: int | None
    note: str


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


def register_redis_write_tools(mcp: MCPServer, writes: KeyspaceWriteService) -> None:
    """redis_set, redis_hset, redis_del: need the redis:write scope (checked in the HTTP guard)."""

    async def run(tool, args, coro_fn, ctx):
        subject = ((ctx.headers if ctx else None) or {}).get("x-mcp-auth-subject")

        async def go():
            if not subject:
                # Defence in depth: the guard already refuses writes without redis:write.
                raise ToolError("Writes need a signed-in caller with the redis:write scope.")
            result = await coro_fn(subject)
            if result.applied:
                audit_log.info("redis_write", extra={"subject": subject, "tool": tool, "key": result.key,
                                                     "operation": result.operation, "note": result.note})
            return WriteOut(**asdict(result))
        # Values are not logged: the tool_call log gets only the key and whether it was confirmed.
        safe_args = {"key": args.get("key"), "confirmed": bool(args.get("confirmation"))}
        return await _run_tool(tool, safe_args, go(), ctx, unavailable_message=UNAVAILABLE)

    @mcp.tool(annotations=WRITE)
    async def redis_set(
        key: Key,
        value: Annotated[str, Field(max_length=1048576, description="New string value (UTF-8).")],
        ttl_s: Annotated[int | None, Field(ge=1, le=2592000, description="Expiry in seconds; omit for none.")] = None,
        confirmation: Confirmation = None,
        ctx: Context | None = None,
    ) -> WriteOut:
        """Set a string key. Two steps: the first call (no confirmation) changes nothing and returns a
        preview and a confirmation; apply only after the user agrees, by calling again with the same
        arguments and the confirmation. Only keys allowed by this server's write patterns."""
        return await run("redis_set", {"key": key, "confirmation": confirmation},
                         lambda sub: writes.set(key, value, ttl_s, sub, confirmation), ctx)

    @mcp.tool(annotations=WRITE)
    async def redis_hset(
        key: Key,
        field: Annotated[str, Field(min_length=1, max_length=512, description="Hash field name.")],
        value: Annotated[str, Field(max_length=1048576, description="New field value (UTF-8).")],
        confirmation: Confirmation = None,
        ctx: Context | None = None,
    ) -> WriteOut:
        """Set one field of a hash. Two steps like redis_set: preview first, then apply with the
        confirmation after the user agrees."""
        return await run("redis_hset", {"key": key, "confirmation": confirmation},
                         lambda sub: writes.hset(key, field, value, sub, confirmation), ctx)

    @mcp.tool(annotations=WRITE)
    async def redis_del(key: Key, confirmation: Confirmation = None, ctx: Context | None = None) -> WriteOut:
        """Delete one key (any type). Two steps: preview first, then apply with the confirmation
        after the user agrees. Never deletes patterns or more than one key."""
        return await run("redis_del", {"key": key, "confirmation": confirmation},
                         lambda sub: writes.delete(key, sub, confirmation), ctx)
