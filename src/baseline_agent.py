"""Agente Baseline (ReAct simple) para comparar contra el harness de DeepAgents.

Usa el mismo LLM y las mismas tools de FastMCP sobre olist.db, pero SIN:
- Planning (write_todos)
- Subagentes aislados (sin auditor independiente)
- Skill de dominio (`skills/olist-analyst/SKILL.md`)

Uso CLI:
    uv run python -m src.baseline_agent "¿Cuál es la tasa de clientes recurrentes en Olist?"
"""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from rich.console import Console
from rich.markdown import Markdown

from src.agent import (
    OUTPUTS_DIR,
    build_chat_model,
    extract_final_text,
    get_model_name,
    summarize_trace,
)
from src.mcp_client import load_olist_mcp_tools

BASELINE_PROMPT = (
    "Sos un asistente de análisis de datos. Usá las herramientas SQL disponibles para responder "
    "la pregunta del usuario sobre la base de datos Olist de forma clara y en español."
)


async def run_baseline_question(
    question: str,
    model_name: str | None = None,
    db_path: Path | None = None,
    outputs_dir: Path | None = None,
    run_id_tag: str = "",
) -> dict[str, Any]:
    resolved_model = get_model_name(model_name)
    out_dir = (outputs_dir or OUTPUTS_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    mcp_tools = await load_olist_mcp_tools(db_path=db_path, outputs_dir=out_dir)
    llm = build_chat_model(resolved_model)

    agent = create_agent(
        model=llm,
        tools=mcp_tools,
        system_prompt=BASELINE_PROMPT,
    )

    mode = "baseline_react"
    run_name = f"{mode}:{run_id_tag}" if run_id_tag else mode
    tags = ["olist", mode, resolved_model]
    if run_id_tag:
        tags.append(run_id_tag)

    t0 = time.perf_counter()
    result = await agent.ainvoke(
        {"messages": [{"role": "user", "content": question}]},
        config={
            "recursion_limit": 30,
            "run_name": run_name,
            "tags": tags,
            "metadata": {
                "mode": mode,
                "use_skill": False,
                "model": resolved_model,
                "question_id": run_id_tag or "ad_hoc",
            },
        },
    )
    elapsed = time.perf_counter() - t0

    return {
        "question": question,
        "model": resolved_model,
        "mode": "baseline_react",
        "elapsed_s": round(elapsed, 2),
        "answer": extract_final_text(result),
        "trace": summarize_trace(result),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente Baseline ReAct sobre Olist (FastMCP)")
    parser.add_argument("question", help="Pregunta de negocio a responder")
    parser.add_argument("--model", default=None, help="Override del modelo LLM")
    args = parser.parse_args()

    console = Console()
    console.print("[bold yellow]Modo:[/bold yellow] Baseline ReAct simple (sin DeepAgents ni Skill)")
    console.print(f"[bold yellow]Pregunta:[/bold yellow] {args.question}\n")

    out = asyncio.run(run_baseline_question(question=args.question, model_name=args.model))
    console.print(Markdown(out["answer"]))
    console.print(
        f"\n[dim]Tiempo: {out['elapsed_s']}s | "
        f"Tool calls: {out['trace']['tool_call_count']} | "
        f"Tokens in/out: {out['trace']['input_tokens']}/{out['trace']['output_tokens']}[/dim]"
    )


if __name__ == "__main__":
    main()
