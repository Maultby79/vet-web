"""Reading provider results PDFs. Three layouts are supported (iVET 'Student Progress', The Gordon 'VETDSS Term
Progress Report', Integrity 'Assessment Progress Report'). Each parser returns a ParsedReport: the course code and one
row per student x unit, in the provider's own words ("native codes"). Nothing here decides what a native code MEANS:
that is looked up in the school's Provider Code Mappings (config, never code). A PDF that isn't one of these shapes is
refused rather than guessed at.

The PDF is read in memory and thrown away; only the rows read from it are kept, until the import is confirmed."""
import io
import re
from dataclasses import dataclass, field
from typing import List, Optional

MAX_BYTES = 6 * 1024 * 1024
MAX_PAGES = 60


class UnrecognisedFormat(Exception):
    """The PDF isn't (or can't be read as) the layout that was chosen."""


@dataclass
class ParsedRow:
    student_id: Optional[str]    # the Gordon gives an ID; the others are matched by name
    student_name: str
    unit_code: str
    native_code: str


@dataclass
class ParsedReport:
    provider_hint: str
    course_code: str
    rows: List[ParsedRow] = field(default_factory=list)


def pdf_text(data):
    """All the text in a PDF given as bytes. Refuses things that aren't PDFs, are huge, or can't be read."""
    if len(data) > MAX_BYTES:
        raise UnrecognisedFormat("That file is much larger than a results report.")
    if not data.startswith(b"%PDF-"):
        raise UnrecognisedFormat("That isn't a PDF file.")
    import pdfplumber
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise UnrecognisedFormat("That PDF has far more pages than a results report.")
            return "\n".join(page.extract_text() or "" for page in pdf.pages)
    except UnrecognisedFormat:
        raise
    except Exception as exc:                       # damaged, encrypted, or not really a PDF
        raise UnrecognisedFormat("That PDF couldn't be read (it may be damaged or password protected).") from exc


# --------------------------------------------------------------------- iVET

_IVET_CODES = {"C", "NYC", "NYS", "IP", "CT", "CTP", "NA", "W", "WNA", "RPL"}


def _undouble(token):
    """'SSttuu' -> 'Stu' if every character is doubled; None if it isn't (iVET's bold header row comes out that way)."""
    if len(token) % 2 != 0 or not token:
        return None
    chars = []
    for i in range(0, len(token), 2):
        if token[i] != token[i + 1]:
            return None
        chars.append(token[i])
    return "".join(chars)


def parse_ivet(text):
    course_match = re.search(r"Course:\s*([A-Z0-9]+)\s*-", text)
    if "STUDENT PROGRESS" not in text or not course_match:
        raise UnrecognisedFormat("That doesn't look like an iVET 'Student Progress' report.")
    report = ParsedReport("iVET", course_match.group(1))
    unit_codes = []
    for line in text.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        decoded = [_undouble(t) for t in tokens]
        if all(d is not None for d in decoded):
            if decoded == ["Student", "Status"]:
                continue
            if all(re.match(r"^[A-Z0-9]{4,}$", d) for d in decoded):
                unit_codes = decoded
            continue
        if not unit_codes:
            continue
        k = len(unit_codes)
        if len(tokens) > k and all(t in _IVET_CODES for t in tokens[-k:]):
            name = " ".join(tokens[:-k])
            for unit_code, native in zip(unit_codes, tokens[-k:]):
                report.rows.append(ParsedRow(None, name, unit_code, native))
    return report


# ------------------------------------------------------------- The Gordon

_GORDON_STATUS = {"Passed", "Exempt", "Credited", "Enrolled", "Failed", "Withdrawn"}
_GORDON_ASSESSMENT = {"CM", "CT", "RPL", "NYC", "Z", "W", "WN"}
_UNIT_CODE_RE = re.compile(r"^[A-Z]{2,8}\d{3,5}$")


def parse_gordon(text):
    if "VETDSS TERM PROGRESS" not in text.upper():
        raise UnrecognisedFormat("That doesn't look like a Gordon 'VETDSS Term Progress Report'. (The Gordon's other "
                                 "style, 'Student Results Report', isn't supported.)")
    sid = re.search(r"STUDENT ID\s+(\S+)", text)
    name = re.search(r"STUDENT NAME\s+([^\n]+)", text)
    course = re.search(r"COURSE\s+([^\n]+)", text)
    if not (sid and name and course):
        raise UnrecognisedFormat("Missing the student ID, student name or course.")
    student_id, student_name = sid.group(1).strip(), name.group(1).strip()
    course_code = course.group(1).split("-")[0].strip()
    table = re.search(r"Code Unit Status Assessment\n(.+?)\nStatus Assessment Outcome", text, re.S)
    if not table:
        raise UnrecognisedFormat("Couldn't find the Code / Unit / Status / Assessment table.")
    tokens = table.group(1).replace("\n", " ").split()
    positions = [i for i, t in enumerate(tokens) if _UNIT_CODE_RE.match(t)]
    report = ParsedReport("The Gordon", course_code)
    for idx, pos in enumerate(positions):
        end = positions[idx + 1] if idx + 1 < len(positions) else len(tokens)
        span = tokens[pos + 1:end]
        if not span:
            continue
        # a wrapped unit name's overflow can land after Status/Assessment, so scan for the first status word
        status, assessment = None, ""
        for i, tok in enumerate(span):
            if tok in _GORDON_STATUS:
                status = tok
                if i + 1 < len(span) and span[i + 1] in _GORDON_ASSESSMENT:
                    assessment = span[i + 1]
                break
        if status in ("Passed", "Failed") and assessment:
            native = f"{status}+{assessment}"
        elif status is not None:
            native = status
        else:
            native = " ".join(span[-3:])
        report.rows.append(ParsedRow(student_id, student_name, tokens[pos], native))
    return report


# -------------------------------------------------------------- Integrity

_DATE_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")


def parse_integrity(text):
    if "Assessment Progress Report" not in text:
        raise UnrecognisedFormat("That doesn't look like an Integrity 'Assessment Progress Report'.")
    name = re.search(r"Student Name:\s*([^\n]+)", text)
    qual = re.search(r"Qualification:\s*([A-Z0-9]+)\s*-", text)
    if not (name and qual):
        raise UnrecognisedFormat("Missing the student name or qualification.")
    table = re.search(r"Unit Code Unit Name Status Delivery Date Sign Off Date\s*Hours\n?(.+?)\nUnit Status Legend",
                      text, re.S)
    if not table:
        raise UnrecognisedFormat("Couldn't find the units table.")
    tokens = table.group(1).replace("\n", " ").split()
    positions = [i for i, t in enumerate(tokens) if re.match(r"^[A-Z]{2,8}\d{2,5}$", t)]
    report = ParsedReport("Integrity", qual.group(1).strip())
    for idx, pos in enumerate(positions):
        end = positions[idx + 1] if idx + 1 < len(positions) else len(tokens)
        span = tokens[pos + 1:end]
        dates = [i for i, t in enumerate(span) if _DATE_RE.match(t)]
        if not dates:
            native = " ".join(span[-3:]) if span else ""
        else:
            at = dates[0] - 1
            native = span[at] if 0 <= at < len(span) else ""
        report.rows.append(ParsedRow(None, name.group(1).strip(), tokens[pos], native))
    return report


FORMATS = {"iVET": ("iVET - Student Progress", parse_ivet),
           "The Gordon": ("The Gordon - VETDSS Term Progress Report", parse_gordon),
           "Integrity": ("Integrity - Assessment Progress Report", parse_integrity)}


def read_report(fmt, data):
    if fmt not in FORMATS:
        raise UnrecognisedFormat("Choose which kind of report this is.")
    return FORMATS[fmt][1](pdf_text(data))
