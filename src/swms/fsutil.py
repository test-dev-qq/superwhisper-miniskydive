"""Small, owner-only filesystem helpers used by the bridge protocols."""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path
from typing import Optional

from .errors import UnsafePathError


def _current_uid() -> Optional[int]:
    getuid = getattr(os, "getuid", None)
    return int(getuid()) if callable(getuid) else None


def ensure_private_dir(path: Path) -> None:
    """Create *path* if necessary and require the final component to be a real directory.

    New directories are created with mode 0700. Existing directories are not
    chmodded or otherwise modified; they are accepted only when they are real
    directories owned by the current user.
    """
    target = Path(path)
    try:
        if not os.path.lexists(target):
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = target.lstat()
    except OSError as exc:
        raise UnsafePathError(f"cannot access private directory {target}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise UnsafePathError(f"unsafe directory {target}: not a real directory")
    uid = _current_uid()
    if uid is not None and info.st_uid != uid:
        raise UnsafePathError(f"unsafe directory {target}: owned by another user")


def _safe_filename(filename: str) -> str:
    if not filename or filename in (".", "..") or "/" in filename or "\\" in filename:
        raise UnsafePathError("unsafe protocol filename")
    return filename


def atomic_write_file(directory: Path, filename: str, data: bytes) -> Path:
    """Write *data* to a fresh 0600 file and atomically rename it into place."""
    name = _safe_filename(filename)
    folder = Path(directory)
    ensure_private_dir(folder)
    destination = folder / name
    tmp_path: Optional[Path] = None
    last_error: Optional[BaseException] = None
    for _ in range(4):
        tmp_path = folder / (".swms-tmp-" + secrets.token_hex(12))
        fd: Optional[int] = None
        try:
            fd = os.open(
                tmp_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with os.fdopen(fd, "wb") as handle:
                fd = None
                handle.write(data)
            os.replace(tmp_path, destination)
            return destination
        except FileExistsError as exc:
            last_error = exc
            continue
        except OSError as exc:
            last_error = exc
            raise UnsafePathError(f"cannot write {destination}: {exc}") from exc
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    raise UnsafePathError(f"cannot allocate a secure temporary file in {folder}: {last_error}")


def read_private_file(path: Path, *, max_bytes: int) -> Optional[bytes]:
    """Read a regular owner-owned file without following a symlink.

    Returns None when the file does not exist. Raises UnsafePathError for a
    symlink, non-regular file, foreign owner, size violation, or read failure.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    target = Path(path)
    try:
        before = target.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UnsafePathError(f"cannot inspect {target}: {exc}") from exc
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise UnsafePathError(f"unsafe file {target}: not a regular file")
    uid = _current_uid()
    if uid is not None and before.st_uid != uid:
        raise UnsafePathError(f"unsafe file {target}: owned by another user")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UnsafePathError(f"cannot open {target}: {exc}") from exc
    try:
        after = os.fstat(fd)
        if not stat.S_ISREG(after.st_mode):
            raise UnsafePathError(f"unsafe file {target}: not a regular file")
        if uid is not None and after.st_uid != uid:
            raise UnsafePathError(f"unsafe file {target}: owned by another user")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise UnsafePathError(f"file {target} exceeds the allowed size")
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise UnsafePathError(f"cannot read {target}: {exc}") from exc
    finally:
        os.close(fd)
