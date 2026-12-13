"""Second step after sign-in: who is asked, how codes are checked, and what an unverified session can reach."""
import datetime
import io
import time
from unittest import mock

import pyotp
from django.core import checks
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import twofactor
from core.models import AuditLog, School, TwoFactor, User
from core.tenancy import use_school


def now_code(secret, offset=0):
    return pyotp.TOTP(secret).at(time.time() + offset)


@override_settings(TWOFA_ENFORCED=True)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="TF A")
        cls.b = School.objects.create(name="TF B")
        mk = lambda name, role, school, **kw: User.objects.create(username=name, email=f"{name}@example.org",
                                                                  role=role, school=school, **kw)
        cls.ed = mk("a.ed", "editor", cls.a)
        cls.ap = mk("a.ap", "ap", cls.a)
        cls.b_ap = mk("b.ap", "ap", cls.b)
        cls.b_ed = mk("b.ed", "editor", cls.b)
        cls.admin = User.objects.create(username="root", email="root@example.org", role="editor",
                                        is_superuser=True, is_staff=True)

    def setUp(self):
        self.flush()

    def flush(self):
        from django.contrib.messages import get_messages  # noqa: F401

    def enrol(self, user):
        """Give this user a confirmed authenticator; returns (secret, recovery codes)."""
        secret = pyotp.random_base32()
        codes = twofactor.new_recovery_codes()
        TwoFactor.objects.create(user=user, secret_enc=twofactor.encrypt_secret(secret), confirmed_at=timezone.now(),
                                 recovery_hashes=[twofactor._hash_recovery(twofactor._normalise(c)) for c in codes])
        return secret, codes

    def signed_in(self, user):
        c = Client()
        c.force_login(user)
        return c

    def verified(self, user, secret):
        c = self.signed_in(user)
        r = c.post(reverse("twofa_verify"), {"code": now_code(secret)})
        self.assertEqual(r.status_code, 302)
        return c


class WhoIsAsked(Base):
    def test_coordinator_is_sent_to_setup(self):
        r = self.signed_in(self.ed).get("/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith(reverse("twofa_setup")))
        self.assertIn("next=/", r["Location"])

    def test_platform_admin_is_asked_even_without_a_school(self):
        r = self.signed_in(self.admin).get("/admin/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith(reverse("twofa_setup")))

    def test_ordinary_staff_are_not_asked(self):
        self.assertEqual(self.signed_in(self.ap).get("/").status_code, 200)

    def test_enrolled_person_is_sent_to_verify(self):
        self.enrol(self.ed)
        r = self.signed_in(self.ed).get("/")
        self.assertTrue(r["Location"].startswith(reverse("twofa_verify")))

    def test_off_when_not_enforced(self):
        with override_settings(TWOFA_ENFORCED=False):
            self.assertEqual(self.signed_in(self.ed).get("/").status_code, 200)

    def test_cluster_coordinator_not_asked(self):
        from core.models import Cluster
        cl = Cluster.objects.create(name="TF Cluster")
        u = User.objects.create(username="cl", role="cluster", cluster=cl)
        r = self.signed_in(u).get("/")
        self.assertNotIn("/2fa/", r.get("Location", ""))
        self.assertFalse(twofactor.is_required(u))

    def test_unverified_session_reaches_only_the_two_step_pages_and_sign_out(self):
        self.enrol(self.ed)
        c = self.signed_in(self.ed)
        for url in ("/", "/security/", "/students/", "/admin/", "/at-risk/", "/import/"):
            r = c.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertTrue(r["Location"].startswith(reverse("twofa_verify")), url)
        self.assertEqual(c.get(reverse("twofa_verify")).status_code, 200)
        self.assertEqual(c.post(reverse("logout")).status_code, 302)

    def test_unverified_session_cannot_post_to_the_security_actions(self):
        self.enrol(self.ed)
        c = self.signed_in(self.ed)
        for name in ("twofa_policy", "twofa_disable", "twofa_new_codes"):
            r = c.post(reverse(name), {"require_all": "on", "reason": "x", "code": "123456"})
            self.assertTrue(r["Location"].startswith(reverse("twofa_verify")), name)
        self.assertFalse(School.objects.get(pk=self.a.pk).settings.get("require_2fa_all"))

    def test_post_is_redirected_without_next(self):
        c = self.signed_in(self.ed)
        r = c.post("/students/new/", {})
        self.assertEqual(r["Location"], reverse("twofa_setup"))


class Setup(Base):
    def go(self, user=None):
        c = self.signed_in(user or self.ed)
        r = c.get(reverse("twofa_setup"))
        self.assertContains(r, "<svg")
        return c, c.session["twofa_pending"]

    def test_the_picture_is_boxed_in_and_the_page_says_how_to_scan_it(self):
        c, secret = self.go()
        html = c.get(reverse("twofa_setup")).content.decode()
        self.assertIn("#qr-box svg{display:block;width:100%;height:100%}", html)      # the QR can't spill over the key
        self.assertIn('id="qr-box" style="width:220px;height:220px', html)
        self.assertIn("Scan a QR code", html)
        self.assertIn("ordinary camera", html)
        spaced = " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))
        self.assertIn(spaced, html)                                                    # the key is shown in groups of four
        self.assertNotIn(f">{secret}<", html)

    def test_wrong_code_does_not_enrol(self):
        c, secret = self.go()
        r = c.post(reverse("twofa_setup"), {"code": "000000"})
        self.assertContains(r, "didn&#x27;t match")
        self.assertFalse(TwoFactor.objects.filter(user=self.ed).exists())
        self.assertEqual(c.get("/").status_code, 302)

    def test_right_code_enrols_and_shows_recovery_codes_once(self):
        c, secret = self.go()
        r = c.post(reverse("twofa_setup"), {"code": now_code(secret), "next": "/students/"})
        self.assertEqual(r.status_code, 200)
        codes = r.context["codes"]
        self.assertEqual(len(codes), 10)
        self.assertEqual(len(set(codes)), 10)
        self.assertEqual(c.get("/").status_code, 200)           # passed the check for this sign-in
        tf = TwoFactor.objects.get(user=self.ed)
        self.assertIsNotNone(tf.confirmed_at)
        # nothing readable in the database
        self.assertNotIn(secret, tf.secret_enc)
        self.assertEqual(twofactor.decrypt_secret(tf.secret_enc), secret)
        for code in codes:
            self.assertNotIn(code, str(tf.recovery_hashes))
            self.assertNotIn(code.replace("-", ""), str(tf.recovery_hashes))
        self.assertEqual(len(tf.recovery_hashes), 10)
        # the page can't be replayed: a second visit goes to the security page
        self.assertRedirects(c.get(reverse("twofa_setup")), reverse("security"))

    def test_setup_code_cannot_be_reused_at_next_sign_in(self):
        c, secret = self.go()
        code = now_code(secret)
        c.post(reverse("twofa_setup"), {"code": code})
        c2 = self.signed_in(self.ed)
        r = c2.post(reverse("twofa_verify"), {"code": code})
        self.assertContains(r, "didn&#x27;t match")

    def test_secret_is_per_person_and_reused_across_page_reloads(self):
        c, secret = self.go()
        self.assertEqual(c.get(reverse("twofa_setup")).context["secret"], secret)
        _c2, other = self.go(self.admin)
        self.assertNotEqual(secret, other)

    def test_setup_is_audited_for_a_school_user_and_skipped_for_the_platform_admin(self):
        c, secret = self.go()
        c.post(reverse("twofa_setup"), {"code": now_code(secret)})
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(model="two-step sign-in", summary__contains="switched on").exists())
        c2, s2 = self.go(self.admin)
        r = c2.post(reverse("twofa_setup"), {"code": now_code(s2)})
        self.assertEqual(r.status_code, 200)

    def test_next_cannot_leave_the_site(self):
        secret, _ = self.enrol(self.ed)
        c = self.signed_in(self.ed)
        r = c.post(reverse("twofa_verify"), {"code": now_code(secret), "next": "https://evil.example/x"})
        self.assertEqual(r["Location"], "/")
        c = self.signed_in(self.ed)
        r = c.post(reverse("twofa_verify"), {"code": now_code(secret, 30), "next": "//evil.example/x"})
        self.assertEqual(r["Location"], "/")


class Verify(Base):
    def test_right_code_passes_and_next_is_followed(self):
        secret, _ = self.enrol(self.ed)
        c = self.signed_in(self.ed)
        r = c.post(reverse("twofa_verify"), {"code": now_code(secret), "next": "/students/"})
        self.assertEqual(r["Location"], "/students/")
        self.assertEqual(c.get("/").status_code, 200)

    def test_gate_remembers_where_you_were_going(self):
        self.enrol(self.ed)
        r = self.signed_in(self.ed).get("/students/?q=ab")
        self.assertIn("next=/students/%3Fq%3Dab", r["Location"])

    def test_wrong_code_fails(self):
        self.enrol(self.ed)
        c = self.signed_in(self.ed)
        r = c.post(reverse("twofa_verify"), {"code": "123456"})
        self.assertContains(r, "didn&#x27;t match")
        self.assertEqual(c.get("/").status_code, 302)

    def test_codes_with_spaces_work(self):
        secret, _ = self.enrol(self.ed)
        code = now_code(secret)
        c = self.signed_in(self.ed)
        r = c.post(reverse("twofa_verify"), {"code": f"{code[:3]} {code[3:]}"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/").status_code, 200)

    def test_a_code_works_once(self):
        secret, _ = self.enrol(self.ed)
        code = now_code(secret)
        self.assertEqual(self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": code}).status_code, 302)
        r = self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": code})
        self.assertEqual(r.status_code, 200)

    def test_an_older_step_than_the_last_used_is_refused(self):
        secret, _ = self.enrol(self.ed)
        self.assertEqual(self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": now_code(secret, 30)}).status_code, 302)
        r = self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": now_code(secret, -30)})
        self.assertEqual(r.status_code, 200)

    def test_a_code_far_from_now_is_refused(self):
        secret, _ = self.enrol(self.ed)
        r = self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": now_code(secret, 300)})
        self.assertEqual(r.status_code, 200)

    def test_recovery_code_works_once(self):
        _secret, codes = self.enrol(self.ed)
        c = self.signed_in(self.ed)
        self.assertEqual(c.post(reverse("twofa_verify"), {"code": codes[0].upper()}).status_code, 302)
        self.assertEqual(len(TwoFactor.objects.get(user=self.ed).recovery_hashes), 9)
        r = self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": codes[0]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": codes[1]}).status_code, 302)

    def test_five_wrong_tries_lock_even_the_right_code(self):
        secret, _ = self.enrol(self.ed)
        c = self.signed_in(self.ed)
        for _ in range(5):
            c.post(reverse("twofa_verify"), {"code": "111111"})
        r = c.post(reverse("twofa_verify"), {"code": now_code(secret)})
        self.assertContains(r, "Too many wrong tries")
        self.assertEqual(c.get("/").status_code, 302)
        TwoFactor.objects.filter(user=self.ed).update(locked_until=timezone.now() - datetime.timedelta(seconds=1))
        r = c.post(reverse("twofa_verify"), {"code": now_code(secret)})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(TwoFactor.objects.get(user=self.ed).failures, 0)

    def test_four_wrong_tries_do_not_lock(self):
        secret, _ = self.enrol(self.ed)
        c = self.signed_in(self.ed)
        for _ in range(4):
            c.post(reverse("twofa_verify"), {"code": "111111"})
        self.assertEqual(c.post(reverse("twofa_verify"), {"code": now_code(secret)}).status_code, 302)

    def test_lock_is_per_person(self):
        secret, _ = self.enrol(self.ed)
        s2, _ = self.enrol(self.b_ed)
        c = self.signed_in(self.ed)
        for _ in range(5):
            c.post(reverse("twofa_verify"), {"code": "111111"})
        self.assertEqual(self.signed_in(self.b_ed).post(reverse("twofa_verify"), {"code": now_code(s2)}).status_code, 302)

    def test_a_new_sign_in_must_pass_again(self):
        secret, _ = self.enrol(self.ed)
        c = self.verified(self.ed, secret)
        self.assertEqual(c.get("/").status_code, 200)
        c.force_login(self.ed)
        self.assertEqual(c.get("/").status_code, 302)

    def test_passing_for_one_person_does_not_pass_another(self):
        secret, _ = self.enrol(self.ed)
        self.enrol(self.b_ed)
        c = self.verified(self.ed, secret)
        c.logout()
        c.force_login(self.b_ed)
        self.assertEqual(c.get("/").status_code, 302)

    def test_unusable_secret_fails_cleanly(self):
        self.enrol(self.ed)
        TwoFactor.objects.filter(user=self.ed).update(secret_enc="not-a-valid-token")
        r = self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": "123456"})
        self.assertEqual(r.status_code, 200)

    def test_different_key_cannot_read_the_secret(self):
        secret, _ = self.enrol(self.ed)
        tf = TwoFactor.objects.get(user=self.ed)
        with override_settings(TWOFA_KEY="another-key"):
            self.assertIsNone(twofactor.decrypt_secret(tf.secret_enc))

    def test_already_passed_verify_page_just_continues(self):
        secret, _ = self.enrol(self.ed)
        c = self.verified(self.ed, secret)
        self.assertEqual(c.get(reverse("twofa_verify") + "?next=/students/")["Location"], "/students/")


class SecurityPage(Base):
    def test_page_shows_status(self):
        secret, _ = self.enrol(self.ed)
        c = self.verified(self.ed, secret)
        r = c.get(reverse("security"))
        self.assertContains(r, "10</strong> recovery codes left")
        self.assertContains(r, "can't be switched off")

    def test_new_codes_need_a_current_code_and_replace_the_old(self):
        secret, old = self.enrol(self.ed)
        c = self.verified(self.ed, secret)
        r = c.post(reverse("twofa_new_codes"), {"code": "000000"})
        self.assertRedirects(r, reverse("security"))
        self.assertEqual(TwoFactor.objects.get(user=self.ed).recovery_hashes,
                         [twofactor._hash_recovery(twofactor._normalise(x)) for x in old])
        r = c.post(reverse("twofa_new_codes"), {"code": now_code(secret, 30)})
        new = r.context["codes"]
        self.assertEqual(len(new), 10)
        self.assertFalse(set(new) & set(old))
        self.assertEqual(self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": old[0]}).status_code, 200)
        self.assertEqual(self.signed_in(self.ed).post(reverse("twofa_verify"), {"code": new[0]}).status_code, 302)

    def test_a_recovery_code_cannot_authorise_new_codes(self):
        secret, old = self.enrol(self.ed)
        c = self.verified(self.ed, secret)
        c.post(reverse("twofa_new_codes"), {"code": old[0]})
        self.assertEqual(TwoFactor.objects.get(user=self.ed).recovery_hashes,
                         [twofactor._hash_recovery(twofactor._normalise(x)) for x in old])

    def test_coordinator_cannot_switch_off(self):
        secret, _ = self.enrol(self.ed)
        c = self.verified(self.ed, secret)
        c.post(reverse("twofa_disable"), {"code": now_code(secret, 30)})
        self.assertTrue(TwoFactor.objects.filter(user=self.ed).exists())

    def test_voluntary_person_can_turn_it_on_then_off(self):
        t0 = time.time()

        def at(offset):
            return mock.patch("core.twofactor.time.time", return_value=t0 + offset)

        c = self.signed_in(self.ap)
        with at(0):
            c.get(reverse("twofa_setup"))
            secret = c.session["twofa_pending"]
            c.post(reverse("twofa_setup"), {"code": pyotp.TOTP(secret).at(t0)})
        # every later sign-in is checked
        with at(30):
            self.assertEqual(self.signed_in(self.ap).get("/")["Location"].split("?")[0], reverse("twofa_verify"))
            c = self.signed_in(self.ap)
            c.post(reverse("twofa_verify"), {"code": pyotp.TOTP(secret).at(t0 + 30)})
            self.assertEqual(c.get("/").status_code, 200)
        with at(60):
            c.post(reverse("twofa_disable"), {"code": "000000"})
            self.assertTrue(TwoFactor.objects.filter(user=self.ap).exists())
            c.post(reverse("twofa_disable"), {"code": pyotp.TOTP(secret).at(t0 + 30)})   # already used: refused
            self.assertTrue(TwoFactor.objects.filter(user=self.ap).exists())
            c.post(reverse("twofa_disable"), {"code": pyotp.TOTP(secret).at(t0 + 60)})
            self.assertFalse(TwoFactor.objects.filter(user=self.ap).exists())
            self.assertEqual(self.signed_in(self.ap).get("/").status_code, 200)

    def test_other_people_cannot_be_changed(self):
        s_ed, _ = self.enrol(self.ed)
        s_ap, _ = self.enrol(self.ap)
        c = self.verified(self.ed, s_ed)
        c.post(reverse("twofa_disable"), {"code": now_code(s_ap, 30), "user": self.ap.pk})
        self.assertTrue(TwoFactor.objects.filter(user=self.ap).exists())


class SchoolPolicy(Base):
    def coordinator(self, user=None):
        user = user or self.ed
        secret, _ = self.enrol(user)
        return self.verified(user, secret)

    def test_coordinator_requires_it_for_all_staff_with_a_reason(self):
        c = self.coordinator()
        r = c.post(reverse("twofa_policy"), {"require_all": "on", "reason": ""})
        self.assertRedirects(r, reverse("security"))
        self.assertFalse(School.objects.get(pk=self.a.pk).settings.get("require_2fa_all"))
        c.post(reverse("twofa_policy"), {"require_all": "on", "reason": "Student data"})
        self.assertTrue(School.objects.get(pk=self.a.pk).settings["require_2fa_all"])
        with use_school(self.a):
            e = AuditLog.objects.get(model="two-step policy")
        self.assertEqual(e.reason, "Student data")
        self.assertEqual(e.changes, [{"field": "Require for all staff", "old": "No", "new": "Yes"}])

    def test_it_then_applies_to_that_school_only(self):
        c = self.coordinator()
        c.post(reverse("twofa_policy"), {"require_all": "on", "reason": "Student data"})
        r = self.signed_in(self.ap).get("/")
        self.assertTrue(r["Location"].startswith(reverse("twofa_setup")))
        self.assertEqual(self.signed_in(self.b_ap).get("/").status_code, 200)

    def test_switching_it_off_again(self):
        c = self.coordinator()
        c.post(reverse("twofa_policy"), {"require_all": "on", "reason": "On"})
        c.post(reverse("twofa_policy"), {"reason": "Off again"})
        self.assertEqual(self.signed_in(self.ap).get("/").status_code, 200)
        with use_school(self.a):
            self.assertEqual(AuditLog.objects.filter(model="two-step policy").count(), 2)

    def test_unchanged_setting_logs_nothing(self):
        c = self.coordinator()
        c.post(reverse("twofa_policy"), {"reason": "Same"})
        with use_school(self.a):
            self.assertFalse(AuditLog.objects.filter(model="two-step policy").exists())

    def test_only_the_coordinator_can_change_it(self):
        secret, _ = self.enrol(self.ap)
        c = self.verified(self.ap, secret)
        c.post(reverse("twofa_policy"), {"require_all": "on", "reason": "x"})
        self.assertFalse(School.objects.get(pk=self.a.pk).settings.get("require_2fa_all"))
        self.assertNotContains(c.get(reverse("security")), "For your school")

    def test_a_coordinator_cannot_change_another_schools_policy(self):
        c = self.coordinator()
        c.post(reverse("twofa_policy"), {"require_all": "on", "reason": "x", "school": self.b.pk})
        self.assertFalse(School.objects.get(pk=self.b.pk).settings.get("require_2fa_all"))

    def test_policy_overrides_a_recent_not_needed_answer_after_it_expires(self):
        c = self.signed_in(self.ap)
        self.assertEqual(c.get("/").status_code, 200)              # remembered as "not needed"
        s = School.objects.get(pk=self.a.pk)
        s.settings = {"require_2fa_all": True}
        s.save()
        self.assertEqual(c.get("/").status_code, 200)              # still inside the short memory
        session = c.session
        session[twofactor.EXEMPT_KEY] = [self.ap.pk, time.time() - 1]
        session.save()
        self.assertEqual(c.get("/").status_code, 302)

    def test_a_not_needed_answer_is_only_remembered_for_a_few_minutes(self):
        c = self.signed_in(self.ap)
        c.get("/")
        who, until = c.session[twofactor.EXEMPT_KEY]
        self.assertEqual(who, self.ap.pk)
        self.assertLessEqual(until - time.time(), 305)
        self.assertGreater(until - time.time(), 0)

    def test_security_page_shows_policy_to_the_coordinator(self):
        c = self.coordinator()
        self.assertContains(c.get(reverse("security")), "Require it for all staff")


class ResetCommand(Base):
    def test_reset_lets_them_start_again(self):
        self.enrol(self.ed)
        out = io.StringIO()
        call_command("reset_2fa", "--email", "A.ED@example.org", stdout=out)
        self.assertIn("Reset", out.getvalue())
        self.assertFalse(TwoFactor.objects.filter(user=self.ed).exists())
        r = self.signed_in(self.ed).get("/")
        self.assertTrue(r["Location"].startswith(reverse("twofa_setup")))
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(summary__contains="reset by the platform").exists())

    def test_reset_for_a_platform_admin_and_for_someone_without_it(self):
        self.enrol(self.admin)
        call_command("reset_2fa", "--email", "root@example.org", stdout=io.StringIO())
        self.assertFalse(TwoFactor.objects.filter(user=self.admin).exists())
        out = io.StringIO()
        call_command("reset_2fa", "--email", "root@example.org", stdout=out)
        self.assertIn("no two-step", out.getvalue())

    def test_unknown_email(self):
        from django.core.management import CommandError
        with self.assertRaises(CommandError):
            call_command("reset_2fa", "--email", "nobody@example.org", stdout=io.StringIO())


class DeployCheck(TestCase):
    def test_warns_when_off(self):
        with override_settings(TWOFA_ENFORCED=False):
            self.assertEqual([m.id for m in twofactor.twofa_check(None)], ["core.W001"])
        with override_settings(TWOFA_ENFORCED=True):
            self.assertEqual(twofactor.twofa_check(None), [])


class AtRiskRestoreKeepsOtherSettings(Base):
    def test_restoring_at_risk_levels_leaves_email_pattern_and_2fa_alone(self):
        from core import school_settings
        school_settings.save(self.a, {"email_pattern": "{first}.{surname}@x.org", "require_2fa_all": True,
                                      "risk_min_sessions": 7})
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results", "view_attendance", "view_at_risk"])
        secret, _ = self.enrol(self.ed)
        c = self.verified(self.ed, secret)
        c.post(reverse("at_risk_settings"), {"restore": "1", "reason": "Back to standard"})
        got = school_settings.get(School.objects.get(pk=self.a.pk))
        self.assertEqual(got["email_pattern"], "{first}.{surname}@x.org")
        self.assertTrue(got["require_2fa_all"])
        self.assertEqual(got["risk_min_sessions"], school_settings.DEFAULTS["risk_min_sessions"])


class CoordinatorReset(Base):
    """A coordinator can reset a colleague's lost-phone second step, with a reason, for their own school only."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ed2 = User.objects.create(username="a.ed2", email="a.ed2@example.org", role="editor", school=cls.a)
        cls.fees = User.objects.create(username="a.fees", email="a.fees@example.org", role="fees", school=cls.a)

    def coordinator(self):
        secret, _ = self.enrol(self.ed)
        return self.verified(self.ed, secret)

    def reset(self, c, person, reason="Lost phone"):
        return c.post(reverse("staff_reset_2fa", args=[person.pk]), {"reason": reason})

    def test_reset_removes_it_logs_it_and_they_start_again(self):
        self.enrol(self.fees)
        c = self.coordinator()
        r = self.reset(c, self.fees)
        self.assertRedirects(r, reverse("staff_list"))
        self.assertFalse(TwoFactor.objects.filter(user=self.fees).exists())
        with use_school(self.a):
            e = AuditLog.objects.get(model="staff access", summary="a.fees@example.org")
        self.assertEqual(e.reason, "Lost phone")
        self.assertEqual(e.changes, [{"field": "Two-step sign-in", "old": "Set up", "new": "Reset"}])
        # and their next sign-in asks them to set it up afresh (not to verify an old code)
        self.assertEqual(self.signed_in(self.fees).get("/").status_code, 200)
        c2 = self.signed_in(self.fees)
        self.assertEqual(c2.get(reverse("twofa_setup")).status_code, 200)

    def test_a_reason_is_required(self):
        self.enrol(self.fees)
        c = self.coordinator()
        self.reset(c, self.fees, reason="  ")
        self.assertTrue(TwoFactor.objects.filter(user=self.fees).exists())

    def test_not_for_yourself_or_another_coordinator(self):
        self.enrol(self.ed2)
        c = self.coordinator()
        self.reset(c, self.ed2)
        self.assertTrue(TwoFactor.objects.filter(user=self.ed2).exists())
        self.reset(c, self.ed)
        self.assertTrue(TwoFactor.objects.filter(user=self.ed).exists())

    def test_not_for_another_school(self):
        self.enrol(self.b_ap)
        c = self.coordinator()
        r = self.reset(c, self.b_ap)
        self.assertEqual(r.status_code, 404)
        self.assertTrue(TwoFactor.objects.filter(user=self.b_ap).exists())

    def test_someone_without_it_set_up_is_told_so(self):
        c = self.coordinator()
        r = self.reset(c, self.fees)
        self.assertRedirects(r, reverse("staff_edit", args=[self.fees.pk]))
        with use_school(self.a):
            self.assertFalse(AuditLog.objects.filter(summary="a.fees@example.org").exists())

    def test_other_roles_cannot_do_it(self):
        s_ap, _ = self.enrol(self.ap)
        self.enrol(self.fees)
        c = self.verified(self.ap, s_ap)
        self.assertEqual(self.reset(c, self.fees).status_code, 403)
        self.assertTrue(TwoFactor.objects.filter(user=self.fees).exists())

    def test_an_unverified_coordinator_cannot_do_it(self):
        self.enrol(self.ed)
        self.enrol(self.fees)
        r = self.reset(self.signed_in(self.ed), self.fees)
        self.assertTrue(r["Location"].startswith(reverse("twofa_verify")))
        self.assertTrue(TwoFactor.objects.filter(user=self.fees).exists())

    def test_get_does_nothing(self):
        self.enrol(self.fees)
        c = self.coordinator()
        self.assertEqual(c.get(reverse("staff_reset_2fa", args=[self.fees.pk])).status_code, 405)

    def test_the_button_shows_only_when_there_is_something_to_reset(self):
        c = self.coordinator()
        self.assertNotContains(c.get(reverse("staff_edit", args=[self.fees.pk])), "Reset their two-step")
        self.enrol(self.fees)
        self.assertContains(c.get(reverse("staff_edit", args=[self.fees.pk])), "Reset their two-step")
        self.enrol(self.ed2)
        page = c.get(reverse("staff_edit", args=[self.ed2.pk]))
        self.assertNotContains(page, "Reset their two-step")
        self.assertContains(page, "platform administrator")
