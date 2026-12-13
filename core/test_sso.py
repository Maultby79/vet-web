from datetime import timedelta

from allauth.account.models import EmailAddress
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .adapters import INVITE_SESSION_KEY, SocialAccountAdapter
from .models import Cluster, Invitation, School, User

PW = "a-long-test-password-1"
GOOGLE = {"google": {"APPS": [{"client_id": "x", "secret": "y"}]}}
BOTH = {**GOOGLE, "microsoft": {"APPS": [{"client_id": "x", "secret": "y"}], "TENANT": "organizations"}}


def make_request(session=None):
    req = RequestFactory().get("/")
    req.session = SessionStore()
    req.user = AnonymousUser()
    for k, v in (session or {}).items():
        req.session[k] = v
    return req


def social_login(provider, uid, email=None, verified=True, user=None):
    emails = [EmailAddress(email=email, verified=verified, primary=True)] if email else []
    return SocialLogin(user=user or User(), account=SocialAccount(provider=provider, uid=uid, extra_data={}),
                       email_addresses=emails)


@override_settings(SOCIALACCOUNT_PROVIDERS=BOTH)
class SsoBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cluster = Cluster.objects.create(name="C")
        cls.school = School.objects.create(name="S", cluster=cluster)
        cls.jo = User.objects.create_user("jo", email="jo@school.edu", password=PW, role="editor", school=cls.school)
        cls.boss = User.objects.create_user("boss", email="boss@school.edu", password=PW, is_staff=True,
                                            is_superuser=True)
        cls.adapter = SocialAccountAdapter()

    def run_pre(self, sl, session=None):
        req = make_request(session)
        self.adapter.pre_social_login(req, sl)
        return req


class GoogleMatching(SsoBase):
    def test_verified_email_match_links_the_account(self):
        sl = social_login("google", "g1", "JO@school.edu")
        self.run_pre(sl)
        self.assertEqual(sl.user, self.jo)
        self.assertTrue(SocialAccount.objects.filter(user=self.jo, provider="google", uid="g1").exists())

    def test_unverified_email_is_denied(self):
        with self.assertRaises(ImmediateHttpResponse) as cm:
            self.run_pre(social_login("google", "g2", "jo@school.edu", verified=False))
        self.assertEqual(cm.exception.response.status_code, 403)
        self.assertFalse(SocialAccount.objects.exists())

    def test_unknown_email_is_denied(self):
        with self.assertRaises(ImmediateHttpResponse):
            self.run_pre(social_login("google", "g3", "stranger@elsewhere.org"))

    def test_privileged_users_are_never_email_matched(self):
        with self.assertRaises(ImmediateHttpResponse):
            self.run_pre(social_login("google", "g4", "boss@school.edu"))

    def test_ambiguous_email_is_denied(self):
        User.objects.create_user("jo2", email="jo@school.edu", password=PW, role="ap", school=self.school)
        with self.assertRaises(ImmediateHttpResponse):
            self.run_pre(social_login("google", "g5", "jo@school.edu"))

    def test_second_google_identity_cannot_hijack_a_linked_user(self):
        SocialAccount.objects.create(user=self.jo, provider="google", uid="original")
        with self.assertRaises(ImmediateHttpResponse):
            self.run_pre(social_login("google", "attacker", "jo@school.edu"))

    def test_inactive_user_is_denied(self):
        self.jo.is_active = False
        self.jo.save()
        with self.assertRaises(ImmediateHttpResponse):
            self.run_pre(social_login("google", "g6", "jo@school.edu"))


class MicrosoftIsNeverEmailMatched(SsoBase):
    def test_matching_email_without_invitation_is_denied(self):
        # Microsoft email addresses are not verified: matching on them is an account-takeover route.
        for verified in (True, False):
            with self.assertRaises(ImmediateHttpResponse):
                self.run_pre(social_login("microsoft", "m1", "jo@school.edu", verified=verified))
        self.assertFalse(SocialAccount.objects.exists())

    def test_invitation_links_microsoft_identity_whatever_its_email_says(self):
        inv, raw = Invitation.create_for(self.jo)
        sl = social_login("microsoft", "m2", "totally-different@other.org", verified=False)
        self.run_pre(sl, session={INVITE_SESSION_KEY: inv.pk})
        self.assertEqual(sl.user, self.jo)
        inv.refresh_from_db()
        self.assertIsNotNone(inv.used_at)

    def test_linked_microsoft_identity_signs_in_without_email(self):
        acct = SocialAccount.objects.create(user=self.jo, provider="microsoft", uid="m3")
        self.run_pre(SocialLogin(user=self.jo, account=acct))  # no exception


class Invitations(SsoBase):
    def test_used_invitation_cannot_be_reused(self):
        inv, _ = Invitation.create_for(self.jo)
        self.run_pre(social_login("microsoft", "m4"), session={INVITE_SESSION_KEY: inv.pk})
        with self.assertRaises(ImmediateHttpResponse):
            self.run_pre(social_login("microsoft", "m5"), session={INVITE_SESSION_KEY: inv.pk})

    def test_expired_invitation_is_denied(self):
        inv, _ = Invitation.create_for(self.jo)
        Invitation.objects.filter(pk=inv.pk).update(expires=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(ImmediateHttpResponse):
            self.run_pre(social_login("microsoft", "m6"), session={INVITE_SESSION_KEY: inv.pk})

    def test_only_a_hash_of_the_token_is_stored(self):
        inv, raw = Invitation.create_for(self.jo)
        self.assertNotIn(raw, inv.token_hash)
        self.assertEqual(inv.token_hash, Invitation.hash_token(raw))

    @override_settings(SOCIALACCOUNT_PROVIDERS=BOTH)
    def test_invite_page_valid_and_invalid_tokens(self):
        _inv, raw = Invitation.create_for(self.jo)
        resp = self.client.get(reverse("accept_invite", args=[raw]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Continue with Google")
        self.assertContains(resp, "Continue with Microsoft")
        self.assertEqual(self.client.get(reverse("accept_invite", args=["not-a-real-token"])).status_code, 404)

    def test_expired_invite_page_is_404(self):
        inv, raw = Invitation.create_for(self.jo)
        Invitation.objects.filter(pk=inv.pk).update(expires=timezone.now() - timedelta(days=1))
        self.assertEqual(self.client.get(reverse("accept_invite", args=[raw])).status_code, 404)

    def test_invite_command_creates_user_with_no_password(self):
        call_command("invite_user", "--email", "New.Person@school.edu", "--role", "ap", "--school", "S",
                     stdout=open("/dev/null", "w"))
        u = User.objects.get(email="new.person@school.edu")
        self.assertFalse(u.has_usable_password())
        self.assertEqual((u.role, u.school), ("ap", self.school))
        self.assertEqual(u.invitations.count(), 1)


class SignInSurface(SsoBase):
    def test_no_open_signup(self):
        self.assertFalse(self.adapter.is_open_for_signup(make_request(), social_login("google", "x")))

    @override_settings(ALLOW_PASSWORD_LOGIN=False)
    def test_password_login_can_be_turned_off(self):
        resp = self.client.post(reverse("login"), {"username": "jo", "password": PW})
        self.assertEqual(resp.status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(ALLOW_PASSWORD_LOGIN=True)
    def test_password_login_works_when_enabled(self):
        resp = self.client.post(reverse("login"), {"username": "jo", "password": PW})
        self.assertEqual(resp.status_code, 302)

    @override_settings(SOCIALACCOUNT_PROVIDERS=GOOGLE, ALLOW_PASSWORD_LOGIN=False)
    def test_login_page_shows_only_configured_providers(self):
        html = self.client.get(reverse("login")).content.decode()
        self.assertIn("Continue with Google", html)
        self.assertNotIn("Continue with Microsoft", html)
        self.assertNotIn("Development sign-in", html)

    @override_settings(SOCIALACCOUNT_PROVIDERS={}, ALLOW_PASSWORD_LOGIN=False)
    def test_login_page_says_so_when_nothing_is_configured(self):
        self.assertContains(self.client.get(reverse("login")), "isn't configured yet")


class AllauthSurface(SsoBase):
    def test_only_social_login_urls_are_exposed(self):
        for path in ("/accounts/signup/", "/accounts/password/reset/", "/accounts/3rdparty/", "/accounts/"):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_cancel_and_error_pages_render(self):
        # Rendered (not a server error); allauth uses 401 for its error page.
        self.assertEqual(self.client.get("/accounts/login/cancelled/").status_code, 200)
        self.assertLess(self.client.get("/accounts/login/error/").status_code, 500)

    def test_allauth_login_path_goes_to_our_sign_in(self):
        self.assertRedirects(self.client.get("/accounts/login/"), reverse("login"), fetch_redirect_response=False)

    @override_settings(SOCIALACCOUNT_PROVIDERS=BOTH)
    def test_starting_sign_in_needs_post(self):
        resp = self.client.post("/accounts/microsoft/login/")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login.microsoftonline.com/organizations/", resp["Location"])
        resp = self.client.post("/accounts/google/login/")
        self.assertIn("accounts.google.com", resp["Location"])
