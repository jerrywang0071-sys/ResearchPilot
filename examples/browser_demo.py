"""Record the real loopback app in a new, isolated demo project. No test API stubs."""

import asyncio
import os
from pathlib import Path
import socket
from time import perf_counter
from uuid import uuid4

import imageio_ffmpeg
import uvicorn
from playwright.async_api import async_playwright, expect

from researchpilot.api.app import create_app


ROOT = Path(__file__).resolve().parents[1]
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
FPS = 8


async def record(page, output, stop):
    ff = await asyncio.create_subprocess_exec(
        imageio_ffmpeg.get_ffmpeg_exe(),
        "-loglevel",
        "error",
        "-n",
        "-f",
        "image2pipe",
        "-framerate",
        str(FPS),
        "-vcodec",
        "mjpeg",
        "-i",
        "pipe:0",
        "-vf",
        "fps=24",
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "18",
        "-movflags",
        "+faststart",
        str(output),
        stdin=asyncio.subprocess.PIPE,
    )
    start = perf_counter()
    count = 0
    try:
        while not stop.is_set():
            data = await page.screenshot(type="jpeg", quality=96)
            while count <= int((perf_counter() - start) * FPS):
                ff.stdin.write(data)
                await ff.stdin.drain()
                count += 1
            await asyncio.sleep(max(0, start + count / FPS - perf_counter()))
    finally:
        ff.stdin.close()
        if await ff.wait():
            raise RuntimeError("ffmpeg failed")
    print(output, count, "frames", count / FPS, "seconds")


async def exercise(page, folder, home):
    def btn(name):
        return page.get_by_role("button", name=name, exact=True)

    async def click(name):
        await btn(name).hover()
        await asyncio.sleep(0.32)
        await btn(name).click()

    field = page.get_by_label("任务目标")
    await page.get_by_text("本地服务已连接").wait_for()
    await btn("分析 sales.csv 并生成报告").wait_for()
    # Check the computed option colors even after the trigger turns red.
    permission = page.get_by_label("权限模式", exact=True)
    page.once("dialog", lambda dialog: dialog.accept())
    for selection in ("full_access", "read_only", "ask", "auto", "standard"):
        await permission.select_option(selection)
        colors = await permission.locator("option").evaluate_all(
            "items => items.map(el => getComputedStyle(el).color)"
        )
        assert colors == ["rgb(17, 17, 17)"] * 4 + ["rgb(197, 49, 38)"]
        await expect(page.locator("label.permission")).to_have_css(
            "color", colors[-1 if selection == "full_access" else 0]
        )
    await permission.blur()
    await asyncio.sleep(0.5)
    await page.screenshot(path=folder / "start.png")
    stop = asyncio.Event()
    capture = asyncio.create_task(record(page, folder / "ResearchPilot.mp4", stop))
    try:
        await asyncio.sleep(1.7)
        await click("分析 sales.csv 并生成报告")
        await asyncio.sleep(1.2)
        await click("发送")
        await btn("允许本次").wait_for()
        assert not list(home.rglob("report.md"))
        await asyncio.sleep(2.1)
        await click("允许本次")
        await page.get_by_text("验证通过", exact=True).first.wait_for()
        report = next((home / "projects").glob("*/report.md"))
        assert report.read_text(encoding="utf-8") == "# 销售报告\n合计：3763.00\n"
        await asyncio.sleep(1.3)
        await page.get_by_text("独立验证 · PASSED").first.click()
        await asyncio.sleep(2.0)
        await page.screenshot(path=folder / "verified.png")
        await click("运行轨迹")
        await asyncio.sleep(1.5)
        await page.get_by_label("搜索事件").fill("verification")
        await page.locator(".event summary").first.click()
        await asyncio.sleep(2)
        await click("上下文")
        await field.fill("按地区汇总销售报告")
        await asyncio.sleep(1.2)
        await click("发送")
        await btn("允许本次").wait_for()
        await asyncio.sleep(1.7)
        await click("允许本次")
        await page.get_by_text("验证通过", exact=True).nth(1).wait_for()
        assert "华东：2083.00" in report.read_text(encoding="utf-8")
        await asyncio.sleep(1.8)
        await click("技能库")
        await page.get_by_text("评测记录", exact=True).last.click()
        await asyncio.sleep(2.2)
        await click("关闭")
        await click("评测报告")
        await asyncio.sleep(0.7)
        await click("运行评测")
        await page.locator("tbody tr").nth(5).wait_for()
        assert "8 / 8" in await page.locator("tbody tr").nth(1).inner_text()
        await asyncio.sleep(3)
    finally:
        stop.set()
        await capture

    await click("关闭")
    saved = report.read_bytes()
    for action, status in [("拒绝", "执行失败"), ("取消运行", "已取消")]:
        await field.fill("分析 sales.csv 并生成报告")
        await click("发送")
        await btn("允许本次").wait_for()
        await click(action)
        await page.get_by_text(status, exact=True).last.wait_for()
        assert report.read_bytes() == saved
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.reload()
    await page.get_by_text("已取消", exact=True).last.wait_for()
    assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    await page.screenshot(path=folder / "mobile.png")
    await field.fill("计算 2 + 3")
    await click("发送")
    await page.get_by_text("验证通过", exact=True).nth(2).wait_for()
    await click("切换检查面板")
    await page.get_by_text("输入估算", exact=True).wait_for()
    print(
        "PASS desktop, approval, report, independent review, skill, eval, denial, cancellation, reload, mobile"
    )


async def main():
    home = ROOT / ".local" / "demo" / uuid4().hex
    folder = home / "capture"
    folder.mkdir(parents=True)
    errors = []
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        app = create_app(home, dist=ROOT / "web" / "dist")
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", proxy_headers=False)
        )
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if running.done():
                    await running
                    raise RuntimeError("Loopback startup failed")
                await asyncio.sleep(0.05)
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    executable_path=os.getenv("RP_DEMO_BROWSER", EDGE)
                )
                page = await browser.new_page(
                    viewport={"width": 1440, "height": 900}, locale="zh-CN"
                )
                page.set_default_timeout(8000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
                await exercise(page, folder, home)
                await browser.close()
                assert not errors, errors
        finally:
            server.should_exit = True
            await running


if __name__ == "__main__":
    asyncio.run(main())
