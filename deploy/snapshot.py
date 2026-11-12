"""离线数据库与私有文件快照；恢复入口仅用于新建、最小授权的隔离演练库。

所有写入者必须停止并使用同一运行租约；摘要只校验完整性，不认证备份来源。
MySQL 凭证经调用方受 ACL 保护的 option file 传入，不进入参数、清单或日志。
"""

from hashlib import file_digest
import json
from pathlib import Path
import re
import shutil
import subprocess

from .runtime import runtime_lease, safe_directory


def digest(path):
    """分块计算文件摘要，备份大小不受进程内存上限影响。"""
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def mysql_tool(binary, options, arguments, *, source=None, destination=None):
    """不借用系统 my.cnf，不打印 MySQL stderr（其中可能带 SQL 和字段值）。"""
    result = subprocess.run([str(binary), f'--defaults-file={options}', '--no-login-paths', *arguments],
                            stdin=source, stdout=destination or subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=180)
    if result.returncode:
        raise RuntimeError('MySQL 快照命令失败，未输出底层 SQL 或凭证。')


def verify_snapshot(folder):
    """验证封闭文件集合，禁止额外文件、路径跳转和任何链接。"""
    folder = safe_directory(folder)
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('format') != 1 or not isinstance(manifest.get('files'), dict):
        raise ValueError('快照清单格式无效。')
    actual = {}
    for path in folder.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('快照不能包含链接。')
        if path.is_file() and path != folder / 'manifest.json':
            name = path.relative_to(folder).as_posix()
            if name != 'database.sql' and not re.fullmatch(r'files/[a-f0-9]{64}', name):
                raise ValueError('快照包含未声明类型。')
            actual[name] = digest(path)
    if actual != manifest['files'] or 'database.sql' not in actual:
        raise ValueError('快照摘要或文件集合不匹配。')
    return manifest


def create_snapshot(*, runtime, output, database, mysql_bin, options):
    """同一租约内导出 InnoDB 逻辑快照并复制私有对象，不备份日志/缓冲/密钥。"""
    runtime, output = safe_directory(runtime), safe_directory(output)
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', database):
        raise ValueError('数据库标识不符合约定。')
    if output.exists() or output.is_relative_to(runtime) or runtime.is_relative_to(output):
        raise ValueError('快照须存入与运行目录分离的新目录。')
    with runtime_lease(runtime):
        private = safe_directory(runtime / 'uploads/private-files')
        blobs = list(private.iterdir()) if private.exists() else []
        for blob in blobs:
            if not re.fullmatch(r'[a-f0-9]{64}', blob.name) or not blob.is_file() or blob.is_symlink() or blob.is_junction():
                raise ValueError('私有目录存在未知对象，不能静默遗漏。')
        # 当前只有私有文件一种上传对象，未来新增存储必须先扩展备份契约。
        for path in (runtime / 'uploads').rglob('*'):
            if path.is_symlink() or path.is_junction() or path.is_file() and path.parent != private:
                raise ValueError('存在未支持的上传内容。')
        output.mkdir(parents=True)
        (output / 'files').mkdir()
        with (output / 'database.sql').open('xb') as destination:
            mysql_tool(Path(mysql_bin) / 'mysqldump.exe', options, [
                '--single-transaction', '--quick', '--no-tablespaces', '--set-gtid-purged=OFF',
                '--skip-add-drop-table', '--skip-lock-tables', '--hex-blob', '--default-character-set=utf8mb4',
                database,
            ], destination=destination)
        for blob in blobs:
            shutil.copyfile(blob, output / 'files' / blob.name)
        files = {path.relative_to(output).as_posix(): digest(path) for path in output.rglob('*') if path.is_file()}
        (output / 'manifest.json').write_text(json.dumps({'format': 1, 'database': database, 'files': files}, indent=2) + '\n', encoding='utf-8')
        verify_snapshot(output)


def restore_rehearsal(*, snapshot, runtime, database, mysql_bin, options, connection):
    """仅接受空隔离库和空运行目录，调用方须提供只可访问该库的新账号。

    不提供覆盖生产库、已有文件或通用 SQL 执行开关；失败后由夹具回收新库。
    """
    if not re.fullmatch(r'mboss_restore_test_[a-f0-9]{12}', database):
        raise ValueError('恢复目标必须是本次新建的演练库。')
    runtime = safe_directory(runtime)
    if runtime.exists():
        raise ValueError('恢复目标运行目录必须不存在。')
    if not connection.get_autocommit():
        raise ValueError('恢复核验连接必须自动提交，不能沿用导入 DDL 前的读事务。')
    verify_snapshot(snapshot)
    with connection.cursor() as cursor:
        cursor.execute('SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=%s', (database,))
        if cursor.fetchone()[0]:
            raise ValueError('恢复目标数据库必须为空。')
    with runtime_lease(runtime):
        private = runtime / 'uploads/private-files'
        private.mkdir(parents=True)
        with (snapshot / 'database.sql').open('rb') as source:
            mysql_tool(Path(mysql_bin) / 'mysql.exe', options, ['--binary-mode=1', '--default-character-set=utf8mb4', database], source=source)
        for path in (snapshot / 'files').iterdir():
            shutil.copyfile(path, private / path.name)
