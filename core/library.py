"""Starter course list and the quick ways to add units.

* library_rtos: the same for registered training organisations (RTOs). An RTO is whose qualification it is (Collarts);
  a provider is where the class is delivered (Bellarine). Each course offering can carry both.
* library_providers: the same for providers (the places where classes are delivered).
* library_courses: tick courses from the shared starter list; each tick makes the school its OWN copy (a Course), which it
  can then rename or delete like any other. Nothing here changes a course the school already has.
* units_paste: paste lines of "code  name" (from a provider's course outline, a results PDF or training.gov.au), check
  the preview, then save. Nothing is saved unless every line is understood.
* units_copy: copy the units of one course offering onto another (for example the same course at a second campus).

The shared list holds only course codes and names. It has no school or student details."""
import re

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render

from . import changelog
from .models import Course, CourseOffering, LibraryCourse, LibraryProvider, LibraryRto, Provider, Rto, Unit
from .views import needs, offering_heading

MAX_LINES = 120
CODE = re.compile(r"^[A-Za-z][A-Za-z0-9]{4,14}$")
SEPARATORS = re.compile(r"^\s*(\S+)\s*[-–—:,|]*\s+(.*\S)\s*$")


def _units_allowed(user):
    from django.core.exceptions import PermissionDenied
    if not (user.has_cap("view_results") and user.can_edit):
        raise PermissionDenied("Your account doesn't include this feature.")


def parse_units(text):
    """Turn pasted lines into units. Returns (rows, errors). A row is (line number, code, name, type, hours).
    Accepts tab-separated columns (code, name, optional Core/Elective, optional hours) or plain 'code name' lines."""
    rows, errors, seen = [], [], set()
    lines = [(i, ln) for i, ln in enumerate(text.splitlines(), start=1) if ln.strip()]
    if len(lines) > MAX_LINES:
        return [], [f"That is more than {MAX_LINES} lines. Please add them in smaller groups."]
    for i, ln in lines:
        kind, hours = "", None
        if "\t" in ln:
            parts = [p.strip() for p in ln.split("\t")]
            parts = [p for p in parts if p != ""]
            code, name, rest = (parts + ["", "", ""])[0], (parts + ["", "", ""])[1], parts[2:]
            for extra in rest:
                low = extra.lower()
                if low in ("core", "c"):
                    kind = "Core"
                elif low in ("elective", "e"):
                    kind = "Elective"
                elif extra.isdigit():
                    hours = int(extra)
        else:
            m = SEPARATORS.match(ln)
            code, name = (m.group(1), m.group(2)) if m else (ln.strip(), "")
            tail = re.search(r"[\s(\[-]+(core|elective)\)?\]?\s*$", name, re.I)
            if tail:
                kind = tail.group(1).capitalize()
                name = name[:tail.start()].rstrip(" -–—:,|([")
        code = code.strip().rstrip(":,;|-–—")
        if not CODE.match(code) or not any(ch.isdigit() for ch in code):
            errors.append(f"Line {i}: I couldn't find a unit code at the start of “{ln.strip()[:60]}”. "
                          "A line should look like: CPCCWHS1001 Prepare to work safely in the construction industry.")
            continue
        code = code.upper()
        if not name:
            errors.append(f"Line {i}: {code} has no unit name after it.")
            continue
        if len(name) > 250:
            errors.append(f"Line {i}: the name for {code} is too long.")
            continue
        if hours is not None and hours > 5000:
            errors.append(f"Line {i}: the hours for {code} look wrong.")
            continue
        if code in seen:
            errors.append(f"Line {i}: {code} appears twice in what you pasted.")
            continue
        seen.add(code)
        rows.append((i, code, name, kind, hours))
    if not rows and not errors:
        errors.append("There was nothing to read. Paste one unit per line.")
    return rows, errors


@needs("edit_records")
def library_courses(request):
    user, school = request.user, request.user.school
    have = set(Course.objects.for_school(school).values_list("code", flat=True))
    available = [c for c in LibraryCourse.objects.all()]
    if request.method == "POST":
        picked = set(request.POST.getlist("course"))
        chosen = [c for c in available if c.code in picked and c.code not in have]
        if not chosen:
            messages.error(request, "Tick at least one course you don't already have.")
        else:
            with transaction.atomic():
                for lib in chosen:
                    course = Course.objects.create(school=school, code=lib.code, name=lib.name)
                    changelog.record(user, "create", course)
            messages.success(request, f"{len(chosen)} course{'s' if len(chosen) != 1 else ''} added. "
                                      "You can rename any of them, or add a provider and units next.")
            return redirect("entity_list", key="courses")
    return render(request, "core/library_courses.html", {
        "rows": [{"key": c.code, "code": c.code, "name": c.name, "have": c.code in have} for c in available],
        "left": sum(1 for c in available if c.code not in have),
        "field": "course", "title": "Add courses from the list", "noun": "course", "back": "courses",
        "back_label": "Courses", "code_head": "Code",
        "blurb": "Tick the courses your students do. Each one is copied into your school, so you can rename it or remove "
                 "it later without affecting anyone else. Courses you already have are greyed out.",
        "footer": "Can't find yours? Use Add new on the Courses page to type it in."})


@needs("edit_records")
def library_rtos(request):
    user, school = request.user, request.user.school
    have = set(Rto.objects.for_school(school).values_list("name", flat=True))
    available = list(LibraryRto.objects.all())
    if request.method == "POST":
        picked = set(request.POST.getlist("rto"))
        chosen = [r for r in available if r.name in picked and r.name not in have]
        if not chosen:
            messages.error(request, "Tick at least one RTO you don't already have.")
        else:
            with transaction.atomic():
                for lib in chosen:
                    rto = Rto.objects.create(school=school, name=lib.name, rto_code=lib.rto_code)
                    changelog.record(user, "create", rto)
            messages.success(request, f"{len(chosen)} RTO{'s' if len(chosen) != 1 else ''} added. You can choose the RTO "
                                      "on each course offering.")
            return redirect("entity_list", key="rtos")
    return render(request, "core/library_courses.html", {
        "rows": [{"key": r.name, "code": r.rto_code or "-", "name": r.name, "have": r.name in have} for r in available],
        "left": sum(1 for r in available if r.name not in have),
        "field": "rto", "title": "Add RTOs from the list", "noun": "RTO", "back": "rtos", "back_label": "RTOs",
        "code_head": "RTO code",
        "blurb": "An RTO is the registered training organisation whose qualification it is, for example Collarts. "
                 "(A provider is where the class is delivered.) Tick the ones you work with. Each is copied into your "
                 "school, so you can edit it later. Ones you already have are greyed out.",
        "footer": "Can't find yours? Use Add new on the RTOs page to type it in."})


@needs("view_results")
def units_paste(request):
    _units_allowed(request.user)
    user, school = request.user, request.user.school
    offerings = list(CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")
                     .order_by("course__code", "provider__name", "campus__name"))
    pick = request.POST.get("offering") or request.GET.get("offering") or ""
    chosen = next((o for o in offerings if pick.isdigit() and o.pk == int(pick)), None)
    text = request.POST.get("text", "")
    rows, errors, stage = [], [], "paste"
    if request.method == "POST" and chosen:
        rows, errors = parse_units(text)
        existing = set(Unit.objects.for_school(school).filter(offering=chosen).values_list("unit_code", flat=True))
        if not errors:
            for i, code, _n, _k, _h in rows:
                if code in existing:
                    errors.append(f"Line {i}: {code} is already a unit of this course offering.")
        if not errors:
            if request.POST.get("stage") == "save":
                top = max([u.display_order or 0 for u in Unit.objects.for_school(school).filter(offering=chosen)] or [0])
                with transaction.atomic():
                    for k, (_i, code, name, kind, hours) in enumerate(rows, start=1):
                        unit = Unit.objects.create(school=school, offering=chosen, unit_code=code, unit_name=name,
                                                   unit_type=kind, nominal_hours=hours, display_order=top + k)
                        changelog.record(user, "create", unit)
                messages.success(request, f"{len(rows)} unit{'s' if len(rows) != 1 else ''} added to "
                                          f"{offering_heading(chosen, with_schedule=False)}.")
                return redirect("entity_list", key="units")
            stage = "preview"
    return render(request, "core/units_paste.html", {
        "offerings": [(o.pk, offering_heading(o, with_schedule=False)) for o in offerings],
        "chosen": chosen, "text": text, "rows": rows, "errors": errors, "stage": stage})


@needs("view_results")
def units_copy(request):
    _units_allowed(request.user)
    user, school = request.user, request.user.school
    offerings = list(CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")
                     .order_by("course__code", "provider__name", "campus__name"))
    by_pk = {o.pk: o for o in offerings}
    sources = [o for o in offerings if Unit.objects.for_school(school).filter(offering=o).exists()]
    pk = lambda key: int(request.POST.get(key)) if request.POST.get(key, "").isdigit() else None  # noqa: E731
    if request.method == "POST":
        src, dst = by_pk.get(pk("source")), by_pk.get(pk("target"))
        if not src or not dst:
            messages.error(request, "Choose both the course offering to copy from and the one to copy to.")
        elif src.pk == dst.pk:
            messages.error(request, "Those are the same course offering. Choose a different one to copy to.")
        else:
            have = set(Unit.objects.for_school(school).filter(offering=dst).values_list("unit_code", flat=True))
            todo = [u for u in Unit.objects.for_school(school).filter(offering=src) if u.unit_code not in have]
            if not todo:
                messages.error(request, "Nothing to copy: the other course offering already has all of those units.")
            else:
                top = max([u.display_order or 0 for u in Unit.objects.for_school(school).filter(offering=dst)] or [0])
                with transaction.atomic():
                    for k, u in enumerate(sorted(todo, key=lambda x: x.sort_key), start=1):
                        new = Unit.objects.create(school=school, offering=dst, unit_code=u.unit_code,
                                                  unit_name=u.unit_name, unit_type=u.unit_type,
                                                  nominal_hours=u.nominal_hours, display_order=top + k)
                        changelog.record(user, "create", new)
                messages.success(request, f"{len(todo)} unit{'s' if len(todo) != 1 else ''} copied to "
                                          f"{offering_heading(dst, with_schedule=False)}.")
                return redirect("entity_list", key="units")
    label = lambda o: offering_heading(o, with_schedule=False)  # noqa: E731
    return render(request, "core/units_copy.html", {
        "sources": [(o.pk, label(o)) for o in sources], "targets": [(o.pk, label(o)) for o in offerings]})


@needs("edit_records")
def library_providers(request):
    user, school = request.user, request.user.school
    have = set(Provider.objects.for_school(school).values_list("name", flat=True))
    available = list(LibraryProvider.objects.all())
    typed = {}                         # what was typed per provider, so a mistake doesn't lose it
    if request.method == "POST":
        picked = set(request.POST.getlist("provider"))
        chosen = [p for p in available if p.name in picked and p.name not in have]
        for p in available:
            typed[p.name] = {"suburb": request.POST.get(f"suburb__{p.name}", "").strip()[:160],
                             "local": f"local__{p.name}" in request.POST}
        missing = [p.name for p in chosen if not typed[p.name]["local"] and not typed[p.name]["suburb"]]
        if not chosen:
            messages.error(request, "Tick at least one provider you don't already have.")
        elif missing:
            messages.error(request, "Add a suburb for " + ", ".join(missing) + " (or tick At our school if the class "
                                      "is held at your own school). Nothing was added.")
        else:
            with transaction.atomic():
                for lib in chosen:
                    t = typed[lib.name]
                    provider = Provider.objects.create(school=school, name=lib.name, abbreviation=lib.abbreviation,
                                                       location=t["suburb"], is_local=t["local"])
                    changelog.record(user, "create", provider)
            messages.success(request, f"{len(chosen)} provider{'s' if len(chosen) != 1 else ''} added. If a provider has "
                                      "more than one campus (like The Gordon), add its campuses next.")
            return redirect("entity_list", key="providers")
    return render(request, "core/library_courses.html", {
        "rows": [{"key": p.name, "code": p.abbreviation or "-", "name": p.name, "have": p.name in have,
                  "suburb": typed.get(p.name, {}).get("suburb", ""), "local": typed.get(p.name, {}).get("local", False)}
                 for p in available],
        "left": sum(1 for p in available if p.name not in have), "place_inputs": True,
        "field": "provider", "title": "Add providers from the list", "noun": "provider", "back": "providers",
        "back_label": "Providers", "code_head": "Short code",
        "blurb": "A provider is where the class is delivered, for example Bellarine Secondary College. (The RTO is whose "
                 "qualification it is, and is chosen on each course offering.) Tick the ones your students attend and "
                 "type the suburb each one is in: your bus numbers are built from the provider, its campus and its "
                 "suburb. Tick At our school for a provider where nobody needs a bus. Ones you already have are greyed out.",
        "footer": "Can't find yours? Use Add new on the Providers page to type it in."})
