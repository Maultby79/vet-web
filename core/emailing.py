"""Emailing students and parents by group. The app never sends anything: it works out who, gathers their addresses
and hands a ready-made draft to Gmail (or the person's own mail program) with everyone in bcc, so families never see
each other's addresses. The person checks it and presses Send themselves.

The addresses are always worked out here from the database, never taken from the browser, so a page can't be
tampered with to email someone outside the school's own students. Groups use active enrolments only (a withdrawn
student isn't emailed as part of a class); individuals can be anyone not archived. A guardian email field may hold more
than one address ("mum@x; dad@y"): all are used. Addresses are de-duplicated (siblings share parents)."""
import re
from urllib.parse import quote

from django.contrib import messages
from django.shortcuts import render

from . import changelog, emailmerge
from .models import DAYS, Course, CourseOffering, Enrolment, Provider, Student, StudentNote
from .schedules import BUS_FREE_DAYS, when_key
from .tenancy import use_school
from .views import needs, offering_heading

GROUPS = [
    ("students", "Individual students"),
    ("class", "A class"),
    ("provider", "A provider (RTO)"),
    ("course", "A course (all its classes)"),
    ("year_level", "A year level"),
    ("day", "A day of study"),
    ("bus_slot", "A bus timeslot (day and session)"),
    ("all", "All active VET students"),
    ("all_1st", "All 1st year VET students"),
    ("all_2nd", "All 2nd year VET students"),
]
EVERYONE = {"all": "", "all_1st": "1st", "all_2nd": "2nd"}      # the groups with nothing to pick, and the year each means
NEEDS_SCHEDULE = {"day", "bus_slot"}
YEARS = [("", "Both years"), ("1st", "1st year only"), ("2nd", "2nd year only")]
GMAIL_LIMIT = 7000          # characters: Gmail's compose link gets unreliable beyond this
MAILTO_LIMIT = 1900         # Windows mail programs refuse mailto links over about 2,000 characters
EMAIL_RE = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


def split_addresses(text):
    return EMAIL_RE.findall(text or "")


def group_types(user):
    return [(k, v) for k, v in GROUPS if k not in NEEDS_SCHEDULE or user.has_cap("view_schedule")]


def _active(school):
    return (Enrolment.objects.for_school(school).filter(status=Enrolment.ACTIVE)
            .select_related("student", "offering__course", "offering__provider", "offering__campus"))


def group_options(school, group, with_schedule):
    """(value, label) choices for the second box."""
    with use_school(school):
        if group == "students":
            return [(str(s.pk), f"{s.surname}, {s.first_name} ({s.student_number})")
                    for s in Student.objects.for_school(school).order_by("surname", "first_name", "pk")]
        active = list(_active(school))
        if group == "class":
            seen = {}
            for e in active:
                seen[e.offering_id] = offering_heading(e.offering, with_schedule)
            return sorted(((str(k), v) for k, v in seen.items()), key=lambda x: x[1].lower())
        if group == "provider":
            seen = {e.offering.provider_id: e.offering.provider.name for e in active}
            return sorted(((str(k), v) for k, v in seen.items()), key=lambda x: x[1].lower())
        if group == "course":
            seen = {e.offering.course_id: f"{e.offering.course.code} - {e.offering.course.name}" for e in active}
            return sorted(((str(k), v) for k, v in seen.items()), key=lambda x: x[1].lower())
        if group == "year_level":
            levels = sorted({e.student.year_level for e in active if e.student.year_level})
            return [(y, f"Year {y}") for y in levels]
        if group == "day":
            used = {e.offering.schedule_day for e in active}
            return [(d, d) for d in DAYS if d in used]
        if group == "bus_slot":
            slots = {(e.offering.schedule_day, e.offering.session) for e in active
                     if not e.offering.provider.is_local and e.offering.schedule_day in DAYS[:5]}
            return [(f"{d}|{s}", f"{d} {s}".strip() if s else f"{d} (no AM/PM set)")
                    for d, s in sorted(slots, key=lambda k: when_key(*k))]
    return [("all", "All active VET students")]          # also what the all-1st-year and all-2nd-year groups use


def students_in_group(school, group, values, year=""):
    """The students in the group, sorted by name, each once. "All 1st years" and "All 2nd years" are everyone with
    an active enrolment in that year of study."""
    if group in EVERYONE:
        group, year = "all", EVERYONE[group] or year
    with use_school(school):
        if group == "students":
            ids = [int(v) for v in values if str(v).isdigit()]
            students = list(Student.objects.for_school(school).filter(pk__in=ids))
        else:
            wanted = set(values)
            seen, students = set(), []
            for e in _active(school):
                if year and e.year_of_study != year:
                    continue
                o, s = e.offering, e.student
                hit = {
                    "class": str(o.pk) in wanted,
                    "provider": str(o.provider_id) in wanted,
                    "course": str(o.course_id) in wanted,
                    "year_level": s.year_level in wanted,
                    "day": o.schedule_day in wanted,
                    "bus_slot": (not o.provider.is_local and o.schedule_day not in BUS_FREE_DAYS
                                 and f"{o.schedule_day}|{o.session}" in wanted),
                    "all": True,
                }.get(group, False)
                if hit and s.pk not in seen:
                    seen.add(s.pk)
                    students.append(s)
    return sorted(students, key=lambda s: (s.surname.lower(), s.first_name.lower(), s.pk))


def build_audience(students, to_students, to_parents):
    addresses, seen, missing = [], set(), []
    for s in students:
        own, parents = split_addresses(s.student_email), split_addresses(s.guardian_email)
        if to_students and not own:
            missing.append(f"{s} - no student email")
        if to_parents and not parents:
            missing.append(f"{s} - no parent email")
        for a in (own if to_students else []) + (parents if to_parents else []):
            if a.lower() not in seen:
                seen.add(a.lower())
                addresses.append(a)
    return {"students": students, "addresses": addresses, "missing": missing}


def merge_drafts(school, students, year, fields, bus_text, own_text, to_students, to_parents, subject, body, account):
    """One draft per set of identical details. Returns (drafts, no_details, issues): drafts is a list of dicts, each with
    the details block, the students it covers, and its Gmail and mail-program links; no_details lists students with
    nothing to put in (no active class); issues lists records missing something a ticked field needs."""
    wanted = {s.pk for s in students}
    per_student = {}
    with use_school(school):
        for e in _active(school).select_related("offering__rto"):
            if e.student_id in wanted and not (year and e.year_of_study != year):
                per_student.setdefault(e.student_id, []).append(e)
    groups, no_details, issues = {}, [], []
    for s in students:
        text, probs = emailmerge.details_for(per_student.get(s.pk, []), fields, bus_text, own_text)
        issues += [f"{s}: {p}" for p in probs]
        if not text:
            no_details.append(str(s))
            continue
        groups.setdefault(text, []).append(s)
    drafts = []
    for text, members in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        audience = build_audience(members, to_students, to_parents)
        if not audience["addresses"]:
            no_details += [f"{m} (no email address)" for m in members]
            continue
        full = emailmerge.merge_message(body, text)
        drafts.append({"details": text, "students": members, "audience": audience,
                       "gmail": gmail_links(audience["addresses"], subject, full, account),
                       "mail": mailto_links(audience["addresses"], subject, full)})
    return drafts, no_details, issues


def _batches(addresses, make, limit):
    """Split the addresses so every link stays under the limit."""
    batches, current = [], []
    for a in addresses:
        if current and len(make(current + [a])) > limit:
            batches.append(current)
            current = []
        current.append(a)
    if current:
        batches.append(current)
    return batches


def gmail_links(addresses, subject, body, account=""):
    start = "https://mail.google.com/mail/?" + (f"authuser={quote(account)}&" if account else "")
    make = lambda b: (start + "view=cm&fs=1&bcc=" + quote(",".join(b)) + "&su=" + quote(subject)  # noqa: E731
                      + "&body=" + quote(body))
    return [(make(b), len(b)) for b in _batches(addresses, make, GMAIL_LIMIT)]


def mailto_links(addresses, subject, body):
    make = lambda b: ("mailto:?bcc=" + quote(",".join(b)) + "&subject=" + quote(subject)  # noqa: E731
                      + "&body=" + quote(body))
    return [(make(b), len(b)) for b in _batches(addresses, make, MAILTO_LIMIT)]


def _selection(data, user):
    """Reads the chosen group out of GET or POST data, ignoring anything that isn't one of the options."""
    allowed = {k for k, _v in group_types(user)}
    group = data.get("group", "")
    if group not in allowed:
        group = "class"
    year = data.get("year", "")
    if year not in {k for k, _v in YEARS}:
        year = ""
    if group in EVERYONE:
        values = ["all"]
    elif group == "students":
        values = [v for v in data.getlist("students") if v.isdigit()]
    else:
        values = [data.get("value", "")] if data.get("value") else []
    explicit = "to_students" in data or "to_parents" in data or "step" in data
    to_students = data.get("to_students") == "on" if explicit else True
    to_parents = data.get("to_parents") == "on" if explicit else True
    return group, values, year, to_students, to_parents


def _who_text(to_students, to_parents):
    return " and ".join(w for w, on in (("student", to_students), ("parents", to_parents)) if on) or "nobody"


@needs("send_email")
def email_page(request):
    user, school = request.user, request.user.school
    data = request.POST if request.method == "POST" else request.GET
    group, values, year, to_students, to_parents = _selection(data, user)
    with_schedule = user.has_cap("view_schedule")
    options = group_options(school, group, with_schedule)
    valid = {v for v, _l in options}
    values = [v for v in values if v in valid]
    students = students_in_group(school, group, values, year) if values else []
    audience = build_audience(students, to_students, to_parents)
    merge = data.get("merge") == "on"
    fields = emailmerge.clean_fields(data.getlist("fields"), with_schedule) if merge else []
    bus_text = data.get("bus_text", "").strip()[:emailmerge.MAX_TEXT]
    own_text = data.get("own_text", "").strip()[:emailmerge.MAX_TEXT]
    ctx = {"groups": group_types(user), "group": group, "options": options, "values": values,
           "value": values[0] if values and group != "students" else "", "year": year, "years": YEARS,
           "to_students": to_students, "to_parents": to_parents, "audience": audience,
           "show_year": group in ("class", "course", "provider", "day", "bus_slot", "all"),
           "no_value": group in EVERYONE, "merge": merge, "fields": fields, "field_choices": emailmerge.field_choices(with_schedule),
           "bus_text": bus_text, "own_text": own_text, "drafts": None, "no_details": [], "issues": [],
           "subject": "", "body": "", "account": request.session.get("email_gmail_account", ""),
           "record": True, "links": None}
    if request.method == "POST" and data.get("step") == "prepare":
        subject, body = data.get("subject", "").strip()[:200], data.get("body", "")[:5000]
        account = data.get("account", "").strip()
        account = account if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", account) else ""
        request.session["email_gmail_account"] = account
        ctx.update(subject=subject, body=body, account=account, record=data.get("record") == "on")
        if merge and not fields:
            messages.error(request, "Tick at least one detail to put in each student's message, or switch the merge off.")
        elif not audience["addresses"]:
            messages.error(request, "There is nobody to email: no addresses on record for that choice.")
        else:
            if merge:
                year_used = EVERYONE.get(group) or year
                drafts, ctx["no_details"], ctx["issues"] = merge_drafts(
                    school, students, year_used, fields, bus_text, own_text, to_students, to_parents, subject, body, account)
                ctx["drafts"] = drafts
                ctx["draft_count"] = len(drafts)
                ctx["links"] = {"gmail": [], "mail": []}
                students = [s for d in drafts for s in d["students"]]
            else:
                ctx["links"] = {"gmail": gmail_links(audience["addresses"], subject, body, account),
                                "mail": mailto_links(audience["addresses"], subject, body)}
            notes = 0
            if ctx["record"] and students:
                who = _who_text(to_students, to_parents)
                StudentNote.objects.bulk_create([
                    StudentNote(school=school, student=s, source="Mine", created_by=user,
                                text=f"Emailed {who}: {subject or '(no subject)'}",
                                parent_contacted=to_parents, student_contacted=to_students) for s in students])
                notes = len(students)
            label = dict(GROUPS)[group]
            changelog.record_changes(
                user, "email", model="email", object_id="",
                summary=f"{label}: {len(students)} students, {len(audience['addresses'])} addresses - "
                        f"{subject or '(no subject)'}"[:300],
                changes=[{"field": "Prepared for", "old": "", "new": _who_text(to_students, to_parents)},
                         {"field": "Student notes added", "old": "", "new": str(notes)}])
    return render(request, "core/email.html", ctx)
