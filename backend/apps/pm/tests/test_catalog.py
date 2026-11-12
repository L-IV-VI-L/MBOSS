"""直播间号不重用，已登记房间可以安全重试。"""

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.pm.models import LiveRoom
from apps.pm.services.catalog import create_live_room


class RoomCatalogTests(TestCase):
    """检查房间编号边界、重复登记和可选平台标识。"""

    def test_room_code_is_stable_and_replay_safe(self):
        opening = {"room_code": "20", "name": "直播二十号", "platform_code": "PLATFORM", "external_room_key": "external-20"}
        first = create_live_room(**opening)
        self.assertEqual(create_live_room(**opening).pk, first.pk)
        with self.assertRaises(ValidationError):
            create_live_room(**{**opening, "name": "另一直播间"})
        self.assertEqual(LiveRoom.objects.count(), 1)

    def test_room_code_and_optional_external_identity(self):
        for code in ("0", "01", "21", True):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                create_live_room(room_code=code, name="样例")
        room = create_live_room(room_code="1", name="样例", external_room_key="sample-identity")
        self.assertTrue(room.is_active)
        self.assertIsNone(room.platform_code)
