"""罗盘支付读数的识别提示只用于员工核对交接，不写入个人 GSV 或工资。"""

from .gsv_ocr_amounts import _amount, _blocks, associated_numbers
from .gsv_ocr_engine import recognize_lines


HEADINGS = {
    "直播间用户支付金额": "PAY",
    "直播间用户支付金额(含异常交易)": "PAY_WITH_ANOMALIES",
}


def recognize_payment_amounts(content: bytes):
    """返回两栏各自唯一可信的金额；歧义、残缺数字和同名多栏均由员工手填。"""
    result = dict.fromkeys(HEADINGS.values())
    blocks = list(_blocks(recognize_lines(content)))
    if len(blocks) > 512:
        return result
    values = associated_numbers(blocks)
    found = set()
    for block in blocks:
        key = HEADINGS.get(block.text.removesuffix("(元)"))
        if not key:
            continue
        candidates = values.get(block, ())
        if key not in found and len(candidates) == 1:
            result[key] = _amount(candidates[0], "元")
        else:
            result[key] = None
        found.add(key)
    return result
