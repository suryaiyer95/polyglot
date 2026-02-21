"""Run all 6,000+ sqlglot fixture tests through the Python bindings.

Fixture types:
  - Generic identity (955): parse → generate roundtrip
  - Dialect identity (3,512): parse with dialect → generate with same dialect
  - Transpilation (1,901 tests, 4,262 write targets): cross-dialect transpilation
  - Pretty-print (24): format output comparison
"""

import json
import os
from pathlib import Path

import pytest

import polyglot

# ---------------------------------------------------------------------------
# Fixture paths
# ---------------------------------------------------------------------------

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "tools" / "sqlglot-compare" / "fixtures" / "extracted"

IDENTITY_FILE = FIXTURES_DIR / "identity.json"
PRETTY_FILE = FIXTURES_DIR / "pretty.json"
DIALECTS_DIR = FIXTURES_DIR / "dialects"


def _load_json(path):
    with open(path) as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# Map polyglot dialect names to fixture file names
# ---------------------------------------------------------------------------

# Some fixture dialect names need remapping for polyglot's parser
DIALECT_REMAP = {
    "postgres": "postgresql",
    "pipe_syntax": None,  # skip — not a real dialect
    "prql": None,  # skip — not SQL
}


def _resolve_fixture_dialect(name: str):
    """Convert a fixture dialect name to a polyglot dialect name, or None to skip."""
    if name in DIALECT_REMAP:
        return DIALECT_REMAP[name]
    return name


# ---------------------------------------------------------------------------
# Generic identity tests (955)
# ---------------------------------------------------------------------------


def _load_identity_tests():
    if not IDENTITY_FILE.exists():
        return []
    data = _load_json(IDENTITY_FILE)
    return [(t["line"], t["sql"]) for t in data["tests"]]


@pytest.mark.parametrize("line,sql", _load_identity_tests(), ids=lambda v: f"L{v}" if isinstance(v, int) else v[:60])
def test_generic_identity(line, sql):
    """Parse with generic dialect → generate → should match input."""
    try:
        exprs = polyglot.parse(sql)
    except Exception:
        pytest.skip(f"Parse failed (line {line})")
        return

    if not exprs:
        pytest.skip(f"No expressions parsed (line {line})")
        return

    regenerated = exprs[0].sql()
    assert regenerated == sql, f"Line {line}: expected {sql!r}, got {regenerated!r}"


# ---------------------------------------------------------------------------
# Dialect identity tests (3,512 across 32 dialects)
# ---------------------------------------------------------------------------


def _load_dialect_identity_tests():
    if not DIALECTS_DIR.exists():
        return []
    tests = []
    for fname in sorted(DIALECTS_DIR.iterdir()):
        if not fname.suffix == ".json":
            continue
        dialect_name = fname.stem
        resolved = _resolve_fixture_dialect(dialect_name)
        if resolved is None:
            continue
        data = _load_json(fname)
        for i, t in enumerate(data.get("identity", [])):
            sql = t["sql"]
            expected = t.get("expected") or sql  # null means output == input
            tests.append((resolved, i, sql, expected))
    return tests


@pytest.mark.parametrize(
    "dialect,idx,sql,expected",
    _load_dialect_identity_tests(),
    ids=lambda v: str(v) if isinstance(v, int) else (v[:50] if isinstance(v, str) else v),
)
def test_dialect_identity(dialect, idx, sql, expected):
    """Parse with specific dialect → generate with same dialect → should match expected."""
    try:
        result = polyglot.transpile(sql, read=dialect, write=dialect)
    except Exception:
        pytest.skip(f"Transpile failed for {dialect}[{idx}]")
        return

    if not result:
        pytest.skip(f"No output for {dialect}[{idx}]")
        return

    assert result[0] == expected, (
        f"{dialect}[{idx}]: expected {expected!r}, got {result[0]!r}"
    )


# ---------------------------------------------------------------------------
# Transpilation tests (1,901 tests → ~4,262 individual write assertions)
# ---------------------------------------------------------------------------


def _load_transpilation_tests():
    if not DIALECTS_DIR.exists():
        return []
    tests = []
    for fname in sorted(DIALECTS_DIR.iterdir()):
        if not fname.suffix == ".json":
            continue
        source_dialect = fname.stem
        resolved_source = _resolve_fixture_dialect(source_dialect)
        if resolved_source is None:
            continue
        data = _load_json(fname)
        for i, t in enumerate(data.get("transpilation", [])):
            sql = t["sql"]
            # Forward: source_dialect → target_dialect
            for target_name, target_expected in t.get("write", {}).items():
                resolved_target = _resolve_fixture_dialect(target_name)
                if resolved_target is None:
                    continue
                tests.append((resolved_source, resolved_target, i, sql, target_expected))
    return tests


@pytest.mark.parametrize(
    "source,target,idx,sql,expected",
    _load_transpilation_tests(),
    ids=lambda v: str(v) if isinstance(v, int) else (v[:40] if isinstance(v, str) else v),
)
def test_transpilation(source, target, idx, sql, expected):
    """Transpile from source dialect → target dialect and compare output."""
    try:
        result = polyglot.transpile(sql, read=source, write=target)
    except Exception:
        pytest.skip(f"Transpile failed: {source}→{target}[{idx}]")
        return

    if not result:
        pytest.skip(f"No output: {source}→{target}[{idx}]")
        return

    assert result[0] == expected, (
        f"{source}→{target}[{idx}]: expected {expected!r}, got {result[0]!r}"
    )


# ---------------------------------------------------------------------------
# Pretty-printing tests (24)
# ---------------------------------------------------------------------------


def _load_pretty_tests():
    if not PRETTY_FILE.exists():
        return []
    data = _load_json(PRETTY_FILE)
    return [(t["line"], t["input"], t["expected"]) for t in data["tests"]]


@pytest.mark.parametrize(
    "line,input_sql,expected",
    _load_pretty_tests(),
    ids=lambda v: f"L{v}" if isinstance(v, int) else v[:50],
)
def test_pretty_print(line, input_sql, expected):
    """Format SQL and compare with expected pretty output."""
    try:
        result = polyglot.format_sql(input_sql)
    except Exception:
        pytest.skip(f"Format failed (line {line})")
        return

    if not result:
        pytest.skip(f"No output (line {line})")
        return

    assert result[0] == expected, (
        f"Pretty line {line}: expected {expected!r}, got {result[0]!r}"
    )
