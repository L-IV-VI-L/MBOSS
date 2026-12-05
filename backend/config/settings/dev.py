import os
from pathlib import Path
from dotenv import load_dotenv

# 只有开发配置自动加载本地文件，已有进程环境变量优先。
load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)
from .base import *  # noqa: E402,F403
from config.env import boolean

DEBUG = boolean("DJANGO_DEBUG", True)
# 开发库可用模拟飞书响应办理完整工资试算，生产配置只保留正式出勤来源。
MBOSS_FEISHU_SIMULATION = boolean("MBOSS_FEISHU_SIMULATION", True)
ALLOWED_HOSTS = [host.strip() for host in os.environ.get(
    "DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1"
).split(",") if host.strip()]
