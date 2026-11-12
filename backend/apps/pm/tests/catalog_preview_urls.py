"""隔离预览中的客户及独立直播间登记。"""

from django.http import JsonResponse
from django.urls import path

from apps.pm.models import Client, LiveRoom
from apps.pm.services.catalog import ROOM_CODES, create_live_room
from apps.pm.services.projects import create_client
from apps.pm.tests.business_preview_urls import MAX_ROWS, _body, _query, _text, preview_endpoint


def _client(item):
    return {
        "id": item.id, "name": item.name, "client_code": item.client_code,
        "short_name": item.short_name, "status_code": item.status_code,
    }


def _room(item):
    return {
        "id": item.id, "name": item.name, "room_code": item.room_code, "is_active": item.is_active,
        "platform_code": item.platform_code, "external_room_key": item.external_room_key,
    }


@preview_endpoint("GET", "POST")
def clients(request):
    _query(request, set())
    if request.method == "GET":
        records = Client.objects.order_by("-id")[:MAX_ROWS]
        return JsonResponse({"items": [_client(item) for item in records]})
    data = _body(request, {"request_key", "name"}, {"short_name"})
    record = create_client(
        request_key=_text(data["request_key"], 64), name=_text(data["name"], 128),
        short_name=_text(data.get("short_name", ""), 64, blank=True),
    )
    return JsonResponse(_client(record), status=201)


@preview_endpoint("GET", "POST")
def rooms(request):
    _query(request, set())
    if request.method == "GET":
        records = list(LiveRoom.objects.order_by("room_code")[:MAX_ROWS])
        occupied = set(LiveRoom.objects.filter(room_code__in=ROOM_CODES).values_list("room_code", flat=True))
        order = {code: index for index, code in enumerate(ROOM_CODES)}
        records.sort(key=lambda item: (order.get(item.room_code, len(order)), item.room_code))
        return JsonResponse({"items": [_room(item) for item in records],
                             "available_codes": [code for code in ROOM_CODES if code not in occupied]})
    data = _body(request, {"room_code", "name"}, {"platform_code", "external_room_key"})
    record = create_live_room(
        room_code=_text(data["room_code"], 32), name=_text(data["name"], 64),
        platform_code=_text(data["platform_code"], 32) if "platform_code" in data else None,
        external_room_key=_text(data["external_room_key"], 128) if "external_room_key" in data else None,
    )
    return JsonResponse(_room(record), status=201)


urlpatterns = [
    path("api/preview/catalog-clients/", clients),
    path("api/preview/catalog-rooms/", rooms),
]
