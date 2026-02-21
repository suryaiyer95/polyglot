"""Head-to-head speed benchmark: Rust polyglot.analyze_tags vs Python/sqlglot."""
import time
import sys

import polyglot
import sqlglot.expressions as exp
from sqlglot import parse_one


# Python/sqlglot reference implementations
def parse_query(query, dialect="snowflake"):
    try:
        return parse_one(query, read=dialect)
    except Exception:
        return None

def run_all_tags_python(sql):
    parsed = parse_query(sql)
    # create_or_replace_table
    q = " ".join(sql.replace("\n", " ").lower().split())
    _ = "create or replace table" in q
    if parsed is None:
        return
    # select_star
    for sel in parsed.find_all(exp.Select):
        for e in sel.args.get("expressions", []):
            isinstance(e, exp.Star) or isinstance(e.args.get("this"), exp.Star)
    # filter_has_func
    for w in parsed.find_all(exp.Where):
        funcs = list(w.find_all(exp.Func))
        for f in funcs:
            list(f.find_all(exp.Column))
    # join_has_func
    for j in parsed.find_all(exp.Join):
        on = j.args.get("on")
        if on:
            funcs = list(on.find_all(exp.Func))
            for f in funcs:
                list(f.find_all(exp.Column))
    # agg_before_join (simplified BFS)
    from collections import deque
    queue = deque([parsed])
    while queue:
        level_size = len(queue)
        for i in range(level_size):
            if isinstance(queue[i], exp.Join):
                break
        else:
            for _ in range(level_size):
                node = queue.popleft()
                if node is None:
                    continue
                for child in node.args.values():
                    if isinstance(child, list):
                        for item in child:
                            queue.append(item)
                    elif isinstance(child, exp.Expression):
                        queue.append(child)
            continue
        break
    # select_without_limit
    _ = parsed.find(exp.Limit)


def load_queries(filepath, max_queries=None):
    queries = []
    with open(filepath, "r", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                queries.append(line)
                if max_queries and len(queries) >= max_queries:
                    break
    return queries


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-queries", type=int, default=5000)
    args = parser.parse_args()

    csv_files = [
        "/Users/surya/code/altimateai/block_queries.csv",
        "/Users/surya/code/altimateai/coinbase_queries.csv",
        "/Users/surya/code/altimateai/cisco_queries.csv",
    ]

    all_queries = []
    for f in csv_files:
        all_queries.extend(load_queries(f, args.max_queries))

    n = len(all_queries)
    print(f"Loaded {n} queries from {len(csv_files)} files\n")

    # Warm up
    for sql in all_queries[:100]:
        polyglot.analyze_tags(sql, dialect="snowflake")
        run_all_tags_python(sql)

    # Benchmark Rust
    print("Running Rust (polyglot.analyze_tags)...")
    t0 = time.perf_counter()
    for sql in all_queries:
        try:
            polyglot.analyze_tags(sql, dialect="snowflake")
        except Exception:
            pass
    rust_time = time.perf_counter() - t0

    # Benchmark Python/sqlglot
    print("Running Python/sqlglot...")
    t0 = time.perf_counter()
    for sql in all_queries:
        try:
            run_all_tags_python(sql)
        except Exception:
            pass
    py_time = time.perf_counter() - t0

    print(f"\n{'='*50}")
    print(f"{'Queries':>20}: {n:,}")
    print(f"{'Rust time':>20}: {rust_time:.2f}s  ({n/rust_time:,.0f} q/s)")
    print(f"{'Python/sqlglot time':>20}: {py_time:.2f}s  ({n/py_time:,.0f} q/s)")
    print(f"{'Speedup':>20}: {py_time/rust_time:.1f}x faster")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
