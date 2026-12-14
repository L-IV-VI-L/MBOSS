from django.core.exceptions import ValidationError
from django.db import models
from apps.infra.model_base import TimestampedModel


class CatalogCodeSequence(models.Model):
    """保存各组织主档取号范围的进度，删除未使用的主档也不回收已发编号。"""

    scope = models.CharField(max_length=64, primary_key=True)
    last_value = models.PositiveBigIntegerField(default=0)


class Department(TimestampedModel):
    code = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=64)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def clean(self):
        """沿上级链检查循环，防止部门树出现自引用或间接闭环。"""
        super().clean()
        # 已保存节点从自身开始判重；未保存节点尚无主键，只检查已有上级链。
        visited = {self.pk} if self.pk is not None else set()
        current = self.parent_id
        while current is not None:
            if current in visited:
                raise ValidationError({"parent": "部门层级不能形成循环。"})
            visited.add(current)
            current = Department.objects.filter(pk=current).values_list("parent_id", flat=True).first()

    def __str__(self):
        return self.name
