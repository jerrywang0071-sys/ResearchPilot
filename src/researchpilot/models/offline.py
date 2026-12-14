"""Deterministic local demonstration tasks. No inference or network fallback."""

import re
from uuid import uuid4

from researchpilot.core.contracts import ModelResponse, ToolCall, ToolResult


def classify(goal):
    # This selects a complete acceptance contract. Never grade a matching substring.
    goal = goal.strip().rstrip("。.!！?？").strip()
    operand = r"(-?[0-9]{1,12})"
    if match := re.fullmatch(
        rf"(?:请)?(?:计算)?\s*{operand}\s*(?:\+|加)\s*{operand}(?:等于多少)?", goal
    ) or re.fullmatch(
        rf"(?:use the add tool to )?add {operand} and {operand}", goal, re.I
    ):
        return {"kind": "sum", "a": int(match[1]), "b": int(match[2])}
    if re.fullmatch(r"(?:查询\s*)?MCP\s*工作区说明", goal, re.I):
        return {"kind": "mcp"}
    if url := re.fullmatch(r"(?:联网读取\s*)?(https://[^\s，。]+)", goal):
        return {"kind": "web", "url": url[1]}
    if re.fullmatch(
        r"请?(?:列出(?:工作区|当前目录)?(?:中的?)?文件|文件列表|list files)", goal, re.I
    ):
        return {"kind": "list"}
    if re.fullmatch(
        r"请?(?:分析\s*sales\.csv\s*(?:并|，)?\s*)?(?:按(?:地区|区域|项目惯例))?(?:生成|汇总)(?:销售)?报告",
        goal,
        re.I,
    ):
        return {"kind": "report"}
    return {"kind": "other"}


def grouping_for(goal, skills):
    if re.search("按地区|按区域", goal):
        return "region"
    return next((s["group_by"] for s in skills if s.get("group_by")), None)


class OfflineProvider:
    def __init__(self, evidence):
        self.evidence = evidence

    async def complete(self, messages, tools):
        def invoke(name, **arguments):
            return ModelResponse(
                content="",
                tool_calls=[ToolCall(id=uuid4().hex, name=name, arguments=arguments)],
            )

        e = self.evidence
        kind = e["kind"]
        if messages[-1].role == "tool":
            result = ToolResult.model_validate_json(messages[-1].content)
            if not result.ok:
                return ModelResponse(
                    content=f"工具未完成（{result.error}）。请检查授权与插件设置。"
                )
            if kind == "report":
                if messages[-2].tool_calls[0].name == "read_file":
                    from researchpilot.skills import render_report

                    report = render_report(result.output, group_by=e.get("group_by"))
                    return invoke("write_file", path="report.md", content=report)
                return ModelResponse(
                    content="已写入 report.md\n\n"
                    + messages[-2].tool_calls[0].arguments["content"]
                )
            if kind == "list":
                return ModelResponse(content="\n".join(result.output))
            return ModelResponse(content=str(result.output))
        if kind == "sum":
            return invoke("add", a=e["a"], b=e["b"])
        if kind == "report":
            return invoke("read_file", path="sales.csv")
        if kind == "list":
            return invoke("list_files", path=".")
        if kind == "mcp":
            return invoke("mcp_lookup", topic="workspace")
        if kind == "web":
            return invoke("web_fetch", url=e["url"])
        return ModelResponse(
            content="本地演示支持加法、列出工作区文件、分析 sales.csv、MCP 工作区说明和联网读取 HTTPS 文档。自由对话请切换模型。"
        )
