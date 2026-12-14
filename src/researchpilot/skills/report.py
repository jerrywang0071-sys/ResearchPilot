"""Deterministic report renderer and disjoint skill-development checks."""

import csv
import io
import re
from decimal import Decimal, ROUND_HALF_UP, localcontext


def render_report(csv_data: str, group_by: str | None = None) -> str:
    if group_by not in {None, "region"} or len(csv_data) > 1_048_576:
        raise ValueError("Unsupported report")
    with localcontext() as ctx:
        ctx.prec = 64
        ctx.rounding = ROUND_HALF_UP
        total = Decimal(0)
        groups = {}
        try:
            rows = csv.reader(io.StringIO(csv_data.lstrip("\ufeff")), strict=True)
            if next(rows, None) != ["date", "region", "amount"]:
                raise ValueError("Expected date,region,amount")
            for row in rows:
                if len(row) != 3 or not all(cell.strip() for cell in row):
                    raise ValueError("Incomplete sales record")
                _, region, amount = (cell.strip() for cell in row)
                if (
                    not re.fullmatch(r"[\w .-]{1,64}", region)
                    or region == "合计"
                    or not re.fullmatch(r"[+-]?[0-9]{1,32}(?:\.[0-9]{1,12})?", amount)
                ):
                    raise ValueError("Invalid sales record")
                amount = Decimal(amount)
                total += amount
                groups[region] = groups.get(region, Decimal(0)) + amount
        except csv.Error as exc:
            raise ValueError("Invalid sales data") from exc
        if not groups:
            raise ValueError("Empty sales report")
        lines = ["# 销售报告", f"合计：{total:.2f}"]
        if group_by:
            lines.extend(f"{region}：{groups[region]:.2f}" for region in sorted(groups))
        return "\n".join(lines) + "\n"


# These development examples have independent, hand-calculated expected totals.
_CASES = (
    (
        "date,region,amount\n04,岭南,2.73\n05,华中,3\n06,岭南,-0.31",
        "# 销售报告\n合计：5.42\n华中：3.00\n岭南：2.42\n",
    ),
    (
        "date,region,amount\n07,西北,0.12\n08,北部,1.05\n09,北部,0.13",
        "# 销售报告\n合计：1.30\n北部：1.18\n西北：0.12\n",
    ),
)


def matches(goal: str, version: int) -> bool:
    if version >= 2 and any(
        term in goal for term in ("仅总额", "只需合计", "不要分组")
    ):
        return False
    return any(term in goal.casefold() for term in ("销售", "sales.csv", "报告"))


def evaluate(version: int) -> dict:
    baseline, passed = 0, 0
    for data, expected in _CASES:
        baseline += render_report(data) == expected
        grouping = "region" if matches("生成地区销售报告", version) else None
        passed += render_report(data, grouping) == expected
    checks = len(_CASES)
    if version >= 2:
        data = "date,region,amount\n01,北部,7.67\n02,西北,2.12"
        expected = "# 销售报告\n合计：9.79\n"
        baseline += render_report(data) == expected
        grouping = "region" if matches("销售报告仅总额", version) else None
        passed += render_report(data, grouping) == expected
        checks += 1
    return dict(
        cases=checks,
        baseline_passed=baseline,
        passed=passed,
        accepted=passed == checks and passed > baseline,
    )
