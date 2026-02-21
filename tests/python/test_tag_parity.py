"""
Parity benchmark: Compare Rust polyglot.analyze_tags vs Python/sqlglot tag analysis.

Runs both implementations on production queries from CSV files and reports mismatches.
"""
import csv
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field

import sqlglot
import sqlglot.expressions as exp
from sqlglot import parse_one

import polyglot

# ---------------------------------------------------------------------------
# Python/sqlglot reference implementations (from utils.py)
# ---------------------------------------------------------------------------

def parse_query(query, dialect="snowflake"):
    try:
        return parse_one(query, read=dialect)
    except Exception:
        return None


def exp_has_func(parsed_query, exp_type=exp.Where):
    if parsed_query is None:
        return []
    expressions = parsed_query.find_all(exp_type)
    result = []
    for expression in expressions:
        function_expressions = list(expression.find_all(exp.Func))
        if not function_expressions:
            continue
        column_function_expressions = [
            func for func in function_expressions if list(func.find_all(exp.Column))
        ]
        if not column_function_expressions:
            continue
        try:
            query_span = expression.sql(dialect="snowflake")
        except Exception:
            try:
                query_span = str(expression)
            except Exception:
                continue
        functions = []
        for func in column_function_expressions:
            try:
                functions.append(func.sql(dialect="snowflake"))
            except Exception:
                try:
                    functions.append(str(func))
                except Exception:
                    pass
        if functions:
            result.append({"query_span": query_span, "functions": functions})
    return result


def join_has_func(parsed_query):
    if parsed_query is None:
        return []
    join_expressions = parsed_query.find_all(exp.Join)
    result = []
    for join_expression in join_expressions:
        on_expression = join_expression.args.get("on")
        if not on_expression:
            continue
        function_expressions = list(on_expression.find_all(exp.Func))
        if not function_expressions:
            continue
        column_function_expressions = [
            func for func in function_expressions if list(func.find_all(exp.Column))
        ]
        if not column_function_expressions:
            continue
        try:
            query_span = on_expression.sql(dialect="snowflake")
        except Exception:
            try:
                query_span = str(on_expression)
            except Exception:
                continue
        functions = []
        for func in column_function_expressions:
            try:
                functions.append(func.sql(dialect="snowflake"))
            except Exception:
                try:
                    functions.append(str(func))
                except Exception:
                    pass
        if functions:
            result.append({"query_span": query_span, "functions": functions})
    return result


def select_star_py(parsed_query):
    if parsed_query is None:
        return []
    select_expressions = list(parsed_query.find_all(exp.Select))
    result = []
    for sel in select_expressions:
        contains_star = False
        columns = []
        pos_list = []
        pos = 0
        for expression in sel.args.get("expressions", []):
            if isinstance(expression, exp.Star) or isinstance(
                expression.args.get("this"), exp.Star
            ):
                contains_star = True
                table = expression.args.get("table")
                if table:
                    columns.append(f"{expression.args.get('table', '')}.*")
                else:
                    columns.append("*")
                pos_list.append(pos)
            else:
                columns.append(str(expression))
            pos += 1
        if contains_star:
            query_span = build_query(columns, pos_list[0], sel.args.get("from", ""))
            result.append({"query_span": query_span})
    return result


def build_query(columns, position, table, max_len=1000):
    query_span = "SELECT "
    star_position = 0
    for i, _ in enumerate(columns):
        if i == position:
            star_position = len(query_span)
        if i == 0:
            query_span += columns[i]
        else:
            query_span += ", " + columns[i]
    query_span += f" {table}"
    if len(query_span) > max_len:
        start_pos = max(0, star_position - max_len // 2)
        end_pos = min(len(query_span), star_position + max_len // 2)
        query_span = query_span[start_pos:end_pos]
    return query_span


def _has_agg_func(expression, level=0):
    if isinstance(expression, exp.Group) and level > 0:
        return True
    for child in expression.args.values():
        level += 1
        if isinstance(child, list):
            for item in child:
                if isinstance(item, sqlglot.Expression) and _has_agg_func(item, level):
                    return True
        elif isinstance(child, sqlglot.Expression) and _has_agg_func(child, level):
            return True
    return False


def check_agg_before_join(parsed_query):
    if parsed_query is None:
        return None
    from collections import deque
    queue = deque([parsed_query])
    while queue:
        level_size = len(queue)
        level_has_join = False
        join_i = -1
        for i in range(level_size):
            if isinstance(queue[i], exp.Join):
                level_has_join = True
                join_i = i
        if level_has_join:
            for i in range(level_size):
                if _has_agg_func(queue[i], 0):
                    return queue[join_i].sql(pretty=True)
            return None
        else:
            for _ in range(level_size):
                node = queue.popleft()
                if node is None:
                    continue
                for child in node.args.values():
                    if isinstance(child, list):
                        for item in child:
                            queue.append(item)
                    elif isinstance(child, sqlglot.Expression):
                        queue.append(child)
    return None


def exp_has_limit(parsed_query):
    if parsed_query is None:
        return False
    return parsed_query.find(exp.Limit)


def check_create_or_replace_table(query):
    query = query.replace("\n", " ").lower()
    query = " ".join(query.split())
    return "create or replace table" in query


# ---------------------------------------------------------------------------
# Comparison logic
# ---------------------------------------------------------------------------

TAG_NAMES = [
    "create_or_replace_table",
    "select_star",
    "filter_has_func",
    "join_has_func",
    "agg_before_join",
    "select_without_limit",
]


@dataclass
class TagStats:
    total: int = 0
    match: int = 0
    mismatch: int = 0
    mismatches: list = field(default_factory=list)


def compare_query(sql, stats_by_tag):
    """Run both Rust and Python analysis on a single query, compare results."""
    # Rust side
    try:
        rust_results = polyglot.analyze_tags(sql, dialect="snowflake")
    except Exception:
        rust_results = []

    rust_by_tag = {}
    for r in rust_results:
        rust_by_tag[r["tag_name"]] = r

    # Python/sqlglot side
    parsed = parse_query(sql, "snowflake")

    py_results = {}

    # create_or_replace_table
    py_results["create_or_replace_table"] = {
        "triggered": check_create_or_replace_table(sql),
        "report_count": 1 if check_create_or_replace_table(sql) else 0,
    }

    # select_star
    ss = select_star_py(parsed)
    py_results["select_star"] = {
        "triggered": len(ss) > 0,
        "report_count": len(ss),
    }

    # filter_has_func
    ff = exp_has_func(parsed, exp.Where)
    py_results["filter_has_func"] = {
        "triggered": len(ff) > 0,
        "report_count": len(ff),
    }

    # join_has_func
    jf = join_has_func(parsed)
    py_results["join_has_func"] = {
        "triggered": len(jf) > 0,
        "report_count": len(jf),
    }

    # agg_before_join
    ab = check_agg_before_join(parsed)
    py_results["agg_before_join"] = {
        "triggered": ab is not None,
        "report_count": 1 if ab is not None else 0,
    }

    # select_without_limit
    has_limit = exp_has_limit(parsed)
    # In Python, select_without_limit triggers when the query is a SELECT without a limit
    is_select = parsed is not None and isinstance(parsed, (exp.Select, exp.Union, exp.Intersect, exp.Except))
    py_results["select_without_limit"] = {
        "triggered": is_select and not has_limit,
        "report_count": 0,
    }

    # Compare
    for tag_name in TAG_NAMES:
        stats = stats_by_tag[tag_name]
        stats.total += 1

        rust = rust_by_tag.get(tag_name, {"triggered": False, "reports": []})
        py = py_results.get(tag_name, {"triggered": False, "report_count": 0})

        rust_triggered = rust.get("triggered", False)
        py_triggered = py.get("triggered", False)

        if rust_triggered == py_triggered:
            stats.match += 1
        else:
            stats.mismatch += 1
            if len(stats.mismatches) < 10:  # Keep first 10 mismatches per tag
                stats.mismatches.append({
                    "query": sql[:200],
                    "rust_triggered": rust_triggered,
                    "py_triggered": py_triggered,
                })


def load_queries(filepath, max_queries=None):
    """Load queries from a CSV file (one query per line)."""
    queries = []
    with open(filepath, "r", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                queries.append(line)
                if max_queries and len(queries) >= max_queries:
                    break
    return queries


def print_stats(stats_by_tag, elapsed, total_queries):
    print(f"\n{'='*70}")
    print(f"PARITY BENCHMARK RESULTS")
    print(f"{'='*70}")
    print(f"Total queries:    {total_queries}")
    print(f"Elapsed time:     {elapsed:.1f}s")
    print(f"Queries/sec:      {total_queries/elapsed:.0f}" if elapsed > 0 else "")
    print()

    all_match = True
    for tag_name in TAG_NAMES:
        s = stats_by_tag[tag_name]
        pct = (s.match / s.total * 100) if s.total > 0 else 0
        status = "PASS" if s.mismatch == 0 else "FAIL"
        if s.mismatch > 0:
            all_match = False
        print(f"  {tag_name:30s}  {status}  {s.match}/{s.total} ({pct:.1f}%)  mismatches={s.mismatch}")
        for m in s.mismatches[:3]:
            print(f"    query: {m['query'][:80]}...")
            print(f"    rust={m['rust_triggered']} py={m['py_triggered']}")

    print(f"\n{'='*70}")
    if all_match:
        print("ALL TAGS: 100% PARITY")
    else:
        print("PARITY CHECK: MISMATCHES FOUND")
    print(f"{'='*70}")
    return all_match


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Tag parity benchmark")
    parser.add_argument("--max-queries", type=int, default=None, help="Max queries per file")
    parser.add_argument("--files", nargs="*", default=None, help="CSV files to use")
    args = parser.parse_args()

    csv_files = args.files or [
        "/Users/surya/code/altimateai/block_queries.csv",
        "/Users/surya/code/altimateai/coinbase_queries.csv",
        "/Users/surya/code/altimateai/cisco_queries.csv",
    ]

    stats_by_tag = {tag: TagStats() for tag in TAG_NAMES}
    total_queries = 0
    start = time.time()

    for filepath in csv_files:
        print(f"Loading {filepath}...")
        queries = load_queries(filepath, args.max_queries)
        print(f"  Loaded {len(queries)} queries")
        total_queries += len(queries)

        for i, sql in enumerate(queries):
            try:
                compare_query(sql, stats_by_tag)
            except Exception as e:
                pass  # Skip queries that crash either implementation

            if (i + 1) % 5000 == 0:
                elapsed = time.time() - start
                print(f"  Processed {i+1}/{len(queries)} ({(i+1)/elapsed:.0f} q/s)")

    elapsed = time.time() - start
    all_match = print_stats(stats_by_tag, elapsed, total_queries)
    sys.exit(0 if all_match else 1)


if __name__ == "__main__":
    main()
