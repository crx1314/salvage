"""生成合成 exFAT 磁盘镜像的构建器（用于测试与格式回归）。

构造真实的 exFAT 引导区、FAT 表、卷标项、分配位图项、文件/目录条目集
（含二级 Stream Extension 与 UTF-16 文件名项），以及删除后 InUse 位清零的
已删除文件条目集，供 exFAT 目录恢复测试使用。
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

from .exfat import exfat_set_checksum


@dataclass
class _Dir:
    name: str
    parent: "_Dir | None"
    first_cluster: int
    clusters: list[int] = field(default_factory=list)
    entries: list[bytes] = field(default_factory=list)
    is_root: bool = False


class ExfatBuilder:
    def __init__(
        self,
        total_bytes: int,
        *,
        bytes_per_sector: int = 512,
        sectors_per_cluster: int = 8,
        volume_label: str = "SALVAGE EXFAT",
        serial: int = 0x5A1A2026,
    ):
        if bytes_per_sector not in (512, 1024, 2048, 4096):
            raise ValueError("不支持的扇区大小")
        if total_bytes % bytes_per_sector:
            total_bytes -= total_bytes % bytes_per_sector
        if total_bytes < 1024 * 1024:
            raise ValueError("镜像太小，至少 1 MiB")
        if sectors_per_cluster < 1 or (sectors_per_cluster & (sectors_per_cluster - 1)):
            raise ValueError("每簇扇区数必须是 2 的幂")
        self.bps = bytes_per_sector
        self.bps_shift = int(math.log2(bytes_per_sector))
        self.spc = sectors_per_cluster
        self.spc_shift = int(math.log2(sectors_per_cluster))
        self.cluster_size = bytes_per_sector * sectors_per_cluster
        self.total_sectors = total_bytes // bytes_per_sector
        self.total_bytes = self.total_sectors * bytes_per_sector

        self.fat_offset = 24
        fat_sectors = 1
        while True:
            heap_offset = self.fat_offset + fat_sectors
            clusters = (self.total_sectors - heap_offset) // self.spc
            if clusters < 16:
                raise ValueError("镜像太小，放不下足够的簇")
            if fat_sectors * bytes_per_sector >= (clusters + 2) * 4:
                break
            fat_sectors += 1
        self.fat_length = fat_sectors
        self.heap_offset = self.fat_offset + self.fat_length
        self.cluster_count = (self.total_sectors - self.heap_offset) // self.spc
        self.serial = serial
        self.volume_label = volume_label

        self.buf = bytearray(self.total_bytes)
        self.fat = bytearray(self.fat_length * self.bps)
        self.used: set[int] = set()
        self.reserved_clusters: set[int] = set()
        self._next_auto = 4
        self._alias = 1

        # 簇 2 根目录，簇 3 分配位图
        self.used.update({2, 3})
        struct.pack_into("<I", self.fat, 2 * 4, 0xFFFFFFFF)
        struct.pack_into("<I", self.fat, 3 * 4, 0xFFFFFFFF)
        self.root = _Dir(name="/", parent=None, first_cluster=2, clusters=[2], is_root=True)
        self._dirs: list[_Dir] = [self.root]
        self._init_root_entries()

    def cluster_offset(self, cluster: int) -> int:
        return (self.heap_offset + (cluster - 2) * self.spc) * self.bps

    def _find_run(self, n: int, start: int | None = None) -> list[int]:
        if n <= 0:
            return []
        if start is not None:
            if start < 2 or start + n - 1 >= 2 + self.cluster_count:
                raise ValueError("指定的起始簇越界")
            run = list(range(start, start + n))
            if any(c in self.used for c in run):
                raise ValueError(f"簇 {c} 已被活文件占用")
            return run
        cursor = self._next_auto
        blocked = self.used | self.reserved_clusters
        while cursor + n - 1 < 2 + self.cluster_count:
            run = list(range(cursor, cursor + n))
            if not any(c in blocked for c in run):
                self._next_auto = cursor + n
                return run
            cursor += 1
        raise ValueError("镜像空间不足")

    def _write_data(self, data: bytes, clusters: list[int]) -> None:
        if len(data) > len(clusters) * self.cluster_size:
            raise ValueError("数据超过分配的簇数量")
        for i, c in enumerate(clusters):
            chunk = data[i * self.cluster_size : (i + 1) * self.cluster_size]
            off = self.cluster_offset(c)
            self.buf[off : off + len(chunk)] = chunk
            if len(chunk) < self.cluster_size:
                self.buf[off + len(chunk) : off + self.cluster_size] = b"\x00" * (
                    self.cluster_size - len(chunk)
                )

    def _init_root_entries(self) -> None:
        # 卷标项 0x83
        label = self.volume_label[:11]
        raw = label.encode("utf-16le")
        ent = bytearray(32)
        ent[0] = 0x83
        ent[1] = len(label)
        ent[2 : 2 + len(raw)] = raw
        self.root.entries.append(bytes(ent))
        # 分配位图项 0x81，指向簇 3
        ent = bytearray(32)
        ent[0] = 0x81
        ent[1] = 0
        struct.pack_into("<I", ent, 20, 3)
        struct.pack_into("<Q", ent, 24, math.ceil(self.cluster_count / 8))
        self.root.entries.append(bytes(ent))

    def _file_entries(
        self, name: str, *, attr: int, first_cluster: int, data_length: int,
        deleted: bool = False, flags: int = 0x03,
    ) -> list[bytes]:
        units = list(struct.unpack("<%dH" % (len(name.encode("utf-16le")) // 2), name.encode("utf-16le")))
        if not units or len(units) > 255:
            raise ValueError("文件名长度不合法")
        chunks = [units[i : i + 15] for i in range(0, len(units), 15)]
        secondary_count = 1 + len(chunks)
        primary = bytearray(32)
        primary[0] = 0x85
        primary[1] = secondary_count
        struct.pack_into("<H", primary, 4, attr)
        stream = bytearray(32)
        stream[0] = 0xC0
        stream[1] = flags
        stream[3] = len(units)
        struct.pack_into("<Q", stream, 8, data_length)
        struct.pack_into("<I", stream, 20, first_cluster)
        struct.pack_into("<Q", stream, 24, data_length)
        names: list[bytes] = []
        for chunk in chunks:
            ent = bytearray(32)
            ent[0] = 0xC1
            for i, unit in enumerate(chunk):
                struct.pack_into("<H", ent, 2 + i * 2, unit)
            names.append(bytes(ent))
        entries = [bytes(primary), bytes(stream)] + names
        checksum = exfat_set_checksum(entries)
        primary = bytearray(entries[0])
        struct.pack_into("<H", primary, 2, checksum)
        entries[0] = bytes(primary)
        if deleted:
            cleared: list[bytes] = []
            for ent in entries:
                b = bytearray(ent)
                b[0] &= 0x7F
                cleared.append(bytes(b))
            entries = cleared
        return entries

    def add_dir(self, parent: _Dir | None, name: str, *, start_cluster: int | None = None) -> _Dir:
        parent = self.root if parent is None else parent
        clusters = self._find_run(1, start_cluster)
        self.used.update(clusters)
        d = _Dir(name=name, parent=parent, first_cluster=clusters[0], clusters=clusters)
        self._dirs.append(d)
        parent.entries.extend(self._file_entries(
            name, attr=0x10, first_cluster=clusters[0], data_length=self.cluster_size,
            flags=0x03,
        ))
        return d

    def add_file(
        self, parent: _Dir | None, name: str, data: bytes, *,
        deleted: bool = False, start_cluster: int | None = None,
    ) -> list[int]:
        parent = self.root if parent is None else parent
        clusters = self._find_run(max(1, math.ceil(len(data) / self.cluster_size)), start_cluster)
        self.reserved_clusters.update(clusters)
        self._write_data(data, clusters)
        if not deleted:
            self.used.update(clusters)
        parent.entries.extend(self._file_entries(
            name, attr=0x20, first_cluster=clusters[0], data_length=len(data), deleted=deleted,
            flags=0x03,
        ))
        return clusters

    def add_orphan(self, data: bytes, *, start_cluster: int) -> list[int]:
        clusters = self._find_run(max(1, math.ceil(len(data) / self.cluster_size)), start_cluster)
        if any(c in self.used for c in clusters):
            raise ValueError("残片不能覆盖活文件")
        self.reserved_clusters.update(clusters)
        self._write_data(data, clusters)
        return clusters

    def _finalize_dir(self, d: _Dir) -> None:
        raw = b"".join(d.entries)
        if len(raw) + 32 > len(d.clusters) * self.cluster_size:
            raise ValueError("目录条目超过当前分配的簇数量（测试构建器只支持单簇目录）")
        self._write_data(raw, d.clusters)

    def _write_boot(self) -> None:
        region = bytearray(12 * self.bps)
        bs = region[0 : self.bps]
        bs[0:3] = b"\xeb\x76\x90"
        bs[3:11] = b"EXFAT   "
        struct.pack_into("<Q", bs, 64, 0)
        struct.pack_into("<Q", bs, 72, self.total_sectors)
        struct.pack_into("<I", bs, 80, self.fat_offset)
        struct.pack_into("<I", bs, 84, self.fat_length)
        struct.pack_into("<I", bs, 88, self.heap_offset)
        struct.pack_into("<I", bs, 92, self.cluster_count)
        struct.pack_into("<I", bs, 96, 2)
        struct.pack_into("<I", bs, 100, self.serial)
        struct.pack_into("<H", bs, 104, 0x0100)
        struct.pack_into("<H", bs, 106, 0)
        bs[108] = self.bps_shift
        bs[109] = self.spc_shift
        bs[110] = 1
        bs[111] = 0x80
        bs[112] = 0
        bs[510:512] = b"\x55\xaa"
        region[0 : self.bps] = bs
        # 校验和覆盖 0..10 扇区；跳过 VolumeFlags(106..107) 与 PercentInUse(112)
        checksum = 0
        for i in range(11 * self.bps):
            if i in (106, 107, 112):
                continue
            checksum = (((checksum & 1) << 31) | (checksum >> 1)) + region[i]
            checksum &= 0xFFFFFFFF
        checksum_sector = struct.pack("<I", checksum) * (self.bps // 4)
        region[11 * self.bps : 12 * self.bps] = checksum_sector[: self.bps]
        self.buf[0 : 12 * self.bps] = region
        self.buf[12 * self.bps : 24 * self.bps] = region

    def build(self) -> bytes:
        def visit(d: _Dir) -> None:
            for child in [x for x in self._dirs if x.parent is d and not x.is_root]:
                visit(child)
            self._finalize_dir(d)

        visit(self.root)
        # 分配位图
        bitmap = bytearray(math.ceil(self.cluster_count / 8))
        for c in self.used:
            if 2 <= c < 2 + self.cluster_count:
                bit = c - 2
                bitmap[bit // 8] |= 1 << (bit % 8)
        self.buf[self.cluster_offset(3) : self.cluster_offset(3) + len(bitmap)] = bitmap
        # FAT 表（根目录与位图目录单簇结束；NoFatChain 的连续文件不依赖 FAT）
        fat_off = self.fat_offset * self.bps
        self.buf[fat_off : fat_off + len(self.fat)] = self.fat
        self._write_boot()
        return bytes(self.buf)