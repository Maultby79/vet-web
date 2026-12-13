"""A school's VET Coordinator can change what each role includes for their school, and new features arrive
switched off until the coordinator turns them on and chooses which roles get them."""
from contextlib import contextmanager
from unittest import mock

from django.db import connection
from django.urls import reverse

from . import permissions
from .models import AuditLog, RoleSetting, School, User
from .tenancy import use_school
from .test_staff import PW, StaffBase

NEW = "view_fees_list"


@contextmanager
def released_feature():
    """Pretend a new feature has just been released: gated, and part of the standard Fees, Timetable and
    VET Coordinator bundles."""
    added = []
    with mock.patch.dict(permissions.CAPABILITIES, {NEW: "Fees checklist: who owes what"}), \
            mock.patch.dict(permissions.ALL_CAPABILITIES, {NEW: "Fees checklist: who owes what"}), \
            mock.patch.dict(permissions.GATED, {NEW: {"name": "Fees checklist", "blurb": "Track who has paid."}},
                            clear=True), \
            mock.patch.dict(permissions.CAPABILITY_GROUPS[1][1], {NEW: "Fees checklist: who owes what"}):
        for role in ("fees", "timetable", "editor"):
            permissions.ROLE_PRESETS[role].add(NEW)
            added.append(role)
        try:
            yield
        finally:
            for role in added:
                permissions.ROLE_PRESETS[role].discard(NEW)


def fresh(user):
    return User.objects.get(pk=user.pk)


class RoleBundles(StaffBase):
    def setUp(self):
        self.fees2 = User.objects.create_user("sa_fees2", email="sa_fees2@example.org", password=PW,
                                              role=User.FEES, school=self.a)

    def save(self, role, features, reason="Our fees team also plans buses", user=None):
        self.client.force_login(user or self.coord)
        return self.client.post(reverse("staff_role_save", args=[role]), {"features": features, "reason": reason})

    def override(self, school, role):
        with use_school(school):
            return RoleSetting.objects.filter(school=school, role=role).first()

    def test_only_coordinators_can_see_or_change_roles(self):
        for u in (self.fees, self.tt):
            self.client.force_login(u)
            self.assertEqual(self.client.get(reverse("staff_roles")).status_code, 403)
            self.assertEqual(self.client.post(reverse("staff_role_save", args=["fees"]),
                                              {"features": ["view_bus"], "reason": "x"}).status_code, 403)
        self.client.force_login(self.coord)
        self.assertEqual(self.client.get(reverse("staff_roles")).status_code, 200)

    def test_adding_a_feature_to_a_role_reaches_everyone_in_it_now_and_later(self):
        self.assertNotIn("view_bus", fresh(self.fees).caps)
        r = self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        self.assertEqual(r.status_code, 302)
        self.assertIn("view_bus", fresh(self.fees).caps)
        self.assertIn("view_bus", fresh(self.fees2).caps)
        self.client.force_login(self.fees)
        self.assertEqual(self.client.get(reverse("school_bus")).status_code, 200)
        # someone invited into the role afterwards gets the school's version, not the standard one
        self.client.force_login(self.coord)
        self.client.post(reverse("staff_invite"), {"email": "new.fees@example.org", "role": "fees",
                                                   "features": ["view_students", "view_enrolments", "view_course_counts", "view_bus"]})
        newbie = User.objects.get(email="new.fees@example.org")
        self.assertIn("view_bus", newbie.caps)
        self.assertEqual((newbie.extra_capabilities, newbie.denied_capabilities), ([], []))     # no tweaks needed

    def test_removing_a_feature_from_a_role(self):
        self.save("timetable", ["view_students", "view_enrolments", "view_course_counts"])      # no more "when"
        self.assertNotIn("view_schedule", fresh(self.tt).caps)
        self.client.force_login(self.tt)
        self.assertNotContains(self.client.get(reverse("entity_list", args=["offerings"])), "<th>Day</th>")

    def test_one_schools_change_never_touches_another(self):
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        self.assertIsNone(self.override(self.b, "fees"))
        self.assertNotIn("view_bus", fresh(self.b_fees).caps)
        self.client.force_login(self.b_coord)
        self.assertEqual(self.client.post(reverse("staff_role_save", args=["fees"]),
                                          {"features": ["view_students"], "reason": "x"}).status_code, 302)
        self.assertIn("view_bus", fresh(self.fees).caps)                 # school A still has its own version
        self.assertEqual(self.override(self.a, "fees").features,
                         ["raise_flags", "tick_fees", "view_bus", "view_course_counts", "view_enrolments", "view_fees", "view_students"])

    def test_a_reason_is_required(self):
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"], reason="  ")
        self.assertIsNone(self.override(self.a, "fees"))
        self.assertNotIn("view_bus", fresh(self.fees).caps)

    def test_the_vet_coordinator_role_cannot_be_changed_and_unknown_roles_are_refused(self):
        self.save("editor", ["view_students"])
        self.save("cluster", ["view_students"])
        self.save("nonsense", ["view_students"])
        self.assertIsNone(self.override(self.a, "editor"))
        self.assertIsNone(self.override(self.a, "cluster"))
        self.assertIn("manage_users", fresh(self.coord).caps)
        self.assertContains(self.client.get(reverse("staff_roles")), "always has everything")

    def test_ticking_a_feature_completes_what_it_needs(self):
        self.save("operations", ["view_bus", "view_schedule"])
        caps = User.objects.create_user("ops1", password=PW, role=User.OPERATIONS, school=self.a).caps
        self.assertTrue({"view_schedule", "view_enrolments", "view_students", "view_course_counts"} <= caps)

    def test_unknown_and_coordinator_only_features_are_ignored(self):
        self.save("fees", ["view_students", "manage_users", "launch_rockets"])
        caps = fresh(self.fees).caps
        self.assertNotIn("manage_users", caps)
        self.assertEqual(caps, {"view_students"})

    def test_a_person_tweak_still_wins_over_the_role(self):
        User.objects.filter(pk=self.fees2.pk).update(denied_capabilities=["view_bus"])
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        self.assertIn("view_bus", fresh(self.fees).caps)
        self.assertNotIn("view_bus", fresh(self.fees2).caps)

    def test_saving_the_standard_bundle_leaves_no_override(self):
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        self.assertIsNotNone(self.override(self.a, "fees"))
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts"])
        self.assertIsNone(self.override(self.a, "fees"))

    def test_back_to_standard(self):
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        self.client.force_login(self.coord)
        self.assertContains(self.client.get(reverse("staff_roles")), "Changed for your school")
        r = self.client.post(reverse("staff_role_reset", args=["fees"]), {"reason": "Not needed after all"})
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(self.override(self.a, "fees"))
        self.assertNotIn("view_bus", fresh(self.fees).caps)
        self.client.post(reverse("staff_role_reset", args=["fees"]), {"reason": " "})        # no reason: still fine/no-op

    def test_reset_needs_a_reason(self):
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        self.client.post(reverse("staff_role_reset", args=["fees"]), {"reason": ""})
        self.assertIsNotNone(self.override(self.a, "fees"))

    def test_changes_are_logged_with_what_was_added_and_why(self):
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        self.save("fees", ["view_students"], reason="Tightening up")
        with use_school(self.a):
            entries = list(AuditLog.objects.filter(school=self.a, model="role access").order_by("when"))
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].reason, "Our fees team also plans buses")
        self.assertEqual(entries[0].changes, [{"field": "Features added", "old": "", "new": "Bus breakdowns"}])
        self.assertEqual({c["field"] for c in entries[1].changes}, {"Features removed"})
        self.assertEqual(entries[1].user, self.coord)

    def test_staff_form_starts_from_the_schools_own_bundle(self):
        self.save("fees", ["view_students", "view_enrolments", "view_course_counts", "view_bus"])
        page = self.client.get(reverse("staff_invite"))
        self.assertContains(page, '"fees": ["view_bus"')

    def test_roles_page_shows_headcount_and_lists_every_role_but_not_cluster(self):
        self.client.force_login(self.coord)
        page = self.client.get(reverse("staff_roles"))
        for name in ("VET Coordinator", "Assistant principal", "Head of senior school", "Timetable", "Fees",
                     "Operations manager", "VASS administrator"):
            self.assertContains(page, name)
        self.assertNotContains(page, "Cluster coordinator")
        self.assertContains(page, "2 active people")                    # fees + fees2

    def test_role_settings_are_protected_by_row_level_security(self):
        self.save("fees", ["view_students"])
        self.client.force_login(self.b_coord)
        self.client.post(reverse("staff_role_save", args=["fees"]), {"features": ["view_bus"], "reason": "B change"})
        with use_school(self.a):
            with connection.cursor() as c:
                c.execute("select count(*) from core_rolesetting")
                self.assertEqual(c.fetchone()[0], 1)
        with connection.cursor() as c:                                   # no school context at all
            c.execute("select count(*) from core_rolesetting")
            self.assertEqual(c.fetchone()[0], 0)


class NewFeatureReleases(StaffBase):
    def setUp(self):
        self.ctx = released_feature()
        self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)

    def enable(self, roles, reason="Fees team ready", user=None, school_user=None):
        self.client.force_login(user or self.coord)
        return self.client.post(reverse("release_enable", args=[NEW]), {"roles": roles, "reason": reason})

    def school_enabled(self, school):
        return School.objects.get(pk=school.pk).enabled_features

    def test_hidden_from_everyone_until_switched_on(self):
        for u in (self.coord, self.fees, self.tt):
            self.assertNotIn(NEW, fresh(u).caps)

    def test_a_person_tweak_cannot_grant_a_hidden_feature(self):
        User.objects.filter(pk=self.tt.pk).update(extra_capabilities=[NEW])
        self.assertNotIn(NEW, fresh(self.tt).caps)

    def test_coordinator_is_told_and_nothing_else_shows_it(self):
        self.client.force_login(self.coord)
        page = self.client.get(reverse("staff_list"))
        self.assertContains(page, "New features ready to switch on")
        self.assertContains(page, "Fees checklist")
        self.assertNotContains(self.client.get(reverse("staff_invite")), NEW)
        self.assertNotContains(self.client.get(reverse("staff_roles")), NEW)

    def test_switching_on_gives_it_only_to_the_chosen_roles(self):
        r = self.enable(["fees"])
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.school_enabled(self.a), [NEW])
        self.assertIn(NEW, fresh(self.fees).caps)
        self.assertIn(NEW, fresh(self.coord).caps)                       # the coordinator always gets it
        self.assertNotIn(NEW, fresh(self.tt).caps)                       # standard bundle has it, school didn't choose it

    def test_a_chosen_role_that_does_not_include_it_by_default_can_get_it(self):
        self.enable(["fees", "operations"])
        ops = User.objects.create_user("ops2", password=PW, role=User.OPERATIONS,
                                       school=School.objects.get(pk=self.a.pk))
        self.assertIn(NEW, ops.caps)
        self.assertIn("view_bus", ops.caps)                              # their other features are untouched

    def test_other_schools_still_have_it_hidden(self):
        self.enable(["fees"])
        self.assertEqual(self.school_enabled(self.b), [])
        self.assertNotIn(NEW, fresh(self.b_fees).caps)
        self.client.force_login(self.b_coord)
        self.assertContains(self.client.get(reverse("staff_list")), "New features ready to switch on")

    def test_switching_on_needs_a_reason(self):
        self.enable(["fees"], reason=" ")
        self.assertEqual(self.school_enabled(self.a), [])
        self.assertNotIn(NEW, fresh(self.fees).caps)

    def test_only_coordinators_can_switch_things_on(self):
        for u in (self.fees, self.tt):
            self.assertEqual(self.enable(["fees"], user=u).status_code, 403)
        self.assertEqual(self.school_enabled(self.a), [])

    def test_cannot_switch_on_something_that_is_not_waiting(self):
        self.client.force_login(self.coord)
        for feature in ("view_bus", "nonsense", "manage_users"):
            r = self.client.post(reverse("release_enable", args=[feature]), {"roles": ["fees"], "reason": "x"})
            self.assertRedirects(r, reverse("staff_list"))
        self.assertEqual(self.school_enabled(self.a), [])

    def test_once_on_the_notice_goes_away_and_it_shows_in_role_and_staff_screens(self):
        self.enable(["fees"])
        self.client.force_login(self.coord)
        self.assertNotContains(self.client.get(reverse("staff_list")), "New features ready to switch on")
        self.assertContains(self.client.get(reverse("staff_roles")), NEW)
        self.assertContains(self.client.get(reverse("staff_invite")), NEW)
        r = self.client.post(reverse("release_enable", args=[NEW]), {"roles": ["fees"], "reason": "again"})
        self.assertRedirects(r, reverse("staff_list"))

    def test_people_invited_afterwards_follow_the_schools_choice(self):
        self.enable(["fees"])
        self.client.force_login(self.coord)
        page = self.client.get(reverse("staff_invite"))
        self.assertContains(page, NEW)
        # the form starts from the school's own bundle for the chosen role, so leaving it alone keeps the choice
        from .staff import _preset_json
        presets = _preset_json(School.objects.get(pk=self.a.pk))
        for role in ("fees", "timetable"):
            wanted = presets[role]
            self.client.post(reverse("staff_invite"), {"email": f"{role}.new@example.org", "role": role,
                                                       "features": wanted})
        self.assertIn(NEW, User.objects.get(email="fees.new@example.org").caps)
        self.assertNotIn(NEW, User.objects.get(email="timetable.new@example.org").caps)

    def test_a_single_person_can_still_be_given_it_after_release(self):
        self.enable(["fees"])
        self.client.force_login(self.coord)
        r = self.client.post(reverse("staff_edit", args=[self.tt.pk]), {
            "role": "timetable", "reason": "Needs it for budgeting",
            "features": ["view_students", "view_enrolments", "view_course_counts", "view_schedule", NEW]})
        self.assertEqual(r.status_code, 302)
        self.assertIn(NEW, fresh(self.tt).caps)

    def test_release_is_logged(self):
        self.enable(["fees"], reason="Fees team ready")
        with use_school(self.a):
            (entry,) = AuditLog.objects.filter(school=self.a, model="feature release")
        self.assertEqual((entry.reason, entry.user, entry.summary), ("Fees team ready", self.coord, "Fees checklist"))
        self.assertIn({"field": "Roles that get it", "old": "", "new": "VET Coordinator, Fees"}, entry.changes)

    def test_hiding_a_gated_feature_does_not_lose_other_role_settings(self):
        self.client.force_login(self.coord)
        self.client.post(reverse("staff_role_save", args=["fees"]),
                         {"features": ["view_students", "view_enrolments", "view_course_counts", "view_bus"], "reason": "x"})
        self.enable(["fees"])
        caps = fresh(self.fees).caps
        self.assertTrue({"view_bus", NEW} <= caps)
