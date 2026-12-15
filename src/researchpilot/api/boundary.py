import re
import secrets
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


def protect(app: FastAPI, audit=None) -> str:
    token = secrets.token_urlsafe(32)

    async def dispatch(request: Request, call_next):
        h = request.headers
        host = h.get("host", "")
        if (
            not re.fullmatch(r"(127\.0\.0\.1|localhost)(:[0-9]{1,5})?", host)
            or h.get("origin", f"http://{host}") != f"http://{host}"
            or h.get("sec-fetch-site", "none") not in {"none", "same-origin"}
            or len(h.getlist("host")) != 1
            or len(h.getlist("origin")) > 1
            or len(h.getlist("sec-fetch-site")) > 1
            or len(h.getlist("x-rp-token")) > 1
            or (
                request.scope["path"].startswith("/api/")
                and not (
                    request.method == "GET"
                    and request.scope["path"] == "/api/bootstrap"
                )
                and not secrets.compare_digest(
                    h.get("x-rp-token", "").encode(), token.encode()
                )
            )
        ):
            return JSONResponse({"detail": "禁止访问"}, status_code=403)
        res = await call_next(request)
        res.headers["Cache-Control"] = "no-store"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
        )
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return res

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if (
            audit
            and request.scope["path"].startswith("/api/")
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
        ):
            return await audit.record(request, lambda: dispatch(request, call_next))
        return await dispatch(request, call_next)

    return token
