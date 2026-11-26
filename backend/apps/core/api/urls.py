"""认证自助与受保护身份管理路由，无公开注册或物理删除。"""

from django.urls import path

from apps.core.api import views


urlpatterns = [
    path("auth/csrf/", views.CsrfView.as_view()),
    path("auth/login/", views.LoginView.as_view()),
    path("auth/me/", views.MeView.as_view()),
    path("auth/capabilities/", views.CapabilitiesView.as_view()),
    path("auth/logout/", views.LogoutView.as_view()),
    path("auth/password/", views.OwnPasswordView.as_view()),
    path("accounts/", views.AccountsView.as_view()),
    path("accounts/search/", views.AccountSearchView.as_view()),
    path("accounts/<int:account_id>/", views.AccountView.as_view()),
    path("accounts/<int:account_id>/password/", views.ResetPasswordView.as_view()),
    path("accounts/<int:account_id>/superuser/", views.SuperuserView.as_view()),
]
