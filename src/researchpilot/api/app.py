import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from researchpilot.api import local_projects
from researchpilot.api.cloud import CLOUD
from researchpilot.api.boundary import protect
from researchpilot.api.mutations import ApiRoute, LocalResponse
from researchpilot.api.service import Service
from researchpilot.execution.files import WorkspaceFiles
from researchpilot.models.effort import is_external, options, provider_for
from researchpilot.projects import visible_name
from researchpilot.team.config import Participant, local_delivery_retry
from researchpilot.models.limits import identity
from researchpilot.tools.dispatcher import ToolError
from researchpilot.mcp import catalog


class Data(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Name(Data):
    name: str = Field(min_length=1, max_length=80)


class Launch(Data):
    goal: str = Field(min_length=1, max_length=8000)
    skills: list[str] = Field(default_factory=list, max_length=20)
    mode: Literal["chat", "agent", "plan", "autonomous", "team"] = "agent"
    team: list[Participant] | None = Field(default=None, min_length=2, max_length=5)
    team_request_limit: int | None = Field(default=None, ge=1, le=2**53 - 1)
    permission: Literal["standard", "read_only", "ask", "auto", "full_access"] = (
        "standard"
    )
    confirm_host: bool = False
    model: str = "offline"
    model_revision: str | None = Field(default=None, max_length=64)
    reasoning_effort: str | None = Field(default=None, min_length=1, max_length=16)


class Toggle(Data):
    enabled: bool


class Decision(Data):
    id: str = Field(min_length=1, max_length=64)
    allow: bool


class Memo(Data):
    session_id: str
    scope: str
    kind: str
    content: str = Field(min_length=1, max_length=4000)
    id: str | None = None


class SkillAction(Data):
    action: Literal["enable", "disable", "evaluate", "rollback"]


class Learning(Data):
    mode: Literal["disabled", "suggest", "supervised", "auto", "advanced"]


def create_app(home: Path, *, dist=None, **config):
    service = Service(home, **config)

    @asynccontextmanager
    async def lifespan(app):
        yield
        tasks = [task for _, task in service.jobs.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    token = protect(app, service.audit)
    router = APIRouter(
        prefix="/api", route_class=ApiRoute, default_response_class=LocalResponse
    )
    local_projects.mount(router, service)
    service.cloud.mount(router)

    @app.exception_handler(RequestValidationError)
    async def safe_validation(request, exc):
        # The default 422 body can include submitted keys and file contents.
        if request.url.path.startswith("/api/models/"):
            if any(
                e["loc"][-1] in {"context_window", "max_tokens"}
                for e in exc.errors()
                if e["loc"]
            ):
                return JSONResponse(
                    {"detail": "上下文窗口和单次输出上限需为有效正整数。"}, 422
                )
            return JSONResponse({"detail": "请检查模型 ID 和 API 密钥格式。"}, 422)
        if request.url.path.startswith("/api/projects/"):
            return JSONResponse({"detail": "请检查项目参数、文件名及大小。"}, 422)
        return JSONResponse({"detail": "请检查请求参数、类型及长度。"}, 422)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "配置或参数不符合约束"}, 422)

    @app.exception_handler(PermissionError)
    async def denied(request, exc):
        return JSONResponse({"detail": "当前模式未授权该操作"}, 403)

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        headers = {"Cache-Control": "no-store"}
        if row := getattr(request.state, "audit", None):
            headers["X-Request-ID"] = row["request_id"]
            if not getattr(request.state, "audit_written", False):
                headers["X-Audit-Status"] = "unavailable"
        return JSONResponse(
            {"detail": "处理请求时发生内部错误。"}, 500, headers=headers
        )

    @router.get("/bootstrap")
    async def bootstrap():
        models = [dict(id="offline", name="离线演示", reasoning_efforts=[])]
        for k, v in service.models.items():
            efforts = options(v)
            models.append(
                dict(
                    id=k,
                    name=f"{CLOUD[k].title} · {v['model']}"
                    if k in CLOUD
                    else f"{v['model']} · {k}",
                    reasoning_efforts=efforts.levels,
                    reasoning_unverified=efforts.unverified,
                    reasoning_off_by_default=provider_for(v) == "deepseek",
                    external=is_external(v["base_url"]),
                    team_identity=identity(v),
                    local_delivery_retry=local_delivery_retry(v),
                    context_window=getattr(
                        v.get("capabilities"), "context_window", None
                    )
                    or 8192,
                    max_input=getattr(v.get("capabilities"), "max_input", None),
                    max_tokens=v.get("max_tokens", 1024),
                )
            )
        return dict(
            token=token,
            models=models,
            providers=service.cloud.catalog(),
            custom_providers=service.cloud.custom_catalog(),
            projects=service.store.all("projects"),
            memory_enabled=service.memory.enabled,
            learning=service.option("learning", "supervised"),
            plugins=[
                {k: v for k, v in item.items() if k != "options"}
                for item in service.plugins().list()
            ],
            mcp=[
                m | {"enabled": m["id"] in service.option("mcp", [])} for m in catalog()
            ],
        )

    @router.post("/projects")
    async def create_project(data: Name):
        return service.create_project(data.name)

    @router.get("/projects/{pid}/state")
    async def project_state(pid: str):
        return await asyncio.to_thread(service.state, pid)

    @router.get("/projects/{pid}/preview")
    def preview(pid: str, path: str):
        if not all(visible_name(part) for part in path.split("/")):
            raise HTTPException(403, "文件不在可预览范围。")
        try:
            text = WorkspaceFiles(service.root(pid)).read(path)
        except (OSError, ValueError, ToolError):
            raise HTTPException(
                422, "文件不可读，请检查文件位置、大小和 UTF-8 编码。"
            ) from None
        if "\0" in text:
            raise HTTPException(422, "仅支持预览 UTF-8 文本。")
        return {"content": text[:64000], "truncated": len(text) > 64000}

    @router.get("/projects/{pid}/sessions")
    async def sessions(pid: str):
        service.root(pid)
        return [s for s in service.store.all("sessions") if s["project_id"] == pid]

    @router.post("/projects/{pid}/sessions")
    async def new_session(pid: str, data: Name):
        service.root(pid)
        return service.create("sessions", project_id=pid, name=data.name)

    @router.get("/sessions/{sid}/runs")
    async def history(sid: str):
        return service.history(sid)

    @router.post("/sessions/{sid}/runs")
    async def run(sid: str, data: Launch):
        return service.launch(sid, data)

    @router.get("/runs/{rid}")
    async def view(rid: str):
        return service.view(rid)

    @router.get("/runs/{rid}/stream")
    async def stream(rid: str):
        service.require("runs", rid)
        return StreamingResponse(service.stream(rid), media_type="text/event-stream")

    @router.post("/runs/{rid}/approve")
    async def approve(rid: str, data: Decision):
        try:
            service.live(rid)[0].decide(data.id, data.allow)
        except ValueError:
            raise HTTPException(409, "审批已失效") from None
        return service.view(rid)

    @router.post("/runs/{rid}/cancel")
    async def cancel(rid: str):
        return await service.cancel(rid)

    @router.get("/stats")
    async def stats():
        return service.stats()

    @router.post("/plugins/{key}")
    async def plugin(key: str, toggle: Toggle):
        if key not in service.plugins().entries:
            raise HTTPException(404)
        service.set_option("plugin/" + key, toggle.enabled)
        return toggle

    @router.post("/mcp/{key}")
    async def external(key: str, toggle: Toggle):
        if key not in {m["id"] for m in catalog()}:
            raise HTTPException(404)
        selected = set(service.option("mcp", []))
        if toggle.enabled:
            selected.add(key)
        else:
            selected.discard(key)
        service.set_option("mcp", sorted(selected))
        return toggle

    @router.post("/memory")
    async def memory_toggle(toggle: Toggle):
        service.set_option("memory", toggle.enabled)
        service.memory.enabled = toggle.enabled
        return toggle

    def check_session(pid, sid):
        if sid and service.require("sessions", sid)["project_id"] != pid:
            raise HTTPException(404)
        service.root(pid)
        return sid or "_no_session"

    @router.get("/projects/{pid}/memory")
    async def memory(pid: str, session_id: str = "", q: str = ""):
        return service.memory.list(pid, check_session(pid, session_id), q)

    @router.post("/projects/{pid}/memory")
    async def save(pid: str, memo: Memo):
        if memo.scope == "session" and not memo.session_id:
            raise HTTPException(422, "请先创建会话")
        return service.memory.save(
            pid,
            check_session(pid, memo.session_id),
            **memo.model_dump(exclude={"session_id"}),
        )

    @router.delete("/projects/{pid}/memory/{key}")
    async def forget(pid: str, key: str, session_id: str = ""):
        if not service.memory.remove(pid, check_session(pid, session_id), key):
            raise HTTPException(404)
        return {"ok": True}

    @router.get("/projects/{pid}/skills")
    async def skills(pid: str):
        return service.skills(pid).list()

    @router.post("/projects/{pid}/skills/{key}")
    async def skill_action(pid: str, key: str, data: SkillAction):
        return service.skills(pid).action(key, data.action)

    @router.post("/learning")
    async def learning(data: Learning):
        service.set_option("learning", data.mode)
        return data

    @router.get("/eval")
    async def latest():
        return service.option("eval", dict(rows=[], notes="尚未在本机运行评测。"))

    running = asyncio.Lock()

    @router.post("/eval")
    async def benchmark():
        from researchpilot.eval import evaluate

        if running.locked():
            raise HTTPException(409, "评测运行中")
        async with running:
            result = await evaluate(root=home / "eval")
            service.set_option("eval", result)
            return result

    service.audit.routes = router.routes
    app.include_router(router)
    if dist:
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
