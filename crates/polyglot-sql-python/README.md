# polyglot-sql (Python)

High-performance SQL transpiler with a **sqlglot-compatible** Python API, powered by a Rust core.

## Installation

```bash
pip install polyglot-sql
```

## Usage

```python
import polyglot

# Transpile SQL between dialects
result = polyglot.transpile(
    "SELECT EPOCH_MS(1618088028295)",
    read="duckdb",
    write="hive"
)

# Parse SQL into an AST
expr = polyglot.parse_one("SELECT id, name FROM users", read="postgres")

# Generate SQL for a different dialect
print(expr.sql(dialect="mysql"))
```
