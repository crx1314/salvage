"""回捞 Salvage 本地 HTTP 服务、安全边界与命令行测试。"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

from salvage import __version__
from salvage.engine import SalvageError, scan_image
from salvage.export import _safe_name
from salvage.fatbuild import Fat32Builder
from salvage.server import (
    ApiError, AppState, DEMO_PATH, MAX_UPLOAD_BYTES, SalvageHTTPServer, _human_bytes, create_server,
)
from salvage.source import ImageSource

ROOT = Path(__file__).resolve().parent.parent
CHROMIUM_CANDIDATES = [
    os.environ.get("SALVAGE_CHROMIUM", ""),
    "/usr/local/bin/chromium",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
]


def make_jpeg(w=240, h=180, seed=0) -> bytes:
    img = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, w, h), fill=((30 + seed * 20) % 255, 60, 90))
    draw.ellipse((w * 0.2, h * 0.2, w * 0.7, h * 0.8), fill=(240, 170, 60))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=86)
    return buf.getvalue()


def make_small_fat_image() -> bytes:
    b = Fat32Builder(2 * 1024 * 1024, sectors_per_cluster=1, volume_label="HTTP TEST")
    dcim = b.add_dir(None, "DCIM")
    b.add_file(None, "ACTIVE.TXT", b"alive")
    b.add_file(dcim, "IMG_1001.JPG", make_jpeg(240, 180, 1), deleted=True, start_cluster=50)
    b.add_file(dcim, "旅行长文件名_01.jpg", make_jpeg(260, 190, 2), deleted=True, start_cluster=250, force_lfn=True)
    b.add_orphan(make_jpeg(200, 150, 3), start_cluster=900)
    return b.build()


def http_req(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    status = resp.status
    conn.close()
    return status, hdrs, data


def jbody(data: bytes) -> dict:
    return json.loads(data.decode("utf-8"))


SAMPLE_DRIVES = [{
    "path": "/dev/fakeusb", "name": "fakeusb", "label": "Fake USB · fakeusb",
    "bytes": 123456, "size_human": "120.6 KB", "removable": True,
}]


class ServerFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = AppState(device_lister=lambda: list(SAMPLE_DRIVES))
        cls.server = create_server(0, state=cls.state)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.small_image = make_small_fat_image()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def req(self, method, path, body=None, headers=None):
        return http_req(self.port, method, path, body=body, headers=headers)


class StaticAndSecurityTests(ServerFixture):
    def test_static_assets_and_headers(self):
        status, hdrs, body = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", hdrs["content-type"])
        self.assertIn("charset=utf-8", hdrs["content-type"].lower())
        self.assertEqual(hdrs["x-content-type-options"], "nosniff")
        self.assertEqual(hdrs["referrer-policy"], "no-referrer")
        self.assertEqual(hdrs["x-frame-options"], "DENY")
        self.assertEqual(hdrs["cache-control"], "no-store")
        csp = hdrs["content-security-policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertIn("img-src 'self' data: blob:", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("unsafe-eval", csp)
        html = body.decode("utf-8")
        self.assertIn("回捞", html)
        self.assertIn("/app.js", html)
        self.assertIn("/styles.css", html)
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)

        for path, ctype in [
            ("/index.html", "text/html"), ("/app.js", "text/javascript"),
            ("/styles.css", "text/css"), ("/favicon.svg", "image/svg+xml"),
        ]:
            s, h, b = self.req("GET", path)
            self.assertEqual(s, 200, path)
            self.assertIn(ctype, h["content-type"], path)
            self.assertGreater(len(b), 100, path)
            self.assertEqual(h["cache-control"], "no-store")

    def test_unknown_paths_and_traversal(self):
        for path in ["/nope", "/api/unknown", "/../salvage/server.py", "/web/index.html",
                     "/%2e%2e/salvage/server.py", "/app.js/"]:
            s, h, b = self.req("GET", path)
            self.assertEqual(s, 404, path)
            self.assertIn("application/json", h["content-type"])
            payload = jbody(b)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "not_found")

    def test_health_and_drives(self):
        s, h, b = self.req("GET", "/api/health")
        self.assertEqual(s, 200)
        data = jbody(b)
        self.assertTrue(data["ok"])
        self.assertEqual(data["name"], "回捞 Salvage")
        self.assertEqual(data["version"], __version__)
        self.assertEqual(data["max_upload_bytes"], MAX_UPLOAD_BYTES)
        self.assertEqual(data["max_upload_label"], "4.0 GB")
        self.assertGreater(data["demo_bytes"], 1000)
        self.assertIn("演示样本", data["demo_label"])

        s, h, b = self.req("GET", "/api/drives")
        self.assertEqual(s, 200)
        d = jbody(b)
        self.assertEqual(d["drives"], SAMPLE_DRIVES)

    def test_post_origin_checks(self):
        # 跨站页面不允许调用本机接口
        s, h, b = self.req(
            "POST", "/api/scan", body=json.dumps({"demo": True}).encode(),
            headers={"Content-Type": "application/json", "Origin": "http://evil.example"},
        )
        self.assertEqual(s, 403)
        self.assertEqual(jbody(b)["error"]["code"], "bad_origin")
        self.assertEqual(h.get("connection"), "close")

        # 本机页面（127.0.0.1 与 localhost）允许
        for origin in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            s, h, b = self.req(
                "POST", "/api/scan", body=json.dumps({"demo": True}).encode(),
                headers={"Content-Type": "application/json", "Origin": origin},
            )
            self.assertEqual(s, 200, origin)
            self.assertTrue(jbody(b)["ok"])


class ScanApiTests(ServerFixture):
    def test_demo_scan_extract_roundtrip(self):
        s, h, b = self.req("POST", "/api/scan", body=json.dumps({"demo": True}).encode(),
                           headers={"Content-Type": "application/json"})
        self.assertEqual(s, 200)
        self.assertEqual(h["cache-control"], "no-store")
        data = jbody(b)
        self.assertTrue(data["ok"])
        self.assertTrue(data["token"])
        report = data["report"]
        self.assertEqual(report["summary"]["total_items"], 11)
        self.assertEqual(report["source"]["label"], "演示样本_被格式化的SD卡.img")
        items = report["items"]
        self.assertEqual(len(items), 11)
        token = data["token"]

        # 只导出两项：一张照片 + 一个文本
        photo = items[0]
        text = next(it for it in items if it["kind"] == "document" and it["text_preview"])
        s, h, b = self.req(
            "POST", "/api/extract",
            body=json.dumps({"token": token, "ids": [photo["id"], text["id"]]}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(s, 200)
        self.assertEqual(h["content-type"], "application/zip")
        self.assertEqual(h["x-content-type-options"], "nosniff")
        cd = h["content-disposition"]
        self.assertTrue(cd.startswith("attachment; filename*=UTF-8''"), cd)
        decoded_name = urllib.parse.unquote(cd.split("UTF-8''", 1)[1])
        self.assertTrue(decoded_name.endswith("_恢复包.zip"), decoded_name)
        self.assertNotIn(".img_恢复包", decoded_name)
        self.assertEqual(int(h["content-length"]), len(b))
        with zipfile.ZipFile(io.BytesIO(b)) as zf:
            self.assertIsNone(zf.testzip())
            names = zf.namelist()
            self.assertIn("恢复清单.json", names)
            self.assertEqual(len(names), 3)
            manifest = json.loads(zf.read("恢复清单.json").decode("utf-8"))
            self.assertEqual(manifest["summary"]["selected"], 2)
            self.assertEqual({e["id"] for e in manifest["items"]}, {photo["id"], text["id"]})
            for e in manifest["items"]:
                self.assertEqual(hashlib.sha256(zf.read(e["saved_as"])).hexdigest(), e["sha256"])
                self.assertIn(e["recovery_method"], ("directory_entry", "carved"))
                self.assertIsInstance(e["fragmented"], bool)
                self.assertIn(e["integrity"], ("complete", "partial", "truncated"))

        # ids=null 导出全部 11 项
        s, h, b = self.req(
            "POST", "/api/extract",
            body=json.dumps({"token": token, "ids": None}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(s, 200)
        with zipfile.ZipFile(io.BytesIO(b)) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 12)
            manifest = json.loads(zf.read("恢复清单.json").decode("utf-8"))
            self.assertEqual(manifest["summary"]["selected"], 11)
            self.assertEqual(manifest["summary"]["repaired"], 1)
            rep = next(e for e in manifest["items"] if e["repaired"])
            data_jpg = zf.read(rep["saved_as"])
            self.assertTrue(data_jpg.startswith(b"\xff\xd8") and data_jpg.endswith(b"\xff\xd9"))
            with Image.open(io.BytesIO(data_jpg)) as im:
                im.load()
                self.assertEqual(im.size, (960, 720))

    def test_extract_errors(self):
        # 不存在的 token
        s, h, b = self.req("POST", "/api/extract",
                           body=json.dumps({"token": "nope", "ids": None}).encode(),
                           headers={"Content-Type": "application/json"})
        self.assertEqual(s, 404)
        self.assertEqual(jbody(b)["error"]["code"], "session_expired")

        # 取得一个真实 token
        s, _, b = self.req("POST", "/api/scan", body=json.dumps({"demo": True}).encode(),
                           headers={"Content-Type": "application/json"})
        token = jbody(b)["token"]
        cases = [
            ({"token": token, "ids": []}, 400, "bad_selection"),
            ({"token": token, "ids": ["missing-id"]}, 400, "bad_selection"),
            ({"token": token, "ids": "all"}, 400, "bad_ids"),
            ({"token": token, "ids": ["x"] * 201}, 400, "bad_ids"),
            ({"ids": None}, 400, "bad_request"),
            ({"token": 123}, 400, "bad_request"),
        ]
        for payload, want_status, want_code in cases:
            s, h, b = self.req("POST", "/api/extract", body=json.dumps(payload).encode(),
                               headers={"Content-Type": "application/json"})
            self.assertEqual(s, want_status, payload)
            err = jbody(b)
            self.assertFalse(err["ok"])
            self.assertEqual(err["error"]["code"], want_code, payload)
            self.assertEqual(h.get("connection"), "close")

        # 非法 JSON / 错误 Content-Type
        s, h, b = self.req("POST", "/api/extract", body=b"{oops", headers={"Content-Type": "application/json"})
        self.assertEqual(s, 400)
        self.assertEqual(jbody(b)["error"]["code"], "bad_json")

        s, h, b = self.req("POST", "/api/scan", body=json.dumps({"demo": False}).encode(),
                           headers={"Content-Type": "application/json"})
        self.assertEqual(s, 400)
        self.assertEqual(jbody(b)["error"]["code"], "bad_request")

    def test_device_whitelist(self):
        # 不在枚举列表里的设备必须被拒绝，不能变成任意文件读取
        for dev in ["/dev/sda", "/etc/passwd", "C:\\Windows", "../demo.img"]:
            s, h, b = self.req("POST", "/api/scan", body=json.dumps({"device": dev}).encode(),
                               headers={"Content-Type": "application/json"})
            self.assertEqual(s, 400, dev)
            self.assertEqual(jbody(b)["error"]["code"], "device_not_allowed")
        # 在枚举列表里、但实际打不开的设备：返回 403，不泄露堆栈
        s, h, b = self.req("POST", "/api/scan", body=json.dumps({"device": "/dev/fakeusb"}).encode(),
                           headers={"Content-Type": "application/json"})
        self.assertEqual(s, 403)
        payload = jbody(b)
        self.assertEqual(payload["error"]["code"], "device_unreadable")
        self.assertNotIn("Traceback", payload["error"]["message"])

    def test_upload_mirror_and_zero_result(self):
        label = "我的存储卡 备份.img"
        q = urllib.parse.quote(label)
        s, h, b = self.req(
            "POST", f"/api/scan?label={q}", body=self.small_image,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(s, 200)
        data = jbody(b)
        report = data["report"]
        self.assertEqual(report["source"]["label"], label)
        self.assertEqual(report["source"]["sha256"], hashlib.sha256(self.small_image).hexdigest())
        self.assertEqual(report["source"]["bytes"], len(self.small_image))
        self.assertTrue(report["source"]["recognized_filesystem"])
        names = [it["name"] for it in report["items"]]
        self.assertIn("_MG_1001.JPG", names)
        self.assertIn("旅行长文件名_01.jpg", names)
        self.assertTrue(any(it["origin"] == "carved" for it in report["items"]))
        self.assertFalse(any(it["name"] == "ACTIVE.TXT" for it in report["items"]))

        # 恢复包里的文件名使用上传时的 label（含中文与空格）
        s, h, b = self.req("POST", "/api/extract",
                           body=json.dumps({"token": data["token"], "ids": None}).encode(),
                           headers={"Content-Type": "application/json"})
        self.assertEqual(s, 200)
        cd = h["content-disposition"]
        decoded_name = urllib.parse.unquote(cd.split("UTF-8''", 1)[1])
        self.assertEqual(decoded_name, "我的存储卡 备份_恢复包.zip")

        # 随机内容：扫描成功但零结果，前端据此展示“不像镜像”
        noise = bytes(((i * 37 + 11) & 0xFF) for i in range(150_000))
        s, h, b = self.req("POST", "/api/scan?label=noise.bin", body=noise,
                           headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(s, 200)
        d = jbody(b)
        self.assertEqual(d["report"]["summary"]["total_items"], 0)
        self.assertFalse(d["report"]["source"]["recognized_filesystem"])
        self.assertEqual(d["report"]["summary"]["stats"]["carved_candidates"], 0)

    def test_safe_label_sanitized(self):
        weird = "../../evil\r\nX-Injected: 1.img"
        q = urllib.parse.quote(weird)
        s, h, b = self.req("POST", f"/api/scan?label={q}", body=self.small_image[:0] + self.small_image,
                           headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(s, 200)
        report = jbody(b)["report"]
        lbl = report["source"]["label"]
        self.assertNotIn("/", lbl)
        self.assertNotIn("\r", lbl)
        self.assertNotIn("\n", lbl)
        self.assertLessEqual(len(lbl), 120)


class LimitsAndSessionTests(unittest.TestCase):
    def test_upload_limits_and_empty(self):
        state = AppState(max_upload=64, device_lister=lambda: [])
        server = create_server(0, state=state)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        try:
            s, _, b = http_req(port, "GET", "/api/health")
            self.assertEqual(jbody(b)["max_upload_bytes"], 64)
            self.assertEqual(jbody(b)["max_upload_label"], "64 B")

            s, _, b = http_req(port, "POST", "/api/scan", body=b"x" * 100,
                               headers={"Content-Type": "application/octet-stream"})
            self.assertEqual(s, 413)
            self.assertEqual(jbody(b)["error"]["code"], "too_large")

            s, _, b = http_req(port, "POST", "/api/scan", body=b"",
                               headers={"Content-Type": "application/octet-stream"})
            self.assertEqual(s, 400)
            self.assertEqual(jbody(b)["error"]["code"], "empty_upload")

            # Content-Type 缺省时按二进制上传处理
            s, _, b = http_req(port, "POST", "/api/scan?label=a.bin", body=b"hello world")
            self.assertEqual(s, 200)
            self.assertEqual(jbody(b)["report"]["summary"]["total_items"], 0)
        finally:
            server.shutdown()
            server.server_close()
            t.join(timeout=5)

    def test_session_expiry_and_cleanup(self):
        tmp = tempfile.mkdtemp(prefix="salvage-sess-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        state = AppState(ttl=-1)
        try:
            self.assertTrue(state._temp_root.is_dir())
            token, report = state.scan_demo()
            self.assertEqual(report["summary"]["total_items"], 11)
            with self.assertRaises(ApiError) as ctx:
                state.extract(token, None)
            self.assertEqual(ctx.exception.code, "session_expired")
            with self.assertRaises(ApiError) as ctx2:
                state.scan_device("/dev/null")
            self.assertEqual(ctx2.exception.code, "device_not_allowed")
        finally:
            root = state._temp_root
            state.close()
        self.assertFalse(root.exists())

    def test_human_bytes_and_safe_name(self):
        self.assertEqual(_human_bytes(0), "0 B")
        self.assertEqual(_human_bytes(1024), "1.0 KB")
        self.assertEqual(_human_bytes(MAX_UPLOAD_BYTES), "4.0 GB")
        self.assertEqual(_safe_name("", "fallback.img"), "fallback.img")
        self.assertTrue(len(_safe_name("a" * 500 + ".img", "x")) <= 120)

    def test_upload_limit_can_be_raised_by_env_for_beginner_edition(self):
        old = os.environ.get("SALVAGE_MAX_UPLOAD_GB")
        try:
            os.environ["SALVAGE_MAX_UPLOAD_GB"] = "128"
            state = AppState(device_lister=lambda: [])
            self.assertEqual(state.max_upload, 128 * 1024 ** 3)
            state.close()
            os.environ["SALVAGE_MAX_UPLOAD_GB"] = "not-a-number"
            state = AppState(device_lister=lambda: [])
            self.assertEqual(state.max_upload, MAX_UPLOAD_BYTES)
            state.close()
        finally:
            if old is None:
                os.environ.pop("SALVAGE_MAX_UPLOAD_GB", None)
            else:
                os.environ["SALVAGE_MAX_UPLOAD_GB"] = old


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="salvage-cli-test-"))
        cls.env = dict(os.environ)
        cls.env["PYTHONPATH"] = str(ROOT) + os.pathsep + cls.env.get("PYTHONPATH", "")
        cls.env["PYTHONIOENCODING"] = "utf-8"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_cli(self, *args, timeout=60):
        return subprocess.run(
            [sys.executable, "-m", "salvage", *args], cwd=str(ROOT), env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, text=True, encoding="utf-8",
        )

    def test_version_and_help(self):
        r = self.run_cli("--version")
        self.assertEqual(r.returncode, 0)
        self.assertIn("回捞 Salvage 1.2.1", r.stdout + r.stderr)
        r = self.run_cli("--help")
        self.assertEqual(r.returncode, 0)
        for word in ("scan", "serve", "demo", "devices"):
            self.assertIn(word, r.stdout)
        r = self.run_cli("scan", "--help")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--report-only", r.stdout)

    def test_scan_demo_to_directory(self):
        out = self.tmp / "scan-out"
        r = self.run_cli("scan", str(DEMO_PATH), "-o", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("回捞 Salvage 1.2.1", r.stdout)
        self.assertIn("找到 11 个可恢复项", r.stdout)
        self.assertIn("已导出 11 个文件", r.stdout)
        self.assertTrue((out / "恢复清单.json").is_file())
        self.assertTrue((out / "扫描报告.json").is_file())
        self.assertTrue((out / "IMG_2045.JPG").is_file())
        report = json.loads((out / "扫描报告.json").read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["total_items"], 11)
        self.assertTrue(all(it["preview"] is None for it in report["items"]))
        with Image.open(out / "IMG_2045.JPG") as im:
            im.load()
            self.assertEqual(im.size, (960, 720))

    def test_scan_json_and_report_only(self):
        out = self.tmp / "json-out"
        r = self.run_cli("scan", str(DEMO_PATH), "-o", str(out), "--json", "--report-only")
        self.assertEqual(r.returncode, 0, r.stderr)
        report = json.loads(r.stdout)
        self.assertEqual(report["summary"]["total_items"], 11)
        self.assertEqual(report["source"]["label"], DEMO_PATH.name)
        self.assertTrue((out / "扫描报告.json").is_file())
        self.assertFalse((out / "恢复清单.json").exists())
        self.assertEqual([p.name for p in out.iterdir()], ["扫描报告.json"])

    def test_scan_zero_and_missing(self):
        noise = self.tmp / "noise.bin"
        noise.write_bytes(bytes((i * 29 + 7) & 0xFF for i in range(120_000)))
        out = self.tmp / "zero-out"
        r = self.run_cli("scan", str(noise), "-o", str(out))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("没有找到可恢复", r.stdout)
        self.assertTrue((out / "扫描报告.json").is_file())
        self.assertFalse((out / "恢复清单.json").exists())

        r = self.run_cli("scan", str(self.tmp / "missing.img"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("找不到镜像", r.stderr)

    def test_demo_command_and_devices(self):
        out = self.tmp / "demo-out"
        r = self.run_cli("demo", "-o", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("演示样本", r.stdout)
        self.assertIn("已导出 11 个文件", r.stdout)
        self.assertTrue((out / "恢复清单.json").is_file())
        self.assertEqual(len(list(out.iterdir())), 13)  # 11 个恢复项 + 清单 + 报告

        r = self.run_cli("devices")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(len(r.stdout.strip()) > 0)

    def test_serve_subcommand_starts_local_only(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        proc = subprocess.Popen(
            [sys.executable, "-m", "salvage", "serve", "--no-browser", "--port", str(port)],
            cwd=str(ROOT), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        try:
            deadline = time.time() + 10
            url = None
            while time.time() < deadline:
                line = proc.stdout.readline()
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                    continue
                if "http://127.0.0.1:" in line:
                    url = line.strip().split("：")[-1].strip()
                    break
            self.assertIsNotNone(url, "serve 未打印访问地址")
            parsed = urllib.parse.urlsplit(url)
            self.assertEqual(parsed.hostname, "127.0.0.1")
            s, _, b = http_req(parsed.port, "GET", "/api/health")
            self.assertEqual(s, 200)
            self.assertTrue(jbody(b)["ok"])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)