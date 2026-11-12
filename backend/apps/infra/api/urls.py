"""基础设施路由；存活独立公开，字典和审计由服务逐请求鉴权。"""

from django.urls import path
from .views import health
from .management import AuditView, DictionariesView, DictionaryView
from .files import FileDownloadView, FilesView, FileView

urlpatterns = [path("health/", health, name="infra-health")]
urlpatterns += [
    path("files/", FilesView.as_view()),
    path("files/<int:pk>/", FileView.as_view()),
    path("files/<int:pk>/download/", FileDownloadView.as_view()),
    path("dictionaries/", DictionariesView.as_view()),
    path("dictionaries/<int:pk>/", DictionaryView.as_view()),
    path("dictionaries/<int:dictionary_id>/items/", DictionariesView.as_view()),
    path("dictionaries/<int:dictionary_id>/items/<int:pk>/", DictionaryView.as_view()),
    path("audit/", AuditView.as_view()),
    path("audit/<int:pk>/", AuditView.as_view()),
]
