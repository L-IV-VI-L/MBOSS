"""导航和受保护管理路由；测试资源永不挂载正式路由。"""

from django.urls import path

from apps.rbac.api import views


urlpatterns = [
    path("menus/", views.MenusView.as_view()),
    path("accounts/<int:user_id>/roles/", views.AccountRolesView.as_view()),
    path("delegated-roles/", views.DelegatedRolesView.as_view()),
    path("delegated-roles/<int:role_id>/", views.DelegatedRoleView.as_view()),
    path("delegated-roles/<int:role_id>/members/", views.DelegatedMembersView.as_view()),
    path("delegated-roles/<int:role_id>/candidates/", views.DelegatedMembersView.as_view(candidates=True)),
    path("roles/", views.RolesView.as_view()),
    path("roles/<int:role_id>/", views.RoleView.as_view()),
    path("roles/<int:role_id>/protection/", views.ProtectionView.as_view()),
    path("roles/<int:role_id>/authorizations/", views.AuthorizationsView.as_view()),
    path("roles/<int:role_id>/delegations/", views.DelegationsView.as_view()),
    path("roles/<int:role_id>/delegations/<int:target_role_id>/", views.DelegationView.as_view()),
    path("roles/<int:role_id>/members/", views.MembersView.as_view()),
    path("roles/<int:role_id>/members/batch/", views.RoleMembersBatchView.as_view()),
    path("roles/<int:role_id>/members/search/", views.MemberSearchView.as_view()),
    path("roles/<int:role_id>/members/<int:user_id>/", views.MemberView.as_view()),
    path("modules/", views.ModulesView.as_view()),
    path("modules/<slug:module_code>/", views.ModuleView.as_view()),
    path("permissions/", views.PermissionsView.as_view()),
]
