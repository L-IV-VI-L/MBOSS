"""导入、整榜展示和原件下载分开授权；榜内人员及原件只在整榜归属范围内可读。"""

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .external_rank_models import ExternalHostRank

RESOURCE = "pm.host_external_rank"
WRITE = (
    "project_id",
    "source_code",
    "metric",
    "period_start",
    "period_end",
    "filename",
    "content",
    "rankings",
    "reason",
)
LABELS = {
    "id": "版本编号",
    "project_id": "品牌项目编号",
    "project_name": "品牌项目",
    "source_code": "数据来源编码",
    "source_name": "数据来源",
    "metric": "指标",
    "period_start": "开始日",
    "period_end": "结束日",
    "revision_no": "版次",
    "filename": "原件名称",
    "content": "榜单原件",
    "rankings": "主播与名次",
    "reason": "换版依据",
    "confirmed_at": "确认时间",
}
EXTERNAL_RANK = form_resource(
    "host_external_rank",
    "主播外部排名",
    ExternalHostRank,
    "/pm/host-external-ranks",
    LABELS,
    department_path="department_id",
    writable=WRITE,
    extra_actions=(ActionSpec("download", "下载榜单原件"),),
)
