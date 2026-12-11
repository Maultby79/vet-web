"""Record platform-administrator actions in AdminAccessLog (see the model for what it does and doesn't cover)."""
import time

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver

from .models import AdminAccessLog

SKIP_PREFIXES = ("/admin/jsi18n/", "/static/")


def record(actor, source, summary, *, school_name="", reason=""):
    return AdminAccessLog.objects.create(actor=str(actor)[:200], source=source, school_name=school_name[:160],
                                         summary=str(summary)[:400], reason=reason[:300])


def _who(user):
    return f"{user.get_username()} (admin)"


@receiver(user_logged_in)
def _admin_signed_in(sender, request, user, **kwargs):
    if user.is_staff or user.is_superuser:
        record(_who(user), "sign-in", "Signed in as a platform administrator")


class AdminAccessMiddleware:
    """Logs each request a signed-in administrator makes under /admin/ (method, path and status only: never
    the query string or what was typed, which can contain student names). Must sit after authentication."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if (request.path.startswith("/admin/") and not request.path.startswith(SKIP_PREFIXES)
                and user is not None and user.is_authenticated and (user.is_staff or user.is_superuser)):
            record(_who(user), "admin site", f"{request.method} {request.path} ({response.status_code})")
        return response
