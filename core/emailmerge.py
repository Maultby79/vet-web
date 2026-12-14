"""Mail merge for the emailing page: the person ticks which of each student's own details go into the message (course,
RTO, where, day, time, how they get there). The details are worked out here from the database, never taken from the
browser. Students with exactly the same details share one draft (everyone in bcc), so a class that travels together is
one email and nobody sees anyone else's address. Nothing is sent: each draft is a Gmail or mail-program link.

The message holds the marker {details}; each draft replaces it with that group's block. A message without the marker
gets the block added at the end, so ticking details can never silently do nothing."""
from .schedules import BUS_FREE_DAYS

MARKER = "{details}"
MAX_TEXT = 600           # characters for each of the two "how they get there" notes

# (key, tick-box label), in the order they appear in each student's block
FIELDS = [
    ("course", "Course"),
    ("rto", "RTO"),
    ("where", "Where (provider and campus)"),
    ("day", "Day"),
    ("time", "Time (AM or PM)"),
    ("travel", "How they get there (bus information)"),
]
FIELD_KEYS = [k for k, _l in FIELDS]
TIME_WORDS = {"AM": "AM (morning)", "PM": "PM (afternoon)"}
DAY_WORDS = {"Timetable": "Within the school timetable", "Online": "Online"}


SCHEDULE_FIELDS = {"day", "time", "travel"}      # shown only to people who may see the timetable


def field_choices(with_schedule):
    return [(k, label) for k, label in FIELDS if with_schedule or k not in SCHEDULE_FIELDS]


def clean_fields(chosen, with_schedule=True):
    """Only the ticks we know about and the person may use, in our order."""
    allowed = {k for k, _l in field_choices(with_schedule)}
    chosen = set(chosen)
    return [k for k in FIELD_KEYS if k in chosen and k in allowed]


def uses_bus(offering):
    return not offering.provider.is_local and offering.schedule_day not in BUS_FREE_DAYS


def _where(o):
    place = o.provider.name
    if o.campus_id and o.campus.name and o.campus.name.lower() not in place.lower():
        place += f" - {o.campus.name}"
    address = (o.campus.location if o.campus_id and o.campus.location else o.provider.location) or ""
    return f"{place} ({address})" if address else place


def enrolment_lines(enrolment, fields, bus_text, own_text):
    """The ticked lines for one class. A class with nothing to show for a ticked field simply leaves that line out;
    problems() reports those so the person can fix the record instead of sending a gap."""
    o = enrolment.offering
    lines = []
    if "course" in fields:
        lines.append(f"Course: {o.course.name}")
    if "rto" in fields:
        rto = o.rto.name if o.rto_id else o.provider.name
        lines.append(f"RTO: {rto}")
    if "where" in fields:
        lines.append(f"Where: {_where(o)}")
    if "day" in fields and o.schedule_day:
        lines.append(f"Day: {DAY_WORDS.get(o.schedule_day, o.schedule_day)}")
    if "time" in fields and o.session:
        lines.append(f"Time: {TIME_WORDS.get(o.session, o.session)}")
    if "travel" in fields:
        text = (bus_text if uses_bus(o) else own_text).strip()
        if text:
            lines.append(f"Getting there: {text}")
    return lines


def problems(enrolment, fields):
    """Things missing from the record that a ticked field needs."""
    o, out = enrolment.offering, []
    if "day" in fields and not o.schedule_day:
        out.append("no day set")
    if "time" in fields and not o.session and o.schedule_day not in DAY_WORDS:
        out.append("no AM/PM set")
    return out


def details_for(student_enrolments, fields, bus_text="", own_text=""):
    """The block for one student: one paragraph per class, in day order. Returns (text, problems)."""
    from .schedules import when_key
    ordered = sorted(student_enrolments, key=lambda e: (when_key(e.offering.schedule_day, e.offering.session),
                                                        e.offering.course.name.lower()))
    blocks, issues = [], []
    for e in ordered:
        lines = enrolment_lines(e, fields, bus_text, own_text)
        if lines:
            blocks.append("\n".join(lines))
        issues += [f"{e.offering.course.name}: {p}" for p in problems(e, fields)]
    return "\n\n".join(blocks), issues


def merge_message(body, details):
    if MARKER in body:
        return body.replace(MARKER, details)
    return (body.rstrip() + "\n\n" + details).strip()
