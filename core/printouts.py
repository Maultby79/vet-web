"""Printable pages brought over from the desktop app: a class's results as a grid (every student against every unit),
and a clean one-page summary of one student for conversations with parents. Both are read-only, and show only what
the person's own features already allow (a summary never includes staff notes or the change history)."""
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, render

from .models import CourseOffering, Enrolment, Student, Unit, UnitResult
from .results import sorted_units
from .views import needs, offering_heading


@needs("view_results")
def results_grid_home(request):
    """Pick a class to print: only classes with units and active students are worth printing."""
    user, school = request.user, request.user.school
    when_ok = user.has_cap("view_schedule")
    offerings = (CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")
                 .annotate(n_students=Count("enrolments", filter=Q(enrolments__status=Enrolment.ACTIVE), distinct=True),
                           n_units=Count("units", distinct=True))
                 .filter(n_students__gt=0, n_units__gt=0).order_by("course__code", "provider__name", "campus__name"))
    return render(request, "core/results_grid_home.html", {
        "rows": [{"o": o, "heading": offering_heading(o, with_schedule=when_ok)} for o in offerings]})


@needs("view_results")
def results_grid(request, offering_pk):
    """Every active student down the side, every unit across the top. A dash means the student isn't doing that
    unit; 'not yet' means they are and there is no result."""
    user, school = request.user, request.user.school
    offering = get_object_or_404(CourseOffering.objects.for_school(school).select_related("course", "provider", "campus"),
                                 pk=offering_pk)
    units = sorted_units(Unit.objects.for_school(school).filter(offering=offering))
    enrolments = list(Enrolment.objects.for_school(school).filter(offering=offering, status=Enrolment.ACTIVE)
                      .select_related("student").order_by("student__surname", "student__first_name", "pk"))
    results = {(r.enrolment_id, r.unit_id): r.result_code for r in
               UnitResult.objects.for_school(school).filter(enrolment__in=enrolments)}
    rows = []
    for e in enrolments:
        cells = []
        for u in units:
            key = (e.pk, u.pk)
            cells.append("-" if key not in results else (results[key] or "not yet"))
        rows.append({"e": e, "cells": cells})
    competent = [sum(1 for e in enrolments if results.get((e.pk, u.pk)) == "C") for u in units]
    return render(request, "core/results_grid.html", {
        "heading": offering_heading(offering, with_schedule=user.has_cap("view_schedule")),
        "units": units, "rows": rows, "competent": competent, "students": len(enrolments)})


@needs("view_students")
def student_summary(request, pk):
    user, school = request.user, request.user.school
    student = get_object_or_404(Student.objects.for_school(school), pk=pk)
    when_ok = user.has_cap("view_schedule")
    enrolments = []
    if user.has_cap("view_enrolments"):
        enrolments = list(Enrolment.objects.for_school(school).filter(student=student)
                          .select_related("offering__course", "offering__provider", "offering__campus")
                          .order_by("-status", "offering__course__code"))
    blocks = None
    if user.has_cap("view_results") and enrolments:
        by_enrol = {e.pk: [] for e in enrolments}
        for r in UnitResult.objects.for_school(school).filter(enrolment__in=enrolments).select_related("unit"):
            by_enrol[r.enrolment_id].append(r)
        blocks = [{"e": e, "heading": offering_heading(e.offering, with_schedule=when_ok),
                   "rows": sorted(by_enrol[e.pk], key=lambda r: r.unit.sort_key)} for e in enrolments if by_enrol[e.pk]]
    attendance = None
    if user.has_cap("view_attendance"):
        from .attendance import student_attendance
        attendance = [a for a in student_attendance(school, student, when_ok) if a["rolls"]]
    return render(request, "core/student_summary.html", {
        "student": student, "enrolments": [{"e": e, "heading": offering_heading(e.offering, with_schedule=when_ok)}
                                           for e in enrolments],
        "show_enrolments": user.has_cap("view_enrolments"), "blocks": blocks, "attendance": attendance})
