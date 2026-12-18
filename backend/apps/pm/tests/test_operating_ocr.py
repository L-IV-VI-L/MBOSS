"""截图候选的数量单位、同名冲突与字段授权回归。"""
from django.test import SimpleTestCase
from apps.pm.services.operating_ocr import metric_rows, registration_rows


def line(text, top, left=20):
    return {"words":[{"text":text,"x":left,"y":top,"width":100,"height":20}]}


class ScreenshotReadTests(SimpleTestCase):
    def test_compass_uses_only_the_two_named_cards(self):
        # 室内累计支付、异常交易、右侧近五分钟和图表浮层金额不能填到个人 GMV 或消耗。
        lines = [line("直播间成交金额", 50), line("￥6，230", 80),
                 line("直播间用户支付金额", 50, 160), line("¥5,910.12", 80, 160),
                 line("投放消耗（店铺绑定）", 50, 320), line("¥1,925·61", 80, 320),
                 line("千次观看用户支付金额", 50, 470), line("¥320.50", 80, 470),
                 line("直播间成交金额（含异常交易）", 126), line("¥6,550", 160),
                 line("成交金额:15", 410), line("投放消耗:10", 440)]
        self.assertEqual([(r["key"], r["value"]) for r in registration_rows(lines)],
                         [("gmv", "6230.00"), ("ad_spend", "1925.61")])
        self.assertEqual(registration_rows(lines[2:]), [])
        self.assertEqual(registration_rows(lines + [line("直播间成交金额", 260)]), [])
        self.assertIsNone(registration_rows([lines[0], *lines[2:]])[0]["value"])

    def test_compass_rechecks_pixels_by_position_and_respects_ambiguity(self):
        lines = [line("直播间成交金额", 12), line("¥15,123", 41), line("¥5,529.81", 40, 302),
                 dict(line("投放消耗(店绑定)", 13, 301), scan=1)]
        for scan, amount in enumerate(("¥5,529.81", "¥5,329.81", "¥5,329.81", "¥5,329.81"), 1):
            lines.extend([dict(line("￥15，123", 41), scan=scan), dict(line(amount, 40, 302), scan=scan)])
        self.assertEqual([r["value"] for r in registration_rows(lines)], ["15123.00", "5329.81"])
        self.assertIsNone(registration_rows(lines[:-2])[1]["value"])
        self.assertEqual([r["value"] for r in registration_rows([line("GMV:326.15", 0), line("投放消耗:0", 60)])],
                         ["326.15", "0"])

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
