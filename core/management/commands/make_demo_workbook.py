"""Write a SYNTHETIC workbook in the desktop app's layout, for trying the importer. Invented people only."""
import random

from django.core.management.base import BaseCommand
from openpyxl import Workbook

SURNAMES = ["Nguyen", "Smith", "Patel", "Brown", "Wilson", "Kaur", "Taylor", "Jones", "Lee", "Martin",
            "Anderson", "White", "Harris", "Clarke", "Walker", "Young", "King", "Wright", "Scott", "Green"]
FIRST = ["Alex", "Sam", "Jordan", "Casey", "Riley", "Morgan", "Taylor", "Jamie", "Charlie", "Drew"]


def build(path, students=40, seed=1):
    rnd = random.Random(seed)
    wb = Workbook()
    wb.remove(wb.active)

    def sheet(name, header, rows):
        ws = wb.create_sheet(name)
        ws.append(header)
        for r in rows:
            ws.append(r)

    providers = [("PRV001", "Demo Trade Training Centre", "DTTC", False, "Demo City"),
                 ("PRV002", "Demo Community College", "DCC", False, "Demo Town"),
                 ("PRV003", "Demo College (on site)", "ONSITE", True, "")]
    sheet("Providers", ["provider_id", "name", "abbreviation", "is_local", "location"], providers)
    courses = [("AAA20120", "Certificate II in Demo Building"), ("BBB20220", "Certificate II in Demo Hospitality"),
               ("CCC30320", "Certificate III in Demo Electrotechnology")]
    sheet("Courses", ["course_id", "course_name"], courses)
    sheet("Campuses", ["campus_id", "provider_id", "name", "location"],
          [("CAM001", "PRV001", "North Campus", "Demo City North"), ("CAM002", "PRV001", "South Campus", "Demo City South")])
    offerings = [("OFF001", "AAA20120", "PRV001", "CAM001", "Tuesday", "AM", "VE2", False),
                 ("OFF002", "AAA20120", "PRV001", "CAM002", "Thursday", "PM", "VE2", False),
                 ("OFF003", "BBB20220", "PRV002", "", "Wednesday", "AM", "VE2", True),
                 ("OFF004", "CCC30320", "PRV003", "", "Timetable", "", "VE3", False)]
    sheet("CourseOfferings", ["offering_id", "course_id", "provider_id", "campus_id", "schedule_day", "session",
                              "ve_classification", "scored_sequence"], offerings)
    studs, enrols = [], []
    for i in range(1, students + 1):
        sid = f"D{1000 + i}"
        sur, first = rnd.choice(SURNAMES), rnd.choice(FIRST)
        studs.append((sid, sur, first, rnd.choice(["10", "11", "12"]),
                      f"parent.{sur.lower()}{i}@example.invalid", f"{first.lower()}.{sur.lower()}{i}@example.invalid", ""))
        for off in rnd.sample(offerings, rnd.choice([1, 1, 2])):
            enrols.append((f"ENR{len(enrols) + 1:04d}", sid, off[0], rnd.choice(["1st", "1st", "2nd"]), "Active",
                           rnd.choice([True, False]), "", "", ""))
    sheet("Students", ["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email", "usi"], studs)
    sheet("Enrolments", ["enrolment_id", "student_id", "offering_id", "year_of_study", "status", "vass_confirmed",
                         "withdrawn_date", "withdrawal_reason", "archived_date"], enrols)
    units, unit_ids = [], {}
    for off in offerings:
        for n, (name, kind) in enumerate([("Work safely", "Core"), ("Use tools", "Core"), ("Read plans", "Core"),
                                          ("Special project", "Elective")], start=1):
            uid = f"UOC{len(units) + 1:03d}"
            unit_ids.setdefault(off[0], []).append((uid, kind))
            units.append((uid, off[0], f"{off[1][:3]}U{n}", f"Demo {name.lower()}", n, kind, 20 + 5 * n))
    sheet("UnitsOfCompetency", ["uoc_id", "offering_id", "unit_code", "unit_name", "display_order", "unit_type",
                                "nominal_hours"], units)
    results = []
    for e in enrols:
        for uid, kind in unit_ids[e[2]]:
            if kind == "Core":
                code = rnd.choice(["C", "C", "C", "N", ""])
                results.append((f"RES{len(results) + 1:04d}", e[0], uid, code, "2026-05-01" if code else "", "Demo"))
    sheet("UnitResults", ["result_id", "enrolment_id", "uoc_id", "result_code", "date_entered", "source"], results)
    wb.save(path)
    return len(studs), len(enrols)


class Command(BaseCommand):
    help = "Create a synthetic workbook (invented data) in the desktop app's layout, for trying the importer."

    def add_arguments(self, parser):
        parser.add_argument("--out", default="demo_workbook.xlsx")
        parser.add_argument("--students", type=int, default=40)

    def handle(self, *args, **opts):
        n, e = build(opts["out"], opts["students"])
        self.stdout.write(f"Wrote {opts['out']}: {n} students, {e} enrolments (all invented).")
