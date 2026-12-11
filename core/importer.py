"""Import a desktop-app VET Coordinator workbook (.xlsx) into one school.

Flow: parse_workbook() cleans and checks every row  ->  build_plan() compares it with what the school already has
(never touching the database)  ->  apply_plan() does it in one transaction and records every change so the batch can be
undone with undo_batch().

Rules (chosen by the product owner):
* An import only ever ADDS and UPDATES. It never deletes anything.
* Records are matched by their real-world identity (course code, student number, provider name ...), not by row.
* A blank cell never overwrites a value that is already in the web version.
* If anything in the workbook is invalid the whole import is blocked, so a school fixes its file and tries again.

All database work must run in the school's tenant context (the request middleware, or ``use_school`` in scripts).
"""
import datetime
import io
import zipfile
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from .models import (AuditLog, Campus, Course, CourseOffering, DAYS, Enrolment, ImportBatch,
                     ImportChange, Provider, Student, Unit, UnitResult)

MAX_BYTES = 5 * 1024 * 1024            # an uploaded workbook larger than this is refused
MAX_UNCOMPRESSED = 60 * 1024 * 1024    # guards against "zip bomb" files
MAX_ROWS = 20000                       # per sheet
PREVIEW_MINUTES = 60                   # a preview older than this must be uploaded again
SAMPLE_LIMIT = 40
ERROR_LIMIT = 200

# Sheets the desktop app has that the web version cannot hold yet. They are reported, not imported.
NOT_YET_SUPPORTED = ["CodeMappings", "StudentNotes", "AttendanceRecords", "Users"]

TRUE_WORDS = {"true", "yes", "y", "1", "x", "tick", "ticked"}
FALSE_WORDS = {"false", "no", "n", "0"}


class ImportProblem(Exception):
    """The file itself is unusable (not an .xlsx, too big, unreadable ...). The message is safe to show."""


@dataclass
class Col:
    name: str
    kind: str = "text"            # text | id | bool | email | choice | date
    required: bool = False
    maxlen: int | None = None
    options: tuple = ()


SPECS = {
    "Providers": ("provider", [Col("provider_id", "id", True), Col("name", "text", True, 160),
                               Col("abbreviation", "text", False, 20), Col("is_local", "bool"),
                               Col("location", "text", False, 160)]),
    "Courses": ("course", [Col("course_id", "id", True), Col("course_name", "text", True, 200)]),
    "Campuses": ("campus", [Col("campus_id", "id", True), Col("provider_id", "id", True),
                            Col("name", "text", True, 160), Col("location", "text", False, 160)]),
    "CourseOfferings": ("offering", [Col("offering_id", "id", True), Col("course_id", "id", True),
                                     Col("provider_id", "id", True), Col("campus_id", "id"),
                                     Col("schedule_day", "choice", False, None, tuple(DAYS)),
                                     Col("session", "choice", False, None, ("AM", "PM")),
                                     Col("ve_classification", "choice", False, None, ("VE1", "VE2", "VE3")),
                                     Col("scored_sequence", "bool")]),
    "Students": ("student", [Col("student_id", "id", True), Col("surname", "text", True, 80),
                             Col("first_name", "text", True, 80),
                             Col("year_level", "choice", True, None, ("10", "11", "12")),
                             Col("guardian_email", "email", False, 254), Col("student_email", "email", False, 254),
                             Col("usi", "text", False, 10)]),
    "UnitsOfCompetency": ("unit", [Col("uoc_id", "id", True), Col("offering_id", "id", True),
                                   Col("unit_code", "text", True, 30), Col("unit_name", "text", True, 250),
                                   Col("display_order", "int"),
                                   Col("unit_type", "choice", False, None, ("Core", "Elective")),
                                   Col("nominal_hours", "int")]),
    "Enrolments": ("enrolment", [Col("enrolment_id", "id"), Col("student_id", "id", True),
                                 Col("offering_id", "id", True),
                                 Col("year_of_study", "choice", True, None, ("1st", "2nd")),
                                 Col("status", "choice", False, None, ("Active", "Withdrawn")),
                                 Col("scored", "choice", False, None, ("Scored", "Unscored")),
                                 Col("consent_form_date", "date"), Col("assessment_plan_date", "date"),
                                 Col("vass_confirmed", "bool"), Col("vass_entered_date", "date"),
                                 Col("withdrawn_date", "date"),
                                 Col("withdrawal_reason", "text", False, 200), Col("archived_date", "text")]),
    "UnitResults": ("result", [Col("result_id", "id"), Col("enrolment_id", "id", True), Col("uoc_id", "id", True),
                               Col("result_code", "choice", False, None, ("C", "N", "W")),
                               Col("date_entered", "date"), Col("source", "text", False, 60)]),
}
ORDER = ["Providers", "Courses", "Campuses", "CourseOfferings", "UnitsOfCompetency", "Students", "Enrolments",
         "UnitResults"]
LABELS = {"Providers": "Providers", "Courses": "Courses", "Campuses": "Campuses",
          "CourseOfferings": "Course offerings", "UnitsOfCompetency": "Units of competency",
          "Students": "Students", "Enrolments": "Enrolments", "UnitResults": "Unit results"}
RESULTS_SHEETS = ("UnitsOfCompetency", "UnitResults")      # only imported once the school has switched on Unit results


# --------------------------------------------------------------------------- reading the file

def _text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value).strip()


def _clean(raw, col):
    """Return (value, error). Blank always returns ("" or None for bool/date) with no error."""
    text = _text(raw)
    if text == "":
        return (None if col.kind in ("bool", "date", "int") else ""), None
    if col.kind == "bool":
        low = text.lower()
        if low in TRUE_WORDS:
            return True, None
        if low in FALSE_WORDS:
            return False, None
        return None, f"'{text}' is not yes/no"
    if col.kind == "int":
        if text.isdigit() and int(text) <= 5000:
            return int(text), None
        return None, f"'{text}' is not a whole number"
    if col.kind == "date":
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"):
            try:
                return datetime.datetime.strptime(text, fmt).date().isoformat(), None
            except ValueError:
                pass
        return None, f"'{text}' is not a date"
    if col.kind == "choice":
        if col.name == "year_level" and text.lower().startswith("year "):
            text = text[5:].strip()
        if col.name == "result_code":
            text = {"s": "C", "competent": "C"}.get(text.lower(), text)
        if col.name == "year_of_study":
            text = {"1": "1st", "2": "2nd", "first": "1st", "second": "2nd"}.get(text.lower(), text)
        for opt in col.options:
            if opt.lower() == text.lower():
                return opt, None
        return None, f"'{text}' is not one of: {', '.join(col.options)}"
    if col.kind == "email":
        try:
            validate_email(text)
        except ValidationError:
            return None, f"'{text}' is not a valid email address"
    if col.maxlen and len(text) > col.maxlen:
        return None, f"is longer than {col.maxlen} characters"
    return text, None


def _check_zip(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            if sum(i.file_size for i in zf.infolist()) > MAX_UNCOMPRESSED:
                raise ImportProblem("That file is far larger than a normal workbook once opened, so it was refused.")
    except zipfile.BadZipFile:
        raise ImportProblem("That doesn't look like an Excel (.xlsx) workbook.")
    if "xl/workbook.xml" not in names:
        raise ImportProblem("That doesn't look like an Excel (.xlsx) workbook.")
    if any(n.lower().endswith("vbaproject.bin") for n in names):
        raise ImportProblem("Workbooks with macros are not accepted. Save a plain .xlsx copy and upload that.")


def parse_workbook(filename, data):
    """Read and check a workbook. Returns {"sheets": {...}, "errors": [...], "not_imported": {...}}.
    Raises ImportProblem when the file as a whole is unusable."""
    if not filename.lower().endswith(".xlsx"):
        raise ImportProblem("Please upload an Excel workbook ending in .xlsx.")
    if len(data) > MAX_BYTES:
        raise ImportProblem(f"That file is larger than {MAX_BYTES // (1024 * 1024)} MB, which is more than a "
                            "normal workbook. Check you chose the right file.")
    _check_zip(data)
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ImportProblem("That workbook couldn't be opened. It may be damaged or password protected.")
    try:
        by_name = {ws.title.lower(): ws for ws in wb.worksheets}
        sheets, errors, not_imported, failed_ids = {}, [], {}, {}
        for sheet_name in ORDER:
            ws = by_name.get(sheet_name.lower())
            if ws is None:
                continue
            _entity, cols = SPECS[sheet_name]
            rows = ws.iter_rows(values_only=True)
            header = next(rows, None)
            if not header:
                continue
            index = {_text(h).lower(): i for i, h in enumerate(header) if _text(h)}
            missing = [c.name for c in cols if c.required and c.name.lower() not in index]
            if missing:
                errors.append({"sheet": sheet_name, "row": 1,
                               "message": f"missing column(s): {', '.join(missing)}"})
                continue
            parsed_rows = []
            for n, row in enumerate(rows, start=2):
                if n - 1 > MAX_ROWS:
                    raise ImportProblem(f"The {sheet_name} sheet has more than {MAX_ROWS} rows.")
                if row is None or all(_text(c) == "" for c in row):
                    continue
                values, row_errors = {}, []
                for col in cols:
                    i = index.get(col.name.lower())
                    raw = row[i] if i is not None and i < len(row) else None
                    value, err = _clean(raw, col)
                    if err:
                        row_errors.append(f"{col.name}: {err}")
                    elif col.required and value in ("", None):
                        row_errors.append(f"{col.name}: is required")
                    values[col.name] = value
                for e in row_errors:
                    errors.append({"sheet": sheet_name, "row": n, "message": e})
                if row_errors and values.get(cols[0].name):
                    # Remember the id of a row that failed, so rows pointing at it don't add confusing extra errors.
                    failed_ids.setdefault(sheet_name, []).append(values[cols[0].name])
                if not row_errors:
                    parsed_rows.append({"row": n, "values": values})
            sheets[sheet_name] = parsed_rows
        for name in NOT_YET_SUPPORTED:
            ws = by_name.get(name.lower())
            if ws is not None:
                count = sum(1 for r in ws.iter_rows(min_row=2, values_only=True)
                            if r and any(_text(c) for c in r))
                if count:
                    not_imported[name] = count
    finally:
        wb.close()
    if not sheets and not errors:
        raise ImportProblem("None of the expected sheets (Providers, Courses, Campuses, CourseOfferings, "
                            "Students, Enrolments, UnitsOfCompetency, UnitResults) were found in that workbook.")
    return {"sheets": sheets, "errors": errors, "not_imported": not_imported, "failed_ids": failed_ids}


# --------------------------------------------------------------------------- comparing with the school's data

@dataclass
class Op:
    sheet: str
    row: int
    action: str                       # create | update | unchanged
    key: tuple
    fields: dict
    refs: dict = field(default_factory=dict)
    obj_id: int | None = None
    diff: dict = field(default_factory=dict)   # field -> (old, new), updates only
    label: str = ""                   # readable name for the preview, in the workbook's own spelling


@dataclass
class Plan:
    ops: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    skipped_archived: int = 0
    skipped_archived_results: int = 0
    held_back: dict = field(default_factory=dict)      # sheet -> rows left out because Unit results isn't switched on

    def counts(self):
        out = {}
        for sheet in ORDER:
            ops = [o for o in self.ops if o.sheet == sheet]
            if ops:
                out[sheet] = {a: sum(1 for o in ops if o.action == a) for a in ("create", "update", "unchanged")}
        return out


def _ci(text):
    return text.casefold()


def _iso(value):
    return value.isoformat() if isinstance(value, datetime.date) else value


def _compare(obj, fields):
    """Fields that would change. A blank in the workbook never overwrites an existing value."""
    diff = {}
    for name, new in fields.items():
        if new in ("", None):
            continue
        old = getattr(obj, name)
        if _iso(old) != _iso(new):
            diff[name] = (_iso(old), _iso(new))
    return diff


def _okey(o):
    """The natural key of a course offering (course code, provider, campus, day, session)."""
    return (_ci(o.course.code), _ci(o.provider.name), _ci(o.campus.name) if o.campus_id else "",
            o.schedule_day, o.session)


def build_plan(school, parsed):
    """Compare the cleaned workbook with the school's current data. Reads only."""
    plan = Plan()
    plan.errors.extend(parsed.get("errors", []))
    sheets = parsed["sheets"]
    err = lambda sheet, row, msg: plan.errors.append({"sheet": sheet, "row": row, "message": msg})  # noqa: E731
    failed = parsed.get("failed_ids", {})

    def failed_ref(target_sheet, wb_id):
        """True if that id belongs to a row already reported as invalid (so don't report it again)."""
        return wb_id in failed.get(target_sheet, [])

    prov_db = {_ci(p.name): p for p in Provider.objects.for_school(school)}
    course_db = {_ci(c.code): c for c in Course.objects.for_school(school)}
    campus_db = {(_ci(c.provider.name), _ci(c.name)): c
                 for c in Campus.objects.for_school(school).select_related("provider")}
    offer_db = {(_ci(o.course.code), _ci(o.provider.name), _ci(o.campus.name) if o.campus_id else "",
                 o.schedule_day, o.session): o
                for o in CourseOffering.objects.for_school(school).select_related("course", "provider", "campus")}
    student_db = {_ci(s.student_number): s for s in Student.objects.for_school(school)}
    enrol_db = {}
    for e in Enrolment.objects.for_school(school).select_related("student", "offering__course",
                                                                 "offering__provider", "offering__campus"):
        o = e.offering
        okey = (_ci(o.course.code), _ci(o.provider.name), _ci(o.campus.name) if o.campus_id else "",
                o.schedule_day, o.session)
        enrol_db[(_ci(e.student.student_number), okey, e.year_of_study)] = e

    archived_students = {_ci(n) for n in Student.everything.for_school(school).filter(archived_date__isnull=False)
                         .values_list("student_number", flat=True)}
    archived_enrols = set()
    for e in (Enrolment.everything.for_school(school).filter(archived_date__isnull=False)
              .select_related("student", "offering__course", "offering__provider", "offering__campus")):
        o = e.offering
        archived_enrols.add((_ci(e.student.student_number), (_ci(o.course.code), _ci(o.provider.name),
                             _ci(o.campus.name) if o.campus_id else "", o.schedule_day, o.session), e.year_of_study))

    results_on = "view_results" in set(school.enabled_features or [])
    unit_db = {(_okey(u.offering), _ci(u.unit_code)): u
               for u in Unit.objects.for_school(school).select_related("offering__course", "offering__provider",
                                                                       "offering__campus")}
    result_db = {}
    for res in (UnitResult.objects.for_school(school)
                .select_related("unit__offering__course", "unit__offering__provider", "unit__offering__campus",
                                "enrolment__student", "enrolment__offering__course", "enrolment__offering__provider",
                                "enrolment__offering__campus")):
        e = res.enrolment
        result_db[((_ci(e.student.student_number), _okey(e.offering), e.year_of_study),
                   (_okey(res.unit.offering), _ci(res.unit.unit_code)))] = res
    wb_unit, wb_enrol, archived_enrol_ids, name_by_skey = {}, {}, set(), {}

    seen = {}

    def add(sheet, row, key, fields, db, refs=None, label=""):
        if (sheet, key) in seen:
            err(sheet, row, f"is a duplicate of row {seen[(sheet, key)]}")
            return
        seen[(sheet, key)] = row
        existing = db.get(key)
        if existing is None:
            plan.ops.append(Op(sheet, row, "create", key, fields, refs or {}, label=label))
        else:
            diff = _compare(existing, fields)
            plan.ops.append(Op(sheet, row, "update" if diff else "unchanged", key, fields, refs or {},
                               existing.pk, diff, label))

    wb_prov, wb_course, wb_campus, wb_offer, wb_student = {}, {}, {}, {}, {}
    prov_name, student_name, offer_name = {}, {}, {}   # workbook id -> readable name, for preview labels

    for r in sheets.get("Providers", []):
        v = r["values"]
        key = _ci(v["name"])
        wb_prov[v["provider_id"]] = key
        prov_name[v["provider_id"]] = v["name"]
        add("Providers", r["row"], key, {"name": v["name"], "abbreviation": v["abbreviation"],
                                         "is_local": v["is_local"], "location": v["location"]}, prov_db,
            label=v["name"])
    for r in sheets.get("Courses", []):
        v = r["values"]
        key = _ci(v["course_id"])
        wb_course[v["course_id"]] = key
        add("Courses", r["row"], key, {"code": v["course_id"], "name": v["course_name"]}, course_db,
            label=f"{v['course_id']} - {v['course_name']}")
    for r in sheets.get("Campuses", []):
        v = r["values"]
        pkey = wb_prov.get(v["provider_id"])
        if pkey is None:
            if not failed_ref("Providers", v["provider_id"]):
                err("Campuses", r["row"], f"provider_id: '{v['provider_id']}' isn't in the Providers sheet")
            continue
        key = (pkey, _ci(v["name"]))
        wb_campus[v["campus_id"]] = key
        add("Campuses", r["row"], key, {"name": v["name"], "location": v["location"]}, campus_db,
            {"provider": pkey}, label=f"{prov_name.get(v['provider_id'], '')} - {v['name']}")
    for r in sheets.get("CourseOfferings", []):
        v = r["values"]
        ckey, pkey = wb_course.get(v["course_id"]), wb_prov.get(v["provider_id"])
        if ckey is None and not failed_ref("Courses", v["course_id"]):
            err("CourseOfferings", r["row"], f"course_id: '{v['course_id']}' isn't in the Courses sheet")
        if pkey is None and not failed_ref("Providers", v["provider_id"]):
            err("CourseOfferings", r["row"], f"provider_id: '{v['provider_id']}' isn't in the Providers sheet")
        campus_key = None
        if v["campus_id"]:
            campus_key = wb_campus.get(v["campus_id"])
            if campus_key is None:
                if not failed_ref("Campuses", v["campus_id"]):
                    err("CourseOfferings", r["row"], f"campus_id: '{v['campus_id']}' isn't in the Campuses sheet")
            elif campus_key[0] != pkey:
                err("CourseOfferings", r["row"], "campus_id: that campus belongs to a different provider")
        if ckey is None or pkey is None or (v["campus_id"] and campus_key is None):
            continue
        key = (ckey, pkey, campus_key[1] if campus_key else "", v["schedule_day"], v["session"])
        wb_offer[v["offering_id"]] = key
        offer_name[v["offering_id"]] = (f"{v['course_id']} @ {prov_name.get(v['provider_id'], '')}"
                                        + (f" ({' '.join(b for b in (v['schedule_day'], v['session']) if b)})"
                                           if (v["schedule_day"] or v["session"]) else ""))
        add("CourseOfferings", r["row"], key,
            {"schedule_day": v["schedule_day"], "session": v["session"],
             "ve_classification": v["ve_classification"], "scored_sequence": v["scored_sequence"]},
            offer_db, {"course": ckey, "provider": pkey, "campus": campus_key},
            label=" ".join(p for p in (v["course_id"] + " @", prov_name.get(v["provider_id"], ""),
                                        "(" + " ".join(b for b in (v["schedule_day"], v["session"]) if b) + ")"
                                        if (v["schedule_day"] or v["session"]) else "") if p))
    if not results_on:
        for name in RESULTS_SHEETS:
            if sheets.get(name):
                plan.held_back[name] = len(sheets[name])
    for r in (sheets.get("UnitsOfCompetency", []) if results_on else []):
        v = r["values"]
        okey = wb_offer.get(v["offering_id"])
        if okey is None:
            if not failed_ref("CourseOfferings", v["offering_id"]):
                err("UnitsOfCompetency", r["row"], f"offering_id: '{v['offering_id']}' isn't in the CourseOfferings sheet")
            continue
        key = (okey, _ci(v["unit_code"]))
        wb_unit[v["uoc_id"]] = key
        add("UnitsOfCompetency", r["row"], key,
            {"unit_code": v["unit_code"], "unit_name": v["unit_name"], "display_order": v["display_order"],
             "unit_type": v["unit_type"], "nominal_hours": v["nominal_hours"]}, unit_db, {"offering": okey},
            label=f"{v['unit_code']} {v['unit_name']} ({offer_name.get(v['offering_id'], '')})")
    for r in sheets.get("Students", []):
        v = r["values"]
        key = _ci(v["student_id"])
        if key in archived_students and key not in student_db:
            err("Students", r["row"], f"student_id: '{v['student_id']}' is an archived student. Restore them from "
                f"the Archive page first, or leave them out of the workbook.")
            failed.setdefault("Students", []).append(v["student_id"])
            continue
        wb_student[v["student_id"]] = key
        student_name[v["student_id"]] = f"{v['surname']}, {v['first_name']}"
        name_by_skey[key] = student_name[v["student_id"]]
        add("Students", r["row"], key,
            {"student_number": v["student_id"], "surname": v["surname"], "first_name": v["first_name"],
             "year_level": v["year_level"], "guardian_email": v["guardian_email"],
             "student_email": v["student_email"], "usi": v["usi"]}, student_db,
            label=f"{v['surname']}, {v['first_name']} ({v['student_id']})")
    for r in sheets.get("Enrolments", []):
        v = r["values"]
        if v["archived_date"]:
            plan.skipped_archived += 1
            if v["enrolment_id"]:
                archived_enrol_ids.add(v["enrolment_id"])
            continue
        skey, okey = wb_student.get(v["student_id"]), wb_offer.get(v["offering_id"])
        if skey is None and not failed_ref("Students", v["student_id"]):
            err("Enrolments", r["row"], f"student_id: '{v['student_id']}' isn't in the Students sheet")
        if okey is None and not failed_ref("CourseOfferings", v["offering_id"]):
            err("Enrolments", r["row"], f"offering_id: '{v['offering_id']}' isn't in the CourseOfferings sheet")
        if skey is None or okey is None:
            continue
        status = v["status"] or "Active"
        key = (skey, okey, v["year_of_study"])
        if key in archived_enrols and key not in enrol_db:        # already rolled over: don't bring it back
            plan.skipped_archived += 1
            if v["enrolment_id"]:
                archived_enrol_ids.add(v["enrolment_id"])
            continue
        if v["enrolment_id"]:
            wb_enrol[v["enrolment_id"]] = key
        add("Enrolments", r["row"], key,
            {"year_of_study": v["year_of_study"], "status": status, "vass_confirmed": v["vass_confirmed"],
             "scored": v["scored"], "consent_form_date": v["consent_form_date"],
             "assessment_plan_date": v["assessment_plan_date"], "vass_entered_date": v["vass_entered_date"], "withdrawn_date": v["withdrawn_date"], "withdrawal_reason": v["withdrawal_reason"]},
            enrol_db, {"student": skey, "offering": okey},
            label=f"{student_name.get(v['student_id'], v['student_id'])} - {offer_name.get(v['offering_id'], '')}"
                  f" ({v['year_of_study']})")
    for r in (sheets.get("UnitResults", []) if results_on else []):
        v = r["values"]
        if v["enrolment_id"] in archived_enrol_ids:
            plan.skipped_archived_results += 1
            continue
        ekey, ukey = wb_enrol.get(v["enrolment_id"]), wb_unit.get(v["uoc_id"])
        if ekey is None and not failed_ref("Enrolments", v["enrolment_id"]):
            err("UnitResults", r["row"], f"enrolment_id: '{v['enrolment_id']}' isn't in the Enrolments sheet")
        if ukey is None and not failed_ref("UnitsOfCompetency", v["uoc_id"]):
            err("UnitResults", r["row"], f"uoc_id: '{v['uoc_id']}' isn't in the UnitsOfCompetency sheet")
        if ekey is None or ukey is None:
            continue
        if ekey[1] != ukey[0]:
            err("UnitResults", r["row"], "uoc_id: that unit belongs to a different course offering than the enrolment")
            continue
        key = (ekey, ukey)
        fields = {"result_code": v["result_code"], "date_entered": v["date_entered"], "source": v["source"]}
        existing = result_db.get(key)
        if existing is not None and existing.vass_confirmed and v["result_code"] and v["result_code"] != existing.result_code:
            fields["vass_confirmed"] = False                 # a changed result has to be entered in VASS again
        add("UnitResults", r["row"], key, fields, result_db, {"enrolment": ekey, "unit": ukey},
            label=f"{name_by_skey.get(ekey[0], ekey[0])} - {ukey[1].upper()}")
    return plan


# --------------------------------------------------------------------------- applying and undoing

MODELS = {"Providers": Provider, "Courses": Course, "Campuses": Campus, "CourseOfferings": CourseOffering,
          "UnitsOfCompetency": Unit, "Students": Student, "Enrolments": Enrolment, "UnitResults": UnitResult}


DATE_FIELDS = ("withdrawn_date", "date_entered", "vass_entered_date")


def _model_values(op):
    """Field values to write: blanks removed (a blank never overwrites), bool None removed."""
    out = {}
    for name, value in op.fields.items():
        if value in ("", None):
            continue
        out[name] = datetime.date.fromisoformat(value) if name in DATE_FIELDS else value
    return out


@transaction.atomic
def apply_plan(school, user, batch, plan):
    """Write the plan. Caller must have checked there are no errors. Records every change for undo."""
    from .models import units_not_tracked
    with units_not_tracked():
        return _apply_plan(school, user, batch, plan)


def _apply_plan(school, user, batch, plan):
    assert not plan.errors
    maps = {}

    # Existing objects by natural key (same keys build_plan used), so references resolve.
    def okey(o):
        return (_ci(o.course.code), _ci(o.provider.name), _ci(o.campus.name) if o.campus_id else "",
                o.schedule_day, o.session)
    maps["Providers"] = {_ci(p.name): p for p in Provider.objects.for_school(school)}
    maps["Courses"] = {_ci(c.code): c for c in Course.objects.for_school(school)}
    maps["Campuses"] = {(_ci(c.provider.name), _ci(c.name)): c
                        for c in Campus.objects.for_school(school).select_related("provider")}
    maps["CourseOfferings"] = {okey(o): o for o in CourseOffering.objects.for_school(school)
                               .select_related("course", "provider", "campus")}
    maps["Students"] = {_ci(s.student_number): s for s in Student.objects.for_school(school)}
    maps["UnitsOfCompetency"] = {(okey(u.offering), _ci(u.unit_code)): u
                                 for u in Unit.objects.for_school(school)
                                 .select_related("offering__course", "offering__provider", "offering__campus")}
    maps["Enrolments"] = {(_ci(e.student.student_number), okey(e.offering), e.year_of_study): e
                          for e in Enrolment.objects.for_school(school)
                          .select_related("student", "offering__course", "offering__provider", "offering__campus")}

    changes = []
    for sheet in ORDER:
        model = MODELS[sheet]
        for op in (o for o in plan.ops if o.sheet == sheet):
            if op.action == "unchanged":
                continue
            values = _model_values(op)
            if op.action == "update":
                obj = model.objects.for_school(school).get(pk=op.obj_id)
                before = {f: _iso(getattr(obj, f)) for f in op.diff}
                for f in op.diff:
                    setattr(obj, f, values[f])
                obj.save(update_fields=list(op.diff))
                changes.append(ImportChange(school=school, batch=batch, model=model.__name__, object_id=obj.pk,
                                            action="updated", previous=before,
                                            after={f: _iso(values[f]) for f in op.diff}))
            else:
                refs = op.refs
                if sheet == "Campuses":
                    values["provider"] = maps["Providers"][refs["provider"]]
                elif sheet == "CourseOfferings":
                    values["course"] = maps["Courses"][refs["course"]]
                    values["provider"] = maps["Providers"][refs["provider"]]
                    values["campus"] = maps["Campuses"][refs["campus"]] if refs["campus"] else None
                elif sheet == "UnitsOfCompetency":
                    values["offering"] = maps["CourseOfferings"][refs["offering"]]
                elif sheet == "Enrolments":
                    values["student"] = maps["Students"][refs["student"]]
                    values["offering"] = maps["CourseOfferings"][refs["offering"]]
                elif sheet == "UnitResults":
                    values["enrolment"] = maps["Enrolments"][refs["enrolment"]]
                    values["unit"] = maps["UnitsOfCompetency"][refs["unit"]]
                obj = model.objects.create(school=school, **values)
                if sheet in maps:
                    maps[sheet][op.key] = obj
                changes.append(ImportChange(school=school, batch=batch, model=model.__name__, object_id=obj.pk,
                                            action="created"))
    ImportChange.objects.bulk_create(changes)
    counts = plan.counts()
    batch.status = ImportBatch.APPLIED
    batch.applied_at = timezone.now()
    batch.parsed = {}
    batch.summary = {"counts": counts, "skipped_archived": plan.skipped_archived,
                     "not_imported": batch.summary.get("not_imported", {})}
    batch.save()
    total_new = sum(c["create"] for c in counts.values())
    total_upd = sum(c["update"] for c in counts.values())
    AuditLog.objects.create(user=user, school=school, action="import", model="import", object_id=str(batch.pk),
                            summary=f"Imported {batch.filename}: {total_new} added, {total_upd} updated"[:300])
    return counts


DEPENDENTS = {   # creating-model -> [(dependent model, field)] : rows that would be lost with it
    "Provider": [(Campus, "provider"), (CourseOffering, "provider")],
    "Course": [(CourseOffering, "course")],
    "Campus": [(CourseOffering, "campus")],
    "CourseOffering": [(Enrolment, "offering"), (Unit, "offering")],
    "Student": [(Enrolment, "student")],
    "Enrolment": [(UnitResult, "enrolment")],
    "Unit": [(UnitResult, "unit")],
}
UNDO_ORDER = ["UnitResult", "Unit", "Enrolment", "CourseOffering", "Campus", "Student", "Course", "Provider"]
ALL_MODELS = {m.__name__: m for m in MODELS.values()}


class UndoBlocked(Exception):
    pass


@transaction.atomic
def undo_batch(school, user, batch):
    from .models import units_not_tracked
    with units_not_tracked():
        return _undo_batch(school, user, batch)


def _undo_batch(school, user, batch):
    """Reverse an applied import. Only the school's latest applied import can be undone, and only if nothing
    added since depends on what it created. Fields edited since the import are left as they are."""
    latest = ImportBatch.objects.for_school(school).filter(status=ImportBatch.APPLIED).order_by("-applied_at").first()
    if batch.status != ImportBatch.APPLIED or latest is None or latest.pk != batch.pk:
        raise UndoBlocked("Only the most recent import can be undone.")
    changes = list(batch.changes.all())
    created = {}
    for c in changes:
        if c.action == "created":
            created.setdefault(c.model, set()).add(c.object_id)
    for model_name, ids in created.items():
        for dep_model, fk in DEPENDENTS.get(model_name, []):
            mine = created.get(dep_model.__name__, set())
            blocked = dep_model.objects.for_school(school).filter(**{f"{fk}__in": ids}).exclude(pk__in=mine)
            if blocked.exists():
                raise UndoBlocked(
                    f"Can't undo: {blocked.count()} {dep_model._meta.verbose_name_plural} added or changed after "
                    f"the import still depend on records this import created. Remove or move those first.")
    left_alone = 0
    for c in changes:
        if c.action != "updated":
            continue
        obj = ALL_MODELS[c.model].objects.for_school(school).filter(pk=c.object_id).first()
        if obj is None:
            continue
        restore = []
        for f, old in c.previous.items():
            current = _iso(getattr(obj, f))
            if current == c.after.get(f):
                setattr(obj, f, datetime.date.fromisoformat(old) if (old and f in DATE_FIELDS) else old)
                restore.append(f)
            else:
                left_alone += 1
        if restore:
            obj.save(update_fields=restore)
    removed = 0
    for model_name in UNDO_ORDER:
        ids = created.get(model_name)
        if ids:
            removed += ALL_MODELS[model_name].objects.for_school(school).filter(pk__in=ids).delete()[0]
    batch.status = ImportBatch.UNDONE
    batch.undone_at = timezone.now()
    batch.save(update_fields=["status", "undone_at"])
    AuditLog.objects.create(user=user, school=school, action="undo import", model="import",
                            object_id=str(batch.pk), summary=f"Undid import of {batch.filename}"[:300])
    return {"removed": removed, "left_alone": left_alone}


# --------------------------------------------------------------------------- views' helpers

def preview_for_display(plan):
    """Counts plus a short list of examples, for the preview page."""
    samples = {"create": [], "update": []}
    for op in plan.ops:
        if op.action in samples and len(samples[op.action]) < SAMPLE_LIMIT:
            samples[op.action].append({"sheet": LABELS[op.sheet], "label": op.label, "row": op.row,
                                       "diff": [(f, old, new) for f, (old, new) in op.diff.items()]})
    return {"counts": [(LABELS[s], c) for s, c in plan.counts().items()], "samples": samples,
            "errors": plan.errors[:ERROR_LIMIT], "error_total": len(plan.errors),
            "skipped_archived": plan.skipped_archived,
            "skipped_archived_results": plan.skipped_archived_results,
            "held_back": [(LABELS[k], n) for k, n in plan.held_back.items()]}
