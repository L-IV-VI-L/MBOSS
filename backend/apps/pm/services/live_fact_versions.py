"""读取实播事实的当前确认版本，保留按物理主键回看的历史行。"""

from django.db.models import Exists, OuterRef, QuerySet

from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession


def with_current_live_sessions(queryset: QuerySet[LiveSession]) -> QuerySet[LiveSession]:
    """用完整场次版本链判定确认头，业务日期等外层筛选只作用于返回行。"""
    newer = LiveSession.objects.filter(
        session_key=OuterRef("session_key"),
        revision_no__gt=OuterRef("revision_no"),
        status_code=ConfirmationStatus.CONFIRMED,
    )
    return queryset.filter(status_code=ConfirmationStatus.CONFIRMED).filter(~Exists(newer))


def with_current_live_participants(queryset: QuerySet[LiveParticipant]) -> QuerySet[LiveParticipant]:
    """参与段与所挂载的场次均须为当前确认版本。"""
    newer = LiveParticipant.objects.filter(
        participant_key=OuterRef("participant_key"),
        revision_no__gt=OuterRef("revision_no"),
        status_code=ConfirmationStatus.CONFIRMED,
    )
    session = with_current_live_sessions(LiveSession.objects.filter(pk=OuterRef("session_id")))
    return queryset.filter(status_code=ConfirmationStatus.CONFIRMED).filter(~Exists(newer), Exists(session))
