"""常见媒体格式的结构化识别、校验与预览生成。

这里不靠“看见几个魔数”就下结论：JPEG 会按段解析到 SOS/EOI，PNG 会走完 chunk 到 IEND，
MP4/MOV 会验证 box 链与 moov/mdat，PDF 会检查文件头与 %%EOF。
"""

from __future__ import annotations

import base64
import io
import os
import re
import shutil
import struct
import subprocess
from typing import Any

from PIL import Image, ImageFile, ImageOps

try:  # 可选依赖：有 PyMuPDF 时给 PDF 生成首页预览
    import pymupdf as _fitz
except Exception:  # pragma: no cover - 取决于运行环境
    try:
        import fitz as _fitz  # type: ignore
    except Exception:
        _fitz = None

ImageFile.LOAD_TRUNCATED_IMAGES = True
Image.MAX_IMAGE_PIXELS = 80_000_000

MAX_JPEG_BYTES = 80 * 1024 * 1024
MAX_PNG_BYTES = 80 * 1024 * 1024
MAX_MP4_BYTES = 1536 * 1024 * 1024
MAX_PDF_BYTES = 120 * 1024 * 1024

PHOTO_EXT = {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "avif", "bmp", "tif", "tiff"}
VIDEO_EXT = {"mp4", "mov", "m4v", "3gp", "3g2", "webm", "mkv", "avi", "mts", "m2ts"}
DOC_EXT = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "csv", "rtf", "json", "xml"}
HEIC_AVIF_EXT = {"heic", "heif", "avif"}
AUDIO_EXT = {"mp3", "wav", "m4a", "aac", "flac", "ogg"}

MIME = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
    "webp": "image/webp", "heic": "image/heic", "heif": "image/heif", "avif": "image/avif",
    "bmp": "image/bmp", "tif": "image/tiff", "tiff": "image/tiff",
    "mp4": "video/mp4", "mov": "video/quicktime", "m4v": "video/x-m4v", "3gp": "video/3gpp",
    "webm": "video/webm", "mkv": "video/x-matroska", "avi": "video/x-msvideo",
    "pdf": "application/pdf", "txt": "text/plain", "md": "text/markdown", "csv": "text/csv",
    "doc": "application/msword", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint", "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "zip": "application/zip", "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4",
}

_SAFE_EXT = re.compile(r"[a-z0-9]{1,5}")


def ext_of(name: str) -> str:
    base = os.path.basename(name).strip()
    if "." not in base:
        return ""
    ext = base.rsplit(".", 1)[1].lower()
    return ext if _SAFE_EXT.fullmatch(ext) else ""


def kind_for(name: str | None, sniffed: str | None = None) -> str:
    if sniffed in ("photo", "video", "document", "audio"):
        return sniffed
    ext = ext_of(name or "")
    if ext in PHOTO_EXT:
        return "photo"
    if ext in VIDEO_EXT:
        return "video"
    if ext in DOC_EXT:
        return "document"
    if ext in AUDIO_EXT:
        return "audio"
    return "other"


def mime_for(name: str | None, kind: str | None = None) -> str:
    ext = ext_of(name or "")
    if ext in MIME:
        return MIME[ext]
    return {"photo": "image/jpeg", "video": "video/mp4", "document": "application/octet-stream"}.get(
        kind or "", "application/octet-stream"
    )


# ---------------------------------------------------------------------------
# 读取辅助
# ---------------------------------------------------------------------------
def _u16be(data: bytes, off: int) -> int:
    return struct.unpack_from(">H", data, off)[0]


def _u32be(data: bytes, off: int) -> int:
    return struct.unpack_from(">I", data, off)[0]


def _find_all(haystack: bytes, needle: bytes, start: int = 0) -> list[int]:
    out: list[int] = []
    pos = start
    while True:
        idx = haystack.find(needle, pos)
        if idx < 0:
            return out
        out.append(idx)
        pos = idx + 1


# ---------------------------------------------------------------------------
# JPEG
# ---------------------------------------------------------------------------
_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
_STANDALONE = {0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8}


def _find_eoi(src, start: int, limit: int) -> int | None:
    pos = start
    chunk = 512 * 1024
    while pos < limit:
        buf = src.read_at(pos, min(chunk, limit - pos))
        if not buf:
            return None
        idx = buf.find(b"\xff\xd9")
        if idx >= 0:
            return pos + idx
        if len(buf) <= 1:
            return None
        pos += len(buf) - 1
    return None


def parse_jpeg(src, start: int = 0, limit: int | None = None, *, allow_truncated: bool = True) -> dict[str, Any] | None:
    """按 JPEG marker 结构解析到 EOI。src 是支持 read_at 的 ImageSource。"""
    limit = src.size if limit is None else min(limit, src.size)
    if start + 4 > limit:
        return None
    head = src.read_at(start, 4)
    if not head.startswith(b"\xff\xd8\xff"):
        return None
    pos = start + 2
    dims: tuple[int, int] | None = None
    has_sos = False
    while pos < limit:
        b = src.read_at(pos, 1)
        if not b:
            break
        if b != b"\xff":
            return None
        pos += 1
        marker = 0
        while pos < limit:
            m = src.read_at(pos, 1)
            if not m:
                return None
            pos += 1
            if m != b"\xff":
                marker = m[0]
                break
        if not marker:
            break
        if marker == 0xD9:
            break
        if marker in _STANDALONE:
            continue
        if pos + 2 > limit:
            break
        seg_len = _u16be(src.read_at(pos, 2), 0)
        if seg_len < 2 or pos + seg_len > limit:
            break
        if marker in _SOF_MARKERS and seg_len >= 7:
            payload = src.read_at(pos + 2, min(seg_len - 2, 16))
            if len(payload) >= 5:
                height = _u16be(payload, 1)
                width = _u16be(payload, 3)
                if 0 < width <= 20000 and 0 < height <= 20000 and width * height <= 100_000_000:
                    dims = (width, height)
        if marker == 0xDA:
            has_sos = True
            entropy_start = pos + seg_len
            eoi = _find_eoi(src, entropy_start, limit)
            if eoi is not None:
                if dims is None:
                    return None
                size = eoi + 2 - start
                if size > MAX_JPEG_BYTES:
                    return None
                return {
                    "format": "JPEG", "kind": "photo", "width": dims[0], "height": dims[1],
                    "end": eoi + 2, "has_eoi": True, "size": size,
                }
            # 没找到 EOI：可以是被覆盖/截断，也可能是误命中
            if allow_truncated and dims is not None:
                size = limit - start
                if size > MAX_JPEG_BYTES:
                    return None
                return {
                    "format": "JPEG", "kind": "photo", "width": dims[0], "height": dims[1],
                    "end": limit, "has_eoi": False, "size": size,
                }
            return None
        pos += seg_len
    # 没有 SOS 的 JPEG：EXIF 缩略图或坏文件
    if has_sos:
        return None
    if allow_truncated and dims is not None:
        size = limit - start
        if size <= MAX_JPEG_BYTES:
            return {
                "format": "JPEG", "kind": "photo", "width": dims[0], "height": dims[1],
                "end": limit, "has_eoi": False, "size": size,
            }
    return None


# ---------------------------------------------------------------------------
# PNG
# ---------------------------------------------------------------------------
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def parse_png(src, start: int = 0, limit: int | None = None, *, allow_truncated: bool = True) -> dict[str, Any] | None:
    limit = src.size if limit is None else min(limit, src.size)
    if start + 8 > limit or src.read_at(start, 8) != PNG_SIG:
        return None
    pos = start + 8
    dims: tuple[int, int] | None = None
    seen_iend = False
    first = True
    while pos + 12 <= limit:
        header = src.read_at(pos, 8)
        length = _u32be(header, 0)
        ctype = header[4:8]
        if length > MAX_PNG_BYTES or pos + 12 + length > limit:
            break
        if first and ctype != b"IHDR":
            return None
        first = False
        if ctype == b"IHDR" and length >= 13:
            payload = src.read_at(pos + 8, 8)
            width, height = struct.unpack(">II", payload)
            if not (0 < width <= 20000 and 0 < height <= 20000 and width * height <= 100_000_000):
                return None
            dims = (width, height)
        pos += 12 + length
        if ctype == b"IEND":
            seen_iend = True
            break
    if dims is None:
        return None
    if seen_iend:
        size = pos - start
        if size > MAX_PNG_BYTES:
            return None
        return {"format": "PNG", "kind": "photo", "width": dims[0], "height": dims[1],
                "end": pos, "has_eoi": True, "size": size}
    if allow_truncated:
        size = limit - start
        if size <= MAX_PNG_BYTES:
            return {"format": "PNG", "kind": "photo", "width": dims[0], "height": dims[1],
                    "end": limit, "has_eoi": False, "size": size}
    return None


# ---------------------------------------------------------------------------
# ISO BMFF：MP4 / MOV / HEIC
# ---------------------------------------------------------------------------
IMAGE_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis", b"heim", b"heis"}
VIDEO_BRANDS = {
    b"qt  ", b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"mp71",
    b"M4V ", b"M4A ", b"M4P ", b"avc1", b"dash", b"msnv", b"3gp4", b"3gp5", b"3gp6", b"3gp7",
    b"3g2a", b"3g2b", b"mmp4", b"f4v ",
}


def _box_header(data: bytes, pos: int) -> tuple[int, bytes, int] | None:
    if pos + 8 > len(data):
        return None
    size = _u32be(data, pos)
    typ = data[pos + 4 : pos + 8]
    header = 8
    if size == 1:
        if pos + 16 > len(data):
            return None
        size = struct.unpack_from(">Q", data, pos + 8)[0]
        header = 16
    elif size == 0:
        size = len(data) - pos
    if any(c < 0x20 or c > 0x7E for c in typ):
        return None
    if size < header:
        return None
    return int(size), typ, header


def _iter_boxes(data: bytes, start: int = 0, end: int | None = None):
    end = len(data) if end is None else min(end, len(data))
    pos = start
    guard = 0
    while pos + 8 <= end and guard < 512:
        guard += 1
        parsed = _box_header(data, pos)
        if not parsed:
            return
        size, typ, header = parsed
        if pos + size > end:
            yield typ, pos + header, pos + size, False
            return
        yield typ, pos + header, pos + size, True
        pos += size
        if size == 0:
            return


def _parse_moov(moov: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {}
    # 传进来的通常是完整的 moov box；先剥掉外层 box 头
    first = _box_header(moov, 0)
    if first and first[1] == b"moov" and first[0] <= len(moov):
        moov = moov[first[2] : first[0]]
    # 递归查找 mvhd / tkhd
    stack = [(moov, 0)]
    while stack:
        data, depth = stack.pop()
        if depth > 5:
            continue
        for typ, payload_start, box_end, complete in _iter_boxes(data):
            if not complete:
                continue
            payload = data[payload_start:box_end]
            if typ == b"mvhd" and len(payload) >= 20:
                version = payload[0]
                if version == 1 and len(payload) >= 32:
                    timescale = _u32be(payload, 20)
                    duration = struct.unpack_from(">Q", payload, 24)[0]
                else:
                    timescale = _u32be(payload, 12)
                    duration = _u32be(payload, 16)
                if timescale > 0:
                    out["duration"] = round(duration / timescale, 2)
                    out["timescale"] = timescale
            elif typ == b"tkhd" and len(payload) >= 84:
                version = payload[0]
                off = 88 if version == 1 else 76
                if len(payload) >= off + 8:
                    w = _u32be(payload, off) >> 16
                    h = _u32be(payload, off + 4) >> 16
                    if w > 0 and h > 0 and w < 20000 and h < 20000:
                        out.setdefault("width", w)
                        out.setdefault("height", h)
            elif typ in (b"trak", b"mdia", b"udta", b"meta") and depth < 5:
                # meta 是 full box，跳过 4 字节 version/flags
                stack.append((payload[4:] if typ == b"meta" and len(payload) > 8 else payload, depth + 1))
    return out


def _parse_heic_dims(moov: bytes) -> tuple[int, int] | None:
    for idx in _find_all(moov, b"ispe"):
        if idx + 16 <= len(moov):
            w, h = struct.unpack_from(">II", moov, idx + 8)
            if 0 < w <= 20000 and 0 < h <= 20000:
                return int(w), int(h)
    return None


def parse_mp4(src, start: int = 0, limit: int | None = None, *, allow_truncated: bool = True) -> dict[str, Any] | None:
    limit = src.size if limit is None else min(limit, src.size)
    if start + 16 > limit:
        return None
    head = src.read_at(start, 16)
    size32 = _u32be(head, 0)
    if head[4:8] != b"ftyp":
        return None
    header = 8
    ftyp_size = size32
    if size32 == 1:
        ftyp_size = struct.unpack_from(">Q", head, 8)[0]
        header = 16
    if ftyp_size < header + 8 or ftyp_size > 4096 or start + ftyp_size > limit:
        return None
    payload = src.read_at(start + header, min(ftyp_size - header, 256))
    brand = payload[0:4]
    compat = [payload[i : i + 4] for i in range(8, len(payload) - 3, 4)] if len(payload) > 8 else []
    brands = {brand, *compat}
    if brands & IMAGE_BRANDS:
        kind = "photo"
        fmt = "HEIC" if (brands & {b"heic", b"heix", b"hevc", b"hevx"}) else "AVIF" if b"avif" in brands else "HEIF"
    else:
        kind = "video"
        fmt = "MOV" if brand == b"qt  " else "MP4"
    moov_data = b""
    meta_data = b""
    boxes: list[str] = []
    pos = start
    last_good = start
    moov_found = False
    meta_found = False
    mdat_complete = False
    moof_found = False
    mdat_present = False
    guard = 0
    while pos + 8 <= limit and guard < 512:
        guard += 1
        hdr = src.read_at(pos, min(16, limit - pos))
        size = _u32be(hdr, 0)
        typ = hdr[4:8]
        bheader = 8
        if size == 1:
            if len(hdr) < 16:
                break
            size = struct.unpack_from(">Q", hdr, 8)[0]
            bheader = 16
        elif size == 0:
            size = limit - pos
        if any(c < 0x20 or c > 0x7E for c in typ) or size < bheader or size > MAX_MP4_BYTES:
            break
        if typ not in (b"ftyp", b"free", b"skip", b"wide", b"mdat", b"moov", b"moof", b"meta", b"uuid", b"pdin", b"styp", b"sidx", b"mfra"):
            # 未知但合法的 box 可以跳过，只要边界合理；越界则视为截断/下一文件
            if pos + size > limit:
                break
        if pos + size > limit:
            # 支持完整 moov 在前、mdat 被截断的视频：保留可播放前缀
            if typ == b"mdat" and moov_found and allow_truncated:
                mdat_present = True
                last_good = limit
                boxes.append("mdat(partial)")
            break
        boxes.append(typ.decode("latin1"))
        if typ == b"moov":
            moov_found = True
            if size <= 32 * 1024 * 1024:
                moov_data = src.read_at(pos, size)
        elif typ == b"meta":
            meta_found = True
            if size <= 16 * 1024 * 1024:
                meta_data = src.read_at(pos, size)
        elif typ == b"moof":
            moof_found = True
        elif typ == b"mdat":
            mdat_present = True
            mdat_complete = True
        last_good = pos + size
        pos += size
    if kind == "video":
        if not moov_found:
            if not (mdat_present and allow_truncated):
                return None
        if not mdat_present and not moof_found:
            return None
    else:
        if not meta_found:
            return None
    end = last_good
    if end <= start + ftyp_size:
        return None
    size = end - start
    if size > MAX_MP4_BYTES:
        return None
    meta: dict[str, Any] = {"brand": brand.decode("latin1").strip()}
    if moov_data:
        parsed = _parse_moov(moov_data)
        meta.update(parsed)
    if kind == "photo":
        dims = _parse_heic_dims(meta_data or moov_data)
        if dims:
            meta["width"], meta["height"] = dims
        complete = meta_found and all(not b.endswith("(partial)") for b in boxes)
    else:
        complete = moov_found and (mdat_complete or moof_found) and all(
            not b.endswith("(partial)") for b in boxes
        )
    return {
        "format": fmt, "kind": kind, "width": int(meta.get("width", 0) or 0),
        "height": int(meta.get("height", 0) or 0), "duration": meta.get("duration"),
        "end": end, "has_eoi": bool(complete), "size": size, "boxes": boxes,
        "has_moov": moov_found, "has_mdat": mdat_present, "has_moof": moof_found,
    }


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page\b")


def parse_pdf(src, start: int = 0, limit: int | None = None, *, allow_truncated: bool = True) -> dict[str, Any] | None:
    limit = src.size if limit is None else min(limit, src.size)
    if start + 8 > limit:
        return None
    head = src.read_at(start, 8)
    if not re.match(rb"%PDF-[12]\.\d", head):
        return None
    scan_limit = min(limit, start + MAX_PDF_BYTES)
    pos = start + 5
    eof_pos = -1
    chunk = 512 * 1024
    while pos < scan_limit:
        buf = src.read_at(pos, min(chunk, scan_limit - pos))
        if not buf:
            break
        idx = buf.find(b"%%EOF")
        if idx >= 0:
            eof_pos = pos + idx + 5
            break
        if len(buf) < 5:
            break
        pos += len(buf) - 4
    if eof_pos > 0:
        end = eof_pos
        has_eoi = True
    elif allow_truncated:
        end = scan_limit
        has_eoi = False
    else:
        return None
    size = end - start
    if size <= 16:
        return None
    return {"format": "PDF", "kind": "document", "end": end, "has_eoi": has_eoi, "size": size}


# ---------------------------------------------------------------------------
# 预览生成
# ---------------------------------------------------------------------------
def _thumbnail_jpeg(img: Image.Image, max_side: int = 640, quality: int = 82) -> tuple[str, int, int]:
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (20, 18, 16))
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")
    w, h = img.size
    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return "data:image/jpeg;base64," + encoded, w, h


def image_preview_from_bytes(data: bytes, max_side: int = 640) -> dict[str, Any] | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if w <= 0 or h <= 0 or w * h > 100_000_000:
                return None
            im.load()
            url, ow, oh = _thumbnail_jpeg(im, max_side=max_side)
        return {"type": "image", "data": url, "width": ow, "height": oh}
    except Exception:
        return None


def pdf_preview_from_bytes(data: bytes, max_side: int = 640) -> tuple[dict[str, Any] | None, int | None]:
    if _fitz is None:
        return None, None
    try:
        doc = _fitz.open(stream=data, filetype="pdf")
        pages = int(doc.page_count)
        if pages <= 0:
            return None, pages
        page = doc.load_page(0)
        zoom = min(1.0, max_side / max(page.rect.width, page.rect.height, 1.0))
        pix = page.get_pixmap(matrix=_fitz.Matrix(zoom * 0.9, zoom * 0.9), alpha=False)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        url, w, h = _thumbnail_jpeg(im, max_side=max_side)
        doc.close()
        return {"type": "image", "data": url, "width": w, "height": h}, pages
    except Exception:
        return None, None


def video_poster_from_bytes(data: bytes, max_width: int = 640) -> dict[str, Any] | None:
    """有 ffmpeg 时抽取一帧作视频封面；没有就安静地返回 None。"""
    if not shutil.which("ffmpeg"):
        return None
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-i", "pipe:0", "-frames:v", "1",
                "-vf", f"scale={max_width}:-2:force_original_aspect_ratio=decrease",
                "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4", "pipe:1",
            ],
            input=data[:24 * 1024 * 1024],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
            check=False,
        )
        out = proc.stdout
        if proc.returncode == 0 and out.startswith(b"\xff\xd8"):
            return image_preview_from_bytes(out, max_side=max_width)
    except Exception:
        return None
    return None


def repair_jpeg_bytes(data: bytes) -> bytes | None:
    """把可解码的残缺 JPEG 前缀重新封装成一张完整 JPEG。"""
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            if im.width <= 0 or im.height <= 0:
                return None
            img = ImageOps.exif_transpose(im)
            if img.mode != "RGB":
                if img.mode in ("RGBA", "LA"):
                    rgba = img.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (20, 18, 16))
                    bg.paste(rgba, mask=rgba.split()[-1])
                    img = bg
                else:
                    img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=92, optimize=True, progressive=True)
            return buf.getvalue()
    except Exception:
        return None