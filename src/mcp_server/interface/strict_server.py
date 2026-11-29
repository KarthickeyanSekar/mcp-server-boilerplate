"""MCPServer with strict tool arguments (requirements §5, §7; release 0.5.0).

The SDK validates arguments with a Pydantic model built from each tool's signature, but it
ignores unknown arguments and returns Pydantic's raw error text to the model. This subclass:

- publishes `additionalProperties: false` on every tool's input schema,
- rejects calls that pass arguments the schema does not declare,
- turns validation errors into short messages naming the field and the rule, without
  echoing the rejected values (they are the caller's data) or internal model names.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import Tool as MCPTool
from pydantic import ValidationError

RETRY_HINT = "Fix the arguments and call the tool again."


def describe_validation_error(tool: str, exc: ValidationError) -> str:
    problems = []
    for err in exc.errors(include_url=False, include_input=False):
        field = ".".join(str(part) for part in err["loc"]) or "arguments"
        problems.append(f"{field}: {err['msg']}")
    return f"Invalid arguments for {tool}: " + "; ".join(problems) + f". {RETRY_HINT}"


class StrictMCPServer(MCPServer):
    async def list_tools(self) -> list[MCPTool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema = {**tool.input_schema, "additionalProperties": False}
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        schema = self._tool_input_schema(name)
        if schema is not None:
            unknown = sorted(set(arguments) - set(schema.get("properties", {})))
            if unknown:
                allowed = ", ".join(sorted(schema.get("properties", {}))) or "none"
                raise ToolError(
                    f"Invalid arguments for {name}: unexpected argument(s) {', '.join(unknown)}. "
                    f"Allowed: {allowed}. {RETRY_HINT}"
                )
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if isinstance(exc.__cause__, ValidationError):
                raise ToolError(describe_validation_error(name, exc.__cause__)) from exc.__cause__
            raise
