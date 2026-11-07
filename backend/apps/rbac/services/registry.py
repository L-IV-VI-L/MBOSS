"""从受版本管理的设置加载声明；不在应用启动时同步数据库。"""

from django.conf import settings
from django.utils.module_loading import import_string

from apps.rbac.services.declarations import CatalogError, build_catalog


def get_catalog():
    """加载设置中列出的 ModuleSpec，完整校验后返回只读目录。

    导入路径只来自服务端 MBOSS_MODULE_DECLARATIONS；不得传入请求参数。
    不缓存数据库开关，不执行回调或自动写表。
    """
    paths = settings.MBOSS_MODULE_DECLARATIONS
    if not isinstance(paths, tuple) or any(not isinstance(path, str) for path in paths):
        raise CatalogError("模块声明配置必须为导入路径 tuple。")
    declarations = []
    for path in paths:
        try:
            declarations.append(import_string(path))
        except (ImportError, AttributeError) as error:
            raise CatalogError("配置的模块声明无法加载。") from error
    return build_catalog(tuple(declarations))
