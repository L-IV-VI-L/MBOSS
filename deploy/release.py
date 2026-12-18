"""构建可校验的发布目录：白名单复制源码和前端产物，排除凭证/运行数据。

目标必须不存在，不覆盖已发布内容；清单用于完整性核对，不等同于数字签名。
"""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import shutil
import subprocess
import sys

# 在包内执行 --verify 也不能先向包内写入导入缓存。
sys.dont_write_bytecode = True

ASSISTANT_ENTRY = 'backend/apps/assistant/services/conversations.py'
ASSISTANT_MANUAL = 'backend/apps/assistant/manual.md'

try:
    from .runtime import safe_directory
except ImportError:
    from runtime import safe_directory


def digest(path):
    """流式计算摘要，避免大产物整份驻留内存。"""
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def source_files(root):
    """发布不使用 git 全量归档，未提交运行数据也不能混入产物。"""
    excluded = {'.venv', '__pycache__', 'tests', 'node_modules', 'dist'}
    for name in ('backend', 'deploy'):
        for path in (root / name).rglob('*'):
            relative = path.relative_to(root)
            if any(part in excluded or part.startswith('.') for part in relative.parts):
                continue
            # Windows 本机识别依赖这一份随代码发布的脚本，按完整路径纳入清单。
            ocr_worker = relative.as_posix() == 'backend/apps/pm/services/gsv_ocr_engine.ps1'
            # 使用助手在运行时直接读取同源手册，只放行这一份 Markdown。
            assistant_manual = relative.as_posix() == ASSISTANT_MANUAL
            if path.is_file() and (ocr_worker or assistant_manual or path.suffix == '.py'
                                   or path.name in {'README.md', 'requirements.txt', 'requirements.lock.txt'}):
                if path.name.startswith('test_'):
                    continue
                yield path, relative
    for path in (root / 'frontend/dist').rglob('*'):
        if path.is_file():
            relative = path.relative_to(root / 'frontend/dist')
            if any(part.startswith('.') for part in relative.parts) or path.suffix not in {'.html', '.js', '.css', '.svg', '.png', '.ico', '.woff', '.woff2'}:
                raise ValueError('前端构建包含未允许发布的文件。')
            yield path, Path('web') / relative
    for name in ('package.json', 'package-lock.json'):
        yield root / 'frontend' / name, Path('frontend') / name
    # 随包携带本机/生产入口说明，不把业务调研或历史交接资料混入发布包。
    for guide in ('local-deployment.md', 'windows-server-native-deployment.md',
                  'deploy-on-another-computer.md', 'scheduling-upgrade.md'):
        yield root / 'docs' / guide, Path('docs') / guide
    yield root / 'deploy/Caddyfile', Path('deploy/Caddyfile')


def require_runtime_files(paths):
    """发布携带问答服务时，手册是运行资源，不允许用自洽但缺文件的清单蒙混。"""
    if ASSISTANT_ENTRY in paths and ASSISTANT_MANUAL not in paths:
        raise ValueError('发布包含使用助手却没有运行手册。')


def verify_release(folder):
    """拒绝漏文件、多文件、链接和摘要变化；清单不包含密码或环境文件。"""
    folder = safe_directory(folder)
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('format') != 1 or not isinstance(manifest.get('files'), dict):
        raise ValueError('发布清单格式不受支持。')
    expected = manifest['files']
    actual = {}
    for path in folder.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('发布目录包含链接。')
        if path.is_file() and path != folder / 'manifest.json':
            actual[path.relative_to(folder).as_posix()] = digest(path)
    if actual != expected or 'backend/manage.py' not in actual or 'web/index.html' not in actual:
        raise ValueError('发布目录清单不匹配。')
    require_runtime_files(actual)
    return manifest


def package(root, output):
    """调用方先构建；输出不存在时才创建，不执行迁移或复制任何运行目录。"""
    root, output = root.resolve(), safe_directory(output)
    if output.exists() or not (root / 'frontend/dist/index.html').is_file():
        raise ValueError('目标已存在或前端尚未构建。')
    candidates = list(source_files(root))
    require_runtime_files({relative.as_posix() for _, relative in candidates})
    for source, _ in candidates:
        for part in (source, *source.parents):
            if part.is_symlink() or part.is_junction():
                raise ValueError('发布源不能经过链接。')
    output.mkdir(parents=True)
    files = {}
    for source, relative in candidates:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files[relative.as_posix()] = digest(target)
    manifest = {'format': 1, 'project_version': '0.1.0', 'files': files}
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    verify_release(output)
    return output


def main():
    """使用项目锁定 Node 构建；验证已有发布包时不重新构建。"""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--output', type=Path)
    group.add_argument('--verify', type=Path)
    args = parser.parse_args()
    if args.verify:
        verify_release(args.verify.absolute())
    else:
        root = Path(__file__).resolve().parents[1]
        local_node = root / '.tools/node-v24.22.2-win-x64/node.exe'
        node = str(local_node) if local_node.is_file() else shutil.which('node')
        if not node or subprocess.check_output([node, '--version'], text=True).strip() != 'v24.22.2':
            raise RuntimeError('请将 Node 24.22.2 加入 PATH，再构建发布包。')
        # 直接调用同一 Node 下的入口，无需解析系统全局 npm 或改变版本。
        for entry, extra in (('vue-tsc/bin/vue-tsc.js', ['--noEmit']), ('vite/bin/vite.js', ['build'])):
            subprocess.run([str(node), str(root / 'frontend/node_modules' / entry), *extra], cwd=root / 'frontend', check=True)
        package(root, args.output.absolute())
    print('Release integrity verified.')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'发布检查失败（{type(error).__name__}）。', file=sys.stderr)
        sys.exit(1)
