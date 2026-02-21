//! Detect functions applied to columns in WHERE clauses.
//!
//! Matches Python's `exp_has_func(parsed_query, exp.Where)` which uses
//! `find_all(exp.Where)` to find WHERE clauses throughout the entire AST,
//! including in SELECT, DELETE, UPDATE, and nested structures like EXISTS.

use crate::predicates::find_column_functions;
use crate::types::{TagReport, TagResult};
use crate::walk::deep_dfs;
use polyglot_sql::dialects::DialectType;
use polyglot_sql::expressions::{Expression, Where};

pub const TAG_NAME: &str = "filter_has_func";

pub fn check(expr: &Expression, dialect: DialectType) -> TagResult {
    // Use deep_dfs to find ALL statements with WHERE clauses.
    // deep_dfs handles every expression type (Exists, Subquery, etc.),
    // so it correctly finds nested SELECTs inside EXISTS subqueries.
    let mut where_parents: Vec<&Expression> = Vec::new();
    deep_dfs(expr, &mut |e| {
        match e {
            Expression::Select(sel) if sel.where_clause.is_some() => where_parents.push(e),
            Expression::Delete(del) if del.where_clause.is_some() => where_parents.push(e),
            Expression::Update(upd) if upd.where_clause.is_some() => where_parents.push(e),
            _ => {}
        }
    });

    let mut reports = Vec::new();
    for parent in where_parents {
        let wc = match parent {
            Expression::Select(sel) => sel.where_clause.as_ref().unwrap(),
            Expression::Delete(del) => del.where_clause.as_ref().unwrap(),
            Expression::Update(upd) => upd.where_clause.as_ref().unwrap(),
            _ => unreachable!(),
        };
        check_where_clause(wc, dialect, &mut reports);
    }

    if reports.is_empty() {
        TagResult::not_triggered(TAG_NAME)
    } else {
        TagResult {
            tag_name: TAG_NAME.to_string(),
            triggered: true,
            reports,
        }
    }
}

/// Check a single WHERE clause for column functions.
fn check_where_clause(where_clause: &Where, dialect: DialectType, reports: &mut Vec<TagReport>) {
    let col_funcs = find_column_functions(&where_clause.this);
    if col_funcs.is_empty() {
        return;
    }

    let where_expr = Expression::Where(Box::new(where_clause.clone()));
    let query_span = where_expr.sql_for(dialect);
    if query_span.is_empty() {
        return;
    }

    let functions: Vec<String> = col_funcs
        .iter()
        .map(|f| f.sql_for(dialect))
        .filter(|s| !s.is_empty())
        .collect();

    if !functions.is_empty() {
        reports.push(TagReport {
            query_span,
            functions: Some(functions),
            description: None,
            metadata: None,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(sql: &str) -> Expression {
        polyglot_sql::parse_one(sql, DialectType::Snowflake).unwrap()
    }

    #[test]
    fn triggered_with_function_on_column() {
        let r = check(&parse("SELECT x FROM t WHERE UPPER(name) = 'FOO'"), DialectType::Snowflake);
        assert!(r.triggered);
        assert_eq!(r.reports.len(), 1);
        let funcs = r.reports[0].functions.as_ref().unwrap();
        assert!(funcs.iter().any(|f| f.contains("UPPER")));
    }

    #[test]
    fn not_triggered_without_function() {
        let r = check(&parse("SELECT x FROM t WHERE name = 'FOO'"), DialectType::Snowflake);
        assert!(!r.triggered);
    }

    #[test]
    fn not_triggered_with_function_on_literal() {
        let r = check(&parse("SELECT x FROM t WHERE UPPER('hello') = 'HELLO'"), DialectType::Snowflake);
        assert!(!r.triggered);
    }

    #[test]
    fn triggered_in_delete_where() {
        let r = check(&parse("DELETE FROM t WHERE UPPER(name) = 'FOO'"), DialectType::Snowflake);
        assert!(r.triggered);
    }

    #[test]
    fn triggered_in_update_where() {
        let r = check(&parse("UPDATE t SET x = 1 WHERE LOWER(name) = 'foo'"), DialectType::Snowflake);
        assert!(r.triggered);
    }

    #[test]
    fn triggered_in_nested_subquery_where() {
        let r = check(
            &parse("SELECT * FROM t WHERE EXISTS (SELECT 1 FROM s WHERE UPPER(s.name) = t.name)"),
            DialectType::Snowflake,
        );
        assert!(r.triggered);
    }

    #[test]
    fn triggered_in_delete_with_exists_subquery() {
        let r = check(
            &parse("DELETE FROM t WHERE EXISTS (SELECT 1 FROM s WHERE UPPER(s.name) = t.name)"),
            DialectType::Snowflake,
        );
        assert!(r.triggered);
    }
}

// Tests with exact production queries
#[cfg(test)]
mod production_tests {
    use super::*;

    #[test]
    fn triggered_delete_exists_simple() {
        let sql = r#"DELETE FROM "t1" WHERE EXISTS (SELECT 1 FROM "t2" WHERE "t1"."id" = "t2"."id")"#;
        let r = check(&polyglot_sql::parse_one(sql, DialectType::Snowflake).unwrap(), DialectType::Snowflake);
        assert!(r.triggered);
    }

    #[test]
    fn triggered_delete_exists_three_part_column() {
        // Three-part column references are parsed as Dot(Column, Identifier).
        // deep_dfs must recurse through Dot to find the Column inside.
        let sql = r#"DELETE FROM "ORACLE_ERP"."ARENA_BOM_EXTRACT" WHERE EXISTS (SELECT 1 FROM "FIVETRAN_EXPERTS_STEAMED_STAGING"."ORACLE_ERP_ARENA_B-STAGING-FF5C0857-8605-427E-AB1C-9227CD33703E" WHERE "ORACLE_ERP"."ARENA_BOM_EXTRACT"."_FILE" = "FIVETRAN_EXPERTS_STEAMED_STAGING"."ORACLE_ERP_ARENA_B-STAGING-FF5C0857-8605-427E-AB1C-9227CD33703E"."_FILE")"#;
        let r = check(&polyglot_sql::parse_one(sql, DialectType::Snowflake).unwrap(), DialectType::Snowflake);
        assert!(r.triggered);
    }

    #[test]
    fn triggered_via_analyze_tags() {
        let sql = r#"DELETE FROM "S"."T" WHERE EXISTS (SELECT 1 FROM "S2"."T2" WHERE "S"."T"."col" = "S2"."T2"."col")"#;
        let results = crate::analyze_tags(sql, DialectType::Snowflake, &crate::types::AnalysisConfig::default());
        let ff = results.iter().find(|r| r.tag_name == "filter_has_func").unwrap();
        assert!(ff.triggered);
    }
}
