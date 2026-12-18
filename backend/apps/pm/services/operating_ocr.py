"""将本机 OCR 的标签和相邻数字配对，区分平台原始单位与区间采用金额。"""
from collections import Counter, defaultdict
from decimal import Decimal
import re

from .gsv_ocr_amounts import _blocks, _distance
from .funnel_templates import STAGES


VALUE = re.compile(r"(?P<currency>[¥￥]?)(?P<number>-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)(?P<unit>亿元|万元|万人|亿人|万|亿|元|%|人次|人|次|秒|分钟|小时|件|单|个)?")
LABEL = re.compile(r"(?P<name>[A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff/·]{0,39})(?:\((?P<unit>[^()]{1,8})\))?")
INLINE = re.compile(r"(.+?)(?::|(?<=[\u4e00-\u9fff)]))([¥￥-]?[0-9].*)")
INTERVAL = {"GMV":"gmv", "成交金额":"gmv", "区间成交金额":"gmv", "本场成交金额":"gmv",
            "投放消耗":"ad_spend", "广告消耗":"ad_spend", "投放金额":"ad_spend", "区间投放消耗":"ad_spend"}
MULTIPLIER = {"":1, "元":1, "万":10000, "万元":10000, "亿":100000000, "亿元":100000000}
UV_LABELS = {name for aliases in STAGES.values() for name in aliases}

# 直播大屏上的用户支付、含异常交易、千次观看金额与趋势图浮层均不能代替首排卡片。
COMPASS_GMV = "直播间成交金额"
COMPASS_SPEND = "投放消耗(店铺绑定)"
COMPASS_AMOUNT = re.compile(r"¥?([0-9]{1,3}(?:,[0-9]{3})*|[0-9]+)(?:\.([0-9]{1,2}))?元?")


def _card_amount(scans, title):
    """只取标题正下方的唯一金额。多次读数须过半一致，残缺或冲突交给人工。"""
    height = max(title.bottom - title.top, 1)
    votes = Counter()
    for blocks in scans.values():
        amounts = []
        for block in blocks:
            if (abs(block.left - title.left) > height or block.top < title.bottom - height * 0.2
                    or block.top > title.bottom + height * 2):
                continue
            match = COMPASS_AMOUNT.fullmatch(block.text)
            if not match:
                continue
            integer = match[1].replace(",", "")
            if len(integer) <= 13:
                amounts.append(Decimal(integer + "." + (match[2] or "00")))
        if len(amounts) == 1:
            votes[amounts[0]] += 1
    if not votes:
        return None
    value, count = votes.most_common(1)[0]
    return format(value, ".2f") if count * 2 > len(scans) else None


def registration_rows(lines):
    """场次专用。按标题识别罗盘首排两项，普通经营截图沿用原有的区间识别。"""
    grouped = defaultdict(list)
    for line in lines:
        grouped[line.get("scan", 0)].append(line)
    scans = {key: list(_blocks(items)) for key, items in grouped.items()}
    base = scans.get(0, [])
    if len(base) > 512:
        return []
    anchors = [b for b in base if b.text == COMPASS_GMV]
    if not anchors:
        if any(b.text.startswith((COMPASS_GMV, COMPASS_SPEND, "直播大屏", "千次观看用户支付金额")) for b in base):
            return []
        return metric_rows(grouped[0], "interval", ("gmv", "ad_spend"))
    if len(anchors) != 1:
        return []
    anchor = anchors[0]
    height = max(anchor.bottom - anchor.top, 1)
    cards = [("gmv", COMPASS_GMV, anchor)]
    # 高对比度复读可能只保留数字。将同一位置的标题合并，再用原图坐标跨次核对。
    spend = []
    for blocks in scans.values():
        for b in blocks:
            if (b.text in (COMPASS_SPEND, "投放消耗(店绑定)", "投放消耗")
                    and b.left > anchor.right and abs(b.top - anchor.top) <= height * 0.75
                    and all(abs(b.left - s.left) > height for s in spend)):
                spend.append(b)
    if len(spend) == 1:
        cards.append(("ad_spend", "投放消耗（店铺绑定）", spend[0]))
    rows = []
    for key, label, title in cards:
        value = _card_amount(scans, title)
        rows.append({"key": key, "label": label, "raw": value, "unit": "元", "value": value})
    return rows


def metric_rows(lines, mode, writable=()):
    """重复标签、多值或跨卡片含混时要求人工核对，不用首个候选代替。"""
    blocks = sorted(_blocks(lines), key=lambda block: (block.top, block.left))
    if len(blocks) > 512:
        return []
    headings, numbers, candidates = [], [], []
    for block in blocks:
        inline = INLINE.fullmatch(block.text)
        if inline and LABEL.fullmatch(inline[1]) and VALUE.fullmatch(inline[2]):
            candidates.append((block, LABEL.fullmatch(inline[1]), VALUE.fullmatch(inline[2])))
        elif match := VALUE.fullmatch(block.text):
            numbers.append((block, match))
        else:
            # 未知卡片同样参与空间归属；不会把其他标题下的数字借给相邻经营指标。
            headings.append((block, LABEL.fullmatch(block.text.rstrip(":"))))
    linked = defaultdict(list)
    for number, match in numbers:
        distances = sorted((distance, idx) for idx, (block, _) in enumerate(headings)
                           if (distance := _distance(block, number)) is not None)
        if distances and (len(distances) == 1 or distances[1][0] - distances[0][0] > 0.75):
            linked[distances[0][1]].append(match)
    for i, (block, label) in enumerate(headings):
        known = label and (label["name"].upper() in INTERVAL if mode == "interval" else label["name"] in UV_LABELS)
        if label and (linked[i] or known):
            candidates.append((block, label, linked[i][0] if len(linked[i]) == 1 else None))
    rows = []
    for _, label, match in sorted(candidates, key=lambda item:(item[0].top,item[0].left)):
        name = label["name"]
        key = INTERVAL.get(name.upper()) if mode == "interval" else name
        if key is None or (mode == "interval" and key not in writable):
            continue
        raw = match["number"] if match else None
        number = raw.replace(",", "") if raw else None
        unit = (match["unit"] or ("元" if match["currency"] else "")) if match else ""
        if unit and label["unit"] and unit != label["unit"]:
            number = None
        unit = unit or label["unit"] or ""
        if mode == "funnel" and name in UV_LABELS and unit in ("万人", "亿人") and number is not None:
            normalized = Decimal(number).scaleb(4 if unit == "万人" else 8) if len(number) <= 23 else None
            number = str(int(normalized)) if normalized is not None and normalized >= 0 and normalized == int(normalized) else None
        if mode == "interval" and number is not None:
            if unit not in MULTIPLIER or len(number) > 23 or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,6})?", number):
                number = None
            else:
                normalized = format(Decimal(number) * MULTIPLIER[unit], "f")
                number = normalized if len(normalized.partition(".")[0]) <= 16 else None
        rows.append({"key":key, "label":name, "raw":raw, "unit":unit, "value":number})
    counts = Counter(row["key"] for row in rows)
    for row in rows:
        if counts[row["key"]] > 1:
            row["value"] = None
    return rows[:50]
