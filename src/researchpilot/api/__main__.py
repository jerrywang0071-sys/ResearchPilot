"""Serve the compiled client and API on one loopback origin."""

import os
from pathlib import Path

import uvicorn

from researchpilot.api.app import create_app


def main():
    home = Path(os.getenv("RP_HOME", ".researchpilot")).resolve()
    dist = Path(os.getenv("RP_WEB_DIST", "web/dist")).resolve()
    if not (dist / "index.html").is_file():
        raise SystemExit(
            "Build web/dist first: npm --prefix web ci && npm --prefix web run build"
        )
    app = create_app(home, dist=dist, workspace=os.getenv("RP_WORKSPACE"))
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.getenv("RP_PORT", "8765")),
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
