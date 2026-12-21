#!/usr/bin/env python3
"""制作一张属于自己的小测试卡镜像（6 MiB FAT32），用来验证回捞或做开发调试。

用法：
    python examples/build_demo_card.py [-o my_card.img]

会生成：两张被删除的照片（其中一张带中文长文件名）、一张被删除的 PNG，
以及一张没有目录项的孤儿 JPEG，然后立刻只读扫描并打印摘要。
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402

from salvage.engine import scan_image  # noqa: E402
from salvage.fatbuild import Fat32Builder  # noqa: E402


def draw_photo(width: int, height: int, top: tuple[int, int, int], bottom: tuple[int, int, int], fmt: str = "JPEG") -> bytes:
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        t = y / max(1, height - 1)
        color = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
        draw.line([(0, y), (width, y)], fill=color)
    r = min(width, height) * 0.22
    cx, cy = width * 0.5, height * 0.46
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(252, 238, 208))
    draw.polygon([(0, height), (width * 0.35, height * 0.66), (width * 0.62, height * 0.82), (width, height * 0.58), (width, height)], fill=(24, 26, 34))
    buf = io.BytesIO()
    if fmt == "PNG":
        img.save(buf, "PNG")
    else:
        img.save(buf, "JPEG", quality=87)
    return buf.getvalue()


def build(out_path: Path) -> bytes:
    b = Fat32Builder(6 * 1024 * 1024, sectors_per_cluster=1, volume_label="MY TEST CARD")
    dcim = b.add_dir(None, "DCIM")
    trip = b.add_dir(dcim, "TRIP")

    # 正常存在、不会被报告的照片（验证活跃文件不会被当成恢复项）
    b.add_file(trip, "KEEP_ME.JPG", draw_photo(400, 300, (30, 50, 90), (250, 160, 90)))

    # 被删除的照片：短名首字符会变成 0xE5，报告里显示为 _GP_0001.JPG
    b.add_file(trip, "MGP_0001.JPG", draw_photo(480, 360, (20, 40, 80), (240, 140, 80)), deleted=True, start_cluster=80)
    # 被删除、带中文长文件名的照片：能完整还原名字
    b.add_file(
        trip, "海边日落_2026.jpg", draw_photo(480, 360, (40, 20, 70), (255, 120, 90)),
        deleted=True, start_cluster=450, force_lfn=True, delete_style="all",
    )
    # 被删除的 PNG
    b.add_file(None, "PIXEL_ART.PNG", draw_photo(200, 150, (10, 100, 110), (255, 220, 120), fmt="PNG"), deleted=True, start_cluster=800)
    # 纯文本
    b.add_file(dcim, "备忘.txt", "记得把这张卡做成镜像再扫描。\n不要往原卡里写东西！\n".encode("utf-8"), deleted=True, start_cluster=900, force_lfn=True)
    # 孤儿 JPEG：没有目录项，只能靠签名雕刻找到
    b.add_orphan(draw_photo(320, 240, (70, 40, 30), (250, 210, 120)), start_cluster=1100)

    image = b.build()
    out_path.write_bytes(image)
    return image


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成一张 6 MiB 的回捞测试卡镜像")
    parser.add_argument("-o", "--out", default="my_test_card.img", help="输出镜像路径（默认 ./my_test_card.img）")
    args = parser.parse_args(argv)
    out = Path(args.out).expanduser().resolve()
    image = build(out)
    print(f"已生成测试镜像：{out}（{len(image) / 1024 / 1024:.1f} MiB）")
    report = scan_image(str(out), label=out.name)
    summ = report["summary"]
    print(f"只读扫描：找到 {summ['total_items']} 项（完好 {summ['status']['intact']}，修复 {summ['status']['repaired']}，"
          f"目录项 {summ['by_origin']['directory']}，原始雕刻 {summ['by_origin']['carved']}）")
    for it in report["items"]:
        print(f"  - [{it['status']}] {it['name']}  {it['kind']}  {it['size']} B  ({it['origin']})")
    print("下一步：python -m salvage serve，然后把这张镜像拖进页面。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())