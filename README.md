# Enterprise Reporting DSL Compiler & Execution Engine

A metadata-driven reporting domain-specific language (DSL) compiler, logical query planner, and SQL pushdown execution engine designed for multi-stage tabular analytics, chained intermediate hold tables, and parameterized batch report execution.

## Core Architecture

1. **Metadata Catalog (`.mas` / `.acx`):** Parses logical schemas (segments, fields, display/actual formats, virtual expressions) and physical storage mappings (DuckDB, SQLite, PostgreSQL dialects).
2. **DSL Lexer, Parser & AST (`.fex`):** Formal grammar supporting `TABLE FILE`, `SUM` / `PRINT` / `COUNT`, `BY` / `ACROSS` grouping, pre-aggregation `WHERE`, row-level `DEFINE`, post-aggregation `COMPUTE`, and `WHERE TOTAL`.
3. **SQL Pushdown & Execution Engine:** Translates logical report plans into dialect-specific SQL via AST emission and executes queries against embedded analytical and transactional engines.
4. **Chained Hold Pipeline (`ON TABLE HOLD`):** Materializes intermediate result sets and dynamically synthesizes their `.mas` metadata descriptors for downstream report stages and multi-source `JOIN`s.
5. **Dialog Manager & Batch Control Flow:** Evaluates `&` / `&&` variables, `-SET`, conditional `-IF ... -GOTO` branching, and `-REPEAT` loops prior to query compilation.

## Development Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra dev      # create .venv with the locked versions
uv run pytest            # run the tests
uv run ruff check .      # lint
uv run ruff format .     # format
uv run mypy              # type-check src/
```

Without uv: `python -m venv .venv && .venv/bin/pip install -e ".[dev]"`.

Tests that need PostgreSQL start a private, temporary server and delete it afterwards. They only
need the PostgreSQL server binaries installed, and are skipped if those are missing.
