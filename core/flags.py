"""Flags (modelled on the desktop app's Roles feature, part 2).

Someone who can look but not change a record flags it with a short note. The VET Coordinator sees every open flag,
looks into it (through the normal screens: a flag never edits the record itself) and records "Changed" or
"Not changed" with an optional reason. The person who raised it sees that outcome once, and acknowledging it clears it
from their list for good. Replaces emailing back and forth. Nobody can flag a record they could not see."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import changelog
from .models import Enrolment, Flag
from .tenancy import use_school
from .views import ENTITIES, VIEW_CAP, needs, offering_heading

MAX_OPEN_PER_PERSON = 50
TYPE_NAMES = {"students": "Student", "enrolments": "Enrolment", "providers": "Provider", "courses": "Course",
              "campuses": "Campus", "offerings": "Course offering", "units": "Unit of competency"}


def _model(key):
    if key not in ENTITIES:
        raise Http404()
    return ENTITIES[key][0]


def label_for(key, obj):
    """What a flag calls the record. Never shows when a class runs: the person reading it may not be allowed to know."""
    if key == "students":
        return f"{obj.student_number} - {obj.surname}, {obj.first_name}"
    if key == "enrolments":
        return f"{obj.student} - {offering_heading(obj.offering, with_schedule=False)}"
    if key == "offerings":
        return offering_heading(obj, with_schedule=False)
    return str(obj)


def counts(user):
    """(open flags for the coordinator, answered flags nobody has acknowledged yet for this person)."""
    if not user.school_id:
        return 0, 0
    school = user.school
    with use_school(school):
        flags = Flag.objects.for_school(school)
        waiting = flags.filter(status=Flag.OPEN).count() if user.has_cap("manage_flags") else 0
        answered = (flags.filter(raised_by=user, status=Flag.RESOLVED, acknowledged=False).count()
                    if user.has_cap("raise_flags") else 0)
    return waiting, answered


def link_for(flag, user):
    """Where the coordinator goes to look at the flagged record, or '' if it is gone or not theirs to open."""
    from django.urls import reverse
    key, pk, school = flag.entity, flag.record_id, flag.school
    if key not in ENTITIES or not user.has_cap(VIEW_CAP.get(key, "view_enrolments")):
        return ""
    with use_school(school):
        obj = _model(key).objects.for_school(school).filter(pk=pk).first()
        if obj is None:
            return ""
        if key == "students" and user.has_cap("view_students"):
            return reverse("student_detail", args=[pk])
        if key == "enrolments" and user.has_cap("view_students"):
            return reverse("student_detail", args=[obj.student_id])
    return reverse("entity_edit", args=[key, pk]) if user.can_edit and key != "students" else ""


@needs("raise_flags")
def flag_new(request, key, pk):
    user, school = request.user, request.user.school
    model = _model(key)
    if not user.has_cap(VIEW_CAP.get(key, "view_enrolments")):
        raise PermissionDenied("You can only flag records you are able to see.")
    qs = model.objects.for_school(school)
    if key == "enrolments":
        qs = qs.select_related("student", "offering__course", "offering__provider", "offering__campus")
    elif key == "offerings":
        qs = qs.select_related("course", "provider", "campus")
    obj = get_object_or_404(qs, pk=pk)
    label = label_for(key, obj)
    note, error = request.POST.get("note", "").strip(), ""
    if request.method == "POST":
        with use_school(school):
            flags = Flag.objects.for_school(school)
            if not note:
                error = "Say what looks wrong."
            elif len(note) > 500:
                error = "Please keep it to 500 characters."
            elif flags.filter(raised_by=user, entity=key, record_id=pk, status=Flag.OPEN).exists():
                error = "You have already flagged this and it hasn't been answered yet."
            elif flags.filter(raised_by=user, status=Flag.OPEN).count() >= MAX_OPEN_PER_PERSON:
                error = "You have a lot of unanswered flags. Wait for some to be answered first."
        if not error:
            with use_school(school):
                flag = Flag.objects.create(school=school, entity=key, record_id=pk, record_label=label[:250], note=note,
                                           raised_by=user)
                changelog.record_changes(user, "create", model="flag", object_id=flag.pk,
                                         summary=f"Flagged {TYPE_NAMES.get(key, key).lower()}: {label}"[:300],
                                         changes=[{"field": "Note", "old": "", "new": note}])
            messages.success(request, "Flagged. The VET Coordinator will look into it and you will see the answer here.")
            return redirect("flags_home")
    back = request.GET.get("next", "")
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        back = ""                                          # only ever link back into this site
    return render(request, "core/flag_form.html", {"label": label, "type": TYPE_NAMES.get(key, key), "note": note,
                                                   "error": error, "back": back})


@needs("raise_flags")
def flags_home(request):
    user, school = request.user, request.user.school
    manager = user.has_cap("manage_flags")
    with use_school(school):
        allf = Flag.objects.for_school(school).select_related("raised_by", "resolved_by")
        open_flags = [{"f": f, "link": link_for(f, user), "type": TYPE_NAMES.get(f.entity, f.entity)} for f in allf.filter(status=Flag.OPEN).order_by("raised_at")] if manager else []
        done = list(allf.filter(status=Flag.RESOLVED).order_by("-resolved_at")[:30]) if manager else []
        mine = list(allf.filter(raised_by=user))
    answered = [f for f in mine if f.status == Flag.RESOLVED and not f.acknowledged]
    waiting = [f for f in mine if f.status == Flag.OPEN]
    older = [f for f in mine if f.status == Flag.RESOLVED and f.acknowledged][:20]
    return render(request, "core/flags.html", {"manager": manager, "open_flags": open_flags, "done": done,
                                               "answered": answered, "waiting": waiting, "older": older,
                                               "resolutions": Flag.RESOLUTIONS})


@needs("manage_flags")
@require_POST
def flag_resolve(request, pk):
    user, school = request.user, request.user.school
    resolution, reason = request.POST.get("resolution", ""), request.POST.get("reason", "").strip()[:300]
    with transaction.atomic(), use_school(school):
        flag = get_object_or_404(Flag.objects.for_school(school), pk=pk)
        if flag.status != Flag.OPEN:
            messages.error(request, "That flag has already been answered.")
        elif resolution not in (Flag.CHANGED, Flag.NOT_CHANGED):
            messages.error(request, "Choose whether you changed it or not. Nothing was saved.")
        else:
            flag.status, flag.resolution, flag.resolution_reason = Flag.RESOLVED, resolution, reason
            flag.resolved_by, flag.resolved_at = user, timezone.now()
            flag.save(update_fields=["status", "resolution", "resolution_reason", "resolved_by", "resolved_at"])
            changelog.record_changes(user, "update", model="flag", object_id=flag.pk,
                                     summary=f"Flag answered ({resolution.lower()}): {flag.record_label}"[:300],
                                     changes=[{"field": "Status", "old": "Open", "new": f"Resolved - {resolution}"}],
                                     reason=reason)
            messages.success(request, "Answered. The person who raised it will see this.")
    return redirect("flags_home")


@needs("raise_flags")
@require_POST
def flag_acknowledge(request, pk):
    user, school = request.user, request.user.school
    with use_school(school):
        flag = get_object_or_404(Flag.objects.for_school(school), pk=pk, raised_by=user, status=Flag.RESOLVED)
        if not flag.acknowledged:
            flag.acknowledged, flag.acknowledged_at = True, timezone.now()
            flag.save(update_fields=["acknowledged", "acknowledged_at"])
    return redirect("flags_home")
