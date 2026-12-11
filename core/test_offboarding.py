"""Removing a leaving school: hand-back first, exact-name confirmation, nothing else touched, everything logged."""
import datetime
import io
import json
import os
import stat
import tempfile
import zipfile

from django.core.management import CommandError, call_command
from django.test import TestCase

from core.models import (AdminAccessLog, AuditLog, Course, Enrolment, Provider, School, Student, TwoFactor, User)
from core.offboarding import remaining_rows
from core.tenancy import use_school
from core import changelog


def run(*args):
    out = io.StringIO()
    call_command("offboard_school", *args, stdout=out)
    return out.getvalue()


class Offboard(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.leaving = School.objects.create(name="Leaving College")
        cls.staying = School.objects.create(name="Staying College")
        cls.u1 = User.objects.create_user("lv1", email="lv1@example.org", password="pw-for-tests-only", role="editor",
                                          school=cls.leaving)
        cls.u2 = User.objects.create_user("lv2", email="lv2@example.org", password="pw-for-tests-only", role="fees",
                                          school=cls.leaving)
        cls.s1 = User.objects.create_user("st1", email="st1@example.org", password="pw-for-tests-only", role="editor",
                                          school=cls.staying)
        for school, tag in ((cls.leaving, "L"), (cls.staying, "S")):
            with use_school(school):
                p = Provider.objects.create(school=school, name=f"{tag} Provider")
                c = Course.objects.create(school=school, code=f"{tag}C1", name=f"{tag} Course")
                st = Student.objects.create(school=school, student_number=f"{tag}1", surname=f"{tag}Surname",
                                            first_name="Pat", year_level="11", usi="ABC123")
                changelog.record_changes(cls.u1 if tag == "L" else cls.s1, "create", model="student", object_id=st.pk,
                                         summary="created", changes=[])
        cls.pw_hash = cls.u1.password

    def tmp(self, name="out.zip"):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: [os.remove(os.path.join(d, f)) for f in os.listdir(d)] or os.rmdir(d))
        return os.path.join(d, name)

    def common(self, path, **extra):
        args = ["--school", "Leaving College", "--reason", "Contract ended", "--export", path]
        return args

    def test_preview_changes_nothing_and_writes_no_file(self):
        path = self.tmp()
        text = run(*self.common(path))
        self.assertIn("Preview only", text)
        self.assertIn("2 logins", text)
        self.assertTrue(School.objects.filter(name="Leaving College").exists())
        self.assertFalse(os.path.exists(path))

    def test_yes_without_the_exact_name_is_refused(self):
        path = self.tmp()
        for bad in (None, "leaving college", "Leaving College ", "Staying College"):
            args = self.common(path) + ["--yes"] + (["--confirm-name", bad] if bad is not None else [])
            with self.assertRaises(CommandError):
                run(*args)
        self.assertTrue(School.objects.filter(name="Leaving College").exists())
        self.assertFalse(os.path.exists(path))

    def test_export_then_delete(self):
        path = self.tmp()
        text = run(*self.common(path), "--confirm-name", "Leaving College", "--yes")
        self.assertIn("has been removed", text)
        self.assertFalse(School.objects.filter(name="Leaving College").exists())
        self.assertFalse(User.objects.filter(username__in=["lv1", "lv2"]).exists())
        self.assertEqual(remaining_rows(self.leaving.pk), 0)
        with use_school(self.leaving.pk):
            self.assertEqual(Student.objects.count(), 0)

    def test_export_holds_the_school_data_and_no_secrets(self):
        path = self.tmp()
        run(*self.common(path), "--confirm-name", "Leaving College", "--yes")
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            self.assertIn("README.txt", names)
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["school"], "Leaving College")
            students = z.read("core_student.csv").decode()
            self.assertIn("LSurname", students)
            self.assertNotIn("SSurname", " ".join(z.read(n).decode() for n in names if n.endswith(".csv")))
            self.assertEqual(manifest["files"]["core_student.csv"]["rows"], 1)
            self.assertEqual(manifest["files"]["core_user.csv"]["rows"], 2)
            self.assertIn("lv1@example.org", z.read("core_user.csv").decode())
            everything = " ".join(z.read(n).decode() for n in names)
            self.assertNotIn(self.pw_hash, everything)
            self.assertNotIn("password", z.read("core_user.csv").decode().splitlines()[0])
            self.assertIn("created", z.read("core_auditlog.csv").decode())

    def test_export_includes_archived_records(self):
        with use_school(self.leaving):
            st = Student.objects.get(student_number="L1")
            from core.models import CourseOffering
            off = CourseOffering.objects.create(school=self.leaving, course=Course.objects.get(code="LC1"),
                                                provider=Provider.objects.get(name="L Provider"),
                                                schedule_day="Monday", session="AM", ve_classification="VE2")
            e = Enrolment.objects.create(school=self.leaving, student=st, offering=off)
            Enrolment.everything.filter(pk=e.pk).update(archived_date=datetime.date(2026, 1, 1), archive_reason="Test")
            self.assertEqual(Enrolment.objects.count(), 0)         # hidden from the normal manager
        path = self.tmp()
        run(*self.common(path), "--confirm-name", "Leaving College", "--yes")
        with zipfile.ZipFile(path) as z:
            self.assertEqual(json.loads(z.read("manifest.json"))["files"]["core_enrolment.csv"]["rows"], 1)

    def test_the_file_is_private_and_never_overwritten(self):
        path = self.tmp()
        run(*self.common(path), "--confirm-name", "Leaving College", "--yes")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        School.objects.create(name="Another Leaving")
        with self.assertRaises(CommandError):
            run("--school", "Another Leaving", "--reason", "x", "--export", path, "--confirm-name",
                "Another Leaving", "--yes")
        self.assertTrue(School.objects.filter(name="Another Leaving").exists())

    def test_the_export_function_itself_never_overwrites(self):
        from core.offboarding import export_school
        path = self.tmp()
        with open(path, "w") as f:
            f.write("precious")
        with self.assertRaises(FileExistsError):
            export_school(self.leaving, path)
        with open(path) as f:
            self.assertEqual(f.read(), "precious")

    def test_bad_export_paths_are_refused_before_anything_happens(self):
        for bad in ("/no/such/folder/x.zip", self.tmp("x.txt")):
            with self.assertRaises(CommandError):
                run("--school", "Leaving College", "--reason", "x", "--export", bad,
                    "--confirm-name", "Leaving College", "--yes")
        self.assertTrue(School.objects.filter(name="Leaving College").exists())

    def test_the_other_school_is_untouched(self):
        run(*self.common(self.tmp()), "--confirm-name", "Leaving College", "--yes")
        self.assertTrue(User.objects.filter(username="st1").exists())
        with use_school(self.staying):
            self.assertEqual(Student.objects.count(), 1)
            self.assertEqual(Provider.objects.count(), 1)
            self.assertEqual(AuditLog.objects.filter(school=self.staying).count(), 1)

    def test_no_export_needs_to_be_explicit_and_works(self):
        with self.assertRaises(CommandError):
            run("--school", "Leaving College", "--reason", "x", "--confirm-name", "Leaving College", "--yes")
        self.assertTrue(School.objects.filter(name="Leaving College").exists())
        text = run("--school", "Leaving College", "--reason", "School declined its data", "--no-export",
                   "--confirm-name", "Leaving College", "--yes")
        self.assertIn("has been removed", text)
        self.assertFalse(School.objects.filter(name="Leaving College").exists())

    def test_reason_is_required(self):
        with self.assertRaises(CommandError):
            run("--school", "Leaving College", "--reason", "  ", "--no-export", "--confirm-name",
                "Leaving College", "--yes")
        self.assertTrue(School.objects.filter(name="Leaving College").exists())

    def test_unknown_demo_and_admin_schools_are_refused(self):
        with self.assertRaises(CommandError):
            run("--school", "Nowhere College", "--reason", "x", "--no-export")
        School.objects.create(name="Demo College A")
        with self.assertRaises(CommandError):
            run("--school", "Demo College A", "--reason", "x", "--no-export")
        User.objects.create_superuser("rootx", "rootx@example.org", "pw-for-tests-only", school=self.leaving, role="editor")
        with self.assertRaises(CommandError):
            run("--school", "Leaving College", "--reason", "x", "--no-export")
        self.assertTrue(School.objects.filter(name="Leaving College").exists())

    def test_the_run_is_in_the_administrator_log_without_student_names(self):
        run(*self.common(self.tmp("handback.zip")), "--confirm-name", "Leaving College", "--yes")
        rows = list(AdminAccessLog.objects.filter(source="command").order_by("id"))
        summaries = " | ".join(r.summary for r in rows)
        self.assertIn("offboard_school", summaries)
        self.assertIn("School removed: 2 logins", summaries)
        self.assertIn("handback.zip", summaries)
        self.assertNotIn("LSurname", summaries)
        done = [r for r in rows if r.summary.startswith("School removed")][0]
        self.assertEqual(done.school_name, "Leaving College")
        self.assertEqual(done.reason, "Contract ended")

    def test_their_two_step_setup_goes_too(self):
        TwoFactor.objects.create(user=self.u1, secret_enc="x", confirmed_at=None)
        run(*self.common(self.tmp()), "--confirm-name", "Leaving College", "--yes")
        self.assertFalse(TwoFactor.objects.filter(user_id=self.u1.pk).exists())
