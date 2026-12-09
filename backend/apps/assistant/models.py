"""个人问答与主动提交的问题分开保存；均不包含业务对象快照。"""
from django.conf import settings
from django.db import models


class Thread(models.Model):
    """会话归属不可由客户端选择；删除账号会级联清理个人会话。"""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=80, default="使用问答")
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        db_table = "assistant_thread"
        indexes = [models.Index(fields=["owner", "-updated_at"], name="assistant_thread_owner_time")]


class Turn(models.Model):
    """只保存内部对话与引用，用请求键拦截重放。"""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    thread = models.ForeignKey(Thread, on_delete=models.CASCADE, related_name="turns")
    request_key = models.CharField(max_length=64)
    signature = models.CharField(max_length=64)
    question = models.CharField(max_length=300)
    answer = models.TextField()
    citations = models.JSONField(default=list)
    # 可继承的业务月和已验证项目主键；办理任务及待澄清选项来自同轮引用。
    task_context = models.JSONField(default=dict)
    mode = models.CharField(max_length=8, default="manual")
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        db_table = "assistant_turn"
        constraints = [models.UniqueConstraint(fields=["owner", "request_key"], name="assistant_turn_owner_key")]


class Feedback(models.Model):
    """只有本人主动提交的描述，不复制聊天历史给维护人员。"""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    description = models.CharField(max_length=1000)
    category = models.CharField(max_length=12)
    status = models.CharField(max_length=16, default="new")
    request_key = models.CharField(max_length=64)
    signature = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        db_table = "assistant_feedback"
        constraints = [models.UniqueConstraint(fields=["owner", "request_key"], name="assistant_feedback_owner_key")]
