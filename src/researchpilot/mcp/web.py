"""Read bounded public documentation over HTTPS without ambient credentials."""

import asyncio
import hashlib
import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from researchpilot.tools.dispatcher import ToolError

DEFAULT_URL = "https://docs.python.org/3/library/asyncio.html"
MAX_BYTES = 512 * 1024
_HOSTS = {"docs.python.org", "www.rfc-editor.org", "developer.mozilla.org"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.text = []
        self.section = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("title", "script", "style"):
            self.section = tag

    def handle_endtag(self, tag):
        if tag == self.section:
            self.section = ""

    def handle_data(self, data):
        if self.section == "title":
            self.title.append(data)
        elif not self.section:
            self.text.append(data)


def _http():
    return httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=8)


async def _resolve(host):
    records = await asyncio.get_running_loop().getaddrinfo(
        host, 443, type=socket.SOCK_STREAM
    )
    return [item[4][0] for item in records]


async def _download(url):
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ToolError("permission_denied") from exc
    if (
        parts.scheme != "https"
        or parts.netloc not in _HOSTS
        or parts.query
        or parts.fragment
        or "\\" in url
        or any(ord(c) < 33 for c in url)
    ):
        raise ToolError("permission_denied")
    host = parts.netloc
    addresses = [ipaddress.ip_address(ip) for ip in await _resolve(host)]
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise ToolError("permission_denied")
    destination = httpx.URL(url).copy_with(host=str(addresses[0]))
    async with (
        _http() as http,
        http.stream(
            "GET",
            destination,
            headers={"Host": host, "Accept-Encoding": "identity"},
            extensions={"sni_hostname": host},
        ) as response,
    ):
        mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if (
            response.status_code != 200
            or mime not in {"text/html", "text/plain"}
            or response.headers.get("content-encoding", "identity") != "identity"
        ):
            raise ToolError("permission_denied")
        raw = bytearray()
        async for chunk in response.aiter_raw():
            if len(raw) + len(chunk) > MAX_BYTES:
                raise ToolError("file_too_large")
            raw.extend(chunk)
    text = raw.decode("utf-8", errors="replace")
    title = ""
    if mime == "text/html":
        parser = _Text()
        parser.feed(text)
        parser.close()
        title = "".join(parser.title).strip()
        text = " ".join(" ".join(parser.text).split())
    return dict(
        url=url,
        title=title[:300],
        text=text[:12000],
        truncated=len(text) > 12000,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


async def fetch(url, approve, audit):
    def log(status):
        audit("web_fetch", {"status": status, "server": "public_docs"})

    try:
        log("approval_requested")
        if await approve("web_fetch", {"url": url}) is not True:
            raise ToolError("permission_denied")
        async with asyncio.timeout(12):
            result = await _download(url)
    except asyncio.CancelledError:
        log("cancelled")
        raise
    except ToolError:
        log("denied")
        raise
    except Exception as exc:
        log("failed")
        raise ToolError("backend_unavailable") from exc
    log("completed")
    return result
