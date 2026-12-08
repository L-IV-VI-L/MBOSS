"""初始化两个 UV 漏斗共用的六种单场人数口径。使用版本标识区别于自定义同名指标。"""
from django.db import migrations


def install(apps, schema_editor):
    definition = apps.get_model("pm", "MetricDefinition")
    labels = {"exposed":"直播间曝光人数", "watched":"直播间观看人数", "product_seen":"商品曝光人数",
              "clicked":"商品点击人数", "ordered":"生单人数", "paid":"成交人数"}
    for code, name in labels.items():
        defaults = dict(name=name, unit_code="人", value_kind_code="INTEGER", aggregation_code="SUM",
            definition_text="单场来源所列的"+name+"。跨场按场累计，同一人参加不同场次会重复计入。")
        row, _ = definition.objects.get_or_create(metric_code="mboss_uv_"+code, definition_version="UV1", defaults=defaults)
        if any(getattr(row,key)!=value for key,value in defaults.items()):
            raise ValueError("既有自定义指标占用了 UV1 模板编号，请核对。")


class Migration(migrations.Migration):
    dependencies = [("pm","0028_project_exception_flow")]
    operations = [migrations.RunPython(install, migrations.RunPython.noop)]
