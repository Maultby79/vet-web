"""The at-risk report (modelled on the desktop app's Phase 37). One row per student per class, with every reason that applies.

The school sets its own levels (school_settings.py). Agreed rules, with the defaults:
  1. Attendance under 80% AND an academic or behavioural concern note dated in the last 10 weeks.
  2. Attendance under 70%, concern or not.
  3. No results at all yet while classmates in the same class have some.
Attendance comes from the class rolls and is only judged once at least 3 rolls are recorded, so one early absence can't make
a student look at risk (and 'no roll yet' is never read as 0%).
Concern notes are student notes: only people who may see notes get that reason or the concern column. Everyone else sees the
attendance and results reasons only, so the report can't be used to find out that a note exists."""
import datetime

from django.contrib import messages
from django.shortcuts import redirect, render

from . import changelog, school_settings
from .attendance import _active, attendance_pct, _records
from .models import StudentNote, UnitResult
from .tenancy import use_school
from .views import needs, offering_heading
from .xlsx import workbook_response

CONCERNS = ("Academic Concern", "Behavioural Concern")


def build(school, with_schedule, can_see_notes, today=None):
    levels = school_settings.get(school)
    today = today or datetime.date.today()
    since = today - datetime.timedelta(weeks=levels["risk_concern_weeks"])
    enrolments = _active(school)
    ids = [e.pk for e in enrolments]
    recs = _records(school, ids)
    with use_school(school):
        has_result = set(UnitResult.objects.for_school(school).filter(enrolment_id__in=ids).exclude(result_code="")
                         .values_list("enrolment_id", flat=True))
        concerns = {}
        if can_see_notes:
            for n in (StudentNote.objects.for_school(school).filter(category__in=CONCERNS, date__gte=since)
                      .order_by("-date")):
                concerns.setdefault(n.student_id, []).append(f"{n.category.replace(' Concern', '')} ({n.date:%d/%m/%Y})")
    classes_with_results = {e.offering_id for e in enrolments if e.pk in has_result}
    rows = []
    for e in enrolments:
        mine = recs.get(e.pk, [])
        pct = attendance_pct(r.status for r in mine)
        judged = pct is not None and len(mine) >= levels["risk_min_sessions"]
        notes = concerns.get(e.student_id, [])
        reasons = []
        if judged and pct < levels["risk_attendance_alone"]:
            reasons.append(f"Attendance {pct:g}% (under {levels['risk_attendance_alone']}%)")
        elif judged and pct < levels["risk_attendance_with_concern"] and notes:
            reasons.append(f"Attendance {pct:g}% (under {levels['risk_attendance_with_concern']}%) with a concern note")
        if levels["risk_no_results"] and e.pk not in has_result and e.offering_id in classes_with_results:
            reasons.append("No results yet - classmates have results")
        if reasons:
            rows.append({"e": e, "heading": f"{offering_heading(e.offering, with_schedule)} - {e.year_of_study} year",
                         "pct": pct, "rolls": len(mine), "reasons": reasons, "concerns": notes})
    rows.sort(key=lambda r: (r["e"].student.surname.lower(), r["e"].student.first_name.lower(), r["heading"]))
    return rows


def _rows_for(user):
    return build(user.school, user.has_cap("view_schedule"), user.has_cap("view_notes"))


def count(user):
    return len({r["e"].student_id for r in _rows_for(user)})


@needs("view_at_risk")
def at_risk_page(request):
    user = request.user
    rows = _rows_for(user)
    return render(request, "core/at_risk.html", {
        "rows": rows, "students": len({r["e"].student_id for r in rows}), "levels": school_settings.get(user.school),
        "can_set": user.has_cap("edit_at_risk"), "sees_notes": user.has_cap("view_notes")})


@needs("view_at_risk")
def at_risk_export(request):
    rows = [[r["e"].student.student_number, str(r["e"].student), r["heading"], "" if r["pct"] is None else r["pct"],
             r["rolls"], "; ".join(r["reasons"]), "; ".join(r["concerns"])] for r in _rows_for(request.user)]
    changelog.record_changes(request.user, "export", model="at-risk report", object_id="",
                             summary=f"{len(rows)} rows", changes=[])
    return workbook_response("At_Risk_Students.xlsx", "At risk",
                             ["Student ID", "Student", "Class", "Attendance %", "Rolls taken", "Why", "Recent concern notes"], rows)


FIELDS = [("risk_attendance_with_concern", "Attendance under this, plus a recent concern note", "%"),
          ("risk_concern_weeks", "...counting concern notes from the last", "weeks"),
          ("risk_attendance_alone", "Attendance under this, on its own", "%"),
          ("risk_min_sessions", "Only judge attendance after at least", "rolls")]


@needs("edit_at_risk")
def at_risk_settings(request):
    school = request.user.school
    current = school_settings.get(school)
    error, posted = "", {}
    if request.method == "POST":
        posted = request.POST
        if posted.get("restore"):
            new = {k: v for k, v in school_settings.DEFAULTS.items() if k.startswith("risk_")}
        else:
            new = {}
            for key, _label, _unit in FIELDS:
                lo, hi = school_settings.BOUNDS[key]
                raw = posted.get(key, "").strip()
                if not raw.isdigit() or not lo <= int(raw) <= hi:
                    error = f"Each number must be between its lowest and highest allowed value ({lo} to {hi} for '{_label.strip('.')}')."
                    break
                new[key] = int(raw)
            new["risk_no_results"] = posted.get("risk_no_results") == "on"
        reason = posted.get("reason", "").strip()[:300]
        if not error and not reason:
            error = "Say why you are changing the levels."
        if not error:
            changes = [{"field": k, "old": current[k], "new": v} for k, v in new.items() if current[k] != v]
            if changes:
                school_settings.save(school, new)
                changelog.record_changes(request.user, "update", model="at-risk settings", object_id=school.pk,
                                         summary="At-risk levels changed", changes=changes, reason=reason)
            messages.success(request, "Levels saved." if changes else "Nothing was different.")
            return redirect("at_risk")
    shown = [{"key": k, "label": label, "unit": unit, "value": posted.get(k, "") if posted else current[k]}
             for k, label, unit in FIELDS]
    no_results = (posted.get("risk_no_results") == "on") if posted else current["risk_no_results"]
    return render(request, "core/at_risk_settings.html", {"fields": shown, "no_results": no_results, "error": error})
