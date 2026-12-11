"""The weekly timetable, bus runs by timeslot, class lists, the enrolment schedule and the reports page.

Two features. 'view_timetable' covers the timetable and bus runs, which show who is travelling (Natho: no reason a
name can't be on a bus run; contact details are never shown here). 'view_roster' is class lists and the enrolment
schedule. Only people who can see when classes run (view_schedule) get the day and session on the roster pages.
People with 'send_email' also get an Email link on each slot and class, which opens the email page with that group."""
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from . import changelog
from .models import DAYS, CourseOffering, Enrolment
from .tenancy import use_school
from .views import needs, offering_heading, school_user_required
from .xlsx import workbook_response

DAY_INDEX = {d: i for i, d in enumerate(DAYS)}
SESSION_INDEX = {"AM": 0, "PM": 1, "": 2}
BUS_FREE_DAYS = {"Timetable", "Online"}


def when_key(day, session):
    return (DAY_INDEX.get(day, len(DAYS)), SESSION_INDEX.get(session, 3))


def _offerings(school):
    with use_school(school):
        return list(CourseOffering.objects.for_school(school).select_related("course", "provider", "campus"))


def _active(school):
    with use_school(school):
        return list(Enrolment.objects.for_school(school).filter(status=Enrolment.ACTIVE)
                    .select_related("student", "offering__course", "offering__provider", "offering__campus"))


def needs_bus(offering):
    return (not offering.provider.is_local) and offering.schedule_day in DAYS[:5]


# ------------------------------------------------------------------------------------------ weekly timetable

def timetable_rows(school):
    counts = {}
    for e in _active(school):
        counts[e.offering_id] = counts.get(e.offering_id, 0) + 1
    rows = []
    for o in _offerings(school):
        if not o.schedule_day:
            continue
        rows.append({"offering": o, "day": o.schedule_day, "session": o.session, "students": counts.get(o.pk, 0),
                     "bus": needs_bus(o), "course": f"{o.course.code} - {o.course.name}",
                     "provider": o.provider.name, "campus": o.campus.name if o.campus_id else ""})
    rows.sort(key=lambda r: (*when_key(r["day"], r["session"]), r["course"].lower(), r["provider"].lower()))
    return rows


@needs("view_timetable")
def timetable(request):
    rows = timetable_rows(request.user.school)
    unscheduled = sum(1 for o in _offerings(request.user.school) if not o.schedule_day)
    return render(request, "core/timetable.html", {"rows": rows, "unscheduled": unscheduled})


@needs("view_timetable")
def timetable_export(request):
    rows = timetable_rows(request.user.school)
    out = [[r["day"], r["session"], r["course"], r["provider"], r["campus"], r["students"],
            "Yes" if r["bus"] else ""] for r in rows]
    changelog.record_changes(request.user, "export", model="timetable", object_id="",
                             summary=f"{len(out)} classes", changes=[])
    return workbook_response("Weekly_Timetable.xlsx", "Weekly Timetable",
                             ["Day", "Session", "Course", "Provider", "Campus", "Students", "Bus needed"], out)


# ------------------------------------------------------------------------------------------ bus runs by timeslot

def bus_runs(school):
    """Slots (day + session) of bus travel. A slot's number is DISTINCT students, so someone in two classes in the
    same slot isn't counted twice (and the slot says how many were double-booked). Classes with active students but no
    weekday set are listed as not counted, so the totals are never silently short."""
    slots, not_counted = {}, {}
    for e in _active(school):
        o = e.offering
        if o.provider.is_local or o.schedule_day in BUS_FREE_DAYS:
            continue
        if o.schedule_day not in DAYS[:5]:
            nc = not_counted.setdefault(o.pk, {"heading": offering_heading(o, False), "students": 0})
            nc["students"] += 1
            continue
        slot = slots.setdefault((o.schedule_day, o.session), {"ids": set(), "places": 0, "dests": {}})
        dest = o.provider.name + (f" - {o.campus.name}" if o.campus_id else "")
        d = slot["dests"].setdefault(dest, {"ids": set(), "classes": {}})
        c = d["classes"].setdefault(o.pk, {"pk": o.pk, "heading": f"{o.course.code} - {o.course.name}", "names": []})
        slot["ids"].add(e.student_id)
        slot["places"] += 1
        d["ids"].add(e.student_id)
        c["names"].append(str(e.student))
    out = []
    for key in sorted(slots, key=lambda k: when_key(*k)):
        s = slots[key]
        dests = []
        for name in sorted(s["dests"], key=str.lower):
            d = s["dests"][name]
            classes = [{"pk": c["pk"], "heading": c["heading"], "count": len(c["names"]),
                        "names": sorted(c["names"], key=str.lower)}
                       for c in sorted(d["classes"].values(), key=lambda c: c["heading"].lower())]
            dests.append({"name": name, "students": len(d["ids"]), "classes": classes})
        day, session = key
        out.append({"label": f"{day} {session}" if session else f"{day} (no AM/PM set)", "students": len(s["ids"]),
                    "double_booked": s["places"] - len(s["ids"]), "destinations": dests, "slot": f"{day}|{session}"})
    return out, sorted(not_counted.values(), key=lambda n: n["heading"].lower())


@needs("view_timetable")
def bus_runs_page(request):
    slots, not_counted = bus_runs(request.user.school)
    return render(request, "core/bus_runs.html", {"slots": slots, "not_counted": not_counted,
                                                  "can_email": request.user.has_cap("send_email")})


@needs("view_timetable")
def bus_runs_export(request):
    slots, _nc = bus_runs(request.user.school)
    headers = ["Timeslot", "Destination", "Class", "Students in class", "Distinct students in slot", "Students"]
    out = []
    for s in slots:
        for d in s["destinations"]:
            for c in d["classes"]:
                out.append([s["label"], d["name"], c["heading"], c["count"], s["students"], "; ".join(c["names"])])
    changelog.record_changes(request.user, "export", model="bus runs", object_id="",
                             summary=f"{len(out)} rows", changes=[])
    return workbook_response("Bus_Runs.xlsx", "Bus Runs", headers, out)


# ------------------------------------------------------------------------------------------ enrolment schedule

def schedule_rows(school):
    rows = []
    for e in _active(school):
        o = e.offering
        if not o.schedule_day:
            continue
        rows.append({"e": e, "student": e.student, "provider": o.provider.name,
                     "course": f"{o.course.code} - {o.course.name}", "day": o.schedule_day, "session": o.session})
    rows.sort(key=lambda r: (*when_key(r["day"], r["session"]), r["provider"].lower(), r["course"].lower(),
                             r["student"].surname.lower(), r["student"].first_name.lower(), r["e"].pk))
    return rows


@needs("view_roster")
def enrolment_schedule(request):
    if not request.user.has_cap("view_schedule"):
        raise PermissionDenied("Your account doesn't include seeing when classes run.")
    return render(request, "core/enrolment_schedule.html", {"rows": schedule_rows(request.user.school)})


@needs("view_roster")
def enrolment_schedule_export(request):
    if not request.user.has_cap("view_schedule"):
        raise PermissionDenied("Your account doesn't include seeing when classes run.")
    rows = schedule_rows(request.user.school)
    out = [[r["student"].student_number, str(r["student"]), r["provider"], r["course"], r["day"], r["session"]]
           for r in rows]
    changelog.record_changes(request.user, "export", model="enrolment schedule", object_id="",
                             summary=f"{len(out)} enrolments", changes=[])
    return workbook_response("Enrolment_Schedule.xlsx", "Enrolment Schedule",
                             ["Student ID", "Student", "Provider", "Course", "Day", "Session"], out)


# ------------------------------------------------------------------------------------------ class lists

def class_lists(school, with_schedule, only=None):
    by_offering = {}
    for e in _active(school):
        if only and e.offering_id != only:
            continue
        by_offering.setdefault(e.offering_id, {"o": e.offering, "rows": []})["rows"].append(e)
    out = []
    for item in by_offering.values():
        item["rows"].sort(key=lambda e: (e.student.surname.lower(), e.student.first_name.lower(), e.pk))
        item["heading"] = offering_heading(item["o"], with_schedule)
        out.append(item)
    out.sort(key=lambda i: i["heading"].lower())
    return out


def provider_summary(classes):
    """Students at each provider, with the count in each class under it. Providers at the school itself come first.
    A student in two classes at the same provider is one student there, so 'students' can be less than 'places'."""
    groups = {}
    for c in classes:
        prov = c["o"].provider
        g = groups.setdefault(prov.pk, {"provider": prov, "classes": [], "ids": set(), "places": 0})
        g["classes"].append(c)
        g["ids"].update(e.student_id for e in c["rows"])
        g["places"] += len(c["rows"])
    out = sorted(groups.values(), key=lambda g: (not g["provider"].is_local, g["provider"].name.lower()))
    for g in out:
        g["students"] = len(g.pop("ids"))
    return out


@needs("view_roster")
def class_list(request):
    school, user = request.user.school, request.user
    with_schedule = user.has_cap("view_schedule")
    choices = class_lists(school, with_schedule)
    pick = request.GET.get("offering", "")
    only = int(pick) if pick.isdigit() and int(pick) in {c["o"].pk for c in choices} else None
    shown = [c for c in choices if only is None or c["o"].pk == only]
    return render(request, "core/class_list.html", {"choices": choices, "shown": shown, "pick": only,
                                                    "total": sum(len(c["rows"]) for c in shown),
                                                    "summary": provider_summary(choices),
                                                    "all_students": len({e.student_id for c in choices for e in c["rows"]})})


@needs("view_roster")
def class_list_export(request):
    rows = []
    for c in class_lists(request.user.school, request.user.has_cap("view_schedule")):
        for e in c["rows"]:
            rows.append([c["heading"], e.student.student_number, str(e.student), e.student.year_level,
                         e.year_of_study, e.scored])
    changelog.record_changes(request.user, "export", model="class lists", object_id="",
                             summary=f"{len(rows)} places", changes=[])
    return workbook_response("Class_Lists.xlsx", "Class Lists",
                             ["Class", "Student ID", "Student", "Year level", "Year of study", "Scored"], rows)


# ------------------------------------------------------------------------------------------ reports page

def report_cards(user):
    """Every report this person may open, as (title, blurb, url name, needed feature)."""
    cards = [
        ("Class lists", "Who is in each class, to print or hand out.", "class_list", "view_roster"),
        ("Enrolment schedule", "Where each student should be, and when.", "enrolment_schedule", "view_roster"),
        ("Weekly timetable", "Every scheduled class with its student count and whether it needs a bus.", "timetable",
         "view_timetable"),
        ("Bus runs", "Students travelling in each timeslot, by destination.", "bus_runs", "view_timetable"),
        ("Bus numbers", "Students travelling to each provider and campus, by day and session.", "school_bus", "view_bus"),
        ("Course breakdown", "How many students are in each course.", "course_breakdown", "view_course_counts"),
        ("Results by class", "Every student against every unit in a class, to print.", "results_grid_home",
         "view_results"),
        ("VASS status", "Which enrolments are ready for VASS and what has changed.", "vass_status", "view_vass"),
        ("USI check", "Students whose USI is missing or looks wrong.", "usi_check", "view_vass"),
        ("Funding report", "Hours enrolled and completed in each class.", "funding", "view_funding"),
        ("Attendance report", "Each student's attendance percentage by class, lowest first.", "attendance_report",
         "view_attendance"),
        ("At-risk students", "Students with low attendance or no results while classmates have some.", "at_risk",
         "view_at_risk"),
        ("Scored VET paperwork", "Who still needs a scored decision, consent form or verified assessment plan.",
         "scored_vet", "view_scored"),
        ("Fees checklist", "Students by provider and course for invoices.", "fees_checklist", "view_fees"),
        ("Withdrawals", "Who has withdrawn, when and why.", "withdrawals", "view_lifecycle"),
        ("Students with no course", "Students not in any active enrolment.", "unenrolled", "view_lifecycle"),
    ]
    out = []
    for title, blurb, url, feature in cards:
        if not user.has_cap(feature):
            continue
        if url == "enrolment_schedule" and not user.has_cap("view_schedule"):
            continue
        out.append({"title": title, "blurb": blurb, "url": url})
    return out


@school_user_required
def reports(request):
    return render(request, "core/reports.html", {"cards": report_cards(request.user)})
