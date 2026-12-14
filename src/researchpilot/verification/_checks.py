"""Independent computations over fixed, authorized acceptance inputs."""

import csv
import re
from decimal import ROUND_HALF_UP, Decimal, localcontext
from io import StringIO


def check_sum(
    goal: str, answer: str, a: int | float, b: int | float
) -> tuple[bool, dict]:
    if type(a) not in (int, float) or type(b) not in (int, float):
        raise ValueError("Missing operands")
    left, right = Decimal(str(a)), Decimal(str(b))
    if not left.is_finite() or not right.is_finite():
        raise ValueError("Invalid input")
    value = r"[+-]?[0-9]+(?:\.[0-9]+)?"
    clean = goal.strip().rstrip("。.!！?？").strip()
    terms = re.fullmatch(
        rf"请?(?:计算)?\s*({value})\s*(?:\+|加)\s*({value})(?:等于多少)?", clean
    )
    if terms is None:
        terms = re.fullmatch(
            rf"(?:use the add tool to )?add ({value}) and ({value})", clean, re.I
        )
    if terms is None or (Decimal(terms[1]), Decimal(terms[2])) != (left, right):
        raise ValueError("Goal differs from the trusted operands")
    with localcontext() as ctx:
        ctx.prec = (
            max(left.adjusted(), right.adjusted())
            - min(left.as_tuple().exponent, right.as_tuple().exponent)
            + 2
        )
        total = left + right
    match = re.fullmatch(
        rf"(?:The result of adding ({value}) and ({value}) is )?({value})[.。]?",
        answer.strip(),
        re.IGNORECASE,
    )
    ok = bool(
        match
        and Decimal(match[3]) == total
        and (
            not match[1]
            or (Decimal(match[1]), Decimal(match[2])) in {(left, right), (right, left)}
        )
    )
    return ok, {"a": a, "b": b, "expected": str(total)}


def check_report(data: str, report: str, group_by: str | None) -> tuple[bool, dict]:
    reader = csv.DictReader(
        StringIO(data.removeprefix("\ufeff"), newline=""), strict=True
    )
    if reader.fieldnames != ["date", "region", "amount"]:
        raise ValueError("Invalid header")
    amounts = {"合计": Decimal(0)}
    rows = 0
    with localcontext() as ctx:
        # Bounded input files and amounts leave enough digits for exact addition.
        ctx.prec = 64
        ctx.rounding = ROUND_HALF_UP
        for row in reader:
            amount = (row["amount"] or "").strip()
            region = (row["region"] or "").strip()
            if (
                None in row
                or not row["date"]
                or not region
                or region == "合计"
                or any(ch in region for ch in "\r\n：")
                or not re.fullmatch(r"[+-]?[0-9]{1,32}(?:\.[0-9]{1,12})?", amount)
            ):
                raise ValueError("Invalid sales data")
            value = Decimal(amount)
            amounts["合计"] += value
            if group_by == "region":
                amounts[region] = amounts.get(region, Decimal(0)) + value
            rows += 1
        if not rows:
            raise ValueError("Missing sales data")
        expected = {name: format(value, ".2f") for name, value in amounts.items()}
    lines = [line.strip() for line in report.splitlines()]
    observed = {}
    duplicate = False
    for line in lines:
        if not line or line == "# 销售报告":
            continue
        key, sep, value = line.removeprefix("- ").partition("：")
        if not sep:
            return False, {"rows": rows, "reason": "unexpected_line"}
        duplicate |= key in observed
        observed[key] = value
    ok = lines.count("# 销售报告") == 1 and not duplicate and observed == expected
    return ok, {"rows": rows, "expected": expected, "observed": observed}
