# Enterprise Reporting DSL Compiler & Execution Engine

A metadata-driven reporting domain-specific language (DSL) compiler, logical query planner, and SQL pushdown execution engine designed for multi-stage tabular analytics, chained intermediate hold tables, and parameterized batch report execution.

## Core Architecture

1. **Metadata Catalog (`.mas` / `.acx`):** Parses logical schemas (segments, fields, display/actual formats, virtual expressions) and physical storage mappings (DuckDB, SQLite, PostgreSQL dialects).
2. **DSL Lexer, Parser & AST (`.fex`):** Formal grammar supporting `TABLE FILE`, `SUM` / `PRINT` / `COUNT`, `BY` / `ACROSS` grouping, pre-aggregation `WHERE`, row-level `DEFINE`, post-aggregation `COMPUTE`, and `WHERE TOTAL`.
3. **SQL Pushdown & Execution Engine:** Translates logical report plans into dialect-specific SQL via AST emission and executes queries against embedded analytical and transactional engines.
4. **Chained Hold Pipeline (`ON TABLE HOLD`):** Materializes intermediate result sets and dynamically synthesizes their `.mas` metadata descriptors for downstream report stages and multi-source `JOIN`s.
5. **Dialog Manager & Batch Control Flow:** Evaluates `&` / `&&` variables, `-SET`, conditional `-IF ... -GOTO` branching, and `-REPEAT` loops prior to query compilation.

## Catalog

The files in `catalog/` describe a fake company whose data lives in four different places:

| File | Source | Contents |
| --- | --- | --- |
| `sales` | DuckDB | 20,000 sales from 2023 to 2025 |
| `customers`, `store` | PostgreSQL | 500 customers, 12 stores |
| `products`, `stock` | SQLite | 80 products, stock per store and product |
| `vendors` | REST API | 15 vendors |

Inspect it with the `dsl` command:

```bash
uv run dsl list                   # every .mas and .acx file, with its status
uv run dsl show sales             # the fields of one file
uv run dsl check                  # every problem in the files
uv run python -m sandbox up       # start the four demo sources and fill them
uv run dsl check --live           # also compare the files with the real tables and API
uv run python -m sandbox down     # stop the demo sources
```

The supported syntax is described in [docs/catalog.md](docs/catalog.md).

## Development Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra dev      # create .venv with the locked versions
uv run pytest            # run the tests
uv run ruff check .      # lint
uv run ruff format .     # format
uv run mypy              # type-check src/ and sandbox/
```

Without uv: `python -m venv .venv && .venv/bin/pip install -e ".[dev]"`.

The demo sources and the tests run their own private PostgreSQL server, so they need the PostgreSQL
server programs installed but never touch an existing server. Tests that need it are skipped if the
programs are missing.
