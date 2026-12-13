"""The password-locked backup: only the coordinator, locked for real, logged, and shown on the dashboard."""
import datetime
import io
import json
import zipfile

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from core import backup
from core.models import AuditLog, Course, Provider, School, Student, User
from core.tenancy import use_school

PASSWORD = "correct horse battery"


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="Backup College")
        cls.b = School.objects.create(name="Other College")
        mk = lambda name, role, school: User.objects.create_user(name, email=f"{name}@example.org", role=role,
                                                                 school=school, password="pw-for-tests-only")
        cls.ed, cls.ap, cls.fees = mk("bk.ed", "editor", cls.a), mk("bk.ap", "ap", cls.a), mk("bk.fees", "fees", cls.a)
        cls.other_ed = mk("bk.other", "editor", cls.b)
        for school, tag in ((cls.a, "Mine"), (cls.b, "Theirs")):
            with use_school(school):
                Provider.objects.create(school=school, name=f"{tag} Provider")
                Course.objects.create(school=school, code=f"{tag[:1]}C1", name=f"{tag} Course")
                Student.objects.create(school=school, student_number=f"{tag[:1]}1", surname=f"{tag}Surname",
                                       first_name="Pat", year_level="11",
                                       guardian_email="parent.abc123@example.invalid")

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    def logged(self, school=None):
        """Backup entries in this school's change log (read the way the app does, inside the school)."""
        school = school or self.a
        with use_school(school):
            return list(AuditLog.objects.filter(school=school, action="backup"))

    def status(self, school=None):
        school = school or self.a
        with use_school(school):
            return backup.status(school)

    def age(self, days):
        with use_school(self.a):
            AuditLog.objects.filter(action="backup").update(when=timezone.now() - datetime.timedelta(days=days))

    def download(self, user=None, password=PASSWORD, again=None):
        c = self.client_for(user or self.ed)
        return c.post(reverse("backup"), {"password": password, "password2": password if again is None else again})


class Locking(Base):
    def test_a_backup_opens_with_its_password_and_holds_only_that_school(self):
        r = self.download()
        self.assertEqual(r.status_code, 200)
        inner = backup.unlock(r.content, PASSWORD)
        z = zipfile.ZipFile(io.BytesIO(inner))
        self.assertIsNone(z.testzip())
        manifest = json.loads(z.read("manifest.json"))
        self.assertEqual(manifest["school"], "Backup College")
        text = z.read("core_student.csv").decode()
        self.assertIn("MineSurname", text)
        self.assertNotIn("TheirsSurname", text)

    def test_the_file_is_really_locked_not_just_renamed(self):
        data = self.download().content
        self.assertTrue(data.startswith(backup.MAGIC))
        for needle in (b"MineSurname", b"Backup College", b"PK\x03\x04", b"parent.abc123"):
            self.assertNotIn(needle, data)

    def test_wrong_password_and_damage_and_foreign_files_are_refused_with_a_plain_message(self):
        data = self.download().content
        with self.assertRaises(backup.BackupError) as cm:
            backup.unlock(data, "not the password at all")
        self.assertIn("password", str(cm.exception))
        flipped = bytearray(data)
        flipped[-5] ^= 1
        with self.assertRaises(backup.BackupError):
            backup.unlock(bytes(flipped), PASSWORD)
        with self.assertRaises(backup.BackupError) as cm:
            backup.unlock(b"just some other file", PASSWORD)
        self.assertIn("isn't a VET Coordinator backup", str(cm.exception))

    def test_each_backup_uses_a_fresh_salt_so_two_downloads_differ(self):
        self.assertNotEqual(self.download().content, self.download().content)

    def test_the_file_is_named_for_the_school_and_the_day_and_never_cached(self):
        r = self.download()
        self.assertIn(f"Backup-College-backup-{timezone.localdate().isoformat()}.vetbackup",
                      r["Content-Disposition"])
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertIn("no-store", r["Cache-Control"])


class Rules(Base):
    def test_a_short_or_mismatched_password_downloads_nothing_and_logs_nothing(self):
        for password, again in (("short", None), (PASSWORD, "something else entirely")):
            r = self.download(password=password, again=again)
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("attachment", r.get("Content-Disposition", ""))
            self.assertContains(r, "Download backup")
        self.assertEqual(self.logged(), [])

    def test_the_message_for_a_short_password_says_how_long(self):
        r = self.download(password="short")
        self.assertContains(r, f"at least {backup.MIN_PASSWORD} characters")

    def test_only_the_coordinator_can_open_the_page_or_download(self):
        for user in (self.ap, self.fees):
            c = self.client_for(user)
            self.assertEqual(c.get(reverse("backup")).status_code, 403, user.username)
            r = c.post(reverse("backup"), {"password": PASSWORD, "password2": PASSWORD})
            self.assertEqual(r.status_code, 403, user.username)
        self.assertEqual(Client().get(reverse("backup")).status_code, 302)       # signed out: sent to sign in
        self.assertEqual(self.logged(), [])

    def test_a_download_is_written_to_the_change_log_without_the_password(self):
        self.download()
        (entry,) = self.logged()
        self.assertEqual(entry.school, self.a)
        self.assertEqual(entry.user, self.ed)
        self.assertIn("backup downloaded", entry.summary)
        self.assertNotIn(PASSWORD, entry.summary + json.dumps(entry.changes) + entry.reason)

    def test_another_schools_coordinator_never_sees_this_schools_backup_time(self):
        self.download()
        self.assertEqual(self.logged(self.b), [])
        self.assertTrue(self.status(self.b)["never"])
        self.assertFalse(self.status()["never"])


class Dashboard(Base):
    def home(self, user):
        return self.client_for(user).get(reverse("home"))

    def test_the_coordinator_sees_the_panel_and_nobody_else_does(self):
        self.assertContains(self.home(self.ed), 'id="backup-panel"')
        self.assertContains(self.home(self.ed), "No backup yet")
        for user in (self.ap,):
            self.assertNotContains(self.home(user), 'id="backup-panel"')

    def test_after_a_download_the_panel_says_when_and_stops_nagging(self):
        self.download()
        r = self.home(self.ed)
        self.assertContains(r, "Last backup:")
        self.assertNotContains(r, "Time for a fresh one")
        self.assertFalse(self.status()["stale"])

    def test_after_a_week_the_panel_asks_for_a_fresh_backup(self):
        self.download()
        self.age(8)
        r = self.home(self.ed)
        self.assertContains(r, "Time for a fresh one")
        self.assertTrue(self.status()["stale"])
        self.age(6)
        self.assertNotContains(self.home(self.ed), "Time for a fresh one")

    def test_the_panel_is_the_last_thing_on_the_dashboard_and_the_menu_links_to_it(self):
        html = self.home(self.ed).content.decode()
        self.assertGreater(html.index('id="backup-panel"'), html.index("Quick actions"))
        self.assertIn(reverse("backup"), html)
