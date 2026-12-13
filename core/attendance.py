"""Attendance, taken as a class roll (modelled on the desktop app's Phase 36 and 43).

Pick a class (and the year of study, since 1st and 2nd years in the same class are rolled separately) and a date.
Everyone starts as Present; change only the exceptions; one save for the whole class. Opening the same class and date
again edits that roll in place (one record per student per date, never a duplicate). Attendance percentage is worked
out from the rolls taken: Present, Late and Left Early count as attended, only Absent counts against. A student with
no roll yet has no percentage (None), never 0%: 'not taken yet' must never read as 'never turned up'."""
import datetime

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import changelog
from .models import AttendanceRecord, CourseOffering, Enrolment
from .schedules import when_key
from .tenancy import use_school
from .views import needs, offering_heading
from .xlsx import workbook_response

STATUSES = [s for s, _ in AttendanceRecord.STATUSES]


def attendance_pct(statuses):
    """Percent of recorded rolls attended, or None if no roll has been taken."""
    statuses = list(statuses)
    if not statuses:
        return None
    return round(100.0 * sum(1 for s in statuses if s in AttendanceRecord.ATTENDED) / len(statuses), 1)


def _active(school, offering=None, yos=None):
    with use_school(school):
        qs = (Enrolment.objects.for_school(school).filter(status=Enrolment.ACTIVE)
              .select_related("student", "offering__course", "offering__provider", "offering__campus"))
        if offering is not None:
            qs = qs.filter(offering=offering)
        if yos is not None:
            qs = qs.filter(year_of_study=yos)
        return sorted(qs, key=lambda e: (e.student.surname.lower(), e.student.first_name.lower(), e.pk))


def _records(school, enrolment_ids):
    with use_school(school):
        out = {}
        for r in AttendanceRecord.objects.for_school(school).filter(enrolment_id__in=list(enrolment_ids)):
            out.setdefault(r.enrolment_id, []).append(r)
        return out


def roll_classes(school, with_schedule):
    """One entry per class per year of study that has active students, Monday to Friday, AM before PM."""
    groups = {}
    for e in _active(school):
        groups.setdefault((e.offering_id, e.year_of_study), {"o": e.offering, "yos": e.year_of_study, "ids": []})["ids"].append(e.pk)
    recs = _records(school, [i for g in groups.values() for i in g["ids"]])
    out = []
    for g in groups.values():
        dates = {r.date for i in g["ids"] for r in recs.get(i, [])}
        o = g["o"]
        out.append({"o": o, "yos": g["yos"], "students": len(g["ids"]), "rolls": len(dates),
                    "last": max(dates) if dates else None,
                    "label": f"{offering_heading(o, with_schedule)} - {g['yos']} year",
                    "sort": ((*when_key(o.schedule_day, o.session), o.course.code, o.provider.name, g["yos"])
                             if with_schedule else (0, 0, o.course.code, o.provider.name, g["yos"]))})
    out.sort(key=lambda c: c["sort"])
    return out


def _class_or_404(request, offering_id, yos):
    school = request.user.school
    with use_school(school):
        offering = get_object_or_404(CourseOffering.objects.for_school(school).select_related("course", "provider", "campus"),
                                     pk=offering_id)
    rows = _active(school, offering, yos)
    if not rows:
        from django.http import Http404
        raise Http404("No active students in that class")
    return offering, rows


def _date(text):
    try:
        d = datetime.date.fromisoformat((text or "")[:10])
    except ValueError:
        return None
    return d


@needs("view_attendance")
def attendance_home(request):
    classes = roll_classes(request.user.school, request.user.has_cap("view_schedule"))
    return render(request, "core/attendance_home.html", {"classes": classes, "today": datetime.date.today(),
                                                         "can_take": request.user.has_cap("take_attendance")})


@needs("view_attendance")
def attendance_roll(request, offering_id, yos):
    school, user = request.user.school, request.user
    offering, enrolments = _class_or_404(request, offering_id, yos)
    can_take = user.has_cap("take_attendance")
    today = datetime.date.today()
    heading = f"{offering_heading(offering, user.has_cap('view_schedule'))} - {yos} year"
    on = _date(request.POST.get("date") if request.method == "POST" else request.GET.get("date")) or today
    if request.method != "POST" and on > today:
        on = today                                           # nothing can be rolled for a day that hasn't happened
    if request.method == "POST":
        if not can_take:
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied("Your account can look at attendance but not change it.")
        if on > today:
            messages.error(request, "That date is in the future. Nothing was saved.")
            return redirect(f"{request.path}?date={today.isoformat()}")
        with transaction.atomic(), use_school(school):
            have = {r.enrolment_id: r for r in AttendanceRecord.objects.for_school(school)
                    .filter(enrolment__in=enrolments, date=on)}
            changes, counts = [], {s: 0 for s in STATUSES}
            for e in enrolments:
                status = request.POST.get(f"status_{e.pk}", AttendanceRecord.PRESENT)
                if status not in STATUSES:
                    status = AttendanceRecord.PRESENT
                note = " ".join(request.POST.get(f"note_{e.pk}", "").split())[:200]
                counts[status] += 1
                rec = have.get(e.pk)
                if rec is None:
                    AttendanceRecord.objects.create(school=school, enrolment=e, date=on, status=status, note=note,
                                                    taken_by=user)
                    if status != AttendanceRecord.PRESENT or note:
                        changes.append({"field": str(e.student), "old": "(not taken)", "new": status + (f": {note}" if note else "")})
                elif rec.status != status or rec.note != note:
                    changes.append({"field": str(e.student), "old": rec.status + (f": {rec.note}" if rec.note else ""),
                                    "new": status + (f": {note}" if note else "")})
                    rec.status, rec.note, rec.taken_by = status, note, user
                    rec.save(update_fields=["status", "note", "taken_by"])
            first = not have
            if first or changes:
                changelog.record_changes(
                    user, "create" if first else "update", model="attendance", object_id=offering.pk,
                    summary=f"{'Roll taken' if first else 'Roll corrected'}: {heading} on {on:%d/%m/%Y}: "
                            f"{len(enrolments)} students, {counts['Absent']} absent, {counts['Late']} late, "
                            f"{counts['Left Early']} left early", changes=changes)
        messages.success(request, f"Roll saved for {on:%A %d %B %Y}: {len(enrolments)} students.")
        return redirect(f"{request.path}?date={on.isoformat()}")
    recs = _records(school, [e.pk for e in enrolments])
    rows = []
    for e in enrolments:
        mine = recs.get(e.pk, [])
        today_rec = next((r for r in mine if r.date == on), None)
        rows.append({"e": e, "status": today_rec.status if today_rec else AttendanceRecord.PRESENT,
                     "note": today_rec.note if today_rec else "", "pct": attendance_pct(r.status for r in mine),
                     "rolls": len(mine)})
    dates = {}
    for mine in recs.values():
        for r in mine:
            d = dates.setdefault(r.date, {"date": r.date, "absent": 0, "n": 0})
            d["n"] += 1
            d["absent"] += r.status == AttendanceRecord.ABSENT
    return render(request, "core/attendance_roll.html", {
        "heading": heading, "offering": offering, "yos": yos, "rows": rows, "on": on, "today": today,
        "taken": on in dates, "past": sorted(dates.values(), key=lambda d: d["date"], reverse=True),
        "statuses": AttendanceRecord.STATUSES, "can_take": can_take})


@needs("take_attendance")
@require_POST
def attendance_roll_delete(request, offering_id, yos):
    school, user = request.user.school, request.user
    offering, enrolments = _class_or_404(request, offering_id, yos)
    on, reason = _date(request.POST.get("date")), request.POST.get("reason", "").strip()
    if on is None or not reason:
        messages.error(request, "Say why you are removing the roll. Nothing was removed.")
        return redirect(request.path.replace("delete/", "") + (f"?date={on.isoformat()}" if on else ""))
    with transaction.atomic(), use_school(school):
        found = list(AttendanceRecord.objects.for_school(school).filter(enrolment__in=enrolments, date=on))
        if found:
            heading = f"{offering_heading(offering, user.has_cap('view_schedule'))} - {yos} year"
            changelog.record_changes(user, "delete", model="attendance", object_id=offering.pk,
                                     summary=f"Roll removed: {heading} on {on:%d/%m/%Y} ({len(found)} records)",
                                     changes=[{"field": str(r.enrolment.student), "old": r.status, "new": ""} for r in found],
                                     reason=reason[:300])
            AttendanceRecord.objects.for_school(school).filter(pk__in=[r.pk for r in found]).delete()
    messages.success(request, f"Roll for {on:%d/%m/%Y} removed." if found else "There was no roll on that date.")
    return redirect("attendance_roll", offering_id=offering.pk, yos=yos)


# ------------------------------------------------------------------------------------------ report

def report_rows(school, with_schedule, only=None, under=None):
    """Per class and year: every active student with rolls taken, attended, absences, lates, and the percentage."""
    enrolments = _active(school)
    recs = _records(school, [e.pk for e in enrolments])
    groups = {}
    for e in enrolments:
        key = (e.offering_id, e.year_of_study)
        if only and key != only:
            continue
        mine = recs.get(e.pk, [])
        pct = attendance_pct(r.status for r in mine)
        if under is not None and (pct is None or pct >= under):
            continue
        g = groups.setdefault(key, {"o": e.offering, "yos": e.year_of_study, "rows": []})
        g["rows"].append({"e": e, "rolls": len(mine), "pct": pct,
                          "absent": sum(r.status == AttendanceRecord.ABSENT for r in mine),
                          "late": sum(r.status == AttendanceRecord.LATE for r in mine),
                          "left": sum(r.status == AttendanceRecord.LEFT for r in mine)})
    out = []
    for g in groups.values():
        o = g["o"]
        g["heading"] = f"{offering_heading(o, with_schedule)} - {g['yos']} year"
        g["sort"] = ((*when_key(o.schedule_day, o.session), o.course.code, o.provider.name, g["yos"]) if with_schedule
                     else (0, 0, o.course.code, o.provider.name, g["yos"]))
        g["rows"].sort(key=lambda r: (r["pct"] is None, r["pct"] if r["pct"] is not None else 0, r["e"].student.surname.lower()))
        out.append(g)
    out.sort(key=lambda g: g["sort"])
    return out


def _filters(request, school, with_schedule):
    choices = roll_classes(school, with_schedule)
    only = None
    pick = request.GET.get("class", "")
    if "-" in pick:
        a, _, b = pick.partition("-")
        if a.isdigit() and any(c["o"].pk == int(a) and c["yos"] == b for c in choices):
            only = (int(a), b)
    under = request.GET.get("under", "")
    under = float(under) if under.replace(".", "", 1).isdigit() and float(under) <= 100 else None
    return choices, only, under


@needs("view_attendance")
def attendance_report(request):
    school, with_schedule = request.user.school, request.user.has_cap("view_schedule")
    choices, only, under = _filters(request, school, with_schedule)
    groups = report_rows(school, with_schedule, only, under)
    return render(request, "core/attendance_report.html", {
        "groups": groups, "choices": choices, "only": f"{only[0]}-{only[1]}" if only else "",
        "under": request.GET.get("under", "") if under is not None else "",
        "total": sum(len(g["rows"]) for g in groups)})


@needs("view_attendance")
def attendance_report_export(request):
    school, with_schedule = request.user.school, request.user.has_cap("view_schedule")
    _choices, only, under = _filters(request, school, with_schedule)
    rows = []
    for g in report_rows(school, with_schedule, only, under):
        for r in g["rows"]:
            rows.append([g["heading"], r["e"].student.student_number, str(r["e"].student), r["rolls"], r["absent"],
                         r["late"], r["left"], "" if r["pct"] is None else r["pct"]])
    changelog.record_changes(request.user, "export", model="attendance report", object_id="",
                             summary=f"{len(rows)} students", changes=[])
    return workbook_response("Attendance_Report.xlsx", "Attendance",
                             ["Class", "Student ID", "Student", "Rolls taken", "Absent", "Late", "Left early", "Attendance %"], rows)


def student_attendance(school, student, with_schedule):
    """For the student's page: each active class with rolls taken, absences and percentage."""
    enrolments = [e for e in _active(school) if e.student_id == student.pk]
    recs = _records(school, [e.pk for e in enrolments])
    out = []
    for e in enrolments:
        mine = sorted(recs.get(e.pk, []), key=lambda r: r.date, reverse=True)
        out.append({"heading": f"{offering_heading(e.offering, with_schedule)} - {e.year_of_study} year", "rolls": len(mine),
                    "pct": attendance_pct(r.status for r in mine),
                    "missed": [r for r in mine if r.status != AttendanceRecord.PRESENT][:6]})
    return out
