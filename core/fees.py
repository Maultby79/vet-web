"""The fees checklist for the invoice department: every active enrolment as Student number, Student, Year level,
Provider and Course (never when classes run), in provider then course then student order so it lines up with an
invoice. The department ticks each student once their fees are organised; the VET Coordinator can too."""
import datetime

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from . import changelog
from .models import Enrolment, FeesTick
from .tenancy import use_school
from .views import needs
from .xlsx import workbook_response

TICK = "✓"


def au(d):
    return d.strftime("%d/%m/%Y") if d else ""


def checklist_rows(school):
    """Active enrolments with their tick, sorted by provider, course, student."""
    with use_school(school):
        enrols = list(Enrolment.objects.for_school(school).filter(status=Enrolment.ACTIVE)
                      .select_related("student", "offering__course", "offering__provider", "fees_tick__ticked_by"))
    out = []
    for e in enrols:
        tick = getattr(e, "fees_tick", None)
        out.append({"e": e, "student": e.student, "provider": e.offering.provider.name,
                    "course": f"{e.offering.course.code} - {e.offering.course.name}", "tick": tick})
    out.sort(key=lambda r: (r["provider"].lower(), r["course"].lower(), r["student"].surname.lower(),
                            r["student"].first_name.lower(), r["e"].pk))
    return out


@needs("view_fees")
def fees_checklist(request):
    school, user = request.user.school, request.user
    rows = checklist_rows(school)
    providers = sorted({r["provider"] for r in rows}, key=str.lower)
    provider = request.GET.get("provider", "")
    if provider not in providers:
        provider = ""
    show = "todo" if request.GET.get("show") == "todo" else "all"
    total, done = len(rows), sum(1 for r in rows if r["tick"])
    if provider:
        rows = [r for r in rows if r["provider"] == provider]
    if show == "todo":
        rows = [r for r in rows if not r["tick"]]
    groups = []
    for r in rows:
        key = (r["provider"], r["course"])
        if not groups or groups[-1]["key"] != key:
            groups.append({"key": key, "provider": r["provider"], "course": r["course"], "rows": []})
        groups[-1]["rows"].append(r)
    return render(request, "core/fees.html", {
        "groups": groups, "providers": providers, "provider": provider, "show": show, "total": total, "done": done,
        "shown": len(rows), "can_tick": user.has_cap("tick_fees")})


@needs("tick_fees")
@require_POST
def fees_save(request):
    """Saves the ticks for the rows that were on the page (`shown`), so unticking works and rows that weren't
    on the page are never touched."""
    school, user = request.user.school, request.user
    shown = {int(x) for x in request.POST.getlist("shown") if x.isdigit()}
    ticked = {int(x) for x in request.POST.getlist("ticked") if x.isdigit()} & shown
    today = datetime.date.today()
    added, removed = [], []
    with transaction.atomic(), use_school(school):
        live = {e.pk: e for e in Enrolment.objects.for_school(school).filter(pk__in=shown, status=Enrolment.ACTIVE)
                .select_related("student", "offering__course", "offering__provider")}
        have = {t.enrolment_id: t for t in FeesTick.objects.for_school(school).filter(enrolment_id__in=live)}
        for pk, e in live.items():
            label = f"{e.student} - {e.offering.provider.name}, {e.offering.course.code}"
            if pk in ticked and pk not in have:
                FeesTick.objects.create(school=school, enrolment=e, ticked_by=user, ticked_on=today)
                added.append(label)
            elif pk not in ticked and pk in have:
                have[pk].delete()
                removed.append(label)
        if added or removed:
            changes = ([{"field": f"Fees organised: {x}", "old": "", "new": "Yes"} for x in added]
                       + [{"field": f"Fees organised: {x}", "old": "Yes", "new": ""} for x in removed])
            changelog.record_changes(user, "update", model="fees checklist", object_id="",
                                     summary=f"{len(added)} ticked, {len(removed)} unticked", changes=changes)
    messages.success(request, f"Saved: {len(added)} ticked, {len(removed)} unticked." if (added or removed)
                     else "No changes to save.")
    url = request.POST.get("back", "")
    return redirect(url if url.startswith("/fees/") and "//" not in url else "fees_checklist")


@needs("view_fees")
def fees_export(request):
    rows = checklist_rows(request.user.school)
    headers = ["Student ID", "Student", "Year Level", "Provider", "Course", "Fees Organised"]
    out = [[r["student"].student_number, str(r["student"]), r["student"].year_level, r["provider"], r["course"],
            TICK if r["tick"] else ""] for r in rows]
    changelog.record_changes(request.user, "export", model="fees checklist", object_id="",
                             summary=f"{len(out)} enrolments", changes=[])
    return workbook_response("Fees_Checklist.xlsx", "Fees Checklist", headers, out, widths=[14, 26, 12, 30, 40, 16])
