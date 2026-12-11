"""Template context shared by every page: which sidebar item is active."""

# sidebar group -> list of entity keys that live under it (also used for the tab bar on those pages)
GROUPS = {
    "setup": [("providers", "Providers"), ("rtos", "RTOs"), ("courses", "Courses"), ("campuses", "Campuses"),
              ("offerings", "Course offerings"), ("units", "Units of competency")],
    "roster": [("students", "Students")],
    "enrolments": [("enrolments", "Enrolments")],
}


# which collapsible sidebar heading each sidebar item sits under (that heading is the one left open)
NAV_GROUP = {}
for _group, _items in {
        "records": ["setup", "roster", "enrolments", "breakdown", "fillemails"], "buses": ["bus", "timetable", "roster_reports", "attendance", "attendance_report", "atrisk"],
        "results": ["results", "pdfimport", "codemaps", "vassresults", "vassresultscheck"],
        "vass": ["vass", "vasscheck", "vassstatus", "vassdeadlines", "usi", "funding", "fees", "scoredvet"],
        "year": ["lifecycle", "rollover", "email", "reports"], "admin": ["staff", "import", "activity", "settings", "backup"]}.items():
    NAV_GROUP.update({_item: _group for _item in _items})


def group_for(key):
    for group, items in GROUPS.items():
        if any(k == key for k, _ in items):
            return group
    return None


def navigation(request):
    match = getattr(request, "resolver_match", None)
    if match is None:
        return {}
    name, key = match.url_name, match.kwargs.get("key")
    active = ""
    if key:
        active = group_for(key) or ""
    elif name == "home":
        active = "home"
    elif name == "course_breakdown":
        active = "breakdown"
    elif name in ("school_bus", "cluster_bus"):
        active = "bus"
    elif name and name.startswith("import_"):
        active = "import"
    elif name in ("results_home", "results_course", "results_student", "enrol_with_units"):
        active = "results"
    elif name == "units_bulk":
        active = "setup"
    elif name == "vass_results_sheet":
        active = "vassresults"
    elif name == "vass_results_checkoff":
        active = "vassresultscheck"
    elif name in ("vass_status", "vass_status_export"):
        active = "vassstatus"
    elif name in ("vass_deadlines", "deadline_new", "deadline_edit", "deadline_delete"):
        active = "vassdeadlines"
    elif name == "usi_check":
        active = "usi"
    elif name in ("funding", "funding_export"):
        active = "funding"
    elif name in ("pdf_upload", "pdf_preview", "pdf_cancel"):
        active = "pdfimport"
    elif name in ("code_mappings", "mapping_edit", "mapping_delete"):
        active = "codemaps"
    elif name in ("attendance_home", "attendance_roll", "attendance_roll_delete"):
        active = "attendance"
    elif name in ("attendance_report", "attendance_report_export"):
        active = "attendance_report"
    elif name in ("at_risk", "at_risk_export", "at_risk_settings"):
        active = "atrisk"
    elif name == "fill_emails":
        active = "fillemails"
    elif name in ("scored_vet", "scored_export"):
        active = "scoredvet"
    elif name in ("flags_home", "flag_new", "flag_resolve", "flag_acknowledge"):
        active = "flags"
    elif name == "email_page":
        active = "email"
    elif name in ("reports", "results_grid_home", "results_grid"):
        active = "reports"
    elif name in ("timetable", "timetable_export", "bus_runs", "bus_runs_export"):
        active = "timetable"
    elif name in ("enrolment_schedule", "enrolment_schedule_export", "class_list", "class_list_export"):
        active = "roster_reports"
    elif name in ("fees_checklist", "fees_export", "fees_save"):
        active = "fees"
    elif name in ("withdrawals", "withdrawals_export", "unenrolled", "archive", "withdraw"):
        active = "lifecycle"
    elif name == "rollover":
        active = "rollover"
    elif name == "vass_sheet":
        active = "vass"
    elif name == "vass_checkoff":
        active = "vasscheck"
    elif name == "school_settings":
        active = "settings"
    elif name and name.startswith("staff_"):
        active = "staff"
    elif name in ("branding", "branding_logo"):
        active = "settings"
    elif name in ("audit_log", "audit_export"):
        active = "activity"
    elif name == "backup":
        active = "backup"
    elif name == "search":
        active = ""
    extra = {}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and getattr(user, "school_id", None) and user.has_cap("raise_flags"):
        from .flags import counts
        waiting, answered = counts(user)
        extra = {"flag_waiting": waiting, "flag_answered": answered, "flag_badge": waiting + answered}
    if user is not None and user.is_authenticated and getattr(user, "school_id", None):
        from .plan import banner
        from .branding import theme
        extra["plan_banner"] = banner(user)
        extra["brand"] = theme(user)
    return {"nav_active": active, "nav_group": NAV_GROUP.get(active, ""), **extra}
