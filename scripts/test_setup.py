"""Smoke test local (sin consumir API de LLM): verifica imports, FastMCP stdio, SQLite y gráficos.

Uso:
    uv run python scripts/test_setup.py
"""

from __future__ import annotations

import asyncio
import inspect
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


async def main() -> None:
    print("1. Verificando imports de DeepAgents, FastMCP y LangChain...")
    from deepagents import create_deep_agent
    from deepagents.backends import FilesystemBackend
    from fastmcp import FastMCP
    from langchain.agents import create_agent
    from src.mcp_client import load_olist_mcp_tools

    print("   OK:", create_deep_agent.__name__, FilesystemBackend.__name__, FastMCP.__name__, create_agent.__name__)
    print("   create_deep_agent params:", list(inspect.signature(create_deep_agent).parameters.keys()))
    print("   FilesystemBackend params:", list(inspect.signature(FilesystemBackend.__init__).parameters.keys()))

    print("\n2. Conectando a src/mcp_server.py vía FastMCP (stdio)...")
    tools = await load_olist_mcp_tools()
    tool_map = {t.name: t for t in tools}
    print("   Tools MCP cargadas:", sorted(tool_map.keys()))

    db_path = PROJECT_ROOT / "data" / "olist.db"
    if not db_path.exists():
        print(f"\n[AVISO] Aún no existe {db_path}. Corré scripts/download_and_build_db.py para probar consultas.")
        return

    print("\n3. Probando list_tables() vía MCP...")
    res_tables = await tool_map["list_tables"].ainvoke({})
    print(res_tables)

    print("\n4. Probando bloqueo de seguridad (DROP TABLE)...")
    res_drop = await tool_map["run_sql_readonly"].ainvoke({"sql": "DROP TABLE orders;"})
    print("  ", res_drop)
    assert "Error de seguridad" in str(res_drop), "El bloqueo read-only no funcionó!"

    print("\n5. Probando consulta SQL + guardado CSV + gráfico PNG vía MCP...")
    sql = (
        "SELECT order_status, COUNT(*) AS orders_count "
        "FROM orders GROUP BY order_status ORDER BY orders_count DESC;"
    )
    res_sql = await tool_map["run_sql_readonly"].ainvoke({"sql": sql, "save_as": "smoke_order_status"})
    print(res_sql)

    res_chart = await tool_map["create_chart"].ainvoke(
        {
            "csv_path": "outputs/tables/smoke_order_status.csv",
            "chart_type": "barh",
            "x_col": "order_status",
            "y_col": "orders_count",
            "title": "Pedidos Olist por estado (Smoke Test)",
            "output_name": "smoke_order_status",
        }
    )
    print("  ", res_chart)
    assert (PROJECT_ROOT / "outputs" / "charts" / "smoke_order_status.png").exists()

    print("\n6. Verificando construcción del grafo DeepAgents (coordinador + subagentes + Skill)...")
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from src.agent import COORDINATOR_PROMPT, SQL_ANALYST_PROMPT, AUDITOR_PROMPT

    fake_llm = GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))
    backend = FilesystemBackend(root_dir=str(PROJECT_ROOT), virtual_mode=True)
    test_graph = create_deep_agent(
        model=fake_llm,
        tools=tools,
        system_prompt=COORDINATOR_PROMPT,
        skills=["/skills/"],
        backend=backend,
        subagents=[
            {
                "name": "sql-analyst",
                "description": "SQL subagent",
                "system_prompt": SQL_ANALYST_PROMPT,
                "tools": tools,
                "model": fake_llm,
                "skills": ["/skills/"],
            },
            {
                "name": "auditor",
                "description": "Auditor subagent",
                "system_prompt": AUDITOR_PROMPT,
                "tools": tools,
                "model": fake_llm,
                "skills": ["/skills/"],
            },
        ],
    )
    print("   Grafo DeepAgent compilado OK:", type(test_graph).__name__)

    print("\nTodo verificado correctamente!")


if __name__ == "__main__":
    asyncio.run(main())
