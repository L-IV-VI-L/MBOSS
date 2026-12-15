"""本地语义召回与证据校验，外部端只得到本轮可发送问题及最少必要摘录。"""
import hashlib
import logging
import os
import re
from functools import lru_cache
from pathlib import Path

from . import knowledge, provider

logger = logging.getLogger(__name__)
SEMANTIC_SHA = {
    "model.onnx":"eac2f9cd2d4663cf0b3ffd372cb0162376726e4d14d7295fb36b0fe3f5edc7d2",
    "tokenizer.json":"48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
}
SENSITIVE = re.compile(
    r"(?i)(sk-[a-z0-9_-]{8,}|bearer\s+\S+|[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
    r"(?<!\d)(?:\+?\d[\s-]?){11,}|(?:账号|工号|客户名|品牌名|员工名|身份证|银行卡|密码|密钥|token)\s*[:：=]\s*\S+)"
)
PRIVATE_AMOUNT = re.compile(r"(?i)(?:[¥￥$]\s*\d|\d+(?:[,.]\d+)*\s*(?:元|万|人民币|usd|cny)|[一二两三四五六七八九十百千万亿]+元)")
NAMED_CONTEXT = re.compile(r"(?:品牌|项目|客户|员工|合同号|单号|流水号|收款人|付款人)\s*[:：=]\s*\S")
FOLLOWUP = re.compile(r"^(?:那|刚才|然后|接下来|这个|那笔|那条|上面说的).{1,28}$")
CUES = (
    # 同一页面经常有多种任务。按章节定位，避免把“删除草稿”答成“删除通用方案”。
    (re.compile(r"去项目核算|核对当月来源|(?=.*(?:绩效|提成))(?=.*主播)(?=.*(?:核算|名单|找不到|选不到|重复|候选))"), "role-month-review"),
    (re.compile(r"项目月收入台账|(?=.*(?:手机|移动端))(?=.*(?:月收入|当月扣罚|收入状态|台账.{0,8}项目编号))"), "income-phone"),
    (re.compile(r"首次登录|第一次登录|新密码.{0,6}(?:几位|多少位|长度|要求)|重置密码后|查找功能|搜索功能|ctrl\s*\+?\s*k"), "quick-start"),
    (re.compile(r"使用手册|使用助手|手册怎么查|查手册|搜索手册|新对话|删除对话|提交问题|隐私说明"), "assistant-guide"),
    (re.compile(r"健康灯|项目健康|灯色|亮灯|提报.{0,6}灯|灯.{0,6}变色"), "project-health"),
    (re.compile(r"业绩归属|结款归属|可选结算单|待归属余额|共享池实播|(?:没有|选不到|找不到|没法选).{0,4}结算单"), "project-month-basis"),
    (re.compile(r"关联人员|项目人员|项目.{0,4}(?:加人|添加成员|关联员工)"), "project-people"),
    (re.compile(r"品牌对账单|品牌更正单|品牌.{0,6}gsv|月度\s*gsv"), "brand-statement"),
    (re.compile(r"项目扣罚|扣罚后预估|登记扣罚|更正扣罚"), "project-penalty"),
    (re.compile(r"销售费用|项目销售费"), "project-sales-expense"),
    (re.compile(r"收入日历|花名册.{0,10}工资单"), "income-calendar"),
    (re.compile(r"八列(?:上传|模板|花名册)|(?:导入|上传).{0,6}(?:花名册|员工名单)|花名册.{0,6}(?:导入|上传)|沿用.{0,4}工号"), "roster-upload"),
    (re.compile(r"新建部门|创建部门|部门编码|上级部门"), "department-create"),
    (re.compile(r"新建岗位|创建岗位|岗位编码"), "position-create"),
    (re.compile(r"项目角色方案|复制为草稿|(?:编辑|删除|修改)草稿|(?:绩效|项目|方案).{0,10}(?:草稿|发布)|已发布.{0,8}方案"), "scheme-draft"),
    (re.compile(r"部门奖金|专项方案|专项绩效|奖扣方案"), "reward-template"),
    (re.compile(r"手工绩效|绩效调整|绩效增减"), "performance-adjustment"),
    (re.compile(r"采用绩效|采用奖扣|全选本月奖扣|(?:工资|核薪|试算).{0,12}(?:绩效|奖扣)"), "payroll-sources"),
    (re.compile(r"(?=.*(?:工资|核薪))(?=.*(?:出勤|考勤))(?=.*(?:更正|哪一版|采用))"), "payroll-attendance-basis"),
    (re.compile(r"(?=.*(?:排班|班次))(?=.*(?:调岗|任职|复核人员))"), "shift-staffing-review"),
    (re.compile(r"(?:项目|品牌|填报|确认|更正)月(?:度)?目标|目标分解|(?:项目|填报|更正|确认)月预算|查看预算分解"), "project-monthly-target"),
    (re.compile(r"(?=.*排班)(?=.*(?:选不到|候选|没有人|没有可排|撞班))"), "shift-candidates"),
    (re.compile(r"(?=.*(?:排班|班次))(?=.*(?:复用|复制|重复|套用|多天|每天|批量|保存为模板))"), "shift-repeat"),
    (re.compile(r"(?=.*(?:一笔|一条|一起|合并|合打|打了一笔))(?=.*(?:品牌|牌子|两个项目|多项目))"), "bank-receipt-claim"),
    (re.compile(r"(?=.*(?:开票|发票|票面))(?=.*(?:到账|结款额|结款金额))"), "finance-amount-basis"),
    (re.compile(r"(?=.*(?:银行|银行账单|对账单))(?=.*(?:不一样|对不上|差额|核平))"), "cash-day-reconcile"),
    (re.compile(r"(?:客户|对方).{0,22}(?:答应|承诺|说|约好).{0,15}(?:付|打款|给)|钱还没到.{0,10}核销"), "collection-followup"),
    (re.compile(r"客户.{0,24}(?:说.{0,15}付|答应.{0,15}付|承诺.{0,15}付|约好.{0,15}付)|催款|催收|下次跟进"), "collection-followup"),
    (re.compile(r"(?=.*(?:发票|开票|原票|开的票|开好的票))(?=.*(?:签收|收到|回执|送达|交付|退回|补齐))"), "invoice-application-delivery"),
    (re.compile(r"(?=.*(?:月报|项目月结))(?=.*(?:回执|异议|回复|签收))"), "project-report-receipt"),
    (re.compile(r"(?=.*(?:月结|分摊))(?=.*(?:卡在|卡住|差异|哪一步|人工成本))"), "close-check"),
    (re.compile(r"(?=.*(?:考勤|出勤))(?=.*(?:错月|更正|直接算工资|直接计薪|重复上传))"), "attendance-upload"),
    (re.compile(r"个人业绩|我的业绩|主播.{0,9}(?:业绩|截图)|本人.{0,8}gsv", re.I), "gsv-entry"),
    (re.compile(r"(?=.*(?:没菜单|菜单没了|菜单不见|页面入口|没有菜单))(?=.*(?:报错|保存|权限|没有菜单|菜单没了))"), "help-troubleshooting"),
    (re.compile(r"(?:还欠多少|剩多少应收|应收余额|逾期多久)"), "receivable-overdue"),
)
MODEL_LINK = re.compile(r"(?i)(https?://|www\.|\]\(|<\s*/?\s*[a-z]|(?:^|\s)/(?:api|finance|hr|pm)(?:/|\b))")
NUMBER = re.compile(r"(?<![\d.])\d+(?:\.\d+)?")


def enabled():
    return os.environ.get("MBOSS_ASSISTANT_MANUAL_AI") == "1" and provider.enabled()


def safe_question(question):
    """外发拒绝常见身份、财务金额及可识别机密格式，未命中不代表已脱敏。"""
    return not any(pattern.search(question) for pattern in (SENSITIVE, PRIVATE_AMOUNT, MODEL_LINK, NAMED_CONTEXT))


@lru_cache(maxsize=1)
def engine():
    """仅加载本机固定摘要的 ONNX，不下载模型；缺依赖自动使用词法召回。"""
    name=os.environ.get("MBOSS_ASSISTANT_EMBED_DIR")
    if not name:
        return None
    root=Path(name)
    try:
        import numpy
        import onnxruntime
        from tokenizers import Tokenizer
        for file,digest in SEMANTIC_SHA.items():
            with (root/file).open("rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=digest:
                    raise ValueError("模型摘要不匹配")
        tok=Tokenizer.from_file(str(root/"tokenizer.json"))
        tok.enable_truncation(max_length=384)
        tok.enable_padding()
        opt=onnxruntime.SessionOptions()
        opt.intra_op_num_threads=2
        opt.inter_op_num_threads=1
        session=onnxruntime.InferenceSession(str(root/"model.onnx"),sess_options=opt,providers=["CPUExecutionProvider"])
        names={a.name for a in session.get_inputs()}
    except Exception as error:
        # 不输出查询、业务日志、路径或底层错误参数。
        logger.warning("Assistant optional local embedding unavailable: %s",type(error).__name__)
        return None
    return tok,session,names,numpy


def embed(texts):
    tok, session, names, np = engine()
    rows = tok.encode_batch(texts)
    arrays = {"input_ids": np.array([r.ids for r in rows], dtype=np.int64),
              "attention_mask": np.array([r.attention_mask for r in rows], dtype=np.int64),
              "token_type_ids": np.array([r.type_ids for r in rows], dtype=np.int64)}
    values = session.run(None, {key:arrays[key] for key in names})[0][:,0,:]
    return values / np.maximum(np.linalg.norm(values,axis=1,keepdims=True),1e-12)


@lru_cache(maxsize=24)
def index(articles):
    """缓存只按已经授权的章节及正文版本，不持久化查询或账号数据。"""
    _, _, _, np = engine()
    texts=[a.title+"。"+a.body for a in articles]
    return np.concatenate([embed(texts[i:i+4]) for i in range(0,len(texts),4)])


RECEIPTS = ("project-report-receipt", "invoice-application-delivery")


def select(question, visible, prior_ids=()):
    if not visible:
        return []
    q=question.lower()
    # 澄清只在上轮确实给过两个获权选项时继承，先去掉用户明确排除的选项。
    prior = [visible[key] for key in prior_ids if key in visible]
    if set(prior_ids) == set(RECEIPTS):
        positive = re.sub(r"(?:不是|不是指|不指|并非)\s*(?:发票|月报)", "", q)
        invoice = bool(re.search("发票|票的|开票", positive))
        report = bool(re.search("月报|报告", positive))
        if invoice != report:
            key = RECEIPTS[int(invoice)]
            return [visible[key]] if key in visible else []
    hinted = [key for expr,key in CUES if expr.search(q)]
    # 两种回执均可读时在本机澄清，只有一种可读时直接定位。
    if re.search("客户回执|客户回复",q) and not hinted:
        return [visible[key] for key in RECEIPTS if key in visible]
    if hinted:
        return [visible[key] for key in dict.fromkeys(hinted) if key in visible][:2]
    # 仅在没有具体操作时使用页面级入口，显式主题优先于上轮的模糊追问。
    for pattern, key in (
        (r"绩效方案|通用方案|方案库|项目提成模板|(?:删|编辑|修改|保存).{0,10}方案|方案.{0,10}(?:删|编辑|修改|保存)", "scheme-library"),
        (r"项目档案|查看项目详情|关键字段|显示全部字段", "project-archive"),
        (r"核对回款|查回款|回款原单|回款记录", "cash-receipt"),
        (r"(?:出勤|考勤)版本|出勤与工资", "payroll-attendance-basis"),
        (r"工资条|工资单|查看工资|本人工资|我的工资", "own-payroll"),
        (r"提交报销|填写报销|报销退回|怎么报销", "expense-submit"),
    ):
        if re.search(pattern, q):
            return [visible[key]] if key in visible else []
    if prior and (FOLLOWUP.fullmatch(q.strip("？?。 ")) or re.search("再问一次|再联系|哪天再问|两个日期", q)):
        return prior[:2]
    words=knowledge.search(question,visible.values())
    vector=[]
    if engine():
        try:
            articles=tuple(visible.values())
            scores=index(articles) @ embed(["为这个句子生成表示以用于检索相关文章："+question])[0]
            best=float(max(scores))
            vector=[articles[i] for i in sorted(range(len(articles)),key=lambda i: -float(scores[i]))
                    if float(scores[i])>=max(.49,best-.065)]
        except Exception as error:
            logger.warning("Assistant semantic lookup degraded: %s",type(error).__name__)
    return list(dict.fromkeys(words[:2]+vector[:2]))[:3]


def excerpt(question, article):
    """只发标题和最相关 2–4 句，删除路径；不是整份手册。"""
    lines=[line.strip() for line in article.body.splitlines() if line.strip() and not line.startswith(("适用岗位","页面："))]
    grams=knowledge.bigrams(question)
    scores=[len(grams & knowledge.bigrams(line)) for line in lines]
    ids=sorted(sorted(range(len(lines)),key=lambda i:(-scores[i],i))[:4])
    text="\n".join(lines[i] for i in ids)[:650]
    return text if not SENSITIVE.search(text) and not PRIVATE_AMOUNT.search(text) else ""


def compose(question, candidates):
    """模型必须交回摘录中的逐字证据；链接和来源由 MBOSS 重新生成。"""
    passages=[]
    articles={}
    for row in candidates:
        snippet=excerpt(question,row)
        if snippet:
            token=str(len(passages)+1)
            passages.append({"编号":token,"标题":row.title,"摘录":snippet})
            articles[token]=row
    if not passages:
        return "",[]
    result=provider.manual_answer(question,passages)
    if not isinstance(result,dict) or set(result)!={"answer","evidence"}:
        return "",[]
    answer,items=result["answer"],result["evidence"]
    if not isinstance(answer,str) or not (1<=len(answer.strip())<=1700) or MODEL_LINK.search(answer) or SENSITIVE.search(answer):
        return "",[]
    if not isinstance(items,list) or not 1<=len(items)<=3:
        return "",[]
    refs=[]
    verified=[]
    for item in items:
        if not isinstance(item,dict) or set(item)!={"id","quote"}:
            return "",[]
        token,quote=item["id"],item["quote"]
        if not isinstance(token,str) or token not in articles or not isinstance(quote,str) or not 6<=len(quote)<=180:
            return "",[]
        if quote not in passages[int(token)-1]["摘录"]:
            return "",[]
        refs.append(articles[token].citation())
        verified.append(quote)
    supported=set(NUMBER.findall(question+" "+" ".join(verified)))
    if not set(NUMBER.findall(re.sub(r"(?m)^\s*\d+[.、)]\s*","",answer)))<=supported:
        return "",[]
    refs = list({row["id"]:row for row in refs}.values())
    if any(row["path"].startswith(("/finance", "/hr")) for row in refs):
        # 金额、核销与工资的结论以获准章节的完整原句输出；模型只选择相关步骤。
        lines = []
        for item in items:
            snippet = passages[int(item["id"])-1]["摘录"]
            lines.extend(line for line in snippet.splitlines() if item["quote"] in line)
        if not lines:
            return "", []
        answer = "\n".join(dict.fromkeys(lines))
    return answer.strip(), refs
