"""Create SYNTHETIC demo data: invented schools, students and providers only.

Never load real student data into a development or demo database.
"""
import datetime
import random

from django.core.management.base import BaseCommand
from core.management.audited import AuditedCommand
from django.db import transaction

from core.tenancy import use_school
from core.models import (Campus, Cluster, Course, CourseOffering, Destination, Enrolment, Provider,
                         School, Student, Unit, UnitResult, VassDeadline, User)

SURNAMES = ["Alder", "Birch", "Cedar", "Dunn", "Elm", "Fenn", "Gale", "Holt", "Ives", "Joyce",
            "Kerr", "Lowe", "Marsh", "Nash", "Orr", "Pike", "Quill", "Reed", "Shaw", "Tate"]
FIRST = ["Sam", "Alex", "Jordan", "Riley", "Casey", "Morgan", "Taylor", "Jamie", "Drew", "Robin"]
COURSES = [("DEMO101", "Certificate II in Demo Building"), ("DEMO102", "Certificate II in Demo Cookery"),
           ("DEMO103", "Certificate III in Demo Electrotechnology"), ("DEMO104", "Certificate II in Demo Health")]
SLOTS = [("Monday", "PM"), ("Wednesday", "PM"), ("Tuesday", "AM"), ("Thursday", "AM")]


class Command(AuditedCommand):
    help = "Seed synthetic demo data (invented names only)."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="demo-password-123")

    def seed_results(self, school, rng):
        """Units and results for Demo College A only, with Unit results switched on there. B and C keep it off so
        the release screen has something to show."""
        if not school.name.endswith("A") or Unit.objects.for_school(school).exists():
            return
        for off in CourseOffering.objects.for_school(school):
            for n, (name, kind) in enumerate([("Work safely", "Core"), ("Use tools", "Core"), ("Read plans", "Core"),
                                              ("Special project", "Elective")], start=1):
                Unit.objects.create(school=school, offering=off, unit_code=f"{off.course.code[-3:]}U{n}",
                                    unit_name=f"Demo {name.lower()}", display_order=n, unit_type=kind,
                                    nominal_hours=20 + 5 * n)
        for e in Enrolment.objects.for_school(school):
            for u in Unit.objects.for_school(school).filter(offering=e.offering, unit_type="Core"):
                code = rng.choice(["C", "C", "C", "N", ""])
                UnitResult.objects.create(school=school, enrolment=e, unit=u, result_code=code,
                                          date_entered=datetime.date(2026, 5, 1) if code else None,
                                          source="Demo" if code else "")
        # some enrolments are already in VASS (set with update() so the "changed since entered" tracking isn't
        # triggered by seeding), and a few are scored
        for n, e in enumerate(Enrolment.objects.for_school(school).order_by("pk")):
            fields = {"scored": "Scored" if n % 3 == 0 else "Unscored" if n % 3 == 1 else ""}
            if n % 2 == 0:
                fields.update(vass_confirmed=True, vass_entered_date=datetime.date(2026, 3, 10))
            Enrolment.objects.for_school(school).filter(pk=e.pk).update(**fields)
        for label, due, scored in [("All results in for the end of the year", datetime.date(2026, 11, 27), ""),
                                   ("Scored Unit 3-4 withdrawal cut-off (demo date)", datetime.date(2027, 8, 6), "Scored")]:
            VassDeadline.objects.create(school=school, label=label, due_date=due, scored_filter=scored)
        School.objects.filter(pk=school.pk).update(enabled_features=["view_results", "view_vass", "view_funding", "view_lifecycle", "view_fees", "view_timetable", "send_email", "import_results", "view_attendance", "raise_flags", "view_at_risk", "view_scored", "fill_emails"])

    @transaction.atomic
    def handle(self, *args, **opts):
        rng = random.Random(42)
        pw = opts["password"]
        cluster, _ = Cluster.objects.get_or_create(name="Demo Cluster")
        dests = [Destination.objects.get_or_create(cluster=cluster, name=n)[0]
                 for n in ("Demo Training Hub", "Demo Skills Centre", "Demo Trades Campus")]
        coord, _ = User.objects.get_or_create(username="bus.volunteer",
                                              defaults={"role": User.CLUSTER, "cluster": cluster})
        coord.set_password(pw); coord.save()
        for sname in ("Demo College A", "Demo College B", "Demo College C"):
            school, _ = School.objects.get_or_create(name=sname, defaults={"cluster": cluster,
                                                                           "share_bus_numbers": True})
            slug = sname.split()[-1].lower()
            for role in ("editor", "ap", "hoss", "timetable", "fees", "operations", "vass"):
                u, _ = User.objects.get_or_create(username=f"{slug}.{role}",
                                                  defaults={"role": role, "school": school})
                u.set_password(pw); u.save()
            with use_school(school):
                if Student.objects.for_school(school).exists():
                    self.seed_results(school, rng)
                    continue
                providers = []
                for i, d in enumerate(dests):
                    p = Provider.objects.create(school=school, name=f"{d.name} (provider)", destination=d)
                    providers.append(p)
                local = Provider.objects.create(school=school, name=f"{sname} (in-house)", is_local=True)
                courses = [Course.objects.create(school=school, code=c, name=n) for c, n in COURSES]
                offerings = []
                for i, c in enumerate(courses):
                    prov = providers[i % len(providers)]
                    day, sess = SLOTS[i % len(SLOTS)]
                    offerings.append(CourseOffering.objects.create(
                        school=school, course=c, provider=prov, schedule_day=day, session=sess,
                        ve_classification="VE2"))
                offerings.append(CourseOffering.objects.create(school=school, course=courses[0], provider=local,
                                                               schedule_day="Friday", session="AM"))
                for n in range(25):
                    st = Student.objects.create(
                        school=school, student_number=f"{slug.upper()}{1000 + n}",
                        surname=rng.choice(SURNAMES), first_name=rng.choice(FIRST),
                        year_level=rng.choice(["10", "11", "12"]),
                        usi="" if n % 7 == 0 else f"DEMO{rng.randint(100000, 999999)}")
                    Enrolment.objects.create(school=school, student=st, offering=rng.choice(offerings))
                self.seed_results(school, rng)
        self.stdout.write(self.style.SUCCESS(
            f"Synthetic demo data ready. Logins: bus.volunteer, a.editor (VET Coordinator), a.ap, a.hoss, a.timetable, a.fees, a.operations, a.vass (and b, c). Password: {pw}"))
