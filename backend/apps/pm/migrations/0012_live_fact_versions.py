"""为原场次及参与段保留原物理主键并建立可追加的实播版本身份。"""

import uuid

import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def backfill_participant_keys(apps, schema_editor):
    """用旧有 64 位主键一一映射 UUID，分批更新且保留其余列。"""
    participant = apps.get_model("pm", "LiveParticipant")
    rows = participant.objects.using(schema_editor.connection.alias)
    last_pk = None
    while True:
        pending = rows.filter(participant_key__isnull=True)
        if last_pk is not None:
            pending = pending.filter(pk__gt=last_pk)
        batch = list(pending.only("pk", "participant_key").order_by("pk")[:1000])
        if not batch:
            return
        # UUID 高位保留为空，与新行使用的随机 UUID4 版本位不同。
        for row in batch:
            row.participant_key = uuid.UUID(int=row.pk % (2**64))
        rows.bulk_update(batch, ["participant_key"])
        last_pk = batch[-1].pk


def require_original_rows_before_reverse(apps, schema_editor):
    """回滚前验证旧单行身份约束可以恢复，先拒绝会破坏版本历史的回滚。"""
    alias = schema_editor.connection.alias
    session = apps.get_model("pm", "LiveSession").objects.using(alias)
    participant = apps.get_model("pm", "LiveParticipant").objects.using(alias)
    duplicate_participant = participant.values("session_id", "employee_id", "role_code", "joined_at").annotate(
        row_count=models.Count("pk"),
    ).filter(row_count__gt=1)
    if session.filter(revision_no__gt=1).exists() or participant.filter(revision_no__gt=1).exists() or duplicate_participant.exists():
        raise IrreversibleError("已存在实播修订或超出旧约束的参与事实，不能恢复单行身份。")


def _version_fields(model_name):
    return [
        migrations.AddField(model_name=model_name, name="revision_no", field=models.PositiveIntegerField(default=1)),
        migrations.AddField(model_name=model_name, name="correction_reason", field=models.TextField(blank=True, null=True)),
        migrations.AddField(
            model_name=model_name,
            name="supersedes",
            field=models.OneToOneField(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="successor", to=f"pm.{model_name}",
            ),
        ),
    ]


def _revision_shape(name):
    return models.CheckConstraint(
        condition=(
            models.Q(revision_no=1, supersedes__isnull=True, correction_reason__isnull=True)
            | (
                models.Q(revision_no__gt=1, supersedes__isnull=False, correction_reason__isnull=False)
                & ~models.Q(correction_reason="")
            )
        ),
        name=name,
    )


class Migration(migrations.Migration):
    # MySQL DDL 独立提交，回填按批次写入。执行时暂停旧应用的实播写入。
    atomic = False
    dependencies = [("pm", "0011_target_breakdown_room")]

    operations = [
        *_version_fields("livesession"),
        *_version_fields("liveparticipant"),
        migrations.AddField(
            model_name="liveparticipant", name="participant_key", field=models.UUIDField(editable=False, null=True),
        ),
        migrations.RunPython(backfill_participant_keys, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="liveparticipant", name="participant_key", field=models.UUIDField(default=uuid.uuid4, editable=False),
        ),
        migrations.AddConstraint(
            model_name="livesession",
            constraint=models.UniqueConstraint(fields=("session_key", "revision_no"), name="pm_lsession_identity_rev"),
        ),
        migrations.AddConstraint(model_name="livesession", constraint=_revision_shape("pm_lsession_revision_shape")),
        migrations.AlterField(model_name="livesession", name="session_key", field=models.CharField(max_length=64)),
        migrations.AddConstraint(
            model_name="liveparticipant",
            constraint=models.UniqueConstraint(fields=("participant_key", "revision_no"), name="pm_lpart_identity_rev"),
        ),
        migrations.AddConstraint(model_name="liveparticipant", constraint=_revision_shape("pm_lpart_revision_shape")),
        migrations.AddIndex(
            model_name="liveparticipant",
            index=models.Index(fields=("session", "employee", "role_code", "joined_at"), name="pm_participant_fact_lookup"),
        ),
        migrations.RemoveConstraint(model_name="liveparticipant", name="pm_participant_role_joined"),
        migrations.RunPython(migrations.RunPython.noop, require_original_rows_before_reverse),
    ]
