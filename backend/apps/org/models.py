from django.core.exceptions import ValidationError
from django.db import models
from apps.infra.model_base import TimestampedModel


class Department(TimestampedModel):
    code = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=64)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def clean(self):
        super().clean()
        visited = {self.pk} if self.pk is not None else set()
        current = self.parent_id
        while current is not None:
            if current in visited:
                raise ValidationError({"parent": "部门层级不能形成循环。"})
            visited.add(current)
            current = Department.objects.filter(pk=current).values_list("parent_id", flat=True).first()

    def __str__(self):
        return self.name
