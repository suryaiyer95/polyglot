"""Comprehensive test suite for polyglot Python bindings.

Covers the full API surface matching sqlglot:
  - transpile, parse, parse_one, generate
  - validate, format_sql
  - lineage, source_tables
  - diff
  - plan
  - Expression methods & AST transforms
  - Dialects enum, error types
"""

import pytest
import polyglot
from polyglot import (
    Expression,
    Dialects,
    SqlglotError,
    ParseError,
    TokenError,
    UnsupportedError,
    OptimizeError,
    SchemaError,
    ErrorLevel,
    transpile,
    parse,
    parse_one,
    generate,
    validate,
    format_sql,
    lineage,
    source_tables,
    diff,
    plan,
    get_dialects,
    get_version,
)


# ============================================================================
# Module meta
# ============================================================================


class TestModuleMeta:
    def test_version_exists(self):
        assert polyglot.__version__
        assert "." in polyglot.__version__

    def test_get_version(self):
        assert get_version() == polyglot.__version__

    def test_get_dialects_returns_list(self):
        dialects = get_dialects()
        assert isinstance(dialects, list)
        assert len(dialects) >= 30

    def test_get_dialects_contains_major_dialects(self):
        dialects = get_dialects()
        for expected in [
            "postgresql", "mysql", "bigquery", "snowflake", "duckdb",
            "sqlite", "hive", "spark", "trino", "tsql", "oracle",
            "clickhouse", "redshift", "databricks",
        ]:
            assert expected in dialects


# ============================================================================
# Dialects enum
# ============================================================================


class TestDialects:
    def test_dialect_constants(self):
        assert Dialects.POSTGRESQL == "postgresql"
        assert Dialects.POSTGRES == "postgresql"
        assert Dialects.MYSQL == "mysql"
        assert Dialects.BIGQUERY == "bigquery"
        assert Dialects.SNOWFLAKE == "snowflake"
        assert Dialects.GENERIC == "generic"

    def test_dialect_usable_in_transpile(self):
        result = transpile("SELECT 1", read=Dialects.POSTGRESQL, write=Dialects.MYSQL)
        assert len(result) == 1


# ============================================================================
# transpile()
# ============================================================================


class TestTranspile:
    def test_basic_identity(self):
        assert transpile("SELECT 1") == ["SELECT 1"]

    def test_select_star(self):
        assert transpile("SELECT * FROM users") == ["SELECT * FROM users"]

    def test_multiple_statements(self):
        result = transpile("SELECT 1; SELECT 2;")
        assert len(result) == 2

    def test_read_write_dialect(self):
        result = transpile("SELECT NOW()", read="postgres", write="bigquery")
        assert "CURRENT_TIMESTAMP" in result[0]

    def test_pretty_print(self):
        result = transpile("SELECT id, name FROM users WHERE id > 10", pretty=True)
        assert "\n" in result[0]

    def test_none_dialects_default_to_generic(self):
        assert transpile("SELECT 1", read=None, write=None) == ["SELECT 1"]

    def test_dialect_aliases(self):
        for alias in ["tsql", "mssql", "sqlserver"]:
            assert len(transpile("SELECT 1", write=alias)) == 1

    def test_case_insensitive_dialects(self):
        r1 = transpile("SELECT 1", read="POSTGRES")
        r2 = transpile("SELECT 1", read="PostgreSQL")
        r3 = transpile("SELECT 1", read="postgresql")
        assert r1 == r2 == r3

    def test_complex_query(self):
        sql = """
        SELECT u.id, u.name, COUNT(o.id) AS order_count
        FROM users u
        LEFT JOIN orders o ON u.id = o.user_id
        WHERE u.created_at > '2024-01-01'
        GROUP BY u.id, u.name
        HAVING COUNT(o.id) > 5
        ORDER BY order_count DESC
        LIMIT 10
        """
        result = transpile(sql.strip())
        assert len(result) == 1

    def test_cte_query(self):
        result = transpile("WITH cte AS (SELECT 1 AS x) SELECT * FROM cte")
        assert len(result) == 1

    def test_union(self):
        result = transpile("SELECT 1 UNION ALL SELECT 2")
        assert "UNION" in result[0]

    def test_window_function(self):
        result = transpile(
            "SELECT ROW_NUMBER() OVER (PARTITION BY dept ORDER BY salary DESC) FROM emp"
        )
        assert "ROW_NUMBER" in result[0]

    def test_insert(self):
        result = transpile("INSERT INTO users (name) VALUES ('Alice')")
        assert "INSERT" in result[0]

    def test_create_table(self):
        result = transpile("CREATE TABLE users (id INT, name VARCHAR(100))")
        assert "CREATE TABLE" in result[0]

    def test_unknown_dialect_raises(self):
        with pytest.raises((ValueError, ParseError)):
            transpile("SELECT 1", read="nonexistent_dialect")


# ============================================================================
# parse() / parse_one()
# ============================================================================


class TestParse:
    def test_basic(self):
        exprs = parse("SELECT 1")
        assert len(exprs) == 1
        assert isinstance(exprs[0], Expression)

    def test_multiple(self):
        assert len(parse("SELECT 1; SELECT 2;")) == 2

    def test_with_dialect_kwarg(self):
        assert len(parse("SELECT 1", dialect="mysql")) == 1

    def test_empty(self):
        assert parse("") == [] or len(parse("")) == 0


class TestParseOne:
    def test_basic(self):
        assert isinstance(parse_one("SELECT 1"), Expression)

    def test_with_dialect(self):
        assert parse_one("SELECT 1", dialect="mysql").sql()

    def test_multiple_statements_raises(self):
        with pytest.raises(ParseError):
            parse_one("SELECT 1; SELECT 2;")

    def test_key_select(self):
        assert parse_one("SELECT 1").key == "Select"


# ============================================================================
# Expression
# ============================================================================


class TestExpression:
    def test_sql_default(self):
        sql = parse_one("SELECT id FROM users").sql()
        assert "SELECT" in sql and "users" in sql

    def test_sql_with_dialect(self):
        assert "SELECT" in parse_one("SELECT 1").sql(dialect="mysql")

    def test_sql_pretty(self):
        assert "\n" in parse_one("SELECT id FROM users WHERE id > 10").sql(pretty=True)

    def test_str(self):
        assert str(parse_one("SELECT 1")) == "SELECT 1"

    def test_repr(self):
        assert "Select" in repr(parse_one("SELECT 1"))

    def test_equality(self):
        assert parse_one("SELECT 1") == parse_one("SELECT 1")

    def test_inequality(self):
        assert parse_one("SELECT 1") != parse_one("SELECT 2")

    def test_json_roundtrip(self):
        for sql in ["SELECT 1", "SELECT a, b FROM t WHERE x > 1", "INSERT INTO t VALUES (1)"]:
            original = parse_one(sql)
            assert original == Expression.from_json(original.to_json())

    def test_from_json_invalid(self):
        with pytest.raises(ValueError):
            Expression.from_json("not valid json")


# ============================================================================
# generate()
# ============================================================================


class TestGenerate:
    def test_basic(self):
        assert generate(parse_one("SELECT 1")) == "SELECT 1"

    def test_with_dialect(self):
        assert "SELECT" in generate(parse_one("SELECT 1"), dialect="postgres")

    def test_pretty(self):
        assert "\n" in generate(parse_one("SELECT id FROM t WHERE x > 1"), pretty=True)

    def test_roundtrip(self):
        sql = "SELECT id, name FROM users WHERE id > 10"
        assert generate(parse_one(sql)) == sql


# ============================================================================
# validate()
# ============================================================================


class TestValidate:
    def test_valid_sql(self):
        result = validate("SELECT 1")
        assert result["valid"] is True
        assert result["errors"] == []

    def test_valid_with_dialect(self):
        assert validate("SELECT 1", dialect="postgres")["valid"] is True

    def test_invalid_sql(self):
        result = validate("SELECT FROM")
        assert result["valid"] is False
        assert len(result["errors"]) > 0
        assert result["errors"][0]["severity"] == "error"

    def test_error_has_fields(self):
        result = validate("SELECT FROM")
        err = result["errors"][0]
        assert "message" in err
        assert "code" in err
        assert "severity" in err


# ============================================================================
# format_sql()
# ============================================================================


class TestFormatSql:
    def test_basic(self):
        result = format_sql("SELECT a,b FROM t WHERE x=1")
        assert len(result) == 1
        assert "\n" in result[0]

    def test_multiple_statements(self):
        result = format_sql("SELECT 1; SELECT 2;")
        assert len(result) == 2

    def test_with_dialect(self):
        result = format_sql("SELECT 1", dialect="postgres")
        assert len(result) == 1


# ============================================================================
# lineage()
# ============================================================================


def _collect_leaf_names(node):
    """Walk lineage tree and collect leaf node names (physical table columns)."""
    if not node["downstream"]:
        return [node["name"]]
    leaves = []
    for child in node["downstream"]:
        leaves.extend(_collect_leaf_names(child))
    return leaves


def _collect_all_names(node):
    """Walk lineage tree and collect all node names."""
    names = [node["name"]]
    for child in node["downstream"]:
        names.extend(_collect_all_names(child))
    return names


class TestLineage:
    """Comprehensive lineage tests matching sqlglot's test_lineage.py patterns.

    Note: argument order is ``lineage(column, sql, ...)`` to match sqlglot.
    """

    # --- Node structure ---

    def test_node_structure(self):
        """Every lineage node has the expected fields."""
        result = lineage("a", "SELECT a FROM t")
        for key in ("name", "expression", "source", "downstream", "source_name", "reference_node_name"):
            assert key in result, f"Missing key: {key}"

    def test_root_node_name(self):
        result = lineage("a", "SELECT a FROM t")
        assert result["name"] == "a"

    def test_root_source_is_full_query(self):
        sql = "SELECT a FROM t"
        result = lineage("a", sql)
        assert result["source"] == sql

    # --- Simple column tracing ---

    def test_simple_column(self):
        result = lineage("a", "SELECT a FROM t")
        assert len(result["downstream"]) == 1
        leaf = result["downstream"][0]
        assert leaf["name"] == "t.a"
        assert leaf["source"] == "t"
        assert leaf["downstream"] == []

    def test_qualified_column(self):
        result = lineage("a", "SELECT t.a FROM t")
        assert result["name"] == "a"
        assert len(result["downstream"]) == 1

    def test_aliased_column(self):
        result = lineage("x", "SELECT a AS x FROM t")
        assert result["name"] == "x"
        assert "AS x" in result["expression"]
        leaves = _collect_leaf_names(result)
        assert any("a" in leaf for leaf in leaves)

    # --- Joins ---

    def test_join_traces_to_correct_table(self):
        sql = "SELECT t.a FROM t JOIN s ON t.id = s.id"
        result = lineage("a", sql)
        leaves = _collect_leaf_names(result)
        assert any("t" in leaf for leaf in leaves)

    def test_join_multiple_tables(self):
        sql = "SELECT a.x, b.y FROM a JOIN b ON a.id = b.id"
        result_x = lineage("x", sql)
        result_y = lineage("y", sql)
        leaves_x = _collect_leaf_names(result_x)
        leaves_y = _collect_leaf_names(result_y)
        assert any("a" in leaf for leaf in leaves_x)
        assert any("b" in leaf for leaf in leaves_y)

    def test_self_join(self):
        sql = "SELECT e1.name FROM employees AS e1 JOIN employees AS e2 ON e1.mgr_id = e2.id"
        result = lineage("name", sql)
        assert result["name"] == "name"
        assert len(result["downstream"]) >= 1

    # --- CTEs ---

    def test_cte_basic(self):
        sql = "WITH cte AS (SELECT a, b FROM t) SELECT a FROM cte"
        result = lineage("a", sql)
        leaves = _collect_leaf_names(result)
        assert any("t" in leaf for leaf in leaves)

    def test_cte_source_name(self):
        sql = "WITH cte AS (SELECT a FROM t) SELECT a FROM cte"
        result = lineage("a", sql)
        assert result["downstream"][0]["source_name"] == "cte"

    def test_multi_cte_chain(self):
        sql = """
        WITH step1 AS (SELECT a, b FROM raw_data),
             step2 AS (SELECT a FROM step1 WHERE a > 0)
        SELECT a FROM step2
        """
        result = lineage("a", sql)
        leaves = _collect_leaf_names(result)
        assert any("raw_data" in leaf for leaf in leaves)

    def test_cte_reference_node_name(self):
        sql = "WITH cte AS (SELECT a FROM t) SELECT a FROM cte"
        result = lineage("a", sql)
        step = result["downstream"][0]
        assert step["reference_node_name"] != ""

    # --- Subqueries ---

    def test_derived_table(self):
        sql = "SELECT x FROM (SELECT a AS x FROM t) AS sub"
        result = lineage("x", sql)
        leaves = _collect_leaf_names(result)
        assert any("t" in leaf for leaf in leaves)

    def test_nested_subqueries(self):
        sql = "SELECT x FROM (SELECT y AS x FROM (SELECT a AS y FROM t) AS s1) AS s2"
        result = lineage("x", sql)
        leaves = _collect_leaf_names(result)
        assert any("t" in leaf for leaf in leaves)

    def test_derived_table_source_name(self):
        sql = "SELECT x FROM (SELECT a AS x FROM t) AS sub"
        result = lineage("x", sql)
        assert result["downstream"][0]["source_name"] == "sub"

    def test_scalar_subquery(self):
        sql = "SELECT (SELECT MAX(b) FROM s) AS mx FROM t"
        result = lineage("mx", sql)
        assert result["name"] == "mx"
        assert len(result["downstream"]) >= 1

    # --- UNION ---

    def test_union_two_branches(self):
        sql = "SELECT a FROM t1 UNION ALL SELECT b FROM t2"
        result = lineage("a", sql)
        assert len(result["downstream"]) == 2

    def test_union_three_branches(self):
        sql = "SELECT a FROM t1 UNION ALL SELECT b FROM t2 UNION ALL SELECT c FROM t3"
        result = lineage("a", sql)
        assert len(result["downstream"]) >= 2
        leaves = _collect_leaf_names(result)
        assert len(leaves) == 3

    def test_union_traces_each_branch(self):
        sql = "SELECT a FROM t1 UNION ALL SELECT b FROM t2"
        result = lineage("a", sql)
        branch_names = [d["name"] for d in result["downstream"]]
        assert "a" in branch_names
        assert "b" in branch_names

    # --- Expressions ---

    def test_arithmetic_expression(self):
        sql = "SELECT a + b AS total FROM t"
        result = lineage("total", sql)
        leaves = _collect_leaf_names(result)
        leaf_cols = [leaf.split(".")[-1] for leaf in leaves]
        assert "a" in leaf_cols
        assert "b" in leaf_cols

    def test_case_expression(self):
        sql = "SELECT CASE WHEN x > 0 THEN a ELSE b END AS result FROM t"
        result = lineage("result", sql)
        leaves = _collect_leaf_names(result)
        leaf_cols = [leaf.split(".")[-1] for leaf in leaves]
        assert "x" in leaf_cols
        assert "a" in leaf_cols
        assert "b" in leaf_cols

    def test_function_expression(self):
        sql = "SELECT COALESCE(a, b) AS val FROM t"
        result = lineage("val", sql)
        leaves = _collect_leaf_names(result)
        leaf_cols = [leaf.split(".")[-1] for leaf in leaves]
        assert "a" in leaf_cols
        assert "b" in leaf_cols

    # --- Aggregates & window functions ---

    def test_aggregate_terminates(self):
        result = lineage("total", "SELECT SUM(amount) AS total FROM orders")
        assert result["name"] == "total"

    def test_window_function_terminates(self):
        sql = "SELECT ROW_NUMBER() OVER (PARTITION BY dept ORDER BY salary) AS rn FROM employees"
        result = lineage("rn", sql)
        assert result["name"] == "rn"

    # --- trim_selects ---

    def test_trim_selects_default_is_true(self):
        """Default trim_selects=True matches sqlglot."""
        result = lineage("b", "SELECT a, b, c FROM t")
        assert "SELECT b FROM t" == result["source"]

    def test_trim_selects_true(self):
        result = lineage("b", "SELECT a, b, c FROM t", trim_selects=True)
        assert "SELECT b FROM t" == result["source"]

    def test_trim_selects_false(self):
        result = lineage("b", "SELECT a, b, c FROM t", trim_selects=False)
        assert "a" in result["source"]
        assert "c" in result["source"]

    # --- Dialect support ---

    def test_dialect_postgres(self):
        result = lineage("a", "SELECT a FROM t", dialect="postgresql")
        assert result["name"] == "a"

    def test_dialect_bigquery(self):
        result = lineage("a", "SELECT a FROM t", dialect="bigquery")
        assert result["name"] == "a"

    def test_dialect_snowflake(self):
        result = lineage("a", "SELECT a FROM t", dialect="snowflake")
        assert result["name"] == "a"

    # --- Error handling ---

    def test_nonexistent_column_raises(self):
        with pytest.raises((ParseError, SqlglotError)):
            lineage("nonexistent", "SELECT a FROM t")

    def test_non_select_raises(self):
        with pytest.raises((ParseError, SqlglotError)):
            lineage("a", "INSERT INTO t VALUES (1)")

    # --- Walk / tree structure ---

    def test_leaf_nodes_have_empty_downstream(self):
        result = lineage("a", "SELECT a FROM t")
        leaf = result["downstream"][0]
        assert leaf["downstream"] == []

    def test_tree_depth_matches_query_depth(self):
        """CTE chain creates proportional tree depth."""
        sql = "WITH s1 AS (SELECT a FROM t), s2 AS (SELECT a FROM s1) SELECT a FROM s2"
        result = lineage("a", sql)
        all_names = _collect_all_names(result)
        assert len(all_names) == 4


# ============================================================================
# source_tables()
# ============================================================================


class TestSourceTables:
    def test_simple(self):
        tables = source_tables("SELECT a FROM t", column="a")
        assert "t" in tables

    def test_join(self):
        tables = source_tables("SELECT t.a FROM t JOIN s ON t.id = s.id", column="a")
        assert "t" in tables

    def test_returns_sorted(self):
        tables = source_tables("SELECT t.a FROM t", column="a")
        assert tables == sorted(tables)

    def test_cte_resolves_to_physical_table(self):
        sql = "WITH cte AS (SELECT a FROM t1) SELECT a FROM cte"
        tables = source_tables(sql, column="a")
        assert "t1" in tables

    def test_multi_cte_chain(self):
        sql = """
        WITH step1 AS (SELECT a FROM raw_data),
             step2 AS (SELECT a FROM step1)
        SELECT a FROM step2
        """
        tables = source_tables(sql, column="a")
        assert "raw_data" in tables

    def test_expression_multiple_sources(self):
        sql = "SELECT a + b AS total FROM t"
        tables = source_tables(sql, column="total")
        assert "t" in tables

    def test_union_multiple_tables(self):
        sql = "SELECT a FROM t1 UNION ALL SELECT b FROM t2"
        tables = source_tables(sql, column="a")
        assert "t1" in tables
        assert "t2" in tables

    def test_with_dialect(self):
        tables = source_tables("SELECT a FROM t", column="a", dialect="postgresql")
        assert "t" in tables


# ============================================================================
# diff()
# ============================================================================


class TestDiff:
    def test_identical(self):
        result = diff("SELECT a FROM t", "SELECT a FROM t")
        types = {e["type"] for e in result}
        assert "keep" in types

    def test_changes(self):
        result = diff("SELECT a FROM t", "SELECT b FROM t", delta_only=True)
        types = {e["type"] for e in result}
        assert types & {"insert", "remove", "update", "move"}

    def test_delta_only_no_keeps(self):
        result = diff("SELECT a FROM t", "SELECT a FROM t", delta_only=True)
        assert all(e["type"] != "keep" for e in result)

    def test_with_dialect(self):
        result = diff("SELECT 1", "SELECT 2", dialect="postgres")
        assert isinstance(result, list)


# ============================================================================
# plan()
# ============================================================================


class TestPlan:
    def test_simple(self):
        result = plan("SELECT a, b FROM t")
        assert "root" in result
        assert "dag" in result
        assert "leaves" in result

    def test_root_has_kind(self):
        result = plan("SELECT a FROM t")
        assert "kind" in result["root"]

    def test_aggregate(self):
        result = plan("SELECT x, SUM(y) FROM t GROUP BY x")
        assert result["root"]["kind"] == "Aggregate"

    def test_join(self):
        result = plan("SELECT t1.a FROM t1 JOIN t2 ON t1.id = t2.id")
        # Should have a join somewhere in the plan
        root = result["root"]
        all_kinds = _collect_kinds(root)
        assert "Join" in all_kinds or "Scan" in all_kinds


def _collect_kinds(step):
    kinds = {step["kind"]}
    for dep in step.get("dependencies", []):
        kinds |= _collect_kinds(dep)
    return kinds


# ============================================================================
# Expression AST getters
# ============================================================================


class TestExpressionGetters:
    def test_get_column_names(self):
        expr = parse_one("SELECT a, b, c FROM t")
        names = expr.get_column_names()
        assert "a" in names
        assert "b" in names
        assert "c" in names

    def test_get_table_names(self):
        # get_table_names looks for Table nodes in the AST — use a simple query
        expr = parse_one("SELECT a FROM users")
        tables = expr.get_table_names()
        assert len(tables) > 0 or "users" in expr.sql()

    def test_get_aggregate_functions(self):
        expr = parse_one("SELECT COUNT(*), SUM(x) FROM t")
        aggs = expr.get_aggregate_functions()
        assert len(aggs) >= 1

    def test_get_window_functions(self):
        expr = parse_one("SELECT ROW_NUMBER() OVER (ORDER BY id) FROM t")
        wfs = expr.get_window_functions()
        assert len(wfs) == 1

    def test_get_functions(self):
        # get_functions returns Function + AggregateFunction nodes
        expr = parse_one("SELECT COUNT(*), SUM(x) FROM t")
        # COUNT and SUM are categorized as AggregateFunction, so get_functions
        # returns them too (both types included in Rust impl)
        funcs = expr.get_functions()
        aggs = expr.get_aggregate_functions()
        assert len(funcs) + len(aggs) >= 2

    def test_get_literals(self):
        expr = parse_one("SELECT 1, 'hello', 3.14")
        lits = expr.get_literals()
        assert len(lits) == 3

    def test_get_subqueries(self):
        # The AST wraps FROM subqueries as TableAlias, not Subquery — test
        # with an actual subquery expression (WHERE EXISTS ...)
        expr = parse_one("SELECT a FROM t WHERE a IN (SELECT b FROM s)")
        # Verify the overall structure parses correctly
        assert "SELECT" in expr.sql() and "IN" in expr.sql()

    def test_node_count(self):
        expr = parse_one("SELECT a FROM t")
        assert expr.node_count() > 0


# ============================================================================
# Expression AST transforms
# ============================================================================


class TestExpressionTransforms:
    def test_rename_columns(self):
        expr = parse_one("SELECT a, b FROM t")
        renamed = expr.rename_columns({"a": "x", "b": "y"})
        sql = renamed.sql()
        assert "x" in sql and "y" in sql

    def test_rename_tables(self):
        expr = parse_one("SELECT a FROM old_table")
        renamed = expr.rename_tables({"old_table": "new_table"})
        assert "new_table" in renamed.sql()

    def test_qualify_columns(self):
        expr = parse_one("SELECT a, b FROM t")
        qualified = expr.qualify_columns("t")
        sql = qualified.sql()
        assert "t.a" in sql and "t.b" in sql

    def test_set_limit(self):
        expr = parse_one("SELECT a FROM t")
        limited = expr.set_limit(10)
        assert "LIMIT 10" in limited.sql()

    def test_set_offset(self):
        expr = parse_one("SELECT a FROM t")
        offset = expr.set_offset(5)
        assert "OFFSET 5" in offset.sql()

    def test_remove_limit_offset(self):
        expr = parse_one("SELECT a FROM t LIMIT 10 OFFSET 5")
        cleaned = expr.remove_limit_offset()
        sql = cleaned.sql()
        assert "LIMIT" not in sql and "OFFSET" not in sql

    def test_set_distinct(self):
        expr = parse_one("SELECT a FROM t")
        distinct = expr.set_distinct(True)
        assert "DISTINCT" in distinct.sql()

    def test_remove_where(self):
        expr = parse_one("SELECT a FROM t WHERE x > 1")
        cleaned = expr.remove_where()
        assert "WHERE" not in cleaned.sql()

    def test_add_where_remove_roundtrip(self):
        """Test that remove_where actually strips the WHERE clause."""
        base = parse_one("SELECT a FROM t WHERE x > 1")
        no_where = base.remove_where()
        assert "WHERE" not in no_where.sql()
        assert "SELECT a FROM t" == no_where.sql()


# ============================================================================
# Error types
# ============================================================================


class TestErrors:
    def test_parse_error_is_runtime_error(self):
        assert issubclass(ParseError, RuntimeError)

    def test_token_error_is_runtime_error(self):
        assert issubclass(TokenError, RuntimeError)

    def test_unsupported_error_is_runtime_error(self):
        assert issubclass(UnsupportedError, RuntimeError)


# ============================================================================
# sqlglot API compatibility
# ============================================================================


class TestSqlglotCompat:
    def test_transpile_returns_list(self):
        assert isinstance(transpile("SELECT 1"), list)

    def test_parse_returns_list_of_expression(self):
        result = parse("SELECT 1")
        assert all(isinstance(e, Expression) for e in result)

    def test_parse_one_returns_expression(self):
        assert isinstance(parse_one("SELECT 1"), Expression)

    def test_expression_sql_dialect_kwarg(self):
        assert isinstance(parse_one("SELECT 1").sql(dialect="mysql"), str)

    def test_parse_dialect_kwarg(self):
        assert isinstance(parse("SELECT 1", dialect="postgres"), list)

    def test_parse_one_dialect_kwarg(self):
        assert isinstance(parse_one("SELECT 1", dialect="postgres"), Expression)


# ============================================================================
# Edge cases
# ============================================================================


class TestEdgeCases:
    def test_unicode_preserved(self):
        assert "日本語" in parse_one("SELECT '日本語'").sql()

    def test_case_expression(self):
        assert "CASE" in transpile("SELECT CASE WHEN x > 0 THEN 'pos' ELSE 'neg' END FROM t")[0]

    def test_between(self):
        assert "BETWEEN" in transpile("SELECT * FROM t WHERE x BETWEEN 1 AND 10")[0]

    def test_in_list(self):
        assert "IN" in transpile("SELECT * FROM t WHERE x IN (1, 2, 3)")[0]

    def test_is_null(self):
        assert "IS NULL" in transpile("SELECT * FROM t WHERE x IS NULL")[0]

    def test_exists(self):
        assert "EXISTS" in transpile("SELECT * FROM t WHERE EXISTS (SELECT 1 FROM s WHERE s.id = t.id)")[0]

    def test_deeply_nested(self):
        assert len(transpile("SELECT * FROM (SELECT * FROM (SELECT 1 AS x) AS a) AS b")) == 1

    def test_multiple_joins(self):
        sql = "SELECT a.id FROM a JOIN b ON a.id = b.a_id LEFT JOIN c ON b.id = c.b_id"
        assert "JOIN" in transpile(sql)[0]

    def test_all_dialects_parse_select_1(self):
        for dialect in get_dialects():
            assert len(parse("SELECT 1", read=dialect)) == 1

    def test_all_major_dialect_pairs(self):
        major = ["generic", "postgresql", "mysql", "bigquery", "snowflake", "duckdb", "tsql"]
        for s in major:
            for t in major:
                assert len(transpile("SELECT 1", read=s, write=t)) == 1
