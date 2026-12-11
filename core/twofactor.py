"""Second step after sign-in: a 6-digit code from an authenticator app (with one-time recovery codes).

Who must use it (when settings.TWOFA_ENFORCED is on, which it is by default outside development):
  * VET Coordinators and platform admins/staff, always;
  * everyone at a school whose coordinator has switched on "require for all staff";
  * anyone else who chose to set it up for themselves (then it is checked at every sign-in).
Google/Microsoft sign-in still happens first; this adds a second check inside the app. A person who has not passed it
can reach only the 2-step pages and sign-out.

Secrets are encrypted in the database (Fernet, key from VET_2FA_KEY or derived from DJANGO_SECRET_KEY); recovery codes
are kept only as keyed hashes. A code can be used once (no replays), and five wrong tries lock the check for 5 minutes.
"""
import base64
import datetime
import hashlib
import hmac
import secrets
import time

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.signals import user_logged_in
from django.core import checks
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_POST

from . import changelog, school_settings
from .models import TwoFactor, User

SESSION_KEY = "mfa_uid"            # set once this sign-in has passed the second step
EXEMPT_KEY = "mfa_exempt_until"    # a recent "this person doesn't need it" answer, so we don't ask the database every click
EXEMPT_SECONDS = 300
MAX_FAILURES = 5
LOCK_SECONDS = 300
RECOVERY_COUNT = 10
ALLOWED_PREFIXES = ("/2fa/setup/", "/2fa/verify/", "/logout/", "/static/")
ISSUER = "VET Coordinator"
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # no look-alike characters


# ---- secrets and codes ------------------------------------------------------------------------------------------
def _fernet():
    seed = (settings.TWOFA_KEY or settings.SECRET_KEY).encode()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"vet-2fa|" + seed).digest()))


def encrypt_secret(secret):
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_secret(token):
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def _hash_recovery(code):
    key = hashlib.sha256(b"vet-2fa-recovery|" + settings.SECRET_KEY.encode()).digest()
    return hmac.new(key, code.encode(), hashlib.sha256).hexdigest()


def new_recovery_codes():
    codes = ["".join(secrets.choice(ALPHABET) for _ in range(10)) for _ in range(RECOVERY_COUNT)]
    return [f"{c[:5]}-{c[5:]}" for c in codes]


def _normalise(text):
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def totp_matches(secret, code, last_step):
    """The step number the code belongs to (this or one either side of now), or None. Steps at or before
    last_step are refused, so a code can't be used twice."""
    code = _normalise(code)
    if len(code) != 6 or not code.isdigit():
        return None
    totp = pyotp.TOTP(secret)
    step = int(time.time()) // 30
    for s in (step - 1, step, step + 1):
        if s > last_step and hmac.compare_digest(totp.at(s * 30), code):
            return s
    return None


class Result:
    OK, BAD, LOCKED = "ok", "bad", "locked"


def check_code(user, text, allow_recovery=True):
    """Check a typed code (or recovery code) for this person. Counts failures and locks after too many."""
    with transaction.atomic():
        tf = TwoFactor.objects.select_for_update().filter(user=user, confirmed_at__isnull=False).first()
        if tf is None:
            return Result.BAD
        now = timezone.now()
        if tf.locked_until and tf.locked_until > now:
            return Result.LOCKED
        ok = False
        secret = decrypt_secret(tf.secret_enc)
        step = totp_matches(secret, text, tf.last_step) if secret else None
        if step is not None:
            tf.last_step = step
            ok = True
        elif allow_recovery:
            wanted = _hash_recovery(_normalise(text))
            if len(_normalise(text)) == 10 and wanted in tf.recovery_hashes:
                tf.recovery_hashes = [h for h in tf.recovery_hashes if h != wanted]
                ok = True
        if ok:
            tf.failures, tf.locked_until = 0, None
        else:
            tf.failures += 1
            if tf.failures >= MAX_FAILURES:
                tf.locked_until = now + datetime.timedelta(seconds=LOCK_SECONDS)
                tf.failures = 0
        tf.save()
        return Result.OK if ok else Result.BAD


# ---- who needs it -----------------------------------------------------------------------------------------------
def is_enrolled(user):
    return TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).exists()


def is_required(user):
    if user.is_superuser or user.is_staff or user.role == User.EDITOR:
        return True
    if user.school_id:
        return bool(school_settings.get(user.school)["require_2fa_all"])
    return False


def _log(user, summary, reason=""):
    if user.school_id:   # platform admins have no school, and the log is kept per school
        changelog.record_changes(user, "update", model="two-step sign-in", object_id=user.pk, summary=summary,
                                 changes=[], reason=reason)


# ---- the gate ---------------------------------------------------------------------------------------------------
class TwoFactorMiddleware:
    """Must sit after AuthenticationMiddleware and the tenant middleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.TWOFA_ENFORCED:
            user = getattr(request, "user", None)
            if user is not None and user.is_authenticated and not request.path.startswith(ALLOWED_PREFIXES):
                gate = self.gate(request, user)
                if gate is not None:
                    return gate
        return self.get_response(request)

    @staticmethod
    def gate(request, user):
        session = request.session
        if session.get(SESSION_KEY) == user.pk:
            return None
        now = time.time()
        exempt = session.get(EXEMPT_KEY)
        if exempt and exempt[0] == user.pk and exempt[1] > now:
            return None
        enrolled = is_enrolled(user)
        if not enrolled and not is_required(user):
            session[EXEMPT_KEY] = [user.pk, now + EXEMPT_SECONDS]
            return None
        target = "twofa_verify" if enrolled else "twofa_setup"
        url = redirect(target).url
        if request.method == "GET":
            from urllib.parse import quote
            url += "?next=" + quote(request.get_full_path(), safe="/")
        return redirect(url)


@user_logged_in.connect
def _fresh_sign_in(sender, request, user, **kwargs):
    # Every new sign-in must pass the second step again.
    if request is not None and hasattr(request, "session"):
        request.session.pop(SESSION_KEY, None)
        request.session.pop(EXEMPT_KEY, None)


def _passed(request):
    request.session[SESSION_KEY] = request.user.pk
    request.session.pop(EXEMPT_KEY, None)


def _next(request):
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()) and nxt.startswith("/"):
        return nxt
    return "/"


# ---- views ------------------------------------------------------------------------------------------------------
def _qr_svg(uri):
    return mark_safe(segno.make(uri, error="m").svg_inline(scale=5, border=2, dark="#111", light="#fff"))


@login_required
def twofa_setup(request):
    user = request.user
    if is_enrolled(user):
        return redirect("security")
    key = "twofa_pending"
    secret = request.session.get(key)
    if not secret:
        secret = request.session[key] = pyotp.random_base32()
    error = ""
    if request.method == "POST":
        step = totp_matches(secret, request.POST.get("code", ""), 0)
        if step is None:
            error = "That code didn't match. Check the code in your app and try again."
        else:
            codes = new_recovery_codes()
            with transaction.atomic():
                TwoFactor.objects.filter(user=user).delete()
                TwoFactor.objects.create(user=user, secret_enc=encrypt_secret(secret), confirmed_at=timezone.now(),
                                         last_step=step, recovery_hashes=[_hash_recovery(_normalise(c)) for c in codes])
            request.session.pop(key, None)
            _passed(request)
            _log(user, "Two-step sign-in switched on")
            return render(request, "core/twofa_codes.html", {"codes": codes, "next": _next(request), "fresh": True})
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.email or user.username, issuer_name=ISSUER)
    spaced = " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))
    return render(request, "core/twofa_setup.html", {"qr": _qr_svg(uri), "secret": secret, "secret_spaced": spaced,
                                                     "error": error,
                                                     "required": is_required(user), "next": _next(request)})


@login_required
def twofa_verify(request):
    user = request.user
    if not is_enrolled(user):
        return redirect("twofa_setup")
    if request.session.get(SESSION_KEY) == user.pk:
        return redirect(_next(request))
    error = ""
    if request.method == "POST":
        outcome = check_code(user, request.POST.get("code", ""))
        if outcome == Result.OK:
            _passed(request)
            return redirect(_next(request))
        error = ("Too many wrong tries. Wait five minutes and try again." if outcome == Result.LOCKED
                 else "That code didn't match. Try the newest code in your app, or one of your recovery codes.")
    return render(request, "core/twofa_verify.html", {"error": error, "next": _next(request)})


@login_required
def security(request):
    user = request.user
    tf = TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).first()
    coordinator = bool(user.school_id) and user.role == User.EDITOR
    return render(request, "core/security.html", {
        "enrolled": tf is not None, "required": is_required(user),
        "codes_left": len(tf.recovery_hashes) if tf else 0, "coordinator": coordinator,
        "require_all": school_settings.get(user.school)["require_2fa_all"] if user.school_id else False})


@login_required
@require_POST
def twofa_new_codes(request):
    if check_code(request.user, request.POST.get("code", ""), allow_recovery=False) != Result.OK:
        messages.error(request, "That code didn't match, so the recovery codes were not changed.")
        return redirect("security")
    codes = new_recovery_codes()
    TwoFactor.objects.filter(user=request.user).update(recovery_hashes=[_hash_recovery(_normalise(c)) for c in codes])
    _log(request.user, "Two-step recovery codes replaced")
    return render(request, "core/twofa_codes.html", {"codes": codes, "next": "/security/", "fresh": False})


@login_required
@require_POST
def twofa_disable(request):
    if is_required(request.user):
        messages.error(request, "Two-step sign-in is required for your role, so it can't be switched off.")
        return redirect("security")
    if check_code(request.user, request.POST.get("code", ""), allow_recovery=False) != Result.OK:
        messages.error(request, "That code didn't match, so two-step sign-in is still on.")
        return redirect("security")
    TwoFactor.objects.filter(user=request.user).delete()
    request.session.pop(SESSION_KEY, None)
    _log(request.user, "Two-step sign-in switched off")
    messages.success(request, "Two-step sign-in is off for your account.")
    return redirect("security")


@login_required
@require_POST
def twofa_policy(request):
    user = request.user
    if not (user.school_id and user.role == User.EDITOR):
        messages.error(request, "Only your school's VET Coordinator can change this.")
        return redirect("security")
    want = request.POST.get("require_all") == "on"
    reason = request.POST.get("reason", "").strip()[:300]
    current = school_settings.get(user.school)["require_2fa_all"]
    if not reason:
        messages.error(request, "Say why you are changing this.")
    elif want != current:
        school_settings.save(user.school, {"require_2fa_all": want})
        changelog.record_changes(user, "update", model="two-step policy", object_id=user.school_id,
                                 summary="Two-step sign-in for all staff " + ("required" if want else "no longer required"),
                                 changes=[{"field": "Require for all staff", "old": "Yes" if current else "No",
                                           "new": "Yes" if want else "No"}], reason=reason)
        messages.success(request, "Saved. People who haven't set it up will be asked at their next page.")
    else:
        messages.success(request, "Nothing was different.")
    return redirect("security")


# ---- deploy check -----------------------------------------------------------------------------------------------
@checks.register(checks.Tags.security, deploy=True)
def twofa_check(app_configs, **kwargs):
    if settings.TWOFA_ENFORCED:
        return []
    return [checks.Warning("Two-step sign-in is switched off (VET_REQUIRE_2FA).",
                           hint="Turn it on before real student data goes in.", id="core.W001")]
