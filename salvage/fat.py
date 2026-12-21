"""FAT12 / FAT16 / FAT32 与 exFAT 存储卡卷发现（直接卷 / MBR / GPT / 扩展分区）、目录项解析。"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any


@dataclass
class FatVolume:
    base: int
    bps: int
    spc: int
    cluster_size: int
    reserved: int
    fats: int
    fat_size: int
    total_sectors: int
    root_cluster: int
    data_start_sector: int
    cluster_count: int
    label: str
    total_bytes: int
    readable_bytes: int
    fs_type: str = "FAT32"
    root_dir_sector: int = 0
    root_dir_sectors: int = 0
    root_entry_count: int = 0

    @property
    def max_cluster(self) -> int:
        return self.cluster_count + 1

    @property
    def fat_bits(self) -> int:
        return {"FAT12": 12, "FAT16": 16, "FAT32": 32}.get(self.fs_type, 32)

    @property
    def data_offset(self) -> int:
        return self.base + self.data_start_sector * self.bps

    @property
    def root_dir_offset(self) -> int:
        return self.base + self.root_dir_sector * self.bps

    def cluster_offset(self, cluster: int) -> int:
        return self.data_offset + (cluster - 2) * self.cluster_size

    def fat_offset(self, cluster: int) -> int:
        bits = self.fat_bits
        if bits == 32:
            return self.base + self.reserved * self.bps + cluster * 4
        if bits == 16:
            return self.base + self.reserved * self.bps + cluster * 2
        return self.base + self.reserved * self.bps + (cluster * 3) // 2

    def next_cluster(self, src, cluster: int) -> int:
        bits = self.fat_bits
        if bits == 32:
            raw = src.read_at(self.fat_offset(cluster), 4)
            if len(raw) < 4:
                return 0x0FFFFFFF
            return struct.unpack("<I", raw)[0] & 0x0FFFFFFF
        if bits == 16:
            raw = src.read_at(self.fat_offset(cluster), 2)
            if len(raw) < 2:
                return 0xFFFF
            return struct.unpack("<H", raw)[0]
        raw = src.read_at(self.fat_offset(cluster), 2)
        if len(raw) < 2:
            return 0xFFF
        value = raw[0] | (raw[1] << 8)
        if cluster & 1:
            value >>= 4
        return value & 0xFFF

    def chain(self, src, start: int, max_len: int = 500_000) -> list[int]:
        if start < 2 or start >= 2 + self.cluster_count:
            return []
        bits = self.fat_bits
        eoc = {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[bits]
        bad = {12: 0xFF7, 16: 0xFFF7, 32: 0x0FFFFFF7}[bits]
        out: list[int] = []
        seen: set[int] = set()
        cur = start
        limit = self.cluster_count + 2
        while 2 <= cur < limit and cur not in seen and len(out) < max_len:
            seen.add(cur)
            out.append(cur)
            nxt = self.next_cluster(src, cur)
            if nxt >= eoc or nxt == bad or nxt < 2 or nxt >= limit:
                break
            cur = nxt
        return out

    def report_info(self) -> dict[str, Any]:
        return {
            "filesystem": self.fs_type,
            "base": self.base, "label": self.label, "bytes": self.readable_bytes,
            "cluster_bytes": self.cluster_size, "sectors_per_cluster": self.spc,
            "sector_bytes": self.bps, "clusters": self.cluster_count,
            "fat_sectors": self.fat_size,
            "root_cluster": self.root_cluster if self.fs_type == "FAT32" else None,
        }


def detect_fat_volume(src, base: int = 0) -> FatVolume | None:
    """只靠 BPB 的数学自洽性确认一个 FAT12 / FAT16 / FAT32 卷，不依赖分区表。"""
    if base < 0 or base + 512 > src.size:
        return None
    sec = src.read_at(base, 512)
    if len(sec) < 512 or sec[510:512] != b"\x55\xaa":
        return None
    if sec[0] not in (0xEB, 0xE9):
        return None
    bps = struct.unpack_from("<H", sec, 11)[0]
    spc = sec[13]
    reserved = struct.unpack_from("<H", sec, 14)[0]
    fats = sec[16]
    root_entries = struct.unpack_from("<H", sec, 17)[0]
    total16 = struct.unpack_from("<H", sec, 19)[0]
    fat16 = struct.unpack_from("<H", sec, 22)[0]
    total32 = struct.unpack_from("<I", sec, 32)[0]
    fat32 = struct.unpack_from("<I", sec, 36)[0]
    root_cluster = struct.unpack_from("<I", sec, 44)[0]
    if bps not in (512, 1024, 2048, 4096):
        return None
    if spc == 0 or (spc & (spc - 1)) != 0 or spc > 128:
        return None
    if reserved < 1 or fats not in (1, 2):
        return None

    # 显式 FAT32 BPB：根目录项数为 0、16 位 FAT 大小和 16 位总扇区数均为 0。
    if root_entries == 0 and fat16 == 0 and total16 == 0:
        if total32 == 0 or fat32 == 0 or root_cluster < 2:
            return None
        if total32 > 0xFFFFFFFF or fat32 > total32:
            return None
        root_dir_sectors = 0
        data_start = reserved + fats * fat32 + root_dir_sectors
        if data_start >= total32:
            return None
        total_clusters = (total32 - data_start) // spc
        if total_clusters < 16:
            return None
        if fat32 * bps < (total_clusters + 2) * 4:
            return None
        total_bytes = total32 * bps
        readable = min(total_bytes, src.size - base)
        if readable <= data_start * bps:
            return None
        readable_clusters = (readable - data_start * bps) // (bps * spc)
        cluster_count = min(total_clusters, readable_clusters)
        if root_cluster >= 2 + cluster_count:
            return None
        label = (
            sec[71:82].decode("ascii", "ignore").strip()
            if sec[66] == 0x29 else ""
        ) or "未命名卷"
        return FatVolume(
            base=base, bps=bps, spc=spc, cluster_size=bps * spc, reserved=reserved,
            fats=fats, fat_size=fat32, total_sectors=total32, root_cluster=root_cluster,
            data_start_sector=data_start, cluster_count=cluster_count, label=label,
            total_bytes=total_bytes, readable_bytes=readable, fs_type="FAT32",
            root_dir_sector=reserved + fats * fat32, root_dir_sectors=root_dir_sectors,
            root_entry_count=root_entries,
        )

    # FAT12 / FAT16：根目录是固定长度的目录区，不在数据簇里。
    if root_entries == 0 or fat16 == 0:
        return None
    total_sectors = total16 or total32
    if total_sectors == 0 or fat16 > total_sectors:
        return None
    root_dir_sectors = math.ceil(root_entries * 32 / bps)
    root_dir_sector = reserved + fats * fat16
    data_start = root_dir_sector + root_dir_sectors
    if data_start >= total_sectors:
        return None
    total_clusters = (total_sectors - data_start) // spc
    if total_clusters < 16 or total_clusters >= 65525:
        return None
    # 微软规范：簇数 < 4085 是 FAT12，否则 FAT16；同时用 FAT 表容量反推上限防止误判。
    fs_type = "FAT12" if total_clusters < 4085 else "FAT16"
    bits = 12 if fs_type == "FAT12" else 16
    fat_bytes_needed = ((total_clusters + 2) * bits + 7) // 8
    if fat16 * bps < fat_bytes_needed:
        # 若按簇数判成 FAT16 但 FAT 表只够 12 位，按 12 位复核一次。
        if fs_type == "FAT16" and fat16 * bps >= ((total_clusters + 2) * 12 + 7) // 8:
            fs_type = "FAT12"
        else:
            return None
    total_bytes = total_sectors * bps
    readable = min(total_bytes, src.size - base)
    if readable <= (root_dir_sector + root_dir_sectors) * bps:
        return None
    readable_clusters = (readable - data_start * bps) // (bps * spc)
    cluster_count = min(total_clusters, readable_clusters)
    if cluster_count < 16:
        return None
    label = (
        sec[43:54].decode("ascii", "ignore").strip()
        if sec[38] == 0x29 else ""
    ) or "未命名卷"
    return FatVolume(
        base=base, bps=bps, spc=spc, cluster_size=bps * spc, reserved=reserved,
        fats=fats, fat_size=fat16, total_sectors=total_sectors, root_cluster=0,
        data_start_sector=data_start, cluster_count=cluster_count, label=label,
        total_bytes=total_bytes, readable_bytes=readable, fs_type=fs_type,
        root_dir_sector=root_dir_sector, root_dir_sectors=root_dir_sectors,
        root_entry_count=root_entries,
    )


def detect_fat32(src, base: int = 0) -> FatVolume | None:
    """兼容旧入口：只返回 FAT32 卷。"""
    vol = detect_fat_volume(src, base)
    return vol if vol is not None and vol.fs_type == "FAT32" else None


def _parse_gpt(src) -> list[dict[str, Any]]:
    hdr = src.read_at(512, 92)
    if len(hdr) < 92 or hdr[0:8] != b"EFI PART":
        return []
    header_size = struct.unpack_from("<I", hdr, 12)[0]
    if header_size < 92 or header_size > 1024:
        return []
    entry_lba = struct.unpack_from("<Q", hdr, 72)[0]
    num_entries = struct.unpack_from("<I", hdr, 80)[0]
    entry_size = struct.unpack_from("<I", hdr, 84)[0]
    if entry_size < 128 or entry_size > 1024 or num_entries == 0 or num_entries > 128:
        return []
    table_off = entry_lba * 512
    total = num_entries * entry_size
    if table_off < 0 or table_off + total > src.size:
        return []
    table = src.read_at(table_off, total)
    parts: list[dict[str, Any]] = []
    for i in range(num_entries):
        raw = table[i * entry_size : (i + 1) * entry_size]
        if len(raw) < 56 or not any(raw[0:16]):
            continue
        first_lba, last_lba = struct.unpack_from("<QQ", raw, 32)
        if first_lba == 0 or last_lba < first_lba:
            continue
        if first_lba * 512 >= src.size:
            continue
        parts.append({
            "start": first_lba * 512, "size": (last_lba - first_lba + 1) * 512,
            "scheme": "GPT", "type": raw[0:16].hex(),
        })
    return parts


def _parse_ebr(src, ext_start_lba: int) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    cur_lba = ext_start_lba
    seen: set[int] = set()
    for _ in range(32):
        if cur_lba in seen or cur_lba * 512 + 512 > src.size:
            break
        seen.add(cur_lba)
        sec = src.read_at(cur_lba * 512, 512)
        if len(sec) < 512 or sec[510:512] != b"\x55\xaa":
            break
        e1 = sec[446:462]
        e2 = sec[462:478]
        t1 = e1[4]
        rel1 = struct.unpack_from("<I", e1, 8)[0]
        cnt1 = struct.unpack_from("<I", e1, 12)[0]
        if t1 not in (0, 0x05, 0x0F, 0x85) and rel1 > 0 and cnt1 > 0:
            start = (cur_lba + rel1) * 512
            if start < src.size:
                parts.append({"start": start, "size": cnt1 * 512, "scheme": "MBR", "type": f"0x{t1:02X}"})
        t2 = e2[4]
        next_rel = struct.unpack_from("<I", e2, 8)[0]
        if t2 not in (0x05, 0x0F, 0x85) or next_rel == 0:
            break
        cur_lba = ext_start_lba + next_rel
    return parts


def parse_partitions(src) -> list[dict[str, Any]]:
    """解析 MBR / GPT 分区表（含扩展分区链）。不是分区表时返回空列表。"""
    if src.size < 512:
        return []
    sec = src.read_at(0, 512)
    if len(sec) < 512 or sec[510:512] != b"\x55\xaa":
        return []
    parts: list[dict[str, Any]] = []
    extended: list[int] = []
    for i in range(4):
        ent = sec[446 + i * 16 : 462 + i * 16]
        if len(ent) < 16:
            continue
        status, ptype = ent[0], ent[4]
        lba, count = struct.unpack_from("<II", ent, 8)
        if status not in (0x00, 0x80) or ptype == 0 or lba == 0 or count == 0:
            continue
        if lba * 512 >= src.size:
            continue
        if ptype == 0xEE:
            parts.extend(_parse_gpt(src))
        elif ptype in (0x05, 0x0F, 0x85):
            extended.append(lba)
        elif count > 0:
            parts.append({
                "start": lba * 512, "size": count * 512, "scheme": "MBR", "type": f"0x{ptype:02X}",
            })
    for ext in extended:
        parts.extend(_parse_ebr(src, ext))
    # 去重并排序
    out: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    for p in sorted(parts, key=lambda x: x["start"]):
        key = (p["start"], p["size"])
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _detect_volume(src, base: int = 0):
    """探测一个偏移处的存储卡卷：exFAT 优先，其次 FAT12 / FAT16 / FAT32。"""
    from .exfat import detect_exfat

    vol = detect_exfat(src, base)
    if vol is not None:
        return vol
    return detect_fat_volume(src, base)


def discover_volumes(src) -> tuple[list[Any], list[dict[str, Any]], list[str]]:
    """返回 (可解析的目录卷列表, 分区摘要, 提示)。支持 FAT12 / FAT16 / FAT32 / exFAT。"""
    notes: list[str] = []
    v0 = _detect_volume(src, 0)
    if v0 is not None:
        return [v0], [], [f"镜像从 {v0.fs_type} 卷的第一扇区开始，按直接卷处理。"]
    partitions = parse_partitions(src)
    volumes: list[Any] = []
    for p in partitions:
        vol = _detect_volume(src, p["start"])
        p["filesystem"] = vol.fs_type if vol is not None else ""
        p["fat32"] = p["filesystem"] == "FAT32"
        if vol is not None:
            volumes.append(vol)
            if vol.label == "未命名卷":
                vol.label = f"分区 {len(volumes)}"
    if volumes:
        counts: dict[str, int] = {}
        for vol in volumes:
            counts[vol.fs_type] = counts.get(vol.fs_type, 0) + 1
        detail = " / ".join(f"{name} × {num}" for name, num in counts.items())
        notes.append(f"在分区表中发现 {len(volumes)} 个可读的存储卡卷（{detail}）。")
        non_parsed = sum(1 for p in partitions if not p.get("filesystem"))
        if non_parsed:
            notes.append(f"另有 {non_parsed} 个分区不是 FAT12 / FAT16 / FAT32 / exFAT，已交由原始签名雕刻处理。")
        return volumes, partitions, notes
    # 少数镜像没有分区表也没有在 0 偏移放引导扇区，探测几个常见起始偏移
    for off in (1024 * 1024, 63 * 512, 2048 * 512, 4096 * 512):
        if off >= src.size:
            continue
        vol = _detect_volume(src, off)
        if vol is not None:
            volumes.append(vol)
            notes.append(f"在偏移 {off} 字节处发现 {vol.fs_type} 卷。")
            return volumes, partitions, notes
    if partitions:
        notes.append("发现分区表，但其中没有可解析的 FAT12 / FAT16 / FAT32 / exFAT 卷；已切换到原始签名雕刻模式。")
    else:
        notes.append("没有检测到 FAT12 / FAT16 / FAT32 / exFAT 目录结构；已切换到原始签名雕刻模式。")
    return [], partitions, notes


# ---------------------------------------------------------------------------
# 目录项与 LFN
# ---------------------------------------------------------------------------
def _decode_short(entry: bytes, deleted: bool) -> tuple[str, bool]:
    raw = bytearray(entry[0:11])
    lost = False
    if deleted and raw[0] == 0xE5:
        raw[0] = ord("_")
        lost = True
    base = bytes(raw[0:8]).decode("cp437", "replace").rstrip(" ")
    ext = bytes(raw[8:11]).decode("cp437", "replace").rstrip(" ")
    if raw[0] == 0x05:
        base = "\u00e5" + base[1:]
    name = base + ("." + ext if ext else "")
    return name, lost


def _lfn_checksum(short11: bytes) -> int:
    total = 0
    for b in short11:
        total = (((total & 1) << 7) + (total >> 1) + b) & 0xFF
    return total


def _decode_lfn(entries: list[bytes], short11: bytes, deleted: bool) -> str | None:
    if not entries:
        return None
    if not deleted:
        if not entries[0] or entries[0][13] != _lfn_checksum(short11):
            return None
    offsets = [1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30]
    chunks: list[list[int]] = []
    for ent in entries:
        units: list[int] = []
        for off in offsets:
            if off + 2 > len(ent):
                units.append(0xFFFF)
            else:
                units.append(struct.unpack_from("<H", ent, off)[0])
        chunks.append(units)
    ords = [e[0] for e in entries]
    seq = [o & 0x3F for o in ords]
    valid = all(1 <= s <= 20 for s in seq) and len(set(seq)) == len(seq)
    ordered: list[list[int]]
    if valid:
        mapping = dict(zip(seq, chunks))
        count = max(seq)
        if any(i not in mapping for i in range(1, count + 1)):
            ordered = list(reversed(chunks))
        else:
            ordered = [mapping[i] for i in range(1, count + 1)]
    else:
        # 删除时 Windows 可能把 LFN 的序号首字节也改成 0xE5；
        # 目录里仍保持“高序号在前、序号 1 紧贴短目录项”的顺序，逆序即可还原。
        ordered = list(reversed(chunks))
    units: list[int] = []
    for chunk in ordered:
        units.extend(chunk)
    out: list[int] = []
    for unit in units:
        if unit == 0x0000:
            break
        if unit == 0xFFFF:
            continue
        out.append(unit)
    if not out or len(out) > 260:
        return None
    raw = struct.pack("<%dH" % len(out), *out)
    try:
        name = raw.decode("utf-16le", "replace").strip("\x00")
    except Exception:
        return None
    return name or None


@dataclass
class FatRecord:
    name: str
    short_name: str
    first_cluster: int
    size: int
    dir_path: str
    lost_first_char: bool
    has_lfn: bool


@dataclass
class FatScan:
    records: list[FatRecord] = field(default_factory=list)
    live_clusters: set[int] = field(default_factory=set)
    live_ranges: list[tuple[int, int]] = field(default_factory=list)
    dirs_scanned: int = 0
    live_files: int = 0


def _cluster_ranges(vol, src, clusters: set[int]) -> list[tuple[int, int]]:
    if not clusters:
        return []
    ordered = sorted(clusters)
    ranges: list[tuple[int, int]] = []
    run_start = ordered[0]
    prev = ordered[0]
    for c in ordered[1:]:
        if c == prev + 1:
            prev = c
            continue
        ranges.append((vol.cluster_offset(run_start), min(src.size, vol.cluster_offset(prev) + vol.cluster_size)))
        run_start = prev = c
    ranges.append((vol.cluster_offset(run_start), min(src.size, vol.cluster_offset(prev) + vol.cluster_size)))
    return ranges


def _mark_clusters(clusters: list[int], vol, live_set: set[int]) -> None:
    for c in clusters:
        if 2 <= c < 2 + vol.cluster_count:
            live_set.add(c)


def parse_fat_volume(src, vol: FatVolume) -> FatScan:
    scan = FatScan()
    visited_dirs: set[int] = set()
    live_cluster_set: set[int] = set()

    def process_dir(raw: bytes, path: list[str], depth: int) -> None:
        lfn_entries: list[bytes] = []
        for off in range(0, len(raw) - 31, 32):
            ent = raw[off : off + 32]
            if len(ent) < 32:
                break
            first = ent[0]
            if first == 0x00:
                break
            attr = ent[11]
            if attr == 0x0F:
                lfn_entries.append(ent)
                continue
            if attr & 0x08 and not (attr & 0x10):
                # 卷标项；如果 BPB 没写卷标，借用目录里的卷标。
                if not (first == 0xE5) and vol.label == "未命名卷" and not path:
                    lbl = bytes(ent[0:11]).decode("cp437", "ignore").strip()
                    if lbl:
                        vol.label = lbl
                lfn_entries = []
                continue
            deleted = first == 0xE5
            short11 = bytes(ent[0:11])
            short_name, short_lost = _decode_short(ent, deleted)
            lfn_name = _decode_lfn(lfn_entries, short11, deleted)
            has_lfn = lfn_name is not None
            name = lfn_name or short_name
            lfn_entries = []
            is_dir = bool(attr & 0x10)
            first_cluster = (struct.unpack_from("<H", ent, 20)[0] << 16) | struct.unpack_from("<H", ent, 26)[0]
            size = struct.unpack_from("<I", ent, 28)[0]
            if not deleted and is_dir:
                if short_name not in (".", "..") and first_cluster >= 2:
                    dir_clusters = vol.chain(src, first_cluster, max_len=2048)
                    _mark_clusters(dir_clusters, vol, live_cluster_set)
                    walk_cluster_dir(first_cluster, path + [name], depth + 1)
                continue
            if deleted and is_dir:
                continue
            if not deleted:
                scan.live_files += 1
                if size > 0 and first_cluster >= 2:
                    needed = max(1, math.ceil(size / vol.cluster_size))
                    chain = vol.chain(src, first_cluster, max_len=min(1_000_000, vol.cluster_count))
                    if len(chain) < needed:
                        chain = [first_cluster + i for i in range(needed) if first_cluster + i < 2 + vol.cluster_count]
                    _mark_clusters(chain, vol, live_cluster_set)
                continue
            if size <= 0 or first_cluster < 2 or first_cluster >= 2 + vol.cluster_count:
                continue
            scan.records.append(
                FatRecord(
                    name=name, short_name=short_name, first_cluster=first_cluster, size=size,
                    dir_path="/" + "/".join(path) if path else "/",
                    lost_first_char=(not has_lfn and short_lost), has_lfn=has_lfn,
                )
            )

    def read_cluster_dir(start_cluster: int, max_len: int) -> bytes:
        clusters = vol.chain(src, start_cluster, max_len=max_len)
        if not clusters:
            return b""
        chunks: list[bytes] = []
        total = 0
        for c in clusters:
            if total >= 8 * 1024 * 1024:
                break
            chunk = src.read_at(vol.cluster_offset(c), vol.cluster_size)
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)

    def walk_cluster_dir(start_cluster: int, path: list[str], depth: int) -> None:
        if depth > 8 or len(visited_dirs) > 4096 or start_cluster in visited_dirs:
            return
        clusters = vol.chain(src, start_cluster, max_len=2048)
        if not clusters:
            return
        visited_dirs.add(start_cluster)
        _mark_clusters(clusters, vol, live_cluster_set)
        scan.dirs_scanned += 1
        process_dir(read_cluster_dir(start_cluster, 2048), path, depth)

    if vol.fs_type == "FAT32":
        walk_cluster_dir(vol.root_cluster, [], 0)
    else:
        # FAT12 / FAT16 的根目录是数据区之前的固定目录区。
        raw_len = min(vol.root_dir_sectors * vol.bps, max(0, src.size - vol.root_dir_offset))
        raw = src.read_at(vol.root_dir_offset, raw_len) if raw_len > 0 else b""
        scan.dirs_scanned += 1
        process_dir(raw, [], 0)

    scan.live_clusters = live_cluster_set
    scan.live_ranges = _cluster_ranges(vol, src, live_cluster_set)
    return scan