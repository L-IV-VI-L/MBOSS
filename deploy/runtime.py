"""运行目录和进程租约；维护工具与单个服务进程互斥，不能代替 Windows ACL。"""

from contextlib import contextmanager
from pathlib import Path
import os


def safe_directory(value):
    """拒绝相对路径、父目录跳转、符号链接和 Windows 目录联接。"""
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('目录必须为无跳转的绝对路径。')
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError('运行目录不能经过链接。')
    return path


@contextmanager
def runtime_lease(root):
    """持有同一字节的操作系统锁，进程退出释放；占用时维护和重复启动均拒绝。"""
    root = safe_directory(root)
    root.mkdir(parents=True, exist_ok=True)
    lock = root / 'service.lock'
    if lock.is_symlink() or lock.is_junction():
        raise ValueError('租约文件不能为链接。')
    with lock.open('a+b') as handle:
        if handle.tell() == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError('运行目录已被服务或维护任务占用。') from error
        try:
            yield root
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
