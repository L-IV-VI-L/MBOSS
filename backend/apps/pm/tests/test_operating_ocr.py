"""截图候选的数量单位、同名冲突与字段授权回归。"""
from django.test import SimpleTestCase
from apps.pm.services.operating_ocr import metric_rows


def line(text, top, left=20):
    return {"words":[{"text":text,"x":left,"y":top,"width":100,"height":20}]}


class ScreenshotReadTests(SimpleTestCase):
    def test_interval_units_conflicts_and_permissions(self):
        lines = [line("区间成交金额:1.5万元",0), line("广告消耗:0元",60), line("累计GMV:999",120)]
        rows = metric_rows(lines,"interval",["gmv","ad_spend"])
        self.assertEqual([r["value"] for r in rows],["15000.0","0"])
        self.assertEqual([r["key"] for r in metric_rows(lines,"interval",["gmv"])],["gmv"])
        rows = metric_rows(lines+[line("GMV:700",180)],"interval",["gmv"])
        self.assertEqual([r["value"] for r in rows],[None,None])

    def test_funnel_keeps_raw_units_and_explicit_missing(self):
        lines = [line("商品曝光人数",0),line("258",28),line("成交人数:0人",120),line("退款率:4.7%",220)]
        rows=metric_rows(lines,"funnel")
        self.assertEqual([(r["label"],r["value"],r["unit"]) for r in rows],
                         [("商品曝光人数","258",""),("成交人数","0","人"),("退款率","4.7","%")])

    def test_unread_and_ten_thousand_people(self):
        rows = metric_rows([line("商品点击人数", 0),line("直播间观看人数:1.25万人", 100)], "funnel")
        self.assertEqual([(r["raw"],r["value"],r["unit"]) for r in rows], [(None,None,""),("1.25","12500","万人")])
