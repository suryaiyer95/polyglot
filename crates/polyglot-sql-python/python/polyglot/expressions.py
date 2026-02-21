"""
Type sentinel classes for sqlglot-compatible isinstance() checks.

Usage:
    from polyglot import expressions as exp
    isinstance(node, exp.Where)  # True if node wraps a WHERE clause
    isinstance(node, exp.Func)   # True if node wraps any function variant
"""


class _ExpressionTypeMeta(type):
    """Metaclass enabling ``isinstance(polyglot_node, exp.Where)`` checks.

    When the instance has a ``_pg_type_name_matches`` method (i.e. it is a
    :class:`~polyglot.compat.PolyglotExpression`), the check delegates to
    that method instead of the normal MRO walk.
    """

    def __instancecheck__(cls, instance):
        if hasattr(instance, "_pg_type_name_matches"):
            if cls._type_name == "Expression":
                return True
            return instance._pg_type_name_matches(cls._type_name)
        return super().__instancecheck__(instance)


class Expression(metaclass=_ExpressionTypeMeta):
    _type_name = "Expression"


class Select(Expression):
    _type_name = "Select"


class Column(Expression):
    _type_name = "Column"


class Star(Expression):
    _type_name = "Star"


class Where(Expression):
    _type_name = "Where"


class Join(Expression):
    _type_name = "Join"


class From(Expression):
    _type_name = "From"


class Group(Expression):
    _type_name = "Group"


class Limit(Expression):
    _type_name = "Limit"


class Func(Expression):
    _type_name = "Func"


class Having(Expression):
    _type_name = "Having"


class OrderBy(Expression):
    _type_name = "OrderBy"


class Subquery(Expression):
    _type_name = "Subquery"


class Union(Expression):
    _type_name = "Union"


class CTE(Expression):
    _type_name = "CTE"


class Literal(Expression):
    _type_name = "Literal"


class Table(Expression):
    _type_name = "Table"


class Alias(Expression):
    _type_name = "Alias"
