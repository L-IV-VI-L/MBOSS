"""工资计算资料的项目合作样例。每次选择生成一份独立、可改的草稿。"""


def _value(key):
    return {"type": "INPUT", "input": key}


def _operation(kind, left, right):
    return {"type": kind, "left": left, "right": right}


def _completion(base):
    completed = _operation("DIV", _value("settled"), _value("target"))
    return _operation("MUL", _operation("MUL", base, completed), {"type": "RATIO", "percent": "4"})


def _template(code, name, description, role, inputs, calculation):
    return {
        "code": code, "name": name, "description": description, "role": role,
        "configuration": {"inputs": [{"key": key, "source": source} for key, source, _ in inputs],
                          "calculation": calculation, "distribution": {"mode": "INDEPENDENT"}},
        "sample_inputs": {key: sample for key, _, sample in inputs},
    }


def cooperation_templates():
    settled = ("settled", "PROJECT_SETTLEMENT", "100000")
    target = ("target", "TARGET_SETTLEMENT", "125000")
    gsv = ("gsv", "PERSONAL_GSV", "250000")
    share = _operation("DIV", _value("personal"), _value("settled"))
    ranked = {"type": "CONDITIONAL", "input": "rank", "branches": [
        {"upper": upper, "inclusive": upper is not None,
         "calculation": {"type": "PERCENT_OF", "input": "gsv", "percent": percent}}
        for upper, percent in (("1", "1"), ("2", "0.8"), ("3", "0.6"), (None, "0"))
    ]}
    return [
        _template("service-gsv", "服务费加销售佣金", "项目 GSV × 结款完成率 × 提成率。", "OPERATOR",
                  [("gsv", "PROJECT_GSV", "250000"), settled, target], _completion(_value("gsv"))),
        _template("settlement", "纯佣金", "项目结款 × 结款完成率 × 提成率。", "OPERATOR",
                  [settled, target], _completion(_value("settled"))),
        _template("settlement-spend", "纯佣含投流", "（项目结款 − 项目消耗）× 结款完成率 × 提成率。", "OPERATOR",
                  [settled, ("spend", "PROJECT_AD_SPEND", "30000"), target],
                  _completion(_operation("SUB", _value("settled"), _value("spend")))),
        _template("financial-net", "财务确认净结款", "按财务原单的净结款金额乘提成率。", "MANAGER",
                  [("net", "PROJECT_NET_SETTLEMENT", "68000")], {"type": "PERCENT_OF", "input": "net", "percent": "4"}),
        _template("net-after-spend", "结款减消耗", "按该项目确认结款减已确认项目消耗，再乘提成率。", "MANAGER",
                  [settled, ("spend", "PROJECT_AD_SPEND", "30000")],
                  _operation("MUL", _operation("SUB", _value("settled"), _value("spend")), {"type": "RATIO", "percent": "4"})),
        _template("personal-gsv", "本人 GSV 固定比例", "按本人归属的 GSV 乘该项目角色的比例。", "HOST",
                  [gsv], {"type": "PERCENT_OF", "input": "gsv", "percent": "1"}),
        _template("ranked-gsv", "主播 GSV 排名", "按个人名次选择比例。档位、比例和末档均可改。", "HOST",
                  [gsv, ("rank", "RANK", "1")], ranked),
        _template("personal-share", "个人结款率", "先明确金额基数，再选比例的分子、分母。示例使用项目 GSV ×（个人结款 ÷ 项目结款）× 提成率。", "HOST",
                  [("base", "PROJECT_GSV", "250000"), ("personal", "PERSONAL_SETTLEMENT", "20000"), settled],
                  _operation("MUL", _operation("MUL", _value("base"), share), {"type": "RATIO", "percent": "1"})),
        _template("fixed-content", "内容岗位固定绩效", "按项目约定填写固定绩效金额。", "CONTENT",
                  [], {"type": "FIXED", "amount": "1000"}),
    ]
