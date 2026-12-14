"""Feature-based access.

Every school user has a ROLE (a ready-made bundle of features) and may have per-person tweaks: features switched
on beyond the role (`extra_capabilities`) or switched off (`denied_capabilities`). The school's VET Coordinator
chooses roles and tweaks for their own staff; if a coordinator leaves, the platform owner appoints a replacement.
Cluster coordinators have no school features at all.

Features are small on purpose: what a person can SEE is split into who (students), what and where (enrolments,
courses, providers, campuses), when (days and sessions), bus breakdowns, notes and the change log; what they can
CHANGE is split into records, notes, the VASS check-off, imports and settings.

When a new area of the app is built (fees, VASS results, attendance ...) it adds its feature(s) here and to the
role presets; nothing else needs to change."""

# Shown to the school, grouped, in this order.
CAPABILITY_GROUPS = [
    ("What they can see", {
        "view_students": "Students: who is in VET (names, year levels, contact details, USIs)",
        "view_enrolments": "Enrolments: who does which course, and where (providers, courses, campuses)",
        "view_course_counts": "Course breakdown: how many students are enrolled in each course (numbers only)",
        "view_schedule": "Days and sessions: when classes happen",
        "view_bus": "Bus breakdowns: how many students travel where, and when",
        "view_notes": "Student notes",
        "view_results": "Unit results: which units each student is doing, and their results",
        "view_vass": "VASS tracking: whether each enrolment is ready for VASS, and VASS deadlines",
        "view_funding": "Funding report: hours enrolled and completed in each class, and providers gone quiet",
        "view_lifecycle": "Withdrawals, students with no course, and the archive: who has left and why",
        "view_timetable": "Weekly timetable and bus runs by timeslot: which classes run when, how many students, and the buses needed",
        "view_roster": "Class lists and the enrolment schedule: which students are in each class, and where each should be and when",
        "view_attendance": "Attendance: class rolls, each student's attendance percentage, and the attendance report",
        "view_at_risk": "At-risk students: who is falling behind on attendance or results (concern notes only for those who can see notes)",
        "view_scored": "Scored VET paperwork: which scored or unscored students still need a decision, a consent form or a verified assessment plan",
        "view_fees": "Fees checklist: each student with their provider and course, for checking fees and invoices (never when classes run)",
        "view_activity": "The change log",
    }),
    ("What they can change", {
        "edit_records": "Add, edit and delete students, enrolments, providers, courses, offerings and units",
        "edit_results": "Enter and change unit results, and enrol students into units",
        "edit_vass": "Set VASS deadlines and enter missing USIs",
        "manage_rollover": "Withdraw students, roll everyone into the next year, and restore from the archive",
        "edit_at_risk": "Change the levels that decide who shows as at risk",
        "fill_emails": "Fill in missing student email addresses from the school's email pattern",
        "take_attendance": "Take the class roll and correct attendance records",
        "raise_flags": "Flag a record that looks wrong for the VET Coordinator to look into (the flag changes nothing by itself)",
        "manage_flags": "See every flag raised, and answer each one (changed or not changed, and why)",
        "tick_fees": "Tick students off on the fees checklist once their fees are organised",
        "import_results": "Read results from provider PDFs, and keep the list of what each provider's words mean",
        "send_email": "Email students and parents: choose who, then open a draft in Gmail or a mail program (nothing is sent from here)",
        "write_notes": "Add and change student notes",
        "confirm_vass": "Tick enrolments as entered in VASS, checking them against the printed sheet (they can't edit the enrolment itself)",
        "import_data": "Import workbooks",
        "manage_school": "School settings (such as bus-number sharing)",
    }),
]
CAPABILITIES = {k: v for _g, items in CAPABILITY_GROUPS for k, v in items.items()}

# Comes only from the VET Coordinator role: it can't be ticked on for someone else, or switched off.
COORDINATOR_ONLY = {"manage_users": "Invite staff and change what they can do"}
ALL_CAPABILITIES = {**CAPABILITIES, **COORDINATOR_ONLY}

# A feature that can't work without another one brings it along (you can't edit what you can't see).
IMPLIES = {
    "view_schedule": {"view_enrolments"},
    "view_enrolments": {"view_students", "view_course_counts"},
    "edit_records": {"view_students", "view_enrolments", "view_schedule"},
    "confirm_vass": {"view_students", "view_enrolments"},
    "view_results": {"view_students", "view_enrolments"},
    "edit_results": {"view_results"},
    "view_vass": {"view_students", "view_enrolments", "view_results"},
    "edit_vass": {"view_vass"},
    "view_funding": {"view_students", "view_enrolments"},
    "view_lifecycle": {"view_students", "view_enrolments"},
    "manage_rollover": {"view_lifecycle", "view_students", "view_enrolments", "view_schedule"},
    "send_email": {"view_students", "view_enrolments"},
    "import_results": {"edit_results", "view_students", "view_enrolments"},
    "view_timetable": {"view_course_counts"},
    "view_roster": {"view_students", "view_enrolments"},
    "view_fees": {"view_students", "view_enrolments"},
    "tick_fees": {"view_fees"},
    "view_attendance": {"view_students", "view_enrolments"},
    "take_attendance": {"view_attendance"},
    "view_at_risk": {"view_students", "view_enrolments"},
    "view_scored": {"view_students", "view_enrolments"},
    "edit_at_risk": {"view_at_risk"},
    "fill_emails": {"view_students"},
    "raise_flags": {"view_students", "view_enrolments"},
    "manage_flags": {"raise_flags"},
    "write_notes": {"view_notes"},
}

# role key -> (label, one-line description shown to the school, features)
ROLES = {
    "editor": ("VET Coordinator", "Runs everything for the school, including inviting staff and choosing what each person can do.",
               set(ALL_CAPABILITIES)),
    "ap": ("Assistant principal", "Read-only access to everything except student notes. Can't change anything.",
           {"view_students", "view_enrolments", "view_course_counts", "view_schedule", "view_bus", "view_activity",
            "view_results", "view_vass", "view_funding", "view_lifecycle", "view_fees", "view_timetable",
            "view_roster", "view_attendance", "view_at_risk", "view_scored", "raise_flags"}),
    "hoss": ("Head of senior school", "Can look at everything, including all student notes, but doesn't need to be involved. Read-only.",
             {"view_students", "view_enrolments", "view_course_counts", "view_schedule", "view_bus", "view_activity",
              "view_notes", "view_results", "view_vass", "view_funding", "view_lifecycle", "view_fees",
              "view_timetable", "view_roster", "view_attendance", "view_at_risk", "view_scored", "raise_flags"}),
    "timetable": ("Timetable", "Sees which students have classes, and when and where. Read-only.",
                  {"view_students", "view_enrolments", "view_course_counts", "view_schedule", "view_timetable",
                   "view_roster", "raise_flags"}),
    "fees": ("Fees", "Sees student records and who does what and where, but not when. Read-only, except that they "
             "tick students off on the fees checklist.",
             {"view_students", "view_enrolments", "view_course_counts", "view_fees", "tick_fees", "raise_flags"}),
    "operations": ("Operations manager", "Sees the bus breakdowns, bus runs (who is travelling, but not contact details) and how many students are in each course.",
                   {"view_bus", "view_course_counts", "view_timetable"}),
    "vass": ("VASS administrator", "Sees students and enrolments and prints a sheet to mark off by hand while entering "
             "them in VASS. Can't change anything: the VET Coordinator does the tick in the app from the sheet.",
             {"view_students", "view_enrolments", "view_course_counts", "view_results", "view_vass", "raise_flags"}),
}
SCHOOL_ROLES = list(ROLES)

# Features released AFTER a school started. Each stays hidden at a school until its VET Coordinator switches it on
# and chooses which roles get it. feature key -> {"name": ..., "blurb": what it is, in one or two sentences,
# "with": [features released together with it]}. One release can cover several features; the school switches
# the whole release on at once and each chosen role gets the ones its standard bundle includes.
# To release a new feature: add it to CAPABILITY_GROUPS and to the standard ROLES it should go to, and list it here.
GATED = {
    "view_results": {
        "name": "Unit results",
        "blurb": "Units of competency for each course, which units each student is doing, their results, and a "
                 "printable VASS results sheet with a check-off.",
        "with": ["edit_results"],
    },
    "view_vass": {
        "name": "VASS tracking",
        "blurb": "Which enrolments are ready for VASS (and why not), what has changed since it was entered, VASS "
                 "deadlines. Works best with "
                 "Unit results switched on.",
        "with": ["edit_vass"],
    },
    "view_lifecycle": {
        "name": "Withdrawals, year rollover and archive",
        "blurb": "Withdraw a student with a date and reason (which also writes a student note), a withdrawals report, "
                 "the list of students with no course, rolling everyone into the next year, and an archive that "
                 "keeps leavers' records so they can be restored.",
        "with": ["manage_rollover"],
    },
    "import_results": {
        "name": "Results from provider PDFs",
        "blurb": "Upload the results PDFs your providers send (iVET, The Gordon, Integrity), see exactly what would "
                 "change before anything is saved, and keep each provider's own words (such as Passed or NYC) mapped "
                 "to C, N or W. Needs Unit results switched on, with the units set up for each class.",
        "with": [],
    },
    "send_email": {
        "name": "Email students and parents",
        "blurb": "Pick who to email (individual students, a class, a provider, a course, a year level, a day, a bus "
                 "timeslot, all 1st years, all 2nd years or everyone), choose students, parents or both, write the "
                 "message and open it as a draft in Gmail or your mail program with everyone in bcc. A mail merge can "
                 "put each student's own course, RTO, location, day, time and bus information in their message. "
                 "Nothing is sent from here, and each student can get a note saying they were emailed.",
        "with": [],
    },
    "view_timetable": {
        "name": "Timetable, bus runs and class lists",
        "blurb": "The weekly timetable (every scheduled class with how many students and whether it needs a bus), bus "
                 "runs by timeslot with the number of buses' worth of students you can rely on, printable class "
                 "lists, and the enrolment schedule showing where each student should be and when.",
        "with": ["view_roster"],
    },
    "fill_emails": {
        "name": "Fill in student emails",
        "blurb": "Work out the missing student email addresses from your school's pattern (for example surname, first "
                 "initial and finishing year), check the pattern against the addresses you already have, and save the ones "
                 "you choose. Hyphenated surnames and clashes are flagged, and an address already on file is never replaced.",
        "with": [],
    },
    "view_scored": {
        "name": "Scored VET paperwork",
        "blurb": "For every student in a scored course (or marked Scored), what is still outstanding: scored or unscored "
                 "decided, a signed consent form for students who elect unscored, an assessment plan verified for scored "
                 "students. Print it or download it for the audits.",
        "with": [],
    },
    "view_at_risk": {
        "name": "At-risk students",
        "blurb": "A list of students who may be falling behind: attendance under a level you choose (a higher level if they "
                 "also have a recent academic or behavioural concern note), or no results while classmates have some. "
                 "Shows on the dashboard as a count, and can be printed or downloaded. Works best with Attendance roll and "
                 "Unit results switched on. Only people who can see student notes see the concern-note reasons.",
        "with": ["edit_at_risk"],
    },
    "raise_flags": {
        "name": "Flags",
        "blurb": "Anyone who can look at records can flag one that looks wrong, with a short note. The VET Coordinator sees "
                 "every open flag, looks into it, and records whether it was changed and why. The person who raised it "
                 "sees the answer the next time they sign in. A flag never changes the record itself.",
        "with": ["manage_flags"],
    },
    "view_attendance": {
        "name": "Attendance roll",
        "blurb": "Take attendance for a whole class at once: pick the class and the date, everyone starts as present and "
                 "you change only the exceptions (absent, late, left early) with an optional note. Shows each student's "
                 "attendance percentage on their page, and an attendance report to print or download.",
        "with": ["take_attendance"],
    },
    "view_fees": {
        "name": "Fees checklist",
        "blurb": "One list of every active enrolment (student number, student, year level, provider and course, never "
                 "when) sorted by provider and course so it matches an invoice, to print, download, or tick off as "
                 "each student's fees are organised.",
        "with": ["tick_fees"],
    },
    "view_funding": {
        "name": "Funding report",
        "blurb": "Every class with its students, the hours enrolled and completed, whether each is in VASS, and "
                 "which providers haven't sent results for a long time. Hours come from the units set up for each class; it does not give anyone access to the unit results screens.",
        "with": [],
    },
}


def hidden_features(enabled):
    """Released features (and the ones released with them) that a school has not switched on yet."""
    on = set(enabled or ())
    out = set()
    for key, info in GATED.items():
        if key not in on:
            out |= {key, *info.get("with", ())}
    return out

ROLE_PRESETS = {key: feats for key, (_l, _d, feats) in ROLES.items()}
ROLE_PRESETS["cluster"] = set()


def close(features):
    """The features plus everything they depend on."""
    out = set(features)
    while True:
        more = set().union(*(IMPLIES.get(f, set()) for f in out)) - out if out else set()
        if not more:
            return out
        out |= more


def effective(role, extra=(), denied=(), role_features=None, enabled=()):
    """The features someone ends up with.

    role_features: the school's own version of the role's bundle, if its coordinator changed it.
    enabled: the released features this school's coordinator has switched on. Released features not in it stay
    hidden from everyone. Coordinator-only features never come from tweaks."""
    if role == "editor" or role_features is None:
        base = set(ROLE_PRESETS.get(role, set()))
    else:
        base = set(role_features) & set(CAPABILITIES)
    allowed = set(CAPABILITIES)
    chosen = (base & allowed) | (set(extra or ()) & allowed)
    chosen -= set(denied or ()) & allowed
    chosen -= hidden_features(enabled)          # a feature not switched on must not bring its dependencies along
    out = close(chosen) | (set(ROLE_PRESETS.get(role, set())) & set(COORDINATOR_ONLY) if role == "editor" else set())
    return out - hidden_features(enabled)


def tweaks_for(role, wanted, role_features=None):
    """Given the features ticked for a person, the (extra, denied) lists that, with their role, produce it.
    The ticked set is first completed with anything its features depend on."""
    if role_features is None:
        base = set(ROLE_PRESETS.get(role, set()))
    else:
        base = set(role_features)
    base &= set(CAPABILITIES)
    wanted = close(set(wanted) & set(CAPABILITIES))
    return sorted(wanted - base), sorted(base - wanted)
