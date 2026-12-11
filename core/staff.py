"""Staff & access: the school's VET Coordinator invites colleagues and chooses what each can do.

Safeguards: only the school's own staff are ever listed or changed; every change needs a reason and is written
to the change log; the last active VET Coordinator can't be demoted or deactivated; nobody edits their own
access (so nobody locks themselves out or promotes themselves); invite links are shown once and never emailed."""
from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from django.conf import settings

from . import access, changelog
from .models import Invitation, School, TwoFactor, User
from .permissions import (CAPABILITIES, CAPABILITY_GROUPS, GATED, IMPLIES, ROLES, ROLE_PRESETS, SCHOOL_ROLES, close,
                          tweaks_for)
from .views import needs

SESSION_LINK = "staff_new_invite"


def _school_staff(school):
    return User.objects.filter(school=school, role__in=User.SCHOOL_ROLES, is_superuser=False)


def _active_coordinators(school):
    return _school_staff(school).filter(role=User.EDITOR, is_active=True)


def _role_label(role):
    return ROLES[role][0] if role in ROLES else role


def _state(u):
    if not u.is_active:
        return "Deactivated"
    return "Signed up" if (u.last_login or u.socialaccount_set.exists()) else "Invited, not signed in yet"


def _short(feature):
    return CAPABILITIES[feature].split(":")[0]


def _describe(u):
    """What is recorded in the change log about someone's access (never anything else on the account)."""
    return {"Role": _role_label(u.role),
            "Extra features": ", ".join(_short(c) for c in sorted(u.extra_capabilities or []) if c in CAPABILITIES),
            "Features switched off": ", ".join(_short(c) for c in sorted(u.denied_capabilities or []) if c in CAPABILITIES),
            "Status": "Active" if u.is_active else "Deactivated"}


class StaffForm(forms.Form):
    first_name = forms.CharField(max_length=60, required=False)
    last_name = forms.CharField(max_length=60, required=False)
    role = forms.ChoiceField(choices=[(k, ROLES[k][0]) for k in SCHOOL_ROLES])
    features = forms.MultipleChoiceField(
        choices=[], required=False, widget=forms.CheckboxSelectMultiple,
        label="What this person can do",
        help_text="Choosing a role ticks its usual features. Tick or untick to give this person more or less. "
                  "Features that need others tick them too (changing records means seeing them).")

    def __init__(self, *args, invite=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["features"].choices = list(CAPABILITIES.items())
        if invite:
            self.fields["email"] = forms.EmailField(label="Their work email")
            self.order_fields(["email", "first_name", "last_name", "role", "features"])
        else:
            self.fields["reason"] = forms.CharField(
                max_length=300, label="Why are you changing their access?",
                widget=forms.Textarea(attrs={"rows": 2, "style": "width:100%;max-width:440px"}))


def _preset_json(school):
    overrides = access.school_access(school)[0]
    return {k: sorted(access.role_bundle(school, k, overrides)) for k in SCHOOL_ROLES}


def _groups(school):
    """The feature groups to show: only features this school can currently use or hand out."""
    ok = access.available(school)
    out = []
    for name, items in CAPABILITY_GROUPS:
        shown = [(k, v) for k, v in items.items() if k in ok]
        if shown:
            out.append((name, shown))
    return out


def _form_context(form, school, **extra):
    return {"form": form, "roles": [(k, ROLES[k][0], ROLES[k][1]) for k in SCHOOL_ROLES],
            "presets": _preset_json(school), "implies": {k: sorted(v) for k, v in IMPLIES.items()},
            "groups": _groups(school), **extra}


def _apply_access(user, role, wanted):
    """Set someone's role and the tweaks that make their features match what was ticked, measured against what
    that role includes at THEIR school (which may differ from the standard bundle)."""
    school = user.school
    user.role = role
    wanted = set(wanted) & access.available(school)
    user.extra_capabilities, user.denied_capabilities = tweaks_for(role, wanted, role_features=access.role_bundle(school, role))


def _tabs(active):
    return [("staff_list", "People", active == "people"), ("staff_roles", "Roles", active == "roles")]


@needs("manage_users")
def staff_list(request):
    school = request.user.school
    rows = [{"u": u, "role": _role_label(u.role), "state": _state(u),
             "custom": bool(u.extra_capabilities or u.denied_capabilities),
             "can_manage": u.pk != request.user.pk} for u in _school_staff(school).order_by("-is_active", "last_name", "email")]
    return render(request, "core/staff_list.html", {
        "rows": rows, "new_link": request.session.pop(SESSION_LINK, None), "tabs": _tabs("people"),
        "roles": [(ROLES[k][0], ROLES[k][1]) for k in SCHOOL_ROLES], "days": settings.INVITE_DAYS,
        "releases": _pending_releases(school)})


@needs("manage_users")
def staff_invite(request):
    school = request.user.school
    form = StaffForm(request.POST or None, invite=True)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        email = d["email"].strip().lower()
        if User.objects.filter(username__iexact=email).exists() or User.objects.filter(email__iexact=email).exists():
            form.add_error("email", "That email can't be invited here. If they work at your school, ask them to "
                                    "check they are using their work email, or contact support.")
        else:
            user = User(username=email, email=email, first_name=d["first_name"], last_name=d["last_name"],
                        school=school)
            user.set_unusable_password()
            _apply_access(user, d["role"], d["features"])
            user.save()
            _inv, raw = Invitation.create_for(user, days=settings.INVITE_DAYS)
            request.session[SESSION_LINK] = {"email": email,
                                             "url": request.build_absolute_uri(reverse("accept_invite", args=[raw]))}
            changelog.record_changes(request.user, "create", model="staff access", object_id=user.pk,
                                     summary=email, changes=[{"field": k, "old": "", "new": v}
                                                              for k, v in _describe(user).items() if v])
            messages.success(request, f"Invitation created for {email}. Copy the link below and send it to them.")
            return redirect("staff_list")
    return render(request, "core/staff_form.html", _form_context(form, school, creating=True))


def _target(request, pk):
    return get_object_or_404(_school_staff(request.user.school), pk=pk)


@needs("manage_users")
def staff_edit(request, pk):
    person = _target(request, pk)
    if person.pk == request.user.pk:
        messages.error(request, "You can't change your own access. Ask another VET Coordinator, or contact support.")
        return redirect("staff_list")
    initial = {"first_name": person.first_name, "last_name": person.last_name, "role": person.role,
               "features": sorted(person.caps)}
    form = StaffForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        losing = person.role == User.EDITOR and d["role"] != User.EDITOR
        if losing and person.is_active and _active_coordinators(request.user.school).count() <= 1:
            form.add_error("role", "This is the last VET Coordinator. Make someone else a VET Coordinator first.")
        else:
            before = _describe(person)
            person.first_name, person.last_name = d["first_name"], d["last_name"]
            _apply_access(person, d["role"], d["features"])
            person.save()
            changes = changelog.diff(before, _describe(person))
            changelog.record_changes(request.user, "update", model="staff access", object_id=person.pk,
                                     summary=person.email, changes=changes, reason=d["reason"])
            messages.success(request, "Access updated." if changes else "Nothing about their access changed.")
            return redirect("staff_list")
    return render(request, "core/staff_form.html", _form_context(form, request.user.school, creating=False,
                                                                 person=person, state=_state(person),
                                                                 twofa=TwoFactor.objects.filter(
                                                                     user=person, confirmed_at__isnull=False).exists()))


@needs("manage_users")
@require_POST
def staff_active(request, pk):
    person = _target(request, pk)
    if person.pk == request.user.pk:
        messages.error(request, "You can't deactivate yourself.")
        return redirect("staff_list")
    reason = request.POST.get("reason", "").strip()
    turn_on = request.POST.get("action") == "reactivate"
    if not reason:
        messages.error(request, "Say why. Nothing was changed.")
        return redirect("staff_edit", pk=pk)
    if not turn_on and person.role == User.EDITOR and person.is_active \
            and _active_coordinators(request.user.school).count() <= 1:
        messages.error(request, "This is the last VET Coordinator and can't be deactivated.")
        return redirect("staff_edit", pk=pk)
    before = _describe(person)
    person.is_active = turn_on
    person.save(update_fields=["is_active"])
    changelog.record_changes(request.user, "update", model="staff access", object_id=person.pk,
                             summary=person.email, changes=changelog.diff(before, _describe(person)), reason=reason)
    messages.success(request, "Reactivated." if turn_on else "Deactivated. They can no longer sign in.")
    return redirect("staff_list")


@needs("manage_users")
@require_POST
def staff_new_link(request, pk):
    person = _target(request, pk)
    if not person.is_active or person.socialaccount_set.exists():
        messages.error(request, "A new link is only for people who haven't signed in yet.")
        return redirect("staff_list")
    _inv, raw = Invitation.create_for(person, days=settings.INVITE_DAYS)
    request.session[SESSION_LINK] = {"email": person.email,
                                     "url": request.build_absolute_uri(reverse("accept_invite", args=[raw]))}
    changelog.record_changes(request.user, "update", model="staff access", object_id=person.pk,
                             summary=person.email, changes=[], reason="New invitation link created")
    return redirect("staff_list")


@needs("manage_users")
@require_POST
def staff_reset_2fa(request, pk):
    """Lost phone and no recovery codes: clear a colleague's authenticator so they can set it up again at next sign-in.
    Not for yourself, and not for another VET Coordinator (that is the platform administrator's job), so one
    coordinator account can't strip another's second step."""
    person = _target(request, pk)
    if person.pk == request.user.pk or person.role == User.EDITOR:
        messages.error(request, "Two-step sign-in can't be reset for yourself or another VET Coordinator here. "
                                "Ask the platform administrator.")
        return redirect("staff_list")
    reason = _reason(request)
    if not reason:
        messages.error(request, "Say why. Nothing was changed.")
        return redirect("staff_edit", pk=pk)
    removed, _ = TwoFactor.objects.filter(user=person).delete()
    if not removed:
        messages.error(request, "They haven't set up two-step sign-in, so there is nothing to reset.")
        return redirect("staff_edit", pk=pk)
    changelog.record_changes(request.user, "update", model="staff access", object_id=person.pk,
                             summary=person.email, changes=[{"field": "Two-step sign-in", "old": "Set up", "new": "Reset"}],
                             reason=reason)
    messages.success(request, "Reset. They will set up their authenticator again at their next sign-in.")
    return redirect("staff_list")


# ---------------------------------------------------------------- what each role includes, at this school

def _labels(features):
    return ", ".join(_short(f) for f in sorted(features))


def _reason(request):
    return request.POST.get("reason", "").strip()


@needs("manage_users")
def staff_roles(request):
    school = request.user.school
    overrides = access.school_access(school)[0]
    counts = {}
    for u in _school_staff(school).filter(is_active=True):
        counts[u.role] = counts.get(u.role, 0) + 1
    rows = []
    for key in SCHOOL_ROLES:
        label, desc, _preset = ROLES[key]
        mine = access.role_bundle(school, key, overrides)
        rows.append({"key": key, "label": label, "desc": desc, "people": counts.get(key, 0),
                     "locked": key == User.EDITOR, "custom": key in overrides,
                     "has": mine, "groups": _groups(school)})
    return render(request, "core/staff_roles.html", {
        "rows": rows, "tabs": _tabs("roles"), "implies": {k: sorted(v) for k, v in IMPLIES.items()}})


@needs("manage_users")
@require_POST
def staff_role_save(request, role):
    school = request.user.school
    if role not in SCHOOL_ROLES or role == User.EDITOR:
        messages.error(request, "That role can't be changed. The VET Coordinator always has everything.")
        return redirect("staff_roles")
    reason = _reason(request)
    if not reason:
        messages.error(request, "Say why you are changing it. Nothing was changed.")
        return redirect("staff_roles")
    overrides = access.school_access(school)[0]
    before = access.role_bundle(school, role, overrides)
    ticked = set(request.POST.getlist("features")) & access.available(school)
    after = close(ticked) & access.available(school)
    # Features hidden at this school (not yet switched on) keep whatever the role had, so they aren't lost.
    hidden_kept = (overrides.get(role, set(ROLE_PRESETS.get(role, set()))) & set(CAPABILITIES)) - access.available(school)
    access.save_role_bundle(school, role, after | hidden_kept)
    added, removed = after - before, before - after
    changes = ([{"field": "Features added", "old": "", "new": _labels(added)}] if added else []) + \
              ([{"field": "Features removed", "old": _labels(removed), "new": ""}] if removed else [])
    changelog.record_changes(request.user, "update", model="role access", object_id=role,
                             summary=ROLES[role][0], changes=changes, reason=reason)
    messages.success(request, f"{ROLES[role][0]} updated for your school." if changes else "Nothing changed.")
    return redirect("staff_roles")


@needs("manage_users")
@require_POST
def staff_role_reset(request, role):
    school = request.user.school
    if role not in SCHOOL_ROLES or role == User.EDITOR:
        return redirect("staff_roles")
    reason = _reason(request)
    if not reason:
        messages.error(request, "Say why you are resetting it. Nothing was changed.")
        return redirect("staff_roles")
    before = access.role_bundle(school, role)
    access.save_role_bundle(school, role, access.standard_bundle(role))
    after = access.role_bundle(school, role)
    added, removed = after - before, before - after
    changes = ([{"field": "Features added", "old": "", "new": _labels(added)}] if added else []) + \
              ([{"field": "Features removed", "old": _labels(removed), "new": ""}] if removed else [])
    changelog.record_changes(request.user, "update", model="role access", object_id=role,
                             summary=f"{ROLES[role][0]} reset to standard", changes=changes, reason=reason)
    messages.success(request, f"{ROLES[role][0]} is back to the standard bundle.")
    return redirect("staff_roles")


# ---------------------------------------------------------------- new features: off until the coordinator turns them on

def _pending_releases(school):
    on = set(school.enabled_features or [])
    return [{"key": k, "name": info["name"], "blurb": info["blurb"]} for k, info in GATED.items()
            if k not in on and k in CAPABILITIES]


@needs("manage_users")
def release_enable(request, feature):
    school = request.user.school
    info = GATED.get(feature)
    if info is None or feature not in CAPABILITIES or feature in set(school.enabled_features or []):
        messages.error(request, "That feature isn't waiting to be switched on.")
        return redirect("staff_list")
    standard = {k for k in SCHOOL_ROLES if feature in ROLE_PRESETS.get(k, set())}
    roles = [(k, ROLES[k][0], k in standard, k == User.EDITOR) for k in SCHOOL_ROLES]
    if request.method == "POST":
        reason = _reason(request)
        if not reason:
            messages.error(request, "Say why you are switching it on. Nothing was changed.")
            return render(request, "core/staff_release.html", {"feature": feature, "info": info, "roles": roles,
                                                               "tabs": _tabs("people")})
        chosen = set(request.POST.getlist("roles")) & set(SCHOOL_ROLES)
        chosen.add(User.EDITOR)                                         # the coordinator always gets it
        school = School.objects.get(pk=school.pk)
        school.enabled_features = sorted(set(school.enabled_features or []) | {feature})
        school.save(update_fields=["enabled_features"])
        # Roles the school did not choose are recorded without it; chosen roles that don't include it yet get it.
        overrides = access.school_access(school)[0]
        for key in SCHOOL_ROLES:
            if key == User.EDITOR:
                continue
            current = overrides.get(key, set(ROLE_PRESETS.get(key, set())) & set(CAPABILITIES))
            together = set(info.get("with", ()))
            standard_here = set(ROLE_PRESETS.get(key, set())) & set(CAPABILITIES)
            # a role left out also loses later features that can't work without this one (they would bring it back)
            needing = {f for f in CAPABILITIES if f != feature and close({f}) & ({feature} | together)}
            new = (current | {feature} | (together & standard_here)) if key in chosen else (current - {feature} - together - needing)
            access.save_role_bundle(school, key, new)
        names = ", ".join(ROLES[k][0] for k in SCHOOL_ROLES if k in chosen)
        changelog.record_changes(request.user, "update", model="feature release", object_id=feature,
                                 summary=info["name"], reason=reason,
                                 changes=[{"field": "Switched on", "old": "Off", "new": "On"},
                                          {"field": "Roles that get it", "old": "", "new": names}])
        messages.success(request, f"{info['name']} is now on for: {names}.")
        return redirect("staff_list")
    return render(request, "core/staff_release.html", {"feature": feature, "info": info, "roles": roles,
                                                       "tabs": _tabs("people")})
