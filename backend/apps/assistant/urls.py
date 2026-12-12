"""所有入口走统一认证、动作、字段和所有者校验。"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import path
from rest_framework.response import Response
from apps.infra.api.pagination import validate_query
from apps.rbac.api.base import ResourceAPIView
from .models import Thread
from .services import conversations as service, provider, rag


class Base(ResourceAPIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        validate_query(request)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response

    @staticmethod
    def body(request, required, optional=()):
        row = request.data
        if not isinstance(row, dict) or not set(required) <= row.keys() <= set(required) | set(optional):
            raise ValidationError("请求字段不符合规则")
        return row


class Status(Base):
    resource_code = service.CONVERSATION
    action_map = {"get":"view"}
    def get(self, request):
        def can(action):
            try:
                self.policy.require_action(service.FEEDBACK, action)
                return True
            except PermissionDenied:
                return False
        try:
            owner = self.policy.current_user()
            target = self.policy.require_create(service.CONVERSATION, {"owner_id": owner.pk}, action="ask")
            self.policy.require_write_fields(service.CONVERSATION, "ask", target, ("question",))
            ask = True
        except PermissionDenied:
            ask = False
        visible = service.allowed_articles(self.policy)
        suggestions = [key for key in ("project-health", "scheme-library", "cash-receipt", "payroll-attendance-basis") if key in visible]
        manual_ai = ask and service.permitted(self.policy, service.CONVERSATION, "manual_ai") and rag.enabled()
        general = ask and service.permitted(self.policy, service.CONVERSATION, "general_chat")
        return Response({"enabled":True,"provider":provider.MODEL if manual_ai or (general and provider.enabled()) else "manual",
                         "can_review":can("review"),"can_resolve":can("resolve"),"manual_ai":manual_ai,
                         "general_chat":general,"can_ask":ask,"can_feedback":can("create"),"suggestions":suggestions,
                         "can_forget":service.permitted(self.policy, service.CONVERSATION, "forget")})


class Manual(Status):
    def get(self, request):
        rows = service.allowed_articles(self.policy).values()
        return Response({"results":[{**row.citation(), "body":row.body} for row in rows]})


class ThreadList(Status):
    def get(self, request):
        owner = self.policy.current_user()
        rows = self.policy.scope(self.resource_code, "view").filter(Thread.objects.filter(owner=owner)).order_by("-updated_at")[:50]
        return Response({"results":[{"id":r.pk, **self.policy.project(self.resource_code, "view", r, {"title":r.title})} for r in rows]})


class ThreadDetail(Status):
    action_map = {"get":"view", "delete":"forget"}

    def get(self, request, pk):
        return Response(service.history(self.policy, pk))

    def delete(self, request, pk):
        service.forget(request.user, pk)
        return Response(status=204)


class Ask(Base):
    resource_code = service.CONVERSATION
    action_map = {"post":"ask"}
    def post(self, request):
        row = self.body(request, ("question",), ("thread_id", "channel", "manual_ai"))
        channel = row.get("channel", "manual")
        if not isinstance(channel, str) or channel not in ("manual", "general"):
            raise ValidationError("无效问答模式")
        manual_ai = row.get("manual_ai", False)
        if type(manual_ai) is not bool or manual_ai and channel != "manual":
            raise ValidationError("无效手册辅助选项")
        question = service.text_value(row["question"], 300)
        thread = service.positive_id(row["thread_id"]) if "thread_id" in row else None
        try:
            result = service.ask(request.user, question, thread,
                                 service.request_key(request.headers.get("Idempotency-Key")), channel=channel, manual_ai=manual_ai)
        except service.GeneralUnavailable:
            return Response({"code":"service_unavailable"}, status=503)
        return Response(result)


class Feedback(Base):
    resource_code = service.FEEDBACK
    action_map = {"post":"create", "get":"view"}
    def post(self, request):
        row = self.body(request, ("category", "description"), ("thread_id",))
        if row["category"] not in ("usage", "missing", "bug"):
            raise ValidationError("无效问题类型")
        if "thread_id" in row:
            service.owned(self.policy, self.policy.current_user().pk, service.positive_id(row["thread_id"]))
        result = service.submit(request.user, service.text_value(row["description"], 1000), row["category"],
                                service.request_key(request.headers.get("Idempotency-Key")))
        return Response({"id":result.pk,"status":result.status}, status=201)

    def get(self, request):
        return Response({"results":service.review_rows(self.policy, "view")})


class Queue(Base):
    resource_code = service.FEEDBACK
    action_map = {"get":"review"}
    def get(self, request):
        return Response({"results":service.review_rows(self.policy, "review", mine=False)})


class Resolve(Base):
    resource_code = service.FEEDBACK
    action_map = {"post":"resolve"}
    def post(self, request, pk):
        row = self.body(request, ("status",))
        result = service.resolve(request.user, pk, row["status"])
        return Response({"id":result.pk,"status":result.status})


urlpatterns = [
    path("", Status.as_view()), path("manual/", Manual.as_view()), path("threads/", ThreadList.as_view()),
    path("threads/<int:pk>/", ThreadDetail.as_view()), path("ask/", Ask.as_view()),
    path("feedback/", Feedback.as_view()), path("queue/", Queue.as_view()), path("queue/<int:pk>/", Resolve.as_view()),
]
