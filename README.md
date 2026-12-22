# Agente Analista de Datos sobre Olist E-Commerce (DeepAgents + FastMCP)

Trabajo Práctico del **Seminario 2 (DUIA — UNICEN, 2026)** — **Opción 4: Implementar un agente (harness) custom con DeepAgents**.

## Qué hace este proyecto

Implementa un **harness especializado de análisis de datos** sobre el dataset real de e-commerce brasileño **Olist** (~100.000 órdenes en 9 tablas relacionales en SQLite), comparando un agente ReAct simple contra tres variantes en DeepAgents con trazabilidad completa en **LangSmith**:

1. **Servidor FastMCP (`src/mcp_server.py`)**: servidor MCP local sobre `stdio` conectado vía `MultiServerMCPClient` (`src/mcp_client.py`). Expone el recurso `olist://schema` y 5 herramientas:
   - `list_tables` y `describe_table`: inspección del esquema y muestra de filas.
   - `run_sql_readonly`: ejecución SQL estrictamente solo lectura (`mode=ro`, bloqueo de DDL/DML) con guardado opcional en CSV.
   - `compare_sql_results`: comparador determinista en Python (`MATCH` / `MISMATCH`) para auditoría ciega de dos consultas SQL independientes.
   - `create_chart`: generación de gráficos PNG limpios (`bar`, `barh`, `line`, `scatter`, `hist`).
2. **Harness DeepAgents (`src/agent.py`)**:
   - **Coordinador (`create_deep_agent`)** con `FilesystemBackend` y carga bajo demanda de la Skill `skills/olist-analyst/SKILL.md` (5 trampas reales de Olist y reglas anti-alucinación).
   - **Subagentes aislados**: `sql-analyst` (explora esquema, ejecuta SQL y grafica) y `auditor` / `blind-auditor` (revisa independientemente o resuelve desde cero sin ver cifras previas para eliminar sesgo de confirmación).
3. **Evaluación objetiva (`eval/`)**: benchmark de **12 preguntas** (4 directas, 5 con trampas reales y 3 fuera de alcance) con **Ground Truth SQL exacto** para comparar **4 configuraciones**:
   - `baseline`: agente ReAct simple (`src/baseline_agent.py`), sin DeepAgents, sin Skill ni auditor.
   - `deepagent_no_skill`: harness DeepAgents sin Skill de dominio.
   - `deepagent_full`: harness DeepAgents + `SKILL.md` + auditor clásico.
   - `deepagent_blind_audit`: harness DeepAgents + `SKILL.md` + auditor ciego (`blind-auditor`) + `compare_sql_results`.

---

## Estructura del repositorio

```text
tp-olist-deepagent/
├── data/                        # Generada localmente (CSVs de Kaggle + olist.db)
├── eval/
│   ├── benchmark.json           # 12 preguntas con SQL golden y criterios
│   └── run_eval.py              # Runner comparativo (--ground-truth-only, --merge)
├── scripts/
│   ├── download_and_build_db.py # Descarga Olist (kagglehub) y crea data/olist.db
│   └── test_setup.py            # Smoke test local sin consumir API de LLM
├── skills/
│   └── olist-analyst/SKILL.md   # Reglas de negocio y trampas de Olist (v2)
├── src/
│   ├── mcp_server.py            # Servidor FastMCP read-only sobre SQLite
│   ├── mcp_client.py            # Cliente MultiServerMCPClient (stdio)
│   ├── agent.py                 # Harness DeepAgents (--no-skill, --blind-audit)
│   └── baseline_agent.py        # Agente ReAct simple de referencia
├── Informe_TP_Seminario2_Olist_DeepAgent.pdf
├── .env.example
└── pyproject.toml
```

---

## Instalación rápida

Requisitos: **Python 3.12**, **`uv`** y una API key de LLM (por defecto Google AI Studio).

### 1. Instalar dependencias
```bash
cd tp-olist-deepagent
uv sync
```

### 2. Configurar `.env` (LLM + LangSmith)
```bash
cp .env.example .env
```
- **LLM:** por defecto usa `google_genai:gemini-3.5-flash-lite` (también soporta `openai:gpt-4.1-mini` o `anthropic:claude-haiku-4-5` cambiando `LLM_MODEL`).
- **LangSmith (opcional, recomendado):** creá una Personal Access Token en https://smith.langchain.com y configurá `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY` y `LANGSMITH_PROJECT=duia-olist-deepagent` (si tu cuenta está en Europa, agregá `LANGSMITH_ENDPOINT=https://eu.api.smith.langchain.com`). Cada corrida se etiqueta automáticamente con `run_name` y `tags`.

### 3. Descargar Olist y construir `data/olist.db`
```bash
uv run python scripts/download_and_build_db.py
```
*(Si Kaggle requiere login manual, descargá `archive.zip` desde https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce, descomprimí los 9 CSVs en `data/raw/` y volvé a correr el script).*

### 4. Verificar entorno local (gratis, sin llamadas a LLM)
```bash
uv run python scripts/test_setup.py
uv run python eval/run_eval.py --ground-truth-only
```

---

## Uso

### Consultar a los agentes por CLI
```bash
# Baseline ReAct
uv run python -m src.baseline_agent "¿Cuántos clientes únicos compraron en Olist (pedidos delivered) y qué porcentaje son recurrentes?"

# DeepAgent con Skill + Auditor clásico
uv run python -m src.agent "¿Cuántos clientes únicos compraron en Olist (pedidos delivered) y qué porcentaje son recurrentes?" --save-report retencion

# DeepAgent con Auditoría Ciega + comparador Python
uv run python -m src.agent "¿Cuántos clientes únicos compraron en Olist (pedidos delivered) y qué porcentaje son recurrentes?" --blind-audit
```

### Correr evaluaciones comparativas
```bash
# Comparar las 4 arquitecturas en una o más preguntas (usa --merge para acumular resultados)
uv run python eval/run_eval.py --ids q06 --modes baseline,deepagent_no_skill,deepagent_full,deepagent_blind_audit --merge
```
Los resultados se guardan en `outputs/eval/results.json` y `outputs/eval/comparison.md`.

---

## Resumen de resultados (`google_genai:gemini-3.5-flash-lite`)

Se evaluaron **7 preguntas × 4 arquitecturas (28 corridas válidas)**: 5 de desarrollo (`q04`, `q05`, `q06`, `q07`, `q10`) y 2 *holdout* nunca vistas durante el ajuste de la Skill (`q08`, `q09`):

| Arquitectura | Dev (Skill v1) | Dev (Skill v2) | Holdout (`q08`, `q09`) | Total |
| :--- | :---: | :---: | :--- | :---: |
| `baseline_react` | 3 / 5 | 3 / 5 | 1 / 2 (`q08` OK; `q09` ítem-level) | **4 / 7** |
| `deepagent_no_skill` | 5 / 5 | 5 / 5 | 2 / 2 (`q08` OK; `q09` order-level) | **7 / 7** |
| `deepagent_full` | 3 / 5 | 5 / 5 | 1 / 2 (`q08` OK; `q09` ítem-level) | **6 / 7** |
| `deepagent_blind_audit` | 4 / 5* | 5 / 5 | 1 / 2 (`q08` OK; `q09` ítem-level) | **6 / 7** |

El análisis detallado de las trazas, iteraciones y conclusiones se encuentra en `Informe_TP_Seminario2_Olist_DeepAgent.pdf`.
