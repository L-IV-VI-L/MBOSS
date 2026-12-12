"""从经版本管理的用户手册加载段落，在已授权的段落内做中文检索。"""
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

# 仅接受固定应用路径，不让用户或模型生成链接。
LINK = re.compile(r"\[[^\]\n]+\]\((/[a-z][a-z0-9/-]*|/)\)")
KEY = re.compile(r"<!--\s*kb:([a-z][a-z0-9-]{1,60})\s*-->")
ALIASES = {
    "/accounts": ("分配角色", "内置岗位", "保存并分配角色", "专项授权", "账号开户"),
    "/pm/self-gsv": ("gsv", "带货业绩", "主播截图", "场控", "读数"),
    "/hr/attendance-months": ("考勤", "飞书出勤", "导入考勤", "调岗"),
    "/hr/payroll": ("工资条", "薪资明细", "查看工资", "工资结果"),
    "/finance/receipts": ("收款", "银行卡到账", "到款", "回款原单", "核销"),
    "/finance/invoices": ("开发票", "红冲", "票据"),
    "/finance/bank-entries": ("银行流水", "分项目认领", "分笔认领"),
    "/finance/receivables": ("正式应收", "应收余额", "逾期天数"),
    "/finance/invoice-applications": ("开票申请", "开票退回", "补资料", "发票交付"),
    "/finance/collection-follow": ("催收", "承诺付款", "下次跟进"),
    "/finance/payment-queue": ("今日待付", "安排付款", "登记实付"),
    "/finance/cash-days": ("日终核对", "期初余额", "资金差额"),
    "/finance/income": ("结款", "结算收入", "结算原单"),
    "/finance/company-reports": ("公司月报", "经营月报", "经营利润", "到账口径"),
    "/pm/project-exceptions": ("异常", "异议", "待分派"),
}


@dataclass(frozen=True)
class Article:
    key: str
    title: str
    path: str
    body: str
    revision: str
    routes: tuple = ()

    def citation(self):
        return {"id": self.key, "title": self.title, "path": self.path, "revision": self.revision}


def normalized(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).lower() if c.isalnum())


def bigrams(value):
    value = normalized(value)
    return {value[i:i + 2] for i in range(len(value) - 1)}


@lru_cache(maxsize=256)
def _terms(entry):
    """复用同一版本的手册分词，不缓存用户问题、授权范围或检索结果。"""
    title = normalized(entry.title)
    aliases = tuple(normalized(a) for a in ALIASES.get(entry.path, ()))
    return (title, *aliases), bigrams(title), bigrams(entry.body)


@lru_cache(maxsize=4)
def parse_manual(text):
    """未标识、无应用路径或重复编号均不会静默成为知识条目。"""
    by_key = {}
    for part in re.split(r"(?m)^## ", text)[1:]:
        title, _, body = part.partition("\n")
        marker, link = KEY.search(body), LINK.search(body)
        # 旧手册内已有 FAQ，显式索引但不改手册正文与既存引用摘要。
        key = marker[1] if marker else (
            "help-troubleshooting" if title.strip() == "常见问题：菜单为空、字段待核或保存失败" else None
        )
        if not (key and link):
            continue
        if key in by_key:
            raise ValueError("手册章节编号重复")
        visible = LINK.sub(lambda m: m[0].split("](")[0][1:], KEY.sub("", body))
        routes = tuple(dict.fromkeys(LINK.findall(body)))
        content = json.dumps([key, title.strip(), visible.strip(), routes], ensure_ascii=False, separators=(",", ":"))
        rev = hashlib.sha256(content.encode()).hexdigest()[:16]
        by_key[key] = Article(key, title.strip(), link[1], visible.strip(), rev, routes)
    return by_key


def load_manual(path):
    return parse_manual(Path(path).read_text(encoding="utf-8"))


def search(question, allowed):
    """标题/别名优先；仅正文弱匹配不生成有把握的答案。"""
    query = normalized(question)
    grams = bigrams(query)
    if len(query) < 2:
        return []
    ranked = []
    for entry in allowed:
        keys, title_grams, body_grams = _terms(entry)
        exact = [len(key) for key in keys if key and (key in query or (len(query) >= 2 and query in key))]
        primary = len(grams & title_grams)
        body = len(grams & body_grams)
        if exact or primary >= 2 or (primary and body >= 4):
            ranked.append((max(exact, default=0) * 12 + primary * 4 + min(8, body), entry))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].key))
    return [item for points, item in ranked if points >= max(6, ranked[0][0] * 0.56)][:3]


def lookup(question, articles):
    """强约束答案引用；内容直接来自手册，无法依据时拒绝猜测。"""
    matches = search(question, articles)
    if not matches:
        return "没有找到符合你当前权限的已核实步骤。可以补充页面名或提交问题。", []
    top = matches[0]
    return (f"{top.title}\n\n{top.body}"[:5000], [item.citation() for item in matches])
