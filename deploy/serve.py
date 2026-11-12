"""只从进程环境启动生产 Waitress；不执行迁移、目录同步或账号初始化。

本进程只监听回环地址，前端入口必须先完成 HTTPS 终止并保留 Host。
固定 https scheme，不信任任何客户端代理头；不能直接作为公网 HTTP 服务。
"""

import argparse
from importlib.metadata import version
import os
from pathlib import Path
import re
import sys
import tempfile

# 发布目录按只读内容核验，缓存必须禁止，不能把运行生成文件补进清单。
sys.dont_write_bytecode = True

try:
    from .runtime import runtime_lease, safe_directory
    from .release import verify_release
except ImportError:
    from runtime import runtime_lease, safe_directory
    from release import verify_release


def preflight(release, runtime):
    """核对数据目录分离、生产设置及迁移状态，准备日志/缓冲目录但不修改业务表。"""
    if runtime.is_relative_to(release) or release.is_relative_to(runtime):
        raise ValueError('代码与运行数据目录必须分离。')
    verify_release(release)
    verify_versions(release)
    for name in ('logs', 'tmp', 'uploads/private-files', 'exports'):
        safe_directory(runtime / name).mkdir(parents=True, exist_ok=True)
    # Waitress 超出缓冲阈值后的临时文件也归入受限运行目录。
    tempfile.tempdir = str(runtime / 'tmp')
    sys.path.insert(0, str(release / 'backend'))
    os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.prod'
    import django
    django.setup()
    from django.core.checks import run_checks
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    problems = run_checks(include_deployment_checks=True)
    # 域名尚未确认，不能擅自对子域启用 HSTS 或申请 preload；保留这两项提示。
    deferred = {'security.W005', 'security.W021'}
    if any(item.level >= 30 and item.id not in deferred for item in problems):
        raise RuntimeError('生产配置检查未通过，执行 manage.py check --deploy 查看检查编号。')
    if any(item.id in deferred for item in problems):
        print('Deferred domain decisions: security.W005 / security.W021 (HSTS subdomains/preload).')
    executor = MigrationExecutor(connection)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise RuntimeError('存在未应用迁移，启动拒绝；先按维护流程审查迁移。')
    connection.close()


def verify_versions(release):
    """启动使用锁定 Python 系列和全部后端发行包版本，不在服务器自动解析升级。"""
    if sys.version_info[:2] != (3, 13):
        raise RuntimeError('生产进程要求 Python 3.13。')
    locked = re.findall(r'^([A-Za-z0-9_-]+)==([^\s\\]+)', (release / 'backend/requirements.lock.txt').read_text(encoding='utf-8'), re.MULTILINE)
    if not locked or any(version(name) != expected for name, expected in locked):
        raise RuntimeError('安装依赖与发布锁定文件不一致。')


def main():
    """单进程、四线程；服务管理器负责生命周期，本入口不注册系统服务。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8001)
    parser.add_argument('--check', action='store_true', help='检查后退出，不监听端口')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('端口须在 1024～65535。')
    release = Path(__file__).resolve().parents[1]
    runtime = safe_directory(os.environ.get('MBOSS_RUNTIME_ROOT', ''))
    # 在创建租约文件之前拒绝目录重叠，失败检查不能污染发布目录。
    if runtime.is_relative_to(release) or release.is_relative_to(runtime):
        raise ValueError('代码与运行数据目录必须分离。')
    with runtime_lease(runtime):
        preflight(release, runtime)
        if args.check:
            print('Production preflight passed; no migrations or seed writes performed.')
            return
        from config.wsgi import application
        from waitress import serve
        serve(application, host='127.0.0.1', port=args.port, threads=4, url_scheme='https',
              clear_untrusted_proxy_headers=True, trusted_proxy=None,
              max_request_body_size=10 * 1024 * 1024, max_request_header_size=16 * 1024,
              connection_limit=32, channel_timeout=60, expose_tracebacks=False,
              ident='MBOSS')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # CLI 不打印异常原文和环境，数据库连接错误也不会泄露凭证。
        print(f'启动失败（{type(error).__name__}），请核对配置、迁移和运行目录。', file=sys.stderr)
        sys.exit(1)
