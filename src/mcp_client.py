"""Cliente MCP que conecta con el servidor FastMCP local (src/mcp_server.py) vía stdio."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_SERVER_PATH = PROJECT_ROOT / "src" / "mcp_server.py"


async def load_olist_mcp_tools(
    db_path: Path | None = None,
    outputs_dir: Path | None = None,
) -> list[Any]:
    """Inicia la conexión con src/mcp_server.py vía stdio y devuelve las tools LangChain."""
    env = dict(os.environ)
    if db_path is not None:
        env["OLIST_DB_PATH"] = str(db_path.resolve())
    if outputs_dir is not None:
        env["OLIST_OUTPUTS_DIR"] = str(outputs_dir.resolve())

    client = MultiServerMCPClient(
        {
            "olist_analytics": {
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(MCP_SERVER_PATH)],
                "env": env,
            }
        }
    )
    return await client.get_tools()
