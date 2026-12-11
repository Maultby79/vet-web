"""Create ONE realistic demo school: real public course information, INVENTED students.

Real (all public): the provider, its campuses, the RTO and its code, the qualification codes and names, the units of
competency and their nominal hours (see core/demo_realistic_data.py for where each comes from and what could not be
checked). Invented: every student, number, USI and email address. Email addresses end in .example, a name reserved so it
can never be a real mailbox, and USIs start with DEMO so they can never be mistaken for a real one.

  python manage.py seed_realistic_demo --password 'a-long-private-password'
  python manage.py seed_realistic_demo --password '...' --school-name "Demo College Geelong"

It makes one school, one VET Coordinator login (demo.coordinator) and refuses to run if a school with that name
already exists. To remove it again: python manage.py offboard_school (or reset_school_data to empty it and keep the school).
Never load real student data into a demo school: use a school of its own.
"""
import datetime
import random

from django.core.management.base import CommandError
from django.db import transaction

from core.demo_realistic_data import (CAMPUSES, FIRST_NAMES, PROVIDER, QUALIFICATIONS, RTO, SURNAMES)
from core.library_data import COURSES as LIBRARY_COURSES
from core.management.audited import AuditedCommand
from core.models import (Campus, Course, CourseOffering, Enrolment, Provider, Rto, School, Student, Unit, UnitResult,
                         User)
from core.tenancy import use_school

DEFAULT_NAME = "Demo College Geelong"
USERNAME = "demo.coordinator"
FEATURES = ["view_results", "view_vass", "view_funding", "view_lifecycle", "view_fees", "view_timetable", "send_email",
            "import_results", "view_attendance", "raise_flags", "view_at_risk", "view_scored", "fill_emails"]
RESULTS_FROM, RESULTS_TO = datetime.date(2026, 2, 16), datetime.date(2026, 11, 20)
WITHDRAWN_REASONS = ["Changed pathway", "Timetable clash", "Moved school", "Left school for an apprenticeship"]


def _slug(text):
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _random_date(rng, start, end):
    return start + datetime.timedelta(days=rng.randint(0, (end - start).days))


class Command(AuditedCommand):
    help = "Create one realistic demo school: real courses, units and hours; invented students."

    def add_arguments(self, parser):
        parser.add_argument("--password", required=True,
                            help="password for the demo.coordinator login (12 or more characters; never recorded)")
        parser.add_argument("--school-name", default=DEFAULT_NAME)

    def result_code(self, rng, first_year, unit_year):
        roll = rng.random()
        if not first_year:           # second year of the program: year-1 units are nearly all done
            if unit_year == 1:
                return "C" if roll < 0.93 else "N" if roll < 0.97 else ""
            return "C" if roll < 0.50 else "N" if roll < 0.54 else ""
        return "C" if roll < 0.62 else "N" if roll < 0.67 else ""

    @transaction.atomic
    def handle(self, *args, **opts):
        name, password = opts["school_name"].strip(), opts["password"]
        if len(password) < 12:
            raise CommandError("Use a password of 12 or more characters.")
        if School.objects.filter(name=name).exists():
            raise CommandError(f'A school called "{name}" already exists, so nothing was changed.')
        if User.objects.filter(username=USERNAME).exists():
            raise CommandError(f'A login called "{USERNAME}" already exists, so nothing was changed.')
        names_of = dict(LIBRARY_COURSES)
        rng = random.Random(2026)
        school = School.objects.create(name=name, enabled_features=FEATURES)
        pairs = [(f, s) for f in FIRST_NAMES for s in SURNAMES]
        rng.shuffle(pairs)
        counts = {"students": 0, "units": 0, "results": 0, "withdrawn": 0}
        with use_school(school):
            provider = Provider.objects.create(school=school, name=PROVIDER[0], abbreviation=PROVIDER[1])
            campuses = {c: Campus.objects.create(school=school, provider=provider, name=c) for c in CAMPUSES}
            rto = Rto.objects.create(school=school, name=RTO[0], rto_code=RTO[1])
            number = 0
            enrolments = []
            for q in QUALIFICATIONS:
                course = Course.objects.create(school=school, code=q["code"], name=names_of[q["code"]])
                offering = CourseOffering.objects.create(
                    school=school, course=course, provider=provider, campus=campuses[q["campus"]], rto=rto,
                    schedule_day=q["day"], session=q["session"], scored_sequence=bool(q["scored"]))
                units = [Unit.objects.create(school=school, offering=offering, unit_code=code, unit_name=title,
                                             display_order=n, unit_type=kind, nominal_hours=hours)
                         for n, (code, title, hours, kind, _year) in enumerate(q["units"], start=1)]
                unit_year = {u.pk: spec[4] for u, spec in zip(units, q["units"])}
                counts["units"] += len(units)
                first_n, second_n = q["cohort"]
                for second in [False] * first_n + [True] * second_n:
                    first, surname = pairs[number]
                    number += 1
                    year = (rng.choices(["10", "11", "12"], [20, 65, 15])[0] if not second
                            else rng.choices(["11", "12"], [20, 80])[0])
                    tag = f"{_slug(first)}.{_slug(surname)}{number}"
                    student = Student.objects.create(
                        school=school, student_number=f"D26{number:04d}", surname=surname, first_name=first,
                        year_level=year, student_email=f"{tag}@students.demo.example",
                        guardian_email=f"guardian.{_slug(surname)}{number}@mail.demo.example",
                        usi="" if number % 13 == 0 else f"DEMO{rng.randint(100000, 999999)}")
                    fields = {}
                    if q["scored"]:
                        scored = number % 2 == 0
                        fields = {"scored": "Scored" if scored else "Unscored"}
                        stamp = _random_date(rng, datetime.date(2026, 2, 16), datetime.date(2026, 3, 20))
                        fields["assessment_plan_date" if scored else "consent_form_date"] = stamp
                    enrol = Enrolment.objects.create(school=school, student=student, offering=offering,
                                                     year_of_study="2nd" if second else "1st", **fields)
                    enrolments.append((enrol, units, unit_year, not second))
                    counts["students"] += 1
            # a handful of withdrawals, then the unit results
            withdrawn = {enrolments[i][0].pk for i in rng.sample(range(len(enrolments)), 5)}
            rows = []
            for enrol, units, unit_year, first_year in enrolments:
                gone = enrol.pk in withdrawn
                for unit in units:
                    year = unit_year[unit.pk]
                    if first_year and year == 2:
                        continue                         # not started the second year of the program yet
                    code = self.result_code(rng, first_year, year)
                    if gone and not code:
                        code = "W"
                    rows.append(UnitResult(school=school, enrolment=enrol, unit=unit, result_code=code,
                                           date_entered=_random_date(rng, RESULTS_FROM, RESULTS_TO) if code else None,
                                           source="Provider results (demo)" if code else ""))
            UnitResult.objects.bulk_create(rows)
            counts["results"] = len(rows)
            # VASS ticks and withdrawals are set with update() so the "changed since it was entered" tracking is not
            # triggered by seeding
            for n, (enrol, *_rest) in enumerate(enrolments):
                if enrol.pk in withdrawn:
                    Enrolment.objects.filter(pk=enrol.pk).update(
                        status=Enrolment.WITHDRAWN, withdrawn_date=_random_date(rng, datetime.date(2026, 4, 1),
                                                                                datetime.date(2026, 10, 30)),
                        withdrawal_reason=rng.choice(WITHDRAWN_REASONS))
                    counts["withdrawn"] += 1
                elif rng.random() < 0.6:
                    Enrolment.objects.filter(pk=enrol.pk).update(
                        vass_confirmed=True, vass_entered_date=_random_date(rng, datetime.date(2026, 3, 2),
                                                                            datetime.date(2026, 3, 27)))
        user = User.objects.create(username=USERNAME, role=User.EDITOR, school=school, first_name="Demo",
                                   last_name="Coordinator")
        user.set_password(password)
        user.save()
        self.stdout.write(self.style.SUCCESS(
            f'Realistic demo school "{name}" ready: {counts["students"]} invented students, {len(QUALIFICATIONS)} real '
            f'qualifications with {counts["units"]} real units, {counts["results"]} unit results, {counts["withdrawn"]} '
            f"withdrawals. Login: {USERNAME} (VET Coordinator)."))
