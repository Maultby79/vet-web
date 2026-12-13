"""Withdrawing a student, students with no course, the year rollover and the archive.

Archived students and enrolments are kept (nothing is deleted) but hidden from every list, count and report: the
default manager on Student and Enrolment leaves them out. Only the VET Coordinator (or anyone given
'manage_rollover') changes anything here; the rest is looking."""
import datetime

from django import forms as djforms
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import changelog
from .models import CourseOffering, Enrolment, Student, StudentNote
from .tenancy import use_school
from .views import needs, offering_heading
from .xlsx import workbook_response

WITHDRAWAL_REASONS = ["Student choice", "Change of pathway", "Attendance", "Academic progress", "Behaviour",
                      "Left the school", "Provider cancelled the course", "Other"]
LEAVING_REASONS = ["Completed Year 12", "Completed the course", "No VET next year", "Left the school"]
YEARS = ["1st", "2nd"]


def au(d):
    return d.strftime("%d/%m/%Y") if d else ""


def tabs(active):
    return {"life_tabs": [("withdrawals", "Withdrawals"), ("unenrolled", "Students with no course"),
                          ("archive", "Archive")], "life_active": active}


def vass_after_withdrawal(e):
    if not e.was_entered_in_vass():
        return "Was never in VASS"
    if e.vass_confirmed:
        return f"Withdrawn in VASS {au(e.vass_entered_date)}".strip()
    return "Withdraw in VASS"


# ------------------------------------------------------------------------------------------------ withdrawing

class WithdrawForm(djforms.Form):
    date = djforms.DateField(label="Date the student withdrew", widget=djforms.DateInput(attrs={"type": "date"}))
    reason = djforms.ChoiceField(label="Reason", choices=[("", "Choose a reason")] + [(r, r) for r in WITHDRAWAL_REASONS])
    details = djforms.CharField(label="Details (optional)", required=False, max_length=150)
    parent_contacted = djforms.BooleanField(label="Parent or guardian contacted", required=False)
    student_contacted = djforms.BooleanField(label="Student contacted", required=False)


@needs("manage_rollover")
def withdraw(request, pk):
    school = request.user.school
    e = get_object_or_404(Enrolment.objects.for_school(school).select_related(
        "student", "offering__course", "offering__provider", "offering__campus"), pk=pk, status=Enrolment.ACTIVE)
    form = WithdrawForm(request.POST or None, initial={"date": datetime.date.today()})
    if request.method == "POST" and form.is_valid():
        cd = form.cleaned_data
        full = f"{cd['reason']} - {cd['details'].strip()}" if cd["details"].strip() else cd["reason"]
        with transaction.atomic():
            before = changelog.snapshot(e)
            e.status, e.withdrawn_date, e.withdrawal_reason = Enrolment.WITHDRAWN, cd["date"], full
            e.save()
            changelog.record(request.user, "update", e, before=before, reason=f"Withdrawn: {full}"[:300])
            note = StudentNote.objects.create(
                school=school, student=e.student, date=cd["date"], source="Mine", created_by=request.user,
                parent_contacted=cd["parent_contacted"], student_contacted=cd["student_contacted"],
                text=f"Withdrawn from {offering_heading(e.offering, False)} on {au(cd['date'])}. Reason: {full}.")
            changelog.record(request.user, "create", note, reason="Written automatically when the student was withdrawn")
        messages.success(request, f"{e.student} withdrawn. A note was added to their record.")
        return redirect("student_detail", pk=e.student_id)
    return render(request, "core/withdraw_form.html", {"form": form, "e": e,
                                                       "heading": offering_heading(e.offering, False)})


def _withdrawal_rows(school, date_from, date_to):
    with use_school(school):
        qs = (Enrolment.everything.for_school(school).filter(status=Enrolment.WITHDRAWN)
              .select_related("student", "offering__course", "offering__provider", "offering__campus"))
        if date_from:
            qs = qs.filter(withdrawn_date__gte=date_from)
        if date_to:
            qs = qs.filter(withdrawn_date__lte=date_to)
        rows = list(qs)
    rows.sort(key=lambda e: (e.withdrawn_date is None, e.withdrawn_date or datetime.date.min,
                             e.student.surname.lower(), e.student.first_name.lower()))
    return rows


def _parse_date(text):
    try:
        return datetime.date.fromisoformat(text) if text else None
    except ValueError:
        return None


@needs("view_lifecycle")
def withdrawals(request):
    school = request.user.school
    dfrom, dto = _parse_date(request.GET.get("from")), _parse_date(request.GET.get("to"))
    rows = _withdrawal_rows(school, dfrom, dto)
    for e in rows:
        e.vass_text = vass_after_withdrawal(e)
    return render(request, "core/withdrawals.html", {
        "rows": rows, "dfrom": dfrom, "dto": dto, **tabs("withdrawals")})


@needs("view_lifecycle")
def withdrawals_export(request):
    rows = _withdrawal_rows(request.user.school, _parse_date(request.GET.get("from")), _parse_date(request.GET.get("to")))
    headers = ["Date withdrawn", "Student number", "Student", "Year level", "Provider", "Course", "Year of study",
               "Reason", "VASS", "Archived"]
    out = [[au(e.withdrawn_date), e.student.student_number, str(e.student), e.student.year_level,
            e.offering.provider.name, f"{e.offering.course.code} - {e.offering.course.name}", e.year_of_study,
            e.withdrawal_reason, vass_after_withdrawal(e), "Yes" if e.archived_date else ""] for e in rows]
    changelog.record_changes(request.user, "export", model="withdrawals", object_id="", summary=f"{len(out)} withdrawals",
                             changes=[])
    return workbook_response("Withdrawals.xlsx", "Withdrawals", headers, out)


# ------------------------------------------------------------------------------------------------ no course

@needs("view_lifecycle")
def unenrolled(request):
    school = request.user.school
    with use_school(school):
        live = {}
        for e in Enrolment.objects.for_school(school).select_related("offering__course"):
            live.setdefault(e.student_id, []).append(e)
        students = list(Student.objects.for_school(school))
    rows = []
    for s in students:
        mine = live.get(s.pk, [])
        if any(e.status == Enrolment.ACTIVE for e in mine):
            continue
        details = [f"{e.offering.course.code} - withdrawn {au(e.withdrawn_date)}".strip()
                   + (f" ({e.withdrawal_reason})" if e.withdrawal_reason else "") for e in mine]
        rows.append({"student": s, "kind": "Withdrawn only" if mine else "Never enrolled", "details": details})
    rows.sort(key=lambda r: (r["kind"] != "Never enrolled", r["student"].surname.lower(), r["student"].first_name.lower()))
    return render(request, "core/unenrolled.html", {
        "rows": rows, "can_manage": request.user.has_cap("manage_rollover"), "reasons": LEAVING_REASONS,
        **tabs("unenrolled")})


def _archive_enrolment(e, reason, today):
    e.archived_date, e.archive_reason = today, reason[:80]
    e.save(update_fields=["archived_date", "archive_reason"])


def _archive_student(student, reason, today):
    student.archived_date, student.archive_reason = today, reason[:80]
    student.save(update_fields=["archived_date", "archive_reason"])


@needs("manage_rollover")
@require_POST
def archive_student(request, pk):
    school, today = request.user.school, datetime.date.today()
    student = get_object_or_404(Student.objects.for_school(school), pk=pk)
    reason = request.POST.get("reason", "")
    if reason not in LEAVING_REASONS:
        messages.error(request, "Choose a reason. Nothing was archived.")
        return redirect("unenrolled")
    if Enrolment.objects.for_school(school).filter(student=student, status=Enrolment.ACTIVE).exists():
        messages.error(request, "That student still has an active enrolment, so they can't be archived.")
        return redirect("unenrolled")
    with transaction.atomic():
        mine = list(Enrolment.objects.for_school(school).filter(student=student))
        for e in mine:
            _archive_enrolment(e, reason, today)
        _archive_student(student, reason, today)
        changelog.record_changes(
            request.user, "archive", model="student", object_id=student.pk, summary=str(student), reason=reason,
            changes=[{"field": "Archived", "old": "No", "new": "Yes"},
                     {"field": "Enrolments archived with them", "old": "", "new": str(len(mine))}])
    messages.success(request, f"{student} archived. They can be restored from the Archive tab.")
    return redirect("unenrolled")


# ------------------------------------------------------------------------------------------------ the archive

@needs("view_lifecycle")
def archive(request):
    school = request.user.school
    with use_school(school):
        students = list(Student.everything.for_school(school).filter(archived_date__isnull=False)
                        .order_by("-archived_date", "surname", "first_name"))
        counts = {}
        for e in (Enrolment.everything.for_school(school).filter(archived_date__isnull=False)
                  .select_related("student", "offering__course", "offering__provider", "offering__campus")
                  .order_by("-archived_date", "student__surname")):
            counts[e.student_id] = counts.get(e.student_id, 0) + 1
            if e.student.archived_date is None:                         # student still here, just this class archived
                e.heading = offering_heading(e.offering, False)
                counts.setdefault("loose", []).append(e)
    for s in students:
        s.n_enrolments = counts.get(s.pk, 0)
    return render(request, "core/archive.html", {
        "students": students, "loose": counts.get("loose", []), "can_manage": request.user.has_cap("manage_rollover"),
        **tabs("archive")})


def _live_clash(school, e):
    return Enrolment.objects.for_school(school).filter(student_id=e.student_id, offering_id=e.offering_id,
                                                       year_of_study=e.year_of_study).exists()


@needs("manage_rollover")
@require_POST
def restore_student(request, pk):
    school = request.user.school
    student = get_object_or_404(Student.everything.for_school(school), pk=pk, archived_date__isnull=False)
    with transaction.atomic():
        when = student.archived_date
        back, skipped = 0, 0
        for e in Enrolment.everything.for_school(school).filter(student=student, archived_date=when):
            if _live_clash(school, e):
                skipped += 1
                continue
            e.archived_date, e.archive_reason = None, ""
            e.save(update_fields=["archived_date", "archive_reason"])
            back += 1
        student.archived_date, student.archive_reason = None, ""
        student.save(update_fields=["archived_date", "archive_reason"])
        changelog.record_changes(
            request.user, "restore", model="student", object_id=student.pk, summary=str(student),
            reason="Restored from the archive",
            changes=[{"field": "Archived", "old": "Yes", "new": "No"},
                     {"field": "Enrolments restored", "old": "", "new": str(back)}])
    messages.success(request, f"{student} restored with {back} enrolment{'s' if back != 1 else ''}."
                     + (f" {skipped} already had a live copy and was left archived." if skipped else ""))
    return redirect("archive")


@needs("manage_rollover")
@require_POST
def restore_enrolment(request, pk):
    school = request.user.school
    e = get_object_or_404(Enrolment.everything.for_school(school).select_related("student"), pk=pk,
                          archived_date__isnull=False, student__archived_date__isnull=True)
    if _live_clash(school, e):
        messages.error(request, "That student already has a live enrolment for the same class and year.")
        return redirect("archive")
    e.archived_date, e.archive_reason = None, ""
    e.save(update_fields=["archived_date", "archive_reason"])
    changelog.record_changes(request.user, "restore", model="enrolment", object_id=e.pk, summary=str(e)[:300],
                             reason="Restored from the archive", changes=[{"field": "Archived", "old": "Yes", "new": "No"}])
    messages.success(request, "Enrolment restored.")
    return redirect("archive")


# ------------------------------------------------------------------------------------------------ year rollover

def _default_choice(e):
    """What most students do: Year 12s and second-years have finished, the withdrawn aren't coming back, everyone
    else carries on into the next year of study."""
    if e.status == Enrolment.WITHDRAWN:
        return "leave:No VET next year"
    if e.student.year_level == "12":
        return "leave:Completed Year 12"
    if e.year_of_study == YEARS[-1]:
        return "leave:Completed the course"
    return "continue"


def _next_year(year):
    return YEARS[YEARS.index(year) + 1] if year in YEARS and YEARS.index(year) + 1 < len(YEARS) else year


def _load_rollover(school):
    with use_school(school):
        enrols = list(Enrolment.objects.for_school(school)
                      .select_related("student", "offering__course", "offering__provider", "offering__campus"))
        offerings = list(CourseOffering.objects.for_school(school)
                         .select_related("course", "provider", "campus"))
    enrols.sort(key=lambda e: (e.offering.course.code, e.offering.provider.name,
                               e.offering.campus.name if e.offering.campus_id else "", e.offering_id,
                               e.student.surname.lower(), e.student.first_name.lower(), e.pk))
    offerings.sort(key=lambda o: (o.course.code, o.provider.name, o.campus.name if o.campus_id else "",
                                  o.schedule_day, o.session, o.pk))
    return enrols, offerings


def _parse_rollover(post, enrols, offerings):
    """-> ({enrolment pk: decision}, errors). A decision is ("keep",), ("leave", reason) or ("continue", offering, year)."""
    by_id = {o.pk: o for o in offerings}
    decisions, errors = {}, []
    for e in enrols:
        d = post.get(f"d_{e.pk}", "")
        if d == "":
            d = _default_choice(e)
        if d == "keep":
            decisions[e.pk] = ("keep",)
        elif d.startswith("leave:") and d[6:] in LEAVING_REASONS:
            decisions[e.pk] = ("leave", d[6:])
        elif d == "continue":
            raw = post.get(f"n_{e.pk}", "") or f"{e.offering_id}:{_next_year(e.year_of_study)}"
            off_id, _, year = raw.partition(":")
            if not off_id.isdigit() or int(off_id) not in by_id or year not in YEARS:
                errors.append(f"{e.student}: choose a class and year to continue into.")
                continue
            decisions[e.pk] = ("continue", by_id[int(off_id)], year)
        else:
            errors.append(f"{e.student}: that choice isn't one of the options.")
    # a continuing student can't end up twice in the same class and year
    taken = {}
    for e in enrols:
        dec = decisions.get(e.pk)
        if dec is None:
            continue
        target = None
        if dec[0] == "continue":
            target = (e.student_id, dec[1].pk, dec[2])
        elif dec[0] == "keep":
            target = (e.student_id, e.offering_id, e.year_of_study)
        if target:
            if target in taken:
                errors.append(f"{e.student}: would be in the same class and year twice.")
            taken[target] = e.pk
    return decisions, errors


def _summary(enrols, decisions):
    cont = [e for e in enrols if decisions.get(e.pk, ("",))[0] == "continue"]
    leave = [e for e in enrols if decisions.get(e.pk, ("",))[0] == "leave"]
    keep = [e for e in enrols if decisions.get(e.pk, ("",))[0] == "keep"]
    staying = {e.student_id for e in cont} | {e.student_id for e in keep}
    mine = {}
    for e in enrols:
        mine.setdefault(e.student_id, []).append(e)
    leaving_students = [mine[sid][0].student for sid in mine
                        if sid not in staying and any(decisions.get(e.pk, ("",))[0] == "leave" for e in mine[sid])
                        and all(decisions.get(e.pk, ("",))[0] == "leave" for e in mine[sid])]
    leaving_students.sort(key=lambda s: (s.surname.lower(), s.first_name.lower()))
    return {"continuing": cont, "leaving": leave, "keeping": keep, "leaving_students": leaving_students}


@needs("manage_rollover")
def rollover(request):
    school = request.user.school
    enrols, offerings = _load_rollover(school)
    posted = request.POST if request.method == "POST" else {}
    step = posted.get("step", "")
    if step in ("review", "confirm"):
        decisions, errors = _parse_rollover(posted, enrols, offerings)
        reason = posted.get("reason", "").strip()
        summary = _summary(enrols, decisions)
        if step == "confirm" and not errors and reason:
            n_new = apply_rollover(request.user, school, enrols, decisions, reason)
            messages.success(request, f"Rolled into the next year: {n_new} continuing, {len(summary['leaving'])} not "
                             f"continuing, {len(summary['leaving_students'])} student(s) archived.")
            return redirect("rollover")
        if errors or step == "confirm":
            if step == "confirm" and not errors:
                errors.append("Say why you are doing this (for example: Rollover into 2027).")
            return _render_form(request, enrols, offerings, posted, errors)
        return render(request, "core/rollover_review.html", {
            "summary": summary, "decisions": decisions, "posted": {k: v for k, v in posted.items()
                                                                  if k[:2] in ("d_", "n_")},
            "reason": reason, "total": len(enrols)})
    return _render_form(request, enrols, offerings, posted, [])


def _render_form(request, enrols, offerings, posted, errors):
    opts = [(f"{o.pk}:{y}", f"{offering_heading(o)} - {y} year") for o in offerings for y in YEARS]
    groups, last = [], None
    for e in enrols:
        choice = posted.get(f"d_{e.pk}") or _default_choice(e)
        nxt = posted.get(f"n_{e.pk}") or f"{e.offering_id}:{_next_year(e.year_of_study)}"
        if e.offering_id != last:
            groups.append({"heading": offering_heading(e.offering), "rows": []})
            last = e.offering_id
        groups[-1]["rows"].append({"e": e, "choice": choice, "next": nxt})
    return render(request, "core/rollover.html", {
        "groups": groups, "opts": opts, "reasons": LEAVING_REASONS, "errors": errors, "total": len(enrols),
        "reason": posted.get("reason", "")})


@transaction.atomic
def apply_rollover(user, school, enrols, decisions, reason):
    today = datetime.date.today()
    changes, touched = [], {}
    with use_school(school):
        creating = []
        for e in enrols:                                               # first archive everything that is moving on
            dec = decisions.get(e.pk)
            if dec is None or dec[0] == "keep":
                continue
            touched.setdefault(e.student_id, e.student)
            label = f"{e.student} - {offering_heading(e.offering, False)}"
            if dec[0] == "leave":
                _archive_enrolment(e, dec[1], today)
                changes.append({"field": label, "old": f"{e.year_of_study} year", "new": f"Archived: {dec[1]}"})
            else:
                _archive_enrolment(e, "Continued", today)
                creating.append((e, label, dec))
        for e, label, dec in creating:                                 # then create the new ones, so repeats work
            new = Enrolment.objects.create(school=school, student=e.student, offering=dec[1], year_of_study=dec[2])
            changes.append({"field": label, "old": f"{e.year_of_study} year",
                            "new": f"Continues: {offering_heading(new.offering, False)} ({dec[2]} year)"})
        n_new = sum(1 for e in enrols if decisions.get(e.pk, ("",))[0] == "continue")
        archived_students = 0
        for sid, student in touched.items():
            leaves = [decisions[e.pk][1] for e in enrols if e.student_id == sid and decisions.get(e.pk, ("",))[0] == "leave"]
            if leaves and not Enrolment.objects.for_school(school).filter(student_id=sid).exists():
                _archive_student(student, leaves[0], today)
                archived_students += 1
                changes.append({"field": str(student), "old": "On the roster", "new": f"Archived: {leaves[0]}"})
        changelog.record_changes(
            user, "rollover", model="year rollover", object_id="",
            summary=f"{n_new} continuing, {len(changes) - n_new - archived_students} not continuing, "
                    f"{archived_students} students archived", reason=reason, changes=changes)
    return n_new
