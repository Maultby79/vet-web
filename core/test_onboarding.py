"""The 'Getting started' checklist and the guide for new schools."""
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import onboarding, school_settings
from .models import School, Student, TwoFactor, User
from .tenancy import use_school


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="On A")
        cls.b = School.objects.create(name="On B")
        mk = lambda n, role, school: User.objects.create(username=n, email=f"{n}@example.org", role=role, school=school)  # noqa: E731
        cls.ed = mk("on.ed", "editor", cls.a)
        cls.ap = mk("on.ap", "ap", cls.a)
        cls.b_ed = mk("on.bed", "editor", cls.b)

    def get_home(self, user):
        self.client.force_login(user)
        with use_school(user.school):
            return self.client.get("/")

    def states(self, user):
        with use_school(user.school):
            return {s["key"]: s["done"] for s in onboarding.steps(user)}


class Steps(Base):
    def test_new_school_has_nothing_done(self):
        # the invited AP is a colleague, so use a school with only its coordinator
        s = self.states(self.b_ed)
        self.assertEqual(s, {"twofa": False, "import": False, "staff": False})

    def test_each_step_ticks_from_real_records(self):
        with use_school(self.b):
            Student.objects.create(school=self.b, student_number="1", surname="T", first_name="Tess", year_level=11)
        self.assertTrue(self.states(self.b_ed)["import"])
        User.objects.create(username="on.b2", email="on.b2@example.org", role="ap", school=self.b)
        self.assertTrue(self.states(self.b_ed)["staff"])
        TwoFactor.objects.create(user=self.b_ed, secret_enc="x")          # not confirmed yet: still not done
        self.assertFalse(self.states(self.b_ed)["twofa"])
        TwoFactor.objects.filter(user=self.b_ed).update(confirmed_at=timezone.now())
        self.assertTrue(self.states(self.b_ed)["twofa"])

    def test_another_schools_records_never_tick_my_steps(self):
        with use_school(self.a):
            Student.objects.create(school=self.a, student_number="1", surname="T", first_name="Tess", year_level=11)
        # school A has a student and a colleague (the AP); school B must still show nothing done
        self.assertEqual(self.states(self.b_ed), {"twofa": False, "import": False, "staff": False})
        self.assertTrue(self.states(self.ed)["import"] and self.states(self.ed)["staff"])

    def test_someone_elses_two_step_does_not_tick_mine(self):
        TwoFactor.objects.create(user=self.ap, secret_enc="x", confirmed_at=timezone.now())
        self.assertFalse(self.states(self.ed)["twofa"])

    def test_a_superuser_or_non_school_login_is_not_counted_as_a_colleague(self):
        User.objects.create(username="on.root", email="r@example.org", role="editor", school=self.b, is_superuser=True)
        self.assertFalse(self.states(self.b_ed)["staff"])

    def test_only_coordinators_get_steps(self):
        with use_school(self.a):
            self.assertEqual(onboarding.steps(self.ap), [])
            self.assertIsNone(onboarding.checklist(self.ap))


class Dashboard(Base):
    def test_coordinator_sees_the_checklist_with_progress(self):
        r = self.get_home(self.b_ed)
        self.assertContains(r, "Getting On B started")
        self.assertContains(r, "0 of 3 done")
        self.assertContains(r, reverse("student_upload"))
        self.assertContains(r, reverse("guide"))

    def test_checklist_message_changes_when_all_done(self):
        with use_school(self.b):
            Student.objects.create(school=self.b, student_number="1", surname="T", first_name="Tess", year_level=11)
        User.objects.create(username="on.b2", email="on.b2@example.org", role="ap", school=self.b)
        TwoFactor.objects.create(user=self.b_ed, secret_enc="x", confirmed_at=timezone.now())
        r = self.get_home(self.b_ed)
        self.assertContains(r, "You're set up")
        self.assertContains(r, "3 of 3 done")

    def test_other_roles_never_see_it(self):
        r = self.get_home(self.ap)
        self.assertNotContains(r, "started")
        self.assertNotContains(r, "Hide this")

    def test_hiding_it_sticks_and_only_for_that_school(self):
        self.client.force_login(self.b_ed)
        r = self.client.post(reverse("hide_setup"))
        self.assertRedirects(r, reverse("home"), fetch_redirect_response=False)
        self.b.refresh_from_db()
        self.assertTrue(school_settings.get(self.b)["setup_dismissed"])
        self.assertNotContains(self.get_home(self.b_ed), "Hide this")
        self.assertContains(self.get_home(self.ed), "Getting On A started")       # school A unaffected

    def test_hiding_needs_a_post_and_a_coordinator(self):
        self.client.force_login(self.b_ed)
        self.assertEqual(self.client.get(reverse("hide_setup")).status_code, 405)
        self.client.force_login(self.ap)
        self.assertEqual(self.client.post(reverse("hide_setup")).status_code, 403)
        self.a.refresh_from_db()
        self.assertFalse(school_settings.get(self.a)["setup_dismissed"])

    def test_hiding_keeps_the_schools_other_settings(self):
        school_settings.save(self.b, {"risk_attendance_alone": 65, "require_2fa_all": True})
        self.client.force_login(self.b_ed)
        self.client.post(reverse("hide_setup"))
        self.b.refresh_from_db()
        got = school_settings.get(self.b)
        self.assertEqual((got["risk_attendance_alone"], got["require_2fa_all"], got["setup_dismissed"]),
                         (65, True, True))


class GuidePage(Base):
    def test_anyone_signed_in_at_a_school_can_read_it(self):
        for u in (self.ed, self.ap):
            self.client.force_login(u)
            r = self.client.get(reverse("guide"))
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "On A")
            self.assertContains(r, "never sends email")

    def test_the_guide_needs_a_sign_in(self):
        self.client.logout()
        r = self.client.get(reverse("guide"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])

    def test_guide_link_is_in_the_menu(self):
        self.assertContains(self.get_home(self.ed), f'href="{reverse("guide")}"')

    def test_guide_states_the_real_invite_lifetime(self):
        from django.conf import settings
        self.client.force_login(self.ed)
        self.assertContains(self.client.get(reverse("guide")), f"works for {settings.INVITE_DAYS} days")
