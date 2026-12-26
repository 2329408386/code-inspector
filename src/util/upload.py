"""导入代码：上传的压缩包或目录还原到临时目录，再提交为本地裸仓库的一个版本（见 git.commit_dir）。

上传的路径都要校验：不能是绝对路径或含 ..，跳过符号链接和 .git 等版本库目录；文件数和解压后的大小有上限。
"""
from __future__ import annotations

import shutil
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

ARCHIVES = (".zip", ".tar.gz", ".tgz", ".tar")
SKIP_DIRS = {".git", ".svn", ".hg"}
CHUNK = 1 << 20


class UploadError(ValueError):
    pass


class Limits:
    """一次导入的上限：文件数、解压后的总字节数。写入时累计，超出就停止。"""

    def __init__(self, max_files: int, max_bytes: int):
        self.max_files, self.max_bytes = max_files, max_bytes
        self.files = self.bytes = 0

    def add(self, size: int) -> None:
        self.bytes += size
        if self.bytes > self.max_bytes:
            raise UploadError(f"代码解压后超过 {self.max_bytes >> 20} MB 的上限")

    def count(self) -> None:
        self.files += 1
        if self.files > self.max_files:
            raise UploadError(f"文件数超过 {self.max_files} 个的上限")


def safe_path(name: str) -> PurePosixPath | None:
    """上传的相对路径；版本库目录下的文件返回 None（跳过），不安全的路径直接拒绝。"""
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise UploadError(f"不安全的路径：{name}")
    return None if SKIP_DIRS & set(path.parts) else path


def write_file(root: Path, name: str, source: BinaryIO, limits: Limits) -> None:
    """把一个文件写到 root/name，同时累计大小。"""
    path = safe_path(name)
    if path is None:
        return
    limits.count()
    target = root.joinpath(*path.parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        while chunk := source.read(CHUNK):
            limits.add(len(chunk))
            out.write(chunk)


def extract(archive: BinaryIO, filename: str, root: Path, limits: Limits) -> None:
    """解压 zip / tar.gz / tgz / tar 到 root，只取普通文件（跳过目录、符号链接、设备文件）。"""
    name = filename.lower()
    if not name.endswith(ARCHIVES):
        raise UploadError(f"不支持的压缩包格式：{filename}（支持 {' / '.join(ARCHIVES)}）")
    try:
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    is_link = (info.external_attr >> 16) & 0o170000 == 0o120000
                    if not info.is_dir() and not is_link:
                        with zf.open(info) as source:
                            write_file(root, info.filename, source, limits)
        else:
            with tarfile.open(fileobj=archive, mode="r:*") as tf:
                for member in tf:
                    if member.isfile():
                        write_file(root, member.name, tf.extractfile(member), limits)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as exc:
        raise UploadError(f"压缩包无法解压：{exc}") from exc


def project_root(root: Path) -> Path:
    """只有一个顶层目录时（压缩包常见的打包方式、选目录上传）以它为项目根目录。"""
    entries = list(root.iterdir())
    if not entries:
        raise UploadError("没有可导入的文件")
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else root


def file_count(root: Path) -> int:
    return sum(1 for p in root.rglob("*") if p.is_file())


def remove(repo: Path) -> None:
    shutil.rmtree(repo, ignore_errors=True)
