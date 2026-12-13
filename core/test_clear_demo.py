"""The clear_demo_data command: only ever removes the seeded demo colleges, and only with --yes."""
import io

from django.core.management import CommandError, call_command
from django.test import TestCase

from core.models import (AuditLog, Cluster, Course, Destination, Enrolment, Provider, School, Student, User,
                         UnitResult)
from core.tenancy import use_school


def run(*args):
    out = io.StringIO()
    call_command("clear_demo_data", *args, stdout=out)
    return out.getvalue()


class ClearDemo(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=io.StringIO())
        # a real school next to the demo ones, with its own person and records
        cls.real = School.objects.create(name="Real College")
        cls.real_user = User.objects.create(username="real@example.org", email="real@example.org",
                                            role="editor", school=cls.real)
        with use_school(cls.real):
            p = Provider.objects.create(school=cls.real, name="Real Provider")
            Course.objects.create(school=cls.real, code="REAL1", name="Real course")
            Student.objects.create(school=cls.real, student_number="R1", surname="Realname", first_name="Re",
                                   year_level="11")
        with use_school(cls.real):
            AuditLog.objects.create(school=cls.real, user=cls.real_user, action="create", model="Student",
                                    object_id="1", summary="real entry")

    def demo_schools(self):
        return School.objects.filter(name__startswith="Demo College")

    def test_seed_made_demo_data(self):
        self.assertEqual(self.demo_schools().count(), 3)
        self.assertTrue(Cluster.objects.filter(name="Demo Cluster").exists())

    def test_preview_deletes_nothing(self):
        text = run()
        self.assertIn("Preview only", text)
        self.assertIn("Demo College A", text)
        self.assertEqual(self.demo_schools().count(), 3)
        self.assertTrue(User.objects.filter(username="a.editor").exists())
        with use_school(School.objects.get(name="Demo College A")):
            self.assertTrue(Student.objects.exists())

    def test_yes_removes_all_demo_data(self):
        a = School.objects.get(name="Demo College A")
        a_id = a.pk
        with use_school(a):
            AuditLog.objects.create(school=a, action="create", model="Student", object_id="1", summary="demo entry")
        text = run("--yes")
        self.assertIn("Demo data removed", text)
        self.assertEqual(self.demo_schools().count(), 0)
        self.assertFalse(Cluster.objects.filter(name="Demo Cluster").exists())
        self.assertFalse(Destination.objects.filter(name__startswith="Demo").exists())
        self.assertFalse(User.objects.filter(username__regex=r"^[abc]\.").exists())
        self.assertFalse(User.objects.filter(username="bus.volunteer").exists())
        with use_school(a_id):
            self.assertFalse(AuditLog.objects.filter(school_id=a_id).exists())
        # nothing is left in any school-owned table for the deleted school, archived rows included
        from django.apps import apps
        from core.models import SchoolOwned
        with use_school(a_id):
            for m in apps.get_models():
                if issubclass(m, SchoolOwned) and not m._meta.abstract:
                    self.assertEqual(m._base_manager.filter(school_id=a_id).count(), 0, m.__name__)

    def test_real_school_is_untouched(self):
        run("--yes")
        self.assertTrue(School.objects.filter(name="Real College").exists())
        self.assertTrue(User.objects.filter(username="real@example.org").exists())
        with use_school(self.real):
            self.assertEqual(Student.objects.count(), 1)
            self.assertEqual(Provider.objects.count(), 1)
            self.assertEqual(Course.objects.count(), 1)
        with use_school(self.real):
            self.assertTrue(AuditLog.objects.filter(summary="real entry").exists())

    def test_stops_when_a_demo_college_has_a_real_login(self):
        a = School.objects.get(name="Demo College A")
        User.objects.create(username="someone@school.edu", email="someone@school.edu", role="editor", school=a)
        with self.assertRaises(CommandError) as cm:
            run("--yes")
        self.assertIn("someone@school.edu", str(cm.exception))
        self.assertEqual(self.demo_schools().count(), 3)
        self.assertTrue(User.objects.filter(username="a.editor").exists())

    def test_stops_when_demo_cluster_holds_a_real_school(self):
        School.objects.filter(pk=self.real.pk).update(cluster=Cluster.objects.get(name="Demo Cluster"))
        with self.assertRaises(CommandError):
            run("--yes")
        self.assertEqual(self.demo_schools().count(), 3)
        self.assertTrue(Cluster.objects.filter(name="Demo Cluster").exists())

    def test_stops_when_demo_cluster_has_a_real_login(self):
        c = Cluster.objects.get(name="Demo Cluster")
        User.objects.create(username="bus@real.org", email="bus@real.org", role=User.CLUSTER, cluster=c)
        with self.assertRaises(CommandError):
            run("--yes")
        self.assertEqual(self.demo_schools().count(), 3)

    def test_a_username_that_only_looks_like_a_demo_one_is_not_deleted(self):
        # same school, but not a seeded name -> must stop
        a = School.objects.get(name="Demo College A")
        User.objects.create(username="a.editor2", role="editor", school=a)
        with self.assertRaises(CommandError):
            run("--yes")
        # a seeded-style name on the WRONG school also stops
        User.objects.filter(username="a.editor2").delete()
        User.objects.create(username="b.editor", role="editor", school=a) if not User.objects.filter(username="b.editor").exists() else User.objects.filter(username="b.editor").update(school=a)
        with self.assertRaises(CommandError):
            run("--yes")
        self.assertEqual(self.demo_schools().count(), 3)

    def test_create_school_gives_an_empty_school(self):
        run("--yes", "--create-school", "Saint Test College")
        s = School.objects.get(name="Saint Test College")
        self.assertIsNone(s.cluster)
        self.assertEqual(s.enabled_features, [])
        with use_school(s):
            self.assertEqual(Student.objects.count(), 0)
            self.assertEqual(Provider.objects.count(), 0)
        self.assertEqual(User.objects.filter(school=s).count(), 0)

    def _own_login_in_a(self):
        a = School.objects.get(name="Demo College A")
        return User.objects.create(username="me@example.org", email="me@example.org", role="editor", school=a)

    def test_move_login_keeps_one_person_and_moves_them_to_the_new_school(self):
        self._own_login_in_a()
        text = run("--yes", "--create-school", "Saint Test College", "--move-login", "ME@example.org")
        self.assertIn("now belongs to it", text)
        self.assertEqual(self.demo_schools().count(), 0)
        s = School.objects.get(name="Saint Test College")
        me = User.objects.get(username="me@example.org")
        self.assertEqual(me.school_id, s.pk)
        self.assertEqual(me.role, "editor")
        self.assertEqual(User.objects.filter(school=s).count(), 1)
        with use_school(s):
            self.assertEqual(Student.objects.count(), 0)

    def test_move_login_preview_changes_nothing(self):
        me = self._own_login_in_a()
        text = run("--create-school", "Saint Test College", "--move-login", "me@example.org")
        self.assertIn("would be kept and moved", text)
        self.assertEqual(self.demo_schools().count(), 3)
        self.assertFalse(School.objects.filter(name="Saint Test College").exists())
        me.refresh_from_db()
        self.assertEqual(me.school.name, "Demo College A")

    def test_move_login_still_stops_for_any_other_real_login(self):
        self._own_login_in_a()
        a = School.objects.get(name="Demo College A")
        User.objects.create(username="other@school.edu", email="other@school.edu", role="editor", school=a)
        with self.assertRaises(CommandError) as cm:
            run("--yes", "--create-school", "Saint Test College", "--move-login", "me@example.org")
        self.assertIn("other@school.edu", str(cm.exception))
        self.assertEqual(self.demo_schools().count(), 3)
        self.assertFalse(School.objects.filter(name="Saint Test College").exists())

    def test_move_login_needs_a_new_school_and_a_demo_login(self):
        with self.assertRaises(CommandError):
            run("--yes", "--move-login", "a.editor")
        with self.assertRaises(CommandError):                       # a login in a real school is not movable
            run("--yes", "--create-school", "Saint Test College", "--move-login", "real@example.org")
        with self.assertRaises(CommandError):
            run("--yes", "--create-school", "Saint Test College", "--move-login", "nobody@example.org")
        self.assertEqual(self.demo_schools().count(), 3)
        self.assertTrue(User.objects.filter(username="real@example.org", school=self.real).exists())

    def test_create_school_needs_yes_and_does_not_create_on_preview(self):
        run("--create-school", "Saint Test College")
        self.assertFalse(School.objects.filter(name="Saint Test College").exists())

    def test_create_school_refuses_existing_or_demo_name_and_changes_nothing(self):
        for name in ("Real College", "real college", "Demo College B", "  "):
            with self.assertRaises(CommandError):
                run("--yes", "--create-school", name)
        self.assertEqual(self.demo_schools().count(), 3)

    def test_second_run_is_harmless(self):
        run("--yes")
        text = run("--yes")
        self.assertIn("no demo data", text.lower())
        self.assertTrue(School.objects.filter(name="Real College").exists())
        text = run()
        self.assertIn("no demo data", text.lower())

    def test_second_run_can_still_create_the_school(self):
        run("--yes")
        run("--yes", "--create-school", "Late College")
        self.assertTrue(School.objects.filter(name="Late College").exists())
        run("--yes")  # and repeating without it leaves it there
        self.assertTrue(School.objects.filter(name="Late College").exists())
