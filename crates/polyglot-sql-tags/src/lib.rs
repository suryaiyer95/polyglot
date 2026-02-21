//! SQL query tag analysis — detects anti-patterns natively in Rust.
//!
//! This crate accepts raw SQL, parses it once using `polyglot-sql`, and runs
//! all tag analyses entirely in Rust. Python calls one function, Rust does
//! all the work. Zero AST traversal in Python.

pub mod predicates;
pub mod tags;
pub mod types;
pub mod walk;

use polyglot_sql::dialects::DialectType;
use types::{AnalysisConfig, TagResult};

/// Run all tag analyses on a single SQL string.
///
/// 1. Runs string-only tags (create_or_replace_table) without parsing.
/// 2. Parses SQL once.
/// 3. Runs all AST-based tags on each parsed statement.
/// 4. On parse failure, returns not_triggered for all AST tags.
pub fn analyze_tags(sql: &str, dialect: DialectType, config: &AnalysisConfig) -> Vec<TagResult> {
    let skip = &config.skip_tags;
    let mut results = Vec::new();

    // String-only tag — no parsing needed
    if !skip.iter().any(|s| s == tags::create_or_replace_table::TAG_NAME) {
        results.push(tags::create_or_replace_table::check(sql));
    }

    // Parse SQL — on failure, return not_triggered for all AST tags
    let statements = match polyglot_sql::parse(sql, dialect) {
        Ok(stmts) => stmts,
        Err(_) => {
            push_not_triggered_ast_tags(&mut results, skip);
            return results;
        }
    };

    if statements.is_empty() {
        push_not_triggered_ast_tags(&mut results, skip);
        return results;
    }

    // Run AST tags on each statement, collecting results
    // For multi-statement SQL, we aggregate: triggered if ANY statement triggers
    let mut select_star = TagResult::not_triggered(tags::select_star::TAG_NAME);
    let mut filter_has_func = TagResult::not_triggered(tags::filter_has_func::TAG_NAME);
    let mut join_has_func = TagResult::not_triggered(tags::join_has_func::TAG_NAME);
    let mut agg_before_join = TagResult::not_triggered(tags::agg_before_join::TAG_NAME);
    let mut select_without_limit = TagResult::not_triggered(tags::select_without_limit::TAG_NAME);

    for stmt in &statements {
        if !skip.iter().any(|s| s == tags::select_star::TAG_NAME) {
            let r = tags::select_star::check(stmt, dialect);
            if r.triggered {
                select_star = r;
            }
        }
        if !skip.iter().any(|s| s == tags::filter_has_func::TAG_NAME) {
            let r = tags::filter_has_func::check(stmt, dialect);
            if r.triggered {
                filter_has_func = r;
            }
        }
        if !skip.iter().any(|s| s == tags::join_has_func::TAG_NAME) {
            let r = tags::join_has_func::check(stmt, dialect);
            if r.triggered {
                join_has_func = r;
            }
        }
        if !skip.iter().any(|s| s == tags::agg_before_join::TAG_NAME) {
            let r = tags::agg_before_join::check(stmt);
            if r.triggered {
                agg_before_join = r;
            }
        }
        if !skip.iter().any(|s| s == tags::select_without_limit::TAG_NAME) {
            let r = tags::select_without_limit::check(stmt);
            if r.triggered {
                select_without_limit = r;
            }
        }
    }

    if !skip.iter().any(|s| s == tags::select_star::TAG_NAME) {
        results.push(select_star);
    }
    if !skip.iter().any(|s| s == tags::filter_has_func::TAG_NAME) {
        results.push(filter_has_func);
    }
    if !skip.iter().any(|s| s == tags::join_has_func::TAG_NAME) {
        results.push(join_has_func);
    }
    if !skip.iter().any(|s| s == tags::agg_before_join::TAG_NAME) {
        results.push(agg_before_join);
    }
    if !skip.iter().any(|s| s == tags::select_without_limit::TAG_NAME) {
        results.push(select_without_limit);
    }

    results
}

fn push_not_triggered_ast_tags(results: &mut Vec<TagResult>, skip: &[String]) {
    if !skip.iter().any(|s| s == tags::select_star::TAG_NAME) {
        results.push(TagResult::not_triggered(tags::select_star::TAG_NAME));
    }
    if !skip.iter().any(|s| s == tags::filter_has_func::TAG_NAME) {
        results.push(TagResult::not_triggered(tags::filter_has_func::TAG_NAME));
    }
    if !skip.iter().any(|s| s == tags::join_has_func::TAG_NAME) {
        results.push(TagResult::not_triggered(tags::join_has_func::TAG_NAME));
    }
    if !skip.iter().any(|s| s == tags::agg_before_join::TAG_NAME) {
        results.push(TagResult::not_triggered(tags::agg_before_join::TAG_NAME));
    }
    if !skip.iter().any(|s| s == tags::select_without_limit::TAG_NAME) {
        results.push(TagResult::not_triggered(tags::select_without_limit::TAG_NAME));
    }
}

/// Batch analyze multiple SQL queries. Returns one Vec<TagResult> per query.
///
/// When the `parallel` feature is enabled, uses rayon for parallelism.
#[cfg(feature = "parallel")]
pub fn analyze_tags_batch(
    queries: &[&str],
    dialect: DialectType,
    config: &AnalysisConfig,
) -> Vec<Vec<TagResult>> {
    use rayon::prelude::*;
    queries
        .par_iter()
        .map(|sql| analyze_tags(sql, dialect, config))
        .collect()
}

/// Batch analyze multiple SQL queries (sequential fallback).
#[cfg(not(feature = "parallel"))]
pub fn analyze_tags_batch(
    queries: &[&str],
    dialect: DialectType,
    config: &AnalysisConfig,
) -> Vec<Vec<TagResult>> {
    queries
        .iter()
        .map(|sql| analyze_tags(sql, dialect, config))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn analyze_tags_select_star() {
        let results = analyze_tags(
            "SELECT * FROM t",
            DialectType::Snowflake,
            &AnalysisConfig::default(),
        );
        let star = results.iter().find(|r| r.tag_name == "select_star").unwrap();
        assert!(star.triggered);
        let limit = results.iter().find(|r| r.tag_name == "select_without_limit").unwrap();
        assert!(limit.triggered);
    }

    #[test]
    fn analyze_tags_parse_failure() {
        let results = analyze_tags(
            "NOT VALID SQL !!@#$",
            DialectType::Snowflake,
            &AnalysisConfig::default(),
        );
        // Should have all 6 tags, all not triggered (except maybe create_or_replace if it matches)
        assert!(results.len() == 6);
        for r in &results {
            assert!(!r.triggered);
        }
    }

    #[test]
    fn analyze_tags_with_skip() {
        let config = AnalysisConfig {
            skip_tags: vec!["select_star".to_string()],
        };
        let results = analyze_tags("SELECT * FROM t", DialectType::Snowflake, &config);
        assert!(results.iter().all(|r| r.tag_name != "select_star"));
        assert!(results.len() == 5);
    }

    #[test]
    fn batch_analyze() {
        let queries = vec!["SELECT * FROM t", "SELECT a FROM t LIMIT 10"];
        let results = analyze_tags_batch(&queries, DialectType::Snowflake, &AnalysisConfig::default());
        assert_eq!(results.len(), 2);
        // First query: select_star and select_without_limit triggered
        let q1_star = results[0].iter().find(|r| r.tag_name == "select_star").unwrap();
        assert!(q1_star.triggered);
        // Second query: not triggered
        let q2_star = results[1].iter().find(|r| r.tag_name == "select_star").unwrap();
        assert!(!q2_star.triggered);
        let q2_limit = results[1].iter().find(|r| r.tag_name == "select_without_limit").unwrap();
        assert!(!q2_limit.triggered);
    }
}
