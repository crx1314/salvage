"""将选中的恢复项导出为目录或 ZIP，并生成恢复清单。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .formats import repair_jpeg_bytes
from .source import ImageSource

_BAD_NAME = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')


def _safe_name(name: str | None, fallback: str) -> str:
    raw = (name or "").replace("\\", "/")
    raw = raw.rsplit("/", 1)[-1]
    raw = _BAD_NAME.sub("_", raw).strip().strip(".")
    if not raw or raw in (".", ".."):
        raw = fallback
    if len(raw) > 110:
        stem, dot, ext = raw.rpartition(".")
        if dot and len(ext) <= 8:
            raw = stem[: 110 - len(ext) - 1] + "." + ext
        else:
            raw = raw[:110]
    return raw


def _with_suffix(name: str, suffix: str) -> str:
    stem, dot, ext = name.rpartition(".")
    if dot and 1 <= len(ext) <= 6:
        return f"{stem}{suffix}.{ext}"
    return f"{name}{suffix}"


def _unique(name: str, used: set[str]) -> str:
    key = name.lower()
    if key not in used:
        used.add(key)
        return name
    stem, dot, ext = name.rpartition(".")
    idx = 2
    while True:
        candidate = f"{stem}_{idx}.{ext}" if dot else f"{name}_{idx}"
        if candidate.lower() not in used:
            used.add(candidate.lower())
            return candidate
        idx += 1


def lean_report(report: dict[str, Any]) -> dict[str, Any]:
    """去掉大块预览数据，保留可用于审计的报告结构。"""
    copy = dict(report)
    items = []
    for item in report.get("items", []):
        it = dict(item)
        it["preview"] = None
        items.append(it)
    copy["items"] = items
    return copy


def select_items(report: dict[str, Any], ids: list[str] | None) -> list[dict[str, Any]]:
    items = report.get("items", [])
    if ids is None:
        return list(items)
    wanted = {str(x) for x in ids}
    picked = [it for it in items if it["id"] in wanted]
    if not picked:
        raise ValueError("没有选中任何可恢复的文件。")
    missing = wanted - {it["id"] for it in picked}
    if missing:
        raise ValueError(f"有 {len(missing)} 个条目已经不在本次扫描结果里，请重新扫描。")
    return picked


def _prepare_entry(
    src: ImageSource, item: dict[str, Any], used_names: set[str]
) -> tuple[str, bytes | None, dict[str, Any]]:
    offset, size = item["offset"], item["size"]
    data = src.read_at(offset, size)
    if len(data) != size:
        raise ValueError(f"无法读取源镜像中的 {item['name']}（偏移 {offset}，长度 {size}）。")
    repaired = False
    raw_for_hash = data
    fallback = f"recovered_{item['id']}"
    name = _safe_name(item.get("name"), fallback)
    if item.get("repair") == "jpeg_reencode":
        fixed = repair_jpeg_bytes(data)
        if fixed is not None:
            data = fixed
            repaired = True
            stem = name.rsplit(".", 1)[0] if "." in name else name
            name = stem + ".jpg" if not name.lower().endswith((".jpg", ".jpeg")) else name
    if not repaired and item.get("origin") == "directory" and item.get("status") in ("partial", "fragment"):
        name = _with_suffix(name, "_残片")
    name = _unique(name, used_names)
    recovery_method = item.get("recovery_method") or (
        "directory_entry" if item.get("origin") == "directory" else "carved"
    )
    if "fragmented" in item and isinstance(item.get("fragmented"), bool):
        fragmented = item["fragmented"]
    else:
        fragmented = bool(
            item.get("size", 0) < item.get("original_size", 0)
            or item.get("status") in ("repaired", "partial", "fragment")
        )
    integrity = item.get("integrity") or {
        "intact": "complete", "repaired": "truncated", "partial": "partial", "fragment": "partial",
    }.get(item.get("status"), "partial")
    entry = {
        "id": item["id"], "original_name": item["name"], "saved_as": name,
        "kind": item["kind"], "format": item.get("format"), "origin": item["origin"],
        "status": item["status"], "confidence": item["confidence"],
        "recovery_method": recovery_method,
        "fragmented": fragmented,
        "integrity": integrity,
        "original_size": item["original_size"], "recoverable_bytes": size,
        "saved_bytes": len(data), "offset": offset,
        "repaired": repaired, "repair": item.get("repair") if repaired else None,
        "sha256": hashlib.sha256(data).hexdigest(),
        "source_prefix_sha256": hashlib.sha256(raw_for_hash).hexdigest(),
        "notes": list(item.get("notes", [])),
    }
    return name, data, entry


def export_to_directory(
    src: ImageSource, report: dict[str, Any], ids: list[str] | None, dest_dir: str | os.PathLike
) -> dict[str, Any]:
    picked = select_items(report, ids)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    entries: list[dict[str, Any]] = []
    for item in picked:
        name, data, entry = _prepare_entry(src, item, used)
        assert data is not None
        (dest / name).write_bytes(data)
        entries.append(entry)
    manifest = {
        "tool": "回捞 Salvage", "version": __version__,
        "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "source": {
            "label": report["source"]["label"], "bytes": report["source"]["bytes"],
            "sha256": report["source"]["sha256"],
        },
        "summary": {
            "selected": len(entries), "saved_bytes": sum(e["saved_bytes"] for e in entries),
            "repaired": sum(1 for e in entries if e["repaired"]),
            "directory_entry": sum(1 for e in entries if e["recovery_method"] == "directory_entry"),
            "carved": sum(1 for e in entries if e["recovery_method"] == "carved"),
            "fragmented": sum(1 for e in entries if e["fragmented"]),
            "by_integrity": {
                key: sum(1 for e in entries if e["integrity"] == key)
                for key in ("complete", "partial", "truncated")
            },
            "note": "本清单由只读扫描生成。残缺文件只包含可恢复的部分，请保留源镜像并停止向其写入新数据。",
        },
        "items": entries,
    }
    (dest / "恢复清单.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def build_recovery_zip(
    src: ImageSource, report: dict[str, Any], ids: list[str] | None, out_path: str | os.PathLike
) -> dict[str, Any]:
    picked = select_items(report, ids)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    entries: list[dict[str, Any]] = []
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
        for item in picked:
            name, data, entry = _prepare_entry(src, item, used)
            assert data is not None
            zf.writestr(name, data)
            entries.append(entry)
        manifest = {
            "tool": "回捞 Salvage", "version": __version__,
            "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "source": {
                "label": report["source"]["label"], "bytes": report["source"]["bytes"],
                "sha256": report["source"]["sha256"],
            },
            "summary": {
                "selected": len(entries), "saved_bytes": sum(e["saved_bytes"] for e in entries),
                "repaired": sum(1 for e in entries if e["repaired"]),
                "directory_entry": sum(1 for e in entries if e["recovery_method"] == "directory_entry"),
                "carved": sum(1 for e in entries if e["recovery_method"] == "carved"),
                "fragmented": sum(1 for e in entries if e["fragmented"]),
                "by_integrity": {
                    key: sum(1 for e in entries if e["integrity"] == key)
                    for key in ("complete", "partial", "truncated")
                },
                "note": "本压缩包由只读扫描生成。残缺文件只包含可恢复的部分，请保留源镜像并停止向其写入新数据。",
            },
            "items": entries,
        }
        zf.writestr(
            "恢复清单.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
    return manifest