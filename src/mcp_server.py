"""Servidor FastMCP para análisis de datos read-only sobre Olist SQLite.

Expone:
- Tools:
    * list_tables: lista tablas y cantidad de filas.
    * describe_table: muestra columnas, tipos y 3 filas de ejemplo.
    * run_sql_readonly: ejecuta SQL solo lectura, guarda CSV opcional y devuelve vista previa.
    * create_chart: genera gráficos PNG (bar, barh, line, scatter, hist) desde un CSV.
- Resource:
    * olist://schema: resumen compacto de todas las tablas y columnas.

Se lanza automáticamente por el agente vía transporte `stdio`, o manualmente para pruebas:
    uv run python src/mcp_server.py
"""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import pandas as pd
from fastmcp import FastMCP

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("OLIST_DB_PATH", PROJECT_ROOT / "data" / "olist.db")).resolve()
OUTPUTS_DIR = Path(os.environ.get("OLIST_OUTPUTS_DIR", PROJECT_ROOT / "outputs")).resolve()
TABLES_DIR = OUTPUTS_DIR / "tables"
CHARTS_DIR = OUTPUTS_DIR / "charts"

FORBIDDEN_SQL_PATTERN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)

mcp = FastMCP("olist-analytics-mcp")


def _connect_readonly() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"No existe la base SQLite en {DB_PATH}. "
            "Ejecutá primero: uv run python scripts/download_and_build_db.py"
        )
    uri = f"file:{DB_PATH}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _sanitize_name(name: str, default: str = "query_result") -> str:
    clean = re.sub(r"[^a-zA-Z0-9_\-]", "_", name.strip())
    return clean or default


def _df_to_markdown(df: pd.DataFrame, max_rows: int) -> str:
    preview = df.head(max_rows)
    if preview.empty:
        return "(0 filas devueltas)"
    cols = [str(c) for c in preview.columns]
    header = "| " + " | ".join(cols) + " |"
    sep = "| " + " | ".join(["---"] * len(cols)) + " |"
    rows = []
    for _, row in preview.iterrows():
        vals = []
        for v in row:
            if pd.isna(v):
                vals.append("NULL")
            elif isinstance(v, float):
                vals.append(f"{v:,.4f}".rstrip("0").rstrip("."))
            else:
                s = str(v).replace("\n", " ").replace("|", "\\|")
                vals.append(s[:60] + ("..." if len(s) > 60 else ""))
        rows.append("| " + " | ".join(vals) + " |")
    return "\n".join([header, sep, *rows])


@mcp.resource("olist://schema")
def get_schema_resource() -> str:
    """Devuelve el esquema completo de la base de datos Olist."""
    with _connect_readonly() as conn:
        tables = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
            ).fetchall()
        ]
        lines = ["# Esquema de Olist SQLite\n"]
        for t in tables:
            count = conn.execute(f'SELECT COUNT(*) AS n FROM "{t}";').fetchone()["n"]
            cols = conn.execute(f'PRAGMA table_info("{t}");').fetchall()
            col_str = ", ".join(f"{c['name']} ({c['type']})" for c in cols)
            lines.append(f"- **{t}** ({count:,} filas): {col_str}")
        return "\n".join(lines)


@mcp.tool()
def list_tables() -> str:
    """Lista todas las tablas disponibles en la base de datos Olist y su cantidad de filas."""
    with _connect_readonly() as conn:
        tables = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
            ).fetchall()
        ]
        rows = []
        for t in tables:
            count = conn.execute(f'SELECT COUNT(*) AS n FROM "{t}";').fetchone()["n"]
            rows.append(f"- `{t}`: {count:,} filas")
        return "Tablas disponibles en olist.db:\n" + "\n".join(rows)


@mcp.tool()
def describe_table(table_name: str) -> str:
    """Muestra las columnas, tipos de datos y 3 filas de ejemplo de una tabla de Olist.

    Args:
        table_name: Nombre exacto de la tabla (por ejemplo: 'orders', 'order_items').
    """
    with _connect_readonly() as conn:
        valid_tables = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
        }
        if table_name not in valid_tables:
            return (
                f"Error: la tabla '{table_name}' no existe. "
                f"Tablas válidas: {sorted(valid_tables)}"
            )

        cols = conn.execute(f'PRAGMA table_info("{table_name}");').fetchall()
        col_lines = [f"- `{c['name']}` ({c['type'] or 'TEXT'})" for c in cols]
        sample_df = pd.read_sql_query(f'SELECT * FROM "{table_name}" LIMIT 3;', conn)
        return (
            f"### Tabla `{table_name}`\n\n"
            f"**Columnas:**\n" + "\n".join(col_lines) + "\n\n"
            f"**Muestra (3 filas):**\n{_df_to_markdown(sample_df, max_rows=3)}"
        )


def _validate_readonly_sql(sql: str) -> tuple[str | None, str | None]:
    """Valida que el SQL sea estrictamente solo lectura. Devuelve (cleaned_sql, error_msg)."""
    cleaned = sql.strip().rstrip(";")
    if not cleaned:
        return None, "Error: la consulta SQL está vacía."
    first_token_sql = re.sub(r"^(--[^\n]*\n|\s)+", "", cleaned)
    if not re.match(r"^(SELECT|WITH|EXPLAIN)\b", first_token_sql, re.IGNORECASE):
        return None, "Error de seguridad: solo se permiten consultas de lectura (SELECT / WITH)."
    if FORBIDDEN_SQL_PATTERN.search(cleaned):
        return None, "Error de seguridad: la consulta contiene palabras clave de escritura no permitidas."
    if ";" in cleaned:
        return None, "Error de seguridad: no se permiten múltiples sentencias separadas por ';'."
    return cleaned, None


@mcp.tool()
def run_sql_readonly(sql: str, save_as: str = "", max_rows: int = 30) -> str:
    """Ejecuta una consulta SQL de SOLO LECTURA (SELECT / WITH) contra olist.db.

    Args:
        sql: Consulta SQL válida para SQLite (solo SELECT o WITH).
        save_as: Nombre opcional (sin extensión) para guardar el resultado completo en
                 `outputs/tables/<save_as>.csv` y poder usarlo luego para gráficos o auditoría.
        max_rows: Máximo de filas a mostrar en la respuesta (por defecto 30, tope 100).
    """
    cleaned, err = _validate_readonly_sql(sql)
    if err or not cleaned:
        return err or "Error: SQL inválido."

    capped_rows = max(1, min(int(max_rows), 100))

    try:
        with _connect_readonly() as conn:
            df = pd.read_sql_query(cleaned, conn)
    except Exception as exc:
        return f"Error ejecutando SQL: {exc}\nConsulta recibida:\n```sql\n{cleaned}\n```"

    saved_note = ""
    if save_as.strip():
        TABLES_DIR.mkdir(parents=True, exist_ok=True)
        fname = _sanitize_name(save_as) + ".csv"
        out_path = TABLES_DIR / fname
        df.to_csv(out_path, index=False)
        rel_path = out_path.relative_to(PROJECT_ROOT)
        saved_note = f"\nArchivo CSV guardado en: `{rel_path}`"

    trunc_note = ""
    if len(df) > capped_rows:
        trunc_note = f" (mostrando las primeras {capped_rows} de {len(df):,} filas)"

    return (
        f"Consulta exitosa: **{len(df):,} filas** x **{len(df.columns)} columnas**{trunc_note}."
        f"{saved_note}\n\n"
        f"{_df_to_markdown(df, max_rows=capped_rows)}"
    )


@mcp.tool()
def compare_sql_results(
    sql_a: str,
    sql_b: str,
    label_a: str = "sql_analyst",
    label_b: str = "blind_auditor",
    rtol: float = 0.005,
) -> str:
    """Compara de forma DETERMINISTA en Python los resultados de dos consultas SQL independientes.

    Pensada para auditoría ciega: ejecuta ambas consultas read-only sobre olist.db,
    compara cantidad de filas y valores numéricos (dentro de tolerancia relativa `rtol`),
    y devuelve veredicto objetivo `MATCH` o `MISMATCH` con las diferencias exactas.

    Args:
        sql_a: Consulta SQL producida por el analista principal.
        sql_b: Consulta SQL producida independientemente por el auditor ciego.
        label_a: Etiqueta descriptiva para la consulta A.
        label_b: Etiqueta descriptiva para la consulta B.
        rtol: Tolerancia relativa para comparar números flotantes (por defecto 0.5%).
    """
    clean_a, err_a = _validate_readonly_sql(sql_a)
    if err_a or not clean_a:
        return f"ERROR en `{label_a}`: {err_a}"
    clean_b, err_b = _validate_readonly_sql(sql_b)
    if err_b or not clean_b:
        return f"ERROR en `{label_b}`: {err_b}"

    try:
        with _connect_readonly() as conn:
            df_a = pd.read_sql_query(clean_a, conn)
            df_b = pd.read_sql_query(clean_b, conn)
    except Exception as exc:
        return f"ERROR ejecutando SQL en compare_sql_results: {exc}"

    import numbers

    def _extract_numeric_values(df: pd.DataFrame) -> list[tuple[str, float]]:
        vals: list[tuple[str, float]] = []
        if len(df) == 1:
            for col in df.columns:
                v = df.iloc[0][col]
                if pd.notna(v) and isinstance(v, numbers.Number) and not isinstance(v, bool):
                    vals.append((str(col), float(v)))
        return vals

    issues: list[str] = []
    if len(df_a) != len(df_b):
        issues.append(f"Cantidad de filas distinta: `{label_a}`={len(df_a)} vs `{label_b}`={len(df_b)}.")

    # Comparación de métricas escalares (caso típico de 1 fila agregada)
    if len(df_a) == 1 and len(df_b) == 1:
        nums_a = _extract_numeric_values(df_a)
        nums_b = _extract_numeric_values(df_b)
        # Verificamos si todos los valores numéricos de A encuentran un valor equivalente en B (y viceversa)
        unmatched_a = []
        for col_a, va in nums_a:
            if not any(abs(va - vb) <= max(1e-6, rtol * max(abs(va), abs(vb))) for _, vb in nums_b):
                unmatched_a.append(f"{col_a}={va:,.4f}".rstrip("0").rstrip("."))
        unmatched_b = []
        for col_b, vb in nums_b:
            if not any(abs(vb - va) <= max(1e-6, rtol * max(abs(va), abs(vb))) for _, va in nums_a):
                unmatched_b.append(f"{col_b}={vb:,.4f}".rstrip("0").rstrip("."))
        if unmatched_a or unmatched_b:
            issues.append(
                "Discrepancia numérica detectada entre ambas consultas:\n"
                f"  - Valores en `{label_a}` sin equivalente en `{label_b}`: {unmatched_a or 'ninguno'}\n"
                f"  - Valores en `{label_b}` sin equivalente en `{label_a}`: {unmatched_b or 'ninguno'}"
            )
    elif len(df_a) == len(df_b) and len(df_a) > 1:
        # Comparar totales de columnas numéricas si son tablas multi-fila
        num_cols_a = [c for c in df_a.columns if pd.api.types.is_numeric_dtype(df_a[c])]
        num_cols_b = [c for c in df_b.columns if pd.api.types.is_numeric_dtype(df_b[c])]
        sums_a = [float(df_a[c].sum()) for c in num_cols_a]
        sums_b = [float(df_b[c].sum()) for c in num_cols_b]
        for c, sa in zip(num_cols_a, sums_a):
            if not any(abs(sa - sb) <= max(1e-6, rtol * max(abs(sa), abs(sb))) for sb in sums_b):
                issues.append(f"Suma de `{c}` en `{label_a}` ({sa:,.2f}) no coincide con ninguna columna numérica de `{label_b}`.")

    verdict = "MATCH" if not issues else "MISMATCH"
    issue_block = "\n".join(f"- {x}" for x in issues) if issues else "- Todas las métricas numéricas coinciden dentro de la tolerancia."

    return (
        f"## Veredicto determinista (Python): **{verdict}**\n\n"
        f"**Diagnóstico:**\n{issue_block}\n\n"
        f"### Resultado `{label_a}` ({len(df_a)} filas):\n{_df_to_markdown(df_a, max_rows=15)}\n\n"
        f"### Resultado `{label_b}` ({len(df_b)} filas):\n{_df_to_markdown(df_b, max_rows=15)}"
    )


@mcp.tool()
def create_chart(
    csv_path: str,
    chart_type: str,
    x_col: str,
    y_col: str,
    title: str,
    output_name: str,
    hue_col: str = "",
    top_n: int = 0,
) -> str:
    """Genera un gráfico PNG profesional a partir de un CSV guardado en outputs/tables/.

    Args:
        csv_path: Ruta relativa o absoluta al CSV (ej. 'outputs/tables/top_categories.csv').
        chart_type: Tipo de gráfico: 'bar', 'barh', 'line', 'scatter' o 'hist'.
        x_col: Columna para el eje X.
        y_col: Columna para el eje Y (en 'hist' puede quedar vacío '').
        title: Título descriptivo del gráfico.
        output_name: Nombre del archivo de salida sin extensión (ej. 'top_categorias').
        hue_col: Columna opcional para agrupar por color.
        top_n: Si es > 0, limita el gráfico a las primeras N filas del CSV.
    """
    resolved = Path(csv_path)
    if not resolved.is_absolute():
        resolved = (PROJECT_ROOT / resolved).resolve()

    if not resolved.exists():
        return f"Error: no se encontró el archivo CSV en `{csv_path}`."

    try:
        df = pd.read_csv(resolved)
    except Exception as exc:
        return f"Error leyendo CSV `{csv_path}`: {exc}"

    if df.empty:
        return f"Error: el CSV `{csv_path}` está vacío."

    if x_col not in df.columns:
        return f"Error: columna x_col='{x_col}' no existe. Disponibles: {list(df.columns)}"
    if chart_type != "hist" and y_col not in df.columns:
        return f"Error: columna y_col='{y_col}' no existe. Disponibles: {list(df.columns)}"
    if hue_col and hue_col not in df.columns:
        return f"Error: columna hue_col='{hue_col}' no existe. Disponibles: {list(df.columns)}"

    if top_n and top_n > 0:
        df = df.head(int(top_n))

    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    mpl_cache = OUTPUTS_DIR / ".mplcache"
    mpl_cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(mpl_cache))

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import seaborn as sns

    out_file = CHARTS_DIR / (_sanitize_name(output_name, "chart") + ".png")

    sns.set_theme(style="whitegrid", palette="deep")
    fig, ax = plt.subplots(figsize=(10, 5.5))

    try:
        ct = chart_type.lower().strip()
        hue = hue_col if hue_col else None
        if ct == "bar":
            sns.barplot(data=df, x=x_col, y=y_col, hue=hue, ax=ax)
            ax.tick_params(axis="x", rotation=35)
        elif ct == "barh":
            sns.barplot(data=df, y=x_col, x=y_col, hue=hue, ax=ax)
        elif ct == "line":
            sns.lineplot(data=df, x=x_col, y=y_col, hue=hue, marker="o", ax=ax)
            ax.tick_params(axis="x", rotation=45)
        elif ct == "scatter":
            sns.scatterplot(data=df, x=x_col, y=y_col, hue=hue, ax=ax)
        elif ct == "hist":
            sns.histplot(data=df, x=x_col, hue=hue, kde=True, ax=ax)
        else:
            plt.close(fig)
            return f"Error: chart_type='{chart_type}' inválido. Usá: bar, barh, line, scatter, hist."

        ax.set_title(title, fontsize=13, fontweight="bold", pad=12)
        fig.tight_layout()
        fig.savefig(out_file, dpi=150)
    finally:
        plt.close(fig)

    rel_out = out_file.relative_to(PROJECT_ROOT)
    return f"Gráfico guardado exitosamente en `{rel_out}`."


if __name__ == "__main__":
    mcp.run(transport="stdio", show_banner=False)
