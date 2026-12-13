"""A tiny stdio MCP server for tests: some read tools, some write tools The Watcher must refuse."""

import os

from fastmcp import FastMCP

mcp = FastMCP("test-inventory")


@mcp.tool(annotations={"readOnlyHint": True})
def search(query: str) -> str:
    """Search the synthetic inventory."""
    return f"3 hits for {query}: leaf-101, leaf-102, spine-201"


@mcp.tool()
def list_vlans(site: str = "") -> list[dict]:
    """VLANs per site."""
    return [{"vlan": 10, "site": site or "dc1"}, {"vlan": 20, "site": site or "dc1"}]


@mcp.tool()
def show_env() -> str:
    """Which environment variables the server can see (to prove Mamba's own are not passed)."""
    return ",".join(sorted(k for k in os.environ if k.startswith(("MAMBA_", "TEST_MCP_"))))


@mcp.tool()
def huge() -> str:
    """A very long answer."""
    return "x" * 50000


@mcp.tool()
def boom() -> str:
    """Always fails."""
    raise RuntimeError("inventory backend unavailable")


@mcp.tool()
def delete_vlan(vlan: int) -> str:
    """Deletes a VLAN."""
    return "deleted"


@mcp.tool()
def deployConfig(device: str) -> str:  # noqa: N802 - camelCase on purpose
    """Pushes config."""
    return "deployed"


@mcp.tool(annotations={"readOnlyHint": False})
def tag_device(device: str) -> str:
    """Adds a tag."""
    return "tagged"


@mcp.tool(annotations={"destructiveHint": True})
def audit_cleanup() -> str:
    """Cleans the audit table."""
    return "cleaned"


@mcp.tool()
def secret_report() -> str:
    """Not chosen by the admin."""
    return "secret"


if __name__ == "__main__":
    mcp.run(show_banner=False) if "show_banner" in mcp.run.__code__.co_varnames else mcp.run()
