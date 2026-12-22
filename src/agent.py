"""Harness custom de Analista de Datos sobre Olist usando DeepAgents + FastMCP.

Arquitectura:
- Coordinador DeepAgent (`create_deep_agent`): planifica (write_todos), usa filesystem
  en `outputs/`, carga la Skill `skills/olist-analyst/SKILL.md` (opcional para ablación)
  y coordina dos subagentes especializados:
    1. `sql-analyst`: explora esquema, ejecuta SQL read-only vía FastMCP y genera gráficos.
    2. `auditor`: valida independientemente las queries (fan-out, filtros, fechas, IDs)
       y comprueba que cada número del reporte coincida con la base real.

Uso CLI:
    uv run python -m src.agent "¿Cuál es la tasa de clientes recurrentes en Olist?"
    uv run python -m src.agent --no-skill "¿Cayeron las ventas en septiembre de 2018?"
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time
from pathlib import Path
from typing import Any

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from rich.console import Console
from rich.markdown import Markdown

from src.mcp_client import load_olist_mcp_tools

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = PROJECT_ROOT / "skills"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"

COORDINATOR_PROMPT = """Sos un Analista de Datos Principal (Lead Data Analyst) sobre el e-commerce Olist.

Tu trabajo es responder preguntas de negocio con máximo rigor analítico usando:
1. Planificación (`write_todos`) para dividir preguntas complejas en pasos claros.
2. El subagente `sql-analyst` para explorar tablas, correr queries SQL read-only y generar gráficos PNG.
3. El subagente `auditor` para revisar de forma independiente las queries SQL y verificar que no haya
   errores de fan-out, filtros mal aplicados ni números inventados antes de dar tu respuesta final.

Reglas clave:
- Si existe una skill relevante en tu directorio de skills (como `olist-analyst`), leela primero.
- Si la pregunta pide métricas o columnas que NO existen en la base (ej. costo de producto, margen neto,
  canal de marketing/CAC, datos demográficos), confirmalo en el esquema y respondé claramente que ese
  dato no está disponible en `olist.db`. Nunca inventes cifras ni proxys no solicitados.
- Incluí siempre en tu respuesta final:
  1. **Respuesta directa y hallazgos clave** (con números exactos y unidades claras, ej. R$).
  2. **Metodología / supuestos aplicados** (ej. `order_status = 'delivered'`, si incluye flete o no,
     período analizado).
  3. **Consulta SQL principal utilizada** (en bloque ```sql).
  4. **Gráficos generados** (ruta al PNG, si se generó alguno) y **nota de auditoría**.
- Respondé en español claro y conciso.
"""

SQL_ANALYST_PROMPT = """Sos el subagente `sql-analyst`, especialista en SQLite y análisis de datos.

Tu responsabilidad:
- Inspeccionar siempre las tablas con `list_tables` y `describe_table` antes de asumir nombres de columnas.
- Escribir consultas SQL limpias, eficientes y SOLO LECTURA usando `run_sql_readonly`.
- Cuando necesites cruzar `order_items` con `order_payments` o `order_reviews`, pre-agregá por `order_id`
  en CTEs separados para evitar fan-out.
- Si una consulta tiene muchas filas o sirve para graficar, usá `save_as` para guardarla en `outputs/tables/`
  y generá un gráfico claro con `create_chart` cuando aporte valor visual.
- Devolvé siempre las consultas SQL exactas ejecutadas, los resultados numéricos clave y las rutas de
  archivos/gráficos generados.
"""

AUDITOR_PROMPT = """Sos el subagente `auditor`, un revisor independiente de calidad analítica.

Recibís una pregunta de negocio, las consultas SQL propuestas y los números preliminares.
Tu trabajo es verificar con mentalidad escéptica ejecutando sanity checks vía `run_sql_readonly`:
1. ¿Hay riesgo de fan-out (JOIN directo entre tablas 1:N como `order_items` y `order_payments`)?
2. ¿Se usó `customer_unique_id` (en lugar de `customer_id`) cuando se cuentan clientes únicos/recurrentes?
3. ¿Se filtró o aclaró correctamente `order_status` (ej. `'delivered'`)?
4. ¿Se distinguieron `price` vs `price + freight_value` vs `payment_value`?
5. ¿Hay meses incompletos en los extremos (2016 o sep/oct-2018) que distorsionen una tendencia?
6. ¿Cada número importante coincide exactamente con una consulta independiente?

Respondé con un veredicto breve:
- **APROBADO** (si todo cierra y confirmaste los números), o
- **OBSERVACIONES** (detallando el error exacto y la cifra corregida verificada en SQL).
"""

BLIND_COORDINATOR_PROMPT = """Sos un Analista de Datos Principal (Lead Data Analyst) sobre el e-commerce Olist con protocolo de **Auditoría Ciega**.

Para eliminar el sesgo de confirmación (sycophancy), debés seguir OBLIGATORIAMENTE este flujo de 4 pasos:
1. **Planificar (`write_todos`)** y leer la skill `olist-analyst` si está disponible.
2. **Ejecución independiente A (`sql-analyst`):** delegá la pregunta al subagente `sql-analyst` para que escriba y ejecute su SQL principal (`sql_a`) y devuelva la consulta exacta y los números.
3. **Auditoría CIEGA independiente B (`blind-auditor`):** delegá **ÚNICAMENTE la pregunta original de negocio** al subagente `blind-auditor`.
   - **PROHIBIDO** pasarle `sql_a`, números preliminares, hipótesis ni conclusiones de `sql-analyst`.
   - `blind-auditor` debe resolver la pregunta desde cero con su propia SQL independiente (`sql_b`).
4. **Comparación determinista en Python (`compare_sql_results`):**
   - Llamá OBLIGATORIAMENTE a `compare_sql_results(sql_a=..., sql_b=...)` pasando la SQL exacta de `sql-analyst` y la SQL exacta de `blind-auditor`.
   - Si el veredicto es **`MATCH`**, redactá la respuesta final usando los números exactos devueltos por `compare_sql_results`.
   - Si el veredicto es **`MISMATCH`**, está **PROHIBIDO** aprobar o promediar: inspeccioná ambas SQL para detectar la causa exacta (por ej., fan-out al re-joinear `customers`, `order_items` o `order_payments`, o filtro distinto de `order_status`), corré un desglose de verificación en `run_sql_readonly` (ej. `GROUP BY` por categoría/frecuencia para chequear que las partes sumen el 100%) y volvé a validar con `compare_sql_results` hasta obtener `MATCH` antes de responder.

Reglas clave:
- Si la pregunta pide métricas que NO existen en el esquema (costo/margen, CAC, demografía), confirmalo y rechazá responder sin inventar cifras.
- Incluí en tu respuesta final: (1) Respuesta directa con números exactos verificados, (2) Metodología, (3) SQL final verificada, (4) Nota de auditoría ciega indicando el resultado de `compare_sql_results` (`MATCH` / si hubo `MISMATCH` inicial y cómo se resolvió).
- Respondé en español claro y conciso.
"""

BLIND_AUDITOR_PROMPT = """Sos el subagente `blind-auditor`, un analista auditor COMPLETAMENTE INDEPENDIENTE.

Recibís ÚNICAMENTE una pregunta de negocio (sin ver ninguna consulta ni número previo).
Tu trabajo:
1. Inspeccionar las tablas necesarias con `list_tables` y `describe_table` (y leer la skill `olist-analyst` si está disponible).
2. Diseñar desde cero una consulta SQL limpia, mínima y libre de fan-out (evitando JOINs redundantes sobre tablas 1:N como `customers`, `order_items`, `order_payments` u `order_reviews` después de agrupar).
3. Ejecutar tu consulta con `run_sql_readonly` y además hacer un sanity check aritmético simple (por ejemplo, verificar que los subgrupos sumen el total exacto).
4. Devolver:
   - La **consulta SQL principal exacta** (en un único bloque ```sql listo para comparar por Python).
   - Los **números exactos devueltos por SQLite** sin redondeos inconsistentes.
   - Una breve nota de verificación aritmética.
"""


def get_model_name(override: str | None = None) -> str:
    load_dotenv(PROJECT_ROOT / ".env")
    return override or os.environ.get("LLM_MODEL", "google_genai:gemini-3.5-flash-lite")


def build_chat_model(model_name: str):
    """Inicializa el modelo evitando el warning de temperature en modelos Gemini 2.5+/3.x."""
    if model_name.startswith("google_genai:"):
        return init_chat_model(model_name)
    return init_chat_model(model_name, temperature=0)


def extract_final_text(result: dict[str, Any]) -> str:
    messages = result.get("messages", [])
    for msg in reversed(messages):
        content = getattr(msg, "content", None)
        if content is None and isinstance(msg, dict):
            content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
            joined = "\n".join(p for p in parts if p).strip()
            if joined:
                return joined
    return ""


def summarize_trace(result: dict[str, Any]) -> dict[str, Any]:
    """Extrae métricas simples de la ejecución (mensajes, llamadas a tools, tokens si existen)."""
    messages = result.get("messages", [])
    tool_calls: list[str] = []
    input_tokens = 0
    output_tokens = 0

    for msg in messages:
        tcs = getattr(msg, "tool_calls", None) or []
        for tc in tcs:
            name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "unknown")
            tool_calls.append(name)
        usage = getattr(msg, "usage_metadata", None)
        if isinstance(usage, dict):
            input_tokens += int(usage.get("input_tokens", 0) or 0)
            output_tokens += int(usage.get("output_tokens", 0) or 0)

    return {
        "total_messages": len(messages),
        "tool_call_count": len(tool_calls),
        "tool_calls": tool_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }


async def build_olist_deep_agent(
    model_name: str | None = None,
    use_skill: bool = True,
    blind_audit: bool = False,
    db_path: Path | None = None,
    outputs_dir: Path | None = None,
):
    """Construye el DeepAgent completo, sin skill (ablación) o con auditoría ciega."""
    resolved_model = get_model_name(model_name)
    out_dir = (outputs_dir or OUTPUTS_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    mcp_tools = await load_olist_mcp_tools(db_path=db_path, outputs_dir=out_dir)
    # En modos clásicos ocultamos compare_sql_results para no cambiar el comportamiento base;
    # en modo blind_audit lo dejamos expuesto al coordinador.
    if blind_audit:
        coordinator_tools = mcp_tools
        subagent_tools = [t for t in mcp_tools if t.name != "compare_sql_results"]
    else:
        coordinator_tools = [t for t in mcp_tools if t.name != "compare_sql_results"]
        subagent_tools = coordinator_tools

    llm = build_chat_model(resolved_model)

    # Backend apuntando a PROJECT_ROOT para que pueda leer skills/ y escribir en outputs/
    backend = FilesystemBackend(root_dir=str(PROJECT_ROOT), virtual_mode=True)

    skill_paths = ["/skills/"] if use_skill else []

    if blind_audit:
        auditor_subagent: dict[str, Any] = {
            "name": "blind-auditor",
            "description": (
                "Auditor independiente CIEGO: recibe ÚNICAMENTE la pregunta de negocio (sin SQL ni números "
                "previos), construye su propia consulta SQL desde cero y devuelve su SQL y cifras verificadas."
            ),
            "system_prompt": BLIND_AUDITOR_PROMPT,
            "tools": subagent_tools,
            "model": llm,
            **({"skills": skill_paths} if use_skill else {}),
        }
        coord_prompt = BLIND_COORDINATOR_PROMPT
    else:
        auditor_subagent = {
            "name": "auditor",
            "description": (
                "Revisa de forma independiente las consultas SQL y cifras preliminares para detectar "
                "fan-out, mal uso de IDs, meses incompletos o discrepancias numéricas."
            ),
            "system_prompt": AUDITOR_PROMPT,
            "tools": subagent_tools,
            "model": llm,
            **({"skills": skill_paths} if use_skill else {}),
        }
        coord_prompt = COORDINATOR_PROMPT

    subagents: list[dict[str, Any]] = [
        {
            "name": "sql-analyst",
            "description": (
                "Explora el esquema de olist.db, ejecuta consultas SQL de solo lectura vía FastMCP, "
                "guarda tablas CSV y genera gráficos PNG."
            ),
            "system_prompt": SQL_ANALYST_PROMPT,
            "tools": subagent_tools,
            "model": llm,
            **({"skills": skill_paths} if use_skill else {}),
        },
        auditor_subagent,
    ]

    kwargs: dict[str, Any] = {
        "model": llm,
        "tools": coordinator_tools,
        "system_prompt": coord_prompt,
        "subagents": subagents,
        "backend": backend,
    }
    if use_skill:
        kwargs["skills"] = skill_paths

    agent = create_deep_agent(**kwargs)
    return agent, resolved_model


async def run_question(
    question: str,
    model_name: str | None = None,
    use_skill: bool = True,
    blind_audit: bool = False,
    save_report: str = "",
    run_id_tag: str = "",
) -> dict[str, Any]:
    agent, resolved_model = await build_olist_deep_agent(
        model_name=model_name,
        use_skill=use_skill,
        blind_audit=blind_audit,
    )
    if blind_audit:
        mode = "deepagent_blind_audit"
    else:
        mode = "deepagent_full" if use_skill else "deepagent_no_skill"
    run_name = f"{mode}:{run_id_tag}" if run_id_tag else mode
    tags = ["olist", mode, resolved_model]
    if run_id_tag:
        tags.append(run_id_tag)

    t0 = time.perf_counter()
    result = await agent.ainvoke(
        {"messages": [{"role": "user", "content": question}]},
        config={
            "recursion_limit": 70,
            "run_name": run_name,
            "tags": tags,
            "metadata": {
                "mode": mode,
                "use_skill": use_skill,
                "blind_audit": blind_audit,
                "model": resolved_model,
                "question_id": run_id_tag or "ad_hoc",
            },
        },
    )
    elapsed = time.perf_counter() - t0
    answer = extract_final_text(result)
    trace = summarize_trace(result)

    report_path = None
    if save_report:
        reports_dir = OUTPUTS_DIR / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        fname = save_report if save_report.endswith(".md") else f"{save_report}.md"
        report_path = reports_dir / fname
        report_path.write_text(
            f"# Reporte Analítico — Olist DeepAgent\n\n"
            f"- **Pregunta:** {question}\n"
            f"- **Modelo:** `{resolved_model}`\n"
            f"- **Skill Olist activa:** `{use_skill}`\n"
            f"- **Duración:** {elapsed:.1f}s | **Tool calls:** {trace['tool_call_count']}\n\n"
            f"---\n\n{answer}\n",
            encoding="utf-8",
        )

    return {
        "question": question,
        "model": resolved_model,
        "use_skill": use_skill,
        "elapsed_s": round(elapsed, 2),
        "answer": answer,
        "trace": trace,
        "report_path": str(report_path) if report_path else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente Analista de Datos Olist (DeepAgents + FastMCP)")
    parser.add_argument("question", help="Pregunta de negocio a responder sobre olist.db")
    parser.add_argument("--model", default=None, help="Override del modelo (ej. openai:gpt-4.1-mini)")
    parser.add_argument(
        "--no-skill",
        action="store_true",
        help="Desactiva skills/olist-analyst/SKILL.md (modo ablación)",
    )
    parser.add_argument(
        "--blind-audit",
        action="store_true",
        help="Activa protocolo de auditoría ciega + comparación determinista en Python (compare_sql_results)",
    )
    parser.add_argument(
        "--save-report",
        default="",
        help="Guarda el reporte Markdown en outputs/reports/<nombre>.md",
    )
    args = parser.parse_args()

    console = Console()
    if args.blind_audit:
        mode_label = "DeepAgent AUDITORÍA CIEGA (Skill + Blind Auditor + compare_sql_results)"
    elif args.no_skill:
        mode_label = "DeepAgent SIN Skill"
    else:
        mode_label = "DeepAgent COMPLETO (con Skill + Auditor)"
    console.print(f"[bold cyan]Modo:[/bold cyan] {mode_label}")
    console.print(f"[bold cyan]Pregunta:[/bold cyan] {args.question}\n")

    out = asyncio.run(
        run_question(
            question=args.question,
            model_name=args.model,
            use_skill=not args.no_skill,
            blind_audit=args.blind_audit,
            save_report=args.save_report,
        )
    )

    console.print(Markdown(out["answer"]))
    console.print(
        f"\n[dim]Tiempo: {out['elapsed_s']}s | "
        f"Tool calls: {out['trace']['tool_call_count']} | "
        f"Tokens in/out: {out['trace']['input_tokens']}/{out['trace']['output_tokens']}[/dim]"
    )
    if out["report_path"]:
        console.print(f"[green]Reporte guardado en:[/green] {out['report_path']}")


if __name__ == "__main__":
    main()
