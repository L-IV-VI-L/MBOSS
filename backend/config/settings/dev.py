import os
from pathlib import Path
from dotenv import load_dotenv

# 只有开发配置自动加载本地文件，已有进程环境变量优先。
load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)
from .base import *  # noqa: E402,F403
from config.env import boolean

DEBUG = boolean("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [host.strip() for host in os.environ.get(
    "DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1"
).split(",") if host.strip()]
