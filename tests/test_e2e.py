"""回捞 Salvage 浏览器端到端测试（Playwright + Chromium；缺少环境时自动跳过）。

覆盖：自动扫描演示样本、筛选与勾选、扫描详情、灯箱、单文件/整包下载、
本地上传、拖拽（含零结果错误页与重试）、取消扫描、移动端布局与横向溢出。
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except Exception:  # pragma: no cover - 环境相关
    sync_playwright = None
    HAS_PLAYWRIGHT = False

from salvage.server import AppState, DEMO_PATH, create_server

ROOT = Path(__file__).resolve().parent.parent


def find_chromium() -> str | None:
    candidates = [
        os.environ.get("SALVAGE_CHROMIUM", ""),
        "/usr/local/bin/chromium",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
    ]
    for p in candidates:
        if p and os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return None


CHROMIUM = find_chromium()


@unittest.skipUnless(HAS_PLAYWRIGHT and CHROMIUM, "需要 Playwright 与可用 Chromium 才能跑浏览器端到端测试")
class BrowserE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = AppState(device_lister=lambda: [])
        cls.server = create_server(0, state=cls.state)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(
            headless=True, executable_path=CHROMIUM, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        cls.tmp = Path(tempfile.mkdtemp(prefix="salvage-e2e-"))

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
            shutil.rmtree(cls.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ 工具
    def new_context(self, width=1440, height=900, dpr=1, mobile=False, reduced=False):
        ctx = self.browser.new_context(
            viewport={"width": width, "height": height},
            device_scale_factor=dpr,
            is_mobile=mobile,
            has_touch=mobile,
            locale="zh-CN",
            accept_downloads=True,
            reduced_motion="reduce" if reduced else "no-preference",
        )
        return ctx

    def open_page(self, ctx):
        page = ctx.new_page()
        page._errors = []  # type: ignore[attr-defined]
        page._requests = []  # type: ignore[attr-defined]
        page.on("pageerror", lambda e: page._errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: page._errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
        page.on("request", lambda r: page._requests.append(r.url))
        page.goto(self.base + "/", wait_until="networkidle")
        return page

    def assert_no_errors(self, page):
        self.assertEqual(page._errors, [], "页面出现脚本错误或控制台错误")
        for url in page._requests:
            self.assertTrue(url.startswith(self.base + "/") or url.startswith("blob:") or url.startswith("data:"), url)

    def assert_no_overflow(self, page, label=""):
        vals = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
        self.assertLessEqual(vals[0], vals[1], f"出现横向溢出（{label}）：scrollWidth={vals[0]} clientWidth={vals[1]}")

    def run_demo(self, page):
        page.click("#btnDemo")
        page.wait_for_selector('body[data-phase="result"]', timeout=20000)
        page.wait_for_timeout(120)

    # ------------------------------------------------------------------ 测试
    def test_01_landing_layout_and_responsive(self):
        ctx = self.new_context(1440, 900)
        try:
            page = self.open_page(ctx)
            self.assertEqual(page.evaluate("document.body.dataset.phase"), "home")
            self.assertIn("删掉的", page.inner_text(".hero-title"))
            self.assertIn("捞回来", page.inner_text(".hero-title"))
            self.assertTrue(page.locator("#btnPick").is_visible())
            self.assertTrue(page.locator("#btnDemo").is_visible())
            self.assertFalse(page.locator("#btnTopAction").is_visible())
            self.assertTrue(page.locator("#deviceRow").is_hidden(), "无块设备时不应显示本机磁盘入口")
            self.assertIn("4.0 GB", page.inner_text("#limitLabel"))
            self.assertIn("v1.2.1", page.inner_text("#footerVersion"))

            # 桌面端首屏不出现纵向滚动（1440×900 下 CTA 必须完整可见）
            dims = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth, document.documentElement.scrollHeight]")
            self.assertEqual(dims[0], dims[1])
            self.assertLessEqual(dims[2], 900, "1440×900 首屏不应超过一屏")
            self.assertTrue(page.locator("#uploadCard").is_visible())

            # 各宽度下不能横向溢出
            for w, h in [(1280, 800), (1024, 768), (900, 800), (768, 1024), (390, 844), (320, 568)]:
                page.set_viewport_size({"width": w, "height": h})
                page.wait_for_timeout(80)
                self.assert_no_overflow(page, f"home {w}x{h}")
                box = page.locator("#btnPick").bounding_box()
                self.assertIsNotNone(box)
                self.assertLessEqual(box["x"] + box["width"], w + 0.5, f"{w}px 下选择按钮超出右边界")
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_01b_beginner_help_modal(self):
        ctx = self.new_context(1440, 900)
        try:
            page = self.open_page(ctx)
            page.click("#btnHelp")
            self.assertTrue(page.locator("#helpModal").is_visible())
            self.assertEqual(page.locator("#helpModal .help-steps li").count(), 3)
            self.assertIn("不用懂技术", page.inner_text("#helpTitle"))
            self.assertIn("只读", page.inner_text("#helpModal"))
            # Esc 关闭弹层并恢复页面滚动
            page.keyboard.press("Escape")
            page.wait_for_timeout(80)
            self.assertFalse(page.locator("#helpModal").is_visible())
            self.assertFalse(page.evaluate("document.body.classList.contains('has-overlay')"))
            # 从弹层里直接点“先看演示样本”，弹层关闭并进入扫描
            page.click("#btnHelp")
            page.click("#helpDemo")
            self.assertFalse(page.locator("#helpModal").is_visible())
            page.wait_for_selector('body[data-phase="result"]', timeout=20000)
            # 手机 390px 下弹层不溢出
            page = self.open_page(ctx)
            page.set_viewport_size({"width": 390, "height": 844})
            page.click("#btnHelp")
            self.assert_no_overflow(page, "help 390")
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_02_demo_auto_scan_and_result_cards(self):
        ctx = self.new_context(1440, 900)
        try:
            page = self.open_page(ctx)
            page.click("#btnDemo")
            page.wait_for_selector('body[data-phase="processing"]', timeout=3000)
            self.assertEqual(page.locator("#scanCells .scan-cell").count(), 44)
            self.assertTrue(page.locator("#progressSteps li.is-active").count() >= 1)
            self.assertEqual(page.inner_text("#btnTopAction"), "取消扫描")
            page.wait_for_selector('body[data-phase="result"]', timeout=20000)
            page.wait_for_timeout(150)

            self.assertIn("11", page.inner_text(".result-title"))
            self.assertIn("演示样本", page.inner_text("#topFile"))
            self.assertEqual(page.locator(".card").count(), 11)
            self.assertEqual(page.inner_text("#selectedCount"), "已选 11 / 11")
            self.assertTrue(page.locator("#btnDownload").is_enabled())
            self.assertIn("793.2 KB", page.inner_text("#dlMeta"))
            self.assertEqual(page.locator(".filter-btn").count(), 4)
            self.assertEqual(page.locator(".relic-bin").count(), 72)
            self.assertEqual(page.locator(".relic-bin.is-found").count(), 11)
            self.assertEqual(page.locator(".relic-bin.is-live").count(), 1)
            self.assertIn("40.0 MB", page.inner_text("#relicSize"))

            names = [el.inner_text() for el in page.locator(".card-name").all()]
            for expect in ["IMG_2041.JPG", "IMG_2045.JPG", "VID_0098.MP4", "房屋租赁合同_签字扫描件.pdf", "家庭账本.txt"]:
                self.assertIn(expect, names)
            # 每张照片/视频封面/PDF 首页都真正加载出了图片
            imgs = page.locator(".card-media img").all()
            self.assertEqual(len(imgs), 10)
            for img in imgs:
                self.assertTrue(img.evaluate("(el) => el.complete && el.naturalWidth > 0"), "卡片预览图未加载")
            # 文本卡片渲染文字预览而不是图片
            self.assertEqual(page.locator(".card-media .text-snippet").count(), 1)
            self.assertIn("菜市场", page.inner_text(".card-media .text-snippet"))
            # 修复项角标
            repaired = page.locator('.status-tag[data-status="repaired"]')
            self.assertEqual(repaired.count(), 1)
            self.assertEqual(repaired.inner_text().strip(), "可修复")
            self.assertEqual(page.locator('.status-tag[data-status="intact"]').count(), 10)
            name_states = [t.strip() for t in page.locator(".card .origin-chip").all_inner_texts()]
            self.assertEqual(name_states.count("有原文件名"), 10)
            self.assertEqual(name_states.count("无原文件名"), 1)
            frag_states = [t.strip() for t in page.locator(".card .frag-chip").all_inner_texts()]
            self.assertEqual(frag_states.count("连续读到尾"), 10)
            self.assertEqual(frag_states.count("碎片受损"), 1)
            detail_text = page.inner_text("#detailGrid")
            self.assertIn("有原名 10 项", detail_text)
            self.assertIn("无原文件名 1 项", detail_text)
            self.assertIn("碎片受损 1 项", detail_text)
            self.assert_no_overflow(page, "result 1440")
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_03_filters_selection_and_detail_panel(self):
        ctx = self.new_context(1440, 900)
        try:
            page = self.open_page(ctx)
            self.run_demo(page)
            # 筛选
            page.click('.filter-btn[data-filter="photo"]')
            self.assertEqual(page.locator(".card").count(), 8)
            page.click('.filter-btn[data-filter="video"]')
            self.assertEqual(page.locator(".card").count(), 1)
            self.assertEqual(page.inner_text(".card-name"), "VID_0098.MP4")
            page.click('.filter-btn[data-filter="document"]')
            self.assertEqual(page.locator(".card").count(), 2)
            # 筛选后仍保留全部选中状态
            self.assertEqual(page.locator(".card.is-selected").count(), 2)
            page.click('.filter-btn[data-filter="all"]')
            self.assertEqual(page.locator(".card").count(), 11)

            # 单卡勾选不触发灯箱
            first_pick = page.locator(".card .pick").first
            first_pick.click()
            self.assertTrue(page.locator("#lightbox").is_hidden())
            self.assertEqual(page.inner_text("#selectedCount"), "已选 10 / 11")
            self.assertIn("已选 10 个", page.inner_text("#dlMeta"))
            self.assertEqual(page.locator(".card.is-selected").count(), 10)
            first_pick.click()
            self.assertEqual(page.inner_text("#selectedCount"), "已选 11 / 11")

            # 全选 / 取消全选
            page.click("#btnSelectAll")
            self.assertEqual(page.inner_text("#selectedCount"), "已选 0 / 11")
            self.assertEqual(page.inner_text("#btnSelectAll"), "全选")
            self.assertTrue(page.locator("#btnDownload").is_disabled())
            self.assertIn("先勾选", page.inner_text("#dlTitle"))
            self.assertEqual(page.locator(".card.is-selected").count(), 0)
            page.click("#btnSelectAll")
            self.assertEqual(page.inner_text("#selectedCount"), "已选 11 / 11")
            self.assertTrue(page.locator("#btnDownload").is_enabled())

            # 扫描详情面板
            self.assertTrue(page.locator("#detailPanel").is_hidden())
            page.click("#btnDetail")
            self.assertTrue(page.locator("#detailPanel").is_visible())
            self.assertEqual(page.get_attribute("#btnDetail", "aria-expanded"), "true")
            detail = page.inner_text("#detailPanel")
            self.assertIn("FAT32", detail)
            self.assertIn("SHA-256", detail)
            self.assertIn("恢复来源", detail)
            self.assertIn("原始雕刻 1 项", detail)
            self.assertEqual(page.locator("#detailNotes li").count() >= 1, True)
            page.click("#btnDetail")
            self.assertTrue(page.locator("#detailPanel").is_hidden())
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_04_lightbox_and_real_downloads(self):
        ctx = self.new_context(1440, 900)
        try:
            page = self.open_page(ctx)
            self.run_demo(page)

            # 修复卡片灯箱
            repaired_card = page.locator(".card", has_text="IMG_2045.JPG")
            repaired_card.locator(".card-media").click()
            self.assertTrue(page.locator("#lightbox").is_visible())
            self.assertEqual(page.inner_text("#lbTitle"), "IMG_2045.JPG")
            self.assertIn("可修复", page.inner_text("#lbTags"))
            self.assertIn("重新封装", page.inner_text("#lbDesc"))
            self.assertIn("已重新封装 JPEG", page.inner_text("#lbTags"))
            tags_text = page.inner_text("#lbTags")
            self.assertIn("有原文件名", tags_text)
            self.assertIn("碎片受损 · 中途断了", tags_text)
            facts = page.inner_text("#lbFacts")
            self.assertIn("可恢复大小", facts)
            self.assertIn("完整度置信", facts)
            self.assertIn("源盘偏移", facts)
            self.assertIn("读取连续性", facts)
            self.assertIn("中途断了", facts)
            self.assertIn("完整性", facts)
            self.assertIn("中途截断（truncated）", facts)
            self.assertGreater(page.locator("#lbMedia img").evaluate("(el) => el.naturalWidth"), 0)
            self.assertEqual(page.inner_text("#lbSelectToggle"), "从恢复包移除")
            page.click("#lbSelectToggle")
            self.assertEqual(page.inner_text("#lbSelectToggle"), "加入恢复包")
            self.assertEqual(page.inner_text("#selectedCount"), "已选 10 / 11")
            page.click("#lbSelectToggle")
            self.assertEqual(page.inner_text("#selectedCount"), "已选 11 / 11")

            page.keyboard.press("Escape")
            self.assertTrue(page.locator("#lightbox").is_hidden())
            # 孤儿雕刻项：灯箱明确写“无原文件名 / 连续读到结尾”
            carved_card = page.locator(".card", has_text="未命名照片")
            carved_card.locator(".card-media").click()
            self.assertIn("无原文件名", page.inner_text("#lbTags"))
            self.assertIn("连续读到结尾", page.inner_text("#lbTags"))
            self.assertIn("无（文件名不可考", page.inner_text("#lbFacts"))
            page.keyboard.press("Escape")
            self.assert_no_overflow(page, "result after lightbox")

            # 文本卡片灯箱 + 单文件下载
            text_card = page.locator(".card", has_text="家庭账本.txt")
            text_card.locator(".card-media").click()
            self.assertTrue(page.locator("#lightbox").is_visible())
            self.assertEqual(page.inner_text("#lbTitle"), "家庭账本.txt")
            self.assertTrue(page.locator("#lbMedia.is-text").is_visible())
            self.assertIn("菜市场", page.inner_text("#lbMedia pre"))
            with page.expect_download(timeout=15000) as di:
                page.click("#lbDownload")
            dl = di.value
            self.assertTrue(dl.suggested_filename.endswith("_恢复包.zip"), dl.suggested_filename)
            self.assertIn("演示样本", dl.suggested_filename)
            one_zip = self.tmp / "one.zip"
            dl.save_as(str(one_zip))
            with zipfile.ZipFile(one_zip) as zf:
                names = zf.namelist()
                self.assertEqual(len(names), 2)
                self.assertIn("恢复清单.json", names)
                manifest = json.loads(zf.read("恢复清单.json").decode("utf-8"))
                self.assertEqual(manifest["summary"]["selected"], 1)
                self.assertEqual(manifest["items"][0]["original_name"], "家庭账本.txt")
                self.assertEqual(manifest["items"][0]["recovery_method"], "directory_entry")
                self.assertIs(manifest["items"][0]["fragmented"], False)
                self.assertEqual(manifest["items"][0]["integrity"], "complete")
            page.wait_for_timeout(120)
            self.assertIn("恢复包已生成", page.inner_text("#toast"))
            page.locator(".lightbox-backdrop").click(position={"x": 8, "y": 8})
            self.assertTrue(page.locator("#lightbox").is_hidden())

            # 整包下载
            self.assertEqual(page.inner_text("#selectedCount"), "已选 11 / 11")
            with page.expect_download(timeout=20000) as di2:
                page.click("#btnDownload")
            dl2 = di2.value
            self.assertIn("_恢复包.zip", dl2.suggested_filename)
            all_zip = self.tmp / "all.zip"
            dl2.save_as(str(all_zip))
            self.assertGreater(all_zip.stat().st_size, 500_000)
            with zipfile.ZipFile(all_zip) as zf:
                self.assertIsNone(zf.testzip())
                names = zf.namelist()
                self.assertEqual(len(names), 12)
                manifest = json.loads(zf.read("恢复清单.json").decode("utf-8"))
                self.assertEqual(manifest["summary"]["selected"], 11)
                self.assertEqual(manifest["summary"]["repaired"], 1)
                for entry in manifest["items"]:
                    self.assertIn(entry["saved_as"], names)
                    self.assertIn(entry["recovery_method"], ("directory_entry", "carved"))
                    self.assertIsInstance(entry["fragmented"], bool)
                    self.assertIn(entry["integrity"], ("complete", "partial", "truncated"))
                self.assertEqual(manifest["summary"]["fragmented"], 1)
            # 下载后按钮恢复可用
            self.assertTrue(page.locator("#btnDownload").is_enabled())
            self.assertIn("下载恢复包", page.inner_text("#dlTitle"))
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_05_upload_file_via_input(self):
        ctx = self.new_context(1440, 900)
        try:
            page = self.open_page(ctx)
            page.set_input_files("#fileInput", str(DEMO_PATH))
            page.wait_for_selector('body[data-phase="processing"]', timeout=5000)
            page.wait_for_selector('body[data-phase="result"]', timeout=30000)
            page.wait_for_timeout(120)
            self.assertEqual(page.inner_text("#topFile"), "demo.img")
            self.assertEqual(page.locator(".card").count(), 11)
            self.assertIn("11", page.inner_text(".result-title"))
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_06_drag_drop_zero_result_and_retry(self):
        ctx = self.new_context(1440, 900)
        try:
            page = self.open_page(ctx)
            noise = bytes(((i * 41 + 5) & 0xFF) for i in range(4096))
            b64 = base64.b64encode(noise).decode("ascii")
            page.evaluate(
                """(b64) => {
                    const bin = atob(b64);
                    const arr = new Uint8Array(bin.length);
                    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                    const dt = new DataTransfer();
                    dt.items.add(new File([arr], 'random.bin', {type: 'application/octet-stream'}));
                    window.__salvageDT = dt;
                    window.dispatchEvent(new DragEvent('dragenter', {bubbles: true, cancelable: true, dataTransfer: dt}));
                }""",
                b64,
            )
            self.assertTrue(page.locator("#dropVeil").is_visible(), "拖入文件时应显示遮罩")
            self.assertIn("松手", page.inner_text("#dropVeil"))
            page.evaluate("""() => {
                const dt = window.__salvageDT;
                window.dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: dt}));
                window.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt}));
            }""")
            self.assertTrue(page.locator("#dropVeil").is_hidden(), "松手后遮罩应隐藏")
            page.wait_for_selector('body[data-phase="error"]', timeout=15000)
            self.assertEqual(page.inner_text("#errorTitle").replace("\n", ""), "这看起来不像存储卡镜像。")
            self.assertIn("FAT32", page.inner_text("#errorText"))
            self.assertTrue(page.locator("#errorTips").is_visible())
            self.assertEqual(page.inner_text("#topFile"), "random.bin")
            self.assertEqual(page.inner_text("#btnTopAction"), "换一个镜像")
            self.assert_no_overflow(page, "error 1440")

            # 错误页 CTA 重试：直接跑演示样本
            page.click("#btnErrorDemo")
            page.wait_for_selector('body[data-phase="result"]', timeout=20000)
            page.wait_for_timeout(120)
            self.assertEqual(page.locator(".card").count(), 11)
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_07_cancel_scan_and_restart_notes(self):
        ctx = self.new_context(1440, 900, reduced=True)
        try:
            page = self.open_page(ctx)
            page.click("#btnDemo")
            page.wait_for_selector('body[data-phase="processing"]', timeout=3000)
            # 进度步骤的默认说明应完整（不被上一轮真实统计污染）
            notes = [el.inner_text() for el in page.locator("#progressSteps [data-note]").all()]
            self.assertIn("SHA-256", notes[0])
            self.assertIn("FAT32", notes[1])
            self.assertIn("JPEG", notes[2])
            page.click("#btnCancel")
            page.wait_for_selector('body[data-phase="home"]', timeout=3000)
            self.assertIn("已取消", page.inner_text("#toast"))
            page.wait_for_timeout(700)
            self.assertEqual(page.evaluate("document.body.dataset.phase"), "home", "取消后不应再跳回结果页")
            # 再跑一次正常完成；随后换一个镜像回到首页
            self.run_demo(page)
            self.assertEqual(page.locator(".card").count(), 11)
            page.click("#btnTopAction")
            page.wait_for_selector('body[data-phase="home"]', timeout=3000)
            self.assertTrue(page.locator("#uploadCard").is_visible())
            self.assert_no_errors(page)
        finally:
            ctx.close()

    def test_08_mobile_layout_and_touch_flow(self):
        ctx = self.new_context(390, 844, dpr=2, mobile=True)
        try:
            page = self.open_page(ctx)
            self.assert_no_overflow(page, "mobile home 390")
            # 首页手机上不显示顶栏文件名，CTA 可点
            self.assertTrue(page.locator("#btnPick").is_visible())
            box = page.locator("#btnPick").bounding_box()
            self.assertGreaterEqual(box["y"], 0)
            self.assertLessEqual(box["x"] + box["width"], 390)
            self.run_demo(page)
            self.assert_no_overflow(page, "mobile result 390")
            self.assertEqual(page.locator(".card").count(), 11)
            # 两列布局：前两张卡片在同一行
            b0 = page.locator(".card").nth(0).bounding_box()
            b1 = page.locator(".card").nth(1).bounding_box()
            self.assertAlmostEqual(b0["y"], b1["y"], delta=2)
            self.assertLess(b0["x"], b1["x"])
            # 文本卡片不得被角标遮挡：文本首行起点在标签下方
            text_media = page.locator(".card-media.is-text").first
            text_box = text_media.bounding_box()
            snippet_box = page.locator(".card-media.is-text .text-snippet").first.bounding_box()
            self.assertGreaterEqual(snippet_box["y"], text_box["y"] + 30, "文字预览应给顶部状态角标留出空间")
            # 下载按钮整行
            dl_box = page.locator("#btnDownload").bounding_box()
            self.assertGreater(dl_box["width"], 320)
            # 打开卡片灯箱，必须落在视口内
            page.locator(".card .card-media").first.click()
            self.assertTrue(page.locator("#lightbox").is_visible())
            card_box = page.locator(".lightbox-card").bounding_box()
            self.assertGreaterEqual(card_box["x"], 0)
            self.assertLessEqual(card_box["x"] + card_box["width"], 390.5)
            self.assertLessEqual(card_box["y"] + card_box["height"], 844.5)
            page.click("#lbClose")
            self.assertTrue(page.locator("#lightbox").is_hidden())

            # 320px 窄屏也不能横向溢出
            page.set_viewport_size({"width": 320, "height": 568})
            page.wait_for_timeout(120)
            self.assert_no_overflow(page, "mobile result 320")
            self.assert_no_errors(page)
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)