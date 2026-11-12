"""只发布最小部门管理端点，不开放员工或组织批量导入。"""

from django.urls import path

from apps.org.api.views import DepartmentView, DepartmentsView


urlpatterns = [
    path("departments/", DepartmentsView.as_view()),
    path("departments/<int:department_id>/", DepartmentView.as_view()),
]
