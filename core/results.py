"""Units of competency and unit results.

A unit belongs to one course offering. A student is "doing" a unit when a result row exists for it, even if its
result is still blank. Results are C (competent), N (not yet competent) or W (withdrawn); typing S counts as C
because that's what C is called on the VASS paperwork. Entering or changing results needs no reason (the school
chose that), but every save is written to the change log with who, when, and each before/after."""
import datetime

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from . import changelog
from .models import CourseOffering, Enrolment, Student, Unit, UnitResult
from .tenancy import use_school
from .views import needs, offering_heading

ALIASES = {"S": "C"}
VALID = {"", "C", "N", "W"}


def clean_code(raw):
    """'c', ' S ', 'n' -> 'C', 'C', 'N'. Returns None for anything that isn't a result."""
    code = (raw or "").strip().upper()
    code = ALIASES.get(code, code)
    return code if code in VALID else None


def sorted_units(units):
    return sorted(units, key=lambda u: u.sort_key)


def apply_results(user, updates, *, model_label="unit results", object_id="", summary="", source="Entered in app"):
    """updates: [(UnitResult, new_code)]. Saves the ones that changed and writes ONE change-log entry for the lot.
    A result that had been ticked as entered in VASS goes back to un-ticked when its result changes, because the
    VASS administrator now has something new to enter. Returns the number changed."""
    changes = []
    today = datetime.date.today()
    for res, new in updates:
        old = res.result_code
        if new == old:
            continue
        res.result_code = new
        res.date_entered = today if new else None
        res.source = source if new else ""
        fields = ["result_code", "date_entered", "source"]
        if res.vass_confirmed:
            res.vass_confirmed = False
            fields.append("vass_confirmed")
        res.save(update_fields=fields)
        changes.append({"field": f"{res.enrolment.student} — {res.unit.unit_code}", "old": old or "-", "new": new or "-"})
    if changes:
        changelog.record_changes(user, "update", model=model_label, object_id=object_id,
                                 summary=summary or f"{len(changes)} result{'s' if len(changes) != 1 else ''}",
                                 changes=changes)
    return len(changes)


# ---------------------------------------------------------------- units: add several at once

@needs("edit_records")
def units_bulk(request):
    """'Add multiple units': pick the offering once, then fill in a plain table. Blank rows are ignored; a half-filled
    row or a repeated code stops the save with a message naming the row, and nothing is written until all rows are fine."""
    user, school = request.user, request.user.school
    if not user.has_cap("view_results"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied("Your account doesn't include this feature.")
    offerings = list(CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")
                     .order_by("course__code", "provider__name", "campus__name"))
    chosen = None
    pick = request.POST.get("offering") or request.GET.get("offering") or ""
    if pick.isdigit():
        chosen = next((o for o in offerings if o.pk == int(pick)), None)
    blank_rows = 15
    posted = []
    errors = []
    if request.method == "POST" and chosen:
        n = int(request.POST.get("rows", blank_rows) or blank_rows) if request.POST.get("rows", "").isdigit() else blank_rows
        existing = set(Unit.objects.for_school(school).filter(offering=chosen).values_list("unit_code", flat=True))
        seen, to_make = set(), []
        for i in range(n):
            code = request.POST.get(f"code_{i}", "").strip()
            name = request.POST.get(f"name_{i}", "").strip()
            kind = request.POST.get(f"type_{i}", "").strip()
            hours = request.POST.get(f"hours_{i}", "").strip()
            posted.append({"code": code, "name": name, "type": kind, "hours": hours})
            if not (code or name or hours):
                continue
            if not code or not name:
                errors.append(f"Row {i + 1}: a unit needs both a code and a name.")
                continue
            if len(code) > 30 or len(name) > 250:
                errors.append(f"Row {i + 1}: the code or name is too long.")
                continue
            if kind not in ("", "Core", "Elective"):
                errors.append(f"Row {i + 1}: type must be Core or Elective.")
                continue
            if hours and not (hours.isdigit() and int(hours) <= 5000):
                errors.append(f"Row {i + 1}: hours must be a whole number.")
                continue
            if code in existing or code in seen:
                errors.append(f"Row {i + 1}: {code} is already a unit of this course offering.")
                continue
            seen.add(code)
            to_make.append((code, name, kind, int(hours) if hours else None))
        if not errors and not to_make:
            errors.append("There was nothing to add.")
        if not errors:
            top = max([u.display_order or 0 for u in Unit.objects.for_school(school).filter(offering=chosen)] or [0])
            for k, (code, name, kind, hours) in enumerate(to_make, start=1):
                unit = Unit.objects.create(school=school, offering=chosen, unit_code=code, unit_name=name,
                                           unit_type=kind, nominal_hours=hours, display_order=top + k)
                changelog.record(user, "create", unit)
            messages.success(request, f"{len(to_make)} unit{'s' if len(to_make) != 1 else ''} added to "
                                      f"{offering_heading(chosen, with_schedule=False)}.")
            return redirect("entity_list", key="units")
    rows = posted or [{} for _ in range(blank_rows)]
    return render(request, "core/units_bulk.html", {
        "offerings": [(o.pk, offering_heading(o, with_schedule=False)) for o in offerings],
        "chosen": chosen, "rows": rows, "n": len(rows), "errors": errors})


# ---------------------------------------------------------------- enrol a student and choose their units

@needs("edit_results")
def enrol_with_units(request):
    """Enrol a student in a course offering and tick which of its units they are doing. Core units come pre-ticked,
    electives are a deliberate choice, and a unit the student already has can't be added twice."""
    user, school = request.user, request.user.school
    if not user.has_cap("edit_records"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied("Your account doesn't include this feature.")
    students = list(Student.objects.for_school(school).order_by("surname", "first_name"))
    offerings = list(CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")
                     .order_by("course__code", "provider__name", "campus__name"))
    pick = lambda name: next(iter([x for x in [request.POST.get(name) or request.GET.get(name)] if x and x.isdigit()]), None)  # noqa: E731
    student = next((s for s in students if str(s.pk) == pick("student")), None)
    offering = next((o for o in offerings if str(o.pk) == pick("offering")), None)
    year = request.POST.get("year") or request.GET.get("year") or "1st"
    year = year if year in ("1st", "2nd") else "1st"
    units, have, enrolment = [], set(), None
    if student and offering:
        units = sorted_units(Unit.objects.for_school(school).filter(offering=offering))
        enrolment = Enrolment.objects.for_school(school).filter(student=student, offering=offering,
                                                                year_of_study=year).first()
        if enrolment:
            have = set(UnitResult.objects.for_school(school).filter(enrolment=enrolment).values_list("unit_id", flat=True))
    if request.method == "POST" and request.POST.get("save") and student and offering:
        wanted = {int(x) for x in request.POST.getlist("units") if x.isdigit()}
        picked = [u for u in units if u.pk in wanted and u.pk not in have]
        if not picked and enrolment:
            messages.error(request, "No new units were ticked. Nothing was changed.")
        else:
            created_enrolment = False
            if enrolment is None:
                enrolment = Enrolment.objects.create(school=school, student=student, offering=offering,
                                                     year_of_study=year)
                changelog.record(user, "create", enrolment)
                created_enrolment = True
            for u in picked:
                UnitResult.objects.create(school=school, enrolment=enrolment, unit=u)
            if picked:
                changelog.record_changes(
                    user, "create", model="unit results", object_id=enrolment.pk,
                    summary=f"{student}: {len(picked)} unit{'s' if len(picked) != 1 else ''} assigned",
                    changes=[{"field": u.unit_code, "old": "", "new": "Assigned"} for u in picked])
            messages.success(request, f"{student} {'enrolled and ' if created_enrolment else ''}given {len(picked)} "
                                      f"unit{'s' if len(picked) != 1 else ''}.")
            return redirect("results_student", student_pk=student.pk)
    rows = [{"u": u, "have": u.pk in have, "ticked": (u.unit_type == "Core") and u.pk not in have} for u in units]
    return render(request, "core/enrol_with_units.html", {
        "students": students, "offerings": [(o.pk, offering_heading(o, with_schedule=False)) for o in offerings],
        "student": student, "offering": offering, "year": year, "rows": rows, "enrolment": enrolment})


# ---------------------------------------------------------------- entering results

@needs("edit_results")
def results_home(request):
    """Where result entry starts: by course (one unit across a class) or by student."""
    school = request.user.school
    offerings = (CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")
                 .prefetch_related("units").order_by("course__code", "provider__name", "campus__name"))
    blocks = [{"heading": offering_heading(o, with_schedule=False), "units": sorted_units(o.units.all())}
              for o in offerings if o.units.all()]
    students = Student.objects.for_school(school).order_by("surname", "first_name")
    return render(request, "core/results_home.html", {"blocks": blocks, "students": students})


@needs("edit_results")
def results_course(request, unit_pk):
    """One unit, down the class: a result box per student doing it."""
    user, school = request.user, request.user.school
    unit = get_object_or_404(Unit.objects.for_school(school).select_related("offering__course", "offering__provider",
                                                                           "offering__campus"), pk=unit_pk)
    rows = list(UnitResult.objects.for_school(school).filter(unit=unit, enrolment__status=Enrolment.ACTIVE)
                .select_related("enrolment__student", "unit")
                .order_by("enrolment__student__surname", "enrolment__student__first_name"))
    if request.method == "POST":
        updates, bad = [], []
        for r in rows:
            raw = request.POST.get(f"r_{r.pk}")
            if raw is None:
                continue
            code = clean_code(raw)
            if code is None:
                bad.append(str(r.enrolment.student))
                continue
            updates.append((r, code))
        if bad:
            messages.error(request, "Results must be C, N, W or blank. Not saved: " + ", ".join(bad) + ".")
        else:
            n = apply_results(user, updates, object_id=unit.pk,
                              summary=f"{unit.unit_code}: {len(updates)} students checked")
            messages.success(request, f"Saved. {n} result{'s' if n != 1 else ''} changed." if n else "Nothing changed.")
            return redirect("results_course", unit_pk=unit.pk)
    assigned = {r.enrolment_id for r in rows}
    missing = (Enrolment.objects.for_school(school).filter(offering=unit.offering, status=Enrolment.ACTIVE)
               .exclude(pk__in=assigned).select_related("student"))
    return render(request, "core/results_course.html", {
        "unit": unit, "heading": offering_heading(unit.offering, with_schedule=False), "rows": rows,
        "missing": missing, "codes": ["", "C", "N", "W"]})


@needs("edit_results")
def results_student(request, student_pk):
    """One student, across their units: a result box per unit, section by enrolment."""
    user, school = request.user, request.user.school
    student = get_object_or_404(Student.objects.for_school(school), pk=student_pk)
    enrolments = list(Enrolment.objects.for_school(school).filter(student=student)
                      .select_related("offering__course", "offering__provider", "offering__campus")
                      .order_by("-status", "offering__course__code"))
    results = list(UnitResult.objects.for_school(school).filter(enrolment__in=enrolments)
                   .select_related("unit", "enrolment__student"))
    if request.method == "POST":
        updates, bad = [], []
        for r in results:
            raw = request.POST.get(f"r_{r.pk}")
            if raw is None:
                continue
            code = clean_code(raw)
            if code is None:
                bad.append(r.unit.unit_code)
                continue
            updates.append((r, code))
        if bad:
            messages.error(request, "Results must be C, N, W or blank. Not saved: " + ", ".join(bad) + ".")
        else:
            n = apply_results(user, updates, object_id=student.pk, summary=f"{student}: {len(updates)} units checked")
            messages.success(request, f"Saved. {n} result{'s' if n != 1 else ''} changed." if n else "Nothing changed.")
            return redirect("results_student", student_pk=student.pk)
    sections = []
    for e in enrolments:
        mine = sorted((r for r in results if r.enrolment_id == e.pk), key=lambda r: r.unit.sort_key)
        sections.append({"heading": offering_heading(e.offering, with_schedule=False), "e": e, "rows": mine})
    return render(request, "core/results_student.html", {"student": student, "sections": sections,
                                                         "codes": ["", "C", "N", "W"]})
