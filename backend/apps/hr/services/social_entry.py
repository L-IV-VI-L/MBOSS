"""员工月度实际社保账单。手工登记、Excel 共用相同险种、缴费方和加总规则。"""
from django.core.exceptions import ValidationError

from kit.money import sum_money
from ..models import SocialInput
from .payroll_inputs import _decimal, _prepare_social_input

INSURANCES = {"PENSION": "养老", "MEDICAL": "医疗", "UNEMPLOYMENT": "失业"}
PAYERS = {"PERSONAL": "个人", "EMPLOYER": "单位"}


def prepare_social_bill(*, amounts, **source):
    """六项均须明确填写。检查实际金额后分别加总，保存时由调用方持有员工行锁。"""
    if not isinstance(amounts, dict) or amounts.keys() != PAYERS.keys():
        raise ValidationError("请分别填写个人和单位的实际缴费。")
    items, totals = [], {}
    for payer, label in PAYERS.items():
        values = amounts[payer]
        if not isinstance(values, dict) or values.keys() != INSURANCES.keys():
            raise ValidationError(f"请填写{label}养老、医疗和失业三项金额，账单为零时填 0。")
        amounts_by_insurance = {code: _decimal(values[code], label + name, required=True)
                                for code, name in INSURANCES.items()}
        items.extend({"insurance_code": code, "payer_code": payer, "amount": value}
                     for code, value in amounts_by_insurance.items())
        totals[payer] = sum_money(amounts_by_insurance.values())
    return _prepare_social_input(**source, detail_level_code=SocialInput.DetailLevel.ITEMIZED, items=items,
                                 personal_amount=totals["PERSONAL"], employer_amount=totals["EMPLOYER"])
