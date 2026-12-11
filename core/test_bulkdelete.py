"""Delete all students / providers / RTOs / courses / offerings ...: coordinator only, shows what goes, needs a
reason and a typed word, covers archived rows, never reaches another school, and is written to the audit log."""
from django.urls import reverse

from .models import (AuditLog, Course, CourseOffering, Enrolment, ImportChange, Provider, Rto, Student, UnitResult,
                     Unit)
from .test_results import ResultsBase
from .tenancy import use_school


class BulkDelete(ResultsBase):
    def url(self, key):
        return reverse("entity_delete_all", args=[key])

    def go(self, key, user=None, reason="Starting again", word="DELETE"):
        return self.post(user or self.a_ed, self.url(key), {"reason": reason, "confirm": word})

    def count(self, model, school=None):
        school = school or self.a
        with use_school(school):
            return (getattr(model, "everything", None) or model.objects).for_school(school).count()

    def test_the_page_lists_what_would_go_with_them(self):
        r = self.get(self.a_ed, self.url("students"))
        self.assertEqual(r.status_code, 200)
        names = dict(r.context["also"])
        self.assertIn("enrolments", names)
        self.assertEqual(r.context["mine"], self.count(Student))
        self.assertContains(r, "cannot be undone")
        self.assertEqual(self.count(Student), r.context["mine"])            # only a preview

    def test_needs_a_reason_and_the_typed_word_or_nothing_happens(self):
        before = self.count(Student)
        for data in ({"reason": "", "confirm": "DELETE"}, {"reason": "Fresh start", "confirm": "delete"},
                     {"reason": "Fresh start", "confirm": ""}, {"reason": "   ", "confirm": "DELETE"}):
            self.post(self.a_ed, self.url("students"), data)
            self.assertEqual(self.count(Student), before, data)
        self.assertEqual(self.client.get(self.url("students")).status_code, 200)

    def test_deleting_all_students_removes_them_their_enrolments_and_results_and_is_logged(self):
        with use_school(self.a):
            Student.objects.filter(student_number="101").update(archived_date="2026-01-01")   # archived ones go too
        self.assertGreater(self.count(Enrolment), 0)
        self.assertGreater(self.count(UnitResult), 0)
        n = self.count(Student)
        r = self.go("students")
        self.assertRedirects(r, reverse("entity_list", args=["students"]))
        self.assertEqual(self.count(Student), 0)
        self.assertEqual(self.count(Enrolment), 0)
        self.assertEqual(self.count(UnitResult), 0)
        self.assertGreater(self.count(CourseOffering), 0)                  # the classes themselves stay
        self.assertGreater(self.count(Course), 0)
        with use_school(self.a):
            self.assertFalse(ImportChange.objects.for_school(self.a).filter(model="Student").exists())
        line = [x for x in self.logs(action="delete") if x.model == "Students"][-1]
        self.assertIn(f"Deleted all students: {n}", line.summary)
        self.assertEqual(line.reason, "Starting again")
        self.assertEqual(line.user_id, self.a_ed.pk)

    def test_deleting_all_providers_takes_their_offerings_but_keeps_courses(self):
        courses = self.count(Course)
        self.assertGreater(self.count(Provider), 0)
        self.go("providers")
        self.assertEqual(self.count(Provider), 0)
        self.assertEqual(self.count(CourseOffering), 0)
        self.assertEqual(self.count(Enrolment), 0)
        self.assertEqual(self.count(Course), courses)
        self.assertGreater(self.count(Student), 0)

    def test_deleting_all_rtos_only_clears_the_rto_on_offerings(self):
        with use_school(self.a):
            rto = Rto.objects.create(school=self.a, name="Test RTO", rto_code="1")
            CourseOffering.objects.filter(pk=self.o1.pk).update(rto=rto)
        offerings = self.count(CourseOffering)
        self.go("rtos")
        self.assertEqual(self.count(Rto), 0)
        self.assertEqual(self.count(CourseOffering), offerings)
        with use_school(self.a):
            self.assertIsNone(CourseOffering.objects.get(pk=self.o1.pk).rto_id)

    def test_deleting_all_courses_offerings_and_units(self):
        self.go("offerings")
        self.assertEqual(self.count(CourseOffering), 0)
        self.assertEqual(self.count(Unit), 0)
        self.assertEqual(self.count(Enrolment), 0)
        self.go("courses")
        self.assertEqual(self.count(Course), 0)

    def test_nothing_to_delete_says_so(self):
        self.go("students")
        self.assertContains(self.get(self.a_ed, self.url("students")), "no students to delete")
        before = AuditLog.objects.count()
        self.go("students")
        self.assertEqual(AuditLog.objects.count(), before)

    def test_it_never_reaches_another_school(self):
        with use_school(self.b):
            Student.objects.create(school=self.b, student_number="B1", surname="Bee", first_name="B", year_level="11")
        self.go("students")
        self.assertEqual(self.count(Student, self.b), 1)
        self.assertEqual(self.count(Student), 0)

    def test_only_the_coordinator_can_see_or_use_it(self):
        n = self.count(Student)
        for who in (self.hoss, self.vass, self.fees, self.tt, self.ops):
            self.assertEqual(self.get(who, self.url("students")).status_code, 403, who.username)
            self.assertEqual(self.go("students", user=who).status_code, 403, who.username)
        self.assertEqual(self.count(Student), n)

    def test_someone_who_can_edit_but_is_not_the_coordinator_cannot_delete_everything(self):
        from .models import User
        User.objects.filter(pk=self.hoss.pk).update(extra_capabilities=["edit_records"])
        self.hoss.refresh_from_db()
        self.assertEqual(self.get(self.hoss, reverse("entity_list", args=["students"])).status_code, 200)
        n = self.count(Student)
        self.assertEqual(self.go("students", user=self.hoss).status_code, 403)
        self.assertEqual(self.count(Student), n)
        self.assertNotContains(self.get(self.hoss, reverse("entity_list", args=["students"])), "Delete all")

    def test_the_button_shows_for_the_coordinator_only_and_not_when_empty(self):
        self.assertContains(self.get(self.a_ed, reverse("entity_list", args=["students"])), "Delete all")
        self.assertNotContains(self.get(self.hoss, reverse("entity_list", args=["providers"])), "Delete all")
        self.go("students")
        self.assertNotContains(self.get(self.a_ed, reverse("entity_list", args=["students"])), "Delete all")

    def test_unknown_kinds_are_not_found(self):
        self.assertEqual(self.get(self.a_ed, self.url("nonsense")).status_code, 404)
