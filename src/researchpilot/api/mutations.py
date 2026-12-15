"""Validate the HTTP envelope before any mutation, including bodyless actions."""

import json

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from researchpilot.api.audit import summary
from researchpilot.execution.files import MAX_BYTES


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field")
    return result


def _invalid_number(value):
    raise ValueError("Invalid JSON number")


class LocalResponse(JSONResponse):
    """Project the original return value without copying the encoded response."""

    def render(self, content):
        body = super().render(content)
        self.audit_fields = summary(content) if isinstance(content, dict) else {}
        return body


class _WriteRequest(Request):
    """Read the body once and pass the same parsed object to FastAPI."""

    async def stream(self):
        remaining = self.limit
        async for chunk in super().stream():
            remaining -= len(chunk)
            if remaining < 0:
                raise HTTPException(413, "请求体过大，请缩小内容或分批导入。")
            yield chunk

    async def json(self):
        return self.payload

    async def prepare(self, limit):
        self.limit = limit
        raw = await self.body()
        self.payload = {}
        if not raw:
            return
        mime = self.headers.get("content-type", "").split(";")[0].strip().lower()
        if len(self.headers.getlist("content-type")) != 1 or not (
            mime == "application/json"
            or (mime.startswith("application/") and mime.endswith("+json"))
        ):
            raise HTTPException(415, "请使用 JSON 格式提交数据。")
        try:
            self.payload = json.loads(
                raw.decode("utf8"),
                object_pairs_hook=_unique,
                parse_constant=_invalid_number,
            )
        except (ValueError, RecursionError):
            raise HTTPException(422, "请检查 JSON 编码、格式及重复字段。") from None
        if not isinstance(self.payload, dict):
            raise HTTPException(422, "请提交 JSON 对象。")


class ApiRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()
        if not self.methods.intersection({"POST", "PUT", "PATCH", "DELETE"}):
            return handle
        allowed = {field.alias for field in self.dependant.query_params}
        limit = 20 * MAX_BYTES if self.path == "/api/projects/files" else MAX_BYTES

        async def checked(original: Request):
            request = _WriteRequest(original.scope, original.receive)
            row = request.state.audit
            query = request.query_params
            if set(query) - allowed or len(query.multi_items()) != len(query):
                raise HTTPException(422, "请求包含未知或重复的查询参数。")
            row["params"].update(summary(dict(query)))
            await request.prepare(limit)
            data = request.payload
            if self.body_field is None and data:
                raise HTTPException(422, "此操作不接受额外参数。")
            row["params"].update(summary(data))
            if self.name == "save":
                row["operation"] = (
                    "memory.update" if data.get("id") is not None else "memory.create"
                )
            elif self.name == "forget":
                row["operation"] = "memory.delete"
            response = await handle(request)
            row["response"] = getattr(response, "audit_fields", {})
            return response

        return checked
