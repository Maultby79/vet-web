from django.conf import settings
from django.contrib.auth import views as auth_views
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import render

from .adapters import INVITE_SESSION_KEY
from .models import Invitation


def configured_providers():
    return [p for p in ("google", "microsoft") if p in settings.SOCIALACCOUNT_PROVIDERS]


class LoginView(auth_views.LoginView):
    template_name = "core/login.html"

    def post(self, request, *args, **kwargs):
        if not settings.ALLOW_PASSWORD_LOGIN:
            return HttpResponseForbidden("Password sign-in is turned off. Use Google or Microsoft.")
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["providers"] = configured_providers()
        ctx["allow_password"] = settings.ALLOW_PASSWORD_LOGIN
        return ctx


def accept_invite(request, token):
    inv = (Invitation.objects.select_related("user")
           .filter(token_hash=Invitation.hash_token(token)).first())
    if inv is None or not inv.is_usable:
        raise Http404("This invitation is not valid.")
    request.session[INVITE_SESSION_KEY] = inv.pk
    return render(request, "core/invite.html", {"invitee": inv.user, "providers": configured_providers()})
