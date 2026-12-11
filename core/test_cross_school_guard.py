"""The database refuses a school-owned row that points at another school's record."""
import datetime

from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from core.models import (AttendanceRecord, Campus, Course, CourseOffering, Enrolment, FeesTick, Flag, ImportBatch,
                         ImportChange, PdfImportBatch, Provider, School, SchoolOwned, Student, StudentNote, Unit,
                         UnitResult, User)
from core.tenancy import use_school


def build(school, tag):
    with use_school(school):
        prov = Provider.objects.create(school=school, name=f"{tag} Provider")
        course = Course.objects.create(school=school, code=f"{tag}C", name=f"{tag} Course")
        camp = Campus.objects.create(school=school, provider=prov, name=f"{tag} Campus")
        off = CourseOffering.objects.create(school=school, course=course, provider=prov, schedule_day="Monday",
                                            session="AM", ve_classification="VE2")
        st = Student.objects.create(school=school, student_number=f"{tag}1", surname=f"{tag}S", first_name="P",
                                    year_level="11")
        enr = Enrolment.objects.create(school=school, student=st, offering=off)
        unit = Unit.objects.create(school=school, offering=off, unit_code=f"{tag}U1", unit_name="U", display_order=1,
                                   unit_type="Core", nominal_hours=10)
        return dict(prov=prov, course=course, camp=camp, off=off, st=st, enr=enr, unit=unit)


class Guard(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="Guard A")
        cls.b = School.objects.create(name="Guard B")
        cls.ua = User.objects.create_user("ga", email="ga@example.org", password="pw-for-tests-only", role="editor", school=cls.a)
        cls.ub = User.objects.create_user("gb", email="gb@example.org", password="pw-for-tests-only", role="editor", school=cls.b)
        cls.A = build(cls.a, "A")
        cls.B = build(cls.b, "B")

    def refused(self, fn):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                fn()

    # ---- the data-to-data links
    def test_a_same_school_link_is_fine(self):
        with use_school(self.a):
            st2 = Student.objects.create(school=self.a, student_number="A2", surname="A2", first_name="Q", year_level="10")
            Enrolment.objects.create(school=self.a, student=st2, offering=self.A["off"])
            Campus.objects.create(school=self.a, provider=self.A["prov"], name="Second")
            CourseOffering.objects.create(school=self.a, course=self.A["course"], provider=self.A["prov"],
                                          campus=self.A["camp"], schedule_day="Tuesday", session="PM", ve_classification="VE2")

    def test_enrolment_cannot_point_at_another_schools_student_or_class(self):
        with use_school(self.a):
            self.refused(lambda: Enrolment.objects.create(school=self.a, student=self.B["st"], offering=self.A["off"]))
            st2 = Student.objects.create(school=self.a, student_number="A9", surname="A9", first_name="Q", year_level="10")
            self.refused(lambda: Enrolment.objects.create(school=self.a, student=st2, offering=self.B["off"]))

    def test_offering_cannot_point_at_another_schools_course_provider_or_campus(self):
        with use_school(self.a):
            base = dict(school=self.a, course=self.A["course"], provider=self.A["prov"], schedule_day="Friday",
                        session="AM", ve_classification="VE2")
            self.refused(lambda: CourseOffering.objects.create(**{**base, "course": self.B["course"]}))
            self.refused(lambda: CourseOffering.objects.create(**{**base, "provider": self.B["prov"]}))
            self.refused(lambda: CourseOffering.objects.create(**{**base, "campus": self.B["camp"]}))

    def test_results_units_notes_fees_attendance_cannot_cross(self):
        with use_school(self.a):
            self.refused(lambda: UnitResult.objects.create(school=self.a, enrolment=self.B["enr"], unit=self.A["unit"]))
            self.refused(lambda: UnitResult.objects.create(school=self.a, enrolment=self.A["enr"], unit=self.B["unit"]))
            self.refused(lambda: Unit.objects.create(school=self.a, offering=self.B["off"], unit_code="X", unit_name="x",
                                                     display_order=2, unit_type="Core", nominal_hours=5))
            self.refused(lambda: StudentNote.objects.create(school=self.a, student=self.B["st"], text="x"))
            self.refused(lambda: StudentNote.objects.create(school=self.a, student=self.A["st"], text="x",
                                                            provider=self.B["prov"]))
            self.refused(lambda: FeesTick.objects.create(school=self.a, enrolment=self.B["enr"]))
            self.refused(lambda: AttendanceRecord.objects.create(school=self.a, enrolment=self.B["enr"],
                                                                 date=datetime.date(2026, 3, 2), status="Present"))

    def test_changing_an_existing_link_to_another_school_is_refused(self):
        with use_school(self.a):
            self.refused(lambda: Enrolment.everything.filter(pk=self.A["enr"].pk).update(student_id=self.B["st"].pk))
            self.refused(lambda: Enrolment.everything.filter(pk=self.A["enr"].pk).update(offering_id=self.B["off"].pk))
            e = Enrolment.everything.get(pk=self.A["enr"].pk)
            e.student = self.B["st"]
            self.refused(e.save)

    def test_the_same_update_inside_the_same_school_and_to_null_is_fine(self):
        with use_school(self.a):
            st2 = Student.objects.create(school=self.a, student_number="A3", surname="A3", first_name="Q", year_level="10")
            Enrolment.everything.filter(pk=self.A["enr"].pk).update(student_id=st2.pk)
            CourseOffering.objects.filter(pk=self.A["off"].pk).update(campus=None)

    def test_a_pointer_at_nothing_is_still_refused_by_the_ordinary_foreign_key(self):
        with use_school(self.a):
            self.refused(lambda: Enrolment.objects.create(school=self.a, student_id=10 ** 9, offering=self.A["off"]))

    # ---- the "who did it" links
    def test_a_login_from_another_school_cannot_be_recorded_as_the_author(self):
        with use_school(self.a):
            self.refused(lambda: StudentNote.objects.create(school=self.a, student=self.A["st"], text="x",
                                                            created_by=self.ub))
            StudentNote.objects.create(school=self.a, student=self.A["st"], text="ok", created_by=self.ua)
            StudentNote.objects.create(school=self.a, student=self.A["st"], text="none", created_by=None)
            self.refused(lambda: FeesTick.objects.create(school=self.a, enrolment=self.A["enr"], ticked_by=self.ub))
            self.refused(lambda: ImportBatch.objects.create(school=self.a, user=self.ub, filename="f.xlsx"))

    def test_flag_authors_and_resolvers_are_checked_on_insert_and_update(self):
        with use_school(self.a):
            f = Flag.objects.create(school=self.a, entity="student", record_id=self.A["st"].pk, record_label="x",
                                    note="n", raised_by=self.ua)
            self.refused(lambda: Flag.objects.filter(pk=f.pk).update(resolved_by=self.ub))
            Flag.objects.filter(pk=f.pk).update(resolved_by=self.ua)
            self.refused(lambda: Flag.objects.create(school=self.a, entity="student", record_id=1, record_label="y",
                                                     note="n", raised_by=self.ub))

    def test_error_names_the_table_and_column(self):
        with use_school(self.a):
            with self.assertRaises(IntegrityError) as cm:
                with transaction.atomic():
                    Enrolment.objects.create(school=self.a, student=self.B["st"], offering=self.A["off"])
        self.assertIn("core_enrolment.student_id", str(cm.exception))

    # ---- nothing is left unguarded
    def test_every_school_owned_foreign_key_has_a_guard(self):
        tenant = {m for m in apps.get_models() if issubclass(m, SchoolOwned) and not m._meta.abstract}
        wanted = set()
        for m in tenant:
            for f in m._meta.concrete_fields:
                if f.is_relation and f.name != "school" and (f.related_model in tenant or f.related_model is User):
                    wanted.add((m._meta.db_table, f.column))
        with connection.cursor() as cur:
            cur.execute("SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                        "WHERE t.tgname LIKE 'core_guard_%'")
            have = cur.fetchall()
        for table, col in sorted(wanted):
            name = f"core_guard_{table.removeprefix('core_')}_{col}"
            self.assertIn((table, name + "_ins"), have, f"{table}.{col} has no insert guard")
            self.assertIn((table, name + "_upd"), have, f"{table}.{col} has no update guard")
        guarded = {(t, n) for t, n in have}
        self.assertEqual(len(have), 2 * len(wanted), "a guard exists for a column that is no longer a school link")
