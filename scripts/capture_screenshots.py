#!/usr/bin/env python3
"""重新生成 README / assets 中使用的界面截图。

需要：pip install playwright && python -m playwright install chromium
也可以用环境变量 SALVAGE_CHROMIUM 指定本机已有 Chromium 的可执行文件。
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from salvage.server import AppState, create_server  # noqa: E402

CANDIDATES = [
    os.environ.get("SALVAGE_CHROMIUM", ""),
    "/usr/local/bin/chromium",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
]


def launch_chromium(playwright):
    errors: list[str] = []
    for exe in CANDIDATES:
        if not exe or not os.path.exists(exe):
            continue
        try:
            return playwright.chromium.launch(headless=True, executable_path=exe, args=["--no-sandbox", "--disable-dev-shm-usage"])
        except Exception as exc:  # pragma: no cover - 环境相关
            errors.append(f"{exe}: {exc}")
    try:
        return playwright.chromium.launch(headless=True, args=["--no-sandbox"])
    except Exception as exc:  # pragma: no cover
        errors.append(f"playwright bundled: {exc}")
    raise SystemExit("无法启动 Chromium：" + " | ".join(errors))


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("缺少 Playwright：pip install playwright && python -m playwright install chromium", file=sys.stderr)
        return 1
    out = ROOT / "assets"
    out.mkdir(parents=True, exist_ok=True)
    state = AppState(device_lister=lambda: [])
    httpd = create_server(0, state=state)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        with sync_playwright() as p:
            browser = launch_chromium(p)
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1, locale="zh-CN", accept_downloads=True)
            page = ctx.new_page()
            page.goto(base + "/", wait_until="networkidle")
            page.wait_for_timeout(450)
            page.screenshot(path=str(out / "screenshot-landing.png"))
            page.click("#btnDemo")
            page.wait_for_timeout(360)
            page.screenshot(path=str(out / "screenshot-processing.png"))
            page.wait_for_selector('body[data-phase="result"]', timeout=20000)
            page.wait_for_timeout(850)
            page.screenshot(path=str(out / "screenshot-result.png"))
            page.screenshot(path=str(out / "screenshot-result-full.png"), full_page=True)
            page.click("#btnDetail")
            page.wait_for_timeout(200)
            page.screenshot(path=str(out / "screenshot-detail.png"))
            page.click("#btnDetail")
            page.locator(".card", has_text="IMG_2045.JPG").locator(".card-media").click()
            page.wait_for_timeout(350)
            page.screenshot(path=str(out / "screenshot-lightbox.png"))
            page.keyboard.press("Escape")
            ctx.close()

            ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True, locale="zh-CN")
            page = ctx.new_page()
            page.goto(base + "/", wait_until="networkidle")
            page.wait_for_timeout(350)
            page.screenshot(path=str(out / "screenshot-mobile-landing.png"), full_page=True)
            page.click("#btnDemo")
            page.wait_for_selector('body[data-phase="result"]', timeout=20000)
            page.wait_for_timeout(850)
            page.screenshot(path=str(out / "screenshot-mobile-result.png"), full_page=True)
            page.locator(".card", has_text="家庭账本.txt").locator(".card-media").click()
            page.wait_for_timeout(300)
            page.screenshot(path=str(out / "screenshot-mobile-lightbox.png"))
            ctx.close()
            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    print(f"已更新截图：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())