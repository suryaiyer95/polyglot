"""
sqlglot-compatible wrapper over polyglot's native Rust Expression.

Provides ``find_all``, ``find``, ``args``, ``sql()``, and ``isinstance()``
semantics that match sqlglot, built entirely on native Rust methods:
``find_all_json``, ``get_arg``, ``arg_values``, and ``json_type_key``.

Usage:
    from polyglot.compat import parse_one
    from polyglot import expressions as exp

    parsed = parse_one("SELECT * FROM t WHERE x > 1", read="snowflake")
    for w in parsed.find_all(exp.Where):
        print(w.sql(dialect="snowflake"))
"""

import logging

import polyglot as _polyglot
from polyglot._polyglot_core import Expression as _NativeExpression

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# JSON key → type name mapping
# ---------------------------------------------------------------------------

# Keys that represent function variants in polyglot's JSON.
FUNC_VARIANT_KEYS = frozenset({
    # Generic
    "function",
    # Aggregate functions
    "count", "sum", "avg", "min", "max", "median", "stddev", "variance",
    "any_value", "approx_count_distinct", "array_agg", "list_agg",
    # String functions
    "upper", "lower", "trim", "length", "substring", "initcap",
    "str_position", "concat_ws",
    # Numeric functions
    "abs", "ceil", "floor", "round",
    # Date/time functions
    "extract", "date_trunc", "date_diff", "date_add",
    # Null-handling functions
    "coalesce", "nvl", "if_func", "nullif",
    # Type functions
    "cast", "try_cast",
    # Window functions
    "window_function",
    # Misc
    "case",
})

# Map from JSON type key → type name used by expressions.py sentinel classes.
_KEY_TO_TYPE_NAME = {
    "select": "Select",
    "column": "Column",
    "star": "Star",
    "where": "Where",
    "join": "Join",
    "from": "From",
    "group_by": "Group",
    "limit": "Limit",
    "having": "Having",
    "order_by": "OrderBy",
    "subquery": "Subquery",
    "union": "Union",
    "cte": "CTE",
    "literal": "Literal",
    "table": "Table",
    "alias": "Alias",
}
# All function variant keys map to "Func".
for _fk in FUNC_VARIANT_KEYS:
    _KEY_TO_TYPE_NAME[_fk] = "Func"


def _type_name_for_key(key: str) -> str:
    """Return the sentinel type name for a JSON key, or the key itself."""
    return _KEY_TO_TYPE_NAME.get(key, key)


# Map from sentinel type name → set of JSON keys to match during find_all.
_TYPE_NAME_TO_VARIANT_KEYS: dict[str, set[str]] = {}
for _k, _tn in _KEY_TO_TYPE_NAME.items():
    _TYPE_NAME_TO_VARIANT_KEYS.setdefault(_tn, set()).add(_k)

# Struct field names inside Select that represent typed sub-nodes,
# but whose key differs from the Expression variant name.
# Format: {field_name: (variant_name, is_array)}
_STRUCT_FIELD_ALIASES = {
    "where_clause": ("where", False),
    "joins": ("join", True),
}


# ---------------------------------------------------------------------------
# Result wrapping — converts Rust PyObjects to PolyglotExpression
# ---------------------------------------------------------------------------

def _wrap_native_result(result):
    """Wrap a value returned from Rust get_arg/arg_values for compat API.

    - NativeExpression → PolyglotExpression (for isinstance support)
    - list → list with each item wrapped
    - str/bool/int/float → returned as-is
    """
    if isinstance(result, _NativeExpression):
        return PolyglotExpression(result)
    if isinstance(result, list):
        return [_wrap_native_result(item) for item in result]
    return result


# ---------------------------------------------------------------------------
# _RustArgsDict — dict-like accessor delegating to native get_arg/arg_values
# ---------------------------------------------------------------------------

class _RustArgsDict:
    """Dict-like accessor for struct fields, backed by Rust get_arg/arg_values."""

    __slots__ = ("_native",)

    def __init__(self, native_expr: _NativeExpression):
        self._native = native_expr

    def get(self, key, default=None):
        result = self._native.get_arg(key)
        if result is None:
            return default
        return _wrap_native_result(result)

    def values(self):
        """Yield expression-typed children (matching sqlglot behavior)."""
        for val in self._native.arg_values():
            yield _wrap_native_result(val)

    def __contains__(self, key):
        return self._native.get_arg(key) is not None

    def __getitem__(self, key):
        return self.get(key)


# ---------------------------------------------------------------------------
# PolyglotExpression — the core wrapper
# ---------------------------------------------------------------------------

class PolyglotExpression:
    """Wraps a polyglot AST node with sqlglot-compatible traversal API.

    All tree traversal (find_all, args) is handled natively in Rust via
    serde_json::Value walks — no Python JSON parsing needed.
    """

    __slots__ = ("_native", "_type_key")

    def __init__(self, native_expr: _NativeExpression):
        """Create from a native Expression."""
        self._native = native_expr
        self._type_key = native_expr.json_type_key()

    # -- Type identity (for isinstance checks via metaclass) ---------------

    @property
    def _pg_type_name(self) -> str:
        return _type_name_for_key(self._type_key)

    def _pg_type_name_matches(self, type_name: str) -> bool:
        if type_name == "Expression":
            return True
        if type_name == "Func":
            return self._type_key in FUNC_VARIANT_KEYS
        return self._pg_type_name == type_name

    # -- Traversal API (sqlglot-compatible) --------------------------------

    @property
    def args(self) -> _RustArgsDict:
        return _RustArgsDict(self._native)

    def find_all(self, *type_classes):
        """Yield all descendant nodes matching any of the given types."""
        for type_cls in type_classes:
            type_name = type_cls._type_name
            variant_keys = _TYPE_NAME_TO_VARIANT_KEYS.get(type_name, set())
            struct_aliases = {
                k: v for k, v in _STRUCT_FIELD_ALIASES.items()
                if v[0] in variant_keys or _type_name_for_key(v[0]) == type_name
            }
            for native_expr in self._native.find_all_json(
                list(variant_keys), struct_aliases
            ):
                yield PolyglotExpression(native_expr)

    def find(self, *type_classes):
        """Return the first descendant matching any of the given types, or None."""
        for node in self.find_all(*type_classes):
            return node
        return None

    # -- SQL generation ----------------------------------------------------

    def sql(self, dialect=None, pretty=False, **kwargs) -> str:
        """Generate SQL for this node."""
        try:
            return self._native.sql(dialect=dialect, pretty=pretty)
        except Exception:
            return str(self._native)

    # -- Convenience -------------------------------------------------------

    @property
    def key(self) -> str:
        return self._type_key

    def copy(self) -> "PolyglotExpression":
        return PolyglotExpression(self._native)

    def __str__(self):
        try:
            return self.sql()
        except Exception:
            return f"<PolyglotExpression({self._type_key})>"

    def __repr__(self):
        return f"PolyglotExpression({self._type_key})"


# ---------------------------------------------------------------------------
# Top-level parse function
# ---------------------------------------------------------------------------

def parse_one(sql: str, read=None, dialect=None, into=None, **kwargs):
    """Parse SQL and return a :class:`PolyglotExpression`.

    Drop-in replacement for ``sqlglot.parse_one()``.
    """
    native = _polyglot.parse_one(sql, read=read, dialect=dialect)
    return PolyglotExpression(native)


# Re-export Expression sentinel as the base class for isinstance checks
# in code that does ``isinstance(child, sqlglot.Expression)``.
from polyglot.expressions import Expression  # noqa: E402
