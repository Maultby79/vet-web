"""A school's own settings (levels and preferences), kept on the school and validated on the way in and out, the way the
desktop app keeps them beside the workbook: a missing, unknown or wrong-typed value falls back to its default."""

DEFAULTS = {
    # At-risk report
    "risk_attendance_with_concern": 80,   # % - flagged below this IF they also have a recent concern note
    "risk_attendance_alone": 70,          # % - flagged below this regardless
    "risk_min_sessions": 3,               # don't judge a % until this many rolls are recorded
    "risk_concern_weeks": 10,             # concern notes count if dated within this many weeks
    "risk_no_results": True,              # flag no results while classmates have some
    # Student email addresses ("Fill in emails"): "" = work one out from the addresses already on file
    "email_pattern": "",
    "email_pattern_max_surname": 0,       # 0 = the whole surname
    # Two-step sign-in: coordinators always need it; True makes every signed-in person at the school use it too
    "require_2fa_all": False,
    # "Get started" checklist on the coordinator dashboard: True once the coordinator has hidden it
    "setup_dismissed": False,
}
BOUNDS = {"risk_attendance_with_concern": (0, 100), "risk_attendance_alone": (0, 100), "risk_min_sessions": (1, 50),
          "risk_concern_weeks": (1, 52), "email_pattern_max_surname": (0, 30)}
MAX_TEXT = 120


def get(school):
    out = dict(DEFAULTS)
    saved = school.settings if isinstance(school.settings, dict) else {}
    for key, default in DEFAULTS.items():
        value = saved.get(key)
        if isinstance(default, bool):
            if isinstance(value, bool):
                out[key] = value
        elif isinstance(default, str):
            if isinstance(value, str) and len(value) <= MAX_TEXT:
                out[key] = value
        elif isinstance(value, int) and not isinstance(value, bool):
            lo, hi = BOUNDS.get(key, (value, value))
            if lo <= value <= hi:
                out[key] = value
    return out


def save(school, updates):
    merged = {**get(school), **{k: v for k, v in updates.items() if k in DEFAULTS}}
    school.settings = merged
    school.save(update_fields=["settings"])
    return merged
