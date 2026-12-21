"""回捞 Salvage 命令行：扫描镜像 / 启动本地界面 / 体验演示样本。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .engine import SalvageError, scan_image
from .export import export_to_directory, lean_report
from .server import DEMO_PATH, list_block_devices, serve
from .source import ImageSource

STATUS_LABEL = {"intact": "完好", "repaired": "可修复", "partial": "部分受损", "fragment": "仅片段"}
ORIGIN_LABEL = {"directory": "目录项恢复", "carved": "原始雕刻"}


def _human(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"


def _print_report(report: dict) -> None:
    src = report["source"]
    summ = report["summary"]
    st = summ["status"]
    print(f"源镜像：{src['label']}（{_human(src['bytes'])}）")
    if src.get("recognized_filesystem"):
        names = []
        for v in src.get("volumes") or []:
            name = v.get("filesystem") or "FAT32"
            if name not in names:
                names.append(name)
        fs = " / ".join(names) or "FAT32"
    else:
        fs = "未识别目录结构 · 原始雕刻模式"
    print(f"文件系统：{fs}     SHA-256：{src['sha256'][:16]}…")
    total = summ["total_items"]
    if total == 0:
        print("没有找到可恢复的完整文件或可修复残片。")
        for note in report.get("notes", []):
            print(f"  · {note}")
        return
    parts = [f"{STATUS_LABEL[k]} {v}" for k, v in st.items() if v]
    print(f"找到 {total} 个可恢复项（{_human(summ['total_bytes'])}）：" + " · ".join(parts))
    for item in report["items"]:
        dims = ""
        if item.get("width") and item.get("height"):
            dims = f"  {item['width']}×{item['height']}"
        elif item.get("duration"):
            dims = f"  {item['duration']:.1f}s"
        elif item.get("pages"):
            dims = f"  {item['pages']} 页"
        print(
            f"  [{STATUS_LABEL.get(item['status'], item['status'])}] {item['name']}  "
            f"{_human(item['size'])}{dims}  {ORIGIN_LABEL.get(item['origin'], item['origin'])}"
        )
    for note in report.get("notes", []):
        print(f"  · {note}")


def _export_path_for(image_path: str) -> str:
    stem = Path(image_path).stem or "salvage"
    return str(Path.cwd() / f"{stem}_恢复结果")


def cmd_scan(args: argparse.Namespace) -> int:
    path = args.image
    if not os.path.exists(path):
        print(f"找不到镜像：{path}", file=sys.stderr)
        return 1
    try:
        report = scan_image(path, label=os.path.basename(path) or "磁盘镜像")
    except SalvageError as exc:
        print(f"扫描失败：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"读取镜像失败：{exc}", file=sys.stderr)
        return 1

    out_dir = args.out or _export_path_for(path)
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    manifest = None
    if report["summary"]["total_items"] > 0 and not args.report_only:
        try:
            src = ImageSource(path=path)
            try:
                manifest = export_to_directory(src, report, None, out_dir)
            finally:
                src.close()
        except Exception as exc:
            print(f"导出失败：{exc}", file=sys.stderr)
            return 1
    (Path(out_dir) / "扫描报告.json").write_text(
        json.dumps(lean_report(report), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if args.json:
        print(json.dumps(lean_report(report), ensure_ascii=False))
    else:
        print(f"回捞 Salvage {__version__}")
        _print_report(report)
        if manifest:
            print(f"已导出 {manifest['summary']['selected']} 个文件到：{out_dir}")
            print("  （同目录附带 恢复清单.json 与 扫描报告.json）")
        elif args.report_only:
            print(f"报告已写入：{Path(out_dir) / '扫描报告.json'}")
        elif report["summary"]["total_items"] == 0:
            print(f"扫描报告已写入：{Path(out_dir) / '扫描报告.json'}")
    return 0 if report["summary"]["total_items"] > 0 else 2


def cmd_serve(args: argparse.Namespace) -> int:
    return serve(port=args.port, open_browser=not args.no_browser, verbose=True)


def cmd_demo(args: argparse.Namespace) -> int:
    if not Path(DEMO_PATH).is_file():
        print("演示镜像缺失：请先运行 python scripts/make_demo_image.py", file=sys.stderr)
        return 1
    report = scan_image(str(DEMO_PATH), label="演示样本_被格式化的SD卡.img")
    out_dir = args.out or str(Path.cwd() / "回捞演示恢复结果")
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    src = ImageSource(path=str(DEMO_PATH))
    try:
        manifest = export_to_directory(src, report, None, out_dir) if report["summary"]["total_items"] else None
    finally:
        src.close()
    (Path(out_dir) / "扫描报告.json").write_text(
        json.dumps(lean_report(report), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"回捞 Salvage {__version__} · 演示样本")
    _print_report(report)
    if manifest:
        print(f"已导出 {manifest['summary']['selected']} 个文件到：{out_dir}")
    return 0 if report["summary"]["total_items"] else 2


def cmd_devices(_: argparse.Namespace) -> int:
    drives = list_block_devices()
    if not drives:
        print("当前系统没有枚举到可读的块设备。可以直接上传磁盘镜像，或运行：salvage scan /path/to/image.img")
        return 0
    for d in drives:
        tag = "可移动" if d.get("removable") else "内置"
        print(f"{d['path']}    {d['size_human']}    {tag}    {d['label']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="salvage", description="回捞 Salvage · 本地离线的只读存储介质文件恢复工具"
    )
    parser.add_argument("--version", action="version", version=f"回捞 Salvage {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="只读扫描镜像并导出可恢复文件")
    p_scan.add_argument("image", help="磁盘 / 存储卡镜像路径（.img / .dd / .bin / .iso），也可以直接给设备路径")
    p_scan.add_argument("-o", "--out", help="导出目录（默认：<镜像名>_恢复结果）")
    p_scan.add_argument("--json", action="store_true", help="把扫描报告以 JSON 输出到标准输出")
    p_scan.add_argument("--report-only", action="store_true", help="只生成报告，不导出恢复文件")
    p_scan.set_defaults(func=cmd_scan)

    p_serve = sub.add_parser("serve", help="启动本地网页界面（只监听 127.0.0.1）")
    p_serve.add_argument("--port", type=int, default=8765, help="起始端口，默认 8765，被占用时自动顺延")
    p_serve.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    p_serve.set_defaults(func=cmd_serve)

    p_demo = sub.add_parser("demo", help="扫描内置演示镜像并导出恢复结果")
    p_demo.add_argument("-o", "--out", help="导出目录（默认：./回捞演示恢复结果）")
    p_demo.set_defaults(func=cmd_demo)

    p_dev = sub.add_parser("devices", help="列出本机可读的块设备")
    p_dev.set_defaults(func=cmd_devices)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())