from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from labs_documents import ExtractedDocument, decode_plain_text

MAX_SQL_BYTES = 64 * 1024
MAX_EVIDENCE_LINE = 500
# Fingerprint of the original products-sales variant, including its grading requirements.
DEMO_VARIANT_SHA256 = "5b9e12b5b1ce1d55090ed0836e41cfb5fe0f63df7512114733b1067ac8cf55e1"


@dataclass(frozen=True)
class SalesQuery:
    keeps_products: bool
    counts_sales: bool
    evidence: list[dict]


def uses_sales_structure(run: dict, variant_id: str) -> bool:
    rubric = run["rubric"]
    if (
        run["promptVersion"] != "v2"
        or rubric["assignmentId"] != "sql-joins"
        or rubric["id"] != "demo-v1"
        or rubric.get("approved")
        or variant_id != "products-sales"
    ):
        return False

    variant = json.dumps(
        rubric["variants"][variant_id], sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return sha256(variant.encode()).hexdigest() == DEMO_VARIANT_SHA256


def only_args(node: exp.Expr, *allowed: str) -> bool:
    return all(not value or name in allowed for name, value in node.args.items())


def table_name(node: exp.Expr | None) -> str:
    if not isinstance(node, exp.Table) or not only_args(node, "this", "alias"):
        return ""
    alias = node.args.get("alias")
    if alias and not only_args(alias, "this"):
        return ""
    return node.name.lower() if isinstance(node.this, exp.Identifier) else ""


def column_key(node: exp.Expr | None) -> tuple[str, str] | None:
    if isinstance(node, exp.Column) and only_args(node, "this", "table") and not node.is_star:
        return node.table.lower(), node.name.lower()
    return None


def joins_product(node: exp.Expr | None, product: str, sale: str) -> bool:
    return isinstance(node, exp.EQ) and {
        column_key(node.this), column_key(node.expression)
    } == {(product, "id"), (sale, "product_id")}


def count_input(node: exp.Expr, sale: str) -> str:
    if not isinstance(node, exp.Count) or not only_args(node, "this", "big_int"):
        return ""
    value = node.this
    if isinstance(value, exp.Star) and only_args(value):
        return "rows"
    if isinstance(value, exp.Literal):
        return "rows"
    if column_key(value) in {(sale, "id"), (sale, "product_id")}:
        return "sales"
    return ""


def joined_query(
    query: exp.Select, table: exp.Table, key: exp.Expr, measure: exp.Expr
) -> tuple[bool, bool] | None:
    joins = query.args["joins"]
    group = query.args.get("group")
    if (
        not only_args(query, "expressions", "from_", "joins", "group")
        or len(joins) != 1
        or not isinstance(group, exp.Group)
        or not only_args(group, "expressions")
        or len(group.expressions) != 1
    ):
        return None

    join = joins[0]
    other = join.this
    if not only_args(join, "this", "side", "kind", "on"):
        return None
    names = (table_name(table), table_name(other))
    if names == ("products", "sales"):
        product, sale = table.alias_or_name.lower(), other.alias_or_name.lower()
        preserved_side = "LEFT"
    elif names == ("sales", "products"):
        product, sale = other.alias_or_name.lower(), table.alias_or_name.lower()
        preserved_side = "RIGHT"
    else:
        return None

    product_key = (product, "id")
    if (
        product == sale
        or column_key(key) != product_key
        or column_key(group.expressions[0]) != product_key
        or not joins_product(join.args.get("on"), product, sale)
    ):
        return None

    keeps_products = join.side == preserved_side and join.kind in {"", "OUTER"}
    if not keeps_products and (join.side or join.kind not in {"", "INNER"}):
        return None

    counting = count_input(measure, sale)
    if not counting and isinstance(measure, exp.Count) and only_args(measure, "this", "big_int"):
        if column_key(measure.this) == product_key:
            counting = "rows"
    if not counting:
        return None
    return keeps_products, keeps_products and counting == "sales"


def correlated_query(
    query: exp.Select, table: exp.Table, key: exp.Expr, measure: exp.Expr
) -> tuple[bool, bool] | None:
    if (
        not only_args(query, "expressions", "from_")
        or table_name(table) != "products"
        or not isinstance(measure, exp.Subquery)
        or not only_args(measure, "this")
    ):
        return None

    product = table.alias_or_name.lower()
    if column_key(key) not in {(product, "id"), ("", "id")}:
        return None
    nested = measure.this
    if (
        not isinstance(nested, exp.Select)
        or not only_args(nested, "expressions", "from_", "where")
        or len(nested.expressions) != 1
    ):
        return None

    source = nested.args.get("from_")
    where = nested.args.get("where")
    if not isinstance(source, exp.From) or not only_args(source, "this") or table_name(source.this) != "sales":
        return None
    sale = source.this.alias_or_name.lower()
    if (
        sale == product
        or not isinstance(where, exp.Where)
        or not joins_product(where.this, product, sale)
        or not count_input(nested.expressions[0].unalias(), sale)
    ):
        return None
    return True, True


def analyze_sales_query(path: Path, document: ExtractedDocument) -> SalesQuery | None:
    with path.open("rb") as file:
        raw = file.read(MAX_SQL_BYTES + 1)
    if len(raw) > MAX_SQL_BYTES:
        return None
    try:
        lines = decode_plain_text(raw).splitlines()
        statements = [
            statement
            for statement in parse("\n".join(lines))
            if statement is not None and not isinstance(statement, exp.Semicolon)
        ]
    except (SqlglotError, UnicodeError, ValueError, RecursionError):
        return None

    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        return None
    query = statements[0]
    if any(identifier.quoted for identifier in query.find_all(exp.Identifier)):
        return None
    source = query.args.get("from_")
    if (
        not isinstance(source, exp.From)
        or not only_args(source, "this")
        or not isinstance(source.this, exp.Table)
        or len(query.expressions) != 2
    ):
        return None

    key, measure = (value.unalias() for value in query.expressions)
    if query.args.get("joins"):
        outcome = joined_query(query, source.this, key, measure)
    else:
        outcome = correlated_query(query, source.this, key, measure)
    if outcome is None:
        return None

    locations = sorted({
        line for node in query.walk()
        if (line := node.meta.get("line")) is not None and 1 <= line <= len(lines)
    })
    excerpts = [(line, lines[line - 1].strip()) for line in locations]
    if not excerpts or any(len(text) > MAX_EVIDENCE_LINE for _, text in excerpts):
        return None
    evidence = [
        {"fileId": document.file_id, "fileName": document.file_name, "line": line, "excerpt": text}
        for line, text in excerpts[:5]
    ]
    return SalesQuery(*outcome, evidence)
