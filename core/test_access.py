"""Feature-based access, the change log with reasons, and student notes."""
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from . import changelog
from .models import AuditLog, School, Student, StudentNote, User
from .tenancy import use_school

PW = "pw-for-tests-only"


def logs(school, **kw):
    """Log entries for a school, read the way the app reads them (inside that school's context)."""
    with use_school(school):
        return list(AuditLog.objects.filter(school=school, **kw))


class AccessBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="Access A")
        cls.b = School.objects.create(name="Access B")
        mk = lambda n, **kw: User.objects.create_user(n, password=PW, **kw)  # noqa: E731
        cls.ed = mk("ac_ed", role=User.EDITOR, school=cls.a)
        cls.vw = mk("ac_vw", role=User.FEES, school=cls.a)     # sees students and enrolments, nothing more
        cls.bed = mk("ac_bed", role=User.EDITOR, school=cls.b)
        with use_school(cls.a):
            cls.stu = Student.objects.create(school=cls.a, student_number="1", surname="Tester",
                                             first_name="Tess", year_level=11)
        with use_school(cls.b):
            cls.b_stu = Student.objects.create(school=cls.b, student_number="1", surname="Other",
                                               first_name="Olly", year_level=11)

    def note(self, school=None, student=None, text="Missed two sessions"):
        school, student = school or self.a, student or self.stu
        author = self.bed if school == self.b else self.ed   # a note's author belongs to the note's school
        with use_school(school):
            return StudentNote.objects.create(school=school, student=student, text=text, created_by=author)


class Capabilities(AccessBase):
    def test_editor_has_everything_and_fees_only_the_basics(self):
        self.assertTrue({"edit_records", "view_notes", "write_notes", "import_data",
                         "view_activity", "manage_school"} <= self.ed.caps)
        self.assertEqual(self.vw.caps, {"view_students", "view_enrolments", "view_course_counts"})

    def test_extra_capabilities_add_to_the_role_and_unknown_ones_are_ignored(self):
        self.vw.extra_capabilities = ["view_notes", "launch_rockets"]
        self.assertEqual(self.vw.caps, {"view_students", "view_enrolments", "view_course_counts", "view_notes"})

    def test_user_without_a_school_has_no_capabilities(self):
        u = User(username="nobody", role=User.EDITOR, extra_capabilities=["view_notes"])
        self.assertEqual(u.caps, set())

    def test_viewer_cannot_use_editor_pages(self):
        self.client.force_login(self.vw)
        for url in (reverse("import_upload"), reverse("audit_log"), reverse("school_settings"),
                    reverse("entity_edit", args=["students", self.stu.pk])):
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_a_granted_feature_opens_only_that_page(self):
        self.vw.extra_capabilities = ["view_activity"]
        self.vw.save()
        self.client.force_login(self.vw)
        self.assertEqual(self.client.get(reverse("audit_log")).status_code, 200)
        self.assertEqual(self.client.get(reverse("import_upload")).status_code, 403)
        self.assertEqual(self.client.get(reverse("entity_edit", args=["students", self.stu.pk])).status_code, 403)

    def test_sidebar_only_shows_what_you_can_use(self):
        self.client.force_login(self.vw)
        page = self.client.get(reverse("home"))
        self.assertNotContains(page, "Import workbook")
        self.assertNotContains(page, "Change log")
        self.client.force_login(self.ed)
        page = self.client.get(reverse("home"))
        self.assertContains(page, "Import workbook")
        self.assertContains(page, "Change log")


class ChangeLog(AccessBase):
    def setUp(self):
        self.client.force_login(self.ed)
        self.url = reverse("entity_edit", args=["students", self.stu.pk])

    def form(self, **over):
        data = {"student_number": "1", "surname": "Tester", "first_name": "Tess", "year_level": 11,
                "guardian_email": "", "student_email": ""}
        data.update(over)
        return data

    def test_editing_without_a_reason_is_refused_and_changes_nothing(self):
        r = self.client.post(self.url, self.form(first_name="Tessa"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "required", status_code=200)
        with use_school(self.a):
            self.assertEqual(Student.objects.get(pk=self.stu.pk).first_name, "Tess")
        self.assertEqual(logs(self.a, action="update"), [])

    def test_edit_with_a_reason_is_logged_with_before_and_after(self):
        r = self.client.post(self.url, self.form(first_name="Tessa", reason="Parent corrected spelling"))
        self.assertEqual(r.status_code, 302)
        (entry,) = logs(self.a, action="update")
        self.assertEqual(entry.reason, "Parent corrected spelling")
        self.assertEqual(entry.user, self.ed)
        self.assertEqual(entry.changes, [{"field": "First name", "old": "Tess", "new": "Tessa"}])

    def test_unchanged_fields_are_not_listed(self):
        self.client.post(self.url, self.form(student_email="tess@school.example", reason="Added from VASS"))
        (entry,) = logs(self.a, action="update")
        fields = [c["field"] for c in entry.changes]
        self.assertEqual(fields, ["Student email"])

    def test_delete_needs_a_reason(self):
        url = reverse("entity_delete", args=["students", self.stu.pk])
        self.client.post(url)
        with use_school(self.a):
            self.assertTrue(Student.objects.filter(pk=self.stu.pk).exists())
        self.client.post(url, {"reason": "Duplicate record"})
        with use_school(self.a):
            self.assertFalse(Student.objects.filter(pk=self.stu.pk).exists())
        (entry,) = logs(self.a, action="delete")
        self.assertEqual(entry.reason, "Duplicate record")
        self.assertIn({"field": "Surname", "old": "Tester", "new": ""}, entry.changes)

    def test_blank_spaces_do_not_count_as_a_reason(self):
        self.client.post(reverse("entity_delete", args=["students", self.stu.pk]), {"reason": "   "})
        with use_school(self.a):
            self.assertTrue(Student.objects.filter(pk=self.stu.pk).exists())

    def test_creating_needs_no_reason(self):
        r = self.client.post(reverse("entity_new", args=["students"]),
                             self.form(student_number="2", surname="New", first_name="Nia"))
        self.assertEqual(r.status_code, 302)

    def test_log_page_shows_reason_and_the_change(self):
        self.client.post(self.url, self.form(first_name="Tessa", reason="Parent corrected spelling"))
        page = self.client.get(reverse("audit_log"))
        self.assertContains(page, "Parent corrected spelling")
        self.assertContains(page, "Tessa")

    def test_log_never_shows_another_schools_entries(self):
        with use_school(self.b):
            AuditLog.objects.create(school=self.b, user=self.bed, action="update", model="student",
                                    object_id="1", summary="Other, Olly", reason="Secret B reason")
        self.assertNotContains(self.client.get(reverse("audit_log")), "Secret B reason")

    def test_diff_helper_handles_empty_and_dates(self):
        self.assertEqual(changelog.diff({"A": ""}, {"A": "x"}), [{"field": "A", "old": "", "new": "x"}])
        self.assertEqual(changelog.diff({"A": "x"}, {"A": "x"}), [])


class Notes(AccessBase):
    def test_editor_adds_a_note_and_it_is_logged(self):
        self.client.force_login(self.ed)
        r = self.client.post(reverse("note_new", args=[self.stu.pk]),
                             {"date": "2026-12-01", "source": "Mine", "text": "Late twice", "category": ""})
        self.assertEqual(r.status_code, 302)
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.get().created_by, self.ed)
        self.assertEqual(len(logs(self.a, action="create", model="student note")), 1)

    def test_editing_a_note_needs_a_reason(self):
        n = self.note()
        self.client.force_login(self.ed)
        url = reverse("note_edit", args=[self.stu.pk, n.pk])
        data = {"date": "2026-12-01", "source": "Mine", "text": "Edited", "category": ""}
        self.client.post(url, data)
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.get(pk=n.pk).text, "Missed two sessions")
        self.client.post(url, {**data, "reason": "Typo"})
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.get(pk=n.pk).text, "Edited")
        (entry,) = logs(self.a, action="update", model="student note")
        self.assertEqual(entry.reason, "Typo")

    def test_deleting_a_note_needs_a_reason(self):
        n = self.note()
        self.client.force_login(self.ed)
        url = reverse("note_delete", args=[self.stu.pk, n.pk])
        self.client.post(url)
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.count(), 1)
        self.client.post(url, {"reason": "Added to wrong student"})
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.count(), 0)

    def test_viewer_cannot_see_or_write_notes(self):
        n = self.note()
        self.client.force_login(self.vw)
        page = self.client.get(reverse("student_detail", args=[self.stu.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Missed two sessions")
        self.assertNotContains(page, "Add a note")
        self.assertEqual(self.client.get(reverse("note_new", args=[self.stu.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("note_delete", args=[self.stu.pk, n.pk]), {"reason": "x"}).status_code, 403)

    def test_view_notes_alone_reads_but_cannot_write(self):
        self.vw.extra_capabilities = ["view_notes"]
        self.vw.save()
        self.note()
        self.client.force_login(self.vw)
        page = self.client.get(reverse("student_detail", args=[self.stu.pk]))
        self.assertContains(page, "Missed two sessions")
        self.assertNotContains(page, "Add a note")
        self.assertEqual(self.client.get(reverse("note_new", args=[self.stu.pk])).status_code, 403)

    def test_other_school_cannot_reach_a_student_or_note(self):
        n = self.note()
        self.client.force_login(self.bed)
        self.assertEqual(self.client.get(reverse("student_detail", args=[self.stu.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("note_new", args=[self.stu.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("note_edit", args=[self.stu.pk, n.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("note_delete", args=[self.stu.pk, n.pk]), {"reason": "x"}).status_code, 404)

    def test_a_note_cannot_be_reached_through_a_different_student(self):
        with use_school(self.a):
            other = Student.objects.create(school=self.a, student_number="9", surname="Else", first_name="Al", year_level=10)
        n = self.note()
        self.client.force_login(self.ed)
        self.assertEqual(self.client.get(reverse("note_edit", args=[other.pk, n.pk])).status_code, 404)

    def test_provider_note_cannot_name_another_schools_provider(self):
        from .models import Provider
        with use_school(self.b):
            bp = Provider.objects.create(school=self.b, name="B Provider")
        self.client.force_login(self.ed)
        r = self.client.post(reverse("note_new", args=[self.stu.pk]),
                             {"date": "2026-12-01", "source": "Provider", "provider": bp.pk, "text": "x"})
        self.assertEqual(r.status_code, 200)       # form re-shown with an error, nothing saved
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.count(), 0)

    def test_my_own_note_cannot_name_a_provider(self):
        from .models import Provider
        with use_school(self.a):
            p = Provider.objects.create(school=self.a, name="A Provider")
        self.client.force_login(self.ed)
        r = self.client.post(reverse("note_new", args=[self.stu.pk]),
                             {"date": "2026-12-01", "source": "Mine", "provider": p.pk, "text": "x"})
        self.assertEqual(r.status_code, 200)

    def test_note_table_is_protected_by_row_level_security(self):
        self.note(self.a, self.stu, "A's note")
        self.note(self.b, self.b_stu, "B's note")
        with use_school(self.a):
            with connection.cursor() as c:
                c.execute("select text from core_studentnote")
                self.assertEqual([r[0] for r in c.fetchall()], ["A's note"])


class InviteGrant(AccessBase):
    def test_invite_can_grant_extra_features(self):
        from io import StringIO
        from django.core.management import call_command
        call_command("invite_user", email="fin@example.org", role="fees", school="Access A",
                     grant=["view_notes"], stdout=StringIO())
        u = User.objects.get(email="fin@example.org")
        self.assertEqual(u.caps, {"view_students", "view_enrolments", "view_course_counts", "view_notes"})
        call_command("invite_user", email="fin@example.org", role="fees", school="Access A",
                     grant=["view_activity"], stdout=StringIO())
        u.refresh_from_db()
        self.assertEqual(u.caps, {"view_students", "view_enrolments", "view_course_counts", "view_notes", "view_activity"})
