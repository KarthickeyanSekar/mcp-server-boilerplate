"""Product catalog MCP server."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("mcp-server")  # single source of truth: pyproject.toml
except PackageNotFoundError:  # running from source without install
    __version__ = "0.0.0+unknown"
