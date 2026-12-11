"""Flags: anyone who can see a record can flag it; the coordinator answers; the flagger sees the answer once."""
from django.urls import reverse

from .flags import counts
from .models import AuditLog, Flag, School, User
from .permissions import effective
from .tenancy import use_school
from .test_lifecycle import fresh_caps
from .test_schedules import SchedBase

ON = ["view_results", "raise_flags"]


class FlagBase(SchedBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ON)
        self.a.refresh_from_db()
        self.o = self.offering("FLG10", "Tuesday", "AM")
        self.ann = self.student("7001", "Able", first="Ann")
        self.e_ann = self.enrol(self.ann, offering=self.o)

    def flag(self, user, key="students", pk=None, note="Wrong year level"):
        pk = pk or {"students": self.ann.pk, "enrolments": self.e_ann.pk, "offerings": self.o.pk}[key]
        return self.post(user, reverse("flag_new", args=[key, pk]), {"note": note})

    def flags(self, **kw):
        with use_school(self.a):
            return list(Flag.objects.filter(**kw).order_by("id"))

    def answer(self, f, resolution="Changed", reason="Fixed it", user=None):
        return self.post(user or self.a_ed, reverse("flag_resolve", args=[f.pk]), {"resolution": resolution, "reason": reason})


class Gating(FlagBase):
    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertEqual(self.get(self.a_ed, reverse("flags_home")).status_code, 403)
        self.assertEqual(self.flag(self.a_ed).status_code, 403)
        self.assertEqual(self.flags(), [])

    def test_who_may_flag_and_who_may_answer(self):
        for who in ("a_vw", "hoss", "tt", "fees", "vass"):
            self.assertEqual(self.get(getattr(self, who), reverse("flags_home")).status_code, 200, who)
        self.assertEqual(self.get(self.ops, reverse("flags_home")).status_code, 403)
        self.flag(self.a_vw)
        f = self.flags()[0]
        for who in ("a_vw", "hoss", "tt", "fees", "vass", "ops"):
            self.assertEqual(self.answer(f, user=getattr(self, who)).status_code, 403, who)
        self.assertEqual(self.flags()[0].status, "Open")

    def test_release_screen_and_dependencies(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Flags")
        self.post(self.a_ed, reverse("release_enable", args=["raise_flags"]), {"roles": ["hoss", "operations"], "reason": "Ready"})
        self.assertIn("raise_flags", fresh_caps(self.hoss))
        self.assertNotIn("manage_flags", fresh_caps(self.hoss))
        self.assertEqual(effective("operations", extra=["raise_flags"], enabled=[]), effective("operations"))
        self.assertTrue({"view_students", "view_enrolments"} <= effective("operations", extra=["raise_flags"], enabled=["raise_flags"]))


class Raising(FlagBase):
    def test_flag_a_student_then_the_coordinator_sees_it(self):
        self.assertEqual(self.get(self.a_vw, reverse("flag_new", args=["students", self.ann.pk])).status_code, 200)
        self.assertEqual(self.flag(self.a_vw).status_code, 302)
        f = self.flags()[0]
        self.assertEqual((f.entity, f.record_id, f.status, f.raised_by, f.note), ("students", self.ann.pk, "Open", self.a_vw, "Wrong year level"))
        self.assertIn("Able", f.record_label)
        page = self.get(self.a_ed, reverse("flags_home"))
        self.assertContains(page, "Wrong year level")
        self.assertEqual(page.context["open_flags"][0]["link"], reverse("student_detail", args=[self.ann.pk]))

    def test_logged_in_the_change_log(self):
        self.flag(self.a_vw)
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(model="flag", action="create", summary__startswith="Flagged student").exists())

    def test_an_enrolment_flag_never_shows_the_class_time_and_links_to_the_student(self):
        self.flag(self.a_vw, "enrolments")
        f = self.flags()[0]
        self.assertNotIn("Tuesday", f.record_label)
        self.assertEqual(self.get(self.a_ed, reverse("flags_home")).context["open_flags"][0]["link"],
                         reverse("student_detail", args=[self.ann.pk]))

    def test_other_records_link_to_their_edit_page_for_the_coordinator(self):
        self.flag(self.a_vw, "offerings")
        self.assertEqual(self.get(self.a_ed, reverse("flags_home")).context["open_flags"][0]["link"],
                         reverse("entity_edit", args=["offerings", self.o.pk]))

    def test_a_note_is_needed_and_limited_and_duplicates_are_refused(self):
        self.flag(self.a_vw, note="  ")
        self.flag(self.a_vw, note="x" * 501)
        self.assertEqual(self.flags(), [])
        self.flag(self.a_vw)
        r = self.flag(self.a_vw, note="again")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.flags()), 1)
        self.flag(self.hoss)                                   # someone else may flag the same record
        self.assertEqual(len(self.flags()), 2)

    def test_you_cannot_flag_what_you_cannot_see(self):
        self.assertEqual(self.flag(self.fees, "students").status_code, 302)
        self.assertEqual(self.get(self.fees, reverse("flag_new", args=["units", 1])).status_code, 403)    # units need Unit results
        self.assertEqual(self.get(self.a_ed, reverse("flag_new", args=["nonsense", 1])).status_code, 404)

    def test_missing_records_are_404(self):
        self.assertEqual(self.get(self.a_vw, reverse("flag_new", args=["students", 999999])).status_code, 404)

    def test_the_cap_on_unanswered_flags(self):
        with use_school(self.a):
            for i in range(50):
                Flag.objects.create(school=self.a, entity="providers", record_id=i, record_label="x", note="n", raised_by=self.a_vw)
        r = self.flag(self.a_vw)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.flags(entity="students")), 0)


class Answering(FlagBase):
    def setUp(self):
        super().setUp()
        self.flag(self.a_vw)
        self.f = self.flags()[0]

    def test_answer_records_outcome_who_and_when(self):
        self.answer(self.f, "Not changed", "It is correct")
        f = self.flags()[0]
        self.assertEqual((f.status, f.resolution, f.resolution_reason, f.resolved_by), ("Resolved", "Not changed", "It is correct", self.a_ed))
        self.assertIsNotNone(f.resolved_at)
        with use_school(self.a):
            log = AuditLog.objects.get(model="flag", action="update")
        self.assertEqual(log.reason, "It is correct")

    def test_reason_is_optional_but_outcome_is_required_and_valid(self):
        self.answer(self.f, "", "x")
        self.answer(self.f, "Whatever", "x")
        self.assertEqual(self.flags()[0].status, "Open")
        self.answer(self.f, "Changed", "")
        self.assertEqual(self.flags()[0].status, "Resolved")

    def test_cannot_answer_twice(self):
        self.answer(self.f, "Changed", "first")
        self.answer(self.f, "Not changed", "second")
        self.assertEqual(self.flags()[0].resolution_reason, "first")

    def test_the_flagger_sees_the_answer_once_and_acknowledging_clears_it(self):
        self.assertEqual(counts(self.a_ed), (1, 0))
        self.assertEqual(counts(self.a_vw), (0, 0))
        self.answer(self.f)
        self.assertEqual(counts(self.a_ed), (0, 0))
        self.assertEqual(counts(self.a_vw), (0, 1))
        page = self.get(self.a_vw, reverse("flags_home"))
        self.assertEqual([x.pk for x in page.context["answered"]], [self.f.pk])
        self.assertContains(page, "Fixed it")
        self.post(self.a_vw, reverse("flag_acknowledge", args=[self.f.pk]))
        self.assertEqual(counts(self.a_vw), (0, 0))
        self.assertTrue(self.flags()[0].acknowledged)
        self.assertEqual(len(self.get(self.a_vw, reverse("flags_home")).context["older"]), 1)

    def test_only_the_flagger_can_acknowledge_and_only_once_answered(self):
        self.post(self.a_vw, reverse("flag_acknowledge", args=[self.f.pk]))                  # not answered yet
        self.assertEqual(self.post(self.a_vw, reverse("flag_acknowledge", args=[self.f.pk])).status_code, 404)
        self.answer(self.f)
        self.assertEqual(self.post(self.hoss, reverse("flag_acknowledge", args=[self.f.pk])).status_code, 404)
        self.assertFalse(self.flags()[0].acknowledged)

    def test_people_see_only_their_own_flags(self):
        self.assertNotContains(self.get(self.hoss, reverse("flags_home")), "Wrong year level")
        self.assertEqual(self.get(self.hoss, reverse("flags_home")).context["waiting"], [])

    def test_the_flag_survives_the_record_being_deleted(self):
        self.flag(self.a_vw, "offerings", note="Odd")
        from .models import CourseOffering
        other = self.offering("FLG99", "Friday", "PM")
        self.flag(self.a_vw, "offerings", pk=other.pk, note="Gone soon")
        with use_school(self.a):
            CourseOffering.objects.filter(pk=other.pk).delete()
        page = self.get(self.a_ed, reverse("flags_home"))
        self.assertContains(page, "Gone soon")
        self.assertEqual([i["link"] for i in page.context["open_flags"] if i["f"].note == "Gone soon"], [""])


class Screens(FlagBase):
    def test_dashboard_banner_and_sidebar_badge(self):
        self.assertNotContains(self.get(self.a_ed, reverse("home")), 'class="flag-badge"')
        self.flag(self.a_vw)
        page = self.get(self.a_ed, reverse("home"))
        self.assertContains(page, 'class="flag-badge"')
        self.assertContains(page, "1 flag waiting")
        self.assertNotContains(self.get(self.fees, reverse("home")), 'class="flag-badge"')

    def test_lists_offer_a_flag_link_to_people_who_cannot_edit_but_not_to_editors(self):
        url = reverse("entity_list", args=["enrolments"])
        self.assertContains(self.get(self.a_vw, url), reverse("flag_new", args=["enrolments", self.e_ann.pk]))
        self.assertNotContains(self.get(self.a_ed, url), "/flags/new/")

    def test_the_back_link_only_ever_points_into_this_site(self):
        url = reverse("flag_new", args=["students", self.ann.pk])
        self.assertContains(self.get(self.a_vw, url + "?next=/students/"), 'href="/students/"')
        for bad in ("javascript:alert(1)", "https://evil.example/x", "//evil.example/x"):
            page = self.get(self.a_vw, url + "?next=" + bad)
            self.assertNotContains(page, "evil.example")
            self.assertNotContains(page, "javascript:")

    def test_student_page_has_a_flag_button(self):
        self.assertContains(self.get(self.a_vw, reverse("student_detail", args=[self.ann.pk])), reverse("flag_new", args=["students", self.ann.pk]))


class SchoolsStayApart(FlagBase):
    def test_other_schools_see_and_change_nothing(self):
        self.flag(self.a_vw)
        f = self.flags()[0]
        School.objects.filter(pk=self.b.pk).update(enabled_features=ON)
        self.b.refresh_from_db()
        self.assertEqual(self.get(self.b_ed, reverse("flags_home")).context["open_flags"], [])
        self.assertEqual(self.post(self.b_ed, reverse("flag_resolve", args=[f.pk]), {"resolution": "Changed"}).status_code, 404)
        self.assertEqual(self.get(self.b_ed, reverse("flag_new", args=["students", self.ann.pk])).status_code, 404)
        self.assertEqual(self.flags()[0].status, "Open")
        with use_school(self.b):
            self.assertEqual(Flag.objects.count(), 0)
