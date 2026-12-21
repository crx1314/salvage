"""对磁盘镜像或块设备的只读随机访问包装。"""

from __future__ import annotations

import hashlib
import io
import os
import stat
from typing import BinaryIO


class SourceError(ValueError):
    """无法读取源镜像或设备。"""


class ImageSource:
    """只读的字节源：支持内存字节、普通文件和块设备路径。

    对路径源始终用 ``rb`` 或 ``O_RDONLY`` 打开，整份扫描过程中不会进行任何写操作。
    """

    def __init__(self, data: bytes | None = None, path: str | None = None):
        if (data is None) == (path is None):
            raise SourceError("必须且只能提供 data 或 path 之一")
        self.path = path
        self._fh: BinaryIO | None = None
        self._mem: io.BytesIO | None = None
        if data is not None:
            self._mem = io.BytesIO(data)
            self.size = len(data)
        else:
            assert path is not None
            try:
                self._fh = open(path, "rb")
                st = os.fstat(self._fh.fileno())
                self.size = st.st_size
                if self.size == 0 and stat.S_ISBLK(st.st_mode):
                    # Linux 块设备 st_size 为 0，用 SEEK_END 获取容量（只读）
                    self.size = os.lseek(self._fh.fileno(), 0, os.SEEK_END)
            except OSError as exc:
                raise SourceError(f"无法只读打开源文件：{exc}") from exc

    def read_at(self, offset: int, length: int) -> bytes:
        if offset < 0:
            offset = 0
        if length <= 0 or offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        if self._mem is not None:
            self._mem.seek(offset)
            return self._mem.read(length)
        assert self._fh is not None
        try:
            self._fh.seek(offset)
            return self._fh.read(length)
        except OSError as exc:
            raise SourceError(f"读取源数据失败：{exc}") from exc

    def iter_chunks(self, chunk_size: int = 1024 * 1024):
        pos = 0
        while pos < self.size:
            chunk = self.read_at(pos, min(chunk_size, self.size - pos))
            if not chunk:
                break
            yield pos, chunk
            pos += len(chunk)

    def sha256(self) -> str:
        digest = hashlib.sha256()
        for _, chunk in self.iter_chunks(1024 * 1024):
            digest.update(chunk)
        return digest.hexdigest()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            finally:
                self._fh = None
        if self._mem is not None:
            self._mem.close()
            self._mem = None

    def __enter__(self) -> "ImageSource":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

class WindowSource:
    """把一个已有 ImageSource 的 [offset, offset+length) 区间包装成独立只读源。

    这样目录项恢复出的“删除文件前缀”可以直接交给与原始雕刻相同的格式解析器。
    """

    def __init__(self, parent: ImageSource, offset: int, length: int):
        self.parent = parent
        self.offset = max(0, int(offset))
        self.size = max(0, min(int(length), parent.size - self.offset))

    def read_at(self, offset: int, length: int) -> bytes:
        if offset < 0:
            offset = 0
        if length <= 0 or offset >= self.size:
            return b""
        return self.parent.read_at(self.offset + offset, min(length, self.size - offset))
