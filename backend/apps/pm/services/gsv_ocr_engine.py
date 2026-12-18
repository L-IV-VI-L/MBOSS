"""将已校验的个人 GSV 截图送往本机中文 OCR，只在进程内交换图片和词框。"""

import json
import os
from pathlib import Path
import subprocess
from threading import BoundedSemaphore


class OcrUnavailable(Exception):
    """当前服务器缺少识别能力、正在忙或未及时响应，员工可以继续手填。"""


class OcrImageError(Exception):
    """截图无法解码，或图片尺寸、文字数量超出本机识别范围。"""


# 每个 Web 进程限制同时解码的大图数，不让排队占满业务线程。
_workers = BoundedSemaphore(2)
_script = Path(__file__).with_suffix(".ps1")
_timeout_seconds = 15


def recognize_lines(content: bytes, *, registration=False) -> list[dict]:
    """返回原图上的文本和词框。仅场次登记需要额外复读罗盘的顶部金额卡。"""
    if not content or len(content) > 4 * 1024 * 1024:
        raise OcrImageError()
    if os.name != "nt" or not _workers.acquire(blocking=False):
        raise OcrUnavailable()
    try:
        # 使用系统自带 Windows PowerShell 5.1 的 .NET Framework WinRT 投影。
        executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(_script)]
        if registration:
            command.append("-Registration")
        process = subprocess.run(
            command,
            input=content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=_timeout_seconds, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if process.returncode == 2:
            raise OcrImageError()
        if process.returncode != 0:
            raise OcrUnavailable()
        return json.loads(process.stdout)
    except (OSError, KeyError, subprocess.TimeoutExpired, ValueError):
        # 日志、异常、命令行均不回显图片内容及识别文字。
        raise OcrUnavailable() from None
    finally:
        _workers.release()
