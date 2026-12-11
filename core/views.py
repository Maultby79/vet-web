from functools import wraps

from django import forms as djforms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import changelog, forms, importer
from .bus import bus_table
from .context import GROUPS, group_for
from .models import (WEEKDAYS, AuditLog, Campus, Course, CourseOffering, Enrolment, ImportBatch, Provider,
                     Rto, School, Student, StudentNote, Unit)

# key -> (model, form, label, columns, select_related). Columns are
# (header, attribute path or callable).
ENTITIES = {
    "students": (Student, forms.StudentForm, "Students",
                 [("Number", "student_number"), ("Surname", "surname"), ("First name", "first_name"),
                  ("Year", "year_level"), ("USI", "usi")], []),
    "providers": (Provider, forms.ProviderForm, "Providers",
                  [("Name", "name"), ("Abbrev.", "abbreviation"),
                   ("Suburb", lambda o: o.location or ("" if o.is_local else "Add a suburb")),
                   ("Local", lambda o: "Yes" if o.is_local else "")], []),
    "rtos": (Rto, forms.RtoForm, "RTOs", [("Name", "name"), ("RTO code", "rto_code")], []),
    "courses": (Course, forms.CourseForm, "Courses", [("Code", "code"), ("Name", "name")], []),
    "campuses": (Campus, forms.CampusForm, "Campuses",
                 [("Provider", "provider"), ("Campus", "name"),
                  ("Suburb", lambda o: o.location or o.provider.location or "Add a suburb")], ["provider"]),
    "offerings": (CourseOffering, forms.OfferingForm, "Course offerings",
                  [("Course", "course"), ("Provider", "provider"), ("RTO", lambda o: o.rto or ""),
                   ("Campus", lambda o: o.campus or ""),
                   ("Day", "schedule_day"), ("Session", "session"), ("VE", "ve_classification")],
                  ["course", "provider", "campus", "rto"]),
    "units": (Unit, forms.UnitForm, "Units of competency",
              [("Offering", "offering"), ("Code", "unit_code"), ("Name", "unit_name"),
               ("Type", lambda o: o.unit_type or ""), ("Hours", lambda o: o.nominal_hours or "")],
              ["offering__course", "offering__provider", "offering__campus"]),
    "enrolments": (Enrolment, forms.EnrolmentForm, "Enrolments",
                   [("Student", "student"), ("Offering", "offering"), ("Year", "year_of_study"),
                    ("Status", "status"), ("In VASS", lambda o: "Yes" if o.vass_confirmed else "No")],
                   ["student", "offering__course", "offering__provider", "offering__campus"]),
}


def school_user_required(view):
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if request.user.school_id is None:
            raise PermissionDenied("This page is for school users.")
        return view(request, *args, **kwargs)
    return wrapper


def needs(capability):
    """Allow the view only for school users who have this feature (see permissions.py)."""
    def decorator(view):
        @wraps(view)
        @school_user_required
        def wrapper(request, *args, **kwargs):
            if not request.user.has_cap(capability):
                raise PermissionDenied("Your account doesn't include this feature.")
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


editor_required = needs("edit_records")


def _audit(request, action, obj, before=None, reason=""):
    changelog.record(request.user, action, obj, before=before, reason=reason)


def _value(obj, accessor):
    if callable(accessor):
        return accessor(obj)
    return getattr(obj, accessor)


@login_required
def home(request):
    user = request.user
    if user.school_id is None:
        if user.cluster_id:
            return redirect("cluster_bus")
        return render(request, "core/no_access.html", status=403)
    school, caps = user.school, user.caps
    if not ({"view_students", "view_enrolments"} & caps):     # e.g. an operations manager: no dashboard
        if "view_bus" in caps:
            return redirect("school_bus")
        if "view_course_counts" in caps:
            return redirect("course_breakdown")
        return render(request, "core/no_access.html", status=403)
    students, enrols = Student.objects.for_school(school), Enrolment.objects.for_school(school)
    counts = {}
    if "view_students" in caps:
        counts["students"] = students.count()
        counts["missing_usi"] = students.filter(Q(usi="")).count()
    if "view_enrolments" in caps:
        counts["active_enrolments"] = enrols.filter(status="Active").count()
        counts["not_in_vass"] = enrols.filter(status="Active", vass_confirmed=False).count()
        counts["providers"] = Provider.objects.for_school(school).count()
    if "view_bus" in caps:
        counts["bus_offerings"] = CourseOffering.objects.for_school(school).filter(
            schedule_day__in=WEEKDAYS, provider__is_local=False).count()
    if "view_funding" in caps:
        from .vass_tracking import funding_report
        counts["quiet"] = sum(g.quiet for g in funding_report(school)[0])
    if "view_at_risk" in caps:
        from .at_risk import count as at_risk_count
        counts["at_risk"] = at_risk_count(user)
    from .onboarding import checklist
    ctx = {"counts": counts, "school": school, "caps": caps, "setup": checklist(user)}
    if user.role == "editor":
        from .backup import status as backup_status
        ctx["backup"] = backup_status(school)
    return render(request, "core/home.html", ctx)


# Tables that show their rows under a heading (like the desktop app): key -> (group label, column to hide)
def offering_heading(off, with_schedule=True):
    """'CODE — Course name @ Provider — Campus (Day Session)', as the desktop app words it. People who may not
    see when classes happen get it without the day and session."""
    text = f"{off.course.code} — {off.course.name} @ {off.provider.name}"
    if off.campus_id:
        text += f" — {off.campus.name}"
    when = " ".join(b for b in (off.schedule_day, off.session) if b) if with_schedule else ""
    return f"{text} ({when})" if when else text


GROUPED = {
    "enrolments": (lambda o: offering_heading(o.offering), "Offering"),
    "offerings": (lambda o: str(o.provider), "Provider"),
    "units": (lambda o: offering_heading(o.offering, with_schedule=False), "Offering"),
    "campuses": (lambda o: str(o.provider), "Provider"),
}
FILTERS = {  # (key, query parameter, value) -> (label, queryset filter)
    ("students", "usi", "missing"): ("Students missing a USI", {"usi": ""}),
    ("enrolments", "vass", "no"): ("Active enrolments not yet in VASS", {"status": "Active", "vass_confirmed": False}),
}


# What a person needs in order to see each list.
VIEW_CAP = {"students": "view_students", "units": "view_results"}
SCHEDULE_COLUMNS = {"Day", "Session"}


def _need_view(user, key):
    if not user.has_cap(VIEW_CAP.get(key, "view_enrolments")):
        raise PermissionDenied("Your account doesn't include this.")


@school_user_required
def entity_list(request, key):
    model, _form, label, columns, related = _entity(key)
    _need_view(request.user, key)
    when_ok = request.user.has_cap("view_schedule")
    can_vass = key == "enrolments" and request.user.has_cap("confirm_vass")
    qs = model.objects.for_school(request.user.school).select_related(*related)
    q = request.GET.get("q", "").strip()
    if q and key == "students":
        qs = qs.filter(Q(surname__icontains=q) | Q(first_name__icontains=q) | Q(student_number__icontains=q))
    active_filter = None
    for (fkey, param, value), (flabel, lookup) in FILTERS.items():
        if fkey == key and request.GET.get(param) == value:
            qs, active_filter = qs.filter(**lookup), flabel
    group_fn, hidden = GROUPED.get(key, (None, None))
    if key == "enrolments":
        group_fn = lambda o: offering_heading(o.offering, with_schedule=when_ok)  # noqa: E731
    shown = [(h, acc) for h, acc in columns if h != hidden and (when_ok or h not in SCHEDULE_COLUMNS)]
    if key == "enrolments":
        order = ["offering__course__code", "offering__provider__name", "offering__campus__name"]
        if when_ok:
            order += ["offering__schedule_day", "offering__session"]
        qs = qs.order_by(*order, "student__surname", "student__first_name")
    if key == "units":
        qs = qs.order_by("offering__course__code", "offering__provider__name", "offering__campus__name",
                         "offering_id", "display_order", "unit_code")
    total = qs.count()
    rows, last = [], object()
    for o in qs[:500]:
        group = group_fn(o) if group_fn else None
        rows.append({"pk": o.pk, "group": group if group != last else None,
                     "cells": [_value(o, acc) for _h, acc in shown],
                     "vass": o.vass_confirmed if key == "enrolments" else None,
                     "active": key == "enrolments" and o.status == "Active"})
        last = group
    return render(request, "core/entity_list.html", {
        "key": key, "label": label, "headers": [h for h, _ in shown], "rows": rows, "total": total,
        "q": q, "can_edit": request.user.can_edit, "can_vass": can_vass,
        "can_delete_all": total > 0 and request.user.can_edit and request.user.has_cap("manage_users"),
        "can_flag": request.user.has_cap("raise_flags") and not request.user.can_edit,
        "can_withdraw": key == "enrolments" and request.user.has_cap("manage_rollover"), "active_filter": active_filter,
        "next": request.get_full_path(),
        "tabs": [t for t in GROUPS.get(group_for(key), []) if request.user.has_cap(VIEW_CAP.get(t[0], "view_enrolments"))]
        if len(GROUPS.get(group_for(key), [])) > 1 else [],
    })


@school_user_required
def search(request):
    user, school = request.user, request.user.school
    see_students, see_enrols = user.has_cap("view_students"), user.has_cap("view_enrolments")
    if not (see_students or see_enrols):
        raise PermissionDenied("Your account doesn't include search.")
    q = request.GET.get("q", "").strip()
    students = offerings = providers = []
    if q:
        if see_students:
            students = Student.objects.for_school(school).filter(
                Q(surname__icontains=q) | Q(first_name__icontains=q) | Q(student_number__icontains=q))[:30]
        if see_enrols:
            offerings = CourseOffering.objects.for_school(school).filter(
                Q(course__code__icontains=q) | Q(course__name__icontains=q) | Q(provider__name__icontains=q)
            ).select_related("course", "provider", "campus")[:30]
            providers = Provider.objects.for_school(school).filter(name__icontains=q)[:30]
    return render(request, "core/search.html", {
        "q": q, "search_q": q, "students": students, "offerings": offerings, "providers": providers,
        "none": q and not (students or offerings or providers), "can_edit": user.can_edit,
        "see_when": user.has_cap("view_schedule")})


def _entity(key):
    if key not in ENTITIES:
        from django.http import Http404
        raise Http404()
    return ENTITIES[key]


def _with_reason(form):
    """Edits and deletes must say why - that is what makes the change log useful to the next person."""
    form.fields["reason"] = djforms.CharField(
        label="Why are you making this change?", max_length=300, required=True,
        widget=djforms.Textarea(attrs={"rows": 2, "style": "width:100%;max-width:440px"}),
        help_text="Kept in the change log with who you are and what changed.")
    return form


@editor_required
def entity_edit(request, key, pk=None):
    model, form_class, label, _cols, _rel = _entity(key)
    _need_view(request.user, key)
    school = request.user.school
    instance = get_object_or_404(model.objects.for_school(school), pk=pk) if pk else None
    before = changelog.snapshot(instance) if instance else None
    form = form_class(request.POST or None, instance=instance, school=school)
    if instance:
        _with_reason(form)
    if request.method == "POST" and form.is_valid():
        reason = form.cleaned_data.get("reason", "") if instance else ""
        obj = form.save()
        _audit(request, "update" if pk else "create", obj, before=before, reason=reason)
        messages.success(request, "Saved.")
        return redirect("student_detail", pk=obj.pk) if key == "students" else redirect("entity_list", key=key)
    return render(request, "core/entity_form.html", {"form": form, "key": key, "label": label,
                                                      "creating": pk is None})


def _delete_guard(obj):
    """Deleting a unit, an enrolment, or anything a class hangs off would also delete the enrolments and results
    below it (archived ones too), so refuse."""
    from .models import UnitResult
    school = obj.school
    results = UnitResult.everything.for_school(school)
    if isinstance(obj, Unit) and results.filter(unit=obj).exclude(result_code="").exists():
        return "Results have been entered for this unit, so it can't be deleted."
    if isinstance(obj, Enrolment) and results.filter(enrolment=obj).exclude(result_code="").exists():
        return "This enrolment has results entered, so it can't be deleted. Set its status to Withdrawn instead."
    if isinstance(obj, Enrolment):
        from .models import AttendanceRecord
        if AttendanceRecord.everything.for_school(school).filter(enrolment=obj).exists():
            return "Attendance has been recorded for this enrolment, so it can't be deleted. Set its status to Withdrawn instead."
    lookup = {CourseOffering: "offering", Course: "offering__course", Provider: "offering__provider",
              Campus: "offering__campus"}.get(type(obj))
    if lookup:
        n = Enrolment.everything.for_school(school).filter(**{lookup: obj}).count()
        if n:
            return (f"{n} enrolment{'s' if n != 1 else ''} (including archived ones) use this, so it can't be deleted. "
                    f"Roll those students on or withdraw them first.")
    return ""


@editor_required
@require_POST
def entity_delete(request, key, pk):
    model, _f, label, _c, _r = _entity(key)
    _need_view(request.user, key)
    obj = get_object_or_404(model.objects.for_school(request.user.school), pk=pk)
    guard = _delete_guard(obj)
    if guard:
        messages.error(request, guard)
        return redirect("entity_edit", key=key, pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Say why you are deleting this record. Nothing was deleted.")
        return redirect("entity_edit", key=key, pk=pk)
    _audit(request, "delete", obj, before=changelog.snapshot(obj), reason=reason)
    obj.delete()
    messages.success(request, "Deleted.")
    return redirect("entity_list", key=key)


@needs("view_course_counts")
def course_breakdown(request):
    """How many students are enrolled in each course, offering by offering. Numbers only: no names, no units of
    competency. Day and session show only to people who may already see when (schedule, or the bus page)."""
    user, school = request.user, request.user.school
    when_ok = user.has_cap("view_schedule") or user.has_cap("view_bus")
    offerings = (CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")
                 .annotate(active=Count("enrolments", filter=Q(enrolments__status="Active")))
                 .order_by("course__code", "provider__name", "campus__name", "schedule_day", "session"))
    courses, current = [], None
    for o in offerings:
        if current is None or current["course"].pk != o.course_id:
            current = {"course": o.course, "rows": [], "total": 0}
            courses.append(current)
        current["rows"].append({"provider": o.provider.name, "campus": o.campus.name if o.campus_id else "",
                                "day": o.schedule_day, "session": o.session, "active": o.active})
        current["total"] += o.active
    return render(request, "core/course_breakdown.html", {
        "courses": courses, "when_ok": when_ok, "grand_total": sum(c["total"] for c in courses)})


@needs("view_bus")
def school_bus(request):
    school = request.user.school
    cluster = school.cluster
    table = bus_table([school], cluster.destinations.all() if cluster else [])
    return render(request, "core/bus.html", {"table": table, "scope": school.name,
                                             "cluster_view": False, "has_cluster": cluster is not None})


@login_required
def cluster_bus(request):
    user = request.user
    if user.role != user.CLUSTER or not user.cluster_id:
        raise PermissionDenied("This page is for cluster coordinators.")
    cluster = user.cluster
    members = cluster.schools.order_by("name")
    sharing = [s for s in members if s.share_bus_numbers]
    table = bus_table(sharing, cluster.destinations.all())
    return render(request, "core/bus.html", {
        "table": table, "scope": cluster.name, "cluster_view": True, "has_cluster": True,
        "not_sharing": [s for s in members if not s.share_bus_numbers],
    })


@needs("manage_school")
def school_settings(request):
    school = request.user.school
    if request.method == "POST":
        school.share_bus_numbers = request.POST.get("share_bus_numbers") == "on"
        school.save(update_fields=["share_bus_numbers"])
        AuditLog.objects.create(user=request.user, school=school, action="update", model="school",
                                object_id=str(school.pk),
                                summary=f"Bus-number sharing {'on' if school.share_bus_numbers else 'off'}")
        messages.success(request, "Settings saved.")
        return redirect("school_settings")
    return render(request, "core/settings.html", {"school": school})


def _audit_filter(request):
    """The change-log entries the person asked for: an optional date range (first and last day, both included) and
    an optional kind of record. Bad dates are ignored rather than shown as an error page."""
    from datetime import date
    school = request.user.school
    qs = AuditLog.objects.filter(school=school).select_related("user")

    def day(name):
        try:
            return date.fromisoformat(request.GET.get(name, ""))
        except ValueError:
            return None
    start, end, kind = day("from"), day("to"), request.GET.get("kind", "").strip()
    if start:
        qs = qs.filter(when__date__gte=start)
    if end:
        qs = qs.filter(when__date__lte=end)
    if kind:
        qs = qs.filter(model=kind)
    kinds = sorted(set(AuditLog.objects.filter(school=school).values_list("model", flat=True)))
    return qs, {"from": start, "to": end, "kind": kind}, kinds


AUDIT_SCREEN_ROWS = 500


@needs("view_activity")
def audit_log(request):
    qs, picked, kinds = _audit_filter(request)
    total = qs.count()
    return render(request, "core/audit.html", {
        "entries": qs[:AUDIT_SCREEN_ROWS], "picked": picked, "kinds": kinds, "total": total,
        "limit": AUDIT_SCREEN_ROWS, "filtered": bool(picked["from"] or picked["to"] or picked["kind"]),
        "query": request.GET.urlencode()})


@needs("view_activity")
def audit_export(request):
    from .xlsx import workbook_response
    qs, picked, _kinds = _audit_filter(request)
    rows = []
    for e in qs[:5000]:
        what = e.summary if e.model == "import" else f"{e.model}: {e.summary}"
        detail = "; ".join(f"{c.get('field')}: {c.get('old') or '(empty)'} -> {c.get('new') or '(empty)'}"
                           for c in (e.changes or []) if isinstance(c, dict))
        rows.append([e.when.strftime("%Y-%m-%d %H:%M"), e.user.username if e.user_id else "", e.action, what,
                     detail, e.reason])
    changelog.record_changes(request.user, "export", model="change log", object_id="",
                             summary=f"{len(rows)} entries", changes=[])
    return workbook_response("Change_Log.xlsx", "Change log",
                             ["When", "Who", "Action", "What", "Changes", "Why"], rows)


# ---------------------------------------------------------------- importing a desktop-app workbook

def _preview_batch(request, batch_id):
    """The school's own waiting import, or None (after tidying up if it has gone stale)."""
    from datetime import timedelta
    from django.utils import timezone
    batch = get_object_or_404(ImportBatch.objects.for_school(request.user.school), pk=batch_id)
    if batch.status != ImportBatch.PREVIEW:
        return None
    if timezone.now() - batch.created > timedelta(minutes=importer.PREVIEW_MINUTES):
        batch.status, batch.parsed = ImportBatch.CANCELLED, {}
        batch.save(update_fields=["status", "parsed"])
        return None
    return batch


@needs("import_data")
def import_upload(request):
    school = request.user.school
    if request.method == "POST":
        upload = request.FILES.get("workbook")
        if upload is None:
            messages.error(request, "Choose a workbook to upload.")
            return redirect("import_upload")
        if upload.size > importer.MAX_BYTES:
            messages.error(request, "That file is larger than a normal workbook. Check you chose the right file.")
            return redirect("import_upload")
        try:
            parsed = importer.parse_workbook(upload.name, upload.read())
        except importer.ImportProblem as exc:
            messages.error(request, str(exc))
            return redirect("import_upload")
        # Only one waiting preview per school: older ones are dropped (they hold student details).
        ImportBatch.objects.for_school(school).filter(status=ImportBatch.PREVIEW).update(
            status=ImportBatch.CANCELLED, parsed={})
        batch = ImportBatch.objects.create(school=school, user=request.user, filename=upload.name[:200],
                                           parsed=parsed, summary={"not_imported": parsed["not_imported"]})
        return redirect("import_preview", batch_id=batch.pk)
    return render(request, "core/import_upload.html")


@needs("import_data")
def import_preview(request, batch_id):
    batch = _preview_batch(request, batch_id)
    if batch is None:
        messages.error(request, "That import is no longer waiting. Upload the workbook again.")
        return redirect("import_upload")
    if batch.parsed.get("pending_mapping"):
        return redirect("student_columns", batch_id=batch.pk)
    plan = importer.build_plan(request.user.school, batch.parsed)
    return render(request, "core/import_preview.html", {
        "batch": batch, "view": importer.preview_for_display(plan),
        "not_imported": batch.summary.get("not_imported", {}),
        "minutes": importer.PREVIEW_MINUTES})


@needs("import_data")
@require_POST
def import_confirm(request, batch_id):
    batch = _preview_batch(request, batch_id)
    if batch is None:
        messages.error(request, "That import is no longer waiting. Upload the workbook again.")
        return redirect("import_upload")
    school = request.user.school
    if batch.parsed.get("pending_mapping"):
        return redirect("student_columns", batch_id=batch.pk)
    plan = importer.build_plan(school, batch.parsed)     # re-checked against the data as it is now
    if plan.errors:
        messages.error(request, "The workbook still has problems, so nothing was imported.")
        return redirect("import_preview", batch_id=batch.pk)
    counts = importer.apply_plan(school, request.user, batch, plan)
    new = sum(c["create"] for c in counts.values())
    upd = sum(c["update"] for c in counts.values())
    messages.success(request, f"Import finished: {new} records added, {upd} updated. Nothing was deleted.")
    return redirect("import_history")


@needs("import_data")
@require_POST
def import_cancel(request, batch_id):
    batch = _preview_batch(request, batch_id)
    if batch is not None:
        batch.status, batch.parsed = ImportBatch.CANCELLED, {}
        batch.save(update_fields=["status", "parsed"])
    messages.success(request, "Import cancelled. Nothing was changed.")
    return redirect("import_upload")


@needs("import_data")
def import_history(request):
    school = request.user.school
    batches = list(ImportBatch.objects.for_school(school).exclude(status=ImportBatch.PREVIEW)
                   .exclude(status=ImportBatch.CANCELLED).select_related("user")[:50])
    latest = ImportBatch.objects.for_school(school).filter(status=ImportBatch.APPLIED).order_by("-applied_at").first()
    return render(request, "core/import_history.html", {"batches": batches,
                                                        "latest_id": latest.pk if latest else None})


@needs("import_data")
@require_POST
def import_undo(request, batch_id):
    school = request.user.school
    batch = get_object_or_404(ImportBatch.objects.for_school(school), pk=batch_id)
    try:
        result = importer.undo_batch(school, request.user, batch)
    except importer.UndoBlocked as exc:
        messages.error(request, str(exc))
    else:
        note = f" {result['left_alone']} field(s) edited since were left as they are." if result["left_alone"] else ""
        messages.success(request, f"Import undone: {result['removed']} records removed.{note}")
    return redirect("import_history")


# ---------------------------------------------------------------- the student page and notes

@needs("view_students")
def student_detail(request, pk):
    user, school = request.user, request.user.school
    student = get_object_or_404(Student.objects.for_school(school), pk=pk)
    when_ok = user.has_cap("view_schedule")
    rows = None
    if user.has_cap("view_enrolments"):
        enrolments = (Enrolment.objects.for_school(school).filter(student=student)
                      .select_related("offering__course", "offering__provider", "offering__campus")
                      .order_by("-status", "offering__course__code"))
        rows = [{"heading": offering_heading(e.offering, with_schedule=when_ok), "e": e} for e in enrolments]
    notes = (StudentNote.objects.for_school(school).filter(student=student)
             .select_related("provider", "created_by") if user.has_cap("view_notes") else None)
    result_blocks = None
    if user.has_cap("view_results"):
        from .models import UnitResult
        found = list(UnitResult.objects.for_school(school).filter(enrolment__student=student)
                     .select_related("unit", "enrolment__offering__course", "enrolment__offering__provider",
                                     "enrolment__offering__campus"))
        by_enrol = {}
        for r in found:
            by_enrol.setdefault(r.enrolment, []).append(r)
        result_blocks = [{"heading": offering_heading(e.offering, with_schedule=when_ok), "e": e,
                          "rows": sorted(rs, key=lambda r: r.unit.sort_key)}
                         for e, rs in sorted(by_enrol.items(), key=lambda kv: (kv[0].status != "Active", kv[0].offering.course.code))]
    attendance = None
    if user.has_cap("view_attendance"):
        from .attendance import student_attendance
        attendance = student_attendance(school, student, when_ok)
    history = None
    if user.has_cap("view_activity"):
        history = AuditLog.objects.filter(school=school, model="student", object_id=str(student.pk))[:10]
    return render(request, "core/student_detail.html", {
        "student": student, "rows": rows, "notes": notes, "history": history, "attendance": attendance, "result_blocks": result_blocks,
        "can_enter_results": user.has_cap("edit_results"), "can_flag": user.has_cap("raise_flags"),
        "can_edit": user.can_edit, "can_note": user.has_cap("write_notes"),
        "can_vass": user.has_cap("confirm_vass"), "can_withdraw": user.has_cap("manage_rollover"),
        "next": request.get_full_path()})


@needs("write_notes")
def note_edit(request, student_pk, pk=None):
    school = request.user.school
    student = get_object_or_404(Student.objects.for_school(school), pk=student_pk)
    note = get_object_or_404(StudentNote.objects.for_school(school), pk=pk, student=student) if pk else None
    before = changelog.snapshot(note) if note else None
    form = forms.NoteForm(request.POST or None, instance=note, school=school)
    if note:
        _with_reason(form)
    if request.method == "POST" and form.is_valid():
        reason = form.cleaned_data.get("reason", "") if note else ""
        saved = form.save(commit=False)
        saved.school, saved.student = school, student
        if note is None:
            saved.created_by = request.user
        saved.save()
        changelog.record(request.user, "update" if note else "create", saved, before=before, reason=reason)
        messages.success(request, "Note saved.")
        return redirect("student_detail", pk=student.pk)
    return render(request, "core/note_form.html", {"form": form, "student": student, "creating": note is None,
                                                    "note": note})


@needs("write_notes")
@require_POST
def note_delete(request, student_pk, pk):
    school = request.user.school
    note = get_object_or_404(StudentNote.objects.for_school(school), pk=pk, student_id=student_pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Say why you are deleting this note. Nothing was deleted.")
        return redirect("note_edit", student_pk=student_pk, pk=pk)
    changelog.record(request.user, "delete", note, before=changelog.snapshot(note), reason=reason)
    note.delete()
    messages.success(request, "Note deleted.")
    return redirect("student_detail", pk=student_pk)


# ---------------------------------------------------------------- the VASS check-off

@needs("confirm_vass")
@require_POST
def enrolment_vass(request, pk):
    """Tick an enrolment as entered in VASS (or undo that). Changes nothing else about the enrolment, so a VASS
    administrator can do it without being able to edit enrolments. Ticking is routine and logs itself; undoing
    needs a reason like any other change."""
    school = request.user.school
    enrolment = get_object_or_404(Enrolment.objects.for_school(school).select_related("student"), pk=pk)
    back = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}) or not back.startswith("/"):
        back = "/r/enrolments/"
    tick = request.POST.get("action") != "undo"
    reason = "Entered in VASS" if tick else request.POST.get("reason", "").strip()
    if not tick and not reason:
        messages.error(request, "Say why you are undoing it. Nothing was changed.")
        return redirect(back)
    if enrolment.vass_confirmed != tick:
        before = changelog.snapshot(enrolment)
        enrolment.vass_confirmed = tick
        enrolment.save(update_fields=["vass_confirmed"])
        changelog.record(request.user, "update", enrolment, before=before, reason=reason)
    return redirect(back)
