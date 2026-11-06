# -*- coding: utf-8 -*-
"""
金额计算工具 —— 所有金额运算的唯一入口。

设计原则：
  1. 金额一律 Decimal。float 进入本模块会被**直接拒绝**，不是悄悄转换。
  2. 舍入一律 ROUND_HALF_UP（四舍五入），不用 Python 内置 round（银行家舍入）。
  3. 中间运算不舍入，只在"落到分"时才舍入，避免累积误差。
  4. 对外输出一律字符串，绝不输出 float。

为什么必须这样：见《需求分析文档》NFR-011a~011e。
一句话：0.01 的差异不报错、不抛异常，只会在某几个员工身上静默发生。
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable, Sequence

__all__ = [
    "CENT", "ZERO",
    "d", "round_money",
    "add", "sub", "mul", "div",
    "sum_money", "percent_of", "allocate",
    "is_zero", "fmt",
]

CENT = Decimal("0.01")
ZERO = Decimal("0")


# =============================================================================
# 入口：任何外部输入都必须先过 d()
# =============================================================================

def d(x) -> Decimal:
    """把任意输入转为 Decimal。

    接受：Decimal / int / str（可带千分位逗号）
    拒绝：float / bool / None / 其他类型

    float 被拒绝而不是被转换，是因为 Decimal(0.1) 会得到
    0.1000000000000000055511151231257827... —— 误差在转换那一刻就进来了。
    """
    if isinstance(x, Decimal):
        return x
    if isinstance(x, bool):
        # bool 是 int 的子类，不显式拦会被当成 1/0 混进来
        raise TypeError("金额不接受 bool")
    if isinstance(x, float):
        raise TypeError(
            f"金额禁止使用 float（收到 {x!r}）。"
            f"请传字符串，例如 '8500.03'；如果来源是 float，先 str() 再传入。"
        )
    if isinstance(x, int):
        return Decimal(x)
    if isinstance(x, str):
        s = x.strip().replace(",", "").replace("，", "")
        if not s:
            raise ValueError("金额字符串为空")
        try:
            return Decimal(s)
        except InvalidOperation as exc:
            raise ValueError(f"无法解析为金额：{x!r}") from exc
    raise TypeError(f"金额不接受 {type(x).__name__} 类型")


# =============================================================================
# 舍入
# =============================================================================

def round_money(x) -> Decimal:
    """舍入到分，四舍五入（ROUND_HALF_UP）。

    这是全系统唯一允许把金额"落到分"的地方。
    >>> round_money("88.535")
    Decimal('88.54')
    """
    return d(x).quantize(CENT, rounding=ROUND_HALF_UP)


# =============================================================================
# 四则运算：中间结果不舍入
# =============================================================================

def add(*xs) -> Decimal:
    total = ZERO
    for x in xs:
        total += d(x)
    return total


def sub(a, b) -> Decimal:
    return d(a) - d(b)


def mul(a, b) -> Decimal:
    """乘法结果**不舍入**，保留完整精度，留给最终落分时统一舍入。"""
    return d(a) * d(b)


def div(a, b, quantize: bool = True) -> Decimal:
    """除法必然可能除不尽，默认舍入到分。

    需要连续运算时传 quantize=False，把舍入推迟到最后一步。
    """
    result = d(a) / d(b)
    return round_money(result) if quantize else result


def sum_money(items: Iterable) -> Decimal:
    """累加。起点必须是 Decimal('0')，不能用 0（int 会让后续运算退化成 int）。"""
    total = ZERO
    for x in items:
        total += d(x)
    return total


def percent_of(base, rate) -> Decimal:
    """按比例计算，结果不舍入。rate 传 '0.005' 表示 0.5%。"""
    return d(base) * d(rate)


# =============================================================================
# 分配：解决"100 元 3 人平分，余 1 分给谁"的问题
# =============================================================================

def allocate(total, weights: Sequence, remainder_to: int = -1) -> list[Decimal]:
    """按权重分配金额，保证**各份额之和严格等于总额**，不多不少。

    100.00 按 [1,1,1] 分配 → [33.33, 33.33, 33.34]（余数给最后一人）
    100.00 按 [3,2,1] 分配 → [50.00, 33.34, 16.66] 之和 = 100.00

    remainder_to: 余数归属的下标，默认最后一个。
                  业务上也可以指定给业绩第一的人。

    注意：余数的归属是**业务规则**，不是精度问题，必须由业务方决定。
    """
    ws = [d(w) for w in weights]
    if not ws:
        raise ValueError("weights 不能为空")
    if any(w < 0 for w in ws):
        raise ValueError("权重不能为负数")
    wsum = sum_money(ws)
    if wsum == 0:
        raise ValueError("权重之和不能为 0")

    total = d(total)
    shares = [round_money(total * w / wsum) for w in ws]

    # 舍入会带来几分钱的偏差，把差额补到指定下标，保证合计严格相等
    diff = total - sum_money(shares)
    if diff != 0:
        idx = remainder_to if remainder_to >= 0 else len(ws) - 1
        shares[idx] += diff
    return shares


# =============================================================================
# 输出
# =============================================================================

def is_zero(x) -> bool:
    return d(x) == 0


def fmt(x, places: int = 2) -> str:
    """输出固定小数位的**字符串**，供 JSON 接口使用。

    绝不返回 float —— JSON 里数字会被前端解析成 Number，大金额尾数就丢了。
    """
    q = Decimal(1).scaleb(-places)          # 0.01 / 0.001 ...
    return str(d(x).quantize(q, rounding=ROUND_HALF_UP))
