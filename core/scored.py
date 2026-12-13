"""The Scored VET paperwork check (modelled on the desktop app's Phase 27).

For every active enrolment in a course marked as having a scored 3-4 sequence (or any enrolment marked Scored at all):
  - scored not decided yet            -> "Decide scored or unscored"
  - unscored, no consent form         -> "Consent form needed"   (signed by student, school, parent and provider when a
                                                                  student elects NOT to do scored assessment on offer)
  - scored, no assessment plan        -> "Assessment plan to verify"   (verified in VASS before the VCAA due date)
  - scored, but the course isn't set up as having a scored sequence -> "Course not marked as scored"
It supports the audits (February and June), the March funding audit and the monthly compliance review."""
from django.shortcuts import render

from . import changelog
from .models import Enrolment
from .tenancy import use_school
from .views import needs, offering_heading
from .xlsx import workbook_response

DONE = "Complete"


def status_of(e):
    """What is still needed for one enrolment."""
    sequence = e.offering.scored_sequence
    if e.scored == "Scored" and not sequence:
        return "Course not marked as scored"
    if not e.scored:
        return "Decide scored or unscored"
    if e.scored == "Unscored" and not e.consent_form_date:
        return "Consent form needed"
    if e.scored == "Scored" and not e.assessment_plan_date:
        return "Assessment plan to verify"
    return DONE


def build(school, with_schedule, outstanding_only=False):
    with use_school(school):
        enrolments = (Enrolment.objects.for_school(school).filter(status=Enrolment.ACTIVE)
                      .select_related("student", "offering__course", "offering__provider", "offering__campus"))
        rows = []
        for e in enrolments:
            if not e.offering.scored_sequence and e.scored != "Scored":
                continue
            needed = status_of(e)
            if outstanding_only and needed == DONE:
                continue
            consent = (f"Signed {e.consent_form_date:%d/%m/%Y}" if e.consent_form_date
                       else ("Needed" if e.scored == "Unscored" else "n/a"))
            plan = (f"Verified {e.assessment_plan_date:%d/%m/%Y}" if e.assessment_plan_date
                    else ("Needed" if e.scored == "Scored" else "n/a"))
            rows.append({"e": e, "provider": e.offering.provider.name, "class": offering_heading(e.offering, with_schedule),
                         "scored": e.scored or "Not decided", "consent": consent, "plan": plan, "needed": needed,
                         "complete": needed == DONE})
    rows.sort(key=lambda r: (r["provider"].lower(), r["class"].lower(), r["e"].student.surname.lower(),
                             r["e"].student.first_name.lower()))
    return rows


def _outstanding(request):
    return request.GET.get("show", "outstanding") != "all"


@needs("view_scored")
def scored_page(request):
    user = request.user
    outstanding_only = _outstanding(request)
    everyone = build(user.school, user.has_cap("view_schedule"))
    rows = [r for r in everyone if not (outstanding_only and r["complete"])]
    groups, last = [], None
    for r in rows:
        key = (r["provider"], r["class"])
        if key != last:
            groups.append({"provider": r["provider"], "class": r["class"], "rows": []})
            last = key
        groups[-1]["rows"].append(r)
    return render(request, "core/scored.html", {
        "groups": groups, "total": len(everyone), "outstanding": sum(not r["complete"] for r in everyone),
        "shown": len(rows), "show": "outstanding" if outstanding_only else "all", "can_edit": user.can_edit})


@needs("view_scored")
def scored_export(request):
    user = request.user
    rows = [[r["provider"], r["class"], r["e"].student.student_number, str(r["e"].student), r["e"].year_of_study,
             r["scored"], r["consent"], r["plan"], r["needed"]]
            for r in build(user.school, user.has_cap("view_schedule"), _outstanding(request))]
    changelog.record_changes(user, "export", model="scored VET report", object_id="", summary=f"{len(rows)} rows", changes=[])
    return workbook_response("Scored_VET.xlsx", "Scored VET",
                             ["Provider", "Class", "Student ID", "Student", "Year of study", "Scored", "Consent form",
                              "Assessment plan", "Still needed"], rows)
