"""用显式指定的独立配置运行原生发布包，适用于交互终端或服务托管器。"""

import argparse
import os
from pathlib import Path
import runpy
import sys

sys.dont_write_bytecode = True
from dotenv import dotenv_values
from runtime import safe_directory


def main():
    """只从指定文件注入环境，管理命令和启动预检共用生产设置。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('action', choices=('manage', 'serve'))
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    release = Path(__file__).resolve().parents[1]
    if args.config.resolve().is_relative_to(release):
        parser.error('请将生产配置存放在发布包外的受保护目录。')
    if not args.config.is_file():
        parser.error('找不到指定配置。')
    values = dotenv_values(args.config, interpolate=False, encoding='utf-8-sig')
    runtime = safe_directory(values.get('MBOSS_RUNTIME_ROOT') or '')
    if runtime.is_relative_to(release) or release.is_relative_to(runtime):
        parser.error('运行目录与发布目录必须分开。')
    safe_directory(runtime / 'logs').mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **{k:v for k,v in values.items() if v is not None},
           'DJANGO_SETTINGS_MODULE':'config.settings.prod', 'PYTHONDONTWRITEBYTECODE':'1'}
    entry = 'backend/manage.py' if args.action == 'manage' else 'deploy/serve.py'
    os.environ.update(env)
    # 在托管器跟踪的同一进程内运行，停止服务时同时释放 Waitress 和运行目录锁。
    script = release / entry
    sys.path.insert(0, str(script.parent))
    sys.argv = [str(script), *args.arguments]
    runpy.run_path(str(script), run_name='__main__')
    return 0


if __name__ == '__main__':
    sys.exit(main())
