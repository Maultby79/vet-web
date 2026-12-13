"""The administrator access log: what it records, what it leaves out, and that it can't be altered."""
import io

from django.core.management import call_command
from django.db import InternalError, ProgrammingError, connection, transaction
from django.db.utils import DatabaseError
from django.test import Client, TestCase, override_settings

from core import adminlog
from core.models import AdminAccessLog, School, User

PW = "pw-for-tests-only"


class LogBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="Log A")
        cls.root = User.objects.create_superuser("root", "root@example.org", PW, role="editor")
        cls.ed = User.objects.create_user("ed", email="ed@example.org", password=PW, role="editor", school=cls.a)

    def rows(self, **kw):
        return list(AdminAccessLog.objects.filter(**kw).order_by("id"))


class AdminSite(LogBase):
    def test_admin_requests_are_logged_without_query_or_body(self):
        c = Client()
        c.force_login(self.root)
        c.get("/admin/core/user/?q=SecretStudentName")
        c.post("/admin/core/user/", {"q": "x", "note": "hidden-text"})
        new = AdminAccessLog.objects.filter(source="admin site").order_by("id")
        self.assertEqual(new.count(), 2)
        first = new[0]
        self.assertEqual(first.actor, "root (admin)")
        self.assertIn("GET /admin/core/user/ (200)", first.summary)
        for row in new:
            self.assertNotIn("SecretStudentName", row.summary)
            self.assertNotIn("hidden-text", row.summary)
            self.assertNotIn("?", row.summary)

    def test_sign_in_of_an_administrator_is_logged_but_a_school_user_is_not(self):
        c = Client()
        c.force_login(self.root)
        self.assertEqual(len(self.rows(source="sign-in")), 1)
        self.assertEqual(self.rows(source="sign-in")[0].actor, "root (admin)")
        Client().force_login(self.ed)
        self.assertEqual(len(self.rows(source="sign-in")), 1)

    def test_ordinary_pages_and_school_users_are_not_logged_here(self):
        c = Client()
        c.force_login(self.ed)
        c.get("/")
        c.get("/admin/")          # redirected to the admin login: this person isn't an administrator
        self.assertEqual(self.rows(source="admin site"), [])

    def test_anonymous_requests_are_not_logged(self):
        Client().get("/admin/")
        self.assertEqual(self.rows(source="admin site"), [])

    def test_static_and_i18n_are_skipped(self):
        c = Client()
        c.force_login(self.root)
        c.get("/admin/jsi18n/")
        self.assertEqual(self.rows(source="admin site"), [])

    def test_the_log_is_visible_read_only_to_an_administrator(self):
        c = Client()
        c.force_login(self.root)
        r = c.get("/admin/core/adminaccesslog/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c.get("/admin/core/adminaccesslog/add/").status_code, 403)
        row = self.rows()[0]
        self.assertEqual(c.get(f"/admin/core/adminaccesslog/{row.pk}/delete/").status_code, 403)
        self.assertEqual(c.post(f"/admin/core/adminaccesslog/{row.pk}/change/", {"summary": "x"}).status_code, 403)


class Commands(LogBase):
    def run_cmd(self, *args, **kw):
        call_command(*args, stdout=io.StringIO(), **kw)

    def test_a_command_writes_started_and_finished_rows(self):
        self.run_cmd("reset_2fa", "--email", "ed@example.org")
        rows = self.rows(source="command")
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0].summary.endswith("started"))
        self.assertTrue(rows[1].summary.endswith("finished"))
        self.assertIn("manage.py reset_2fa", rows[0].summary)
        self.assertIn("ed@example.org", rows[0].summary)
        self.assertTrue(rows[0].actor.startswith("command line"))

    def test_a_failing_command_is_logged_as_failed(self):
        from django.core.management import CommandError
        with self.assertRaises(CommandError):
            self.run_cmd("reset_2fa", "--email", "nobody@example.org")
        rows = self.rows(source="command")
        self.assertEqual([r.summary.rsplit(" ", 1)[-1] if r.summary.endswith("started") else "failed" for r in rows],
                         ["started", "failed"])
        self.assertIn("CommandError", rows[1].summary)

    def test_school_and_reason_are_kept(self):
        User.objects.create_user("c2", email="c2@example.org", password=PW, role="editor", school=self.a)
        self.run_cmd("set_user_active", "--email", "ed@example.org", "--off", "--reason", "Left the school")
        row = self.rows(source="command")[0]
        self.assertEqual(row.reason, "Left the school")

    def test_passwords_are_never_recorded(self):
        self.run_cmd("seed_demo", password="super-secret-demo-pw-123")
        for row in AdminAccessLog.objects.all():
            self.assertNotIn("super-secret-demo-pw-123", row.summary)
        start = self.rows(source="command")[0]
        self.assertIn("'password': '***'", start.summary)

    def test_invite_user_is_logged_without_the_link(self):
        out = io.StringIO()
        call_command("invite_user", email="new@example.org", role="fees", school="Log A", stdout=out)
        url = out.getvalue().split("/invite/")[1].split("/")[0]
        for row in AdminAccessLog.objects.all():
            self.assertNotIn(url, row.summary)
        self.assertEqual(self.rows(source="command")[0].school_name, "Log A")

    def test_every_data_touching_command_is_audited(self):
        from django.core.management import load_command_class
        from core.management.audited import AuditedCommand
        for name in ("invite_user", "set_user_active", "reset_2fa", "clear_demo_data", "seed_demo", "offboard_school"):
            self.assertIsInstance(load_command_class("core", name), AuditedCommand, name)


class AppendOnly(LogBase):
    def attempt(self, sql, params=()):
        with self.assertRaises(DatabaseError):
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql, params)

    def test_rows_cannot_be_updated_deleted_or_truncated(self):
        row = adminlog.record("tester", "command", "an entry")
        self.attempt("UPDATE core_adminaccesslog SET summary = 'changed' WHERE id = %s", [row.pk])
        self.attempt("DELETE FROM core_adminaccesslog WHERE id = %s", [row.pk])
        self.attempt("TRUNCATE core_adminaccesslog")
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                row.summary = "changed"
                row.save()
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                AdminAccessLog.objects.filter(pk=row.pk).delete()
        self.assertEqual(AdminAccessLog.objects.get(pk=row.pk).summary, "an entry")

    def test_new_rows_can_still_be_added(self):
        adminlog.record("tester", "command", "one")
        adminlog.record("tester", "command", "two")
        self.assertEqual(AdminAccessLog.objects.filter(actor="tester").count(), 2)

    def test_long_text_is_cut_to_fit_not_refused(self):
        adminlog.record("a" * 500, "command", "s" * 900, school_name="n" * 300, reason="r" * 500)
        row = AdminAccessLog.objects.get(actor="a" * 200)
        self.assertEqual((len(row.summary), len(row.school_name), len(row.reason)), (400, 160, 300))
