"""问答、反馈的事务及授权回读；默认手册问答不外发，通用问答需显式选择。"""
import hashlib
import json
import re
from pathlib import Path
from functools import cache
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from apps.infra.services.authorization_audit import record_read, record_change
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from apps.pm.models import Project
from ..models import Feedback, Thread, Turn
from . import knowledge, provider, rag

CONVERSATION = "assistant.conversation"
FEEDBACK = "assistant.feedback"
MANUAL = Path(__file__).resolve().parents[1] / "manual.md"
PUBLIC_NAV = frozenset({"/", "/login", "/password"})
# 首版只索引有显式业务菜单的完整章节；管理控制面和系统聚合页默认不透出。
SAFE_TEXT = re.compile(r"(?i)(sk-[a-z0-9_-]{12,}|bearer\s+\S+|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\d{11,}|(?:密码|口令|验证码|api\s*key)\s*[:：=]\s*\S+)")
KEY = re.compile(r"[A-Za-z0-9_-]{12,64}\Z")


def request_key(value):
    if not KEY.fullmatch(value or ""):
        raise ValidationError("缺少有效请求标识")
    return value


def text_value(value, limit):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit or SAFE_TEXT.search(value):
        raise ValidationError("请填写不包含敏感信息的有效文本")
    return value.strip()


# 这不是通用脱敏器；命中常见敏感和内部业务词时强制留在手册模式。
GENERAL_BLOCK = re.compile(
    r"(?i)mboss|工资|薪资|工号|身份证|手机号|银行卡|账户余额|工资单|回款|核销|报销|结款|员工档案|"
    r"出勤|考勤|发票|流水|内部资料|客户名单|口令|密码|验证码|api\s*key|access\s*token"
)
GREETINGS = frozenset({"你好", "您好", "哈喽", "嗨", "hi", "hello", "在吗", "早上好", "下午好", "晚上好", "谢谢", "谢谢你"})


class GeneralUnavailable(RuntimeError):
    """供应商未返回可用答复，不保存虚假回答，允许用户自行重试。"""


def welcome_reply(question):
    """寒暄无需检索或外发，业务问题保留原有检索链路。"""
    phrase = re.sub(r"[\s，。！？!?,.]+", "", question).casefold()
    if phrase not in GREETINGS:
        return ""
    if phrase in {"谢谢", "谢谢你"}:
        return "不客气。有别的问题也可以继续问我。"
    return "你好！可以告诉我你想在哪个页面办理什么业务。"


def positive_id(value):
    if type(value) is not int or not 1 <= value <= 9223372036854775807:
        raise ValidationError("无效记录编号")
    return value


def signature(*data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def allowed_articles(policy):
    menus = {x["path"]: x["code"].split(".menu.", 1)[0] for x in policy.menus() if ".menu." in x["code"]}
    @cache
    def can_read(path):
        if path in PUBLIC_NAV:
            return True
        if path == "/pm":
            return any(can_read(p) for p in ("/pm/close-reviews", "/pm/month-results"))
        if path == "/hr":
            return any(can_read(p) for p in ("/hr/attendance-months", "/hr/payroll-runs", "/hr/employee-costs"))
        resource = menus.get(path)
        if not resource:
            return False
        try:
            policy.require_action(resource, "view")
            return True
        except PermissionDenied:
            return False
    delivery_visible = permitted(policy, "pm.client_delivery", "view")
    return {key: row for key, row in knowledge.load_manual(MANUAL).items()
            if all(can_read(path) for path in row.routes)
            and (key not in {"project-report-receipt", "project-close-and-receipts"} or delivery_visible)}


def permitted(policy, resource, action):
    try:
        policy.require_action(resource, action)
        return True
    except PermissionDenied:
        return False


def owned(policy, user_id, pk):
    # 即使错误配置了更宽角色，该工作台仍只提供本人的历史。
    return policy.scope(CONVERSATION, "view").get(Thread.objects.filter(owner_id=user_id), pk)


def snapshot(t, catalog):
    if not all((e.get("id") in catalog and catalog[e["id"]].revision == e.get("revision")) for e in t.citations):
        return "手册或可见范围已变化，请重新提问。", [], "manual"
    return t.answer, t.citations, t.mode


def context_for(policy, thread, visible, question):
    """上下文只继承本人最近一轮。品牌名称必须来自当前仍可读取名称的项目。"""
    last = thread.turns.order_by("-id").first() if thread else None
    state = dict(last.task_context) if last else {}
    refs = snapshot(last, visible)[1] if last else []
    prior = [ref["id"] for ref in refs]
    if not prior or re.search(r"换个话题|换个问题|重新开始|另一个项目|换品牌|切换品牌", question):
        state, prior = {}, []
    period = re.search(r"(?<!\d)(20\d{2})[-年](0?[1-9]|1[0-2])(?:月|(?!\d))", question)
    if period:
        state["month"] = f"{period[1]}-{int(period[2]):02d}"
    brand = re.search(r"(?:品牌|项目)[：:]\s*([^，。；;？?\n]{1,80})", question)
    if brand:
        state.pop("project_id", None)
        prior = []
    if brand or state.get("project_id"):
        try:
            depts = policy.departments_with_access("pm.project", "view", plain_fields=("name",))
            projects = policy.scope("pm.project", "view").filter(Project.objects.filter(department_id__in=depts))
            matches = projects.filter(name=brand[1].strip()) if brand else projects.filter(pk=state["project_id"])
            options = list(matches.values_list("pk", "name")[:2])
            state.pop("project_id", None)
            if len(options) == 1:
                state["project_id"] = options[0][0]
        except PermissionDenied:
            state.pop("project_id", None)
    return last.pk if last else None, state, prior


def scoped_answer(policy, text, state, refs):
    """回读时重新核对业务名称和办理权限。"""
    if not refs:
        return text
    if len(refs) == 1:
        action = {
            "bank-receipt-claim": ("finance.bank_entry", "claim", "按品牌认领"),
            "collection-followup": ("finance.collection_follow", "follow", "登记沟通"),
            "invoice-application-delivery": ("finance.invoice_application", "deliver", "登记交付"),
            "project-report-receipt": ("pm.client_delivery", "receipt", "登记月报回执"),
        }.get(refs[0]["id"])
        if action and not permitted(policy, action[0], action[1]):
            text += f"\n\n当前账号可查阅流程，「{action[2]}」需由获授权经办人办理。"
    labels = []
    if state.get("project_id"):
        try:
            project = policy.scope("pm.project", "view").get(Project.objects.all(), state["project_id"])
            if policy.read_fields("pm.project", "view", project).get("name") == "PLAIN":
                labels.append(project.name)
        except PermissionDenied:
            pass
    if state.get("month"):
        labels.append(state["month"])
    return "本轮办理范围 · " + " · ".join(labels) + "\n" + text if labels else text


def local_reply(selected, question, prior):
    """澄清和高频跟进给出可直接办理的步骤，缺少依据时不猜测。"""
    ids = [r.key for r in selected]
    if set(ids) == set(rag.RECEIPTS):
        return "你要登记发票交付回执，还是客户月报回执？", selected
    if not selected:
        return "在你可查看的手册中没有找到对应步骤。可以补充页面名、业务类型，或提交使用问题。", []
    article = selected[0]
    if article.key == "collection-followup" and "collection-followup" in prior and re.search("再问|再联系|哪天|跟进日", question):
        return "把你准备再联系客户的日期填在「下次跟进日」，客户约定打款的日期填在「客户承诺付款日」。这次记录沟通后，应收余额仍按实际到账和核销原单核对。", [article]
    return f"{article.title}\n\n{article.body}"[:5000], [article]


def ask(actor, question, thread_id, key, *, channel="manual", manual_ai=False):
    # 老客户端及历史手册请求继续沿用旧签名。
    sig = signature(question, thread_id, "general") if channel == "general" else (
        signature(question, thread_id, "manual-ai") if manual_ai else signature(question, thread_id)
    )
    policy = for_user(actor)
    uid = policy.current_user().pk
    thread = owned(policy, uid, thread_id) if thread_id is not None else None
    external_action = "general_chat" if channel == "general" else "manual_ai" if manual_ai else None
    policy.require_action(CONVERSATION, "view")
    authorized = policy.require_create(CONVERSATION, {"owner_id": uid}, action="ask")
    policy.require_write_fields(CONVERSATION, "ask", authorized, ("question",))
    if external_action:
        policy.require_action(CONVERSATION, external_action)
    prior = Turn.objects.filter(owner_id=uid, request_key=key).first()
    recent = Turn.objects.filter(owner_id=uid, created_at__gte=timezone.now()-timedelta(minutes=1))
    if not prior and recent.count() >= 8:
        raise ValidationError("请求过于频繁，请稍后再试")
    general_reply, model_answer, model_refs, source_turn = "", "", [], None
    if channel == "general" and not prior:
        if GENERAL_BLOCK.search(question) or not rag.safe_question(question):
            raise ValidationError("请切回手册问答，或删去敏感信息。")
        general_reply = provider.general_answer(question)
        if not general_reply:
            raise GeneralUnavailable()
    elif manual_ai and not prior and rag.enabled() and rag.safe_question(question) and not welcome_reply(question):
        visible = allowed_articles(policy)
        source_turn, _, earlier = context_for(policy, thread, visible, question)
        selected = rag.select(question, visible, earlier)
        if selected and {r.key for r in selected} != set(rag.RECEIPTS):
            model_answer, model_refs = rag.compose(question, selected)
    with transaction.atomic(), control_transaction():
        fresh = for_user(actor)
        user = fresh.current_user()
        fresh.require_action(CONVERSATION, "view")
        authorized = fresh.require_create(CONVERSATION, {"owner_id": user.pk}, action="ask")
        fresh.require_write_fields(CONVERSATION, "ask", authorized, ("question",))
        if external_action:
            fresh.require_action(CONVERSATION, external_action)
        visible = allowed_articles(fresh)
        prior = Turn.objects.filter(owner=user, request_key=key).first()
        if prior:
            if prior.signature != sig:
                raise ValidationError("请求标识与现有记录不符")
            thread = owned(fresh, user.pk, prior.thread_id)
            answer, refs, mode = snapshot(prior, visible)
            return response(fresh, thread, scoped_answer(fresh, answer, prior.task_context, refs), refs, mode)
        if recent.count() >= 8:
            raise ValidationError("请求过于频繁，请稍后再试")
        thread = owned(fresh, user.pk, thread_id) if thread_id is not None else Thread.objects.create(owner=user, title=question[:40])
        state = {}
        if channel == "general":
            answer, refs, mode = general_reply, [], "general"
        elif (greeting := welcome_reply(question)):
            answer, refs, mode = greeting, [], "chat"
        else:
            current_turn, state, earlier = context_for(fresh, thread, visible, question)
            selected = rag.select(question, visible, earlier)
            answer, used = local_reply(selected, question, earlier)
            refs, mode = [r.citation() for r in used], "manual"
            # 模型等待期间还可能发生撤权、手册变更或同一会话并发追问。
            current = {r.key: r.revision for r in selected}
            if model_answer and current_turn == source_turn and all(current.get(r["id"]) == r["revision"] for r in model_refs):
                answer, refs, mode = model_answer, model_refs, "rag"
            if not refs:
                state = {}
        turn = Turn.objects.create(owner=user, thread=thread, question=question, answer=answer, citations=refs,
                            mode=mode, task_context=state, request_key=key, signature=sig)
        thread.save(update_fields=["updated_at"])
        record_change(actor=user, resource=CONVERSATION+".action.ask", action="policy.write", target=turn)
        return response(fresh, thread, scoped_answer(fresh, answer, state, refs), refs, mode)


def response(policy, thread, answer, citations, mode):
    projected = policy.project(CONVERSATION, "view", thread, {"answer":answer, "citations":json.dumps(citations, ensure_ascii=False)})
    record_read(actor=policy.current_user(), resource=CONVERSATION, action="assistant.answer", target=thread.pk)
    return {"thread_id":thread.pk, "answer":projected.get("answer", "无权查看回答正文。"),
            "citations":json.loads(projected.get("citations", "[]")), "mode":mode}


def history(policy, pk):
    actor = policy.current_user()
    thread = owned(policy, actor.pk, pk)
    visible = allowed_articles(policy)
    messages = []
    for row in reversed(list(thread.turns.order_by("-id")[:50])):
        answer, refs, mode = snapshot(row, visible)
        answer = scoped_answer(policy, answer, row.task_context, refs)
        item = policy.project(CONVERSATION, "view", thread, {"question":row.question, "answer":answer, "citations":json.dumps(refs, ensure_ascii=False)})
        if "question" in item:
            messages.append({"role":"user", "text":item["question"], "citations":[]})
        if "answer" in item:
            messages.append({"role":"assistant", "text":item["answer"], "citations":json.loads(item.get("citations", "[]")), "mode":mode})
    record_read(actor=actor, resource=CONVERSATION, action="assistant.view", target=pk)
    title = policy.project(CONVERSATION, "view", thread, {"title":thread.title}).get("title", "使用问答")
    return {"id":pk, "title":title, "messages":messages}


def forget(actor, pk):
    """本人明确删除对话后级联清理轮次；独立反馈继续按维护流程流转。"""
    with control_transaction():
        policy = for_user(actor)
        thread = owned(policy, actor.pk, pk)
        policy.require_object(CONVERSATION, "forget", thread)
        record_change(actor=actor, resource=CONVERSATION+".action.forget", action="policy.write", target=thread)
        thread.delete()


def submit(actor, description, category, key):
    sig = signature(description, category)
    with transaction.atomic(), control_transaction():
        p = for_user(actor)
        user = p.current_user()
        target = p.require_create(FEEDBACK, {"owner_id":user.pk})
        p.require_write_fields(FEEDBACK, "create", target, ("description", "category"))
        prior = Feedback.objects.filter(owner=user, request_key=key).first()
        if prior:
            if prior.signature != sig:
                raise ValidationError("请求标识与现有记录不符")
            return prior
        row = Feedback.objects.create(owner=user, description=description, category=category, request_key=key, signature=sig)
        record_change(actor=user, resource=FEEDBACK+".action.create", action="policy.write", target=row)
        return row


def review_rows(policy, action, mine=True):
    actor = policy.current_user()
    qs = Feedback.objects.order_by("-id")
    if mine:
        qs = qs.filter(owner=actor)
    rows = policy.scope(FEEDBACK, action).filter(qs)[:50]
    out = [{"id":r.id, **policy.project(FEEDBACK, action, r,
            {"description":r.description,"category":r.category,"status":r.status})} for r in rows]
    record_read(actor=actor, resource=FEEDBACK, action=f"assistant.feedback.{action}", target=0)
    return out


def resolve(actor, pk, target_status):
    with transaction.atomic(), control_transaction():
        policy = for_user(actor)
        row = policy.scope(FEEDBACK, "resolve").get(Feedback.objects.select_for_update(), pk)
        policy.require_write_fields(FEEDBACK, "resolve", row, ("status",))
        if {"new":"handling", "handling":"resolved"}.get(row.status) != target_status:
            raise ValidationError("当前状态不能执行该操作")
        row.status = target_status
        row.save(update_fields=["status"])
        record_change(actor=actor, resource=FEEDBACK+".action.resolve", action="policy.write", target=row)
        return row
