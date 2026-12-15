"""Opt-in skills. Skill text is advisory content, never an authorization."""

from __future__ import annotations

import re
from pathlib import Path
from threading import RLock
from uuid import uuid4

from researchpilot.core.contracts import ToolCall
from researchpilot.storage import Store
from researchpilot.tools.dispatcher import ToolDispatcher

from . import _files
from .report import evaluate, matches, render_report

__all__ = ["Skills", "render_report"]

_BUILTIN = dict(
    id="builtin:report",
    name="report",
    description="销售报告，按地区汇总金额",
    scope="global",
    source="builtin",
    version=1,
)
_REPORT = (
    "在用户授权范围内读取 sales.csv 的 date,region,amount。使用 Decimal 汇总 amount，"
    "按 region 分组。report.md 标题为 # 销售报告，下一行为 合计：金额，"
    "随后各行采用 地区：金额。金额保留两位小数。"
)
_LEARNED = "learned:report"
_LOCK = RLock()


class Skills:
    def __init__(
        self,
        home: Path,
        project_root: Path,
        store: Store,
        project_id: str,
        mode: str = "supervised",
    ):
        if mode not in {"disabled", "suggest", "supervised", "auto", "advanced"}:
            raise ValueError("Unknown learning policy")
        self.home = Path(home)
        self.root = Path(project_root)
        self.store = store
        self.project_id = project_id
        self.mode = mode
        self._collection = f"skills/{project_id}"

    def _catalog(self):
        rows = [(_BUILTIN, None, None)]
        rows.extend(_files.discover(self.home / "skills", "global"))
        rows.extend(_files.discover(self.root / ".researchpilot/skills", "project"))
        for meta, path, stamp in rows:
            state = self.store.get(self._collection, meta["id"]) or {}
            enabled = state.get("enabled", False) and stamp == state.get("stamp")
            yield (
                dict(meta, enabled=enabled, evaluation=state.get("evaluation")),
                path,
                stamp,
                state,
            )
        state = self.store.get(self._collection, _LEARNED)
        if state:
            yield self._learned_meta(state), None, None, state

    @staticmethod
    def _learned_meta(state):
        current = state["versions"][state["current"]]
        return dict(
            id=_LEARNED,
            name="report",
            scope="project",
            description="已学习的销售地区汇总",
            enabled=state["enabled"],
            history=state["history"],
            **current,
        )

    def list(self) -> list[dict]:
        return [meta for meta, *_ in self._catalog()]

    def _find(self, id):
        for row in self._catalog():
            if row[0]["id"] == id:
                return row
        raise ValueError("Unknown skill")

    def action(self, id: str, action: str) -> dict:
        with _LOCK:
            return self._action(id, action)

    def _action(self, id: str, action: str) -> dict:
        meta, path, stamp, state = self._find(id)
        if id == _LEARNED:
            entry = state["versions"][state["current"]]
            if action in {"evaluate", "enable"}:
                entry["evaluation"] = evaluate(entry["version"])
                if not entry["evaluation"]["accepted"]:
                    state["enabled"] = False
                elif action == "enable":
                    state["enabled"] = True
            elif action == "disable":
                state["enabled"] = False
            elif action == "rollback":
                if state["current"]:
                    state["current"] -= 1
                    prior = state["versions"][state["current"]]
                    state["enabled"] = (
                        state["enabled"] and prior["evaluation"]["accepted"]
                    )
                else:
                    state["enabled"] = False
            else:
                raise ValueError("Invalid learned skill action")
            state["history"].append(
                dict(action=action, by="user", version=state["current"] + 1)
            )
            self.store.put(self._collection, id, state)
            return self._learned_meta(state)
        if action == "evaluate" and id == _BUILTIN["id"]:
            state["evaluation"] = evaluate(1)
            self.store.put(self._collection, id, state)
            return dict(meta, evaluation=state["evaluation"])
        if action not in {"enable", "disable"}:
            raise ValueError("Unsupported skill action")
        if action == "enable" and path:
            _, state["digest"] = _files.load(path, stamp)
        state.update(enabled=action == "enable", stamp=stamp)
        self.store.put(self._collection, id, state)
        return dict(meta, enabled=state["enabled"])

    def learn(self, goal: str, evidence: dict, verified: bool) -> dict:
        """Only extract allow-listed operations from a trusted, verified run."""
        if self.mode == "disabled":
            return {"status": "disabled"}
        run = evidence.get("run_id")
        tools = evidence.get("tools")
        if (
            verified is not True
            or evidence.get("kind") != "report"
            or evidence.get("group_by") != "region"
            or not isinstance(run, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run)
            or run.startswith("sk-")
            or not isinstance(tools, list)
            or "read_file" not in tools
            or "write_file" not in tools
        ):
            return {"status": "skipped"}
        if self.mode == "suggest":
            return {"status": "suggested", "id": _LEARNED}
        with _LOCK:
            state = self.store.get(self._collection, _LEARNED)
            if state:
                if (
                    self.mode != "advanced"
                    or not state["enabled"]
                    or len(state["versions"]) >= 2
                    or state["versions"][0]["source"] == run
                ):
                    return {"status": "unchanged", "id": _LEARNED}
            else:
                state = dict(history=[], versions=[], enabled=False)
            version = len(state["versions"]) + 1
            evaluation = evaluate(version)
            if not evaluation["accepted"]:
                return {"status": "rejected", "evaluation": evaluation}
            if version > 1:
                state["history"].append(
                    dict(action="retire", by=self.mode, version=version - 1)
                )
            state["current"] = version - 1
            state["enabled"] = self.mode in {"auto", "advanced"}
            state["versions"].append(
                dict(version=version, source=run, evaluation=evaluation)
            )
            status = "enabled" if state["enabled"] else "candidate"
            state["history"].append(dict(action=status, version=version, by=self.mode))
            self.store.put(self._collection, _LEARNED, state)
            return dict(
                id=_LEARNED, status=status, version=version, evaluation=evaluation
            )

    def select(self, goal: str, ids: list[str]) -> list[dict]:
        if (
            not isinstance(ids, list)
            or any(not isinstance(key, str) or not key.strip() for key in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("Expected a list of distinct skill IDs")
        selected = []
        catalog = list(self._catalog())
        learned = any(m["id"] == _LEARNED and m["enabled"] for m, *_ in catalog)
        for meta, path, stamp, state in catalog:
            if not meta["enabled"]:
                continue
            if ids:
                if meta["id"] not in ids:
                    continue
            elif path:
                terms = (meta["name"], meta["description"])
                if not any(term.casefold() in goal.casefold() for term in terms):
                    continue
            elif (learned and meta["id"] == _BUILTIN["id"]) or not matches(
                goal, meta["version"]
            ):
                continue
            if path:
                text, digest = _files.load(path, stamp)
                if digest != state.get("digest"):
                    continue
                selected.append(dict(meta, text=text))
            else:
                selected.append(dict(meta, text=_REPORT, group_by="region"))
        if ids and set(ids) != {entry["id"] for entry in selected}:
            raise ValueError("Skill missing, disabled or modified")
        return selected

    def _approved_folder(self, id):
        meta, path, stamp, state = self._find(id)
        if (
            not meta["enabled"]
            or not path
            or _files.load(path, stamp)[1] != state.get("digest")
        ):
            raise ValueError("Skill not approved")
        return path.parent

    def resource(self, id: str, name: str) -> bytes:
        return _files.resource(self._approved_folder(id), name)

    async def run_script(self, id: str, name: str, dispatcher: ToolDispatcher):
        """Explicit SDK operation. The caller's workspace dispatcher owns execution."""
        code = _files.resource(self._approved_folder(id), name, script=True).decode(
            "utf-8"
        )
        call = ToolCall(
            id=uuid4().hex,
            name="run_command",
            arguments={"argv": ["python", "-I", "-B", "-c", code], "inputs": []},
        )
        return await dispatcher.execute(call)
