# -*- coding: utf-8 -*-
"""
金额工具的边界值测试。

这里每一条用例都来自**真实会算错的场景**，不是凑数的随机数。
随机数测不出这类问题——只有落在 .xx5 边界上的金额才会触发。

运行：cd backend && python -m unittest kit.test_money -v
"""

import json
import unittest
from decimal import Decimal

from kit.money import (
    CENT, d, round_money, add, sub, mul, div,
    sum_money, percent_of, allocate, is_zero, fmt,
)


class TestRejectFloat(unittest.TestCase):
    """float 必须在入口被拒绝，而不是被悄悄转换"""

    def test_float_rejected(self):
        with self.assertRaises(TypeError):
            d(8500.03)

    def test_bool_rejected(self):
        with self.assertRaises(TypeError):
            d(True)

    def test_str_accepted(self):
        self.assertEqual(d("8500.03"), Decimal("8500.03"))

    def test_thousand_separator_accepted(self):
        self.assertEqual(d("1,234,567.89"), Decimal("1234567.89"))

    def test_invalid_str_rejected(self):
        with self.assertRaises(ValueError):
            d("八千五")

    def test_decimal_from_float_would_be_wrong(self):
        """反面证明：如果不拦截 float，误差在转换那一刻就进来了"""
        self.assertNotEqual(Decimal(0.1), Decimal("0.1"))


class TestRounding(unittest.TestCase):
    """内置 round 是银行家舍入，财务要的是四舍五入"""

    def test_python_round_is_bankers(self):
        """记录 Python 内置 round 的错误行为，作为对照"""
        self.assertEqual(round(2.5), 2)      # 不是 3
        self.assertEqual(round(0.5), 0)      # 不是 1
        self.assertEqual(round(2.675, 2), 2.67)   # 不是 2.68

    def test_half_up_rounding(self):
        self.assertEqual(round_money("2.675"), Decimal("2.68"))
        self.assertEqual(round_money("1.005"), Decimal("1.01"))
        self.assertEqual(round_money("0.125"), Decimal("0.13"))
        self.assertEqual(round_money("2.5"), Decimal("2.50"))

    def test_unemployment_insurance_boundary(self):
        """真实案例：社保基数 17707，失业保险个人 0.5%
        float + round 得 88.53，正确应为 88.54
        """
        base = d("17707.00")
        correct = round_money(percent_of(base, "0.005"))
        self.assertEqual(correct, Decimal("88.54"))

    def test_six_real_bases_float_gets_wrong(self):
        """6 个真实基数，float+round 全部少算 1 分，Decimal 全部正确

            基数     float+round   Decimal      差额
            17707    88.53         88.54        -0.01
            16701    83.50         83.51        -0.01
            8405     42.02         42.03        -0.01
            5543     27.71         27.72        -0.01
            18535    92.67         92.68        -0.01
            13145    65.72         65.73        -0.01

        全是同一个方向（少算），因为 .xx5 的 float 表示恰好落在 .xx5 之下。
        这就是"金额问题"最真实的样子：不报错、不崩溃，只是少给员工一分钱。
        """
        bases = ["17707", "16701", "8405", "5543", "18535", "13145"]
        expected = ["88.54", "83.51", "42.03", "27.72", "92.68", "65.73"]
        for b, e in zip(bases, expected):
            got = round_money(percent_of(d(b), "0.005"))
            self.assertEqual(got, d(e), f"基数 {b} 计算出错")
            # 同一基数，float 方案的结果确实比正确值少 1 分
            float_got = round(int(b) * 0.005, 2)
            self.assertEqual(d(str(float_got)), d(e) - CENT, f"基数 {b} 的 float 偏差不符合预期")


class TestInternalConsistency(unittest.TestCase):
    """系统自己跟自己必须对得上"""

    def test_sum_of_parts_equals_direct_calculation(self):
        """分项加总 == 总费率直算

        Decimal 下这是**恒等式**（见下方 TestDamageQuantified，17001 个基数零冲突）；
        float 下有一半基数会对不上，这才是"系统自己跟自己打架"的根源。
        """
        base = d("17707.00")
        parts = [
            round_money(percent_of(base, "0.08")),    # 养老 8%
            round_money(percent_of(base, "0.02")),    # 医疗 2%
            round_money(percent_of(base, "0.005")),   # 失业 0.5%
        ]
        by_parts = sum_money(parts)
        by_total_rate = round_money(percent_of(base, "0.105"))

        self.assertEqual(by_parts, by_total_rate)
        self.assertEqual(str(by_parts), "1859.24")

    def test_no_accumulation_drift(self):
        """累加 10000 次 0.01 必须正好是 100.00"""
        total = sum_money([Decimal("0.01")] * 10000)
        self.assertEqual(total, Decimal("100.00"))


class TestDamageQuantified(unittest.TestCase):
    """把"会算错多少人"变成可复现的数字，而不是一句"精度很重要"。

    扫描 5000~22000 元、步长 1，共 17001 个基数（贴近真实社保基数区间）。
    对照组：
        A. float  + 内置 round     —— 绝大多数人的默认写法
        B. Decimal + ROUND_HALF_UP —— 本项目采用

    结论（下面三条断言就是结论）：
        单笔算错            A: 3089 人 / 18.17%      B: 0
        系统自相矛盾        A: 8599 人 / 50.58%      B: 0
    """

    LO, HI = 5000, 22001
    RATE = "0.005"          # 失业保险个人 0.5%
    TOTAL_RATE = "0.105"    # 8% + 2% + 0.5%

    def test_float_single_line_error_rate(self):
        """A 组单笔就错的：3089 / 17001 = 18.17%

        每 5.5 个人就有 1 个人的失业险少算或多算 1 分钱。
        """
        bad = 0
        for b in range(self.LO, self.HI):
            wrong = Decimal(str(round(b * 0.005, 2)))
            right = round_money(percent_of(d(b), self.RATE))
            if wrong != right:
                bad += 1

        self.assertEqual(self.HI - self.LO, 17001)
        self.assertEqual(bad, 3089)

    def test_float_self_contradiction_rate(self):
        """A 组系统自己跟自己打架：8599 / 17001 = 50.58%

        同一笔社保，"分项加总"和"用总费率直算"给出两个不同答案。
        财务一对账就是这里出问题，而且查不出是谁的错——因为两个数都是系统算的。
        """
        bad = 0
        for b in range(self.LO, self.HI):
            by_parts = round(b * 0.08, 2) + round(b * 0.02, 2) + round(b * 0.005, 2)
            by_total = round(b * 0.105, 2)
            if by_parts != by_total:
                bad += 1

        self.assertEqual(bad, 8599)

    def test_decimal_never_contradicts(self):
        """B 组：0 / 17001。分项加总恒等于总费率直算，是数学恒等式不是巧合。"""
        bad = 0
        for b in range(self.LO, self.HI):
            base = d(b)
            by_parts = sum_money([
                round_money(percent_of(base, "0.08")),
                round_money(percent_of(base, "0.02")),
                round_money(percent_of(base, self.RATE)),
            ])
            by_total = round_money(percent_of(base, self.TOTAL_RATE))
            if by_parts != by_total:
                bad += 1

        self.assertEqual(bad, 0)

    def test_float_sum_is_not_even_a_money(self):
        """float 分项加总得到 525.0999999999999 —— 位数都不对，且比正确值少 1 分

        正确值 525.11。这个数会原样入库、原样出现在工资条上。
        """
        s = round(5001 * 0.08, 2) + round(5001 * 0.02, 2) + round(5001 * 0.005, 2)

        self.assertNotEqual(s, round(s, 2))     # 加出来的数本身就不是 2 位小数
        self.assertNotEqual(s, 525.11)          # 而且比正确值少 1 分

        by_total = round(5001 * 0.105, 2)       # 同一笔钱，用总费率算却对了
        self.assertEqual(by_total, 525.11)
        self.assertNotEqual(s, by_total)        # 于是系统里同时躺着两个答案

    def test_decimal_result_is_exactly_a_money(self):
        """Decimal 加出来就是 525.11，可以原样入库、原样展示"""
        base = d(5001)
        total = sum_money([
            round_money(percent_of(base, "0.08")),
            round_money(percent_of(base, "0.02")),
            round_money(percent_of(base, self.RATE)),
        ])
        self.assertEqual(total, Decimal("525.11"))
        self.assertEqual(fmt(total), "525.11")


class TestArithmetic(unittest.TestCase):
    def test_add_sub(self):
        self.assertEqual(add("0.10", "0.20"), Decimal("0.30"))
        self.assertEqual(sub("0.30", "0.10"), Decimal("0.20"))

    def test_mul_keeps_full_precision(self):
        """乘法中间不舍入，留给最终落分"""
        self.assertEqual(mul("17707.00", "0.005"), Decimal("88.535"))

    def test_div_rounds_by_default(self):
        self.assertEqual(div("100", "3"), Decimal("33.33"))

    def test_div_no_quantize_for_chain(self):
        self.assertEqual(div("10", "4", quantize=False), Decimal("2.5"))


class TestAllocate(unittest.TestCase):
    """分配必须保证合计严格等于总额"""

    def test_three_way_split(self):
        shares = allocate("100.00", [1, 1, 1])
        self.assertEqual(sum_money(shares), Decimal("100.00"))
        self.assertEqual(shares, [Decimal("33.33"), Decimal("33.33"), Decimal("33.34")])

    def test_weighted_split(self):
        shares = allocate("100.00", [3, 2, 1])
        self.assertEqual(sum_money(shares), Decimal("100.00"))
        self.assertEqual(shares[0], Decimal("50.00"))

    def test_remainder_to_first(self):
        shares = allocate("100.00", [1, 1, 1], remainder_to=0)
        self.assertEqual(sum_money(shares), Decimal("100.00"))
        self.assertEqual(shares[0], Decimal("33.34"))

    def test_zero_weight_rejected(self):
        with self.assertRaises(ValueError):
            allocate("100.00", [0, 0])


class TestOutput(unittest.TestCase):
    def test_fmt_returns_string(self):
        out = fmt("8500.035")
        self.assertIsInstance(out, str)
        self.assertEqual(out, "8500.04")

    def test_json_output_keeps_precision(self):
        """金额以字符串进 JSON，不经过 float"""
        payload = {"base_pay": fmt("8500.03"), "total": fmt("250866.44")}
        text = json.dumps(payload, ensure_ascii=False)
        self.assertIn('"8500.03"', text)
        self.assertIn('"250866.44"', text)

    def test_large_amount_no_loss(self):
        big = "12345678901234.56"
        self.assertEqual(fmt(big), big)

    def test_is_zero(self):
        self.assertTrue(is_zero("0.00"))
        self.assertFalse(is_zero("0.01"))


if __name__ == "__main__":
    unittest.main(verbosity=2)