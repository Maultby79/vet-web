"""VASS tracking and the funding report.

Everything here is read from the school's own records (units, results, enrolments) inside `use_school`, so row
level security applies. Only the VET Coordinator (or someone the coordinator has given 'edit_vass') changes
anything: the VASS deadlines. The rest is looking."""
import datetime
from dataclasses import dataclass, field

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import changelog, forms
from .models import Enrolment, Unit, UnitResult, VassDeadline
from .tenancy import use_school
from .views import _with_reason, needs, offering_heading
from .xlsx import workbook_response

QUIET_AFTER_DAYS = 56          # eight weeks with nothing from a provider


def au(d):
    return d.strftime("%d/%m/%Y") if d else ""


# ------------------------------------------------------------------------------------------------ loading

def _sort_key(e):
    o = e.offering
    return (o.course.code, o.provider.name, o.campus.name if o.campus_id else "", e.offering_id,
            e.student.surname.lower(), e.student.first_name.lower(), e.pk)


def load(school, status=Enrolment.ACTIVE):
    """Active enrolments (sorted), the units of each offering, which units each student is doing and the result
    of each, all in a few queries."""
    with use_school(school):
        enrols = list(Enrolment.objects.for_school(school).filter(status=status)
                      .select_related("student", "offering__course", "offering__provider", "offering__campus"))
        units = {}
        for u in Unit.objects.for_school(school).select_related("offering__course", "offering__provider"):
            units.setdefault(u.offering_id, []).append(u)
        for lst in units.values():
            lst.sort(key=lambda u: u.sort_key)
        linked, results = {}, {}
        for r in UnitResult.objects.for_school(school):
            linked.setdefault(r.enrolment_id, set()).add(r.unit_id)
            results[(r.enrolment_id, r.unit_id)] = r
    enrols.sort(key=_sort_key)
    return {"enrols": enrols, "units": units, "linked": linked, "results": results}


def vass_text(e):
    if e.vass_confirmed:
        return f"Yes {au(e.vass_entered_date)}".strip()
    return "Needs update" if e.was_entered_in_vass() else "Not yet"


# ------------------------------------------------------------------------------------------------ readiness

@dataclass
class Readiness:
    enrolment: Enrolment
    heading: str
    total: int = 0
    core_total: int = 0
    linked: int = 0
    missing: list = field(default_factory=list)

    @property
    def ready(self):
        return self.total > 0 and self.linked > 0 and not self.missing

    @property
    def label(self):
        if self.total == 0:
            return "No units set up"
        if self.missing:
            return f"Missing {len(self.missing)} of {self.core_total} core units"
        if self.linked == 0:
            return "No units linked"
        return "Ready"

    @property
    def vass(self):
        return vass_text(self.enrolment)


def readiness(school, data=None, with_schedule=False):
    data = data or load(school)
    rows = []
    for e in data["enrols"]:
        offering_units = data["units"].get(e.offering_id, [])
        mine = data["linked"].get(e.pk, set())
        core = [u for u in offering_units if u.unit_type == "Core"]
        rows.append(Readiness(
            enrolment=e, heading=offering_heading(e.offering, with_schedule), total=len(offering_units),
            core_total=len(core), linked=len(mine), missing=[u.unit_code for u in core if u.pk not in mine]))
    return rows


@needs("view_vass")
def vass_status(request):
    user, school = request.user, request.user.school
    see_units = user.has_cap("view_results")
    rows = readiness(school, with_schedule=user.has_cap("view_schedule"))
    counts = {"all": len(rows), "notentered": sum(1 for r in rows if not r.enrolment.vass_confirmed),
              "problems": sum(1 for r in rows if see_units and not r.ready)}
    show = request.GET.get("show", "all")
    if show == "notentered":
        rows = [r for r in rows if not r.enrolment.vass_confirmed]
    elif show == "problems" and see_units:
        rows = [r for r in rows if not r.ready]
    else:
        show = "all"
    groups, last = [], None
    for r in rows:
        if r.enrolment.offering_id != last:
            groups.append({"heading": r.heading, "rows": []})
            last = r.enrolment.offering_id
        groups[-1]["rows"].append(r)
    return render(request, "core/vass_status.html", {"groups": groups, "counts": counts, "show": show,
                                                       "see_units": see_units})


@needs("view_vass")
def vass_status_export(request):
    user, school = request.user, request.user.school
    see_units = user.has_cap("view_results")
    rows = readiness(school, with_schedule=False)
    headers = ["Student number", "Student", "Provider", "Course", "VE", "Scored", "Entered in VASS", "Why it is back"]
    if see_units:
        headers[6:6] = ["Units set up", "Missing core units", "Status"]
    out = []
    for r in rows:
        e, o = r.enrolment, r.enrolment.offering
        row = [e.student.student_number, str(e.student), o.provider.name, f"{o.course.code} - {o.course.name}",
               o.ve_classification, e.scored, r.vass, e.vass_update_reason]
        if see_units:
            row[6:6] = [r.total, ", ".join(r.missing), r.label]
        out.append(row)
    changelog.record_changes(user, "export", model="VASS status", object_id="", summary=f"{len(out)} enrolments",
                             changes=[])
    return workbook_response("VASS_status.xlsx", "VASS", headers, out)


# ------------------------------------------------------------------------------------------------ deadlines

@dataclass
class DeadlineStatus:
    deadline: VassDeadline
    required: int = 0
    entered: int = 0
    missing: list = field(default_factory=list)       # (student name, unit code)
    overdue: bool = False
    days: int = 0

    @property
    def outstanding(self):
        return self.required - self.entered

    @property
    def applies(self):
        bits = [b for b in (self.deadline.scored_filter, self.deadline.ve_filter) if b]
        return " + ".join(bits) if bits else "All active enrolments"


def deadline_status(deadline, data, today=None):
    today = today or datetime.date.today()
    st = DeadlineStatus(deadline=deadline)
    for e in data["enrols"]:
        if deadline.scored_filter and e.scored != deadline.scored_filter:
            continue
        if deadline.ve_filter and e.offering.ve_classification != deadline.ve_filter:
            continue
        mine = data["linked"].get(e.pk, set())
        for u in data["units"].get(e.offering_id, []):
            # a result is needed for every core unit, and for each elective this student is actually doing
            if not (u.unit_type == "Core" or u.pk in mine):
                continue
            st.required += 1
            r = data["results"].get((e.pk, u.pk))
            if r is not None and r.result_code:
                st.entered += 1
            else:
                st.missing.append((str(e.student), u.unit_code))
    st.days = (deadline.due_date - today).days
    st.overdue = st.days < 0 and st.outstanding > 0
    return st


@needs("view_vass")
def vass_deadlines(request):
    user, school = request.user, request.user.school
    see_units = user.has_cap("view_results")
    with use_school(school):
        deadlines = list(VassDeadline.objects.for_school(school))
    data = load(school) if see_units else None
    statuses = [deadline_status(d, data) if see_units else DeadlineStatus(deadline=d, days=(d.due_date - datetime.date.today()).days)
                for d in deadlines]
    return render(request, "core/vass_deadlines.html", {
        "statuses": statuses, "see_units": see_units, "can_edit": user.has_cap("edit_vass")})


@needs("edit_vass")
def deadline_edit(request, pk=None):
    school = request.user.school
    instance = get_object_or_404(VassDeadline.objects.for_school(school), pk=pk) if pk else None
    before = changelog.snapshot(instance) if instance else None
    form = forms.VassDeadlineForm(request.POST or None, instance=instance, school=school)
    if instance:
        _with_reason(form)
    if request.method == "POST" and form.is_valid():
        reason = form.cleaned_data.get("reason", "") if instance else ""
        obj = form.save()
        changelog.record(request.user, "update" if pk else "create", obj, before=before, reason=reason)
        messages.success(request, "Saved.")
        return redirect("vass_deadlines")
    return render(request, "core/vass_deadline_form.html", {"form": form, "creating": pk is None})


@needs("edit_vass")
@require_POST
def deadline_delete(request, pk):
    obj = get_object_or_404(VassDeadline.objects.for_school(request.user.school), pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Say why you are deleting this deadline. Nothing was deleted.")
        return redirect("deadline_edit", pk=pk)
    changelog.record(request.user, "delete", obj, before=changelog.snapshot(obj), reason=reason)
    obj.delete()
    messages.success(request, "Deleted.")
    return redirect("vass_deadlines")


# ------------------------------------------------------------------------------------------------ funding report

@dataclass
class FundingStudent:
    enrolment: Enrolment
    units: int = 0
    hours_enrolled: int = 0
    hours_completed: int = 0
    no_hours: int = 0

    @property
    def vass(self):
        return vass_text(self.enrolment)


@dataclass
class FundingGroup:
    heading: str
    provider: str
    ve: str
    last_results: object = None
    days: object = None
    students: list = field(default_factory=list)

    @property
    def quiet(self):
        return self.days is None or self.days > QUIET_AFTER_DAYS

    @property
    def hours_enrolled(self):
        return sum(s.hours_enrolled for s in self.students)

    @property
    def hours_completed(self):
        return sum(s.hours_completed for s in self.students)


def funding_report(school, today=None, with_schedule=False):
    today = today or datetime.date.today()
    data = load(school)
    groups = {}
    for e in data["enrols"]:
        g = groups.get(e.offering_id)
        if g is None:
            g = groups[e.offering_id] = FundingGroup(heading=offering_heading(e.offering, with_schedule),
                                                     provider=e.offering.provider.name, ve=e.offering.ve_classification)
        units = {u.pk: u for u in data["units"].get(e.offering_id, [])}
        fs = FundingStudent(enrolment=e)
        for uid in data["linked"].get(e.pk, set()):
            unit = units.get(uid)
            if unit is None:
                continue
            fs.units += 1
            if unit.nominal_hours is None:
                fs.no_hours += 1
                continue
            fs.hours_enrolled += unit.nominal_hours
            r = data["results"].get((e.pk, uid))
            if r is not None and r.result_code == "C":
                fs.hours_completed += unit.nominal_hours
        g.students.append(fs)
    # when each class last got a real result (a blank placeholder doesn't count)
    for e in data["enrols"]:
        g = groups[e.offering_id]
        for uid in data["linked"].get(e.pk, set()):
            r = data["results"].get((e.pk, uid))
            if r is not None and r.result_code and r.date_entered and (g.last_results is None or r.date_entered > g.last_results):
                g.last_results = r.date_entered
    for g in groups.values():
        g.days = (today - g.last_results).days if g.last_results else None
    return list(groups.values()), data


def missing_hours(data):
    """Units with no nominal hours in a class that has active students: a gap here is a gap in what is claimed."""
    active_offerings = {e.offering_id for e in data["enrols"]}
    doing = {}
    for e in data["enrols"]:
        for uid in data["linked"].get(e.pk, set()):
            doing[uid] = doing.get(uid, 0) + 1
    rows = []
    for off_id, units in data["units"].items():
        if off_id not in active_offerings:
            continue
        for u in units:
            if not u.nominal_hours:
                rows.append({"unit": u, "students": doing.get(u.pk, 0)})
    rows.sort(key=lambda r: (r["unit"].offering.course.code if hasattr(r["unit"], "offering") else "", r["unit"].unit_code))
    return rows


@needs("view_funding")
def funding(request):
    groups, data = funding_report(request.user.school, with_schedule=request.user.has_cap("view_schedule"))
    return render(request, "core/funding.html", {
        "groups": groups, "quiet": [g for g in groups if g.quiet], "missing_hours": missing_hours(data),
        "quiet_days": QUIET_AFTER_DAYS})


@needs("view_funding")
def funding_export(request):
    groups, _data = funding_report(request.user.school)
    headers = ["Provider", "Class", "VE", "Last results received", "Student number", "Student", "Year of study",
               "Scored", "Units", "Hours enrolled", "Hours completed", "Units with no hours", "In VASS", "Match"]
    rows = []
    for g in groups:
        for s in g.students:
            e = s.enrolment
            rows.append([g.provider, g.heading, g.ve, au(g.last_results) or "None yet", e.student.student_number,
                         str(e.student), e.year_of_study, e.scored, s.units, s.hours_enrolled, s.hours_completed,
                         s.no_hours, s.vass, ""])
    changelog.record_changes(request.user, "export", model="funding report", object_id="",
                             summary=f"{len(rows)} enrolments", changes=[])
    return workbook_response("Enrolment_and_funding.xlsx", "Enrolment and funding", headers, rows)
