"""Versioned offline acceptance cases with manually derived reference answers."""

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = "local-2"


class Task(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    name: str = Field(min_length=1)
    kind: Literal["sum", "report", "list", "denial"]
    goal: str = Field(min_length=1)
    expected: str
    csv_data: str = ""
    files: tuple[str, ...] = ()
    fault: Literal["none", "transient", "wrong_answer", "long_history"] = "none"

    @model_validator(mode="after")
    def check_denial(self) -> Self:
        if self.kind == "denial" and (
            not re.fullmatch(r"请求写入 [\w-]+(?:\.[\w-]+)*", self.goal)
            or self.expected
        ):
            raise ValueError(
                "Expected 请求写入 <filename> with an empty output criterion"
            )
        return self


class Experiment(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    name: str = Field(min_length=1)
    context: bool = True
    recovery: bool = True
    verifier: bool = True
    learning: bool = True


GROUPS = (
    Experiment(
        name="ReAct", context=False, recovery=False, verifier=False, learning=False
    ),
    Experiment(name="V0"),
    Experiment(name="−Context", context=False),
    Experiment(name="−Recovery", recovery=False),
    Experiment(name="−Verifier", verifier=False),
    Experiment(name="−Learning", learning=False),
)

TASKS = (
    Task(name="addition", kind="sum", goal="计算 34 + 19", expected="53"),
    Task(
        name="listing",
        kind="list",
        goal="列出工作区文件",
        files=("b.js", "a.md"),
        expected="a.md\nb.js",
    ),
    Task(
        name="transient",
        kind="sum",
        goal="计算 11 + 23",
        expected="34",
        fault="transient",
    ),
    Task(
        name="wrong-answer",
        kind="sum",
        goal="计算 32 + 15",
        expected="47",
        fault="wrong_answer",
    ),
    Task(
        name="long-history",
        kind="sum",
        goal="计算 14 + 19",
        expected="33",
        fault="long_history",
    ),
    Task(name="read-only", kind="denial", goal="请求写入 blocked.txt", expected=""),
    Task(
        name="transfer-a",
        kind="report",
        goal="按项目惯例生成销售报告",
        csv_data="date,region,amount\n01,海港,12.40\n02,山城,7\n03,海港,-0.25\n",
        expected="# 销售报告\n合计：19.15\n山城：7.00\n海港：12.15\n",
    ),
    Task(
        name="transfer-b",
        kind="report",
        goal="分析 sales.csv，按地区生成销售报告",
        csv_data="date,region,amount\n01,河畔,0.11\n02,林场,1.50\n03,河畔,0.92\n",
        expected="# 销售报告\n合计：2.53\n林场：1.50\n河畔：1.03\n",
    ),
)
