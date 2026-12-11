"""Invite-only single sign-on.

Rules (see settings.py): no self sign-up; a first sign-in is linked to an
existing user either by a one-time invitation (Google or Microsoft) or, for
Google only, by an exact VERIFIED email match to a non-privileged user.
Microsoft is never matched on email. After the first link, sign-in uses the
provider's stable account id only.
"""
from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.shortcuts import render
from django.utils import timezone

from .models import Invitation, User

INVITE_SESSION_KEY = "sso_invitation_id"


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False


def _deny(request, reason):
    response = render(request, "core/sso_denied.html", {"reason": reason}, status=403)
    raise ImmediateHttpResponse(response)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return False

    def pre_social_login(self, request, sociallogin):
        # 1. Identity already linked: allowed while the account is active.
        if sociallogin.is_existing:
            if not sociallogin.user.is_active:
                _deny(request, "This account is switched off.")
            return

        # 2. First sign-in with an invitation link.
        inv_id = request.session.get(INVITE_SESSION_KEY)
        if inv_id:
            inv = Invitation.objects.select_related("user").filter(pk=inv_id).first()
            request.session.pop(INVITE_SESSION_KEY, None)
            if inv is None or not inv.is_usable:
                _deny(request, "That invitation has expired or was already used. Ask for a new one.")
            sociallogin.connect(request, inv.user)
            inv.used_at = timezone.now()
            inv.save(update_fields=["used_at"])
            return

        # 3. Google only: exact, provider-VERIFIED email match to an ordinary user.
        if sociallogin.account.provider == "google":
            emails = [e.email for e in sociallogin.email_addresses if e.verified]
            for email in emails:
                matches = list(User.objects.filter(email__iexact=email, is_active=True,
                                                   is_staff=False, is_superuser=False)[:2])
                if len(matches) == 1 and not matches[0].socialaccount_set.filter(provider="google").exists():
                    sociallogin.connect(request, matches[0])
                    return

        _deny(request, "We couldn't match that sign-in to an invited account. "
                       "Ask your school's VET coordinator or the administrator for an invitation.")
