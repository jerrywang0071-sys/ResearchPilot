"""Local audit trail. Only explicitly permitted metadata may reach the log."""

from contextlib import closing
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
from threading import Lock
from time import perf_counter
from uuid import uuid4

from researchpilot.models.cloud import CLOUD
from researchpilot.projects._files import directory, plain

_LOCK = Lock()
_MAX_BYTES = 5 * 1024**2
_LABELS = {
    *CLOUD,
    *(model for provider in CLOUD.values() for model in provider.models),
    "offline",
    "anthropic",
    "openai",
    "demo-course",
    "demo-design",
    "demo-code",
    "calculator",
    "inspector",
    "local_docs",
    "public_docs",
    "builtin:report",
    "learned:report",
}
_CHOICES = {
    "mode": {
        "chat",
        "agent",
        "plan",
        "team",
        "autonomous",
        "disabled",
        "suggest",
        "supervised",
        "auto",
        "advanced",
    },
    "permission": {"standard", "auto", "ask", "read_only", "full_access"},
    "action": {"enable", "disable", "rollback", "evaluate"},
    "scope": {"global", "project", "session"},
    "kind": {"working", "episodic", "semantic", "procedural"},
    "reasoning_effort": {
        "none",
        "minimal",
        "enabled",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    },
    "status": {
        "queued",
        "running",
        "awaiting_approval",
        "completed",
        "failed",
        "cancelled",
        "budget_exhausted",
        "inconclusive",
    },
}
_ERRORS = {
    400: "bad_request",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "too_large",
    415: "unsupported_media_type",
    422: "invalid_input",
    500: "internal_error",
    502: "upstream_error",
    503: "unavailable",
}


def _time():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _identifier(value):
    # Resource IDs are generated server-side. Never log arbitrary URL segments.
    if isinstance(value, str) and (
        value in _LABELS
        or re.fullmatch(r"[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}", value)
    ):
        return value
    return "[hidden]"


def summary(data: dict) -> dict:
    """Also used before validation. Do not copy arbitrary values or field names."""
    result = {}
    for key, values in _CHOICES.items():
        value = data.get(key)
        if isinstance(value, str) and value in values:
            result[key] = value
    for key in ("id", "project_id", "session_id"):
        if data.get(key):
            result[key] = _identifier(data[key])
    if "model" in data:
        value = data["model"]
        result["model"] = (
            value if isinstance(value, str) and value in _LABELS else "[custom]"
        )
    for key in ("enabled", "allow", "confirm_host", "ok", "verified", "local"):
        if type(data.get(key)) is bool:
            result[key] = data[key]
    for key in (
        "max_tokens",
        "context_window",
        "team_request_limit",
        "version",
        "model_calls",
        "tool_calls",
    ):
        if key in data and (
            data[key] is None or (type(data[key]) is int and 0 <= data[key] < 2**53)
        ):
            result[key] = data[key]
    for key in ("goal", "content", "name", "specialty"):
        if isinstance(data.get(key), str):
            result[key + "_length"] = len(data[key])
    for key in ("files", "skills", "models", "rows", "artifacts"):
        if isinstance(data.get(key), list):
            result[key.removesuffix("s") + "_count"] = len(data[key])
    if "path" in data:
        result["path_selected"] = bool(data["path"])
    if "api_key" in data:
        result["credential_supplied"] = bool(data["api_key"])
    team = data.get("team")
    if isinstance(team, list):
        result["team"] = [
            summary({k: m[k] for k in ("model", "reasoning_effort") if k in m})
            for m in team[:5]
            if isinstance(m, dict)
        ]
    return result


class _Sink(RotatingFileHandler):
    def handleError(self, record):
        raise OSError("Audit write failed") from None


class AuditLog:
    def __init__(self, home: Path):
        self.path = home / "logs" / "audit.log"
        self.routes = ()

    def write(self, row: dict) -> bool:
        try:
            line = json.dumps(
                row, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            with _LOCK:
                self.path.parent.mkdir(mode=0o700, exist_ok=True)
                directory(self.path.parent)
                try:
                    plain(self.path)
                except FileNotFoundError:
                    pass
                with closing(
                    _Sink(
                        self.path, encoding="utf8", maxBytes=_MAX_BYTES, backupCount=4
                    )
                ) as sink:
                    sink.handle(logging.makeLogRecord({"msg": line}))
            return True
        except OSError:
            # A write may already have committed. Never send an artificial failure
            # which would invite a client to repeat the operation.
            logging.getLogger(__name__).error(
                "无法写入操作日志，请检查数据目录权限和磁盘空间。"
            )
            return False

    async def record(self, request, dispatch):
        start = perf_counter()
        row = dict(
            event="api",
            time=_time(),
            request_id=uuid4().hex,
            method=request.method,
            route="unknown",
            operation="unknown",
            params={},
            response={},
        )
        request.state.audit = row
        # Even denied requests need an endpoint label. Never record a raw URL.
        for route in self.routes:
            match = route.path_regex.fullmatch(request.scope["path"])
            if match and request.method in route.methods:
                row.update(route=route.path, operation=route.name)
                break
        status = 500
        try:
            response = await dispatch()
            status = response.status_code
        finally:
            row.update(
                status=status,
                success=200 <= status < 300,
                duration_ms=round(1000 * (perf_counter() - start), 2),
            )
            if not row["success"]:
                row["response"] = {"error": _ERRORS.get(status, "request_failed")}
            if row["success"]:
                row["params"].update(
                    {k: _identifier(v) for k, v in request.path_params.items()}
                )
            else:
                for key in ("id", "project_id", "session_id"):
                    row["params"].pop(key, None)
            request.state.audit_written = self.write(row)
        response.headers["X-Request-ID"] = row["request_id"]
        if not request.state.audit_written:
            response.headers["X-Audit-Status"] = "unavailable"
        return response

    def finished(self, run: dict):
        outcome = summary(
            {
                k: run[k]
                for k in (
                    "session_id",
                    "project_id",
                    "status",
                    "verified",
                    "model_calls",
                    "tool_calls",
                )
                if k in run
            }
        )
        if run.get("team"):
            outcome["saved_team_files"] = sum(
                f.get("status") == "saved" for f in run.get("artifacts", [])
            )
        self.write(
            dict(
                event="run.finished",
                time=_time(),
                run_id=_identifier(run["id"]),
                **outcome,
            )
        )
