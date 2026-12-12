"""MCP server over data/laws.db: lets Claude research Israeli law from the full text.

Run (stdio):  .venv/Scripts/python server.py
Register with Claude Code:
  claude mcp add israeli-law -- <abs path>/.venv/Scripts/python.exe <abs path>/server.py

The tools live in lawtools.py; nothing leaves the machine.
"""
from mcp.server.mcpserver import MCPServer

import lawtools

mcp = MCPServer("israeli-law", instructions=lawtools.INSTRUCTIONS)
for name in lawtools.TOOL_NAMES:
    mcp.tool()(getattr(lawtools, name))

if __name__ == "__main__":
    mcp.run("stdio")
