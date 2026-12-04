"""固定真实罗盘截图中两栏的识别形态，保护人工核对和指标隔离。"""

from unittest import TestCase
from unittest.mock import patch

from apps.pm.services.duty_ocr import recognize_payment_amounts
from apps.pm.services.gsv_ocr_amounts import candidate_amounts


def word(text, x, y, width, height):
    return {"words": [dict(text=text, x=x, y=y, width=width, height=height)]}


class DutyOcrTests(TestCase):
    @patch("apps.pm.services.duty_ocr.recognize_lines")
    def test_incomplete_left_column_never_borrows_right_or_becomes_gsv(self, recognize):
        lines = [
            word("直播间用户支付金额", 828, 354, 231, 25),
            word("￥1，28J", 835, 420, 218, 65),
            word("直播间用户支付金额（含异常交易）", 1399, 358, 396, 25),
            word("￥1，364", 1512, 427, 190, 56),
        ]
        recognize.return_value = lines
        self.assertEqual(recognize_payment_amounts(b"image"), {"PAY": None, "PAY_WITH_ANOMALIES": "1364"})
        self.assertEqual(candidate_amounts(lines), [])
        lines[1] = word("￥1，283", 835, 420, 218, 65)
        self.assertEqual(recognize_payment_amounts(b"image")["PAY"], "1283")

    @patch("apps.pm.services.duty_ocr.recognize_lines")
    def test_ambiguous_repeated_heading_requires_manual_review(self, recognize):
        recognize.return_value = [
            word("直播间用户支付金额", 10, 15, 160, 20), word("0", 75, 45, 20, 20),
            word("直播间用户支付金额", 320, 15, 160, 20), word("9", 385, 45, 20, 20),
        ]
        self.assertIsNone(recognize_payment_amounts(b"image")["PAY"])
