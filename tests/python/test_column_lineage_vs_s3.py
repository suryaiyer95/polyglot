"""
Column Lineage: Rust vs S3 Production Comparison

Compares the Rust column_lineage() output against S3 production lineage data
for Block tenant Snowflake queries.

Flow:
  1. Load SELECT queries from block.jsonl (fetched from ClickHouse)
  2. Run polyglot.column_lineage() on each
  3. Load S3 lineage edges for Block
  4. Compare: do Rust-discovered source columns appear in S3?
"""

import json
import time
import sys
import re
from collections import Counter, defaultdict
from pathlib import Path

import polyglot

# ---------------------------------------------------------------------------
# 1. Load queries
# ---------------------------------------------------------------------------

BLOCK_JSONL = Path("/Users/surya/code/altimateai/benchmark_queries/block.jsonl")


def load_select_queries(path: Path, limit: int = 0) -> list[str]:
    """Load queries from JSONL, filtering for SELECT statements."""
    queries = []
    with open(path) as f:
        for line in f:
            row = json.loads(line)
            sql = row.get("query_text", "").strip()
            if sql and re.match(r"^\s*(WITH|SELECT)\b", sql, re.IGNORECASE):
                queries.append(sql)
                if limit and len(queries) >= limit:
                    break
    return queries


# ---------------------------------------------------------------------------
# 2. Run Rust column lineage
# ---------------------------------------------------------------------------


def run_rust_lineage(queries: list[str], dialect: str = "snowflake"):
    """Run column_lineage on each query. Returns results and stats."""
    results = []
    errors = []
    timings = []

    for i, sql in enumerate(queries):
        t0 = time.perf_counter()
        try:
            result = polyglot.column_lineage(sql, dialect=dialect)
            elapsed = time.perf_counter() - t0
            timings.append(elapsed)
            results.append({
                "index": i,
                "sql_preview": sql[:120],
                "edges": result.get("edges", []),
                "errors": result.get("errors", []),
                "elapsed_ms": elapsed * 1000,
            })
        except Exception as e:
            elapsed = time.perf_counter() - t0
            timings.append(elapsed)
            errors.append({
                "index": i,
                "sql_preview": sql[:120],
                "error": str(e),
                "elapsed_ms": elapsed * 1000,
            })

        if (i + 1) % 5000 == 0:
            print(f"  [{i+1}/{len(queries)}] processed... "
                  f"({len(errors)} errors so far)", flush=True)

    return results, errors, timings


# ---------------------------------------------------------------------------
# 3. Load S3 lineage data
# ---------------------------------------------------------------------------

def load_s3_lineage(tenant: str = "block", date: str = "2025-02-20"):
    """Load all S3 lineage edges for a given date."""
    import pandas as pd

    year, month, day = date.split("-")
    pairs = set()
    source_columns = set()

    found_hours = []
    for hour in range(24):
        hour_str = str(hour).zfill(2)
        s3_path = (
            f"s3://altimate-data-pipeline-outputs-prod/PRD/"
            f"tenant_name={tenant}/entity_type=lineage/"
            f"database_type=column_lineage/year={year}/month={month}/"
            f"day={day}/hour={hour_str}/data.parquet"
        )
        try:
            df = pd.read_parquet(s3_path)
            if not df.empty:
                found_hours.append(hour_str)
                for _, row in df.iterrows():
                    src = row["column_source_rk"]
                    tgt = row["column_target_rk"]
                    pairs.add((src, tgt))
                    source_columns.add(src)
        except Exception:
            pass

    print(f"  S3 {date}: {len(pairs):,} edges from hours: {', '.join(found_hours)}")
    return pairs, source_columns


def parse_resource_key(rk: str):
    """Parse 'snowflake://database.schema/table/column' into (database, schema, table, column)."""
    # snowflake://app_bi.hexagon_intermediates/temp_fact_daily_processing_summary/gpv_gross_base_unit
    m = re.match(r"snowflake://([^.]+)\.([^/]+)/([^/]+)/(.+)", rk)
    if m:
        return m.group(1), m.group(2), m.group(3), m.group(4)
    return None, None, None, None


def normalize_snowflake_name(name: str) -> str:
    """Normalize Snowflake identifiers: strip quotes, uppercase (Snowflake default)."""
    return name.strip('"').upper()


def build_s3_lookup(source_columns: set):
    """Build lookup tables from S3 resource keys for matching Rust output.

    Rust outputs source_table like 'DB.SCHEMA.TABLE' (3-part Snowflake name)
    and source_column like 'COL'.

    S3 has resource keys like 'snowflake://db.schema/table/column'.

    Build lookups keyed by normalized (db, schema, table, column) tuples.
    """
    # (db, schema, table, column) -> resource key
    full_match = set()
    # (schema, table, column) -> set of resource keys (for 2-part table refs)
    schema_table_col = set()
    # (table, column) -> set of resource keys (for unqualified table refs)
    table_col = set()

    for rk in source_columns:
        db, schema, table, col = parse_resource_key(rk)
        if db and schema and table and col:
            db_n = db.upper()
            schema_n = schema.upper()
            table_n = table.upper()
            col_n = col.upper()
            full_match.add((db_n, schema_n, table_n, col_n))
            schema_table_col.add((schema_n, table_n, col_n))
            table_col.add((table_n, col_n))

    return full_match, schema_table_col, table_col


def parse_rust_source_table(source_table: str):
    """Parse Rust's source_table into (database, schema, table) parts.

    Possible formats:
      'TABLE'               -> (None, None, TABLE)
      'SCHEMA.TABLE'        -> (None, SCHEMA, TABLE)
      'DB.SCHEMA.TABLE'     -> (DB, SCHEMA, TABLE)
      '"DB"."SCHEMA"."TABLE"' -> (DB, SCHEMA, TABLE)
    """
    # Split on dots, respecting quoted identifiers
    parts = []
    current = []
    in_quote = False
    for ch in source_table:
        if ch == '"':
            in_quote = not in_quote
        elif ch == '.' and not in_quote:
            parts.append(''.join(current))
            current = []
        else:
            current.append(ch)
    if current:
        parts.append(''.join(current))

    parts = [normalize_snowflake_name(p) for p in parts]

    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    elif len(parts) == 2:
        return None, parts[0], parts[1]
    elif len(parts) == 1:
        return None, None, parts[0]
    return None, None, None


# ---------------------------------------------------------------------------
# 4. Compare
# ---------------------------------------------------------------------------


def compare_edges(results, s3_pairs, source_columns):
    """Compare Rust edges against S3 lineage data."""
    full_match, schema_table_col, table_col = build_s3_lookup(source_columns)

    total = 0
    matched_full = 0     # db.schema.table.col exact match
    matched_schema = 0   # schema.table.col match
    matched_table = 0    # table.col match
    unmatched = 0
    matched_examples = []
    unmatched_examples = []

    for r in results:
        for edge in r["edges"]:
            total += 1
            src_table = edge.get("source_table", "")
            src_col = normalize_snowflake_name(edge.get("source_column", ""))
            db, schema, table = parse_rust_source_table(src_table)

            found = False

            # Best match: full (db, schema, table, col)
            if db and schema and table:
                if (db, schema, table, src_col) in full_match:
                    matched_full += 1
                    found = True

            # Medium match: (schema, table, col)
            if not found and schema and table:
                if (schema, table, src_col) in schema_table_col:
                    matched_schema += 1
                    found = True

            # Weak match: (table, col)
            if not found and table:
                if (table, src_col) in table_col:
                    matched_table += 1
                    found = True

            if found:
                if len(matched_examples) < 5:
                    matched_examples.append(edge)
            else:
                unmatched += 1
                if len(unmatched_examples) < 15:
                    unmatched_examples.append(edge)

    total_matched = matched_full + matched_schema + matched_table
    return {
        "total": total,
        "matched_full": matched_full,
        "matched_schema": matched_schema,
        "matched_table": matched_table,
        "total_matched": total_matched,
        "unmatched": unmatched,
        "match_rate": total_matched / total * 100 if total else 0,
        "matched_examples": matched_examples,
        "unmatched_examples": unmatched_examples,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0  # 0 = all

    print(f"=== Column Lineage: Rust vs S3 Production ===")
    print(f"Tenant: block | Dialect: snowflake | Query limit: {'all' if not limit else limit}")
    print()

    # Load queries
    print("1. Loading SELECT queries from block.jsonl...")
    queries = load_select_queries(BLOCK_JSONL, limit=limit)
    print(f"   Loaded {len(queries):,} SELECT/WITH queries")
    print()

    # Run Rust lineage
    print("2. Running polyglot.column_lineage() on all queries...")
    t_start = time.perf_counter()
    results, errors, timings = run_rust_lineage(queries)
    t_total = time.perf_counter() - t_start
    print()

    # Stats
    n_with_edges = sum(1 for r in results if r["edges"])
    n_with_errors = sum(1 for r in results if r["errors"])
    n_no_edges = sum(1 for r in results if not r["edges"] and not r["errors"])
    total_edges = sum(len(r["edges"]) for r in results)
    avg_ms = sum(timings) * 1000 / len(timings) if timings else 0
    p50 = sorted(timings)[len(timings) // 2] * 1000 if timings else 0
    p95 = sorted(timings)[int(len(timings) * 0.95)] * 1000 if timings else 0
    p99 = sorted(timings)[int(len(timings) * 0.99)] * 1000 if timings else 0

    print(f"   Rust Lineage Results:")
    print(f"   ─────────────────────")
    print(f"   Queries processed:   {len(results):,} success + {len(errors):,} parse errors")
    print(f"   Queries with edges:  {n_with_edges:,} ({n_with_edges/len(queries)*100:.1f}%)")
    print(f"   Queries, no edges:   {n_no_edges:,} ({n_no_edges/len(queries)*100:.1f}%)")
    print(f"   Queries with warns:  {n_with_errors:,}")
    print(f"   Total edges found:   {total_edges:,}")
    print(f"   Avg edges/query:     {total_edges/n_with_edges:.1f}" if n_with_edges else "")
    print(f"   Total time:          {t_total:.2f}s ({len(queries)/t_total:.0f} queries/sec)")
    print(f"   Avg per query:       {avg_ms:.2f}ms")
    print(f"   P50: {p50:.2f}ms | P95: {p95:.2f}ms | P99: {p99:.2f}ms")
    print()

    # Error breakdown
    if errors:
        err_types = Counter()
        for e in errors:
            msg = e["error"]
            if "Unexpected token" in msg:
                token = re.search(r"Unexpected token: (\w+)", msg)
                err_types[f"Unexpected token: {token.group(1) if token else '?'}"] += 1
            elif "Expected" in msg:
                err_types["Expected token"] += 1
            else:
                err_types[msg[:80]] += 1

        print(f"   Parse Error Breakdown ({len(errors)} total):")
        for err, count in err_types.most_common(15):
            print(f"     {count:>5}  {err}")
        print()

    # Edge type breakdown
    if total_edges > 0:
        lens_types = Counter()
        terminal_kinds = Counter()
        for r in results:
            for e in r["edges"]:
                lens_types[e.get("lens_type", "?")] += 1
                terminal_kinds[e.get("terminal_kind", "?")] += 1

        print(f"   Edge Classification:")
        print(f"     Lens types:     {dict(lens_types.most_common())}")
        print(f"     Terminal kinds: {dict(terminal_kinds.most_common())}")
        print()

    # Edges per query distribution
    if n_with_edges:
        edge_counts = [len(r["edges"]) for r in results if r["edges"]]
        edge_counts.sort()
        print(f"   Edges per query distribution:")
        print(f"     Min: {edge_counts[0]}  Median: {edge_counts[len(edge_counts)//2]}  "
              f"Max: {edge_counts[-1]}  Mean: {sum(edge_counts)/len(edge_counts):.1f}")
        # Histogram buckets
        buckets = Counter()
        for c in edge_counts:
            if c <= 5:
                buckets["1-5"] += 1
            elif c <= 10:
                buckets["6-10"] += 1
            elif c <= 20:
                buckets["11-20"] += 1
            elif c <= 50:
                buckets["21-50"] += 1
            else:
                buckets["50+"] += 1
        print(f"     Histogram: {dict(buckets)}")
        print()

    # Load S3 data
    print("3. Loading S3 lineage data for comparison...")
    all_s3_pairs = set()
    all_source_cols = set()
    for date in ["2025-02-23", "2025-02-22", "2025-02-21", "2025-02-20",
                 "2025-02-19", "2025-02-18", "2025-02-17"]:
        try:
            pairs, src_cols = load_s3_lineage("block", date)
            all_s3_pairs |= pairs
            all_source_cols |= src_cols
        except Exception as e:
            print(f"   Warning: failed to load {date}: {e}")

    print(f"   Total S3 edges (7 days): {len(all_s3_pairs):,}")
    print(f"   Unique source columns:   {len(all_source_cols):,}")
    print()

    if not all_source_cols:
        print("   SKIP: No S3 data loaded, skipping comparison.")
        return

    # Compare
    print("4. Comparing Rust edges against S3 production lineage...")
    comparison = compare_edges(results, all_s3_pairs, all_source_cols)

    print(f"   ─────────────────────")
    print(f"   Rust edges total:        {comparison['total']:,}")
    print(f"   Matched (db.schema.tbl): {comparison['matched_full']:,}")
    print(f"   Matched (schema.tbl):    {comparison['matched_schema']:,}")
    print(f"   Matched (tbl only):      {comparison['matched_table']:,}")
    print(f"   Total matched:           {comparison['total_matched']:,} ({comparison['match_rate']:.1f}%)")
    print(f"   Not found in S3:         {comparison['unmatched']:,}")
    print()

    if comparison["matched_examples"]:
        print(f"   Sample MATCHED edges:")
        for e in comparison["matched_examples"][:5]:
            print(f"     {e['source_table']}.{e['source_column']} -> {e['target_column']}  "
                  f"[{e['lens_type']}]")
        print()

    if comparison["unmatched_examples"]:
        print(f"   Sample UNMATCHED edges:")
        for e in comparison["unmatched_examples"][:10]:
            print(f"     {e['source_table']}.{e['source_column']} -> {e['target_column']}  "
                  f"[{e.get('lens_type', '?')} | {e.get('terminal_kind', '?')}]")
        print()

    # Analyze why unmatched
    if comparison["unmatched_examples"]:
        print(f"   Unmatched analysis:")
        unmatched_table_parts = Counter()
        for e in comparison["unmatched_examples"]:
            src = e.get("source_table", "")
            parts = len(src.split("."))
            unmatched_table_parts[f"{parts}-part ref"] += 1
        print(f"     Table ref format: {dict(unmatched_table_parts)}")

    print()
    print("=== Done ===")


if __name__ == "__main__":
    main()
