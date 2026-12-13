"""add_demo_logins: pilot logins with random passwords, only for a demo school, never half-done, never logged."""
import io
import re

from django.core.management import CommandError, call_command
from django.test import TestCase

from core.models import AdminAccessLog, School, User

LINE = re.compile(r"^LOGIN\s+(\S+)\s+(\S+)\s+\(", re.M)


def run(*args):
    out = io.StringIO()
    call_command("add_demo_logins", *args, stdout=out)
    return out.getvalue()


class DemoLogins(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.objects.create(name="Demo College Geelong")

    def test_makes_five_logins_with_their_own_working_passwords(self):
        text = run()
        found = LINE.findall(text)
        self.assertEqual(len(found), 5)
        self.assertEqual([u for u, _ in found], ["pilot1.editor", "pilot2.editor", "pilot3.ap", "pilot4.hoss", "pilot5.vass"])
        self.assertEqual(len({p for _, p in found}), 5)                      # no two alike
        for username, password in found:
            user = User.objects.get(username=username)
            self.assertTrue(user.check_password(password))
            self.assertEqual(user.school_id, self.school.pk)
            self.assertFalse(user.is_staff or user.is_superuser)
            self.assertNotEqual(user.password, password)                     # stored as a hash only
            self.assertGreaterEqual(len(password), 16)
        self.assertEqual(User.objects.get(username="pilot3.ap").role, "ap")

    def test_the_passwords_are_never_written_to_the_administrator_log(self):
        text = run()
        for _, password in LINE.findall(text):
            for row in AdminAccessLog.objects.all():
                self.assertNotIn(password, f"{row.summary} {row.reason}")

    def test_a_real_school_is_refused(self):
        School.objects.create(name="Saint Ignatius College")
        with self.assertRaisesMessage(CommandError, "only for a demo school"):
            run("--school", "Saint Ignatius College")
        self.assertFalse(User.objects.filter(username__startswith="pilot").exists())

    def test_an_unknown_school_is_refused(self):
        with self.assertRaisesMessage(CommandError, "no school called"):
            run("--school", "Demo Nowhere")

    def test_an_existing_username_means_nothing_is_changed(self):
        User.objects.create(username="pilot3.ap", role="ap", school=self.school)
        with self.assertRaisesMessage(CommandError, "already exist"):
            run()
        self.assertEqual(User.objects.filter(username__startswith="pilot").count(), 1)

    def test_a_bad_role_is_refused_and_roles_can_be_chosen(self):
        with self.assertRaisesMessage(CommandError, "Not understood"):
            run("--roles", "editor,wizard")
        self.assertFalse(User.objects.filter(username__startswith="pilot").exists())
        found = LINE.findall(run("--roles", "fees,operations"))
        self.assertEqual([u for u, _ in found], ["pilot1.fees", "pilot2.operations"])

    def test_cannot_make_a_cluster_or_superuser_login(self):
        with self.assertRaises(CommandError):
            run("--roles", "cluster")
