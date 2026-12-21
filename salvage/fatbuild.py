"""生成合成 FAT32 磁盘镜像的构建器（用于演示样本与测试）。

它实现的是真实的 FAT32 引导扇区、FAT 表、目录项与长文件名（LFN），因此恢复引擎
并没有针对演示样本写任何特判。
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field


_SHORT_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$~!#%&-{}()@^'`")
_DOS_TIME = (18 << 11) | (30 << 5) | 0
_DOS_DATE = ((2026 - 1980) << 9) | (12 << 5) | 18


def _lfn_checksum(short11: bytes) -> int:
    total = 0
    for b in short11:
        total = (((total & 1) << 7) + (total >> 1) + b) & 0xFF
    return total


def _is_plain_short(name: str) -> bool:
    if name != name.upper() or name.count(".") != 1:
        return False
    stem, ext = name.split(".")
    return (
        1 <= len(stem) <= 8
        and 0 <= len(ext) <= 3
        and all(c in _SHORT_OK for c in stem)
        and all(c in _SHORT_OK for c in ext)
    )


def _split_name(name: str) -> tuple[bytes, str, bool]:
    """返回 (11 字节短名, 扩展名或空串, 是否需要 LFN)。"""
    if _is_plain_short(name):
        stem, ext = name.split(".")
        short11 = stem.ljust(8).encode("ascii") + ext.ljust(3).encode("ascii")
        return short11, "", False
    # 生成合法且唯一的短别名
    ext = ""
    if "." in name:
        raw_ext = name.rsplit(".", 1)[1].upper()
        if 0 < len(raw_ext) <= 3:
            ext = "".join(c for c in raw_ext if c in _SHORT_OK)
    return b"", ext, True


def _lfn_entries(name: str, short11: bytes) -> list[bytes]:
    units = list(struct.unpack("<%dH" % (len(name.encode("utf-16le")) // 2), name.encode("utf-16le")))
    chunks: list[list[int]] = []
    for i in range(0, len(units), 13):
        original = units[i : i + 13]
        chunk = original + [0xFFFF] * (13 - len(original))
        if len(original) < 13:
            chunk[len(original)] = 0x0000
        chunks.append(chunk)
    total = len(chunks)
    out: list[bytes] = []
    for idx, chunk in enumerate(chunks):
        entry = bytearray(32)
        entry[0] = (idx + 1) | (0x40 if idx == total - 1 else 0)
        entry[11] = 0x0F
        entry[12] = 0
        entry[13] = _lfn_checksum(short11)
        offsets = [1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30]
        for off, unit in zip(offsets, chunk):
            struct.pack_into("<H", entry, off, unit)
        out.append(bytes(entry))
    out.reverse()  # 目录中按逆序存放：高序号在前，序号 1 紧挨短目录项
    return out


def _encode_short(short11: bytes, attr: int, first_cluster: int, size: int) -> bytearray:
    entry = bytearray(32)
    entry[0:11] = short11
    entry[11] = attr
    entry[12] = 0
    # 创建/访问/修改时间统一为固定时间，保证演示镜像可复现
    struct.pack_into("<H", entry, 14, _DOS_TIME)
    struct.pack_into("<H", entry, 16, _DOS_DATE)
    struct.pack_into("<H", entry, 18, _DOS_DATE)
    struct.pack_into("<H", entry, 20, (first_cluster >> 16) & 0xFFFF)
    struct.pack_into("<H", entry, 22, _DOS_TIME)
    struct.pack_into("<H", entry, 24, _DOS_DATE)
    struct.pack_into("<H", entry, 26, first_cluster & 0xFFFF)
    struct.pack_into("<I", entry, 28, size)
    return entry


@dataclass
class _Dir:
    name: str
    parent: "_Dir | None"
    first_cluster: int
    clusters: list[int] = field(default_factory=list)
    entries: list[bytes] = field(default_factory=list)
    is_root: bool = False


class Fat32Builder:
    """在内存里构建一份 FAT32 卷镜像。"""

    def __init__(
        self,
        total_bytes: int,
        *,
        bytes_per_sector: int = 512,
        sectors_per_cluster: int = 1,
        reserved_sectors: int = 32,
        num_fats: int = 2,
        volume_label: str = "SALVAGE DEMO",
    ):
        if total_bytes % bytes_per_sector:
            total_bytes -= total_bytes % bytes_per_sector
        if total_bytes < 1024 * 1024:
            raise ValueError("镜像太小，至少 1 MiB")
        self.bps = bytes_per_sector
        self.spc = sectors_per_cluster
        self.cluster_size = bytes_per_sector * sectors_per_cluster
        self.reserved = reserved_sectors
        self.num_fats = num_fats
        self.total_sectors = total_bytes // bytes_per_sector
        self.total_bytes = total_bytes

        fat_size = 1
        while True:
            data_sectors = self.total_sectors - self.reserved - self.num_fats * fat_size
            clusters = data_sectors // self.spc
            needed = math.ceil((clusters + 2) * 4 / self.bps)
            if needed <= fat_size:
                break
            fat_size = needed
        self.fat_size = fat_size
        self.data_start_sector = self.reserved + self.num_fats * fat_size
        self.cluster_count = (self.total_sectors - self.data_start_sector) // self.spc
        self.max_cluster = self.cluster_count + 1
        self.data_offset = self.data_start_sector * self.bps

        self.buf = bytearray(self.total_bytes)
        self.fat = bytearray(self.fat_size * self.bps)
        self.fat[0:4] = struct.pack("<I", 0x0FFFFFF8)
        self.fat[4:8] = struct.pack("<I", 0x0FFFFFFF)
        self.reserved_clusters: set[int] = set()
        self.used: set[int] = set()
        self._next_auto = 3
        self._alias_counter = 1
        self.volume_label = volume_label.upper()[:11].ljust(11)

        self._write_boot()
        # 根目录固定在簇 2
        self.used.add(2)
        self._set_fat(2, 0x0FFFFFFF)
        self.root = _Dir(name="/", parent=None, first_cluster=2, clusters=[2], is_root=True)
        self._dirs: list[_Dir] = [self.root]

    # ---------- 底层 ----------
    def cluster_offset(self, cluster: int) -> int:
        return self.data_offset + (cluster - 2) * self.cluster_size

    def _set_fat(self, cluster: int, value: int) -> None:
        struct.pack_into("<I", self.fat, cluster * 4, value & 0x0FFFFFFF)

    def _cluster_n(self, size: int) -> int:
        return max(1, math.ceil(size / self.cluster_size))

    def _find_run(self, n: int, start: int | None = None, *, for_live: bool = False) -> list[int]:
        if n <= 0:
            return []
        if start is not None:
            if start < 3 or start + n - 1 > self.max_cluster:
                raise ValueError("指定的起始簇越界")
            run = list(range(start, start + n))
            for c in run:
                if c in self.used:
                    raise ValueError(f"簇 {c} 已被活文件占用")
            return run
        cursor = self._next_auto
        blocked = self.used | self.reserved_clusters
        while cursor + n - 1 <= self.max_cluster:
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

    def _mark_live_chain(self, clusters: list[int]) -> None:
        for i, c in enumerate(clusters):
            self.used.add(c)
            self._set_fat(c, clusters[i + 1] if i + 1 < len(clusters) else 0x0FFFFFFF)

    # ---------- 引导扇区 ----------
    def _write_boot(self) -> None:
        bs = bytearray(512)
        bs[0:3] = b"\xeb\x58\x90"
        bs[3:11] = b"MSWIN4.1"
        struct.pack_into("<H", bs, 11, self.bps)
        bs[13] = self.spc
        struct.pack_into("<H", bs, 14, self.reserved)
        bs[16] = self.num_fats
        bs[17:19] = b"\x00\x00"
        struct.pack_into("<H", bs, 19, 0)
        bs[21] = 0xF8
        struct.pack_into("<H", bs, 22, 0)
        struct.pack_into("<H", bs, 24, 32)
        struct.pack_into("<H", bs, 26, 64)
        struct.pack_into("<I", bs, 28, 0)
        struct.pack_into("<I", bs, 32, self.total_sectors)
        struct.pack_into("<I", bs, 36, self.fat_size)
        struct.pack_into("<H", bs, 40, 0)
        struct.pack_into("<H", bs, 42, 0)
        struct.pack_into("<I", bs, 44, 2)
        struct.pack_into("<H", bs, 48, 1)
        struct.pack_into("<H", bs, 50, 6)
        bs[64] = 0x80
        bs[66] = 0x29
        struct.pack_into("<I", bs, 67, 0x5A1A2026)
        bs[71:82] = self.volume_label.encode("ascii")
        bs[82:90] = b"FAT32   "
        bs[90:94] = b"\xfa\xf4\xeb\xfd"
        bs[510:512] = b"\x55\xaa"
        self.buf[0:512] = bs
        # 备份引导扇区（扇区 6）与 FSInfo（扇区 1、7）
        self.buf[6 * self.bps : 6 * self.bps + 512] = bs
        fsi = bytearray(512)
        fsi[0:4] = struct.pack("<I", 0x41615252)
        fsi[484:488] = struct.pack("<I", 0x61417272)
        fsi[488:492] = struct.pack("<I", 0xFFFFFFFF)
        fsi[492:496] = struct.pack("<I", self.data_start_sector)
        fsi[508:512] = struct.pack("<I", 0xAA550000)
        self.buf[1 * self.bps : 1 * self.bps + 512] = fsi
        self.buf[7 * self.bps : 7 * self.bps + 512] = fsi

    def _write_fs_count(self) -> None:
        free = max(0, self.cluster_count - len(self.used | self.reserved_clusters))
        for sector in (1, 7):
            off = sector * self.bps + 488
            struct.pack_into("<I", self.buf, off, free)
            struct.pack_into("<I", self.buf, off + 4, 3)

    # ---------- 目录 ----------
    def _prepare_name(self, name: str, force_lfn: bool = False) -> tuple[bytes, list[bytes], str]:
        short11, ext, need_lfn = _split_name(name)
        if short11 and not force_lfn:
            return short11, [], name
        if not ext and "." in name:
            raw_ext = name.rsplit(".", 1)[1].upper()
            ext = "".join(c for c in raw_ext if c in _SHORT_OK)[:3]
        alias = f"F{self._alias_counter:07d}"
        self._alias_counter += 1
        short11 = alias.encode("ascii") + ext.ljust(3).encode("ascii")
        return short11, _lfn_entries(name, short11), name

    def _append_entry(
        self,
        parent: _Dir,
        name: str,
        *,
        attr: int,
        first_cluster: int,
        size: int,
        deleted: bool = False,
        delete_style: str = "all",
        force_lfn: bool = False,
    ) -> None:
        short11, lfn, _ = self._prepare_name(name, force_lfn=force_lfn)
        lfn_entries = list(lfn)
        if deleted and delete_style == "all":
            lfn_entries = []
            for entry in lfn:
                b = bytearray(entry)
                b[0] = 0xE5
                lfn_entries.append(bytes(b))
        parent.entries.extend(lfn_entries)
        short = _encode_short(short11, attr, first_cluster, size)
        if deleted:
            short[0] = 0xE5
        parent.entries.append(bytes(short))

    def add_dir(self, parent: _Dir | None, name: str, *, start_cluster: int | None = None) -> _Dir:
        parent = self.root if parent is None else parent
        clusters = self._find_run(1, start_cluster, for_live=True)
        self.reserved_clusters.update(clusters)
        self._mark_live_chain(clusters)
        d = _Dir(name=name, parent=parent, first_cluster=clusters[0], clusters=clusters)
        self._dirs.append(d)
        self._append_entry(parent, name, attr=0x10, first_cluster=clusters[0], size=0)
        return d

    def add_file(
        self,
        parent: _Dir | None,
        name: str,
        data: bytes,
        *,
        deleted: bool = False,
        start_cluster: int | None = None,
        delete_style: str = "all",
        force_lfn: bool = False,
    ) -> list[int]:
        parent = self.root if parent is None else parent
        clusters = self._find_run(self._cluster_n(len(data)), start_cluster, for_live=not deleted)
        if deleted:
            self.reserved_clusters.update(clusters)
            self._write_data(data, clusters)
        else:
            self.reserved_clusters.update(clusters)
            self._write_data(data, clusters)
            self._mark_live_chain(clusters)
        self._append_entry(
            parent,
            name,
            attr=0x20,
            first_cluster=clusters[0],
            size=len(data),
            deleted=deleted,
            delete_style=delete_style,
            force_lfn=force_lfn,
        )
        return clusters

    def add_orphan(self, data: bytes, *, start_cluster: int) -> list[int]:
        """把一段没有目录项、FAT 也标记为空闲的数据写进镜像（模拟被格式化的残片）。"""
        clusters = self._find_run(self._cluster_n(len(data)), start_cluster, for_live=False)
        if any(c in self.used for c in clusters):
            raise ValueError("残片不能覆盖活文件")
        self.reserved_clusters.update(clusters)
        self._write_data(data, clusters)
        return clusters

    def _finalize_dir(self, d: _Dir) -> None:
        entries: list[bytes] = []
        if not d.is_root:
            dot = _encode_short(b".          ", 0x10, d.first_cluster, 0)
            parent_cluster = 0 if (d.parent is None or d.parent.is_root) else d.parent.first_cluster
            dotdot = _encode_short(b"..         ", 0x10, parent_cluster, 0)
            entries.extend([bytes(dot), bytes(dotdot)])
        entries.extend(d.entries)
        raw = b"".join(entries)
        need = self._cluster_n(len(raw))
        if need > len(d.clusters):
            extra = self._find_run(need - len(d.clusters), for_live=True)
            self.reserved_clusters.update(extra)
            d.clusters.extend(extra)
            self._mark_live_chain(d.clusters)
        self._write_data(raw, d.clusters)

    def build(self) -> bytes:
        """完成目录与 FAT 写入，并返回镜像字节。"""
        # 后序写入：子目录先写好，父目录项里引用的首簇已经确定
        def visit(d: _Dir) -> None:
            children = [x for x in self._dirs if x.parent is d and not x.is_root]
            for child in children:
                visit(child)
            self._finalize_dir(d)

        visit(self.root)
        self._write_fs_count()
        for i in range(self.num_fats):
            off = (self.reserved + i * self.fat_size) * self.bps
            self.buf[off : off + len(self.fat)] = self.fat
        return bytes(self.buf)

class Fat16Builder:
    """在内存里构建一份 FAT12 或 FAT16 卷镜像（用于兼容老式 SD / CF 卡测试）。

    与 Fat32Builder 相同的目录项 / LFN 编码，但根目录位于数据区之前的固定目录区，
    FAT 表分别按 12 位或 16 位打包。
    """

    def __init__(
        self,
        total_bytes: int,
        *,
        fat_bits: int = 16,
        bytes_per_sector: int = 512,
        sectors_per_cluster: int = 1,
        reserved_sectors: int = 1,
        num_fats: int = 2,
        root_entries: int = 512,
        volume_label: str = "LEGACY CARD",
    ):
        if fat_bits not in (12, 16):
            raise ValueError("fat_bits 只能是 12 或 16")
        if total_bytes % bytes_per_sector:
            total_bytes -= total_bytes % bytes_per_sector
        if total_bytes < 512 * 1024:
            raise ValueError("镜像太小，至少 512 KiB")
        self.fat_bits = fat_bits
        self.bps = bytes_per_sector
        self.spc = sectors_per_cluster
        self.cluster_size = bytes_per_sector * sectors_per_cluster
        self.reserved = reserved_sectors
        self.num_fats = num_fats
        self.root_entry_count = root_entries
        self.total_sectors = total_bytes // bytes_per_sector
        self.total_bytes = self.total_sectors * bytes_per_sector
        self.root_dir_sectors = math.ceil(root_entries * 32 / bytes_per_sector)
        self.root_dir_sector = self.reserved + self.num_fats * 1
        # 先粗算 fat_size，再不断收敛到自洽
        fat_size = 1
        while True:
            root_dir_sector = self.reserved + self.num_fats * fat_size
            data_start = root_dir_sector + self.root_dir_sectors
            clusters = (self.total_sectors - data_start) // self.spc
            if clusters < 16:
                raise ValueError("镜像太小，放不下足够的簇")
            needed = math.ceil(((clusters + 2) * fat_bits) / 8 / bytes_per_sector)
            if needed <= fat_size:
                break
            fat_size = needed
        self.fat_size = fat_size
        self.root_dir_sector = self.reserved + self.num_fats * fat_size
        self.data_start_sector = self.root_dir_sector + self.root_dir_sectors
        self.cluster_count = (self.total_sectors - self.data_start_sector) // self.spc
        if fat_bits == 12 and self.cluster_count >= 4085:
            raise ValueError("簇数过多，应使用 FAT16 构建器")
        if fat_bits == 16 and self.cluster_count < 4085:
            raise ValueError("簇数过少，请改用 fat_bits=12 或加大镜像")
        self.max_cluster = self.cluster_count + 1
        self.data_offset = self.data_start_sector * self.bps
        self.buf = bytearray(self.total_bytes)
        self.fat = bytearray(self.fat_size * self.bps)
        if fat_bits == 12:
            self.fat[0:3] = b"\xf8\xff\xff"
        else:
            struct.pack_into("<H", self.fat, 0, 0xFFF8)
            struct.pack_into("<H", self.fat, 2, 0xFFFF)
        self.reserved_clusters: set[int] = set()
        self.used: set[int] = set()
        self._next_auto = 2
        self._alias_counter = 1
        self.volume_label = volume_label.upper()[:11].ljust(11)
        self._write_boot()
        self.root = _Dir(name="/", parent=None, first_cluster=0, clusters=[], is_root=True)
        self._dirs: list[_Dir] = [self.root]

    def cluster_offset(self, cluster: int) -> int:
        return self.data_offset + (cluster - 2) * self.cluster_size

    def _set_fat(self, cluster: int, value: int) -> None:
        if self.fat_bits == 16:
            struct.pack_into("<H", self.fat, cluster * 2, value & 0xFFFF)
            return
        off = (cluster * 3) // 2
        old = self.fat[off] | (self.fat[off + 1] << 8)
        if cluster & 1:
            merged = (old & 0x000F) | ((value & 0xFFF) << 4)
        else:
            merged = (old & 0xF000) | (value & 0xFFF)
        self.fat[off] = merged & 0xFF
        self.fat[off + 1] = (merged >> 8) & 0xFF

    def _cluster_n(self, size: int) -> int:
        return max(1, math.ceil(size / self.cluster_size))

    def _find_run(self, n: int, start: int | None = None) -> list[int]:
        if n <= 0:
            return []
        if start is not None:
            if start < 2 or start + n - 1 > self.max_cluster:
                raise ValueError("指定的起始簇越界")
            run = list(range(start, start + n))
            if any(c in self.used for c in run):
                raise ValueError(f"簇 {c} 已被活文件占用")
            return run
        cursor = self._next_auto
        blocked = self.used | self.reserved_clusters
        while cursor + n - 1 <= self.max_cluster:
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

    def _mark_live_chain(self, clusters: list[int]) -> None:
        eoc = 0xFFF if self.fat_bits == 12 else 0xFFFF
        for i, c in enumerate(clusters):
            self.used.add(c)
            self._set_fat(c, clusters[i + 1] if i + 1 < len(clusters) else eoc)

    def _write_boot(self) -> None:
        bs = bytearray(512)
        bs[0:3] = b"\xeb\x3c\x90"
        bs[3:11] = b"MSWIN4.1"
        struct.pack_into("<H", bs, 11, self.bps)
        bs[13] = self.spc
        struct.pack_into("<H", bs, 14, self.reserved)
        bs[16] = self.num_fats
        struct.pack_into("<H", bs, 17, self.root_entry_count)
        struct.pack_into("<H", bs, 19, self.total_sectors if self.total_sectors < 65536 else 0)
        bs[21] = 0xF8
        struct.pack_into("<H", bs, 22, self.fat_size)
        struct.pack_into("<H", bs, 24, 63)
        struct.pack_into("<H", bs, 26, 255)
        struct.pack_into("<I", bs, 28, 0)
        struct.pack_into("<I", bs, 32, self.total_sectors if self.total_sectors >= 65536 else 0)
        bs[36] = 0x80
        bs[38] = 0x29
        struct.pack_into("<I", bs, 39, 0x5A1A2026)
        bs[43:54] = self.volume_label.encode("ascii")
        bs[54:62] = (f"FAT{self.fat_bits}".ljust(8)).encode("ascii")
        bs[510:512] = b"\x55\xaa"
        self.buf[0:512] = bs

    def _prepare_name(self, name: str, force_lfn: bool = False) -> tuple[bytes, list[bytes], str]:
        short11, ext, need_lfn = _split_name(name)
        if short11 and not force_lfn:
            return short11, [], name
        if not ext and "." in name:
            raw_ext = name.rsplit(".", 1)[1].upper()
            ext = "".join(c for c in raw_ext if c in _SHORT_OK)[:3]
        alias = f"F{self._alias_counter:07d}"
        self._alias_counter += 1
        short11 = alias.encode("ascii") + ext.ljust(3).encode("ascii")
        return short11, _lfn_entries(name, short11), name

    def _append_entry(
        self, parent: _Dir, name: str, *, attr: int, first_cluster: int, size: int,
        deleted: bool = False, start_cluster: int | None = None,
    ) -> None:
        # FAT12/16 短文件名的首簇只能放 16 位；测试镜像不会超过 65535 簇。
        short11, lfn, _ = self._prepare_name(name)
        lfn_entries = list(lfn)
        if deleted:
            lfn_entries = []
            for entry in lfn:
                b = bytearray(entry)
                b[0] = 0xE5
                lfn_entries.append(bytes(b))
        parent.entries.extend(lfn_entries)
        short = _encode_short(short11, attr, first_cluster & 0xFFFF, size)
        if deleted:
            short[0] = 0xE5
        parent.entries.append(bytes(short))

    def add_dir(self, parent: _Dir | None, name: str, *, start_cluster: int | None = None) -> _Dir:
        parent = self.root if parent is None else parent
        clusters = self._find_run(1, start_cluster)
        self.reserved_clusters.update(clusters)
        self._mark_live_chain(clusters)
        d = _Dir(name=name, parent=parent, first_cluster=clusters[0], clusters=clusters)
        self._dirs.append(d)
        self._append_entry(parent, name, attr=0x10, first_cluster=clusters[0], size=0)
        return d

    def add_file(
        self, parent: _Dir | None, name: str, data: bytes, *, deleted: bool = False,
        start_cluster: int | None = None,
    ) -> list[int]:
        parent = self.root if parent is None else parent
        clusters = self._find_run(self._cluster_n(len(data)), start_cluster)
        self.reserved_clusters.update(clusters)
        self._write_data(data, clusters)
        if not deleted:
            self._mark_live_chain(clusters)
        self._append_entry(
            parent, name, attr=0x20, first_cluster=clusters[0], size=len(data), deleted=deleted,
        )
        return clusters

    def add_orphan(self, data: bytes, *, start_cluster: int) -> list[int]:
        clusters = self._find_run(self._cluster_n(len(data)), start_cluster)
        if any(c in self.used for c in clusters):
            raise ValueError("残片不能覆盖活文件")
        self.reserved_clusters.update(clusters)
        self._write_data(data, clusters)
        return clusters

    def _finalize_dir(self, d: _Dir) -> None:
        entries: list[bytes] = []
        if not d.is_root:
            dot = _encode_short(b".          ", 0x10, d.first_cluster, 0)
            parent_cluster = 0 if (d.parent is None or d.parent.is_root) else d.parent.first_cluster
            dotdot = _encode_short(b"..         ", 0x10, parent_cluster, 0)
            entries.extend([bytes(dot), bytes(dotdot)])
        entries.extend(d.entries)
        raw = b"".join(entries)
        if d.is_root:
            region = self.root_entry_count * 32
            if len(raw) > region:
                raise ValueError("根目录条目超过上限")
            off = self.root_dir_sector * self.bps
            self.buf[off : off + len(raw)] = raw
            return
        need = self._cluster_n(len(raw))
        if need > len(d.clusters):
            extra = self._find_run(need - len(d.clusters))
            self.reserved_clusters.update(extra)
            d.clusters.extend(extra)
            self._mark_live_chain(d.clusters)
        self._write_data(raw, d.clusters)

    def build(self) -> bytes:
        def visit(d: _Dir) -> None:
            for child in [x for x in self._dirs if x.parent is d and not x.is_root]:
                visit(child)
            self._finalize_dir(d)

        visit(self.root)
        for i in range(self.num_fats):
            off = (self.reserved + i * self.fat_size) * self.bps
            self.buf[off : off + len(self.fat)] = self.fat
        return bytes(self.buf)


def Fat12Builder(total_bytes: int, **kwargs) -> Fat16Builder:
    return Fat16Builder(total_bytes, fat_bits=12, root_entries=kwargs.pop("root_entries", 224), **kwargs)
