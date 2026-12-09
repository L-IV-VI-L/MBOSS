"""在统一目录中声明个人会话和维护队列，默认不发放权限。"""
from django.db.models import Q
from apps.rbac.services.declarations import (
    ActionSpec, FieldClass, FieldSpec, MenuSpec, ModuleSpec, Ownership, OwnershipAdapter, ResourceSpec,
)
from .models import Feedback, Thread


def owner(row):
    return Ownership(owner_user_id=row.owner_id)


def target(values):
    return Ownership(owner_user_id=values["owner_id"])


def by_owner(uid):
    return Q(owner_id=uid)


def field(name, title, writable=False):
    return FieldSpec(name, title, FieldClass.CONTROLLED, writable=writable)


MODULE = ModuleSpec("assistant", "使用助手", (
    ResourceSpec("conversation", "本人使用问答", "assistant.thread.owner.v1",
        OwnershipAdapter(owner, target, owner_filter=by_owner, query_model=Thread), frozenset({"SELF"}),
        (ActionSpec("view", "查看本人会话"),
         ActionSpec("ask", "向使用助手提问", allows_write=True, state_rule="仅本人会话"),
         ActionSpec("manual_ai", "允许外部模型辅助手册问答", state_rule="本人主动启用，具有本人提问权限"),
         ActionSpec("general_chat", "允许外部模型通用聊天", state_rule="本人选择通用聊天，具有本人提问权限"),
         ActionSpec("forget", "删除本人对话", allows_write=True, state_rule="仅本人会话")),
        (field("title", "会话标题"), field("question", "问题", True), field("answer", "回答"),
         field("citations", "手册出处")),
        (MenuSpec("use", "使用助手", path="/assistant"),)),
    ResourceSpec("feedback", "问题反馈", "assistant.feedback.owner.v1",
        OwnershipAdapter(owner, target, owner_filter=by_owner, query_model=Feedback), frozenset({"SELF", "ALL"}),
        (ActionSpec("view", "查看本人反馈"),
         ActionSpec("create", "提交本人反馈", allows_write=True, state_rule="本人主动提交"),
         ActionSpec("review", "查看维护队列", state_rule="维护角色查看授权反馈，不含会话"),
         ActionSpec("resolve", "更新维护状态", allows_write=True, state_rule="明确维护权限，通过合法状态转换")),
        (field("description", "主动提交的问题", True), field("category", "问题类型", True),
         field("status", "处理状态", True))),
))
