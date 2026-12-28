import operator
import os
import secrets
import stat
from pathlib import Path
from typing import Any

import orjson

from oldman.logging import get_logger

logger = get_logger(__name__)


def atomic_write(
    path: str | os.PathLike[str],
    data: bytes | str,
    *,
    follow_symlinks: bool,
    new_file_mode: int = 0o666,
) -> os.stat_result:
    """Replace a file's contents in one step: readers see the old file or the new one, never half of it.

    The contents go to a uniquely named sibling first and are then moved over the target, so a
    crash leaves the old file intact and two writers never share a temporary file. The temporary
    file reaches the disk before the rename and the directory after it, so a power loss leaves
    either the old contents or the new ones, not an empty file.

    Permissions: an existing file keeps its mode; a new one is created with ``new_file_mode``
    through the umask, like ``open()`` — pass ``0o600`` for a file that holds secrets. Setting the
    mode on a filesystem without permissions is logged, not fatal. Missing parent directories are
    created; ``str`` data is written as UTF-8.

    Returns the ``stat`` of the file this call wrote, taken from its own handle: a caller that
    records it (to notice later changes) never mistakes a file another writer swapped in right
    after the rename for its own.

    ``follow_symlinks`` has no default because the caller has to decide what a link at ``path``
    means. True writes the file the link points to - next to it, then over it - and keeps the link,
    as writing through the link did: settings files several services share by linking to one.
    The replaced file then belongs to the user who wrote it. False replaces the link itself with
    a regular file, for callers that refuse links anyway (the static files collector).
    """
    target = Path(os.path.realpath(path)) if follow_symlinks else Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    try:
        existing_mode: int | None = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        existing_mode = None
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(8)}.tmp")
    # A new target is created with new_file_mode through the umask, as open() would. Replacing an
    # existing one starts owner-only and takes the target's mode before any content is written.
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, new_file_mode if existing_mode is None else 0o600)
    try:
        with os.fdopen(descriptor, "wb") as file:
            if existing_mode is not None:
                _copy_mode(file.fileno(), existing_mode, temporary)
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
            written = os.fstat(file.fileno())
        temporary.replace(target)
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # The original failure is what the caller needs; a leftover temporary file is only logged.
            logger.warning("Could not remove temporary file %s", temporary, exc_info=True)
        raise
    _fsync_directory(target.parent)
    return written


def parse_file_mode(value: object, setting: str) -> int:
    """Read the permissions of a file as octal: the text "0o640" or "640", or the integer 0o640.

    权限总是写成八进制，所以文本按八进制读。文件用不上 setuid、setgid 和 sticky 位，大于 0o777 的整数
    多半是漏写 0o 的 640 或 644，直接报错。``setting`` 是设置的名称，写进错误信息。
    """
    try:
        mode = int(value, 8) if isinstance(value, str) else operator.index(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError(f"{setting} is an octal mode such as 0o660: {value!r}") from None
    if not 0 <= mode <= 0o777:
        raise ValueError(f"{setting} is an octal mode from 0o000 to 0o777, written like 0o660: {value!r}")
    return mode


def create_temporary_file(directory: int, prefix: str, mode: int | None) -> tuple[int, str]:
    """Create a new file in an open directory; return its descriptor, open for writing, and its name.

    给“先写临时文件、再改名发布”的代码用：改名不改变权限，所以权限在这里就定好。``mode`` 为 None 时照 umask，
    和 ``open()`` 一样；否则不管 umask，正好是 ``mode``，文件系统不支持时抛 OSError。``tempfile.mkstemp``
    固定用 0600，发布出来的文件别的账号就读不到。``directory`` 是目录的描述符，目录被换掉也不会写到别处。
    """
    name = f"{prefix}{secrets.token_hex(8)}"
    descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else 0o600, dir_fd=directory)
    if mode is not None:
        try:
            os.fchmod(descriptor, mode)
        except BaseException:
            os.close(descriptor)
            os.unlink(name, dir_fd=directory)
            raise
    return descriptor, name


def _copy_mode(descriptor: int, mode: int, temporary: Path) -> None:
    """Give the temporary file the target's mode; filesystems without permissions only log."""
    try:
        os.fchmod(descriptor, mode)
    except OSError:
        logger.warning("Could not set mode %s on %s", oct(mode), temporary, exc_info=True)


def _fsync_directory(directory: Path) -> None:
    """Flush the directory entry so the rename survives a power loss.

    The rename has already happened, so a failure here is logged rather than turning a completed
    write into an error.
    """
    try:
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        logger.warning("Could not flush directory %s", directory, exc_info=True)


def check_file_mtime(filename: str | os.PathLike[str], old_time: float | None) -> tuple[bool, float]:
    """文件的修改时间是否比 old_time 新；返回 (是否变了, 应当记下的修改时间)。

    old_time 为 None 表示第一次检查：记下当前修改时间，不算变化。文件不存在时抛 FileNotFoundError。
    只读一次文件元数据，是普通的同步调用——事件循环里频繁调用时放进 ``asyncio.to_thread``。
    """
    mtime = os.stat(filename).st_mtime
    if old_time is None:
        return False, mtime
    if mtime > old_time:
        return True, mtime
    return False, old_time


def load_json_file(file_path: str | os.PathLike[str]) -> Any | None:
    """读取 JSON 文件；文件不存在时返回 None。

    内容不是合法 JSON 时抛 ``orjson.JSONDecodeError``（ValueError 的子类），不返回 None：否则调用方会以为
    “没有文件”，接着写默认值把原文件覆盖掉。
    """
    try:
        content = Path(file_path).read_bytes()
    except FileNotFoundError:
        return None
    return orjson.loads(content)


def save_json_file(data: Any, file_path: str | os.PathLike[str]) -> None:
    """写成缩进两格的 UTF-8 JSON，整体替换原文件（见 atomic_write）；父目录不存在时创建，失败抛异常。"""
    atomic_write(file_path, orjson.dumps(data, option=orjson.OPT_INDENT_2), follow_symlinks=True)
