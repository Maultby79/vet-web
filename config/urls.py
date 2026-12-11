from django.contrib import admin
from allauth.socialaccount import views as sa_views
from allauth.urls import build_provider_urlpatterns
from django.urls import include, path
from django.views.generic.base import RedirectView

urlpatterns = [
    path("admin/", admin.site.urls),
    # Only the social-login pieces of allauth: no allauth signup, password or email pages.
    path("accounts/login/cancelled/", sa_views.login_cancelled, name="socialaccount_login_cancelled"),
    path("accounts/login/error/", sa_views.login_error, name="socialaccount_login_error"),
    path("accounts/", include(build_provider_urlpatterns())),
    # allauth templates refer to this name; our own sign-in page is the only one.
    path("accounts/login/", RedirectView.as_view(pattern_name="login"), name="account_login"),
    path("", include("core.urls")),
]
