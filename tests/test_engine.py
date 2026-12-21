"""回捞 Salvage 引擎、格式解析、导出与演示镜像测试（仅依赖标准库 unittest + Pillow）。"""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

from salvage.carver import free_intervals, merge_intervals
from salvage.engine import SalvageError, scan_image
from salvage.export import (
    _safe_name, _unique, build_recovery_zip, export_to_directory, lean_report, select_items,
)
from salvage.exfatbuild import ExfatBuilder
from salvage.fatbuild import Fat12Builder, Fat16Builder, Fat32Builder
from salvage.formats import (
    image_preview_from_bytes, parse_jpeg, parse_mp4, parse_pdf, parse_png, repair_jpeg_bytes,
)
from salvage.server import DEMO_PATH
from salvage.source import ImageSource, WindowSource

ROOT = Path(__file__).resolve().parent.parent


def make_jpeg(w=320, h=240, seed=0, quality=86) -> bytes:
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = (
                (x * 255 // max(1, w - 1) + seed * 17) % 256,
                (y * 255 // max(1, h - 1) + seed * 31) % 256,
                ((x + y) * 255 // max(1, w + h - 2) + seed * 53) % 256,
            )
    draw = ImageDraw.Draw(img)
    draw.ellipse((w * 0.2, h * 0.2, w * 0.55, h * 0.55), fill=(250, 250, 240))
    draw.rectangle((w * 0.55, h * 0.5, w * 0.85, h * 0.85), fill=(20, 20, 30))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def make_png(w=180, h=120) -> bytes:
    img = Image.new("RGBA", (w, h), (20, 80, 160, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((20, 20, w - 20, h - 20), fill=(240, 180, 60, 255))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def make_fat_image() -> tuple[bytes, dict[str, int]]:
    """3 MiB FAT32 测试镜像：活跃文件、删除项、子目录长文件名、部分覆盖 JPEG、孤儿 PNG。"""
    b = Fat32Builder(3 * 1024 * 1024, sectors_per_cluster=1, volume_label="TEST CARD")
    dcim = b.add_dir(None, "DCIM")
    sub = b.add_dir(dcim, "100TEST")
    jpeg_a = make_jpeg(320, 240, seed=1)
    jpeg_b = make_jpeg(400, 300, seed=2)
    jpeg_c = make_jpeg(360, 270, seed=3)
    png_orphan = make_png()
    keep_jpeg = make_jpeg(200, 150, seed=9)

    # 活跃文件：本身是合法 JPEG，但不应该被当成恢复项
    b.add_file(None, "KEEP.JPG", keep_jpeg)
    # 被删除的普通短名 JPEG
    clusters_a = b.add_file(sub, "IMG_0001.JPG", jpeg_a, deleted=True, start_cluster=100)
    # 被删除、带长文件名的 JPEG（目录项 LFN 也全部被标成 0xE5）
    clusters_b = b.add_file(
        sub, "生日蛋糕_2026.jpg", jpeg_b, deleted=True, start_cluster=300,
        force_lfn=True, delete_style="all",
    )
    # 第 4 簇被活跃文件覆盖一部分的 JPEG
    clusters_c = b.add_file(
        dcim, "IMG_0003.JPG", jpeg_c, deleted=True, start_cluster=600,
        force_lfn=True, delete_style="all",
    )
    overwrite_cluster = clusters_c[max(1, len(clusters_c) // 2)]
    b.add_file(None, "NOTES.TXT", b"occupied by a new live file " * 20, start_cluster=overwrite_cluster)
    # 被删除的文本文件
    text = "2026-12 家庭账本（仅测试）\n12-01 早餐 12.00\n12-03 地铁 4.00\n"
    b.add_file(dcim, "账本记录.txt", text.encode("utf-8"), deleted=True, start_cluster=900, force_lfn=True)
    # 被删除的 PNG
    b.add_file(None, "LOGO.PNG", make_png(140, 100), deleted=True, start_cluster=1000)
    # 孤儿 PNG：没有目录项，FAT 空闲
    orphan_clusters = b.add_orphan(png_orphan, start_cluster=2400)

    img = b.build()
    info = {
        "jpeg_a": len(jpeg_a), "jpeg_b": len(jpeg_b), "jpeg_c": len(jpeg_c),
        "orphan_offset": b.cluster_offset(orphan_clusters[0]), "orphan_size": len(png_orphan),
        "text": text, "keep_bytes": len(keep_jpeg),
    }
    return img, info


class FormatTests(unittest.TestCase):
    def test_jpeg_and_truncated(self):
        data = make_jpeg(320, 240)
        with ImageSource(data=data) as src:
            p = parse_jpeg(src, 0, src.size)
            self.assertIsNotNone(p)
            self.assertEqual((p["width"], p["height"]), (320, 240))
            self.assertTrue(p["has_eoi"])
            self.assertEqual(p["format"], "JPEG")
        cut = data[: int(len(data) * 0.6)]
        with ImageSource(data=cut) as src:
            p = parse_jpeg(src, 0, src.size)
            self.assertIsNotNone(p)
            self.assertFalse(p["has_eoi"])
            self.assertEqual((p["width"], p["height"]), (320, 240))

    def test_png_parse_and_preview(self):
        data = make_png(180, 120)
        with ImageSource(data=data) as src:
            p = parse_png(src, 0, src.size)
            self.assertIsNotNone(p)
            self.assertEqual((p["width"], p["height"]), (180, 120))
            self.assertTrue(p["has_eoi"])
        prev = image_preview_from_bytes(data)
        self.assertIsNotNone(prev)
        self.assertTrue(prev["data"].startswith("data:image/jpeg;base64,"))
        self.assertLessEqual(max(prev["width"], prev["height"]), 640)

    def test_repair_jpeg_truncated(self):
        data = make_jpeg(360, 270, seed=4)
        cut = data[: int(len(data) * 0.55)]
        fixed = repair_jpeg_bytes(cut)
        self.assertIsNotNone(fixed)
        self.assertTrue(fixed.startswith(b"\xff\xd8"))
        self.assertTrue(fixed.endswith(b"\xff\xd9"))
        with Image.open(io.BytesIO(fixed)) as im:
            im.load()
            self.assertEqual(im.size, (360, 270))
        self.assertIsNone(repair_jpeg_bytes(b"not a jpeg at all"))

    def test_window_source_bounds(self):
        with ImageSource(data=b"0123456789") as src:
            w = WindowSource(src, 3, 100)
            self.assertEqual(w.size, 7)
            self.assertEqual(w.read_at(0, 4), b"3456")
            self.assertEqual(w.read_at(-5, 2), b"34")
            self.assertEqual(w.read_at(50, 2), b"")


class FatBuilderAndCarverTests(unittest.TestCase):
    def test_intervals(self):
        self.assertEqual(merge_intervals([(5, 9), (1, 3), (3, 6)], 20), [(1, 9)])
        self.assertEqual(merge_intervals([(0, 5), (10, 12), (15, 999)], 14), [(0, 5), (10, 12)])
        self.assertEqual(merge_intervals([(0, 5), (10, 12), (15, 999)], 20), [(0, 5), (10, 12), (15, 20)])
        self.assertEqual(free_intervals([(0, 4), (8, 12)], 14), [(4, 8), (12, 14)])

    def test_fat_scan_and_recovery(self):
        img, info = make_fat_image()
        before = bytes(img)
        report = scan_image(img, label="test.img")
        self.assertEqual(img, before, "扫描不得修改源镜像字节")
        self.assertTrue(report["source"]["recognized_filesystem"])
        self.assertEqual(report["source"]["label"], "test.img")
        self.assertEqual(len(report["source"]["sha256"]), 64)
        names = [it["name"] for it in report["items"]]
        # 活跃文件 KEEP.JPG 与 NOTES.TXT 不应出现
        self.assertNotIn("KEEP.JPG", names)
        self.assertNotIn("NOTES.TXT", names)
        # 短名删除项的首字节被操作系统写成 0xE5，首字符不可考，引擎用 _ 代替并给出说明
        self.assertIn("_MG_0001.JPG", names)
        self.assertIn("生日蛋糕_2026.jpg", names)
        self.assertIn("IMG_0003.JPG", names)
        self.assertIn("账本记录.txt", names)
        self.assertIn("_OGO.PNG", names)
        by_name = {it["name"]: it for it in report["items"]}

        # 普通删除项：完整恢复
        a = by_name["_MG_0001.JPG"]
        self.assertTrue(any("首字符" in n for n in a["notes"]))
        self.assertEqual((a["origin"], a["status"], a["kind"]), ("directory", "intact", "photo"))
        self.assertEqual((a["recovery_method"], a["fragmented"], a["integrity"]), ("directory_entry", False, "complete"))
        self.assertEqual(a["size"], info["jpeg_a"])
        self.assertEqual(a["original_size"], info["jpeg_a"])
        self.assertIn("100TEST", a["dir_path"])
        self.assertEqual(a["preview"]["type"], "image")
        self.assertGreater(a["confidence"], 90)

        # 长文件名被删除后仍能从 LFN 还原，且目录路径为 DCIM/100TEST
        b_item = by_name["生日蛋糕_2026.jpg"]
        self.assertEqual(b_item["origin"], "directory")
        self.assertEqual(b_item["status"], "intact")
        self.assertEqual(b_item["size"], info["jpeg_b"])
        self.assertTrue(b_item["deleted_entry"])
        self.assertIn("DCIM/100TEST", b_item["dir_path"].replace("\\", "/"))
        self.assertTrue(b_item["preview"]["data"].startswith("data:image/jpeg;base64,"))

        # 尾部被活跃文件占用的 JPEG：应给出 repaired 且小于原始大小
        c = by_name["IMG_0003.JPG"]
        self.assertEqual(c["status"], "repaired")
        self.assertEqual(c["repair"], "jpeg_reencode")
        self.assertEqual((c["recovery_method"], c["fragmented"], c["integrity"]), ("directory_entry", True, "truncated"))
        self.assertTrue(c["repairable"])
        self.assertLess(c["size"], info["jpeg_c"])
        self.assertEqual(c["original_size"], info["jpeg_c"])
        self.assertTrue(c["preview"]["data"].startswith("data:image/jpeg;base64,"))

        # 文本预览
        t = by_name["账本记录.txt"]
        self.assertEqual(t["kind"], "document")
        self.assertIn("家庭账本", t["text_preview"])
        self.assertIn("地铁", t["text_preview"])

        # 被删除的 PNG 仍能完整找回
        png_item = by_name["_OGO.PNG"]
        self.assertEqual((png_item["kind"], png_item["status"]), ("photo", "intact"))
        self.assertEqual((png_item["width"], png_item["height"]), (140, 100))

        # 孤儿 PNG：没有目录项，靠原始雕刻找到；位于预期偏移
        orphans = [it for it in report["items"] if it["origin"] == "carved"]
        self.assertEqual(len(orphans), 1)
        orphan = orphans[0]
        self.assertEqual(orphan["kind"], "photo")
        self.assertEqual(orphan["format"], "PNG")
        self.assertEqual((orphan["recovery_method"], orphan["fragmented"], orphan["integrity"]), ("carved", False, "complete"))
        self.assertEqual(orphan["offset"], info["orphan_offset"])
        self.assertEqual(orphan["size"], info["orphan_size"])
        self.assertEqual((orphan["width"], orphan["height"]), (180, 120))
        self.assertIn("未命名", orphan["name"])

        # 汇总自洽
        summ = report["summary"]
        self.assertEqual(summ["total_items"], len(report["items"]))
        self.assertEqual(sum(summ["status"].values()), summ["total_items"])
        self.assertEqual(sum(summ["by_kind"].values()), summ["total_items"])
        self.assertEqual(summ["by_origin"]["directory"] + summ["by_origin"]["carved"], summ["total_items"])
        self.assertEqual(summ["named_items"], summ["by_origin"]["directory"])
        self.assertEqual(summ["unnamed_items"], summ["by_origin"]["carved"])
        self.assertEqual(summ["fragmented_items"], sum(1 for it in report["items"] if it["fragmented"]))
        self.assertEqual(sum(summ["by_integrity"].values()), summ["total_items"])
        self.assertEqual(len(summ["map"]["bins"]), 72)
        self.assertEqual(sum(summ["map"]["states"].values()), 72)
        self.assertGreater(summ["map"]["states"]["found"], 0)
        self.assertGreater(summ["map"]["states"]["live"], 0)
        self.assertGreater(summ["stats"]["live_files"], 0)
        self.assertGreater(summ["stats"]["dirs_scanned"], 0)
        self.assertEqual(summ["total_bytes"], sum(it["size"] for it in report["items"]))
        # 排序：状态优先，其次类型（照片→视频→文档），同类型目录项先于雕刻
        sort_keys = [
            (
                ["intact", "repaired", "partial", "fragment"].index(it["status"]),
                ["photo", "video", "document", "audio", "other"].index(it["kind"]),
                0 if it["origin"] == "directory" else 1,
            )
            for it in report["items"]
        ]
        self.assertEqual(sort_keys, sorted(sort_keys))
        self.assertEqual(len({it["id"] for it in report["items"]}), len(report["items"]))

    def test_deleted_photo_with_overwritten_header_is_not_reported_intact(self):
        """真实覆盖场景：已删除 JPEG 的头部簇被新数据覆盖后，不能误报为完好。"""
        b = Fat32Builder(3 * 1024 * 1024, sectors_per_cluster=1, volume_label="REAL OVERWRITE")
        jpeg = make_jpeg(360, 270, seed=11)
        clusters = b.add_file(None, "被覆盖的照片.jpg", jpeg, deleted=True, start_cluster=400, force_lfn=True)
        img = bytearray(b.build())
        start = b.cluster_offset(clusters[0])
        for i in range(2048):
            img[start + i] = (i * 37 + 11) % 251
        report = scan_image(bytes(img), label="overwritten.img")
        self.assertEqual(len(report["items"]), 1)
        item = report["items"][0]
        self.assertEqual(item["name"], "被覆盖的照片.jpg")
        self.assertEqual(item["status"], "fragment")
        self.assertLessEqual(item["confidence"], 40)
        self.assertIsNone(item["preview"])
        self.assertEqual(item["size"], len(jpeg))
        self.assertTrue(any("文件头已被覆盖" in n for n in item["notes"]), item["notes"])

    def test_cap_and_preview_limits(self):
        img, _ = make_fat_image()
        report = scan_image(img, max_items=2, preview_items=1)
        self.assertEqual(len(report["items"]), 2)
        self.assertGreater(report["summary"]["found_before_cap"], 2)
        self.assertTrue(any("报告只保留" in n for n in report["notes"]))
        self.assertIsNotNone(report["items"][0]["preview"] or report["items"][0]["text_preview"])
        self.assertIsNone(report["items"][1]["preview"])
        with self.assertRaises(SalvageError):
            scan_image(b"")

    def test_non_filesystem_carving_and_noise(self):
        jpeg = make_jpeg(300, 200, seed=7)
        # 裸 JPEG 流（没有 FAT32）：靠签名雕刻找回
        report = scan_image(jpeg, label="raw.jpg")
        self.assertFalse(report["source"]["recognized_filesystem"])
        self.assertEqual(report["summary"]["total_items"], 1)
        item = report["items"][0]
        self.assertEqual((item["origin"], item["status"], item["kind"]), ("carved", "intact", "photo"))
        self.assertEqual((item["recovery_method"], item["fragmented"], item["integrity"]), ("carved", False, "complete"))
        self.assertEqual(item["size"], len(jpeg))
        # 没有 EOI 的裸 JPEG 重新封装后，应明确标为碎片受损 / 截断
        cut = jpeg[: int(len(jpeg) * 0.55)]
        cut_report = scan_image(cut + b"\x00" * 65536, label="cut.jpg")
        self.assertEqual(cut_report["summary"]["fragmented_items"], 1)
        self.assertEqual(cut_report["summary"]["by_integrity"]["truncated"], 1)
        cut_item = cut_report["items"][0]
        self.assertEqual((cut_item["status"], cut_item["recovery_method"], cut_item["fragmented"], cut_item["integrity"]),
                         ("repaired", "carved", True, "truncated"))
        # 前后加零，仍然定位到 JPEG 偏移
        blob = b"\x00" * 4096 + jpeg + b"\x00" * 8192
        report2 = scan_image(blob)
        self.assertEqual(report2["summary"]["total_items"], 1)
        self.assertEqual(report2["items"][0]["offset"], 4096)
        # 纯噪声：零结果 + 可读说明
        rng = bytes(((i * 73 + 19) & 0xFF) for i in range(200_000))
        empty = scan_image(rng, label="noise.bin")
        self.assertEqual(empty["summary"]["total_items"], 0)
        self.assertFalse(empty["source"]["recognized_filesystem"])
        self.assertTrue(any("没有找到" in n for n in empty["notes"]))

    def test_carve_does_not_duplicate_directory_items(self):
        img, _ = make_fat_image()
        report = scan_image(img)
        spans = [(it["offset"], it["offset"] + it["size"]) for it in report["items"]]
        for i in range(len(spans)):
            for j in range(i + 1, len(spans)):
                a0, a1 = spans[i]
                b0, b1 = spans[j]
                self.assertFalse(a0 < b1 and b0 < a1, f"恢复项区间重叠: {spans[i]} vs {spans[j]}")

    def test_pdf_and_mp4_parsing(self):
        # 极简 PDF 结构（不依赖 pymupdf）
        pdf = (b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
               b"2 0 obj\n<< /Type /Page /MediaBox [0 0 200 200] >>\nendobj\n"
               b"trailer\n<< /Root 1 0 R >>\n%%EOF\n")
        with ImageSource(data=pdf) as src:
            p = parse_pdf(src, 0, src.size)
            self.assertIsNotNone(p)
            self.assertTrue(p["has_eoi"])
            self.assertEqual(p["kind"], "document")
        # 截断 PDF 仍可识别为残片
        with ImageSource(data=pdf[:60]) as src:
            p = parse_pdf(src, 0, src.size)
            self.assertIsNotNone(p)
            self.assertFalse(p["has_eoi"])
        # 最小 MP4：ftyp + moov(mvhd) + mdat
        import struct
        ftyp = struct.pack(">I", 24) + b"ftyp" + b"isom" + struct.pack(">I", 0) + b"isommp42"
        mvhd_body = (
            b"\x00" * 12 + struct.pack(">II", 1000, 2500) + b"\x00" * 80
        )
        mvhd = struct.pack(">I", 8 + len(mvhd_body)) + b"mvhd" + mvhd_body
        moov = struct.pack(">I", 8 + len(mvhd)) + b"moov" + mvhd
        mdat = struct.pack(">I", 16) + b"mdat" + b"\x00" * 8
        mp4 = ftyp + moov + mdat
        with ImageSource(data=mp4) as src:
            p = parse_mp4(src, 0, src.size)
            self.assertIsNotNone(p)
            self.assertEqual(p["kind"], "video")
            self.assertAlmostEqual(p["duration"], 2.5, places=2)
            self.assertTrue(p["has_eoi"])
        with ImageSource(data=mp4[:-4]) as src:
            p = parse_mp4(src, 0, src.size)
            self.assertFalse(p["has_eoi"])



def make_exfat_image() -> tuple[bytes, dict[str, int]]:
    """4 MiB 合成 exFAT 镜像：活跃文件、已删除短名/中文长名/文本、部分覆盖 JPEG、孤儿 PNG。"""
    b = ExfatBuilder(4 * 1024 * 1024, volume_label="EXFAT TEST")
    dcim = b.add_dir(None, "DCIM")
    sub = b.add_dir(dcim, "100MEDIA")
    jpeg_a = make_jpeg(320, 240, seed=1)
    jpeg_b = make_jpeg(400, 300, seed=2)
    jpeg_c = make_jpeg(360, 270, seed=3)
    png_orphan = make_png()
    keep_jpeg = make_jpeg(200, 150, seed=9)

    b.add_file(None, "KEEP.JPG", keep_jpeg)
    b.add_file(sub, "IMG_0001.JPG", jpeg_a, deleted=True, start_cluster=40)
    b.add_file(
        sub, "这是一个超过十五个字符的长文件名照片📷.jpg", jpeg_b,
        deleted=True, start_cluster=100,
    )
    clusters_c = b.add_file(dcim, "IMG_0003.JPG", jpeg_c, deleted=True, start_cluster=160)
    overwrite_cluster = clusters_c[max(1, len(clusters_c) // 2)]
    b.add_file(None, "NOTES.TXT", b"occupied by a new live file " * 20, start_cluster=overwrite_cluster)
    text = "2026-12 家庭账本（exFAT 测试）\n12-01 早餐 12.00\n12-03 地铁 4.00\n"
    b.add_file(dcim, "账本记录.txt", text.encode("utf-8"), deleted=True, start_cluster=220)
    b.add_file(None, "LOGO.PNG", make_png(140, 100), deleted=True, start_cluster=260)
    orphan_clusters = b.add_orphan(png_orphan, start_cluster=360)
    img = b.build()
    info = {
        "jpeg_a": len(jpeg_a), "jpeg_b": len(jpeg_b), "jpeg_c": len(jpeg_c),
        "orphan_offset": b.cluster_offset(orphan_clusters[0]), "orphan_size": len(png_orphan),
        "text": text,
    }
    return img, info


def wrap_mbr_partition(volume: bytes, *, partition_type: int = 0x07, start_lba: int = 2048, total_sectors: int | None = None) -> bytes:
    """把一份文件系统卷放进带 MBR 分区表的整盘镜像中。"""
    import struct
    offset = start_lba * 512
    if total_sectors is None:
        total_sectors = len(volume) // 512
    mbr = bytearray(offset)
    mbr[510:512] = b"\x55\xaa"
    ent = 446
    mbr[ent] = 0x00
    mbr[ent + 4] = partition_type
    struct.pack_into("<II", mbr, ent + 8, start_lba, total_sectors)
    return bytes(mbr) + volume


class ExfatRecoveryTests(unittest.TestCase):
    def test_exfat_scan_and_directory_recovery(self):
        img, info = make_exfat_image()
        before = bytes(img)
        report = scan_image(img, label="exfat-card.img")
        self.assertEqual(img, before, "扫描不得修改源镜像字节")
        self.assertTrue(report["source"]["recognized_filesystem"])
        vols = report["source"]["volumes"]
        self.assertEqual(len(vols), 1)
        self.assertEqual(vols[0]["filesystem"], "exFAT")
        self.assertEqual(vols[0]["label"], "EXFAT TEST")
        self.assertTrue(any("exFAT" in n for n in report["notes"]))
        names = [it["name"] for it in report["items"]]
        self.assertNotIn("KEEP.JPG", names)
        self.assertNotIn("NOTES.TXT", names)
        self.assertIn("IMG_0001.JPG", names)
        self.assertIn("这是一个超过十五个字符的长文件名照片📷.jpg", names)
        self.assertIn("IMG_0003.JPG", names)
        self.assertIn("账本记录.txt", names)
        self.assertIn("LOGO.PNG", names)
        by_name = {it["name"]: it for it in report["items"]}

        a = by_name["IMG_0001.JPG"]
        self.assertEqual((a["origin"], a["status"], a["kind"]), ("directory", "intact", "photo"))
        self.assertEqual((a["filesystem"], a["deleted_entry"]), ("exFAT", True))
        self.assertEqual(a["size"], info["jpeg_a"])
        self.assertEqual(a["dir_path"], "/DCIM/100MEDIA")
        self.assertIsNotNone(a["preview"])

        b_item = by_name["这是一个超过十五个字符的长文件名照片📷.jpg"]
        self.assertEqual((b_item["origin"], b_item["status"]), ("directory", "intact"))
        self.assertEqual(b_item["size"], info["jpeg_b"])
        self.assertEqual(b_item["dir_path"], "/DCIM/100MEDIA")
        self.assertIsNotNone(b_item["preview"])

        # 尾部簇被活跃文件占用：保留可解码画面并重封装
        c = by_name["IMG_0003.JPG"]
        self.assertEqual((c["status"], c["repair"]), ("repaired", "jpeg_reencode"))
        self.assertTrue(c["repairable"])
        self.assertLess(c["size"], info["jpeg_c"])
        self.assertEqual(c["original_size"], info["jpeg_c"])
        self.assertIsNotNone(c["preview"])

        t = by_name["账本记录.txt"]
        self.assertEqual(t["kind"], "document")
        self.assertIn("exFAT 测试", t["text_preview"])
        self.assertTrue(any("exFAT" in n for n in t["notes"]))

        png_item = by_name["LOGO.PNG"]
        self.assertEqual((png_item["kind"], png_item["status"]), ("photo", "intact"))
        self.assertEqual((png_item["width"], png_item["height"]), (140, 100))

        orphans = [it for it in report["items"] if it["origin"] == "carved"]
        self.assertEqual(len(orphans), 1)
        self.assertEqual(orphans[0]["format"], "PNG")
        self.assertEqual(orphans[0]["offset"], info["orphan_offset"])
        self.assertEqual(orphans[0]["size"], info["orphan_size"])
        self.assertIn("未命名", orphans[0]["name"])

        summ = report["summary"]
        self.assertEqual(summ["by_origin"]["directory"], 5)
        self.assertEqual(summ["by_origin"]["carved"], 1)
        self.assertEqual(summ["stats"]["live_files"], 2)
        self.assertEqual(summ["stats"]["dirs_scanned"], 3)
        # 目录项恢复与雕刻结果不能重叠
        spans = [(it["offset"], it["offset"] + it["size"]) for it in report["items"]]
        for i in range(len(spans)):
            for j in range(i + 1, len(spans)):
                self.assertFalse(
                    spans[i][0] < spans[j][1] and spans[j][0] < spans[i][1],
                    f"恢复项区间重叠: {spans[i]} vs {spans[j]}",
                )

    def test_exfat_deleted_photo_with_overwritten_header_is_not_intact(self):
        b = ExfatBuilder(2 * 1024 * 1024, volume_label="EXFAT OVERWRITE")
        jpeg = make_jpeg(360, 270, seed=12)
        clusters = b.add_file(None, "被覆盖的照片.jpg", jpeg, deleted=True, start_cluster=30)
        img = bytearray(b.build())
        start = b.cluster_offset(clusters[0])
        for i in range(2048):
            img[start + i] = (i * 37 + 11) % 251
        report = scan_image(bytes(img), label="overwritten-exfat.img")
        self.assertEqual(report["source"]["volumes"][0]["filesystem"], "exFAT")
        self.assertEqual(len(report["items"]), 1)
        item = report["items"][0]
        self.assertEqual(item["name"], "被覆盖的照片.jpg")
        self.assertEqual(item["status"], "fragment")
        self.assertLessEqual(item["confidence"], 40)
        self.assertIsNone(item["preview"])
        self.assertTrue(any("文件头已被覆盖" in n for n in item["notes"]), item["notes"])

    def test_exfat_inside_mbr_partition(self):
        b = ExfatBuilder(4 * 1024 * 1024, volume_label="PART EXFAT")
        jpeg = make_jpeg(300, 220, seed=21)
        b.add_file(None, "DCIM", b"")  # 故意放一个空的普通文件，确认不会误当目录
        b.add_file(None, "IMG_9001.JPG", jpeg, deleted=True, start_cluster=40)
        vol = b.build()
        disk = wrap_mbr_partition(vol, partition_type=0x07, start_lba=2048)
        report = scan_image(disk, label="disk-exfat.img")
        self.assertTrue(report["source"]["recognized_filesystem"])
        self.assertEqual(report["source"]["volumes"][0]["filesystem"], "exFAT")
        self.assertEqual(report["source"]["volumes"][0]["base"], 2048 * 512)
        self.assertEqual(report["source"]["partitions"][0]["filesystem"], "exFAT")
        self.assertIn("IMG_9001.JPG", [it["name"] for it in report["items"]])
        item = next(it for it in report["items"] if it["name"] == "IMG_9001.JPG")
        self.assertEqual(item["size"], len(jpeg))
        self.assertTrue(any("exFAT" in n for n in report["notes"]))

    def test_exfat_rejects_broken_geometry(self):
        b = ExfatBuilder(2 * 1024 * 1024, volume_label="BROKEN")
        img = bytearray(b.build())
        # 魔数被破坏后不应再当作 exFAT 解析，应退回原始签名雕刻
        img[3:11] = b"NOTEXFAT"
        report = scan_image(bytes(img), label="broken-exfat.img")
        self.assertFalse(report["source"]["recognized_filesystem"])
        self.assertTrue(any("原始签名雕刻" in n for n in report["notes"]))


class LegacyFatRecoveryTests(unittest.TestCase):
    def _make_legacy(self, builder_cls, total_bytes: int, **kwargs):
        b = builder_cls(total_bytes, volume_label="LEGACY TEST", **kwargs)
        dcim = b.add_dir(None, "DCIM")
        sub = b.add_dir(dcim, "100TEST")
        jpeg_a = make_jpeg(320, 240, seed=4)
        jpeg_b = make_jpeg(400, 300, seed=5)
        b.add_file(None, "KEEP.JPG", make_jpeg(200, 150, seed=9))
        b.add_file(sub, "IMG_0001.JPG", jpeg_a, deleted=True, start_cluster=40)
        b.add_file(sub, "生日蛋糕_2026.jpg", jpeg_b, deleted=True, start_cluster=90)
        text = "老式存储卡账本\n12-03 地铁 4.00\n"
        b.add_file(dcim, "账本记录.txt", text.encode("utf-8"), deleted=True, start_cluster=150)
        orphan = b.add_orphan(make_png(), start_cluster=220)
        img = b.build()
        return img, {
            "jpeg_a": len(jpeg_a), "jpeg_b": len(jpeg_b), "text": text,
            "orphan_offset": b.cluster_offset(orphan[0]), "orphan_size": len(make_png()),
        }

    def _check_legacy(self, fs_name: str, builder_cls, total_bytes: int, **kwargs):
        img, info = self._make_legacy(builder_cls, total_bytes, **kwargs)
        before = bytes(img)
        report = scan_image(img, label=f"{fs_name.lower()}-card.img")
        self.assertEqual(img, before)
        self.assertTrue(report["source"]["recognized_filesystem"])
        vol = report["source"]["volumes"][0]
        self.assertEqual(vol["filesystem"], fs_name)
        self.assertEqual(vol["label"], "LEGACY TEST")
        self.assertTrue(any(fs_name in n for n in report["notes"]))
        names = [it["name"] for it in report["items"]]
        self.assertNotIn("KEEP.JPG", names)
        self.assertIn("_MG_0001.JPG", names)
        self.assertIn("生日蛋糕_2026.jpg", names)
        self.assertIn("账本记录.txt", names)
        by_name = {it["name"]: it for it in report["items"]}

        a = by_name["_MG_0001.JPG"]
        self.assertEqual((a["origin"], a["status"], a["filesystem"]), ("directory", "intact", fs_name))
        self.assertEqual(a["size"], info["jpeg_a"])
        self.assertEqual(a["dir_path"], "/DCIM/100TEST")
        self.assertIn("首字符", " ".join(a["notes"]))
        b_item = by_name["生日蛋糕_2026.jpg"]
        self.assertEqual(b_item["size"], info["jpeg_b"])
        self.assertEqual(b_item["dir_path"], "/DCIM/100TEST")
        t = by_name["账本记录.txt"]
        self.assertIn("老式存储卡账本", t["text_preview"])
        self.assertTrue(any(fs_name in n for n in t["notes"]))
        orphans = [it for it in report["items"] if it["origin"] == "carved"]
        self.assertEqual(len(orphans), 1)
        self.assertEqual(orphans[0]["offset"], info["orphan_offset"])
        self.assertEqual(orphans[0]["size"], info["orphan_size"])
        return report

    def test_fat12_recovery(self):
        self._check_legacy("FAT12", Fat12Builder, 1536 * 1024)

    def test_fat16_recovery(self):
        self._check_legacy("FAT16", Fat16Builder, 16 * 1024 * 1024, sectors_per_cluster=4)

    def test_fat16_inside_mbr_partition(self):
        b = Fat16Builder(16 * 1024 * 1024, sectors_per_cluster=4, volume_label="PART FAT16")
        jpeg = make_jpeg(300, 220, seed=31)
        b.add_file(None, "IMG_7001.JPG", jpeg, deleted=True, start_cluster=80)
        vol = b.build()
        disk = wrap_mbr_partition(vol, partition_type=0x06, start_lba=2048)
        report = scan_image(disk, label="disk-fat16.img")
        self.assertTrue(report["source"]["recognized_filesystem"])
        self.assertEqual(report["source"]["volumes"][0]["filesystem"], "FAT16")
        self.assertEqual(report["source"]["volumes"][0]["base"], 2048 * 512)
        self.assertEqual(report["source"]["partitions"][0]["filesystem"], "FAT16")
        names = [it["name"] for it in report["items"]]
        self.assertIn("_MG_7001.JPG", names)

class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="salvage-export-test-"))
        cls.img, _ = make_fat_image()
        cls.img_path = cls.tmp / "card.img"
        cls.img_path.write_bytes(cls.img)
        cls.report = scan_image(str(cls.img_path), label="我的存储卡.img")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_safe_names(self):
        self.assertNotIn("/", _safe_name("../../etc/passwd", "x"))
        self.assertNotIn("\\", _safe_name("..\\..\\evil.jpg", "x"))
        self.assertEqual(_safe_name("", "fallback.bin"), "fallback.bin")
        self.assertEqual(_safe_name("...", "fallback.bin"), "fallback.bin")
        used = set()
        n1 = _unique("a.jpg", used)
        n2 = _unique("a.jpg", used)
        n3 = _unique("a.jpg", used)
        self.assertEqual([n1, n2, n3], ["a.jpg", "a_2.jpg", "a_3.jpg"])

    def test_select_and_lean(self):
        all_items = select_items(self.report, None)
        self.assertEqual(len(all_items), len(self.report["items"]))
        one = select_items(self.report, [self.report["items"][0]["id"]])
        self.assertEqual(len(one), 1)
        with self.assertRaises(ValueError):
            select_items(self.report, [])
        with self.assertRaises(ValueError):
            select_items(self.report, ["nope-9999"])
        lean = lean_report(self.report)
        self.assertTrue(all(it["preview"] is None for it in lean["items"]))
        self.assertIsNotNone(self.report["items"][0]["preview"])

    def test_zip_bundle_and_repair(self):
        zip_path = self.tmp / "bundle.zip"
        with ImageSource(path=str(self.img_path)) as src:
            manifest = build_recovery_zip(src, self.report, None, zip_path)
        self.assertTrue(zip_path.is_file())
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            self.assertIn("恢复清单.json", names)
            self.assertEqual(len(names), len(self.report["items"]) + 1)
            self.assertEqual(zf.testzip(), None)
            saved = json.loads(zf.read("恢复清单.json").decode("utf-8"))
            self.assertEqual(saved["tool"], "回捞 Salvage")
            self.assertEqual(saved["summary"]["selected"], len(self.report["items"]))
            self.assertEqual(saved["summary"]["repaired"], manifest["summary"]["repaired"])
            self.assertGreaterEqual(saved["summary"]["repaired"], 1)
            self.assertEqual(saved["summary"]["directory_entry"] + saved["summary"]["carved"], saved["summary"]["selected"])
            self.assertEqual(saved["summary"]["fragmented"], saved["summary"]["repaired"])
            self.assertEqual(sum(saved["summary"]["by_integrity"].values()), saved["summary"]["selected"])
            for entry in saved["items"]:
                self.assertEqual(len(entry["sha256"]), 64)
                self.assertIn(entry["recovery_method"], ("directory_entry", "carved"))
                self.assertIsInstance(entry["fragmented"], bool)
                self.assertIn(entry["integrity"], ("complete", "partial", "truncated"))
                data = zf.read(entry["saved_as"])
                self.assertEqual(len(data), entry["saved_bytes"])
            # 找到修复后的 JPEG，必须是完整可解码的新 JPEG
            repaired_entries = [e for e in saved["items"] if e["repaired"]]
            self.assertGreaterEqual(len(repaired_entries), 1)
            rep = repaired_entries[0]
            self.assertEqual((rep["recovery_method"], rep["fragmented"], rep["integrity"]), ("directory_entry", True, "truncated"))
            carved_entry = next(e for e in saved["items"] if e["recovery_method"] == "carved")
            self.assertEqual((carved_entry["fragmented"], carved_entry["integrity"]), (False, "complete"))
            data = zf.read(rep["saved_as"])
            self.assertTrue(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"))
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                self.assertEqual(im.size, (360, 270))
            # 只导出单个条目
            picked_id = self.report["items"][1]["id"]
            single_zip = self.tmp / "single.zip"
            with ImageSource(path=str(self.img_path)) as src:
                build_recovery_zip(src, self.report, [picked_id], single_zip)
            with zipfile.ZipFile(single_zip) as zf2:
                self.assertEqual(len(zf2.namelist()), 2)
                m2 = json.loads(zf2.read("恢复清单.json").decode("utf-8"))
                self.assertEqual([e["id"] for e in m2["items"]], [picked_id])

    def test_export_to_directory(self):
        dest = self.tmp / "恢复结果"
        with ImageSource(path=str(self.img_path)) as src:
            manifest = export_to_directory(src, self.report, None, dest)
        self.assertTrue((dest / "恢复清单.json").is_file())
        self.assertEqual(manifest["summary"]["selected"], len(self.report["items"]))
        self.assertEqual(manifest["summary"]["directory_entry"] + manifest["summary"]["carved"], len(manifest["items"]))
        for entry in manifest["items"]:
            self.assertTrue((dest / entry["saved_as"]).is_file(), entry["saved_as"])
            self.assertIn(entry["recovery_method"], ("directory_entry", "carved"))
            self.assertIsInstance(entry["fragmented"], bool)
            self.assertIn(entry["integrity"], ("complete", "partial", "truncated"))


class DemoImageTests(unittest.TestCase):
    def test_demo_scan_is_stable_and_complete(self):
        self.assertTrue(Path(DEMO_PATH).is_file(), "缺少演示镜像 salvage/demo.img")
        report = scan_image(str(DEMO_PATH), label="演示样本_被格式化的SD卡.img")
        summ = report["summary"]
        self.assertTrue(report["source"]["recognized_filesystem"])
        self.assertEqual(summ["total_items"], 11)
        self.assertEqual(summ["status"], {"intact": 10, "repaired": 1, "partial": 0, "fragment": 0})
        self.assertEqual(summ["by_kind"]["photo"], 8)
        self.assertEqual(summ["by_kind"]["video"], 1)
        self.assertEqual(summ["by_kind"]["document"], 2)
        self.assertEqual(summ["by_origin"], {"directory": 10, "carved": 1})
        self.assertEqual(summ["found_before_cap"], 11)
        items = report["items"]
        # 每张照片 / 视频封面 / PDF 首页 / 文本都应有对应预览
        photos = [it for it in items if it["kind"] == "photo"]
        self.assertEqual(len(photos), 8)
        for it in photos:
            self.assertIsNotNone(it["preview"], it["name"])
            self.assertTrue(it["preview"]["data"].startswith("data:image/jpeg;base64,"), it["name"])
            self.assertGreater(it["width"], 0)
            self.assertGreater(it["height"], 0)
        video = next(it for it in items if it["kind"] == "video")
        self.assertEqual(video["name"], "VID_0098.MP4")
        self.assertEqual((video["width"], video["height"]), (640, 360))
        self.assertAlmostEqual(video["duration"], 3.5, delta=0.2)
        self.assertIsNotNone(video["preview"], "演示视频应抽取首帧封面（需要 ffmpeg）")
        pdf = next(it for it in items if it["format"] == "PDF")
        self.assertEqual(pdf["name"], "房屋租赁合同_签字扫描件.pdf")
        self.assertEqual(pdf["pages"], 2)
        self.assertIsNotNone(pdf["preview"], "演示 PDF 应生成首页预览（需要 pymupdf）")
        text = next(it for it in items if it["ext"] == "txt")
        self.assertIn("菜市场", text["text_preview"])
        repaired = next(it for it in items if it["status"] == "repaired")
        self.assertEqual(repaired["name"], "IMG_2045.JPG")
        self.assertEqual(repaired["origin"], "directory")
        self.assertEqual(repaired["repair"], "jpeg_reencode")
        self.assertEqual((repaired["recovery_method"], repaired["fragmented"], repaired["integrity"]), ("directory_entry", True, "truncated"))
        self.assertGreater(repaired["original_size"], repaired["size"])
        self.assertIsNotNone(repaired["preview"])
        # 无目录项的孤儿照片
        carved = [it for it in items if it["origin"] == "carved"]
        self.assertEqual(len(carved), 1)
        self.assertTrue(carved[0]["name"].startswith("未命名照片"))
        self.assertEqual((carved[0]["recovery_method"], carved[0]["fragmented"], carved[0]["integrity"]), ("carved", False, "complete"))
        self.assertEqual((summ["named_items"], summ["unnamed_items"], summ["fragmented_items"]), (10, 1, 1))
        self.assertEqual(summ["by_integrity"], {"complete": 10, "partial": 0, "truncated": 1})
        # 残影图 72 格
        self.assertEqual(len(summ["map"]["bins"]), 72)
        self.assertEqual(sum(summ["map"]["states"].values()), 72)
        self.assertEqual(summ["map"]["states"]["found"], 11)
        # 源镜像只读、SHA-256 稳定
        self.assertEqual(report["source"]["bytes"], 41_943_040)
        self.assertEqual(len(report["source"]["sha256"]), 64)
        self.assertEqual(report["source"]["sha256_short"], report["source"]["sha256"][:12])


if __name__ == "__main__":
    unittest.main(verbosity=2)