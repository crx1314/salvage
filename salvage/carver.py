"""原始签名雕刻：在已分配区之外寻找 JPEG / PNG / MP4 / HEIC / PDF 残片。"""

from __future__ import annotations

from typing import Any

from .formats import (
    MAX_JPEG_BYTES, MAX_MP4_BYTES, MAX_PDF_BYTES, MAX_PNG_BYTES, PNG_SIG,
    image_preview_from_bytes, parse_jpeg, parse_mp4, parse_pdf, parse_png,
)

STEP = 1024 * 1024
OVERLAP = 64
TRUNCATED_JPEG_CAP = 12 * 1024 * 1024


def merge_intervals(intervals: list[tuple[int, int]], total: int) -> list[tuple[int, int]]:
    cleaned = []
    for a, b in intervals:
        a = max(0, int(a)); b = min(total, int(b))
        if b > a:
            cleaned.append((a, b))
    cleaned.sort()
    merged: list[tuple[int, int]] = []
    for a, b in cleaned:
        if merged and a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


def free_intervals(occupied: list[tuple[int, int]], total: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    cursor = 0
    for a, b in merge_intervals(occupied, total):
        if a > cursor:
            out.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < total:
        out.append((cursor, total))
    return out


def _earliest_signature(buf: bytes, limit: int) -> tuple[int | None, str | None]:
    best_rel: int | None = None
    best_kind: str | None = None
    patterns: list[tuple[bytes, str, int]] = [
        (b"\xff\xd8\xff", "jpeg", 0),
        (PNG_SIG, "png", 0),
        (b"%PDF-", "pdf", 0),
        (b"ftyp", "mp4", -4),
    ]
    for pat, kind, shift in patterns:
        start_at = 0
        while True:
            idx = buf.find(pat, start_at)
            if idx < 0:
                break
            rel = idx + shift
            if rel >= limit:
                break
            if rel < 0:
                start_at = idx + 1
                continue
            if kind == "mp4":
                # 起始 4 字节是 box size 的高位，必须是合理的正整数
                if rel + 8 > len(buf):
                    break
                size = int.from_bytes(buf[rel : rel + 4], "big")
                if size not in (0, 1) and not (16 <= size <= 4096):
                    start_at = idx + 1
                    continue
                if buf[rel + 4 : rel + 8] != b"ftyp":
                    start_at = idx + 1
                    continue
            if best_rel is None or rel < best_rel:
                best_rel, best_kind = rel, kind
            break
    return best_rel, best_kind


def _next_signature_start(src, start: int, end: int) -> int | None:
    pos = start
    while pos < end:
        buf = src.read_at(pos, min(STEP + OVERLAP, end - pos))
        if not buf:
            return None
        limit = min(len(buf), STEP)
        rel, _ = _earliest_signature(buf, limit)
        if rel is not None:
            return pos + rel
        if len(buf) <= STEP:
            return None
        pos += STEP
    return None


def _find_zero_run(src, start: int, end: int, run: int = 256) -> int | None:
    pos = start
    zeros = b"\x00" * run
    while pos < end:
        buf = src.read_at(pos, min(STEP + run, end - pos))
        if not buf:
            return None
        limit = len(buf) if pos + len(buf) >= end else len(buf) - run + 1
        if limit > 0:
            idx = buf.find(zeros, 0, limit + run - 1)
            if idx >= 0:
                return min(end, pos + idx)
        if len(buf) <= STEP:
            return None
        pos += STEP
    return None


def _read_prefix_for_preview(src, start: int, end: int, limit: int = 40 * 1024 * 1024) -> bytes | None:
    length = end - start
    if length <= 0 or length > limit:
        return None
    data = src.read_at(start, length)
    return data if len(data) == length else None


def _valid_jpeg(src, start: int, end: int) -> bool:
    data = _read_prefix_for_preview(src, start, end, 40 * 1024 * 1024)
    if data is None:
        # 超大 JPEG 跳过预览校验，仍接受结构解析结果
        return True
    return image_preview_from_bytes(data, max_side=320) is not None


def carve_free_regions(src, occupied: list[tuple[int, int]], *, max_candidates: int = 400) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for region_start, region_end in free_intervals(occupied, src.size):
        pos = region_start
        while pos < region_end and len(found) < max_candidates:
            buf = src.read_at(pos, min(STEP + OVERLAP, region_end - pos))
            if not buf:
                break
            limit = min(len(buf), STEP)
            rel, kind = _earliest_signature(buf, limit)
            if rel is None:
                if len(buf) <= STEP:
                    break
                pos += STEP
                continue
            start = pos + rel
            accepted = _try_carve_at(src, start, region_end, kind)
            if accepted is not None:
                found.append(accepted)
                end = accepted["end"]
                if end <= start:
                    pos = start + 2
                else:
                    pos = end
            else:
                pos = start + (4 if kind == "mp4" else 3)
    return found


def _try_carve_at(src, start: int, region_end: int, kind: str) -> dict[str, Any] | None:
    if kind == "jpeg":
        upper = min(region_end, start + MAX_JPEG_BYTES)
        parsed = parse_jpeg(src, start, limit=upper, allow_truncated=False)
        if parsed is not None:
            end = parsed["end"]
            if end - start < 256:
                return None
            if not _valid_jpeg(src, start, end):
                return None
            return {"kind": "photo", "format": "JPEG", "start": start, "end": end,
                    "width": parsed["width"], "height": parsed["height"], "has_eoi": True}
        # 没有 EOI：把范围收束到下一个已知签名或长零段，尝试按残缺 JPEG 修复
        cap = min(region_end, start + TRUNCATED_JPEG_CAP)
        next_sig = _next_signature_start(src, start + 3, cap)
        bound = next_sig if next_sig is not None else cap
        zero_cut = _find_zero_run(src, start + 2048, bound)
        if zero_cut is not None:
            bound = zero_cut
        if bound - start < 512 or bound <= start:
            return None
        parsed = parse_jpeg(src, start, limit=bound, allow_truncated=True)
        if parsed is None or parsed["has_eoi"]:
            return None
        data = _read_prefix_for_preview(src, start, bound, 40 * 1024 * 1024)
        if data is None or image_preview_from_bytes(data, max_side=320) is None:
            return None
        return {"kind": "photo", "format": "JPEG", "start": start, "end": bound,
                "width": parsed["width"], "height": parsed["height"], "has_eoi": False}
    if kind == "png":
        upper = min(region_end, start + MAX_PNG_BYTES)
        parsed = parse_png(src, start, limit=upper, allow_truncated=False)
        if parsed is None or not parsed["has_eoi"] or parsed["end"] - start < 256:
            return None
        length = parsed["end"] - start
        if length <= 40 * 1024 * 1024:
            data = _read_prefix_for_preview(src, start, parsed["end"], 40 * 1024 * 1024)
            if data is None or image_preview_from_bytes(data, max_side=320) is None:
                return None
        return {"kind": "photo", "format": "PNG", "start": start, "end": parsed["end"],
                "width": parsed["width"], "height": parsed["height"], "has_eoi": True}
    if kind == "pdf":
        upper = min(region_end, start + MAX_PDF_BYTES)
        parsed = parse_pdf(src, start, limit=upper, allow_truncated=False)
        if parsed is not None and parsed["has_eoi"]:
            return {"kind": "document", "format": "PDF", "start": start, "end": parsed["end"],
                    "width": 0, "height": 0, "has_eoi": True}
        cap = min(region_end, start + 24 * 1024 * 1024)
        next_sig = _next_signature_start(src, start + 8, cap)
        if next_sig is not None and next_sig - start < 512:
            return None
        parsed = parse_pdf(src, start, limit=cap if next_sig is None else next_sig, allow_truncated=True)
        if parsed is None or parsed["size"] < 256:
            return None
        return {"kind": "document", "format": "PDF", "start": start, "end": parsed["end"],
                "width": 0, "height": 0, "has_eoi": bool(parsed["has_eoi"])}
    if kind == "mp4":
        if start < 0:
            return None
        upper = min(region_end, start + MAX_MP4_BYTES)
        parsed = parse_mp4(src, start, limit=upper, allow_truncated=False)
        if parsed is None or not parsed.get("has_eoi"):
            return None
        length = parsed["size"]
        if length < 256:
            return None
        return {
            "kind": parsed["kind"], "format": parsed["format"], "start": start,
            "end": parsed["end"], "width": parsed.get("width", 0) or 0,
            "height": parsed.get("height", 0) or 0, "has_eoi": True,
            "duration": parsed.get("duration"), "boxes": parsed.get("boxes", []),
        }
    return None