"""exFAT 卷发现与目录项解析（SDXC / 大容量存储卡的主流格式）。

只读解析 exFAT 引导扇区、FAT 表、目录树与文件条目集；对已删除的文件
（条目类型 InUse 位被清零：0x05 / 0x40 / 0x41）还原原文件名、目录路径与数据簇。
"""

from __future__ import annotations

import math
import struct
from typing import Any

from .fat import FatRecord, FatScan, _cluster_ranges, _mark_clusters


def exfat_set_checksum(entries: list[bytes]) -> int:
    """exFAT 目录条目集校验和（16 位，跳过主条目 SetChecksum 两字节）。"""
    checksum = 0
    for idx, ent in enumerate(entries):
        for pos in range(32):
            if idx == 0 and pos in (2, 3):
                continue
            checksum = (((checksum & 1) << 15) | (checksum >> 1)) + ent[pos]
            checksum &= 0xFFFF
    return checksum


class ExfatVolume:
    fs_type = "exFAT"

    def __init__(
        self,
        *,
        base: int,
        bps: int,
        spc: int,
        volume_length: int,
        fats: int,
        fat_offset_sectors: int,
        fat_size: int,
        cluster_heap_offset_sectors: int,
        cluster_count: int,
        root_cluster: int,
        label: str,
        total_bytes: int,
        readable_bytes: int,
    ):
        self.base = base
        self.bps = bps
        self.spc = spc
        self.cluster_size = bps * spc
        self.volume_length = volume_length
        self.fats = fats
        self.fat_offset_sectors = fat_offset_sectors
        self.fat_size = fat_size
        self.cluster_heap_offset_sectors = cluster_heap_offset_sectors
        self.cluster_count = cluster_count
        self.root_cluster = root_cluster
        self.label = label
        self.total_bytes = total_bytes
        self.readable_bytes = readable_bytes

    @property
    def data_offset(self) -> int:
        return self.base + self.cluster_heap_offset_sectors * self.bps

    def cluster_offset(self, cluster: int) -> int:
        return self.data_offset + (cluster - 2) * self.cluster_size

    def fat_offset(self, cluster: int) -> int:
        return self.base + self.fat_offset_sectors * self.bps + cluster * 4

    def next_cluster(self, src, cluster: int) -> int:
        raw = src.read_at(self.fat_offset(cluster), 4)
        if len(raw) < 4:
            return 0xFFFFFFFF
        return struct.unpack("<I", raw)[0]

    def chain(self, src, start: int, max_len: int = 500_000) -> list[int]:
        if start < 2 or start >= 2 + self.cluster_count:
            return []
        out: list[int] = []
        seen: set[int] = set()
        cur = start
        limit = self.cluster_count + 2
        while 2 <= cur < limit and cur not in seen and len(out) < max_len:
            seen.add(cur)
            out.append(cur)
            nxt = self.next_cluster(src, cur)
            if nxt >= 0xFFFFFFF8 or nxt == 0xFFFFFFF7 or nxt < 2 or nxt >= limit:
                break
            cur = nxt
        return out

    def report_info(self) -> dict[str, Any]:
        return {
            "filesystem": "exFAT",
            "base": self.base, "label": self.label, "bytes": self.readable_bytes,
            "cluster_bytes": self.cluster_size, "sectors_per_cluster": self.spc,
            "sector_bytes": self.bps, "clusters": self.cluster_count,
            "fat_sectors": self.fat_size,
            "root_cluster": self.root_cluster,
        }


def detect_exfat(src, base: int = 0) -> ExfatVolume | None:
    """只靠引导扇区的几何自洽性确认一个 exFAT 卷。"""
    if base < 0 or base + 512 > src.size:
        return None
    sec = src.read_at(base, 512)
    if len(sec) < 512 or sec[510:512] != b"\x55\xaa":
        return None
    if sec[3:11] != b"EXFAT   ":
        return None
    if sec[0] != 0xEB:
        return None
    bps_shift = sec[108]
    spc_shift = sec[109]
    if not (9 <= bps_shift <= 12) or spc_shift > 25 - bps_shift:
        return None
    bps = 1 << bps_shift
    spc = 1 << spc_shift
    cluster_bytes = bps * spc
    if cluster_bytes > 32 * 1024 * 1024:
        return None
    volume_length = struct.unpack_from("<Q", sec, 72)[0]
    fat_offset = struct.unpack_from("<I", sec, 80)[0]
    fat_length = struct.unpack_from("<I", sec, 84)[0]
    heap_offset = struct.unpack_from("<I", sec, 88)[0]
    cluster_count = struct.unpack_from("<I", sec, 92)[0]
    root_cluster = struct.unpack_from("<I", sec, 96)[0]
    revision = struct.unpack_from("<H", sec, 104)[0]
    fats = sec[110]
    if revision != 0x0100 or fats not in (1, 2):
        return None
    if volume_length == 0 or fat_offset < 12 or fat_length == 0 or cluster_count == 0:
        return None
    if heap_offset < fat_offset + fat_length * fats:
        return None
    if heap_offset >= volume_length:
        return None
    if root_cluster < 2 or root_cluster >= 2 + cluster_count:
        return None
    if fat_length * bps < (cluster_count + 2) * 4:
        return None
    if (volume_length - heap_offset) < cluster_count * spc:
        return None
    total_bytes = volume_length * bps
    readable = min(total_bytes, src.size - base)
    if readable <= heap_offset * bps:
        return None
    readable_clusters = (readable - heap_offset * bps) // cluster_bytes
    cluster_count = min(cluster_count, readable_clusters)
    if cluster_count < 1 or root_cluster >= 2 + cluster_count:
        return None
    return ExfatVolume(
        base=base, bps=bps, spc=spc, volume_length=volume_length, fats=fats,
        fat_offset_sectors=fat_offset, fat_size=fat_length,
        cluster_heap_offset_sectors=heap_offset, cluster_count=cluster_count,
        root_cluster=root_cluster, label="未命名卷",
        total_bytes=total_bytes, readable_bytes=readable,
    )


def _decode_name(entries: list[bytes], name_length: int) -> str | None:
    if name_length < 1 or name_length > 255 or not entries:
        return None
    units: list[int] = []
    for ent in entries:
        if len(ent) < 32:
            break
        for off in range(2, 32, 2):
            units.append(struct.unpack_from("<H", ent, off)[0])
    units = units[:name_length]
    if not units:
        return None
    raw = struct.pack("<%dH" % len(units), *units)
    try:
        name = raw.decode("utf-16le", "replace").strip("\x00")
    except Exception:
        return None
    return name or None


def parse_exfat_volume(src, vol: ExfatVolume) -> FatScan:
    scan = FatScan()
    visited_dirs: set[int] = set()
    live_cluster_set: set[int] = set()
    cs = vol.cluster_size
    limit_cluster = 2 + vol.cluster_count

    def read_dir_clusters(start_cluster: int, no_fat_chain: bool, data_length: int) -> list[int]:
        if start_cluster < 2 or start_cluster >= limit_cluster:
            return []
        max_clusters = max(1, min(2048, (8 * 1024 * 1024) // cs))
        if no_fat_chain and data_length > 0:
            count = max(1, math.ceil(data_length / cs))
            return [start_cluster + i for i in range(min(count, max_clusters)) if start_cluster + i < limit_cluster]
        chain = vol.chain(src, start_cluster, max_len=max_clusters)
        if chain:
            return chain
        # 根目录在极少数实现里不给根簇写 FAT 结束标记：至少读首簇。
        return [start_cluster] if start_cluster < limit_cluster else []

    def mark_metadata(raw: bytes) -> None:
        """把分配位图 / 大小写表占用的簇标为活跃，避免被当成空闲数据雕刻。"""
        for off in range(0, len(raw) - 31, 32):
            ent = raw[off : off + 32]
            etype = ent[0]
            if etype in (0x81, 0x82):
                first = struct.unpack_from("<I", ent, 20)[0]
                length = struct.unpack_from("<Q", ent, 24)[0]
                if first < 2 or first >= limit_cluster:
                    continue
                needed = max(1, math.ceil(length / cs)) if length else 1
                needed = min(needed, limit_cluster - first, vol.cluster_count)
                chain = vol.chain(src, first, max_len=min(needed + 16, vol.cluster_count))
                if len(chain) < needed:
                    chain = [first + i for i in range(min(needed, limit_cluster - first))]
                _mark_clusters(chain[:needed], vol, live_cluster_set)

    def process_dir(raw: bytes, path: list[str], depth: int) -> None:
        mark_metadata(raw)
        entries = [raw[off : off + 32] for off in range(0, len(raw) - 31, 32)]
        idx = 0
        while idx < len(entries):
            ent = entries[idx]
            etype = ent[0]
            if etype == 0x00:
                break
            if etype in (0x85, 0x05):
                active = etype == 0x85
                secondary = ent[1]
                if secondary < 2 or idx + 1 + secondary > len(entries):
                    idx += 1
                    continue
                group = entries[idx + 1 : idx + 1 + secondary]
                stream = group[0]
                stype = stream[0]
                if active and stype != 0xC0:
                    idx += 1
                    continue
                if not active and (stype & 0x7F) != 0x40:
                    idx += 1
                    continue
                flags = stream[1]
                name_len = stream[3]
                first_cluster = struct.unpack_from("<I", stream, 20)[0]
                data_length = struct.unpack_from("<Q", stream, 24)[0]
                attrs = struct.unpack_from("<H", ent, 4)[0]
                is_dir = bool(attrs & 0x10)
                name_entries = [g for g in group[1:] if (g[0] & 0x7F) == 0x41]
                name = _decode_name(name_entries, name_len)
                if name:
                    if active:
                        nofat = bool(flags & 0x02)
                        if is_dir:
                            if 2 <= first_cluster < limit_cluster:
                                walk(first_cluster, path + [name], depth + 1, nofat, data_length)
                        else:
                            scan.live_files += 1
                            if data_length > 0 and 2 <= first_cluster < limit_cluster:
                                needed = max(1, math.ceil(data_length / cs))
                                needed = min(needed, limit_cluster - first_cluster, vol.cluster_count)
                                if nofat:
                                    chain = [first_cluster + i for i in range(needed)]
                                else:
                                    chain = vol.chain(
                                        src, first_cluster,
                                        max_len=min(1_000_000, vol.cluster_count),
                                    )
                                    if len(chain) < needed:
                                        chain = [first_cluster + i for i in range(needed)]
                                _mark_clusters(chain, vol, live_cluster_set)
                    else:
                        if not is_dir and data_length > 0 and 2 <= first_cluster < limit_cluster:
                            scan.records.append(
                                FatRecord(
                                    name=name, short_name=name, first_cluster=first_cluster,
                                    size=int(data_length),
                                    dir_path="/" + "/".join(path) if path else "/",
                                    lost_first_char=False, has_lfn=True,
                                )
                            )
                idx += 1 + secondary
                continue
            if etype == 0x83 and not path and vol.label == "未命名卷":
                cnt = ent[1]
                if 1 <= cnt <= 11:
                    raw_name = ent[2 : 2 + cnt * 2]
                    try:
                        lbl = raw_name.decode("utf-16le", "ignore").strip("\x00")
                    except Exception:
                        lbl = ""
                    if lbl:
                        vol.label = lbl
            idx += 1

    def read_dir_bytes(clusters: list[int]) -> bytes:
        chunks: list[bytes] = []
        total = 0
        for c in clusters:
            if total >= 8 * 1024 * 1024:
                break
            chunk = src.read_at(vol.cluster_offset(c), cs)
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)

    def walk(start_cluster: int, path: list[str], depth: int, no_fat_chain: bool = False, data_length: int = 0) -> None:
        if depth > 8 or len(visited_dirs) > 4096 or start_cluster in visited_dirs:
            return
        clusters = read_dir_clusters(start_cluster, no_fat_chain, data_length)
        if not clusters:
            return
        visited_dirs.add(start_cluster)
        _mark_clusters(clusters, vol, live_cluster_set)
        scan.dirs_scanned += 1
        process_dir(read_dir_bytes(clusters), path, depth)

    walk(vol.root_cluster, [], 0)
    scan.live_clusters = live_cluster_set
    scan.live_ranges = _cluster_ranges(vol, src, live_cluster_set)
    return scan