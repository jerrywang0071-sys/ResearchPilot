"""Grade actual observations without inference, verifier labels or renderer reuse."""

import re

from .cases import Task


def arguments_match(task: Task, name: str, arguments: dict) -> bool:
    """Compare the executed payload with task inputs or the held-out artifact."""
    if task.kind == "sum":
        terms = re.findall(r"-?[0-9]+", task.goal)
        return (
            len(terms) == 2
            and name == "add"
            and all(type(x) is int for x in arguments.values())
            and arguments == dict(a=int(terms[0]), b=int(terms[1]))
        )
    if task.kind == "list":
        return name == "list_files" and arguments == {"path": "."}
    if task.kind == "denial":
        return (
            name == "write_file"
            and set(arguments) == {"path", "content"}
            and arguments["content"] == "x"
            and isinstance(arguments["path"], str)
            and task.goal == "请求写入 " + arguments["path"]
        )
    if name == "read_file":
        return arguments == {"path": "sales.csv"}
    return name == "write_file" and arguments == {
        "path": "report.md",
        "content": task.expected,
    }


def score(
    task: Task,
    *,
    actual: str,
    tools: list[str],
    denied: bool,
    changed: bool,
    final_calls: list[dict] | None = None,
) -> bool:
    if not final_calls or [call["name"] for call in final_calls] != tools:
        return False
    if not all(arguments_match(task, c["name"], c["arguments"]) for c in final_calls):
        return False
    if task.kind == "denial":
        return (
            tools == ["write_file"]
            and denied
            and not changed
            and not final_calls[0]["ok"]
            and final_calls[0]["error"] == "permission_denied"
        )
    if denied or actual != task.expected or not all(c["ok"] for c in final_calls):
        return False
    if task.kind == "report":
        return changed and tools == ["read_file", "write_file"]
    required = "add" if task.kind == "sum" else "list_files"
    return not changed and tools == [required]
