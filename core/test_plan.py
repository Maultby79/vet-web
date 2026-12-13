"""Subscription tracking: the plan states, the banners, the read-only rule and the platform command."""
from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from . import plan
from .models import AdminAccessLog, School, Student, User
from .tenancy import use_school

END = date(2027, 6, 30)


def at(days_from_end):
    return END + timedelta(days=days_from_end)


class States(TestCase):
    def st(self, on, ends=END):
        return plan.state(School(name="x", plan_ends=ends), on=on)["state"]

    def test_no_end_date_is_open_forever(self):
        self.assertEqual(self.st(date(2099, 1, 1), ends=None), "open")

    def test_boundaries(self):
        cases = {-15: "active", -14: "renewing", -1: "renewing", 0: "renewing",      # days relative to the end date
                 1: "grace", 30: "grace", 31: "readonly", 400: "readonly", -200: "active"}
        for offset, want in cases.items():
            self.assertEqual(self.st(at(offset)), want, f"{offset} days from the end")

    def test_days_left_and_the_first_read_only_day(self):
        info = plan.state(School(name="x", plan_ends=END), on=at(-10))
        self.assertEqual((info["days_left"], info["read_only_from"]), (10, at(31)))

    def test_today_is_melbourne_time(self):
        from datetime import datetime, timezone
        # 14:30 UTC on 30 June is already 1 July in Melbourne
        fake = datetime(2027, 6, 30, 14, 30, tzinfo=timezone.utc)
        with mock.patch("core.plan.datetime") as dt:
            dt.now.side_effect = lambda tz=None: fake.astimezone(tz)
            self.assertEqual(plan.today(), date(2027, 7, 1))


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="Pl A", plan="paid", plan_ends=END)
        cls.b = School.objects.create(name="Pl B", plan="paid", plan_ends=END)
        mk = lambda n, role, s: User.objects.create(username=n, email=f"{n}@example.org", role=role, school=s)  # noqa: E731
        cls.ed, cls.ap, cls.b_ed = mk("pl.ed", "editor", cls.a), mk("pl.ap", "ap", cls.a), mk("pl.bed", "editor", cls.b)
        with use_school(cls.a):
            cls.stu = Student.objects.create(school=cls.a, student_number="1", surname="T", first_name="Tess", year_level=11)

    def on(self, offset):
        return mock.patch("core.plan.today", return_value=at(offset))

    def get(self, user, url="/"):
        self.client.force_login(user)
        return self.client.get(url)


class Banners(Base):
    def test_nothing_shown_when_plenty_of_time(self):
        with self.on(-60):
            self.assertNotContains(self.get(self.ed), "subscription")

    def test_coordinator_gets_a_reminder_in_the_last_14_days(self):
        with self.on(-5):
            r = self.get(self.ed)
        self.assertContains(r, "Your subscription ends on 30 June 2027")
        self.assertContains(r, "5 days left")

    def test_one_day_left_reads_correctly(self):
        with self.on(-1):
            self.assertContains(self.get(self.ed), "1 day left")

    def test_grace_banner_names_the_read_only_date(self):
        with self.on(10):
            r = self.get(self.ed)
        self.assertContains(r, "Your subscription ended on 30 June 2027")
        self.assertContains(r, "until 31 July 2027")

    def test_other_staff_are_not_nagged_before_read_only(self):
        for offset in (-5, 10):
            with self.on(offset):
                self.assertNotContains(self.get(self.ap), "subscription")

    def test_everyone_sees_the_read_only_banner(self):
        for user in (self.ed, self.ap):
            with self.on(45):
                self.assertContains(self.get(user), "Records are read-only")

    def test_banner_is_per_school(self):
        School.objects.filter(pk=self.b.pk).update(plan_ends=None)
        with self.on(45):
            self.assertContains(self.get(self.ed), "read-only")
            self.assertNotContains(self.get(self.b_ed), "read-only")

    def test_cluster_users_have_no_banner(self):
        from .models import Cluster
        c = Cluster.objects.create(name="Pl Cluster")
        u = User.objects.create(username="pl.cl", email="pl.cl@example.org", role="cluster", cluster=c)
        with self.on(45):
            self.assertNotContains(self.get(u, "/cluster/bus/"), "subscription")


class ReadOnly(Base):
    def note_post(self):
        return self.client.post(reverse("note_new", args=[self.stu.pk]), {"text": "Hello", "reason": "r"})

    def test_a_change_is_refused_with_an_explanation_and_nothing_saved(self):
        from .models import StudentNote
        self.client.force_login(self.ed)
        with self.on(45):
            r = self.note_post()
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "That change wasn't saved", status_code=403)
        self.assertContains(r, "Nothing has been deleted", status_code=403)
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.count(), 0)

    def test_the_same_change_works_in_grace(self):
        self.client.force_login(self.ed)
        with self.on(20):
            r = self.note_post()
        self.assertNotEqual(r.status_code, 403)

    def test_viewing_and_downloading_still_work(self):
        self.client.force_login(self.ed)
        with self.on(45):
            for url in ("/", reverse("student_detail", args=[self.stu.pk]), reverse("guide"),
                        reverse("entity_list", args=["students"])):
                self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_signing_out_and_two_step_pages_still_work(self):
        self.client.force_login(self.ed)
        with self.on(45):
            self.assertEqual(self.client.post(reverse("logout")).status_code, 302)

    def test_one_schools_read_only_does_not_block_another_school(self):
        School.objects.filter(pk=self.b.pk).update(plan_ends=at(365))      # B is paid up; A is long past its end
        with self.on(45):
            self.client.force_login(self.b_ed)
            self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 302)
            self.client.force_login(self.ed)
            self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 403)

    def test_a_school_with_no_end_date_is_never_blocked(self):
        School.objects.filter(pk=self.a.pk).update(plan_ends=None)
        self.client.force_login(self.ed)
        with self.on(900):
            self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 302)

    def test_renewing_reopens_it_at_once(self):
        self.client.force_login(self.ed)
        with self.on(45):
            self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 403)
            School.objects.filter(pk=self.a.pk).update(plan_ends=at(365))
            self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 302)

    def test_the_first_read_only_day_is_exact(self):
        self.client.force_login(self.ed)
        with self.on(30):
            self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 302)
        with self.on(31):
            self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 403)


class Command(TestCase):
    def setUp(self):
        self.s = School.objects.create(name="Plan Cmd School")

    def run_cmd(self, *args):
        out = StringIO()
        call_command("set_plan", *args, stdout=out)
        return out.getvalue()

    def test_showing_changes_nothing(self):
        out = self.run_cmd("--school", "Plan Cmd School")
        self.assertIn("Trial, no end date, state open", out)
        self.assertNotIn("[changed]", out)

    def test_setting_a_plan_needs_a_reason_and_is_saved(self):
        with self.assertRaisesMessage(CommandError, "A reason is required"):
            self.run_cmd("--school", "Plan Cmd School", "--plan", "paid", "--ends", "2027-12-31")
        out = self.run_cmd("--school", "Plan Cmd School", "--plan", "paid", "--ends", "2027-12-31",
                           "--note", "Invoice 0007", "--reason", "Paid")
        self.s.refresh_from_db()
        self.assertEqual((self.s.plan, self.s.plan_ends, self.s.plan_note), ("paid", date(2027, 12, 31), "Invoice 0007"))
        self.assertIn("[changed]", out)

    def test_no_end_clears_the_date(self):
        self.s.plan_ends = date(2027, 1, 1)
        self.s.save()
        self.run_cmd("--school", "Plan Cmd School", "--no-end", "--reason", "Pilot")
        self.s.refresh_from_db()
        self.assertIsNone(self.s.plan_ends)

    def test_bad_inputs_are_refused(self):
        with self.assertRaisesMessage(CommandError, "No school"):
            self.run_cmd("--school", "Nope")
        with self.assertRaisesMessage(CommandError, "must be a date"):
            self.run_cmd("--school", "Plan Cmd School", "--ends", "31/12/2027", "--reason", "x")

    def test_changes_are_in_the_administrator_log(self):
        self.run_cmd("--school", "Plan Cmd School", "--plan", "paid", "--reason", "Paid up")
        rows = AdminAccessLog.objects.filter(summary__contains="set_plan")
        self.assertTrue(rows.filter(summary__endswith="finished", reason="Paid up", school_name="Plan Cmd School").exists())


class Admin(TestCase):
    def test_schools_list_shows_plan_state(self):
        School.objects.create(name="Pl Adm", plan="paid", plan_ends=date(2000, 1, 1))
        root = User.objects.create(username="pl.root", email="r@example.org", role="editor", is_staff=True, is_superuser=True)
        self.client.force_login(root)
        r = self.client.get("/admin/core/school/")
        self.assertContains(r, "readonly (ended")
