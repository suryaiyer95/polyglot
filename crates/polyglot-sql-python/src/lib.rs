//! Python bindings for polyglot-sql.
//!
//! Exposes the full Rust transpiler to Python via PyO3, providing a
//! sqlglot-compatible API: transpile, parse, parse_one, generate,
//! validate, format_sql, lineage, diff, plan, and AST transforms.

use polyglot_sql::ast_transforms;
use polyglot_sql::dialects::{Dialect, DialectType};
use polyglot_sql::diff::{self, DiffConfig, Edit};
use polyglot_sql::expressions::Expression as RustExpression;
use polyglot_sql::generator::Generator;
use polyglot_sql::lineage;
use polyglot_sql::planner::Plan;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use serde_json::Value;
use std::collections::{HashMap, HashSet};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

fn resolve_dialect(name: Option<&str>) -> PyResult<DialectType> {
    match name {
        None | Some("") => Ok(DialectType::Generic),
        Some(s) => s
            .parse::<DialectType>()
            .map_err(|e| PyValueError::new_err(format!("Unknown dialect '{}': {}", s, e))),
    }
}

fn err(e: impl std::fmt::Display) -> PyErr {
    PyRuntimeError::new_err(e.to_string())
}

/// Convert PascalCase to snake_case (matching serde rename_all = "snake_case").
fn pascal_to_snake_case(s: &str) -> String {
    let mut result = String::with_capacity(s.len() + 4);
    let chars: Vec<char> = s.chars().collect();
    for i in 0..chars.len() {
        let c = chars[i];
        if c.is_uppercase() {
            if i > 0 {
                let prev = chars[i - 1];
                let next_is_lower = i + 1 < chars.len() && chars[i + 1].is_lowercase();
                if prev.is_lowercase() || (prev.is_uppercase() && next_is_lower) {
                    result.push('_');
                }
            }
            result.push(c.to_lowercase().next().unwrap());
        } else {
            result.push(c);
        }
    }
    result
}

/// Get the snake_case variant name of an Expression without serde serialization.
fn variant_name_of(expr: &RustExpression) -> String {
    let debug = format!("{:?}", expr);
    let pascal = debug
        .split(|c: char| c == '(' || c == '{' || c == ' ')
        .next()
        .unwrap_or("Expression");
    pascal_to_snake_case(pascal)
}

/// A child value from native field access.
enum NativeChild {
    Expr(RustExpression),
    ExprList(Vec<RustExpression>),
    Str(String),
}

/// Collect all named fields of an Expression without serde serialization.
/// Returns None for unhandled variants (triggers serde fallback).
fn expression_fields_native(expr: &RustExpression) -> Option<Vec<(&'static str, NativeChild)>> {
    use NativeChild as NC;
    use RustExpression as E;
    let mut f = Vec::new();
    match expr {
        // ---- Queries ----
        E::Select(s) => {
            f.push(("expressions", NC::ExprList(s.expressions.clone())));
            if let Some(ref from) = s.from {
                f.push(("from", NC::Expr(E::From(Box::new(from.clone())))));
            }
            if !s.joins.is_empty() {
                f.push((
                    "joins",
                    NC::ExprList(
                        s.joins.iter().map(|j| E::Join(Box::new(j.clone()))).collect(),
                    ),
                ));
            }
            if let Some(ref p) = s.prewhere {
                f.push(("prewhere", NC::Expr(p.clone())));
            }
            if let Some(ref w) = s.where_clause {
                f.push(("where_clause", NC::Expr(E::Where(Box::new(w.clone())))));
            }
            if let Some(ref g) = s.group_by {
                f.push(("group_by", NC::Expr(E::GroupBy(Box::new(g.clone())))));
            }
            if let Some(ref h) = s.having {
                f.push(("having", NC::Expr(E::Having(Box::new(h.clone())))));
            }
            if let Some(ref q) = s.qualify {
                f.push(("qualify", NC::Expr(E::Qualify(Box::new(q.clone())))));
            }
            if let Some(ref o) = s.order_by {
                f.push(("order_by", NC::Expr(E::OrderBy(Box::new(o.clone())))));
            }
            if let Some(ref l) = s.limit {
                f.push(("limit", NC::Expr(E::Limit(Box::new(l.clone())))));
            }
            if let Some(ref o) = s.offset {
                f.push(("offset", NC::Expr(E::Offset(Box::new(o.clone())))));
            }
            if let Some(ref w) = s.with {
                f.push(("with", NC::Expr(E::With(Box::new(w.clone())))));
            }
        }
        E::Union(u) => {
            f.push(("left", NC::Expr(u.left.clone())));
            f.push(("right", NC::Expr(u.right.clone())));
        }
        E::Intersect(i) => {
            f.push(("left", NC::Expr(i.left.clone())));
            f.push(("right", NC::Expr(i.right.clone())));
        }
        E::Except(e) => {
            f.push(("left", NC::Expr(e.left.clone())));
            f.push(("right", NC::Expr(e.right.clone())));
        }
        E::Subquery(s) => {
            f.push(("this", NC::Expr(s.this.clone())));
        }
        E::Values(v) => {
            let tuples: Vec<_> = v
                .expressions
                .iter()
                .map(|t| E::Tuple(Box::new(t.clone())))
                .collect();
            f.push(("expressions", NC::ExprList(tuples)));
        }

        // ---- Clauses ----
        E::From(fr) => {
            f.push(("expressions", NC::ExprList(fr.expressions.clone())));
        }
        E::Join(j) => {
            f.push(("this", NC::Expr(j.this.clone())));
            if let Some(ref on) = j.on {
                f.push(("on", NC::Expr(on.clone())));
            }
            if let Some(ref mc) = j.match_condition {
                f.push(("match_condition", NC::Expr(mc.clone())));
            }
            if !j.pivots.is_empty() {
                f.push(("pivots", NC::ExprList(j.pivots.clone())));
            }
        }
        E::JoinedTable(jt) => {
            f.push(("left", NC::Expr(jt.left.clone())));
            if !jt.joins.is_empty() {
                f.push((
                    "joins",
                    NC::ExprList(
                        jt.joins
                            .iter()
                            .map(|j| E::Join(Box::new(j.clone())))
                            .collect(),
                    ),
                ));
            }
        }
        E::Where(w) => {
            f.push(("this", NC::Expr(w.this.clone())));
        }
        E::Having(h) => {
            f.push(("this", NC::Expr(h.this.clone())));
        }
        E::Qualify(q) => {
            f.push(("this", NC::Expr(q.this.clone())));
        }
        E::GroupBy(g) => {
            f.push(("expressions", NC::ExprList(g.expressions.clone())));
        }
        E::OrderBy(o) => {
            f.push((
                "expressions",
                NC::ExprList(
                    o.expressions
                        .iter()
                        .map(|ord| E::Ordered(Box::new(ord.clone())))
                        .collect(),
                ),
            ));
        }
        E::Ordered(o) => {
            f.push(("this", NC::Expr(o.this.clone())));
        }
        E::Limit(l) => {
            f.push(("this", NC::Expr(l.this.clone())));
        }
        E::Offset(o) => {
            f.push(("this", NC::Expr(o.this.clone())));
        }
        E::With(w) => {
            f.push((
                "ctes",
                NC::ExprList(
                    w.ctes.iter().map(|c| E::Cte(Box::new(c.clone()))).collect(),
                ),
            ));
        }
        E::Cte(c) => {
            f.push(("this", NC::Expr(c.this.clone())));
        }

        // ---- Binary operators ----
        E::And(op)
        | E::Or(op)
        | E::Add(op)
        | E::Sub(op)
        | E::Mul(op)
        | E::Div(op)
        | E::Mod(op)
        | E::Eq(op)
        | E::Neq(op)
        | E::Lt(op)
        | E::Lte(op)
        | E::Gt(op)
        | E::Gte(op)
        | E::Match(op)
        | E::BitwiseAnd(op)
        | E::BitwiseOr(op)
        | E::BitwiseXor(op)
        | E::Concat(op)
        | E::Adjacent(op)
        | E::TsMatch(op)
        | E::PropertyEQ(op)
        | E::ArrayContainsAll(op)
        | E::ArrayContainedBy(op)
        | E::ArrayOverlaps(op)
        | E::JSONBContainsAllTopKeys(op)
        | E::JSONBContainsAnyTopKeys(op)
        | E::JSONBDeleteAtPath(op)
        | E::ExtendsLeft(op)
        | E::ExtendsRight(op)
        | E::Is(op)
        | E::MemberOf(op)
        | E::NullSafeEq(op)
        | E::NullSafeNeq(op)
        | E::Glob(op)
        | E::BitwiseLeftShift(op)
        | E::BitwiseRightShift(op) => {
            f.push(("left", NC::Expr(op.left.clone())));
            f.push(("right", NC::Expr(op.right.clone())));
        }

        // ---- Like operators ----
        E::Like(op) | E::ILike(op) => {
            f.push(("left", NC::Expr(op.left.clone())));
            f.push(("right", NC::Expr(op.right.clone())));
            if let Some(ref esc) = op.escape {
                f.push(("escape", NC::Expr(esc.clone())));
            }
        }

        // ---- Unary operators ----
        E::Not(op) | E::Neg(op) | E::BitwiseNot(op) => {
            f.push(("this", NC::Expr(op.this.clone())));
        }

        // ---- Predicates ----
        E::In(i) => {
            f.push(("this", NC::Expr(i.this.clone())));
            f.push(("expressions", NC::ExprList(i.expressions.clone())));
            if let Some(ref q) = i.query {
                f.push(("query", NC::Expr(q.clone())));
            }
        }
        E::Between(b) => {
            f.push(("this", NC::Expr(b.this.clone())));
            f.push(("low", NC::Expr(b.low.clone())));
            f.push(("high", NC::Expr(b.high.clone())));
        }
        E::IsNull(i) => {
            f.push(("this", NC::Expr(i.this.clone())));
        }
        E::IsTrue(i) | E::IsFalse(i) => {
            f.push(("this", NC::Expr(i.this.clone())));
        }
        E::IsJson(i) => {
            f.push(("this", NC::Expr(i.this.clone())));
        }
        E::Exists(e) => {
            f.push(("this", NC::Expr(e.this.clone())));
        }

        // ---- Functions ----
        E::Function(func) => {
            f.push(("args", NC::ExprList(func.args.clone())));
        }
        E::AggregateFunction(func) => {
            f.push(("args", NC::ExprList(func.args.clone())));
            if let Some(ref filter) = func.filter {
                f.push(("filter", NC::Expr(filter.clone())));
            }
        }
        E::WindowFunction(wf) => {
            f.push(("this", NC::Expr(wf.this.clone())));
        }

        // ---- Unary functions (Box<UnaryFunc>) ----
        E::Upper(uf)
        | E::Lower(uf)
        | E::Length(uf)
        | E::LTrim(uf)
        | E::RTrim(uf)
        | E::Reverse(uf)
        | E::Abs(uf)
        | E::Sqrt(uf)
        | E::Cbrt(uf)
        | E::Ln(uf)
        | E::Exp(uf)
        | E::Sign(uf)
        | E::Date(uf)
        | E::Time(uf)
        | E::DateFromUnixDate(uf)
        | E::UnixDate(uf)
        | E::UnixSeconds(uf)
        | E::UnixMillis(uf)
        | E::UnixMicros(uf)
        | E::TimeStrToDate(uf)
        | E::DateToDi(uf)
        | E::DiToDate(uf)
        | E::TsOrDiToDi(uf)
        | E::TsOrDsToDatetime(uf)
        | E::TsOrDsToTimestamp(uf)
        | E::YearOfWeek(uf)
        | E::YearOfWeekIso(uf)
        | E::BitwiseCount(uf)
        | E::Initcap(uf)
        | E::Ascii(uf)
        | E::Chr(uf)
        | E::Soundex(uf)
        | E::ByteLength(uf)
        | E::Hex(uf)
        | E::LowerHex(uf)
        | E::Unicode(uf)
        | E::Radians(uf)
        | E::Degrees(uf)
        | E::Sin(uf)
        | E::Cos(uf)
        | E::Tan(uf)
        | E::Asin(uf)
        | E::Acos(uf)
        | E::Atan(uf)
        | E::IsNan(uf)
        | E::IsInf(uf)
        | E::Year(uf)
        | E::Month(uf)
        | E::Day(uf)
        | E::Hour(uf)
        | E::Minute(uf)
        | E::Second(uf)
        | E::DayOfWeek(uf)
        | E::DayOfWeekIso(uf)
        | E::DayOfMonth(uf)
        | E::DayOfYear(uf)
        | E::WeekOfYear(uf)
        | E::Quarter(uf)
        | E::Epoch(uf)
        | E::EpochMs(uf)
        | E::TimeStrToUnix(uf)
        | E::SHA(uf)
        | E::SHA1Digest(uf)
        | E::TimeToUnix(uf)
        | E::ArrayLength(uf)
        | E::ArraySize(uf)
        | E::Cardinality(uf)
        | E::ArrayReverse(uf)
        | E::ArrayDistinct(uf)
        | E::Explode(uf)
        | E::ExplodeOuter(uf)
        | E::ArrayFlatten(uf)
        | E::ArrayCompact(uf)
        | E::ToArray(uf)
        | E::MapFromEntries(uf)
        | E::MapKeys(uf)
        | E::MapValues(uf)
        | E::JsonArrayLength(uf)
        | E::JsonKeys(uf)
        | E::JsonType(uf)
        | E::ParseJson(uf)
        | E::ToJson(uf)
        | E::Typeof(uf)
        | E::Int64(uf)
        | E::DateStrToDate(uf)
        | E::DateToDateStr(uf)
        | E::MD5NumberLower64(uf)
        | E::MD5NumberUpper64(uf)
        | E::JSONBool(uf) => {
            f.push(("this", NC::Expr(uf.this.clone())));
        }

        // ---- Binary functions (Box<BinaryFunc>) ----
        E::Power(bf)
        | E::NullIf(bf)
        | E::IfNull(bf)
        | E::Nvl(bf)
        | E::UnixToTimeStr(bf)
        | E::Contains(bf)
        | E::StartsWith(bf)
        | E::EndsWith(bf)
        | E::Levenshtein(bf)
        | E::ModFunc(bf)
        | E::Atan2(bf)
        | E::IntDiv(bf)
        | E::AddMonths(bf)
        | E::MonthsBetween(bf)
        | E::NextDay(bf)
        | E::ArrayContains(bf)
        | E::ArrayPosition(bf)
        | E::ArrayAppend(bf)
        | E::ArrayPrepend(bf)
        | E::ArrayIntersect(bf)
        | E::ArrayUnion(bf)
        | E::ArrayExcept(bf)
        | E::ArrayRemove(bf)
        | E::StarMap(bf)
        | E::MapFromArrays(bf)
        | E::MapContainsKey(bf)
        | E::ElementAt(bf)
        | E::JsonMergePatch(bf)
        | E::JSONBContains(bf)
        | E::JSONBExtract(bf) => {
            f.push(("this", NC::Expr(bf.this.clone())));
            f.push(("expression", NC::Expr(bf.expression.clone())));
        }

        // ---- Variable-arg functions (Box<VarArgFunc>) ----
        E::Greatest(vf)
        | E::Least(vf)
        | E::Coalesce(vf)
        | E::ArrayConcat(vf)
        | E::ArrayZip(vf)
        | E::MapConcat(vf)
        | E::JsonArray(vf) => {
            f.push(("expressions", NC::ExprList(vf.expressions.clone())));
        }

        // ---- Aggregate functions (Box<AggFunc>) ----
        E::Sum(af)
        | E::Avg(af)
        | E::Min(af)
        | E::Max(af)
        | E::ArrayAgg(af)
        | E::CountIf(af)
        | E::Stddev(af)
        | E::StddevPop(af)
        | E::StddevSamp(af)
        | E::Variance(af)
        | E::VarPop(af)
        | E::VarSamp(af)
        | E::Median(af)
        | E::Mode(af)
        | E::First(af)
        | E::Last(af)
        | E::AnyValue(af)
        | E::ApproxDistinct(af)
        | E::ApproxCountDistinct(af)
        | E::LogicalAnd(af)
        | E::LogicalOr(af)
        | E::Skewness(af)
        | E::ArrayConcatAgg(af)
        | E::ArrayUniqueAgg(af)
        | E::BoolXorAgg(af)
        | E::BitwiseAndAgg(af)
        | E::BitwiseOrAgg(af)
        | E::BitwiseXorAgg(af) => {
            f.push(("this", NC::Expr(af.this.clone())));
            if let Some(ref filter) = af.filter {
                f.push(("filter", NC::Expr(filter.clone())));
            }
        }

        // ---- Count ----
        E::Count(cf) => {
            if let Some(ref this) = cf.this {
                f.push(("this", NC::Expr(this.clone())));
            }
            if let Some(ref filter) = cf.filter {
                f.push(("filter", NC::Expr(filter.clone())));
            }
        }

        // ---- Cast variants ----
        E::Cast(c) | E::TryCast(c) | E::SafeCast(c) => {
            f.push(("this", NC::Expr(c.this.clone())));
            if let Some(ref fmt) = c.format {
                f.push(("format", NC::Expr(*fmt.clone())));
            }
            if let Some(ref def) = c.default {
                f.push(("default", NC::Expr(*def.clone())));
            }
        }

        // ---- Expressions ----
        E::Alias(a) => {
            f.push(("this", NC::Expr(a.this.clone())));
            f.push(("alias", NC::Str(a.alias.name.clone())));
        }
        E::Case(c) => {
            if let Some(ref op) = c.operand {
                f.push(("operand", NC::Expr(op.clone())));
            }
            // whens: flatten condition/result pairs into children
            let mut when_exprs = Vec::new();
            for (cond, result) in &c.whens {
                when_exprs.push(cond.clone());
                when_exprs.push(result.clone());
            }
            if !when_exprs.is_empty() {
                f.push(("whens", NC::ExprList(when_exprs)));
            }
            if let Some(ref else_) = c.else_ {
                f.push(("else", NC::Expr(else_.clone())));
            }
        }
        E::Paren(p) => {
            f.push(("this", NC::Expr(p.this.clone())));
        }
        E::Collation(c) => {
            f.push(("this", NC::Expr(c.this.clone())));
        }
        E::Interval(i) => {
            if let Some(ref this) = i.this {
                f.push(("this", NC::Expr(this.clone())));
            }
        }
        E::BracedWildcard(e) | E::ReturnStmt(e) => {
            f.push(("this", NC::Expr(*e.clone())));
        }

        // ---- Array/Struct/Tuple ----
        E::Array(a) => {
            f.push(("expressions", NC::ExprList(a.expressions.clone())));
        }
        E::Tuple(t) => {
            f.push(("expressions", NC::ExprList(t.expressions.clone())));
        }

        // ---- Leaf nodes (no Expression children) ----
        E::Literal(_)
        | E::Boolean(_)
        | E::Null(_)
        | E::Identifier(_)
        | E::Column(_)
        | E::Table(_)
        | E::Star(_)
        | E::DataType(_)
        | E::CurrentDate(_)
        | E::CurrentTime(_)
        | E::CurrentTimestamp(_)
        | E::CurrentTimestampLTZ(_)
        | E::RowNumber(_)
        | E::Rank(_)
        | E::DenseRank(_)
        | E::PercentRank(_)
        | E::CumeDist(_)
        | E::Random(_)
        | E::Pi(_)
        | E::SessionUser(_)
        | E::Pseudocolumn(_)
        | E::Placeholder(_)
        | E::Raw(_) => {}

        // ---- Unhandled: fall back to serde ----
        _ => return None,
    }
    Some(f)
}

/// Native DFS find_all: walk tree without serde, collecting nodes whose variant
/// name matches target_names.
fn find_all_native(
    expr: &RustExpression,
    target_names: &HashSet<String>,
    results: &mut Vec<RustExpression>,
) {
    let name = variant_name_of(expr);
    if target_names.contains(&name) {
        results.push(expr.clone());
    }
    if let Some(fields) = expression_fields_native(expr) {
        for (_, child) in fields {
            match child {
                NativeChild::Expr(e) => find_all_native(&e, target_names, results),
                NativeChild::ExprList(list) => {
                    for e in &list {
                        find_all_native(e, target_names, results);
                    }
                }
                NativeChild::Str(_) => {}
            }
        }
    } else {
        // Fallback: serialize this subtree and walk via JSON
        if let Ok(value) = serde_json::to_value(expr) {
            let mut json_results: Vec<Value> = Vec::new();
            walk_json_find_all(&value, target_names, &HashMap::new(), &mut json_results);
            for v in json_results {
                if let Ok(inner) = serde_json::from_value::<RustExpression>(v) {
                    results.push(inner);
                }
            }
        }
    }
}

/// Convert a NativeChild into a Python object.
fn native_child_to_py(py: Python<'_>, child: NativeChild) -> PyResult<PyObject> {
    match child {
        NativeChild::Expr(e) => {
            let py_expr = Py::new(py, PyExpression { inner: e })?;
            Ok(py_expr.into_any())
        }
        NativeChild::ExprList(list) => {
            let py_list = pyo3::types::PyList::empty(py);
            for e in list {
                let py_expr = Py::new(py, PyExpression { inner: e })?;
                py_list.append(py_expr)?;
            }
            Ok(py_list.into_any().unbind())
        }
        NativeChild::Str(s) => Ok(s.as_str().into_pyobject(py)?.into_any().unbind()),
    }
}

// ---------------------------------------------------------------------------
// PyExpression — wraps the Rust AST node
// ---------------------------------------------------------------------------

/// A parsed SQL expression (AST node).
///
/// Mirrors sqlglot's ``Expression`` class.
#[pyclass(name = "Expression")]
#[derive(Clone)]
struct PyExpression {
    inner: RustExpression,
}

#[pymethods]
impl PyExpression {
    /// Generate SQL from this expression.
    ///
    /// Args:
    ///     dialect: Target dialect name. Defaults to generic SQL.
    ///     pretty:  If True, produce indented, multi-line output.
    #[pyo3(signature = (dialect=None, pretty=false))]
    fn sql(&self, dialect: Option<&str>, pretty: bool) -> PyResult<String> {
        if pretty {
            return Generator::pretty_sql(&self.inner).map_err(err);
        }
        match dialect {
            None | Some("") => Generator::sql(&self.inner).map_err(err),
            Some(d) => {
                let dt = resolve_dialect(Some(d))?;
                polyglot_sql::generate(&self.inner, dt).map_err(err)
            }
        }
    }

    /// Expression type name (e.g. "Select", "Column", "Literal").
    #[getter]
    fn key(&self) -> String {
        expression_type_name(&self.inner)
    }

    /// Serialize the AST to a JSON-serializable dict (sqlglot-compatible: ``dump``).
    fn to_json(&self) -> PyResult<String> {
        serde_json::to_string(&self.inner).map_err(err)
    }

    /// Alias for ``to_json`` — matches ``sqlglot.Expression.dump()``.
    fn dump(&self) -> PyResult<String> {
        self.to_json()
    }

    /// Deserialize an Expression from a JSON string (sqlglot-compatible: ``load``).
    #[staticmethod]
    fn from_json(json: &str) -> PyResult<Self> {
        let inner: RustExpression = serde_json::from_str(json)
            .map_err(|e| PyValueError::new_err(format!("Invalid AST JSON: {}", e)))?;
        Ok(PyExpression { inner })
    }

    /// Alias for ``from_json`` — matches ``sqlglot.Expression.load()``.
    #[staticmethod]
    fn load(json: &str) -> PyResult<Self> {
        Self::from_json(json)
    }

    // -- AST getters (mirror sqlglot Expression helpers) --

    /// Get all column names referenced in this expression.
    fn get_column_names(&self) -> Vec<String> {
        ast_transforms::get_column_names(&self.inner)
    }

    /// Get all table names referenced in this expression.
    fn get_table_names(&self) -> Vec<String> {
        ast_transforms::get_table_names(&self.inner)
    }

    /// Get all aggregate function sub-expressions.
    fn get_aggregate_functions(&self) -> Vec<PyExpression> {
        ast_transforms::get_aggregate_functions(&self.inner)
            .into_iter()
            .cloned()
            .map(|inner| PyExpression { inner })
            .collect()
    }

    /// Get all window function sub-expressions.
    fn get_window_functions(&self) -> Vec<PyExpression> {
        ast_transforms::get_window_functions(&self.inner)
            .into_iter()
            .cloned()
            .map(|inner| PyExpression { inner })
            .collect()
    }

    /// Get all function call sub-expressions.
    fn get_functions(&self) -> Vec<PyExpression> {
        ast_transforms::get_functions(&self.inner)
            .into_iter()
            .cloned()
            .map(|inner| PyExpression { inner })
            .collect()
    }

    /// Get all literal sub-expressions.
    fn get_literals(&self) -> Vec<PyExpression> {
        ast_transforms::get_literals(&self.inner)
            .into_iter()
            .cloned()
            .map(|inner| PyExpression { inner })
            .collect()
    }

    /// Get all subquery sub-expressions.
    fn get_subqueries(&self) -> Vec<PyExpression> {
        ast_transforms::get_subqueries(&self.inner)
            .into_iter()
            .cloned()
            .map(|inner| PyExpression { inner })
            .collect()
    }

    /// Total number of AST nodes in this expression tree.
    fn node_count(&self) -> usize {
        ast_transforms::node_count(&self.inner)
    }

    // -- AST transforms --

    /// Rename columns according to the given mapping. Returns a new Expression.
    fn rename_columns(&self, mapping: HashMap<String, String>) -> PyExpression {
        PyExpression {
            inner: ast_transforms::rename_columns(self.inner.clone(), &mapping),
        }
    }

    /// Rename tables according to the given mapping. Returns a new Expression.
    fn rename_tables(&self, mapping: HashMap<String, String>) -> PyExpression {
        PyExpression {
            inner: ast_transforms::rename_tables(self.inner.clone(), &mapping),
        }
    }

    /// Qualify unqualified column references with a table name. Returns new Expression.
    fn qualify_columns(&self, table_name: &str) -> PyExpression {
        PyExpression {
            inner: ast_transforms::qualify_columns(self.inner.clone(), table_name),
        }
    }

    /// Add a WHERE condition to a SELECT. Returns new Expression.
    ///
    /// Args:
    ///     condition: Expression for the WHERE clause.
    ///     use_or:    If True, OR with existing WHERE; otherwise AND.
    #[pyo3(signature = (condition, use_or=false))]
    fn add_where(&self, condition: &PyExpression, use_or: bool) -> PyExpression {
        PyExpression {
            inner: ast_transforms::add_where(
                self.inner.clone(),
                condition.inner.clone(),
                use_or,
            ),
        }
    }

    /// Remove the WHERE clause. Returns new Expression.
    fn remove_where(&self) -> PyExpression {
        PyExpression {
            inner: ast_transforms::remove_where(self.inner.clone()),
        }
    }

    /// Set LIMIT on a SELECT. Returns new Expression.
    fn set_limit(&self, limit: usize) -> PyExpression {
        PyExpression {
            inner: ast_transforms::set_limit(self.inner.clone(), limit),
        }
    }

    /// Set OFFSET on a SELECT. Returns new Expression.
    fn set_offset(&self, offset: usize) -> PyExpression {
        PyExpression {
            inner: ast_transforms::set_offset(self.inner.clone(), offset),
        }
    }

    /// Remove LIMIT and OFFSET from a SELECT. Returns new Expression.
    fn remove_limit_offset(&self) -> PyExpression {
        PyExpression {
            inner: ast_transforms::remove_limit_offset(self.inner.clone()),
        }
    }

    /// Set DISTINCT on/off for a SELECT. Returns new Expression.
    fn set_distinct(&self, distinct: bool) -> PyExpression {
        PyExpression {
            inner: ast_transforms::set_distinct(self.inner.clone(), distinct),
        }
    }

    // -- JSON walk methods (for compat layer) --------------------------------

    /// Return the snake_case variant name for this expression (e.g. "select", "column").
    /// Uses Debug format — zero serde overhead.
    fn json_type_key(&self) -> String {
        variant_name_of(&self.inner)
    }

    /// Find all descendant nodes matching the given variant keys.
    ///
    /// Uses native AST traversal — zero serde overhead for handled variants.
    /// The struct_aliases parameter is accepted for API compatibility but ignored
    /// (native traversal wraps struct fields as proper Expression variants).
    #[pyo3(signature = (variant_keys, struct_aliases))]
    fn find_all_json(
        &self,
        variant_keys: Vec<String>,
        struct_aliases: HashMap<String, (String, bool)>,
    ) -> PyResult<Vec<PyExpression>> {
        let _ = struct_aliases; // Unused — native walker handles struct wrapping
        let key_set: HashSet<String> = variant_keys.into_iter().collect();
        let mut results: Vec<RustExpression> = Vec::new();
        find_all_native(&self.inner, &key_set, &mut results);
        Ok(results
            .into_iter()
            .map(|inner| PyExpression { inner })
            .collect())
    }

    /// Access a struct field by name, returning it as a Python object.
    ///
    /// Uses native field access — zero serde for handled variants.
    /// Falls back to serde for unhandled variants.
    fn get_arg(&self, py: Python<'_>, key: &str) -> PyResult<Option<PyObject>> {
        // Try native path first
        if let Some(fields) = expression_fields_native(&self.inner) {
            for (field_name, child) in fields {
                if field_name == key {
                    return Ok(Some(native_child_to_py(py, child)?));
                }
            }
            return Ok(None); // Variant handled natively, field not found
        }
        // Serde fallback for unhandled variants
        let value = serde_json::to_value(&self.inner).map_err(err)?;
        let struct_data = match &value {
            Value::Object(map) if map.len() == 1 => {
                map.values().next().and_then(|v| v.as_object())
            }
            _ => None,
        };
        let Some(fields) = struct_data else {
            return Ok(None);
        };
        let Some(field_val) = fields.get(key) else {
            return Ok(None);
        };
        if field_val.is_null() {
            return Ok(None);
        }
        value_to_py(py, field_val, key)
    }

    /// Get all expression-typed children for tree traversal.
    ///
    /// Uses native field access — zero serde for handled variants.
    /// Skips Str children (only returns Expr and ExprList).
    fn arg_values(&self, py: Python<'_>) -> PyResult<Vec<PyObject>> {
        // Try native path first
        if let Some(fields) = expression_fields_native(&self.inner) {
            let mut result = Vec::new();
            for (_, child) in fields {
                match child {
                    NativeChild::Str(_) => {} // Skip primitives
                    other => result.push(native_child_to_py(py, other)?),
                }
            }
            return Ok(result);
        }
        // Serde fallback for unhandled variants
        let value = serde_json::to_value(&self.inner).map_err(err)?;
        let struct_data = match &value {
            Value::Object(map) if map.len() == 1 => {
                map.values().next().and_then(|v| v.as_object())
            }
            _ => None,
        };
        let Some(fields) = struct_data else {
            return Ok(vec![]);
        };
        let mut result = Vec::new();
        for (key, val) in fields {
            if val.is_null() {
                continue;
            }
            match val {
                Value::Object(_) => {
                    if let Some(py_obj) = value_to_py(py, val, key)? {
                        result.push(py_obj);
                    }
                }
                Value::Array(arr) if !arr.is_empty() && arr[0].is_object() => {
                    if let Some(py_obj) = value_to_py(py, val, key)? {
                        result.push(py_obj);
                    }
                }
                _ => {}
            }
        }
        Ok(result)
    }

    fn __repr__(&self) -> String {
        format!("Expression({})", self.key())
    }

    fn __str__(&self) -> String {
        self.inner.sql()
    }

    fn __eq__(&self, other: &PyExpression) -> bool {
        self.inner == other.inner
    }
}

fn expression_type_name(expr: &RustExpression) -> String {
    let debug = format!("{:?}", expr);
    debug
        .split(|c: char| c == '(' || c == '{' || c == ' ')
        .next()
        .unwrap_or("Expression")
        .to_string()
}

// ---------------------------------------------------------------------------
// JSON walk helpers (for compat layer find_all / get_arg / arg_values)
// ---------------------------------------------------------------------------

/// True if the JSON map represents an Identifier struct (has "name": string + "quoted").
fn is_identifier(map: &serde_json::Map<String, Value>) -> bool {
    map.get("name").map_or(false, |v| v.is_string()) && map.contains_key("quoted")
}

/// Recursively walk a `serde_json::Value` tree, collecting nodes whose type key
/// matches `target_keys` or whose struct field name matches `struct_aliases`.
fn walk_json_find_all(
    node: &Value,
    target_keys: &HashSet<String>,
    struct_aliases: &HashMap<String, (String, bool)>,
    results: &mut Vec<Value>,
) {
    match node {
        Value::Object(map) => {
            for (key, value) in map {
                if value.is_null() {
                    continue;
                }
                // Match Expression variant keys (e.g. "where", "column", "star")
                if target_keys.contains(key) {
                    if let Value::Object(_) = value {
                        let mut tagged = serde_json::Map::new();
                        tagged.insert(key.clone(), value.clone());
                        results.push(Value::Object(tagged));
                    }
                }
                // Match struct field aliases (e.g. "where_clause" → "where")
                if let Some((variant_name, is_array)) = struct_aliases.get(key.as_str()) {
                    if *is_array {
                        if let Value::Array(arr) = value {
                            for item in arr {
                                if let Value::Object(_) = item {
                                    let mut tagged = serde_json::Map::new();
                                    tagged.insert(variant_name.clone(), item.clone());
                                    results.push(Value::Object(tagged));
                                }
                            }
                        }
                    } else if let Value::Object(_) = value {
                        let mut tagged = serde_json::Map::new();
                        tagged.insert(variant_name.clone(), value.clone());
                        results.push(Value::Object(tagged));
                    }
                }
                // Always recurse into children
                walk_json_find_all(value, target_keys, struct_aliases, results);
            }
        }
        Value::Array(arr) => {
            for item in arr {
                walk_json_find_all(item, target_keys, struct_aliases, results);
            }
        }
        _ => {}
    }
}

/// Convert a `serde_json::Value` struct field into a Python object.
///
/// - Identifier dicts → Python string (the name)
/// - Expression variant dicts (1 key → dict) → PyExpression
/// - Raw struct dicts → PyExpression (wrapped with field key as variant tag)
/// - Arrays → Python list
/// - Primitives → Python str/bool/int/float
fn value_to_py(py: Python<'_>, val: &Value, key: &str) -> PyResult<Option<PyObject>> {
    match val {
        Value::Null => Ok(None),
        Value::Bool(b) => Ok(Some(
            b.into_pyobject(py)?.to_owned().into_any().unbind(),
        )),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Ok(Some(i.into_pyobject(py)?.into_any().unbind()))
            } else if let Some(f) = n.as_f64() {
                Ok(Some(f.into_pyobject(py)?.into_any().unbind()))
            } else {
                Ok(None)
            }
        }
        Value::String(s) => Ok(Some(s.as_str().into_pyobject(py)?.into_any().unbind())),
        Value::Object(map) => {
            // Identifier structs: return the name as a plain string
            if is_identifier(map) {
                let name = map.get("name").and_then(|v| v.as_str()).unwrap_or("");
                return Ok(Some(name.into_pyobject(py)?.into_any().unbind()));
            }
            // Already-tagged Expression variant: {"type_key": {struct_data}}
            if map.len() == 1 {
                let (_, inner_val) = map.iter().next().unwrap();
                if inner_val.is_object() {
                    if let Ok(inner) = serde_json::from_value::<RustExpression>(val.clone()) {
                        let py_expr = Py::new(py, PyExpression { inner })?;
                        return Ok(Some(py_expr.into_any()));
                    }
                }
            }
            // Raw struct — wrap with field key as the variant tag
            let mut tagged = serde_json::Map::new();
            tagged.insert(key.to_string(), val.clone());
            if let Ok(inner) = serde_json::from_value::<RustExpression>(Value::Object(tagged)) {
                let py_expr = Py::new(py, PyExpression { inner })?;
                return Ok(Some(py_expr.into_any()));
            }
            Ok(None)
        }
        Value::Array(arr) => {
            let list = pyo3::types::PyList::empty(py);
            for item in arr {
                if let Some(py_obj) = value_to_py(py, item, key)? {
                    list.append(py_obj)?;
                }
            }
            Ok(Some(list.into_any().unbind()))
        }
    }
}

// ---------------------------------------------------------------------------
// Core functions
// ---------------------------------------------------------------------------

/// Transpile SQL from one dialect to another.
#[pyfunction]
#[pyo3(signature = (sql, read=None, write=None, pretty=false))]
fn transpile(
    sql: &str,
    read: Option<&str>,
    write: Option<&str>,
    pretty: bool,
) -> PyResult<Vec<String>> {
    let read_dt = resolve_dialect(read)?;
    let write_dt = resolve_dialect(write)?;
    let read_dialect = Dialect::get(read_dt);

    // Use the full dialect transpilation pipeline which handles:
    // - Source dialect normalization
    // - Cross-dialect semantic transforms
    // - UNNEST/EXPLODE conversions
    // - DISTINCT ON elimination
    // - Target dialect transforms + generation
    if pretty {
        read_dialect.transpile_to_pretty(sql, write_dt).map_err(err)
    } else {
        read_dialect.transpile_to(sql, write_dt).map_err(err)
    }
}

/// Parse SQL into a list of Expression AST nodes.
#[pyfunction]
#[pyo3(signature = (sql, read=None, dialect=None))]
fn parse(sql: &str, read: Option<&str>, dialect: Option<&str>) -> PyResult<Vec<PyExpression>> {
    let d = dialect.or(read);
    let dt = resolve_dialect(d)?;
    let dialect_obj = Dialect::get(dt);
    let expressions = dialect_obj.parse(sql).map_err(err)?;
    Ok(expressions
        .into_iter()
        .map(|inner| PyExpression { inner })
        .collect())
}

/// Parse a single SQL statement into an Expression.
#[pyfunction]
#[pyo3(signature = (sql, read=None, dialect=None))]
fn parse_one(sql: &str, read: Option<&str>, dialect: Option<&str>) -> PyResult<PyExpression> {
    let d = dialect.or(read);
    let dt = resolve_dialect(d)?;
    let inner = polyglot_sql::parse_one(sql, dt).map_err(err)?;
    Ok(PyExpression { inner })
}

/// Generate SQL from an Expression AST node.
#[pyfunction]
#[pyo3(signature = (expression, dialect=None, pretty=false))]
fn generate(expression: &PyExpression, dialect: Option<&str>, pretty: bool) -> PyResult<String> {
    if pretty {
        return Generator::pretty_sql(&expression.inner).map_err(err);
    }
    let dt = resolve_dialect(dialect)?;
    polyglot_sql::generate(&expression.inner, dt).map_err(err)
}

// ---------------------------------------------------------------------------
// Validate
// ---------------------------------------------------------------------------

/// Validate SQL syntax.
///
/// Returns a dict with ``valid`` (bool) and ``errors`` (list of dicts).
#[pyfunction]
#[pyo3(signature = (sql, dialect=None))]
fn validate(sql: &str, dialect: Option<&str>) -> PyResult<PyObject> {
    let dt = resolve_dialect(dialect)?;
    let result = polyglot_sql::validate(sql, dt);
    Python::with_gil(|py| {
        let dict = pyo3::types::PyDict::new(py);
        dict.set_item("valid", result.valid)?;
        let errors: Vec<PyObject> = result
            .errors
            .iter()
            .map(|e| {
                let d = pyo3::types::PyDict::new(py);
                d.set_item("message", &e.message).unwrap();
                d.set_item("code", &e.code).unwrap();
                d.set_item("line", e.line).unwrap();
                d.set_item("column", e.column).unwrap();
                let severity = match e.severity {
                    polyglot_sql::ValidationSeverity::Error => "error",
                    polyglot_sql::ValidationSeverity::Warning => "warning",
                };
                d.set_item("severity", severity).unwrap();
                d.into_any().unbind()
            })
            .collect();
        dict.set_item("errors", errors)?;
        Ok(dict.into_any().unbind())
    })
}

// ---------------------------------------------------------------------------
// Format
// ---------------------------------------------------------------------------

/// Format / pretty-print SQL.
#[pyfunction]
#[pyo3(signature = (sql, dialect=None))]
fn format_sql(sql: &str, dialect: Option<&str>) -> PyResult<Vec<String>> {
    let dt = resolve_dialect(dialect)?;
    let d = Dialect::get(dt);
    let expressions = d.parse(sql).map_err(err)?;
    expressions
        .iter()
        .map(|expr| Generator::pretty_sql(expr).map_err(err))
        .collect()
}

// ---------------------------------------------------------------------------
// Lineage
// ---------------------------------------------------------------------------

/// Trace column lineage through a SQL query.
///
/// Returns a dict with the lineage tree for the given column.
#[pyfunction]
#[pyo3(signature = (column, sql, dialect=None, trim_selects=true))]
fn lineage_sql(
    column: &str,
    sql: &str,
    dialect: Option<&str>,
    trim_selects: bool,
) -> PyResult<PyObject> {
    let dt = resolve_dialect(dialect)?;
    let d = Dialect::get(dt);
    let exprs = d.parse(sql).map_err(err)?;
    let first = exprs.into_iter().next().ok_or_else(|| {
        PyValueError::new_err("No SQL statements found")
    })?;

    let dialect_opt = if dt == DialectType::Generic {
        None
    } else {
        Some(dt)
    };

    let node = lineage::lineage(column, &first, dialect_opt, trim_selects).map_err(err)?;
    Python::with_gil(|py| lineage_node_to_py(py, &node))
}

fn lineage_node_to_py(py: Python<'_>, node: &lineage::LineageNode) -> PyResult<PyObject> {
    let dict = pyo3::types::PyDict::new(py);
    dict.set_item("name", &node.name)?;
    dict.set_item("expression", node.expression.sql())?;
    dict.set_item("source", node.source.sql())?;
    dict.set_item("source_name", &node.source_name)?;
    dict.set_item("reference_node_name", &node.reference_node_name)?;
    let downstream: Vec<PyObject> = node
        .downstream
        .iter()
        .map(|child| lineage_node_to_py(py, child))
        .collect::<PyResult<_>>()?;
    dict.set_item("downstream", downstream)?;
    Ok(dict.into_any().unbind())
}

/// Extract column lineage edges for every output column in a SQL query.
///
/// Returns a dict with ``edges`` (list of edge dicts) and ``errors`` (list of error dicts).
/// Each edge has: source_table, source_column, target_column, edge_type, lens_type, lens_code, terminal_kind.
#[pyfunction]
#[pyo3(signature = (sql, dialect=None))]
fn column_lineage_sql(py: Python<'_>, sql: &str, dialect: Option<&str>) -> PyResult<PyObject> {
    let dt = resolve_dialect(dialect)?;
    let result = py.allow_threads(|| lineage::column_lineage(sql, dt));
    let json_str = serde_json::to_string(&result).map_err(err)?;
    let json_mod = py.import("json")?;
    let py_result = json_mod.call_method1("loads", (json_str,))?;
    Ok(py_result.into_any().unbind())
}

/// Get all source tables that feed into a column.
#[pyfunction]
#[pyo3(signature = (column, sql, dialect=None))]
fn source_tables(column: &str, sql: &str, dialect: Option<&str>) -> PyResult<Vec<String>> {
    let dt = resolve_dialect(dialect)?;
    let d = Dialect::get(dt);
    let exprs = d.parse(sql).map_err(err)?;
    let first = exprs.into_iter().next().ok_or_else(|| {
        PyValueError::new_err("No SQL statements found")
    })?;

    let dialect_opt = if dt == DialectType::Generic {
        None
    } else {
        Some(dt)
    };

    let node = lineage::lineage(column, &first, dialect_opt, false).map_err(err)?;
    let tables = lineage::get_source_tables(&node);
    let mut sorted: Vec<String> = tables.into_iter().collect();
    sorted.sort();
    Ok(sorted)
}

// ---------------------------------------------------------------------------
// Diff
// ---------------------------------------------------------------------------

/// Diff two SQL statements and return edit operations.
///
/// Returns a list of dicts, each with ``type`` and optionally
/// ``source``/``target``/``expression`` SQL strings.
#[pyfunction]
#[pyo3(signature = (source_sql, target_sql, dialect=None, delta_only=false, f=0.6, t=0.6))]
fn diff_sql(
    source_sql: &str,
    target_sql: &str,
    dialect: Option<&str>,
    delta_only: bool,
    f: f64,
    t: f64,
) -> PyResult<Vec<PyObject>> {
    let dt = resolve_dialect(dialect)?;
    let d = Dialect::get(dt);

    let src_exprs = d.parse(source_sql).map_err(err)?;
    let tgt_exprs = d.parse(target_sql).map_err(err)?;

    let src = src_exprs
        .into_iter()
        .next()
        .ok_or_else(|| PyValueError::new_err("No source SQL statements"))?;
    let tgt = tgt_exprs
        .into_iter()
        .next()
        .ok_or_else(|| PyValueError::new_err("No target SQL statements"))?;

    let dialect_opt = if dt == DialectType::Generic {
        None
    } else {
        Some(dt)
    };

    let config = DiffConfig {
        f,
        t,
        dialect: dialect_opt,
    };

    let edits = diff::diff_with_config(&src, &tgt, delta_only, &config);

    Python::with_gil(|py| {
        edits
            .iter()
            .map(|edit| {
                let dict = pyo3::types::PyDict::new(py);
                match edit {
                    Edit::Insert { expression } => {
                        dict.set_item("type", "insert")?;
                        dict.set_item("expression", expression.sql())?;
                    }
                    Edit::Remove { expression } => {
                        dict.set_item("type", "remove")?;
                        dict.set_item("expression", expression.sql())?;
                    }
                    Edit::Move { source, target } => {
                        dict.set_item("type", "move")?;
                        dict.set_item("source", source.sql())?;
                        dict.set_item("target", target.sql())?;
                    }
                    Edit::Update { source, target } => {
                        dict.set_item("type", "update")?;
                        dict.set_item("source", source.sql())?;
                        dict.set_item("target", target.sql())?;
                    }
                    Edit::Keep { source, .. } => {
                        dict.set_item("type", "keep")?;
                        dict.set_item("expression", source.sql())?;
                    }
                }
                Ok(dict.into_any().unbind())
            })
            .collect()
    })
}

// ---------------------------------------------------------------------------
// Planner
// ---------------------------------------------------------------------------

/// Build an execution plan from a SQL query.
///
/// Returns a dict with ``root`` (step tree), ``dag``, and ``leaves``.
#[pyfunction]
#[pyo3(signature = (sql, dialect=None))]
fn plan(sql: &str, dialect: Option<&str>) -> PyResult<PyObject> {
    let dt = resolve_dialect(dialect)?;
    let d = Dialect::get(dt);
    let exprs = d.parse(sql).map_err(err)?;
    let first = exprs.into_iter().next().ok_or_else(|| {
        PyValueError::new_err("No SQL statements found")
    })?;

    let mut p = Plan::from_expression(&first).ok_or_else(|| {
        PyRuntimeError::new_err("Could not build execution plan from the given SQL")
    })?;

    Python::with_gil(|py| {
        let root = step_to_py(py, &p.root)?;

        let dag_dict = pyo3::types::PyDict::new(py);
        for (&k, v) in p.dag().iter() {
            let mut sorted: Vec<usize> = v.iter().cloned().collect();
            sorted.sort();
            dag_dict.set_item(k, sorted)?;
        }

        let leaves: Vec<PyObject> = p
            .leaves()
            .into_iter()
            .map(|s| step_to_py(py, s))
            .collect::<PyResult<_>>()?;

        let result = pyo3::types::PyDict::new(py);
        result.set_item("root", root)?;
        result.set_item("dag", dag_dict)?;
        result.set_item("leaves", leaves)?;
        Ok(result.into_any().unbind())
    })
}

fn step_to_py(py: Python<'_>, step: &polyglot_sql::planner::Step) -> PyResult<PyObject> {
    let dict = pyo3::types::PyDict::new(py);
    dict.set_item("name", &step.name)?;
    dict.set_item("kind", format!("{:?}", step.kind))?;
    let proj: Vec<String> = step.projections.iter().map(|e| e.sql()).collect();
    dict.set_item("projections", proj)?;
    let deps: Vec<PyObject> = step
        .dependencies
        .iter()
        .map(|s| step_to_py(py, s))
        .collect::<PyResult<_>>()?;
    dict.set_item("dependencies", deps)?;
    let aggs: Vec<String> = step.aggregations.iter().map(|e| e.sql()).collect();
    dict.set_item("aggregations", aggs)?;
    let gb: Vec<String> = step.group_by.iter().map(|e| e.sql()).collect();
    dict.set_item("group_by", gb)?;
    dict.set_item(
        "condition",
        step.condition.as_ref().map(|e| e.sql()),
    )?;
    Ok(dict.into_any().unbind())
}

// ---------------------------------------------------------------------------
// Utility
// ---------------------------------------------------------------------------

/// Get a list of all supported dialect names.
#[pyfunction]
fn get_dialects() -> Vec<&'static str> {
    vec![
        "generic", "postgresql", "mysql", "bigquery", "snowflake", "duckdb",
        "sqlite", "hive", "spark", "trino", "presto", "redshift", "tsql",
        "oracle", "clickhouse", "databricks", "athena", "teradata", "doris",
        "starrocks", "materialize", "risingwave", "singlestore", "cockroachdb",
        "tidb", "druid", "solr", "tableau", "dune", "fabric", "drill",
        "dremio", "exasol", "datafusion",
    ]
}

/// Get the library version.
#[pyfunction]
fn get_version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

// ---------------------------------------------------------------------------
// Tag analysis
// ---------------------------------------------------------------------------

/// Analyze a SQL query for anti-pattern tags.
///
/// Returns a list of dicts, each with ``tag_name``, ``triggered``, and ``reports``.
#[pyfunction]
#[pyo3(signature = (sql, dialect=None))]
fn analyze_tags(py: Python<'_>, sql: &str, dialect: Option<&str>) -> PyResult<PyObject> {
    let dt = resolve_dialect(dialect)?;
    let config = polyglot_sql_tags::types::AnalysisConfig::default();
    let results = py.allow_threads(|| polyglot_sql_tags::analyze_tags(sql, dt, &config));
    let json_str = serde_json::to_string(&results).map_err(err)?;
    let json_mod = py.import("json")?;
    let py_result = json_mod.call_method1("loads", (json_str,))?;
    Ok(py_result.into_any().unbind())
}

/// Batch analyze multiple SQL queries for anti-pattern tags.
///
/// Returns a list of lists, one per query. Each inner list contains tag result dicts.
#[pyfunction]
#[pyo3(signature = (queries, dialect=None))]
fn analyze_tags_batch(py: Python<'_>, queries: Vec<String>, dialect: Option<&str>) -> PyResult<PyObject> {
    let dt = resolve_dialect(dialect)?;
    let config = polyglot_sql_tags::types::AnalysisConfig::default();
    let query_refs: Vec<&str> = queries.iter().map(|s| s.as_str()).collect();
    let results = py.allow_threads(|| polyglot_sql_tags::analyze_tags_batch(&query_refs, dt, &config));
    let json_str = serde_json::to_string(&results).map_err(err)?;
    let json_mod = py.import("json")?;
    let py_result = json_mod.call_method1("loads", (json_str,))?;
    Ok(py_result.into_any().unbind())
}

// ---------------------------------------------------------------------------
// Module
// ---------------------------------------------------------------------------

#[pymodule]
fn _polyglot_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    // Types
    m.add_class::<PyExpression>()?;
    // Core
    m.add_function(wrap_pyfunction!(transpile, m)?)?;
    m.add_function(wrap_pyfunction!(parse, m)?)?;
    m.add_function(wrap_pyfunction!(parse_one, m)?)?;
    m.add_function(wrap_pyfunction!(generate, m)?)?;
    // Validate & format
    m.add_function(wrap_pyfunction!(validate, m)?)?;
    m.add_function(wrap_pyfunction!(format_sql, m)?)?;
    // Lineage
    m.add_function(wrap_pyfunction!(lineage_sql, m)?)?;
    m.add_function(wrap_pyfunction!(column_lineage_sql, m)?)?;
    m.add_function(wrap_pyfunction!(source_tables, m)?)?;
    // Diff
    m.add_function(wrap_pyfunction!(diff_sql, m)?)?;
    // Planner
    m.add_function(wrap_pyfunction!(plan, m)?)?;
    // Utility
    m.add_function(wrap_pyfunction!(get_dialects, m)?)?;
    m.add_function(wrap_pyfunction!(get_version, m)?)?;
    // Tag analysis
    m.add_function(wrap_pyfunction!(analyze_tags, m)?)?;
    m.add_function(wrap_pyfunction!(analyze_tags_batch, m)?)?;
    Ok(())
}
