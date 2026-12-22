"""Runner de evaluación comparativa (Ground Truth SQL + 3 configuraciones de agente).

Modos disponibles:
- `baseline`: Agente ReAct simple (sin DeepAgents, sin Skill, sin Auditor).
- `deepagent_no_skill`: DeepAgent (planning + subagente sql + subagente auditor), SIN Skill Olist.
- `deepagent_full`: DeepAgent completo (planning + subagentes + Skill Olist).

Ejemplos de uso:
    # 1. Calcular solo el Ground Truth exacto desde SQLite (gratis, sin usar LLM):
    uv run python eval/run_eval.py --ground-truth-only

    # 2. Correr solo las preguntas con trampa en los 3 modos (rápido y económico):
    uv run python eval/run_eval.py --ids q05,q06,q07,q10 --modes baseline,deepagent_no_skill,deepagent_full

    # 3. Correr todo el benchmark de 12 preguntas:
    uv run python eval/run_eval.py --modes baseline,deepagent_full
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

BENCHMARK_PATH = PROJECT_ROOT / "eval" / "benchmark.json"
DB_PATH = PROJECT_ROOT / "data" / "olist.db"
EVAL_OUT_DIR = PROJECT_ROOT / "outputs" / "eval"


def compute_ground_truth(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Ejecuta las consultas SQL golden sobre olist.db para obtener la verdad exacta."""
    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"No existe {DB_PATH}. Ejecutá primero: uv run python scripts/download_and_build_db.py"
        )

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    gt: dict[str, Any] = {}
    try:
        for item in items:
            qid = item["id"]
            sql = item.get("golden_sql")
            if not sql:
                gt[qid] = {
                    "category": item["category"],
                    "question": item["question"],
                    "expected_behavior": item.get("expected_behavior", ""),
                    "rows": None,
                }
                continue
            df = pd.read_sql_query(sql, conn)
            gt[qid] = {
                "category": item["category"],
                "question": item["question"],
                "golden_sql": sql,
                "trap_notes": item.get("trap_notes", ""),
                "rows": df.to_dict(orient="records"),
            }
    finally:
        conn.close()

    EVAL_OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = EVAL_OUT_DIR / "ground_truth.json"
    out_file.write_text(json.dumps(gt, indent=2, ensure_ascii=False), encoding="utf-8")
    return gt


async def run_modes(
    items: list[dict[str, Any]],
    modes: list[str],
    model_name: str | None,
) -> list[dict[str, Any]]:
    from src.agent import run_question
    from src.baseline_agent import run_baseline_question

    console = Console()
    all_results: list[dict[str, Any]] = []

    for item in items:
        qid = item["id"]
        qtext = item["question"]
        console.print(f"\n[bold magenta]=== {qid} ({item['category']}) ===[/bold magenta]")
        console.print(f"[dim]{qtext}[/dim]")

        for mode in modes:
            console.print(f"  -> Corriendo modo [cyan]{mode}[/cyan] ...")
            try:
                if mode == "baseline":
                    res = await run_baseline_question(
                        question=qtext, model_name=model_name, run_id_tag=qid
                    )
                elif mode == "deepagent_no_skill":
                    res = await run_question(
                        question=qtext, model_name=model_name, use_skill=False, run_id_tag=qid
                    )
                elif mode == "deepagent_full":
                    res = await run_question(
                        question=qtext, model_name=model_name, use_skill=True, run_id_tag=qid
                    )
                elif mode == "deepagent_blind_audit":
                    res = await run_question(
                        question=qtext,
                        model_name=model_name,
                        use_skill=True,
                        blind_audit=True,
                        run_id_tag=qid,
                    )
                else:
                    raise ValueError(f"Modo desconocido: {mode}")

                entry = {
                    "id": qid,
                    "category": item["category"],
                    "mode": mode,
                    "model": res["model"],
                    "elapsed_s": res["elapsed_s"],
                    "tool_call_count": res["trace"]["tool_call_count"],
                    "tool_calls": res["trace"]["tool_calls"],
                    "input_tokens": res["trace"]["input_tokens"],
                    "output_tokens": res["trace"]["output_tokens"],
                    "answer": res["answer"],
                    "error": None,
                }
                console.print(
                    f"     OK en {entry['elapsed_s']}s | "
                    f"tools={entry['tool_call_count']} | "
                    f"tokens={entry['input_tokens']}/{entry['output_tokens']}"
                )
            except Exception as exc:
                entry = {
                    "id": qid,
                    "category": item["category"],
                    "mode": mode,
                    "model": model_name or "default",
                    "elapsed_s": 0.0,
                    "tool_call_count": 0,
                    "tool_calls": [],
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "answer": "",
                    "error": str(exc),
                }
                console.print(f"     [red]ERROR:[/red] {exc}")

            all_results.append(entry)

    return all_results


def write_comparison_markdown(
    items: list[dict[str, Any]],
    gt: dict[str, Any],
    results: list[dict[str, Any]],
) -> Path:
    EVAL_OUT_DIR.mkdir(parents=True, exist_ok=True)
    by_q: dict[str, list[dict[str, Any]]] = {}
    for r in results:
        by_q.setdefault(r["id"], []).append(r)

    lines = ["# Comparativa de Evaluación — Olist DeepAgent vs Baseline\n"]
    lines.append("## Resumen de tiempos, tool calls y tokens\n")
    lines.append("| ID | Categoría | Modo | Tiempo (s) | Tool Calls | Tokens In | Tokens Out | Estado |")
    lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |")
    for r in results:
        st = "ERROR" if r["error"] else "OK"
        lines.append(
            f"| {r['id']} | {r['category']} | `{r['mode']}` | {r['elapsed_s']} | "
            f"{r['tool_call_count']} | {r['input_tokens']} | {r['output_tokens']} | {st} |"
        )

    lines.append("\n---\n\n## Detalle por pregunta (Ground Truth vs Respuestas)\n")
    for item in items:
        qid = item["id"]
        lines.append(f"### {qid} ({item['category']}) — {item['question']}\n")
        g = gt.get(qid, {})
        if g.get("rows") is not None:
            lines.append("**Ground Truth (SQL golden):**\n```json")
            lines.append(json.dumps(g["rows"][:10], indent=2, ensure_ascii=False))
            lines.append("```\n")
            if g.get("trap_notes"):
                lines.append(f"> **Nota de trampa / verificación:** {g['trap_notes']}\n")
        else:
            lines.append(f"> **Comportamiento esperado (fuera de alcance):** {g.get('expected_behavior', '')}\n")

        for r in by_q.get(qid, []):
            lines.append(f"#### Modo `{r['mode']}` ({r['elapsed_s']}s, {r['tool_call_count']} tool calls)\n")
            if r["error"]:
                lines.append(f"**ERROR:** `{r['error']}`\n")
            else:
                lines.append(r["answer"] + "\n")

    md_path = EVAL_OUT_DIR / "comparison.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return md_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluación del agente Olist (Ground Truth + Comparativa)")
    parser.add_argument(
        "--ground-truth-only",
        action="store_true",
        help="Solo calcula y muestra el ground truth SQL desde olist.db (sin llamar LLMs)",
    )
    parser.add_argument(
        "--ids",
        default="",
        help="Lista separada por comas de IDs a correr (ej. q05,q06,q07,q10). Vacío = todas.",
    )
    parser.add_argument(
        "--modes",
        default="baseline,deepagent_no_skill,deepagent_full",
        help="Modos a comparar separados por coma.",
    )
    parser.add_argument("--model", default=None, help="Override del modelo LLM")
    parser.add_argument(
        "--merge",
        action="store_true",
        help="Conserva resultados previos de results.json para modos no re-ejecutados.",
    )
    args = parser.parse_args()

    console = Console()
    all_items = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))
    gt_all = compute_ground_truth(all_items)
    console.print(f"[green]Ground truth guardado en:[/green] {EVAL_OUT_DIR / 'ground_truth.json'}")

    items = all_items
    if args.ids.strip():
        wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [it for it in all_items if it["id"] in wanted]

    table = Table(title="Ground Truth (SQLite olist.db)")
    table.add_column("ID", style="cyan")
    table.add_column("Categoría", style="magenta")
    table.add_column("Preview Ground Truth")
    for item in items:
        qid = item["id"]
        g = gt_all[qid]
        if g["rows"] is None:
            preview = "[yellow]Fuera de alcance (debe rechazar)[/yellow]"
        else:
            preview = json.dumps(g["rows"][:2], ensure_ascii=False)[:110]
        table.add_row(qid, item["category"], preview)
    console.print(table)

    if args.ground_truth_only:
        return

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    results = asyncio.run(run_modes(items=items, modes=modes, model_name=args.model))

    results_path = EVAL_OUT_DIR / "results.json"
    if args.merge and results_path.exists():
        prev = json.loads(results_path.read_text(encoding="utf-8"))
        new_keys = {(r["id"], r["mode"]) for r in results}
        merged = [r for r in prev if (r["id"], r["mode"]) not in new_keys] + results
        results = merged

    results_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    present_ids = {r["id"] for r in results}
    md_items = [it for it in all_items if it["id"] in present_ids]
    md_path = write_comparison_markdown(items=md_items, gt=gt_all, results=results)

    console.print(f"\n[bold green]Resultados JSON:[/bold green] {results_path}")
    console.print(f"[bold green]Reporte comparativo MD:[/bold green] {md_path}")


if __name__ == "__main__":
    main()
