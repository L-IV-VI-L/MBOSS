"""工资计算资料的项目合作样例。每次选择生成一份独立、可改的草稿。"""


def _value(key):
    return {"type": "INPUT", "input": key}


def _operation(kind, left, right):
    return {"type": kind, "left": left, "right": right}


def _completion(base):
    completed = _operation("DIV", _value("settled"), _value("target"))
    return _operation("MUL", _operation("MUL", base, completed), {"type": "RATIO", "percent": "4"})


def _template(code, name, description, role, inputs, calculation, *, distribution="INDEPENDENT"):
    return {
        "code": code, "name": name, "description": description, "role": role,
        "configuration": {"inputs": [{"key": key, "source": source} for key, source, _ in inputs],
                          "calculation": calculation, "distribution": {"mode": distribution}},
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
    def southern(role, mid, high):
        # 等号由页面各档的上限开关决定，样例初值可在发布前调整。
        def commission(rate):
            return _operation("MUL", _operation("MUL", _value("settled"), _operation("DIV", _value("settled"), _value("target"))),
                              {"type": "RATIO", "percent": rate})
        calc = {"type": "CONDITIONAL", "input": "multiple", "branches": [
            {"upper": "1.3", "inclusive": False, "calculation": {"type": "FIXED", "amount": "0"}},
            {"upper": "1.6", "inclusive": False, "calculation": commission(mid)},
            {"upper": None, "calculation": commission(high)}]}
        name = "南方运营" if role == "OPERATOR" else "南方部门经理"
        return _template("salary-" + role.lower(), name + "结款底薪分档", "按项目人员底薪倍数选档，再乘结款完成率。", role,
                         [settled, target, ("multiple", "PROJECT_SALARY_MULTIPLE", "1.6")], calc)
    gate = _template("gsv-threshold", "个人 GSV 达标提成", "先判断本人当月 GSV，达标后按个人 GSV 全额乘比例。", "HOST",
                     [gsv], {"type": "PERCENT_OF", "input": "gsv", "percent": "1"})
    gate["configuration"]["gsv_gate"] = {"operator": "GT", "amount": "200000"}
    return [
        gate,
        _template("whole-gsv", "个人 GSV 全额分档", "按当月业绩所在档位，对全部 GSV 使用该档比例。", "HOST", [gsv],
                  {"type":"CONDITIONAL","input":"gsv","branches":[
                      {"upper":"200000","inclusive":False,"calculation":{"type":"PERCENT_OF","input":"gsv","percent":"0.4"}},
                      {"upper":None,"inclusive":False,"calculation":{"type":"PERCENT_OF","input":"gsv","percent":"1"}}]}),
        _template("participation-hours", "实际参播时薪", "按本人已确认的实播时长乘约定时薪。", "HOST",
                  [("hours","HOURS","2")], {"type":"HOURLY","input":"hours","hourly_rate":"100"}),
        _template("team-equal", "团队佣金等额分配", "按品牌 GSV 计提奖金池，符合条件的同角色成员平分。", "HOST",
                  [("gsv","PROJECT_GSV","250000")], {"type":"PERCENT_OF","input":"gsv","percent":"1"}, distribution="EQUAL"),
        _template("team-hours", "团队佣金按时长分配", "按品牌 GSV 计提奖金池，按成员确认的实播时长分配。", "HOST",
                  [("gsv","PROJECT_GSV","250000")], {"type":"PERCENT_OF","input":"gsv","percent":"1"}, distribution="WEIGHTED"),
        _template("tiered-gsv", "个人 GSV 超额累进", "分段计提，每一段只按该段的比例。", "HOST", [gsv],
                  {"type": "PROGRESSIVE", "input": "gsv", "bands": [{"upper": "200000", "percent": "0.4"}, {"upper": None, "percent": "1"}]}),
        _template("roi-band", "个人 ROI 条件选档", "先按个人 ROI 选档，再按本人 GSV 计提。", "HOST",
                  [gsv, ("roi", "ROI", "2.1")], {"type":"CONDITIONAL","input":"roi","branches":[
                      {"upper":"2","inclusive":False,"calculation":{"type":"FIXED","amount":"0"}},
                      {"upper":"2.2","inclusive":False,"calculation":{"type":"PERCENT_OF","input":"gsv","percent":"0.4"}},
                      {"upper":None,"calculation":{"type":"PERCENT_OF","input":"gsv","percent":"0.8"}}]}),

        _template("host-and-substitute", "抖超正常主播结款与替播时薪", "逐人计提。正常参播按约定结款比例，实际顶班独立按小时计。", "HOST",
                  [settled, ("regular", "REGULAR_HOURS", "0"), ("hours", "SUBSTITUTE_HOURS", "1.5")],
                  _operation("ADD", {"type": "CONDITIONAL", "input": "regular", "branches": [
                      {"upper": "0", "inclusive": True, "calculation": {"type": "FIXED", "amount": "0"}},
                      {"upper": None, "calculation": {"type": "PERCENT_OF", "input": "settled", "percent": "10"}}]},
                      {"type": "HOURLY", "input": "hours", "hourly_rate": "100"})),
        _template("substitute-hours", "抖超替播实际时薪", "只计本人已核准的临时顶班时长。", "HOST",
                  [("hours", "SUBSTITUTE_HOURS", "1.5")], {"type": "HOURLY", "input": "hours", "hourly_rate": "100"}),
        southern("MANAGER", "1.5", "3"), southern("OPERATOR", "1", "1.8"),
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
        _template("personal-share", "个人结款率", "项目结款 ×（个人已归属结款 ÷ 同笔项目结款）× 提成率。", "HOST",
                  [("personal", "PERSONAL_SETTLEMENT", "20000"), settled],
                  _operation("MUL", _operation("MUL", _value("settled"), share), {"type": "RATIO", "percent": "4"})),
        _template("fixed-content", "内容岗位固定绩效", "按项目约定填写固定绩效金额。", "CONTENT",
                  [], {"type": "FIXED", "amount": "1000"}),
    ]
