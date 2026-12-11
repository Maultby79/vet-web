"""Staff & access: named roles, per-person tweaks, and the VET Coordinator's screen."""
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse

from .models import AuditLog, Invitation, School, User
from .permissions import (ALL_CAPABILITIES, CAPABILITIES, COORDINATOR_ONLY, GATED, ROLES, close, effective, hidden_features,
                          tweaks_for)
from .tenancy import use_school

PW = "pw-for-tests-only"


class StaffBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="Staff A")
        cls.b = School.objects.create(name="Staff B")
        mk = lambda n, **kw: User.objects.create_user(n, email=f"{n}@example.org", password=PW, **kw)  # noqa: E731
        cls.coord = mk("sa_coord", role=User.EDITOR, school=cls.a)         # the school's VET Coordinator
        cls.coord2 = mk("sa_coord2", role=User.EDITOR, school=cls.a)       # a second one (cover for leave)
        cls.fees = mk("sa_fees", role=User.FEES, school=cls.a)
        cls.tt = mk("sa_tt", role=User.TIMETABLE, school=cls.a)
        cls.b_coord = mk("sb_coord", role=User.EDITOR, school=cls.b)
        cls.b_fees = mk("sb_fees", role=User.FEES, school=cls.b)

    def logs(self, school, **kw):
        with use_school(school):
            return list(AuditLog.objects.filter(school=school, **kw))

    def login(self, user):
        self.client.force_login(user)


class Roles(TestCase):
    COUNTS = "view_course_counts"

    def test_role_presets(self):
        # features released after a school started stay hidden until its coordinator switches them on
        self.assertEqual(effective("editor"), set(ALL_CAPABILITIES) - hidden_features(()))
        self.assertEqual(effective("ap"), {"view_students", "view_enrolments", self.COUNTS, "view_schedule",
                                           "view_bus", "view_activity"})
        self.assertEqual(effective("hoss"), effective("ap") | {"view_notes"})
        self.assertEqual(effective("timetable"), {"view_students", "view_enrolments", self.COUNTS, "view_schedule"})
        self.assertEqual(effective("fees"), {"view_students", "view_enrolments", self.COUNTS})
        self.assertEqual(effective("operations"), {"view_bus", self.COUNTS})
        self.assertEqual(effective("vass"), {"view_students", "view_enrolments", self.COUNTS})     # prints a sheet; ticks nothing

    def test_the_roles_a_school_asked_for_and_no_others(self):
        self.assertEqual(set(ROLES), {"editor", "ap", "hoss", "timetable", "fees", "operations", "vass"})

    def test_assistant_principals_cannot_read_notes_but_the_head_of_senior_school_can(self):
        self.assertNotIn("view_notes", effective("ap"))
        self.assertIn("view_notes", effective("hoss"))
        self.assertNotIn("write_notes", effective("hoss"))        # reads only
        changes = {"edit_records", "write_notes", "confirm_vass", "import_data", "manage_school", "manage_users"}
        self.assertEqual(effective("hoss") & changes, set())

    def test_operations_sees_course_numbers_but_no_students(self):
        self.assertIn(self.COUNTS, effective("operations"))
        self.assertNotIn("view_students", effective("operations"))
        self.assertNotIn("view_enrolments", effective("operations"))

    def test_assistant_principal_can_change_nothing(self):
        changes = {"edit_records", "write_notes", "confirm_vass", "import_data", "manage_school", "manage_users"}
        self.assertEqual(effective("ap") & changes, set())

    def test_fees_cannot_see_when_and_operations_cannot_see_students(self):
        self.assertNotIn("view_schedule", effective("fees"))
        self.assertNotIn("view_students", effective("operations"))
        self.assertNotIn("view_enrolments", effective("operations"))

    def test_features_bring_what_they_depend_on(self):
        self.assertEqual(close({"edit_records"}),
                         {"edit_records", "view_students", "view_enrolments", "view_schedule", "view_course_counts"})
        self.assertEqual(close({"view_schedule"}),
                         {"view_schedule", "view_enrolments", "view_students", "view_course_counts"})
        self.assertEqual(close({"write_notes"}), {"write_notes", "view_notes"})
        self.assertEqual(close({"view_bus"}), {"view_bus"})
        self.assertEqual(close(set()), set())
        self.assertEqual(close({"view_enrolments"}), {"view_enrolments", "view_students", "view_course_counts"})
        self.assertEqual(effective("operations", extra=["confirm_vass"]),
                         {"view_bus", self.COUNTS, "confirm_vass", "view_students", "view_enrolments"})

    def test_tweaks_add_and_remove(self):
        self.assertEqual(effective("fees", extra=["view_notes"]),
                         {"view_students", "view_enrolments", self.COUNTS, "view_notes"})
        self.assertEqual(effective("editor", denied=["view_notes", "write_notes"]),
                         set(ALL_CAPABILITIES) - hidden_features(()) - {"view_notes", "write_notes"})
        self.assertEqual(effective("timetable", denied=["view_schedule"]),
                         {"view_students", "view_enrolments", self.COUNTS})

    def test_staff_management_comes_only_from_the_coordinator_role(self):
        for role in ROLES:
            if role != "editor":
                self.assertNotIn("manage_users", effective(role, extra=["manage_users"]))
        self.assertIn("manage_users", effective("editor", denied=["manage_users"]))
        self.assertEqual(set(COORDINATOR_ONLY), {"manage_users"})

    def test_tweaks_for_round_trips(self):
        for role in ROLES:
            for wanted in (set(), {"view_notes"}, set(CAPABILITIES), {"edit_records", "import_data"}, {"view_bus"}):
                extra, denied = tweaks_for(role, wanted)
                self.assertEqual(effective(role, extra, denied, enabled=list(GATED)) & set(CAPABILITIES), close(wanted))

    def test_every_preset_feature_is_a_real_feature_and_already_complete(self):
        for _key, (_l, _d, feats) in ROLES.items():
            self.assertTrue(feats <= set(ALL_CAPABILITIES))
            self.assertEqual(close(feats & set(CAPABILITIES)), feats & set(CAPABILITIES))


class Screen(StaffBase):
    def test_only_vet_coordinators_can_open_the_staff_screen(self):
        for u in (self.fees, self.tt):
            self.login(u)
            for url in (reverse("staff_list"), reverse("staff_invite"), reverse("staff_edit", args=[self.tt.pk])):
                self.assertEqual(self.client.get(url).status_code, 403, (u.username, url))
        self.login(self.coord)
        self.assertEqual(self.client.get(reverse("staff_list")).status_code, 200)

    def test_sidebar_link_only_for_vet_coordinators(self):
        self.login(self.fees)
        self.assertNotContains(self.client.get(reverse("home")), "Staff &amp; access")
        self.login(self.coord)
        self.assertContains(self.client.get(reverse("home")), "Staff &amp; access")

    def test_list_shows_only_own_school(self):
        self.login(self.coord)
        page = self.client.get(reverse("staff_list"))
        self.assertContains(page, "sa_tt@example.org")
        self.assertNotContains(page, "sb_fees@example.org")

    def test_other_schools_staff_cannot_be_reached(self):
        self.login(self.coord)
        self.assertEqual(self.client.get(reverse("staff_edit", args=[self.b_fees.pk])).status_code, 404)
        r = self.client.post(reverse("staff_active", args=[self.b_fees.pk]), {"reason": "x", "action": "deactivate"})
        self.assertEqual(r.status_code, 404)
        self.b_fees.refresh_from_db()
        self.assertTrue(self.b_fees.is_active)

    def test_form_groups_features_into_see_and_change(self):
        self.login(self.coord)
        page = self.client.get(reverse("staff_invite"))
        self.assertContains(page, "What they can see")
        self.assertContains(page, "What they can change")
        self.assertContains(page, "Tick enrolments as entered in VASS")
        for label in ("Assistant principal", "Head of senior school", "Timetable", "Fees", "Operations manager",
                      "VASS administrator"):
            self.assertContains(page, label)

    def test_invite_creates_user_in_my_school_with_role_and_tweaks(self):
        self.login(self.coord)
        r = self.client.post(reverse("staff_invite"), {
            "email": "New.Person@Example.org", "first_name": "New", "last_name": "Person",
            "role": "timetable", "features": ["view_students", "view_enrolments", "view_course_counts", "view_schedule", "view_notes"]})
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(email="new.person@example.org")
        self.assertEqual((u.school, u.role), (self.a, "timetable"))
        self.assertEqual(u.extra_capabilities, ["view_notes"])
        self.assertEqual(u.caps, {"view_students", "view_enrolments", "view_course_counts", "view_schedule", "view_notes"})
        self.assertFalse(u.has_usable_password())
        self.assertEqual(Invitation.objects.filter(user=u).count(), 1)
        self.assertContains(self.client.get(reverse("staff_list")), "/invite/")
        self.assertNotContains(self.client.get(reverse("staff_list")), "/invite/")     # shown once
        self.assertEqual(len(self.logs(self.a, model="staff access", action="create")), 1)

    def test_ticking_a_feature_completes_what_it_needs(self):
        self.login(self.coord)
        self.client.post(reverse("staff_invite"), {"email": "ops@example.org", "role": "operations",
                                                   "features": ["view_bus", "edit_records"]})
        u = User.objects.get(email="ops@example.org")
        self.assertEqual(u.caps, {"view_bus", "edit_records", "view_students", "view_enrolments", "view_schedule",
                                  "view_course_counts"})

    def test_cannot_invite_an_email_that_already_has_an_account(self):
        self.login(self.coord)
        r = self.client.post(reverse("staff_invite"), {"email": "sb_fees@example.org", "role": "fees"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "can&#x27;t be invited here")
        self.b_fees.refresh_from_db()
        self.assertEqual(self.b_fees.school, self.b)

    def test_cannot_invite_a_cluster_or_unknown_or_retired_role(self):
        self.login(self.coord)
        for role in ("cluster", "superuser", "", "viewer", "teacher", "office", "admin"):
            r = self.client.post(reverse("staff_invite"), {"email": f"x{role}@example.org", "role": role})
            self.assertEqual(r.status_code, 200, role)
        self.assertFalse(User.objects.filter(email__startswith="x").exists())

    def test_ticked_features_cannot_include_manage_users(self):
        self.login(self.coord)
        r = self.client.post(reverse("staff_invite"), {"email": "p@example.org", "role": "fees",
                                                       "features": ["manage_users"]})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(email="p@example.org").exists())

    def test_change_access_needs_a_reason_and_is_logged(self):
        self.login(self.coord)
        url = reverse("staff_edit", args=[self.tt.pk])
        data = {"first_name": "T", "last_name": "Table", "role": "timetable",
                "features": ["view_students", "view_enrolments", "view_course_counts"]}   # takes away "when"
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.tt.refresh_from_db()
        self.assertIn("view_schedule", self.tt.caps)                                  # nothing changed
        self.assertEqual(self.client.post(url, {**data, "reason": "Doesn't need times any more"}).status_code, 302)
        self.tt.refresh_from_db()
        self.assertEqual(self.tt.caps, {"view_students", "view_enrolments", "view_course_counts"})
        self.assertEqual(self.tt.denied_capabilities, ["view_schedule"])
        (entry,) = self.logs(self.a, model="staff access", action="update")
        self.assertEqual(entry.reason, "Doesn't need times any more")
        self.assertEqual([c["field"] for c in entry.changes], ["Features switched off"])

    def test_changing_role_clears_old_tweaks_correctly(self):
        self.login(self.coord)
        self.client.post(reverse("staff_edit", args=[self.tt.pk]),
                         {"role": "editor", "features": list(CAPABILITIES), "reason": "Promoted"})
        self.tt.refresh_from_db()
        self.assertEqual((self.tt.role, self.tt.extra_capabilities, self.tt.denied_capabilities), ("editor", [], []))

    def test_cannot_change_own_access_or_deactivate_self(self):
        self.login(self.coord)
        self.assertEqual(self.client.get(reverse("staff_edit", args=[self.coord.pk])).status_code, 302)
        self.client.post(reverse("staff_active", args=[self.coord.pk]), {"reason": "x", "action": "deactivate"})
        self.coord.refresh_from_db()
        self.assertTrue(self.coord.is_active)

    def test_a_school_always_keeps_a_vet_coordinator(self):
        """Nobody can edit themselves, and only active coordinators reach the screen, so however coordinators
        change each other, the one doing it stays a coordinator."""
        self.login(self.coord)
        self.client.post(reverse("staff_edit", args=[self.coord2.pk]),
                         {"role": "fees", "features": ["view_students", "view_enrolments"], "reason": "Handover"})
        self.coord2.refresh_from_db()
        self.assertEqual(self.coord2.role, "fees")
        self.client.post(reverse("staff_active", args=[self.coord.pk]), {"reason": "x", "action": "deactivate"})
        self.client.post(reverse("staff_edit", args=[self.coord.pk]), {"role": "fees", "features": [], "reason": "x"})
        self.coord.refresh_from_db()
        self.assertEqual((self.coord.role, self.coord.is_active), ("editor", True))
        self.login(self.coord2)
        self.assertEqual(self.client.get(reverse("staff_list")).status_code, 403)

    def test_coordinators_can_appoint_another_coordinator(self):
        self.login(self.coord)
        self.client.post(reverse("staff_edit", args=[self.tt.pk]),
                         {"role": "editor", "features": list(CAPABILITIES), "reason": "Covering while I'm away"})
        self.tt.refresh_from_db()
        self.assertIn("manage_users", self.tt.caps)

    def test_deactivated_person_cannot_use_the_app(self):
        self.login(self.coord)
        self.client.post(reverse("staff_active", args=[self.tt.pk]), {"reason": "Left school", "action": "deactivate"})
        self.tt.refresh_from_db()
        self.assertFalse(self.tt.is_active)
        self.client.logout()
        self.assertFalse(self.client.login(username="sa_tt", password=PW))
        self.client.force_login(self.coord)
        self.client.post(reverse("staff_active", args=[self.tt.pk]), {"reason": "Back", "action": "reactivate"})
        self.tt.refresh_from_db()
        self.assertTrue(self.tt.is_active)
        self.assertEqual(len(self.logs(self.a, model="staff access", action="update")), 2)

    def test_deactivated_coordinator_cannot_act(self):
        self.login(self.coord)
        self.client.post(reverse("staff_active", args=[self.coord2.pk]), {"reason": "Left school", "action": "deactivate"})
        self.client.logout()
        self.assertFalse(self.client.login(username="sa_coord2", password=PW))

    def test_deactivation_needs_a_reason(self):
        self.login(self.coord)
        self.client.post(reverse("staff_active", args=[self.tt.pk]), {"reason": " ", "action": "deactivate"})
        self.tt.refresh_from_db()
        self.assertTrue(self.tt.is_active)

    def test_staff_changes_never_log_password_hashes(self):
        self.login(self.coord)
        self.client.post(reverse("staff_edit", args=[self.tt.pk]),
                         {"role": "operations", "features": ["view_bus"], "reason": "Moved to relief"})
        for e in self.logs(self.a, model="staff access"):
            self.assertNotIn("pbkdf2", str(e.changes))
            self.assertNotIn("password", str(e.changes).lower())

    def test_new_link_only_for_people_who_have_not_signed_in(self):
        self.login(self.coord)
        before = Invitation.objects.filter(user=self.tt).count()
        self.client.post(reverse("staff_new_link", args=[self.tt.pk]))
        self.assertEqual(Invitation.objects.filter(user=self.tt).count(), before + 1)
        self.assertEqual(self.client.post(reverse("staff_new_link", args=[self.b_fees.pk])).status_code, 404)

    def test_get_is_not_allowed_for_changing_actions(self):
        self.login(self.coord)
        self.assertEqual(self.client.get(reverse("staff_active", args=[self.tt.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse("staff_new_link", args=[self.tt.pk])).status_code, 405)


class PlatformSupport(StaffBase):
    def run_cmd(self, *args):
        out = StringIO()
        call_command("set_user_active", *args, stdout=out)
        return out.getvalue()

    def test_support_can_deactivate_and_replace_a_coordinator(self):
        User.objects.filter(pk=self.coord2.pk).update(is_active=False)      # coord is the only one left
        out = self.run_cmd("--email", "sa_coord@example.org", "--off", "--reason", "Left the school")
        self.assertIn("only active VET Coordinator", out)
        self.coord.refresh_from_db()
        self.assertFalse(self.coord.is_active)
        (entry,) = self.logs(self.a, model="staff access")
        self.assertEqual((entry.reason, entry.user), ("Left the school", None))
        self.assertIn("platform support", entry.summary)
        call_command("invite_user", email="new.coordinator@example.org", role="editor", school="Staff A",
                     stdout=StringIO())
        self.assertIn("manage_users", User.objects.get(email="new.coordinator@example.org").caps)

    def test_reason_is_required_and_unknown_email_rejected(self):
        with self.assertRaises(CommandError):
            self.run_cmd("--email", "nobody@example.org", "--off", "--reason", "x")
        with self.assertRaises(CommandError):
            self.run_cmd("--email", "sa_coord@example.org", "--off", "--reason", "  ")
        self.coord.refresh_from_db()
        self.assertTrue(self.coord.is_active)

    def test_reactivate(self):
        User.objects.filter(pk=self.tt.pk).update(is_active=False)
        self.run_cmd("--email", "sa_tt@example.org", "--on", "--reason", "Back from leave")
        self.tt.refresh_from_db()
        self.assertTrue(self.tt.is_active)
