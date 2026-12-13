"""Upload a student list from any school system (an Excel or CSV export), or from our plain template.

The school's export columns are never the same twice, so instead of a reader per system:
  1. the file is read and the columns are GUESSED from their headings (student number, surname, first name, year, emails);
  2. the school confirms or corrects the guess with dropdowns, and the choice is remembered for next time;
  3. the rows are cleaned with the same rules as the workbook import and handed to the SAME preview, confirm and undo,
     so everything is checked before anything is saved, nothing is ever deleted, and a blank never overwrites a value.
Whole-school exports include years 7-9: those students are skipped (and counted), not treated as errors.
Students are matched by student number."""
import csv
import io
import re

from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from . import importer
from .models import ImportBatch
from .views import needs

FIELDS = [   # (field, label, required)
    ("student_id", "Student number", True), ("surname", "Surname", True), ("first_name", "First name", True),
    ("year_level", "Year level", True), ("guardian_email", "Parent or guardian email", False),
    ("student_email", "Student email", False)]
LABELS = {f: label for f, label, _r in FIELDS}
# Invented people, only ever used to show what a list looks like. Never written to the Students sheet.
EXAMPLE_ROWS = [
    ["1001", "Sample", "Alex", "Year 11", "parent.sample@example.com", ""],
    ["1002", "Example", "Sam", "12", "", "sam.example@example.com"],
    ["1003", "Demo", "Jordan", "10", "carer.demo@example.com", ""],
]
SYNONYMS = {
    "student_id": ["studentnumber", "studentno", "studentid", "studentcode", "studid", "studno", "idnumber", "id",
                   "studentnum", "vassnumber", "vassid", "code"],
    "surname": ["surname", "lastname", "familyname", "lname", "studentsurname", "studentlastname"],
    "first_name": ["firstname", "givenname", "givennames", "fname", "firstnames", "studentfirstname", "forename"],
    "year_level": ["yearlevel", "year", "yr", "yearlvl", "grade", "currentyear", "currentyearlevel", "yrlevel", "ylevel",
                   "schoolyear", "cohort"],
    "guardian_email": ["guardianemail", "parentemail", "parentguardianemail", "carer1email", "carer1emailaddress",
                       "parent1email", "contactemail", "guardian1email", "careremail", "parentemailaddress"],
    "student_email": ["studentemail", "email", "emailaddress", "schoolemail", "studentemailaddress",
                      "studentschoolemail"],
}
MAX_HEADER_SEARCH = 10


class UploadProblem(Exception):
    """The file itself is unusable. The message is safe to show."""


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _is_usi_header(heading):
    n = _norm(heading)
    return n == "usi" or "uniquestudentidentifier" in n


def read_table(filename, data):
    """Return {"headers": [...], "rows": [[...]...], "header_row": n} from an .xlsx or .csv file."""
    name = (filename or "").lower()
    if len(data) > importer.MAX_BYTES:
        raise UploadProblem("That file is larger than 5 MB, which is more than a normal student list. "
                            "Check you chose the right file.")
    if name.endswith(".xlsx"):
        importer._check_zip(data)
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise UploadProblem("That workbook couldn't be opened. It may be damaged or password protected.")
        try:
            sheets = {ws.title.lower(): ws for ws in wb.worksheets}
            ws = sheets.get("students") or wb.worksheets[0]
            grid = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    elif name.endswith(".csv") or name.endswith(".txt"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        grid = [list(r) for r in csv.reader(io.StringIO(text), dialect)]
    else:
        raise UploadProblem("Please upload an Excel file (.xlsx) or a CSV file (.csv).")
    header_at = next((i for i, r in enumerate(grid[:MAX_HEADER_SEARCH])
                      if sum(1 for c in r if importer._text(c)) >= 2), None)
    if header_at is None:
        raise UploadProblem("I couldn't find a row of column headings in that file.")
    headers = [importer._text(c) for c in grid[header_at]]
    width = len(headers)
    rows = [[importer._text(c) for c in (r + [None] * width)[:width]] for r in grid[header_at + 1:]]
    # This system holds no Unique Student Identifiers. A USI column in the school's own list is dropped here, before
    # anything is stored, so it is never even kept for the preview.
    keep = [i for i, h in enumerate(headers) if not _is_usi_header(h)]
    if len(keep) != len(headers):
        headers = [headers[i] for i in keep]
        rows = [[r[i] for i in keep] for r in rows]
    rows = [(header_at + 2 + i, r) for i, r in enumerate(rows)]            # (row number as the school sees it, cells)
    rows = [(n, r) for n, r in rows if any(r)]
    if len(rows) > importer.MAX_ROWS:
        raise UploadProblem(f"That list has more than {importer.MAX_ROWS} rows.")
    if not rows:
        raise UploadProblem("There are no student rows under the headings.")
    return {"headers": headers, "rows": rows, "header_row": header_at + 1}


def guess_mapping(headers, remembered=None):
    """{field: column index or None}. A remembered choice (field -> heading text) wins when that heading is still there."""
    by_norm = {}
    for i, h in enumerate(headers):
        by_norm.setdefault(_norm(h), i)
    out, used = {}, set()
    for field, _label, _req in FIELDS:
        idx = None
        want = _norm((remembered or {}).get(field, ""))
        if want and want in by_norm and by_norm[want] not in used:
            idx = by_norm[want]
        out[field] = idx
        if idx is not None:
            used.add(idx)
    for field, _label, _req in FIELDS:
        if out[field] is not None:
            continue
        for syn in SYNONYMS[field]:
            i = by_norm.get(syn)
            if i is not None and i not in used:
                out[field] = i
                used.add(i)
                break
    if out["guardian_email"] is None or out["student_email"] is None:        # headings like "Parent 2 Email"
        for i, h in enumerate(headers):
            n = _norm(h)
            if i in used or "email" not in n:
                continue
            if out["guardian_email"] is None and any(w in n for w in ("parent", "guardian", "carer")):
                out["guardian_email"] = i
                used.add(i)
            elif out["student_email"] is None and "student" in n:
                out["student_email"] = i
                used.add(i)
    return out


def _year(text):
    """('11', None) | (None, 'skip') for a year outside 10-12 | (None, 'error text')."""
    t = re.sub(r"^(year|yr|y)\s*", "", text.strip(), flags=re.I)
    m = re.match(r"^(\d{1,2})\b", t)
    if not m:
        return None, f"'{text}' isn't a year level I can read (use 10, 11 or 12)"
    n = int(m.group(1))
    return (str(n), None) if 10 <= n <= 12 else (None, "skip")


def build_parsed(table, mapping):
    """Clean the rows with the workbook importer's own rules. Returns the same structure parse_workbook returns."""
    spec = {c.name: c for c in importer.SPECS["Students"][1]}
    rows, errors, skipped = [], [], 0
    for n, cells in table["rows"]:
        raw = {f: (cells[i] if i is not None and i < len(cells) else "") for f, i in mapping.items()}
        year, why = _year(raw["year_level"]) if raw["year_level"] else (None, None)
        if why == "skip":
            skipped += 1
            continue
        values, bad = {}, []
        for field, _label, _req in FIELDS:
            text = raw.get(field, "")
            if field == "year_level" and year:
                text = year
            if field == "year_level" and why:
                bad.append(f"{LABELS['year_level']}: {why}")
                values[field] = ""
                continue
            value, err = importer._clean(text, spec[field])
            if err:
                bad.append(f"{LABELS[field]}: {err}")
            elif spec[field].required and value in ("", None):
                bad.append(f"{LABELS[field]}: is required")
            values[field] = value
        for message in bad:
            errors.append({"sheet": "Students", "row": n, "message": message})
        if not bad:
            rows.append({"row": n, "values": values})
    return {"sheets": {"Students": rows}, "errors": errors, "not_imported": (
        {"Students in years other than 10 to 12": skipped} if skipped else {}), "failed_ids": {}}


def remembered_mapping(school):
    last = (ImportBatch.objects.for_school(school).filter(summary__has_key="student_mapping").order_by("-id").first())
    return last.summary.get("student_mapping") if last else None


@needs("import_data")
def upload(request):
    school = request.user.school
    if request.method == "POST":
        up = request.FILES.get("students")
        if up is None:
            messages_error(request, "Choose a file to upload.")
            return redirect("student_upload")
        try:
            table = read_table(up.name, up.read())
        except (UploadProblem, importer.ImportProblem) as exc:
            messages_error(request, str(exc))
            return redirect("student_upload")
        ImportBatch.objects.for_school(school).filter(status=ImportBatch.PREVIEW).update(
            status=ImportBatch.CANCELLED, parsed={})
        batch = ImportBatch.objects.create(
            school=school, user=request.user, filename=up.name[:200], summary={"kind": "students"},
            parsed={"pending_mapping": True, "sheets": {}, "errors": [], "not_imported": {}, "failed_ids": {},
                    "table": table})
        return redirect("student_columns", batch_id=batch.pk)
    return render(request, "core/student_upload.html", {
        "example_headers": [label for _f, label, _r in FIELDS], "example_rows": EXAMPLE_ROWS})


def messages_error(request, text):
    from django.contrib import messages
    messages.error(request, text)


@needs("import_data")
def columns(request, batch_id):
    school = request.user.school
    batch = get_object_or_404(ImportBatch.objects.for_school(school), pk=batch_id)
    table = batch.parsed.get("table") if batch.status == ImportBatch.PREVIEW else None
    if not table or not batch.parsed.get("pending_mapping"):
        messages_error(request, "That upload is no longer waiting. Upload the list again.")
        return redirect("student_upload")
    headers = table["headers"]
    mapping = guess_mapping(headers, remembered_mapping(school))
    problems = []
    if request.method == "POST":
        chosen = {}
        for field, _label, _req in FIELDS:
            raw = request.POST.get(f"col_{field}", "")
            chosen[field] = int(raw) if raw.isdigit() and int(raw) < len(headers) else None
        mapping = chosen
        picked = [i for i in chosen.values() if i is not None]
        for field, label, req in FIELDS:
            if req and chosen[field] is None:
                problems.append(f"Choose which column holds the {label.lower()}.")
        if len(picked) != len(set(picked)):
            problems.append("Each column can only be used once.")
        if not problems:
            parsed = build_parsed({"rows": [tuple(r) for r in table["rows"]]}, chosen)
            batch.parsed = parsed
            batch.summary = {**batch.summary, "not_imported": parsed["not_imported"],
                             "student_mapping": {f: headers[i] for f, i in chosen.items() if i is not None}}
            batch.save(update_fields=["parsed", "summary"])
            return redirect("import_preview", batch_id=batch.pk)
    sample = [r for _n, r in table["rows"][:3]]
    return render(request, "core/student_columns.html", {
        "batch": batch, "problems": problems, "n_rows": len(table["rows"]),
        "fields": [{"field": f, "label": label, "required": req, "chosen": mapping.get(f)} for f, label, req in FIELDS],
        "headers": list(enumerate(headers)), "sample": sample})


@needs("import_data")
def template(request):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Students"
    ws.append([label for _f, label, _r in FIELDS])
    notes = wb.create_sheet("How to fill in")
    for line in ["One row per student, under the headings on the Students sheet. Delete nothing from row 1.",
                 "Student number, surname, first name and year level are needed. The rest are optional.",
                 "Year level: 10, 11 or 12 (\"Year 11\" is fine). Students in other years are skipped.",
                 "Emails are optional; leave them blank if you don't have them.",
                 "You don't have to use this template: any list with similar headings works, and you can match the columns "
                 "yourself after you upload it."]:
        notes.append([line])
    notes.append([])
    notes.append(["Look at the Example sheet to see what a finished list looks like. The people on it are made up, "
                  "and nothing on the Example sheet is uploaded."])
    notes.column_dimensions["A"].width = 110
    ex = wb.create_sheet("Example")
    ex.append([label for _f, label, _r in FIELDS])
    for row in EXAMPLE_ROWS:
        ex.append(row)
    for i in range(1, 8):
        ex.column_dimensions[chr(64 + i)].width = 26
    for i in range(1, 8):
        ws.column_dimensions[chr(64 + i)].width = 24
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="Student list template.xlsx"'
    return resp
