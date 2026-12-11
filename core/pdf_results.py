"""Matching rows read from provider PDFs against what the school has set up, and turning them into unit results.

Same discipline as the workbook importer: work out what WOULD happen (add, change, leave alone, can't match and why),
show it, and only then write. One row failing to match never blocks the rest, and each reason is specific enough to
act on (add the course, link the unit, add a mapping). What a provider's word means is never decided here: it is looked
up in the school's Provider Code Mappings. The rows are matched again at the moment of confirming, so anything fixed in
between (a new mapping, a unit added) is picked up and nothing stale is applied."""
import datetime

from django.db import transaction

from . import changelog
from .models import CodeMapping, Course, CourseOffering, Enrolment, Student, Unit, UnitResult
from .results import apply_results
from .tenancy import use_school

SOURCE = "PDF import"
MAX_ROWS = 20000


def norm(text):
    return " ".join((text or "").split()).upper()


def _split_name(full):
    """('First', 'Surname rest') from 'First Surname' or 'Surname, First'."""
    full = " ".join((full or "").split())
    if "," in full:
        surname, _, first = full.partition(",")
        return first.strip(), surname.strip()
    parts = full.split(" ", 1)
    return parts[0], parts[1] if len(parts) > 1 else ""


def load_context(school, provider):
    """Everything matching needs, read once (inside the school's own database view)."""
    with use_school(school):
        courses = {norm(c.code): c for c in Course.objects.for_school(school)}
        offerings = {}
        for o in CourseOffering.objects.for_school(school).filter(provider=provider).select_related("course", "campus"):
            offerings.setdefault(o.course_id, []).append(o)
        by_number, by_name = {}, {}
        for s in Student.objects.for_school(school):
            by_number[norm(s.student_number)] = s
            by_name.setdefault((norm(s.first_name), norm(s.surname)), []).append(s)
        enrols = {}
        for e in Enrolment.objects.for_school(school).filter(offering__provider=provider):
            enrols[(e.student_id, e.offering_id)] = e
        units = {(u.offering_id, norm(u.unit_code)): u for u in Unit.objects.for_school(school)
                 .filter(offering__provider=provider)}
        results = {(r.enrolment_id, r.unit_id): r for r in UnitResult.objects.for_school(school)
                   .filter(enrolment__offering__provider=provider)}
        mappings = {norm(m.native_code): m.maps_to for m in CodeMapping.objects.for_school(school)
                    .filter(provider=provider)}
    return {"courses": courses, "offerings": offerings, "by_number": by_number, "by_name": by_name,
            "enrols": enrols, "units": units, "results": results, "mappings": mappings, "provider": provider}


def _find_student(ctx, row):
    if row.get("student_id"):
        s = ctx["by_number"].get(norm(row["student_id"]))
        return (s, None) if s else (None, f"student number '{row['student_id']}' isn't on the student list")
    first, surname = _split_name(row.get("student_name", ""))
    if not first:
        return None, "no student name on this row"
    matches = ctx["by_name"].get((norm(first), norm(surname)), [])
    if len(matches) == 1:
        return matches[0], None
    if not matches:
        return None, f"no student is named '{row['student_name']}' - check the spelling, or add them first"
    return None, f"'{row['student_name']}' matches more than one student - can't tell which"


def _pick_offering(ctx, candidates, student):
    if len(candidates) == 1:
        return candidates[0], None
    mine = [o for o in candidates if (student.pk, o.pk) in ctx["enrols"]]
    heading = "; ".join(f"{o.schedule_day} {o.session}".strip() or "no day set" for o in candidates)
    if len(mine) == 1:
        return mine[0], None
    if not mine:
        return None, f"{len(candidates)} classes match this course and provider ({heading}) but {student} isn't in any of them"
    return None, f"{student} is in more than one class for this course and provider ({heading}) - can't tell which"


def resolve_row(ctx, row, course_code):
    """(resolved, None) or (None, why it couldn't be matched). resolved holds objects and the provider's word."""
    course = ctx["courses"].get(norm(course_code))
    if not course:
        return None, f"course '{course_code}' isn't set up yet - add it under Providers & Courses first"
    candidates = ctx["offerings"].get(course.pk, [])
    if not candidates:
        return None, f"no class links {course.code} to {ctx['provider'].name} yet"
    student, err = _find_student(ctx, row)
    if err:
        return None, err
    offering, err = _pick_offering(ctx, candidates, student)
    if err:
        return None, err
    unit = ctx["units"].get((offering.pk, norm(row["unit"])))
    if not unit:
        return None, f"unit '{row['unit']}' isn't in this class's unit list yet"
    enrolment = ctx["enrols"].get((student.pk, offering.pk))
    if not enrolment:
        return None, f"{student} isn't enrolled in this class yet"
    native = norm(row.get("native", ""))
    if native not in ctx["mappings"]:
        return None, f"no meaning is set for '{row.get('native', '')}' from {ctx['provider'].name}"
    return {"student": student, "unit": unit, "enrolment": enrolment, "code": ctx["mappings"][native],
            "native": row.get("native", "")}, None


def classify(school, provider, rows):
    """What would happen. Never writes anything. Returns a dict the preview shows and apply() uses."""
    ctx = load_context(school, provider)
    plan = {"add": [], "change": [], "same": 0, "left": 0, "flagged": [], "unmapped": {}}
    matched = []                                                # (label, got) for every row that matched
    for row in rows[:MAX_ROWS]:
        who = row.get("student_name") or row.get("student_id") or "?"
        label = f"{who} - {row.get('unit', '')}"
        got, why = resolve_row(ctx, row, row.get("course", ""))
        if why:
            plan["flagged"].append((label, why))
            if why.startswith("no meaning is set for"):
                plan["unmapped"][row.get("native", "")] = plan["unmapped"].get(row.get("native", ""), 0) + 1
            continue
        matched.append((label, got))
    codes = {}
    for _, got in matched:
        codes.setdefault((got["enrolment"].pk, got["unit"].pk), set()).add(got["code"])
    seen = set()
    for label, got in matched:
        key = (got["enrolment"].pk, got["unit"].pk)
        if len(codes[key]) > 1:                                  # the uploads disagree: use neither
            plan["flagged"].append((label, "this student's unit appears twice with different results in what you uploaded"))
            continue
        if key in seen:
            continue
        seen.add(key)
        existing = ctx["results"].get(key)
        item = {"enrolment": got["enrolment"].pk, "unit": got["unit"].pk, "code": got["code"], "label": label,
                "student": str(got["student"]), "unit_code": got["unit"].unit_code, "native": got["native"]}
        if existing is None:
            plan["add"].append(item)
        elif existing.result_code == got["code"]:
            plan["same"] += 1
        elif got["code"] == "" and existing.result_code:
            plan["left"] += 1                                   # "no result yet" never wipes a result already recorded
        else:
            plan["change"].append({**item, "old": existing.result_code, "result": existing.pk})
    return plan


@transaction.atomic
def apply(user, school, provider, rows, filename_summary=""):
    """Re-matches the rows and writes the unit results. Returns (added, changed)."""
    plan = classify(school, provider, rows)
    today = datetime.date.today()
    changes = []
    with use_school(school):
        for item in plan["add"]:
            enrol = Enrolment.objects.for_school(school).get(pk=item["enrolment"])
            unit = Unit.objects.for_school(school).get(pk=item["unit"])
            UnitResult.objects.create(school=school, enrolment=enrol, unit=unit, result_code=item["code"],
                                      date_entered=today if item["code"] else None,
                                      source=SOURCE if item["code"] else "")
            changes.append({"field": item["label"], "old": "(not doing it)", "new": item["code"] or "-"})
        updates = []
        for item in plan["change"]:
            res = UnitResult.objects.for_school(school).select_related("enrolment__student", "unit").get(pk=item["result"])
            updates.append((res, item["code"]))
        n_changed = apply_results(user, updates, model_label="unit results", object_id=provider.pk,
                                  summary=f"PDF import from {provider.name}: {len(updates)} results changed",
                                  source=SOURCE)
        if changes:
            changelog.record_changes(user, "create", model="unit results", object_id=provider.pk,
                                     summary=f"PDF import from {provider.name}: {len(changes)} units added",
                                     changes=changes)
    return len(plan["add"]), n_changed
