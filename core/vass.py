"""The VASS double check.

The VASS administrator enters data in VASS itself, so they don't tick anything here. They print a sheet of the
enrolments still to enter and mark it off by hand as they go. When they hand it back, the VET Coordinator ticks the
same enrolments in the app, so every "entered in VASS" has been done by one person and confirmed by another."""
from django.contrib import messages
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import changelog
from .models import Enrolment, UnitResult
from .tenancy import use_school
from .views import needs, offering_heading


def needs_entry():
    """Active enrolments not yet entered, plus ones that were entered and have changed since (including students
    withdrawn after they were entered, who need withdrawing in VASS). Withdrawn before ever being entered: nothing to do."""
    return (Q(status=Enrolment.ACTIVE) | Q(vass_entered_date__isnull=False) | ~Q(vass_update_reason="")) & Q(vass_confirmed=False)


def pending(school, with_schedule=False):
    """Enrolments waiting to be entered in VASS, grouped by offering, in a fixed order so the sheet and
    the check-off page line up: course code, provider, campus, then student surname and first name."""
    with use_school(school):
        rows = list(Enrolment.objects.for_school(school)
                    .filter(needs_entry())
                    .select_related("student", "offering__course", "offering__provider", "offering__campus"))
    rows.sort(key=lambda e: (e.offering.course.code, e.offering.provider.name,
                             e.offering.campus.name if e.offering.campus_id else "", e.offering_id,
                             e.student.surname.lower(), e.student.first_name.lower(), e.pk))
    groups, last = [], None
    for e in rows:
        if e.offering_id != last:
            groups.append({"heading": offering_heading(e.offering, with_schedule), "rows": []})
            last = e.offering_id
        groups[-1]["rows"].append(e)
    return groups, len(rows)


@needs("view_enrolments")
def vass_sheet(request):
    """A printable sheet: one line per enrolment still to be entered in VASS, with a box to mark by hand."""
    school = request.user.school
    groups, total = pending(school, with_schedule=request.user.has_cap("view_schedule"))
    changelog.record_changes(request.user, "print", model="VASS sheet", object_id="", summary=f"{total} enrolments",
                             changes=[])
    return render(request, "core/vass_sheet.html", {
        "groups": groups, "total": total, "printed": timezone.localtime(),
        "can_checkoff": request.user.has_cap("confirm_vass")})


@needs("confirm_vass")
def vass_checkoff(request):
    """The VET Coordinator ticks what the printed sheet shows as entered. Only ticks; nothing else is changed."""
    school = request.user.school
    if request.method == "POST":
        wanted = {int(x) for x in request.POST.getlist("enrolments") if x.isdigit()}
        done = 0
        with use_school(school):
            for e in Enrolment.objects.for_school(school).filter(needs_entry(), pk__in=wanted).select_related("student", "offering"):
                before = changelog.snapshot(e)
                e.vass_confirmed = True
                e.save(update_fields=["vass_confirmed"])
                changelog.record(request.user, "update", e, before=before, reason="Entered in VASS (checked against printed sheet)")
                done += 1
        messages.success(request, f"{done} enrolment{'s' if done != 1 else ''} ticked as entered in VASS." if done
                         else "Nothing was ticked.")
        return redirect("vass_checkoff")
    groups, total = pending(school, with_schedule=request.user.has_cap("view_schedule"))
    return render(request, "core/vass_checkoff.html", {"groups": groups, "total": total})


# ---------------------------------------------------------------- unit results: the same double check

VASS_CODE = {"C": "S", "N": "N", "W": "W"}       # how each result is written on the VASS paperwork


def pending_results(school):
    """Results entered here but not yet ticked as entered in VASS, grouped by offering, in a fixed order:
    course code, provider, campus, student surname, first name, unit order."""
    with use_school(school):
        rows = list(UnitResult.objects.for_school(school).exclude(result_code="").filter(vass_confirmed=False)
                    .select_related("unit", "enrolment__student", "enrolment__offering__course",
                                    "enrolment__offering__provider", "enrolment__offering__campus"))
    rows.sort(key=lambda r: (r.enrolment.offering.course.code, r.enrolment.offering.provider.name,
                             r.enrolment.offering.campus.name if r.enrolment.offering.campus_id else "",
                             r.enrolment.offering_id, r.enrolment.student.surname.lower(),
                             r.enrolment.student.first_name.lower(), r.enrolment_id, r.unit.sort_key, r.pk))
    groups, last = [], None
    for r in rows:
        r.vass_code = VASS_CODE.get(r.result_code, r.result_code)
        if r.enrolment.offering_id != last:
            groups.append({"heading": offering_heading(r.enrolment.offering, False), "rows": []})
            last = r.enrolment.offering_id
        groups[-1]["rows"].append(r)
    return groups, len(rows)


@needs("view_results")
def vass_results_sheet(request):
    """Printable: every result still to be entered in VASS, with a box to mark by hand."""
    groups, total = pending_results(request.user.school)
    changelog.record_changes(request.user, "print", model="VASS results sheet", object_id="",
                             summary=f"{total} results", changes=[])
    return render(request, "core/vass_results_sheet.html", {
        "groups": groups, "total": total, "printed": timezone.localtime(),
        "can_checkoff": request.user.has_cap("confirm_vass")})


@needs("confirm_vass")
def vass_results_checkoff(request):
    """The VET Coordinator ticks what the printed sheet shows as entered. One change-log entry per save lists them all."""
    user, school = request.user, request.user.school
    if not user.has_cap("view_results"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied("Your account doesn't include this feature.")
    if request.method == "POST":
        wanted = {int(x) for x in request.POST.getlist("results") if x.isdigit()}
        done = []
        with use_school(school):
            for r in (UnitResult.objects.for_school(school).filter(pk__in=wanted, vass_confirmed=False)
                      .exclude(result_code="").select_related("unit", "enrolment__student")):
                r.vass_confirmed = True
                r.save(update_fields=["vass_confirmed"])
                done.append(r)
            if done:
                changelog.record_changes(
                    user, "update", model="unit results", object_id="",
                    summary=f"{len(done)} result{'s' if len(done) != 1 else ''} ticked as entered in VASS",
                    reason="Entered in VASS (checked against printed sheet)",
                    changes=[{"field": f"{r.enrolment.student} — {r.unit.unit_code}", "old": "Not in VASS", "new": "In VASS"}
                             for r in done])
        messages.success(request, f"{len(done)} result{'s' if len(done) != 1 else ''} ticked as entered in VASS." if done
                         else "Nothing was ticked.")
        return redirect("vass_results_checkoff")
    groups, total = pending_results(school)
    return render(request, "core/vass_results_checkoff.html", {"groups": groups, "total": total})
