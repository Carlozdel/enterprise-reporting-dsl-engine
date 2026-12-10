# Enterprise Reporting DSL Compiler & Execution Engine

A metadata-driven reporting domain-specific language (DSL) compiler, logical query planner, and SQL pushdown execution engine designed for multi-stage tabular analytics, chained intermediate hold tables, and parameterized batch report execution.

## Core Architecture

1. **Metadata Catalog (`.mas` / `.acx`):** Parses logical schemas (segments, fields, display/actual formats, virtual expressions) and physical storage mappings (DuckDB, SQLite, PostgreSQL dialects).
2. **DSL Lexer, Parser & AST (`.fex`):** Formal grammar supporting `TABLE FILE`, `SUM` / `PRINT` / `COUNT`, `BY` / `ACROSS` grouping, pre-aggregation `WHERE`, row-level `DEFINE`, post-aggregation `COMPUTE`, and `WHERE TOTAL`.
3. **SQL Pushdown & Execution Engine:** Translates logical report plans into dialect-specific SQL via AST emission and executes queries against embedded analytical and transactional engines.
4. **Chained Hold Pipeline (`ON TABLE HOLD`):** Materializes intermediate result sets and dynamically synthesizes their `.mas` metadata descriptors for downstream report stages and multi-source `JOIN`s.
5. **Dialog Manager & Batch Control Flow:** Evaluates `&` / `&&` variables, `-SET`, conditional `-IF ... -GOTO` branching, and `-REPEAT` loops prior to query compilation.

## Quick Start

```bash
uv sync --extra dev                         # install
uv run python -m sandbox up                 # start the demo sources (a minute the first time)
uv run dsl run reports/sales_by_year.fex    # run a report
uv run dsl run --sql reports/sales_by_year.fex    # show its SQL instead
```

The report language is described in [docs/reports.md](docs/reports.md). What works today is
`DEFINE FILE`, and `TABLE FILE` with `PRINT`, `SUM`, `BY` and `WHERE`, on one file at a time; `COMPUTE`,
`ACROSS`, `HOLD`, `JOIN` and Dialog Manager are still to come. There are examples in `reports/`.

## Catalog and Demo Data

The files in `catalog/` describe a fake company whose data lives in four different places:

| File | Source | Rows |
| --- | --- | --- |
| `sales` | DuckDB | 10,000,000 sales lines, from 2021 to 2025 |
| `orders` | PostgreSQL | about 4,000,000 |
| `customers`, `store` | PostgreSQL | 500,000 and 500 |
| `products`, `stock` | SQLite | 5,000 and about 2,000,000 |
| `vendors` | REST API | 1,000 |

All of it is generated, and none of it is personal: customers are a number, a type and a date.

```bash
uv run dsl list                   # every .mas and .acx file, with its status
uv run dsl show sales             # the fields of one file
uv run dsl check                  # every problem in the files
uv run dsl check --live           # also compare the files with the real tables and API
uv run python -m sandbox up --sales 1000000    # another size, from 1,000 to 100,000,000
uv run python -m sandbox down     # stop the demo sources; the data is kept
```

The data takes about 700 MB in `.sandbox/`, which can be deleted at any time. The syntax of the catalog
files is described in [docs/catalog.md](docs/catalog.md).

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
