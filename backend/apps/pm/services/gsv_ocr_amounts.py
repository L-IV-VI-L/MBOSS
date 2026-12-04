"""从本机 OCR 词框中找出明确标为 GSV 的金额，供员工对照截图选择。"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re
from unicodedata import normalize


# 白名单限定金额标签。目标、完成率、环比、退款和仅标 GMV 的卡片不产出累计读数。
LABEL = (r"(?:(?:上播前|下播时|下播后|本场直播|本场|直播间|直播|个人|本人|当日|今日|实时|累计|总)*GSV"
         r"(?:累计|总额|金额)?|(?:净成交金额|有效成交金额)\(GSV\))")
UNIT = r"(?:万元|万|元|亿元|亿)"
LABEL_UNIT = rf"{LABEL}(?:\((?P<label_unit>{UNIT})\))?"
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
AMOUNT = rf"¥?(?P<number>{NUMBER})(?P<unit>{UNIT})?"
INLINE = re.compile(rf"{LABEL_UNIT}:?{AMOUNT}", re.I)
HEADING = re.compile(rf"{LABEL_UNIT}:?", re.I)
VALUE = re.compile(AMOUNT)
MULTIPLIERS = {"万": 10000, "万元": 10000, "亿": 100000000, "亿元": 100000000, "元": 1}


@dataclass(frozen=True)
class Block:
    """OCR 同一行中相邻词的外框。跨卡片的较大空隙处分开。"""
    text: str
    left: float
    top: float
    right: float
    bottom: float


def _block(words):
    # Windows 中文识别可能把 GSV 和小数拆成逐字词框。仅在同一紧凑文字块内拼合。
    raw = normalize("NFKC", "".join(w["text"] for w in words))
    text = re.sub(r"(?<=[0-9])[·。](?=[0-9])", ".", "".join(raw.split()))
    return Block(text, min(w["x"] for w in words), min(w["y"] for w in words),
                 max(w["x"] + w["width"] for w in words), max(w["y"] + w["height"] for w in words))


def _blocks(lines):
    for line in lines:
        words = sorted(line["words"], key=lambda word: word["x"])
        if not words:
            continue
        gap = max(w["height"] for w in words) * 1.5
        group = []
        for word in words:
            if group and word["x"] - (group[-1]["x"] + group[-1]["width"]) > gap:
                yield _block(group)
                group = []
            group.append(word)
        yield _block(group)


def _amount(number_match, label_unit):
    digits, unit = number_match.group("number", "unit")
    if len(digits) > 32 or (unit and label_unit and MULTIPLIERS[unit] != MULTIPLIERS[label_unit]):
        return None
    # 截图的单位由标签或金额明确标出，换算后验证与登记相同的整数和小数位数。
    integer, _, cents = digits.replace(",", "").partition(".")
    if len(integer) > 16 or len(cents) > 14:
        return None
    shift = len(str(MULTIPLIERS.get(unit or label_unit, 1))) - 1
    value = Decimal(digits.replace(",", ""))
    # 直接挪动十进制指数，避免在 Decimal 默认上下文里舍入后误接受超精度数值。
    decimal_tuple = value.as_tuple()
    amount = format(Decimal((0, decimal_tuple.digits, decimal_tuple.exponent + shift)), "f")
    if "." in amount:
        amount = amount.rstrip("0").rstrip(".")
    return amount if re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,6})?", amount) else None


def _distance(label, value):
    """按左/中/右对齐的位置和间距关联同一卡片，横向隔栏和远处数字不配对。"""
    height = max(label.bottom - label.top, value.bottom - value.top, 1)
    v_overlap = min(label.bottom, value.bottom) - max(label.top, value.top)
    if v_overlap > 0.4 * min(label.bottom - label.top, value.bottom - value.top):
        gap = value.left - label.right
        if 0 <= gap <= 20 * height:
            return gap / height
        return None
    overlap = min(label.right, value.right) - max(label.left, value.left)
    if overlap <= 0:
        return None
    offset = min(abs(label.left - value.left), abs(label.right - value.right),
                 abs((label.left + label.right - value.left - value.right) / 2))
    gap = max(-v_overlap, 0)
    if offset <= 1.5 * height and gap <= 3 * height:
        return (gap + offset) / height
    return None


def associated_numbers(blocks):
    """按文字块之间的距离归属金额；同屏的其他标题也参与匹配，避免串栏。"""
    numbers, labels = [], []
    for block in blocks:
        number = VALUE.fullmatch(block.text)
        if number:
            numbers.append((block, number))
        else:
            # 也保留其他指标标题作为相邻数字的归属竞争者，防止误取另一张卡片。
            labels.append(block)
    linked = defaultdict(list)
    for value, match in numbers:
        nearby = sorted(((d, i) for i, label in enumerate(labels)
                         if (d := _distance(label, value)) is not None))
        if nearby and (len(nearby) == 1 or nearby[1][0] - nearby[0][0] > 0.75):
            linked[labels[nearby[0][1]]].append(match)
    return linked


def candidate_amounts(lines):
    """返回按截图顺序去重的候选元数。单位、金额或空间归属含混时保留人工录入。"""
    blocks = sorted(_blocks(lines), key=lambda b: (b.top, b.left))
    if len(blocks) > 512:
        return []
    matches = []
    for block in blocks:
        inline = INLINE.fullmatch(block.text)
        if inline:
            matches.append((block, _amount(inline, inline["label_unit"])))
    for label, values in associated_numbers(blocks).items():
        heading = HEADING.fullmatch(label.text)
        if heading and len(values) == 1:
            matches.append((label, _amount(values[0], heading["label_unit"])))
    matches.sort(key=lambda item: (item[0].top, item[0].left))
    return list(dict.fromkeys(amount for _, amount in matches if amount is not None))
