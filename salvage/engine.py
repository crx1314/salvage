"""回捞 Salvage 扫描引擎：目录项恢复 + 原始签名雕刻 + 完整性校验。"""

from __future__ import annotations

import hashlib
import math
import time
from typing import Any

from . import __version__
from .carver import carve_free_regions, merge_intervals
from .exfat import ExfatVolume, parse_exfat_volume
from .fat import FatRecord, FatVolume, discover_volumes, parse_fat_volume
from .formats import (
    DOC_EXT, HEIC_AVIF_EXT, PNG_SIG, VIDEO_EXT, ext_of, image_preview_from_bytes,
    kind_for, mime_for, parse_jpeg, parse_mp4, parse_pdf, parse_png,
    pdf_preview_from_bytes, repair_jpeg_bytes, video_poster_from_bytes,
)
from .source import ImageSource, SourceError, WindowSource

MAX_ITEMS = 120
PREVIEW_ITEMS = 72
PREVIEW_MAX_BYTES = 48 * 1024 * 1024
TEXT_EXT = {"txt", "md", "csv", "json", "xml", "log"}
_STATUS_ORDER = {"intact": 0, "repaired": 1, "partial": 2, "fragment": 3}
_INTEGRITY_BY_STATUS = {"intact": "complete", "repaired": "truncated", "partial": "partial", "fragment": "partial"}
_KIND_ORDER = {"photo": 0, "video": 1, "document": 2, "audio": 3, "other": 4}
_KIND_LABEL = {"photo": "照片", "video": "视频", "document": "文档", "audio": "音频", "other": "其他"}
_MAP_BINS = 72


class SalvageError(ValueError):
    """扫描前的输入问题。"""


def _read_span(src: ImageSource, offset: int, length: int, cap: int = PREVIEW_MAX_BYTES) -> bytes | None:
    if length <= 0 or length > cap:
        return None
    data = src.read_at(offset, length)
    return data if len(data) == length else None


def _nonzero(data: bytes) -> bool:
    return any(data)


def _text_snippet(data: bytes, limit: int = 280) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", "replace")
    text = text.replace("\x00", "").strip()
    text = "\n".join(line.rstrip() for line in text.splitlines() if line.strip())
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _dir_item_from_record(
    src: ImageSource,
    vol: FatVolume | ExfatVolume,
    rec: FatRecord,
    live_clusters: set[int],
    skipped: dict[str, int],
) -> dict[str, Any] | None:
    fs_name = getattr(vol, "fs_type", "FAT32")
    cs = vol.cluster_size
    needed = max(1, math.ceil(rec.size / cs))
    # 损坏的目录项可能声称一个天文数字大小：遍历上限不超过卷的簇数。
    scan_limit = min(needed, max(1, vol.cluster_count))
    usable_clusters = 0
    for i in range(scan_limit):
        c = rec.first_cluster + i
        if c >= 2 + vol.cluster_count:
            break
        if c in live_clusters:
            break
        usable_clusters += 1
    if usable_clusters == 0:
        skipped["overwritten"] += 1
        return None
    usable = min(rec.size, usable_clusters * cs)
    offset = vol.cluster_offset(rec.first_cluster)
    usable = min(usable, max(0, src.size - offset))
    if usable < 8 or offset < 0:
        skipped["empty"] += 1
        return None
    conflict = usable_clusters < needed
    # 连续读到结尾 = 没有因为活跃簇 / 卷边界提前中断，且拿到目录项声称的全部字节。
    fragmented = bool(conflict or usable < rec.size)
    win = WindowSource(src, offset, usable)
    head = win.read_at(0, min(32, usable))
    if not _nonzero(win.read_at(0, min(usable, 4096))):
        skipped["empty"] += 1
        return None

    ext = ext_of(rec.name)
    guess_kind = kind_for(rec.name)
    notes: list[str] = []
    status = "intact"
    confidence = 84
    fmt = ext.upper() if ext else ""
    kind = guess_kind
    width = height = 0
    duration: float | None = None
    repair: str | None = None
    handled = False
    data_for_preview: bytes | None = None

    def bytes_all() -> bytes | None:
        nonlocal data_for_preview
        if data_for_preview is None:
            data_for_preview = _read_span(src, offset, usable)
        return data_for_preview

    try:
        if head.startswith(b"\xff\xd8\xff") or ext in ("jpg", "jpeg"):
            parsed = parse_jpeg(win, 0, usable, allow_truncated=True)
            if parsed:
                handled = True
                kind = "photo"
                fmt = "JPEG"
                width, height = parsed["width"], parsed["height"]
                if parsed["has_eoi"]:
                    status, confidence = "intact", 96
                    notes.append(
                        "目录项已删除，图片的数据簇还没有被覆盖。"
                        if not conflict
                        else "尾部簇被其他文件占用，但图片结束标记完好，原图完整。"
                    )
                else:
                    data = bytes_all()
                    if data is not None and repair_jpeg_bytes(data) is not None:
                        status, confidence, repair = "repaired", 72, "jpeg_reencode"
                        notes.append(
                            "文件尾部簇被其他文件覆盖，已保留可解码画面并重新封装。"
                            if conflict
                            else "缺少图片结尾标记，已保留可解码画面并重新封装。"
                        )
                    else:
                        status, confidence = ("partial" if conflict else "fragment"), 42
                        notes.append("后半段数据已损坏，暂时无法重建成可看的图片，只能保住原始片段。")
        elif head.startswith(PNG_SIG) or ext == "png":
            parsed = parse_png(win, 0, usable, allow_truncated=True)
            if parsed:
                handled = True
                kind = "photo"
                fmt = "PNG"
                width, height = parsed["width"], parsed["height"]
                if parsed["has_eoi"]:
                    status, confidence = "intact", 95
                    notes.append(
                        "目录项已删除，PNG 数据块完整、尚未被覆盖。"
                        if not conflict
                        else "尾部簇被占用，但 PNG 结束块完好，图像完整。"
                    )
                else:
                    data = bytes_all()
                    ok = data is not None and image_preview_from_bytes(data, max_side=320) is not None
                    status, confidence = ("repaired" if ok and conflict else "partial"), (62 if ok else 42)
                    notes.append("PNG 尾部被覆盖，已保留可解码部分。" if ok else "PNG 尾部被覆盖，无法完整解码。")
        elif head[4:8] == b"ftyp" or ext in VIDEO_EXT or ext in HEIC_AVIF_EXT:
            parsed = parse_mp4(win, 0, usable, allow_truncated=True)
            if parsed:
                handled = True
                kind = parsed["kind"]
                fmt = parsed["format"]
                width = int(parsed.get("width") or 0)
                height = int(parsed.get("height") or 0)
                duration = parsed.get("duration")
                if parsed["has_eoi"]:
                    status, confidence = "intact", (92 if kind == "video" else 88)
                    notes.append(
                        "目录项已删除，视频/图片容器与索引完整、尚未被覆盖。"
                        if not conflict
                        else "尾部簇被占用，但文件结构已经完整结束，文件可正常打开。"
                    )
                elif parsed.get("has_moov") or kind == "photo":
                    status, confidence = "partial", 55
                    notes.append(
                        "尾部被其他文件覆盖，视频索引和前半段还在，播放器可能只能播到损坏处。"
                        if kind == "video"
                        else "HEIF/AVIF 图片尾部受损，只能保住原始片段。"
                    )
                else:
                    status, confidence = "fragment", 36
                    notes.append("只找到容器外壳，缺少索引信息，无法预览或正常播放。")
        elif head.startswith(b"%PDF-") or ext == "pdf":
            parsed = parse_pdf(win, 0, usable, allow_truncated=True)
            if parsed:
                handled = True
                kind = "document"
                fmt = "PDF"
                if parsed["has_eoi"]:
                    status, confidence = "intact", 95
                    notes.append(
                        "目录项已删除，PDF 的文件尾交叉引用表仍在，文档完整。"
                        if not conflict
                        else "尾部簇被占用，但 PDF 已经完整结束，文档可用。"
                    )
                else:
                    status, confidence = "partial", 52
                    notes.append("PDF 缺少结尾交叉引用表，部分阅读器也许能打开前半段，但无法保证完整。")
        elif guess_kind == "photo":
            data = bytes_all()
            if data is not None and image_preview_from_bytes(data, max_side=320) is not None:
                handled = True
                kind = "photo"
                fmt = ext.upper() or "IMAGE"
                status, confidence = ("repaired" if conflict else "intact"), (68 if conflict else 86)
                notes.append("按目录项和图像解码恢复；原格式没有做逐块校验。")
            elif head.startswith(b"\xff\xd8"):
                handled = True
                kind = "photo"
                fmt = "JPEG"
                status, confidence = "fragment", 35
                notes.append("文件头像 JPEG，但结构损坏到无法生成预览。")
            else:
                # 扩展名声称是图片，但文件头已经不是可识别的图像数据（通常是被新文件覆盖）
                handled = True
                kind = "photo"
                fmt = ext.upper() or "IMAGE"
                status = "partial" if conflict else "fragment"
                confidence = 30
                notes.append("文件头已被覆盖或损坏，已不是可识别的图片数据；只能保留原始字节，无法预览。")
        elif guess_kind == "video":
            handled = True
            kind = "video"
            fmt = ext.upper() or "VIDEO"
            status, confidence = "fragment", 34
            notes.append("扩展名是视频，但没有找到可用的视频索引（moov）。")
        elif ext in ("docx", "xlsx", "pptx") or (head.startswith(b"PK\x03\x04") and guess_kind == "document"):
            handled = True
            kind = "document"
            fmt = ext.upper() if ext else "ZIP"
            status, confidence = ("intact" if not conflict else "partial"), (84 if not conflict else 56)
            notes.append(f"从 {fs_name} 目录项恢复；没有解析 Office 内部结构，建议打开确认。")
        elif ext in TEXT_EXT or (not ext and head and all(32 <= b < 127 or b in (9, 10, 13) for b in head[:16])):
            handled = True
            kind = "document"
            fmt = ext.upper() if ext else "TEXT"
            status, confidence = ("intact" if not conflict else "partial"), (88 if not conflict else 56)
            notes.append(f"从 {fs_name} 目录项恢复；纯文本内容可直接预览。")
        if not handled:
            # 扩展名声称是媒体文件、但内容解析失败：通常是被新数据覆盖或文件头损坏。
            # 这类数据不能当成“完好”推荐给用户，只能标成残片保留原始字节。
            if guess_kind == "photo":
                status, confidence = ("partial" if conflict else "fragment"), 30
                kind, fmt = "photo", fmt or (ext.upper() if ext else "IMAGE")
                notes.append("文件头已被覆盖或损坏，已不是可识别的图片数据；只能保留原始字节，无法预览。")
            elif guess_kind == "video":
                status, confidence = "fragment", 34
                kind, fmt = "video", fmt or (ext.upper() if ext else "VIDEO")
                notes.append("文件头或视频索引已被覆盖、损坏，无法解析，只能保留原始字节。")
            elif ext == "pdf":
                status, confidence = "fragment", 35
                kind, fmt = "document", "PDF"
                notes.append("PDF 文件头或交叉引用表已损坏，无法识别为可用文档，只能保留原始字节。")
            else:
                status, confidence = ("partial" if conflict else "intact"), (58 if conflict else 82)
                notes.append(f"从 {fs_name} 目录项恢复，没有内置结构校验；建议打开确认是否能正常使用。")
                kind = guess_kind
                fmt = fmt or (ext.upper() if ext else "FILE")
    except Exception:
        # 单个损坏文件不应中断整次扫描；解析抛异常时不能声称文件完好
        handled = False
        status, confidence = ("partial" if conflict else "fragment"), 40
        notes.append("解析该文件时结构异常，无法验证完整性，只保留原始数据供自行尝试。")

    if rec.lost_first_char:
        notes.append("原文件名首字符已丢失，已用 _ 代替。")
    if status == "intact" and not any("目录项" in n or "完整" in n or "尚未" in n for n in notes):
        notes.insert(0, "目录项已删除，数据簇尚未被覆盖。" if not conflict else "尾部簇被覆盖，只保住前面的数据。")

    return {
        "id": "", "name": rec.name, "ext": ext, "kind": kind, "mime": mime_for(rec.name, kind),
        "format": fmt, "origin": "directory", "status": status, "confidence": confidence,
        "recovery_method": "directory_entry", "fragmented": fragmented,
        "integrity": _INTEGRITY_BY_STATUS.get(status, "partial"),
        "original_size": rec.size, "size": usable, "offset": offset,
        "first_cluster": rec.first_cluster, "cluster_count": usable_clusters,
        "repair": repair, "repairable": repair is not None,
        "width": width, "height": height, "duration": duration, "pages": None,
        "preview": None, "text_preview": None, "notes": notes,
        "dir_path": rec.dir_path, "deleted_entry": True, "filesystem": fs_name,
    }


def _carved_item_from_candidate(
    src: ImageSource, cand: dict[str, Any], counters: dict[str, int]
) -> dict[str, Any] | None:
    kind = cand["kind"]
    fmt = cand["format"]
    start, end = cand["start"], cand["end"]
    length = end - start
    if length < 256:
        return None
    ext_map = {"JPEG": "jpg", "PNG": "png", "PDF": "pdf", "MP4": "mp4", "MOV": "mov", "HEIC": "heic", "AVIF": "avif", "HEIF": "heif"}
    ext = ext_map.get(fmt, "bin")
    base_kind = {"photo": "照片", "video": "视频", "document": "文档"}.get(kind, "残片")
    counters[base_kind] = counters.get(base_kind, 0) + 1
    name = f"未命名{base_kind}_{counters[base_kind]:02d}.{ext}"
    has_eoi = bool(cand.get("has_eoi", True))
    repair = None
    if fmt == "JPEG" and not has_eoi:
        status, confidence, repair = "repaired", 58, "jpeg_reencode"
        notes = ["没有目录项，靠 JPEG 签名从空闲空间里捞出来的；结尾缺失，已保留可解码画面并重新封装。"]
    elif not has_eoi:
        status, confidence = "fragment", 42
        notes = ["没有目录项，靠文件签名从空闲空间里捞出来的；文件结尾不完整。"]
    else:
        status, confidence = "intact", (82 if kind != "document" else 86)
        notes = ["没有目录项，靠文件签名从空闲空间里捞出来的；原文件名和路径已丢失。"]
    return {
        "id": "", "name": name, "ext": ext, "kind": kind, "mime": mime_for(name, kind),
        "format": fmt, "origin": "carved", "status": status, "confidence": confidence,
        "recovery_method": "carved", "fragmented": not has_eoi,
        "integrity": _INTEGRITY_BY_STATUS.get(status, "partial"),
        "original_size": length, "size": length, "offset": start,
        "first_cluster": None, "cluster_count": None,
        "repair": repair, "repairable": repair is not None,
        "width": int(cand.get("width") or 0), "height": int(cand.get("height") or 0),
        "duration": cand.get("duration"), "pages": None,
        "preview": None, "text_preview": None, "notes": notes,
        "dir_path": None, "deleted_entry": False, "filesystem": None,
    }


def _populate_preview(src: ImageSource, item: dict[str, Any]) -> None:
    fmt = item.get("format") or ""
    ext = item.get("ext") or ""
    kind = item.get("kind")
    offset, size = item["offset"], item["size"]
    if fmt in ("JPEG", "PNG") or (kind == "photo" and ext in ("gif", "webp", "bmp", "tif", "tiff", "jpg", "jpeg", "png")):
        data = _read_span(src, offset, size)
        if data is not None:
            item["preview"] = image_preview_from_bytes(data, max_side=640)
    elif fmt == "PDF":
        data = _read_span(src, offset, min(size, 28 * 1024 * 1024))
        if data is not None:
            preview, pages = pdf_preview_from_bytes(data, max_side=560)
            item["preview"] = preview
            if pages is not None:
                item["pages"] = pages
    elif kind == "video":
        data = _read_span(src, offset, min(size, 24 * 1024 * 1024))
        if data is not None:
            poster = video_poster_from_bytes(data, max_width=640)
            if poster is not None:
                item["preview"] = poster
    elif ext in TEXT_EXT or fmt == "TEXT":
        data = _read_span(src, offset, min(size, 4096))
        if data is not None:
            snippet = _text_snippet(data)
            if snippet:
                item["text_preview"] = snippet
    elif ext in ("gif", "webp", "bmp", "tif", "tiff"):
        data = _read_span(src, offset, size)
        if data is not None:
            item["preview"] = image_preview_from_bytes(data, max_side=640)


def _coerce_source(source: ImageSource | bytes | bytearray | str, label: str | None) -> tuple[ImageSource, bool]:
    if isinstance(source, ImageSource):
        return source, False
    if isinstance(source, (bytes, bytearray)):
        return ImageSource(data=bytes(source)), False
    if isinstance(source, str):
        if not label:
            import os
            label = os.path.basename(source) or source
        return ImageSource(path=source), False
    raise SalvageError("不支持的镜像输入类型")


def scan_image(
    source: ImageSource | bytes | bytearray | str,
    *,
    label: str | None = None,
    max_items: int = MAX_ITEMS,
    preview_items: int = PREVIEW_ITEMS,
    sha256: str | None = None,
) -> dict[str, Any]:
    """扫描一份镜像，返回完整报告。

    ``source`` 可以是文件路径、字节或已打开的 ImageSource。整个过程只读取源数据。
    """
    started = time.perf_counter()
    try:
        src, borrowed = _coerce_source(source, label)
    except SourceError as exc:
        raise SalvageError(str(exc)) from exc
    try:
        if src.size == 0:
            raise SalvageError("镜像是空的，没有可扫描的数据。")
        report_label = (label or "磁盘镜像").strip() or "磁盘镜像"
        digest = sha256 or src.sha256()
        volumes, partitions, notes = discover_volumes(src)

        fat_records: list[tuple[FatVolume | ExfatVolume, FatRecord, set[int]]] = []
        live_ranges: list[tuple[int, int]] = []
        total_dirs = 0
        total_live_files = 0
        for vol in volumes:
            part = parse_exfat_volume(src, vol) if isinstance(vol, ExfatVolume) else parse_fat_volume(src, vol)
            total_dirs += part.dirs_scanned
            total_live_files += part.live_files
            live_ranges.extend(part.live_ranges)
            for rec in part.records:
                fat_records.append((vol, rec, part.live_clusters))

        skipped = {"overwritten": 0, "empty": 0}
        items: list[dict[str, Any]] = []
        occupied: list[tuple[int, int]] = list(live_ranges)
        found_spans: list[tuple[int, int]] = []
        for vol, rec, live_clusters in fat_records:
            item = _dir_item_from_record(src, vol, rec, live_clusters, skipped)
            if item is None:
                continue
            items.append(item)
            span = (item["offset"], min(src.size, item["offset"] + item["size"]))
            found_spans.append(span)
            occupied.append(span)

        carved = carve_free_regions(src, occupied)
        counters: dict[str, int] = {}
        for cand in carved:
            item = _carved_item_from_candidate(src, cand, counters)
            if item is not None:
                items.append(item)
                found_spans.append((item["offset"], min(src.size, item["offset"] + item["size"])))

        found_before_cap = len(items)
        items.sort(
            key=lambda it: (
                _STATUS_ORDER.get(it["status"], 9), _KIND_ORDER.get(it["kind"], 9),
                0 if it["origin"] == "directory" else 1, -it["confidence"], it["offset"],
            )
        )
        if len(items) > max_items:
            items = items[:max_items]
            notes.append(f"候选多于 {max_items} 项，报告只保留最完整的 {max_items} 项。")

        # 按排序结果生成稳定 ID，再生成预览（后 10 张左右的预览不生成以控制体积）
        by_origin: dict[str, int] = {"directory": 0, "carved": 0}
        for idx, item in enumerate(items):
            by_origin[item["origin"]] += 1
            prefix = "fat" if item["origin"] == "directory" else "carved"
            item["id"] = f"{prefix}-{by_origin[item['origin']]:04d}"
            if idx < preview_items:
                _populate_preview(src, item)

        status_count = {"intact": 0, "repaired": 0, "partial": 0, "fragment": 0}
        kind_count = {"photo": 0, "video": 0, "document": 0, "audio": 0, "other": 0}
        integrity_count = {"complete": 0, "partial": 0, "truncated": 0}
        fragmented_count = 0
        total_bytes = 0
        for item in items:
            status_count[item["status"]] = status_count.get(item["status"], 0) + 1
            kind_count[item["kind"]] = kind_count.get(item["kind"], 0) + 1
            integrity_count[item["integrity"]] = integrity_count.get(item["integrity"], 0) + 1
            if item["fragmented"]:
                fragmented_count += 1
            total_bytes += item["size"]
        dir_count = sum(1 for it in items if it["origin"] == "directory")
        carved_count = sum(1 for it in items if it["origin"] == "carved")

        if skipped["overwritten"]:
            notes.append(f"{skipped['overwritten']} 个已删除文件的起始簇被其他文件占用，数据无法找回。")
        if skipped["empty"]:
            notes.append(f"{skipped['empty']} 个目录项指向的簇已经全是空数据，已跳过。")
        if volumes:
            notes.append(f"扫描了 {total_dirs} 个目录、{total_live_files} 个现存文件；目录项恢复 {dir_count} 项，原始雕刻 {carved_count} 项。")
        elif carved_count:
            notes.append(f"没有可用目录结构，纯靠原始签名雕刻捞出 {carved_count} 项。")
        if not items:
            notes.append("没有找到可恢复的完整文件或可修复残片；如果这是存储卡，请停止继续写入并尝试换用原始镜像。")

        # 残影分布图：found > live > free
        merged_found = merge_intervals(found_spans, src.size)
        merged_live = merge_intervals(live_ranges, src.size)
        bins: list[str] = []
        for i in range(_MAP_BINS):
            a = src.size * i / _MAP_BINS
            b = src.size * (i + 1) / _MAP_BINS
            state = "free"
            if any(x < b and y > a for x, y in merged_live):
                state = "live"
            if any(x < b and y > a for x, y in merged_found):
                state = "found"
            bins.append(state)

        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        report = {
            "engine": "salvage",
            "version": __version__,
            "source": {
                "label": report_label, "bytes": src.size, "sha256": digest,
                "sha256_short": digest[:12], "volumes": [v.report_info() for v in volumes],
                "partitions": [
                    {"offset": p["start"], "bytes": p["size"], "scheme": p["scheme"],
                     "type": p.get("type", ""), "filesystem": p.get("filesystem", ""),
                     "fat32": bool(p.get("fat32"))}
                    for p in partitions[:12]
                ],
                "recognized_filesystem": bool(volumes),
            },
            "summary": {
                "total_items": len(items), "total_bytes": total_bytes,
                "status": status_count, "by_kind": kind_count,
                "by_origin": {"directory": dir_count, "carved": carved_count},
                "by_integrity": integrity_count,
                "fragmented_items": fragmented_count,
                "named_items": dir_count,
                "unnamed_items": carved_count,
                "found_before_cap": found_before_cap,
                "confidence_avg": round(sum(it["confidence"] for it in items) / len(items), 1) if items else 0,
                "scanned_ms": elapsed_ms,
                "map": {"bins": bins, "states": {"found": len([x for x in bins if x == "found"]),
                                                  "live": len([x for x in bins if x == "live"]),
                                                  "free": len([x for x in bins if x == "free"])}},
                "stats": {
                    "dirs_scanned": total_dirs, "live_files": total_live_files,
                    "deleted_records": len(fat_records),
                    "skipped_overwritten": skipped["overwritten"], "skipped_empty": skipped["empty"],
                    "carved_candidates": len(carved),
                },
            },
            "items": items,
            "notes": notes,
        }
        return report
    except SourceError as exc:
        raise SalvageError(str(exc)) from exc
    finally:
        if not borrowed:
            src.close()


def stream_sha256(src: ImageSource) -> str:
    return src.sha256()


if __name__ == "__main__":  # pragma: no cover
    import json
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "salvage/demo.img"
    rep = scan_image(path)
    print(json.dumps(rep["summary"], ensure_ascii=False, indent=2))