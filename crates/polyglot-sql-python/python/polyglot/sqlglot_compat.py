"""
Import-level drop-in for sqlglot → polyglot migration.

Usage in tagging code (only import lines change):

    from polyglot.sqlglot_compat import parse_one
    from polyglot.sqlglot_compat import expressions as exp
    import polyglot.sqlglot_compat as sqlglot

    parsed = parse_one("SELECT * FROM t WHERE x > 1", read="snowflake")
    for w in parsed.find_all(exp.Where):
        print(w.sql(dialect="snowflake"))
"""

from polyglot import expressions  # noqa: F401 — re-export as attribute
from polyglot.compat import parse_one, Expression, PolyglotExpression  # noqa: F401
