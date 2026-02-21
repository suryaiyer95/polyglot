//! Detect SELECT without LIMIT clause.
//!
//! Python's `exp_has_limit` does `parsed_query.find(exp.Limit)` which searches
//! the ENTIRE tree for any Limit node, including inside subqueries. We match
//! that behavior by using deep_dfs to check all nodes.

use crate::types::TagResult;
use crate::walk::deep_dfs;
use polyglot_sql::expressions::Expression;

pub const TAG_NAME: &str = "select_without_limit";

/// Search the entire expression tree for any LIMIT clause.
/// Matches Python's `parsed_query.find(exp.Limit)` behavior.
fn has_limit_anywhere(expr: &Expression) -> bool {
    let mut found = false;
    deep_dfs(expr, &mut |e| {
        if found {
            return;
        }
        match e {
            Expression::Select(sel) => {
                if sel.limit.is_some() || sel.fetch.is_some() {
                    found = true;
                }
            }
            Expression::Union(u) => {
                if u.limit.is_some() {
                    found = true;
                }
            }
            Expression::Intersect(i) => {
                if i.limit.is_some() {
                    found = true;
                }
            }
            Expression::Except(e) => {
                if e.limit.is_some() {
                    found = true;
                }
            }
            Expression::Subquery(s) => {
                if s.limit.is_some() {
                    found = true;
                }
            }
            _ => {}
        }
    });
    found
}

pub fn check(expr: &Expression) -> TagResult {
    // Only trigger for SELECT-like statements (matches Python's isinstance check)
    match expr {
        Expression::Select(_)
        | Expression::Union(_)
        | Expression::Intersect(_)
        | Expression::Except(_) => {}
        _ => return TagResult::not_triggered(TAG_NAME),
    }

    if has_limit_anywhere(expr) {
        TagResult::not_triggered(TAG_NAME)
    } else {
        TagResult {
            tag_name: TAG_NAME.to_string(),
            triggered: true,
            reports: Vec::new(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use polyglot_sql::dialects::DialectType;

    fn parse(sql: &str) -> Expression {
        polyglot_sql::parse_one(sql, DialectType::Snowflake).unwrap()
    }

    #[test]
    fn triggered_without_limit() {
        let r = check(&parse("SELECT * FROM t"));
        assert!(r.triggered);
    }

    #[test]
    fn not_triggered_with_limit() {
        let r = check(&parse("SELECT * FROM t LIMIT 10"));
        assert!(!r.triggered);
    }

    #[test]
    fn union_without_limit() {
        let r = check(&parse("SELECT * FROM t1 UNION SELECT * FROM t2"));
        assert!(r.triggered);
    }

    #[test]
    fn not_triggered_with_subquery_limit() {
        // Python's find(exp.Limit) finds the inner LIMIT, so has_limit is True
        let r = check(&parse("SELECT * FROM (SELECT * FROM t LIMIT 10)"));
        assert!(!r.triggered);
    }
}
