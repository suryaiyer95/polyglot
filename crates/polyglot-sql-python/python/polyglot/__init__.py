"""
Polyglot — High-performance SQL transpiler with sqlglot-compatible API.

Powered by a Rust core (polyglot-sql) compiled to a native Python extension
via PyO3.  Provides the same top-level functions as ``sqlglot``, plus
lineage, diff, planner, validation, and AST transforms.

    >>> import polyglot
    >>> polyglot.transpile("SELECT NOW()", read="postgres", write="bigquery")
    ['SELECT CURRENT_TIMESTAMP()']

    >>> expr = polyglot.parse_one("SELECT id, name FROM users")
    >>> expr.sql(dialect="mysql")
    'SELECT id, name FROM users'

    >>> polyglot.validate("SELECT 1", dialect="postgres")
    {'valid': True, 'errors': []}
"""

from polyglot._polyglot_core import (
    Expression,
    transpile as _transpile,
    parse as _parse,
    parse_one as _parse_one,
    generate,
    validate as _validate,
    format_sql as _format_sql,
    lineage_sql as _lineage_sql,
    column_lineage_sql as _column_lineage_sql,
    source_tables as _source_tables,
    diff_sql as _diff_sql,
    plan as _plan,
    get_dialects,
    get_version,
    analyze_tags as _analyze_tags,
    analyze_tags_batch as _analyze_tags_batch,
)

__version__ = get_version()

__all__ = [
    # Core (sqlglot-compatible)
    "transpile",
    "parse",
    "parse_one",
    "generate",
    "Expression",
    "Dialects",
    "get_dialects",
    "get_version",
    # Extended
    "validate",
    "format_sql",
    "lineage",
    "column_lineage",
    "source_tables",
    "diff",
    "plan",
    # Errors
    "SqlglotError",
    "ParseError",
    "TokenError",
    "UnsupportedError",
    "OptimizeError",
    "SchemaError",
    "ErrorLevel",
    "__version__",
    # Tag analysis
    "analyze_tags",
    "analyze_tags_batch",
    # Compatibility layer
    "expressions",
    "compat",
    "sqlglot_compat",
]

from polyglot import expressions  # noqa: E402, F401
from polyglot import compat  # noqa: E402, F401
from polyglot import sqlglot_compat  # noqa: E402, F401


# ---------------------------------------------------------------------------
# Dialect enum
# ---------------------------------------------------------------------------

class Dialects:
    """Enumeration of supported SQL dialects.

    Mirrors ``sqlglot.dialects.dialect.Dialects``.
    """

    DIALECT = ""
    GENERIC = "generic"
    POSTGRESQL = "postgresql"
    POSTGRES = "postgresql"
    MYSQL = "mysql"
    BIGQUERY = "bigquery"
    SNOWFLAKE = "snowflake"
    DUCKDB = "duckdb"
    SQLITE = "sqlite"
    HIVE = "hive"
    SPARK = "spark"
    TRINO = "trino"
    PRESTO = "presto"
    REDSHIFT = "redshift"
    TSQL = "tsql"
    ORACLE = "oracle"
    CLICKHOUSE = "clickhouse"
    DATABRICKS = "databricks"
    ATHENA = "athena"
    TERADATA = "teradata"
    DORIS = "doris"
    STARROCKS = "starrocks"
    MATERIALIZE = "materialize"
    RISINGWAVE = "risingwave"
    SINGLESTORE = "singlestore"
    COCKROACHDB = "cockroachdb"
    TIDB = "tidb"
    DRUID = "druid"
    SOLR = "solr"
    TABLEAU = "tableau"
    DUNE = "dune"
    FABRIC = "fabric"
    DRILL = "drill"
    DREMIO = "dremio"
    EXASOL = "exasol"
    DATAFUSION = "datafusion"


# ---------------------------------------------------------------------------
# Error types — mirrors sqlglot.errors hierarchy
# ---------------------------------------------------------------------------

class SqlglotError(Exception):
    """Base exception for all polyglot/sqlglot errors."""


class ParseError(SqlglotError):
    """Raised when SQL parsing fails."""


class TokenError(SqlglotError):
    """Raised when SQL tokenization fails."""


class UnsupportedError(SqlglotError):
    """Raised when a SQL feature is unsupported in the target dialect."""


class OptimizeError(SqlglotError):
    """Raised when query optimization fails."""


class SchemaError(SqlglotError):
    """Raised on schema-related issues."""


class ErrorLevel:
    """Error level enum matching ``sqlglot.errors.ErrorLevel``."""

    IGNORE = "IGNORE"
    WARN = "WARN"
    RAISE = "RAISE"
    IMMEDIATE = "IMMEDIATE"


# ---------------------------------------------------------------------------
# Core API (sqlglot-compatible)
# ---------------------------------------------------------------------------

def transpile(
    sql: str,
    read=None,
    write=None,
    identity: bool = True,
    error_level=None,
    **kwargs,
) -> list:
    """Transpile *sql* from one dialect to another.

    Compatible with ``sqlglot.transpile()``.

    Args:
        sql: The SQL code string to transpile.
        read: Source dialect for parsing (e.g. ``"postgres"``).
        write: Target dialect for generation.
        identity: If True and *write* is not specified, use *read* as both.
        error_level: Desired error level (currently unused).
        **kwargs: Generator options. ``pretty=True`` enables formatted output.
    """
    pretty = kwargs.pop("pretty", False)

    # sqlglot contract: when identity=True and write is None, use read as write
    effective_write = write
    if effective_write is None and identity:
        effective_write = read

    try:
        return _transpile(sql, read=read, write=effective_write, pretty=pretty)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


def parse(sql: str, read=None, dialect=None, **kwargs) -> list:
    """Parse *sql* into a list of :class:`Expression` AST nodes.

    Compatible with ``sqlglot.parse()``.
    """
    try:
        return _parse(sql, read=read, dialect=dialect)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


def parse_one(sql: str, read=None, dialect=None, into=None, **kwargs):
    """Parse a single SQL statement into an :class:`Expression`.

    Compatible with ``sqlglot.parse_one()``.

    Args:
        into: Ignored (present for sqlglot signature compatibility).
    """
    try:
        return _parse_one(sql, read=read, dialect=dialect)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


# ---------------------------------------------------------------------------
# Validation & formatting
# ---------------------------------------------------------------------------

def validate(sql: str, *, dialect=None) -> dict:
    """Validate SQL syntax.

    Returns:
        ``{"valid": bool, "errors": [{"message": str, "code": str, ...}]}``
    """
    try:
        return _validate(sql, dialect=dialect)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


def format_sql(sql: str, *, dialect=None) -> list:
    """Format / pretty-print SQL.

    Returns:
        A list of formatted SQL strings (one per statement).
    """
    try:
        return _format_sql(sql, dialect=dialect)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


# ---------------------------------------------------------------------------
# Lineage
# ---------------------------------------------------------------------------

def lineage(
    column: str,
    sql: str,
    schema=None,
    sources=None,
    *,
    dialect=None,
    trim_selects: bool = True,
    **kwargs,
) -> dict:
    """Trace column lineage through a SQL query.

    Compatible with ``sqlglot.lineage()`` argument order.

    Args:
        column: The column name to trace.
        sql: The SQL query string.
        schema: Table schema definitions (currently unused).
        sources: Mapping of table names to SQL (currently unused).
        dialect: SQL dialect.
        trim_selects: When True, trim source SQL to only the traced column.

    Returns:
        A nested dict representing the lineage tree with keys:
        ``name``, ``expression``, ``source``, ``downstream``,
        ``source_name``, ``reference_node_name``.
    """
    try:
        return _lineage_sql(column, sql, dialect=dialect, trim_selects=trim_selects)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


def column_lineage(sql: str, *, dialect=None) -> dict:
    """Extract column lineage edges for every output column in a SQL query.

    Runs entirely in Rust — parses SQL, traces every output column through
    the query tree, classifies transformations, and returns structured edges.

    Args:
        sql: The SQL query string.
        dialect: SQL dialect (e.g. ``"snowflake"``).

    Returns:
        A dict with:
        - ``edges``: list of edge dicts, each with ``source_table``,
          ``source_column``, ``target_column``, ``edge_type``, ``lens_type``,
          ``lens_code`` (list of step dicts), and ``terminal_kind``.
        - ``errors``: list of error dicts with ``column`` and ``message``.
    """
    return _column_lineage_sql(sql, dialect=dialect)


def source_tables(column: str, sql: str, *, dialect=None) -> list:
    """Get all source tables that feed into a column.

    Args:
        column: The column name to trace.
        sql: The SQL query string.

    Returns:
        A sorted list of table names.
    """
    try:
        return _source_tables(column, sql, dialect=dialect)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------

def diff(
    source_sql: str,
    target_sql: str,
    *,
    dialect=None,
    delta_only: bool = False,
    f: float = 0.6,
    t: float = 0.6,
) -> list:
    """Diff two SQL statements and return edit operations.

    Returns a list of dicts with ``type`` (insert/remove/move/update/keep)
    and ``expression``/``source``/``target`` SQL strings.
    """
    try:
        return _diff_sql(
            source_sql, target_sql, dialect=dialect,
            delta_only=delta_only, f=f, t=t,
        )
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------

def plan(sql: str, *, dialect=None) -> dict:
    """Build an execution plan from a SQL query.

    Returns a dict with ``root`` (step tree), ``dag``, and ``leaves``.
    """
    try:
        return _plan(sql, dialect=dialect)
    except RuntimeError as exc:
        raise ParseError(str(exc)) from None


# ---------------------------------------------------------------------------
# Tag analysis
# ---------------------------------------------------------------------------

def analyze_tags(sql: str, *, dialect=None) -> list:
    """Analyze a SQL query for anti-pattern tags.

    Runs all tag analyses entirely in Rust — zero AST traversal in Python.

    Args:
        sql: The SQL query string.
        dialect: SQL dialect (e.g. ``"snowflake"``).

    Returns:
        A list of dicts, each with ``tag_name`` (str), ``triggered`` (bool),
        and ``reports`` (list of report dicts).
    """
    return _analyze_tags(sql, dialect=dialect)


def analyze_tags_batch(queries: list, *, dialect=None) -> list:
    """Batch analyze multiple SQL queries for anti-pattern tags.

    Args:
        queries: List of SQL query strings.
        dialect: SQL dialect (e.g. ``"snowflake"``).

    Returns:
        A list of lists — one per query. Each inner list contains tag result dicts.
    """
    return _analyze_tags_batch(queries, dialect=dialect)
