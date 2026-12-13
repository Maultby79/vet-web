"""seed_realistic_demo: real public course information, invented students, safe to run only once and never with a weak password."""
import io
import re

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse

from core.demo_realistic_data import QUALIFICATIONS
from core.library_data import COURSES
from core.models import (AdminAccessLog, Campus, Course, CourseOffering, Enrolment, Provider, Rto, School, Student, Unit,
                         UnitResult, User)
from core.tenancy import use_school

PASSWORD = "a-long-private-test-password"
NAME = "Demo College Geelong"
CODE = re.compile(r"^[A-Za-z]{2,8}\d{3,5}[A-Za-z]?$")


def seed(**extra):
    out = io.StringIO()
    call_command("seed_realistic_demo", "--password", PASSWORD, stdout=out, **extra)
    return out.getvalue()


class Seed(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.output = seed()
        cls.school = School.objects.get(name=NAME)

    RELATED = {Student: (), Enrolment: ("student", "offering__course"), UnitResult: ("enrolment", "unit__offering__course"),
               Unit: ("offering__course",), CourseOffering: ("course",), Provider: (), Campus: (), Rto: (),
               Course: ()}

    def rows(self, model, **filters):
        """All rows of one kind for the seeded school, with related rows already loaded (row-level security hides
        them again once we leave use_school)."""
        manager = getattr(model, "everything", model.objects)
        with use_school(self.school):
            return list(manager.filter(school=self.school, **filters).select_related(*self.RELATED[model]))

    def test_it_makes_the_expected_amounts(self):
        self.assertIn("165 invented students", self.output)
        self.assertEqual(len(self.rows(Student)), 165)
        self.assertEqual(len(self.rows(CourseOffering)), 6)
        self.assertEqual(len(self.rows(Unit)), sum(len(q["units"]) for q in QUALIFICATIONS))
        self.assertEqual(len(self.rows(Enrolment)), 165)

    def test_the_provider_campuses_and_rto_are_the_real_ones(self):
        self.assertEqual([p.name for p in self.rows(Provider)], ["The Gordon"])
        self.assertEqual({c.name for c in self.rows(Campus)}, {"East Geelong", "Geelong City"})
        rto = self.rows(Rto)[0]
        self.assertEqual((rto.name, rto.rto_code), ("Gordon Institute of TAFE", "3044"))

    def test_course_codes_and_names_match_the_shared_library_exactly(self):
        library = dict(COURSES)
        for q in QUALIFICATIONS:
            self.assertIn(q["code"], library, q["code"])
        for course in self.rows(Course):
            self.assertEqual(course.name, library[course.code])

    def test_unit_codes_are_well_formed_unique_and_have_hours(self):
        for q in QUALIFICATIONS:
            codes = [u[0] for u in q["units"]]
            self.assertEqual(len(codes), len(set(codes)), q["code"])
            for code, title, hours, kind, year in q["units"]:
                self.assertRegex(code, CODE)
                self.assertTrue(title.strip() and 0 < hours <= 120, code)
                self.assertIn(kind, ("Core", "Elective"))
                self.assertIn(year, (1, 2))

    def test_core_hours_agree_with_the_published_totals(self):
        """22682VIC: 13 core units, 354 nominal hours. 22614VIC: 9 core units, 153 nominal hours (both from the
        accredited course documents)."""
        def core(code):
            q = next(q for q in QUALIFICATIONS if q["code"] == code)
            core_units = [u for u in q["units"] if u[3] == "Core"]
            return len(core_units), sum(u[2] for u in core_units)
        self.assertEqual(core("22682VIC"), (13, 354))
        self.assertEqual(core("22614VIC"), (9, 153))

    def test_nothing_real_about_any_student(self):
        for s in self.rows(Student):
            self.assertTrue(s.student_email.endswith(".example"), s.student_email)
            self.assertTrue(s.guardian_email.endswith(".example"), s.guardian_email)
            self.assertFalse(hasattr(s, "usi"))                     # the system holds no USIs at all
            self.assertTrue(s.student_number.startswith("D26"))
        names = [(s.first_name, s.surname) for s in self.rows(Student)]
        self.assertEqual(len(names), len(set(names)))        # no two students alike

    def test_a_one_year_program_has_no_second_year_students(self):
        salon = next(o for o in self.rows(CourseOffering) if o.course.code == "SHB20216")
        years = {e.year_of_study for e in self.rows(Enrolment, offering=salon)}
        self.assertEqual(years, {"1st"})

    def test_first_year_students_have_no_second_year_unit_results(self):
        beauty = next(o for o in self.rows(CourseOffering) if o.course.code == "SHB30121")
        second_year = {u[0] for u in next(q for q in QUALIFICATIONS if q["code"] == "SHB30121")["units"] if u[4] == 2}
        for e in self.rows(Enrolment, offering=beauty):
            have = {r.unit.unit_code for r in self.rows(UnitResult, enrolment=e)}
            if e.year_of_study == "1st":
                self.assertFalse(have & second_year)
            else:
                self.assertTrue(second_year <= have)

    def test_second_year_students_have_mostly_finished_year_one(self):
        results = [r for r in self.rows(UnitResult) if r.enrolment.year_of_study == "2nd"
                   and r.enrolment.status == "Active"]
        year_one = {(q["code"], u[0]) for q in QUALIFICATIONS for u in q["units"] if u[4] == 1}
        done = [r for r in results if (r.unit.offering.course.code, r.unit.unit_code) in year_one]
        competent = sum(1 for r in done if r.result_code == "C")
        self.assertGreater(competent / len(done), 0.85)

    def test_results_have_dates_only_when_there_is_a_result(self):
        for r in self.rows(UnitResult):
            self.assertEqual(bool(r.result_code), r.date_entered is not None)

    def test_scored_cookery_enrolments_carry_the_right_paperwork(self):
        cookery = next(o for o in self.rows(CourseOffering) if o.course.code == "SIT20421")
        self.assertTrue(cookery.scored_sequence)
        for e in self.rows(Enrolment, offering=cookery):
            if e.scored == "Scored":
                self.assertIsNotNone(e.assessment_plan_date)
            else:
                self.assertEqual(e.scored, "Unscored")
                self.assertIsNotNone(e.consent_form_date)

    def test_some_withdrawn_and_some_in_vass(self):
        enrolments = self.rows(Enrolment)
        self.assertEqual(sum(1 for e in enrolments if e.status == "Withdrawn"), 5)
        self.assertTrue(all(e.withdrawn_date and e.withdrawal_reason for e in enrolments if e.status == "Withdrawn"))
        confirmed = sum(1 for e in enrolments if e.vass_confirmed)
        self.assertTrue(50 < confirmed < 130, confirmed)

    def test_the_coordinator_can_log_in_and_sees_the_school(self):
        user = User.objects.get(username="demo.coordinator")
        self.assertEqual((user.role, user.school_id), ("editor", self.school.pk))
        self.assertTrue(self.client.login(username="demo.coordinator", password=PASSWORD))
        self.assertTrue(user.check_password(PASSWORD))
        self.assertFalse(user.is_staff or user.is_superuser)


class Pages(TestCase):
    """The main pages open without an error, and show the real course and invented students, for the seeded school."""
    PAGES = ["home", "results_home", "vass_status", "funding", "at_risk", "scored_vet", "timetable", "class_list",
             "enrolment_schedule", "withdrawals", "fees_checklist", "attendance_home", "reports", "course_breakdown"]

    @classmethod
    def setUpTestData(cls):
        seed()

    def test_the_main_pages_open(self):
        self.client.force_login(User.objects.get(username="demo.coordinator"))
        for name in self.PAGES:
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_a_results_page_shows_real_units_and_hours(self):
        self.client.force_login(User.objects.get(username="demo.coordinator"))
        school = School.objects.get(name=NAME)
        with use_school(school):
            unit = Unit.objects.for_school(school).get(unit_code="SITHCCC027")
        page = self.client.get(reverse("results_course", args=[unit.pk]))
        self.assertContains(page, "SITHCCC027")
        self.assertContains(page, "Prepare dishes using basic methods of cookery")


class Refusals(TestCase):
    def test_a_second_run_changes_nothing(self):
        seed()
        with self.assertRaisesMessage(CommandError, "already exists"):
            seed()
        self.assertEqual(School.objects.filter(name=NAME).count(), 1)
        with use_school(School.objects.get(name=NAME)):
            self.assertEqual(Student.everything.filter(school__name=NAME).count(), 165)

    def test_a_school_with_that_name_is_never_added_to(self):
        """Even with the login out of the way (so only the school-name check can stop it), a second run adds nothing."""
        seed()
        User.objects.filter(username="demo.coordinator").delete()
        with self.assertRaisesMessage(CommandError, f'A school called "{NAME}" already exists'):
            seed()
        with use_school(School.objects.get(name=NAME)):
            self.assertEqual(Student.everything.filter(school__name=NAME).count(), 165)

    def test_a_short_password_is_refused(self):
        with self.assertRaisesMessage(CommandError, "12 or more"):
            call_command("seed_realistic_demo", "--password", "short", stdout=io.StringIO())
        self.assertFalse(School.objects.filter(name=NAME).exists())

    def test_the_password_is_never_written_to_the_administrator_log(self):
        seed()
        for row in AdminAccessLog.objects.all():
            self.assertNotIn(PASSWORD, f"{row.summary} {row.reason}")

    def test_a_clash_on_the_login_name_changes_nothing(self):
        User.objects.create(username="demo.coordinator", role="ops")
        with self.assertRaisesMessage(CommandError, "already exists"):
            seed()
        self.assertFalse(School.objects.filter(name=NAME).exists())

    def test_another_school_name_can_be_used(self):
        seed(school_name="Practice College")
        self.assertTrue(School.objects.filter(name="Practice College").exists())
