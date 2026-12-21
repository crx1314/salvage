"""回捞 Salvage 本地 Web 服务：只绑定 127.0.0.1，镜像只读扫描。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO, Callable

from . import __version__
from .engine import SalvageError, scan_image
from .export import _safe_name, build_recovery_zip
from .source import ImageSource

PACKAGE_DIR = Path(__file__).resolve().parent
WEB_DIR = PACKAGE_DIR / "web"
DEMO_PATH = PACKAGE_DIR / "demo.img"
MAX_UPLOAD_BYTES = 4 * 1024 ** 3
SESSION_TTL = 3 * 3600


def _configured_upload_limit() -> int:
    """允许通过环境变量放宽本地上传上限（小白便携版启动脚本默认设为 128 GB）。"""
    raw = os.environ.get("SALVAGE_MAX_UPLOAD_GB", "").strip()
    if not raw:
        return MAX_UPLOAD_BYTES
    try:
        value = float(raw)
    except ValueError:
        return MAX_UPLOAD_BYTES
    if value <= 0:
        return MAX_UPLOAD_BYTES
    return min(int(value * 1024 ** 3), 2048 * 1024 ** 3)
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _human_bytes(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def list_block_devices() -> list[dict[str, Any]]:
    """Linux 下枚举可读的整盘块设备；其他系统返回空列表（仍可上传镜像或使用 CLI）。"""
    if not sys.platform.startswith("linux"):
        return []
    base = Path("/sys/block")
    if not base.is_dir():
        return []
    skip_prefixes = ("loop", "ram", "zram", "dm-", "md", "sr", "nbd", "fd", "mtdblock")
    out: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name.startswith(skip_prefixes):
            continue
        dev_path = f"/dev/{name}"
        if not os.path.exists(dev_path):
            continue
        try:
            sectors = int((entry / "size").read_text().strip())
        except Exception:
            continue
        size = sectors * 512
        if size <= 0:
            continue
        try:
            removable = (entry / "removable").read_text().strip() == "1"
        except Exception:
            removable = False

        def _read(file: str) -> str:
            try:
                return (entry / "device" / file).read_text().strip()
            except Exception:
                return ""

        model = (_read("model") or _read("vendor") or "存储设备").strip()
        out.append({
            "path": dev_path, "name": name, "label": f"{model} · {name}",
            "bytes": size, "size_human": _human_bytes(size), "removable": removable,
        })
    out.sort(key=lambda d: (not d["removable"], d["name"]))
    return out[:8]


class AppState:
    def __init__(
        self,
        demo_path: str | os.PathLike | None = None,
        max_upload: int | None = None,
        ttl: int = SESSION_TTL,
        device_lister: Callable[[], list[dict[str, Any]]] | None = None,
    ):
        self.demo_path = Path(demo_path or DEMO_PATH)
        self.max_upload = int(max_upload) if max_upload is not None else _configured_upload_limit()
        self.ttl = ttl
        self.device_lister = device_lister or list_block_devices
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._temp_root = Path(tempfile.mkdtemp(prefix="salvage-sessions-"))

    # ---------- 会话管理 ----------
    def _prune(self) -> None:
        now = time.time()
        expired: list[dict[str, Any]] = []
        with self._lock:
            for token in list(self._sessions):
                sess = self._sessions[token]
                if now - sess["created"] > self.ttl:
                    expired.append(self._sessions.pop(token))
        for sess in expired:
            td = sess.get("temp_dir")
            if td:
                shutil.rmtree(td, ignore_errors=True)

    def _register(self, source_path: str, label: str, temp_dir: str | None = None) -> tuple[str, dict[str, Any]]:
        token = secrets.token_urlsafe(16)
        sess = {
            "token": token, "path": source_path, "label": label, "created": time.time(),
            "temp_dir": temp_dir, "report": None,
        }
        with self._lock:
            self._sessions[token] = sess
        return token, sess

    def _get_session(self, token: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(token)
        if sess is None or time.time() - sess["created"] > self.ttl:
            if sess:
                with self._lock:
                    self._sessions.pop(token, None)
                if sess.get("temp_dir"):
                    shutil.rmtree(sess["temp_dir"], ignore_errors=True)
            raise ApiError(404, "session_expired", "这次扫描会话已经过期，请重新选择镜像。")
        return sess

    # ---------- 扫描入口 ----------
    def scan_stream(self, rfile: BinaryIO, length: int, label: str) -> tuple[str, dict[str, Any]]:
        self._prune()
        if length <= 0:
            raise ApiError(400, "empty_upload", "镜像是空的，没有可扫描的数据。")
        if length > self.max_upload:
            raise ApiError(413, "too_large", f"镜像超过 {_human_bytes(self.max_upload)} 上限；更大的磁盘建议用命令行直接只读扫描设备或镜像。")
        temp_dir = Path(tempfile.mkdtemp(prefix="upload-", dir=self._temp_root))
        dest = temp_dir / "source.img"
        digest = hashlib.sha256()
        remaining = length
        try:
            with open(dest, "wb") as fh:
                while remaining > 0:
                    chunk = rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ApiError(400, "upload_interrupted", "上传中断了，请重新选择镜像。")
                    fh.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            safe_label = _safe_name(label, "磁盘镜像.img")[:120] or "磁盘镜像.img"
            report = scan_image(str(dest), label=safe_label, sha256=digest.hexdigest())
            token, sess = self._register(str(dest), safe_label, str(temp_dir))
            sess["report"] = report
            return token, report
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    def scan_demo(self) -> tuple[str, dict[str, Any]]:
        self._prune()
        if not self.demo_path.is_file():
            raise ApiError(500, "demo_missing", "演示样本镜像缺失，请重新安装或生成 demo.img。")
        label = "演示样本_被格式化的SD卡.img"
        report = scan_image(str(self.demo_path), label=label)
        token, sess = self._register(str(self.demo_path), label, None)
        sess["report"] = report
        return token, report

    def scan_device(self, device: str) -> tuple[str, dict[str, Any]]:
        self._prune()
        if not isinstance(device, str) or not device.startswith("/dev/"):
            raise ApiError(400, "device_not_allowed", "只能扫描本机枚举出的磁盘设备。")
        try:
            drives = self.device_lister()
        except Exception:
            drives = []
        match = next((d for d in drives if d.get("path") == device), None)
        if match is None:
            raise ApiError(400, "device_not_allowed", "这个设备不在当前可读磁盘列表里；可以改用镜像文件或命令行。")
        label = f"{match.get('label', device)}.img"
        try:
            report = scan_image(device, label=label)
        except SalvageError as exc:
            hint = "没有权限读取该设备：Linux 可用 sudo 启动，Windows 请以管理员身份运行；也可以先制作镜像文件再上传。"
            raise ApiError(403, "device_unreadable", f"{hint}（{exc}）")
        token, sess = self._register(device, label, None)
        sess["report"] = report
        return token, report

    # ---------- 导出 ----------
    def extract(self, token: str, ids: list[str] | None) -> tuple[str, str, str]:
        self._prune()
        sess = self._get_session(token)
        report = sess.get("report")
        if not report:
            raise ApiError(404, "session_expired", "这次扫描会话已经过期，请重新扫描。")
        if ids is not None and not isinstance(ids, list):
            raise ApiError(400, "bad_ids", "ids 必须是字符串数组。")
        if ids is not None and len(ids) > 200:
            raise ApiError(400, "bad_ids", "一次最多导出 200 个条目。")
        tmp_dir = Path(tempfile.mkdtemp(prefix="extract-", dir=self._temp_root))
        zip_path = tmp_dir / "recovery.zip"
        try:
            src = ImageSource(path=sess["path"])
            try:
                build_recovery_zip(src, report, ids, zip_path)
            finally:
                src.close()
        except ValueError as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise ApiError(400, "bad_selection", str(exc))
        except Exception as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise ApiError(500, "extract_failed", f"生成恢复包时出错：{exc}")
        stem = _safe_name(sess["label"], "recovery")
        if stem.lower().endswith((".img", ".dd", ".bin", ".iso")):
            stem = stem.rsplit(".", 1)[0]
        filename = f"{stem}_恢复包.zip"
        return str(zip_path), filename, str(tmp_dir)

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            if sess.get("temp_dir"):
                shutil.rmtree(sess["temp_dir"], ignore_errors=True)
        shutil.rmtree(self._temp_root, ignore_errors=True)


class SalvageHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, state: AppState, verbose: bool = False):
        super().__init__(address, SalvageHandler)
        self.state = state
        self.verbose = verbose

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            self.state.close()


class SalvageHandler(BaseHTTPRequestHandler):
    server_version = "Salvage/1.0"
    protocol_version = "HTTP/1.1"

    # ---------- 响应工具 ----------
    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        if getattr(self.server, "verbose", False):
            sys.stderr.write("[salvage] " + (fmt % args) + "\n")

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: dict[str, Any], extra: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        if status >= 400:
            self.close_connection = True
            self.send_header("Connection", "close")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"ok": False, "error": {"code": code, "message": message}})

    def _send_bytes(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _check_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host_port = self.server.server_address[1]
        allowed = {
            f"http://127.0.0.1:{host_port}", f"http://localhost:{host_port}",
        }
        return origin.rstrip("/") in allowed

    # ---------- 路由 ----------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path in STATIC_FILES:
            filename, ctype = STATIC_FILES[path]
            try:
                data = (WEB_DIR / filename).read_bytes()
            except OSError:
                self._send_error(404, "not_found", "页面资源不存在。")
                return
            extra = {"Content-Security-Policy": CSP} if filename == "index.html" else None
            self._send_bytes(200, data, ctype, extra)
            return
        if path == "/api/health":
            demo_bytes = self.server.state.demo_path.stat().st_size if self.server.state.demo_path.is_file() else 0
            self._send_json(200, {
                "ok": True, "name": "回捞 Salvage", "version": __version__,
                "max_upload_bytes": self.server.state.max_upload,
                "max_upload_label": _human_bytes(self.server.state.max_upload),
                "demo_bytes": demo_bytes, "demo_label": "演示样本_被格式化的SD卡.img",
            })
            return
        if path == "/api/drives":
            try:
                drives = self.server.state.device_lister()
            except Exception:
                drives = []
            self._send_json(200, {"ok": True, "drives": drives})
            return
        self._send_error(404, "not_found", "没有这个页面。")

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_origin():
            self._send_error(403, "bad_origin", "只接受来自本机页面的请求。")
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/scan":
            self._handle_scan(parsed)
        elif parsed.path == "/api/extract":
            self._handle_extract()
        else:
            self._send_error(404, "not_found", "没有这个接口。")

    def _read_body(self, limit: int) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ApiError(411, "length_required", "请求缺少 Content-Length。")
        try:
            length = int(raw_len)
        except ValueError:
            raise ApiError(400, "bad_length", "Content-Length 不合法。")
        if length < 0 or length > limit:
            raise ApiError(413, "too_large", "请求体超过上限。")
        data = self.rfile.read(length)
        if len(data) != length:
            raise ApiError(400, "upload_interrupted", "请求体没有完整送达。")
        return data

    def _handle_scan(self, parsed) -> None:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        try:
            if ctype == "application/json":
                body = self._read_body(128 * 1024)
                try:
                    payload = json.loads(body.decode("utf-8"))
                except Exception:
                    raise ApiError(400, "bad_json", "请求 JSON 无法解析。")
                if not isinstance(payload, dict):
                    raise ApiError(400, "bad_json", "请求 JSON 必须是对象。")
                if payload.get("demo") is True:
                    token, report = self.server.state.scan_demo()
                elif isinstance(payload.get("device"), str):
                    token, report = self.server.state.scan_device(payload["device"])
                else:
                    raise ApiError(400, "bad_request", "需要 demo: true 或 device 路径。")
            else:
                raw_len = self.headers.get("Content-Length")
                if raw_len is None:
                    raise ApiError(411, "length_required", "上传镜像需要 Content-Length。")
                try:
                    length = int(raw_len)
                except ValueError:
                    raise ApiError(400, "bad_length", "Content-Length 不合法。")
                query = urllib.parse.parse_qs(parsed.query)
                label = (query.get("label") or ["磁盘镜像.img"])[0]
                token, report = self.server.state.scan_stream(self.rfile, length, label)
            self._send_json(200, {"ok": True, "token": token, "report": report}, {"Cache-Control": "no-store"})
        except ApiError as exc:
            self._send_error(exc.status, exc.code, exc.message)
        except SalvageError as exc:
            self._send_error(400, "scan_failed", str(exc))
        except OSError as exc:
            self._send_error(400, "scan_failed", f"读取或扫描失败：{exc}")
        except Exception as exc:  # pragma: no cover - 最后一道防线
            self._send_error(500, "internal_error", f"扫描时发生内部错误：{exc}")

    def _handle_extract(self) -> None:
        tmp_dir: str | None = None
        try:
            body = self._read_body(256 * 1024)
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:
                raise ApiError(400, "bad_json", "请求 JSON 无法解析。")
            if not isinstance(payload, dict) or not isinstance(payload.get("token"), str):
                raise ApiError(400, "bad_request", "缺少扫描会话 token。")
            ids = payload.get("ids")
            zip_path, filename, tmp_dir = self.server.state.extract(payload["token"], ids)
            try:
                size = os.path.getsize(zip_path)
                quoted = urllib.parse.quote(filename)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
                self._common_headers()
                self.end_headers()
                with open(zip_path, "rb") as fh:
                    while True:
                        chunk = fh.read(1024 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
        except ApiError as exc:
            self._send_error(exc.status, exc.code, exc.message)
        except OSError as exc:
            self._send_error(500, "extract_failed", f"生成恢复包时出错：{exc}")
        finally:
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)


def create_server(
    port: int = 8765, *, state: AppState | None = None, verbose: bool = False
) -> SalvageHTTPServer:
    """创建只绑定 127.0.0.1 的服务；port=0 时由系统分配空闲端口。"""
    app_state = state or AppState()
    try:
        return SalvageHTTPServer(("127.0.0.1", int(port)), app_state, verbose=verbose)
    except Exception:
        app_state.close()
        raise


def serve(port: int = 8765, *, open_browser: bool = True, verbose: bool = True) -> int:
    """启动本地服务，默认 8765 起顺延寻找可用端口。"""
    server = None
    last_err: Exception | None = None
    for candidate in range(int(port), int(port) + 30):
        try:
            server = create_server(candidate, verbose=verbose)
            break
        except OSError as exc:
            last_err = exc
            continue
    if server is None:
        print(f"无法在 {port}–{int(port) + 29} 端口启动服务：{last_err}", file=sys.stderr)
        return 1
    actual = server.server_address[1]
    url = f"http://127.0.0.1:{actual}"
    print(f"回捞 Salvage {__version__} 已启动：{url}")
    print("只监听本机。按 Ctrl+C 停止。")
    sys.stdout.flush()
    if open_browser:
        try:
            import webbrowser
            threading.Thread(target=lambda: webbrowser.open(url), daemon=True).start()
        except Exception:
            pass
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
    return 0