#!/usr/bin/env python3
"""生成演示用合成 SD 卡镜像 ``salvage/demo.img``。

镜像里的照片、视频、PDF 与文本全部为演示素材/虚构内容。脚本只负责编排：
把“被删除但未被覆盖”“尾部被覆盖”“被格式化后只剩原始字节”的文件按真实 FAT32
结构写进镜像，恢复引擎不包含任何针对演示样本的特判。
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = Path(__file__).resolve().parent / "demo_src"
sys.path.insert(0, str(ROOT))

import pymupdf as fitz  # noqa: E402

from salvage.fatbuild import Fat32Builder  # noqa: E402

TOTAL_BYTES = 40 * 1024 * 1024


def make_pdf() -> bytes:
    doc = fitz.open()
    dark = (0.07, 0.085, 0.08)
    accent = (0.78, 0.28, 0.10)
    muted = (0.42, 0.43, 0.41)

    p1 = doc.new_page(width=595, height=842)
    p1.draw_rect(fitz.Rect(0, 0, 595, 10), color=None, fill=dark)
    p1.insert_text((56, 46), "SALVAGE DEMO  /  FICTIONAL SAMPLE", fontname="helv", fontsize=7.5, color=accent)
    p1.insert_textbox(fitz.Rect(56, 62, 540, 108), "房屋租赁合同", fontname="china-s", fontsize=25, color=dark)
    p1.insert_textbox(
        fitz.Rect(56, 108, 540, 132), "（签字扫描件 · 演示样本）", fontname="china-s", fontsize=10, color=muted
    )
    p1.draw_line(fitz.Point(56, 140), fitz.Point(539, 140), color=(0.78, 0.77, 0.74), width=0.7)
    p1.insert_textbox(
        fitz.Rect(56, 156, 540, 320),
        "出租方（甲方）：林某\n承租方（乙方）：周某\n\n"
        "第一条  甲方将位于“拾光路 2026 号 3 单元 502”的房屋出租给乙方居住使用，"
        "房屋建筑面积约 78 平方米，现状交付。\n"
        "第二条  租赁期限自 2026 年 12 月 1 日起至 2027 年 11 月 30 日止，共计十二个月。\n"
        "第三条  月租金为人民币 2,600 元（大写：贰仟陆佰元整），按季度支付。乙方应于每季度首月 5 日前"
        "将租金转入甲方指定账户。",
        fontname="china-s", fontsize=10.5, lineheight=1.55, color=dark,
    )
    p1.insert_textbox(
        fitz.Rect(56, 332, 540, 390),
        "第四条  乙方另支付押金人民币 2,600 元，租赁期满且房屋及附属设施无损坏时，甲方应于 7 个工作日内无息退还。",
        fontname="china-s", fontsize=10.5, lineheight=1.55, color=dark,
    )
    # 附件照片（同样是演示素材）
    photo = (SRC / "lake_cabin.jpg").read_bytes()
    p1.insert_text((56, 414), "附件一：房屋交接时窗外景观照片", fontname="china-s", fontsize=9.5, color=muted)
    p1.insert_image(fitz.Rect(56, 424, 539, 700), stream=photo, keep_proportion=False)
    p1.insert_textbox(
        fitz.Rect(56, 788, 540, 810), "本文件为回捞 Salvage 的演示素材，所有地址、姓名与金额均为虚构。",
        fontname="china-s", fontsize=7.5, color=muted,
    )

    p2 = doc.new_page(width=595, height=842)
    p2.draw_rect(fitz.Rect(0, 0, 595, 10), color=None, fill=dark)
    p2.insert_text((56, 48), "SALVAGE DEMO  /  PAGE 02", fontname="helv", fontsize=7.5, color=accent)
    p2.insert_textbox(fitz.Rect(56, 64, 540, 100), "付款计划与交接清单", fontname="china-s", fontsize=19, color=dark)
    rows = [
        ("期数", "付款日期", "金额（元）", "备注"),
        ("第一期", "2026-12-01", "7,800", "首季度租金"),
        ("第二期", "2027-03-01", "7,800", "租金"),
        ("第三期", "2027-06-01", "7,800", "租金"),
        ("第四期", "2027-09-01", "7,800", "租金"),
    ]
    y = 120
    for i, row in enumerate(rows):
        fill = (0.10, 0.11, 0.10) if i == 0 else ((0.96, 0.94, 0.90) if i % 2 else None)
        if fill:
            p2.draw_rect(fitz.Rect(56, y, 539, y + 30), color=None, fill=fill)
        color = (0.96, 0.94, 0.90) if i == 0 else dark
        for x, cell in zip((68, 190, 340, 430), row):
            p2.insert_text((x, y + 20), cell, fontname="china-s", fontsize=10, color=color)
        y += 30
    p2.draw_rect(fitz.Rect(56, 120, 539, y), color=(0.72, 0.70, 0.66), width=0.7)
    p2.insert_textbox(
        fitz.Rect(56, 300, 540, 470),
        "第五条  甲方应保证房屋权属清晰，并负责维修房屋主体结构及原有设施。\n"
        "第六条  未经甲方书面同意，乙方不得擅自转租、转借或改变房屋用途。\n"
        "第七条  任何一方提前解除合同，应至少提前三十日书面通知对方，并按一个月租金支付违约金。\n"
        "第八条  本合同一式两份，甲乙双方各执一份，自签字之日起生效。",
        fontname="china-s", fontsize=10.5, lineheight=1.7, color=dark,
    )
    p2.draw_line(fitz.Point(56, 620), fitz.Point(539, 620), color=(0.78, 0.77, 0.74), width=0.7)
    p2.insert_textbox(fitz.Rect(56, 640, 280, 700), "甲方（签字）：林某\n日期：2026 年 11 月 28 日", fontname="china-s", fontsize=10.5, lineheight=1.8, color=dark)
    p2.insert_textbox(fitz.Rect(310, 640, 539, 700), "乙方（签字）：周某\n日期：2026 年 11 月 28 日", fontname="china-s", fontsize=10.5, lineheight=1.8, color=dark)
    p2.draw_circle(fitz.Point(468, 690), 36, color=accent, width=2.2)
    p2.insert_textbox(fitz.Rect(442, 674, 496, 710), "仅作演示", fontname="china-s", fontsize=9, color=accent, align=1)
    p2.insert_textbox(
        fitz.Rect(56, 788, 540, 810), "本文件为回捞 Salvage 的演示素材，所有地址、姓名与金额均为虚构。",
        fontname="china-s", fontsize=7.5, color=muted,
    )
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data


def make_video() -> bytes:
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "video.mp4")
        cmd = [
            "ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(SRC / "train_window.jpg"),
            "-t", "3.5",
            "-vf", "zoompan=z='min(zoom+0.0009,1.10)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=42:s=640x360:fps=12",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "27", "-preset", "medium",
            "-movflags", "+faststart", "-metadata", "title=Salvage Demo Clip", out,
        ]
        subprocess.run(cmd, check=True)
        return Path(out).read_bytes()


def main() -> None:
    b = Fat32Builder(TOTAL_BYTES, bytes_per_sector=512, sectors_per_cluster=1, volume_label="SALVAGE DEMO")
    cs = b.cluster_size
    print(f"volume: clusters={b.cluster_count} cluster_size={cs} bytes={TOTAL_BYTES}")

    dcim = b.add_dir(b.root, "DCIM")
    camera = b.add_dir(dcim, "100CANON")
    system = b.add_dir(b.root, "SYSTEM")

    video = make_video()
    pdf = make_pdf()
    print(f"video={len(video)} bytes, pdf={len(pdf)} bytes")

    deleted: list[tuple[str, bytes, int]] = [
        ("IMG_2041.JPG", (SRC / "sunrise_road.jpg").read_bytes(), 500),
        ("IMG_2042.JPG", (SRC / "rainy_bike.jpg").read_bytes(), 7000),
        ("IMG_2043.JPG", (SRC / "cat_window.jpg").read_bytes(), 15000),
        ("生日蛋糕_2026.jpg", (SRC / "cake.jpg").read_bytes(), 26000),
        ("VID_0098.MP4", video, 30000),
        ("湖边木屋.jpg", (SRC / "lake_cabin.jpg").read_bytes(), 38000),
        ("码头背影.jpg", (SRC / "pier_child.jpg").read_bytes(), 45000),
        ("IMG_2045.JPG", (SRC / "poppy_storm.jpg").read_bytes(), 52000),
        ("家庭账本.txt", (
            "2026 年 12 月家庭账本（演示样本）\n"
            "12-02  菜市场买菜  ¥46.80\n"
            "12-05  地铁充值    ¥100.00\n"
            "12-08  猫粮两袋    ¥128.00\n"
            "12-11  生日蛋糕    ¥168.00   （草莓奶油，六寸，记得提前一天订）\n"
            "12-15  房租押金    ¥2,600.00\n"
            "12-18  洗照片      ¥35.00\n"
            "备注：这页是虚构的，只用来演示文本恢复。\n"
        ).encode("utf-8"), 56000),
        ("房屋租赁合同_签字扫描件.pdf", pdf, 62000),
    ]
    clusters_by_name: dict[str, list[int]] = {}
    for name, data, start in deleted:
        clusters = b.add_file(
            camera, name, data, deleted=True, start_cluster=start, delete_style="all", force_lfn=True
        )
        clusters_by_name[name] = clusters
        end = clusters[-1]
        print(f"deleted {name:34s} clusters {start:5d}..{end:5d} size {len(data)}")

    # 一张活跃的 NOTES.TXT 覆盖掉 IMG_2045.JPG 的后 38% 簇
    poppy_clusters = clusters_by_name["IMG_2045.JPG"]
    conflict_cluster = 52000 + int(len(poppy_clusters) * 0.62)
    b.add_file(
        camera, "NOTES.TXT",
        "拍摄备注：花田拍到一半相机没电了，明早六点再来一趟，记得带备用电池。\n".encode("utf-8"),
        start_cluster=conflict_cluster, force_lfn=True,
    )
    print(f"live NOTES.TXT at cluster {conflict_cluster}")

    # 远离照片的活跃系统文件，让残影图里能看到“原有数据”和“已找回残片”的分布
    b.add_file(system, "INFO.TXT", b"Salvage demo volume. This card is a fictional sample.\n" * 3,
               start_cluster=66000, force_lfn=True)
    b.add_file(system, "DIAG.LOG", b"[demo] camera self-test ok\n" * 140, start_cluster=66100, force_lfn=True)

    # 被彻底抹掉目录项、只剩原始字节的 JPEG（模拟格式化后靠签名雕刻找回）
    orphan = (SRC / "desert_road.jpg").read_bytes()
    b.add_orphan(orphan, start_cluster=70000)
    print(f"orphan desert photo at clusters 70000..{70000 + len(range((len(orphan) + cs - 1) // cs)) - 1} size {len(orphan)}")

    image = b.build()
    out = ROOT / "salvage" / "demo.img"
    out.write_bytes(image)
    print(f"wrote {out} ({len(image)} bytes)")


if __name__ == "__main__":
    main()