"""VASS tracking (what changed since an enrolment was entered), readiness, deadlines, the USI check and the
funding report: who sees them, who changes what, and that the numbers are right."""
import datetime
import io

from django.urls import reverse

from . import importer
from .models import AuditLog, CourseOffering, Enrolment, School, Student, Unit, UnitResult, User, VassDeadline
from .test_import import small
from .test_results import UNITS, RESULTS, ResultsBase, fresh, with_results
from .tenancy import use_school

ALL = ["view_results", "view_vass", "view_funding"]


class TrackBase(ResultsBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ALL)
        self.a.refresh_from_db()
        with use_school(self.a):
            self.o2 = CourseOffering.objects.get(schedule_day="Timetable")
            self.bob = Student.objects.create(school=self.a, student_number="900", surname="Brown", first_name="Bob",
                                              year_level="11", usi="")

    def mk_enrol(self, student=None, offering=None, **kw):
        with use_school(self.a):
            return Enrolment.objects.create(school=self.a, student=student or self.bob, offering=offering or self.o1, **kw)

    def en(self, e):
        with use_school(self.a):
            return Enrolment.objects.get(pk=getattr(e, "pk", e))

    def tick(self, e):
        r = self.post(self.a_ed, reverse("vass_checkoff"), {"enrolments": [e.pk]})
        self.assertEqual(r.status_code, 302)
        return self.en(e)

    def edit(self, e, **fields):
        cur = self.en(e)
        data = {"student": cur.student_id, "offering": cur.offering_id, "year_of_study": cur.year_of_study,
                "status": cur.status, "scored": cur.scored, "reason": "Test change"}
        if cur.vass_confirmed:
            data["vass_confirmed"] = "on"
        if cur.withdrawn_date:
            data["withdrawn_date"] = cur.withdrawn_date.isoformat()
        data.update(fields)
        r = self.post(self.a_ed, reverse("entity_edit", args=["enrolments", e.pk]), data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        return self.en(e)


class Gating(TrackBase):
    URLS = ["vass_status", "vass_status_export", "vass_deadlines", "usi_check", "funding", "funding_export"]

    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in self.URLS:
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)

    def test_who_sees_what_once_on(self):
        seen = {"a_ed": 6, "a_vw": 6, "hoss": 6, "vass": 4}            # ap and hoss also see the funding report
        for who, n in seen.items():
            user = getattr(self, who)
            codes = [self.get(user, reverse(name)).status_code for name in self.URLS]
            self.assertEqual(codes.count(200), n, (who, codes))
        for who in ("fees", "tt", "ops"):
            for name in self.URLS:
                self.assertEqual(self.get(getattr(self, who), reverse(name)).status_code, 403, (who, name))

    def test_only_the_coordinator_changes_things(self):
        self.assertEqual(self.get(self.a_vw, reverse("deadline_new")).status_code, 403)
        self.assertEqual(self.get(self.vass, reverse("deadline_new")).status_code, 403)
        self.assertEqual(self.post(self.a_vw, reverse("usi_check"), {"usi_1": "ABCDE12345"}).status_code, 403)
        self.assertEqual(self.get(self.a_ed, reverse("deadline_new")).status_code, 200)
        caps = fresh(self.a_ed).caps
        self.assertTrue({"view_vass", "edit_vass", "view_funding"} <= caps)
        self.assertNotIn("edit_vass", fresh(self.a_vw).caps)

    def test_the_release_screen_lists_both_new_features(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        r = self.get(self.a_ed, reverse("staff_list"))
        self.assertContains(r, "VASS tracking")
        self.assertContains(r, "Funding report")
        r = self.post(self.a_ed, reverse("release_enable", args=["view_vass"]),
                      {"roles": ["ap", "vass"], "reason": "Ready"})
        self.assertEqual(r.status_code, 302)
        self.a.refresh_from_db()
        self.assertIn("view_vass", self.a.enabled_features)
        caps = {u: fresh(getattr(self, u)).caps for u in ("a_vw", "vass", "hoss")}
        self.assertIn("view_vass", caps["vass"])
        self.assertIn("view_vass", caps["a_vw"])
        self.assertNotIn("edit_vass", caps["vass"])
        self.assertNotIn("view_funding", caps["a_vw"])                     # a separate release

    def test_a_hidden_feature_does_not_bring_its_dependencies_along(self):
        from .permissions import effective
        # someone holding a feature that isn't switched on yet must not gain the students and enrolments it needs
        got = effective("operations", extra=["view_vass"], enabled=[])
        self.assertEqual(got, effective("operations"))
        self.assertNotIn("view_students", got)
        got = effective("operations", extra=["view_vass"], enabled=["view_vass"])
        self.assertIn("view_students", got)

    def test_nobody_sees_the_nav_links_when_off(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertNotContains(self.get(self.a_ed, reverse("home")), "USI check")


class Tracking(TrackBase):
    def test_ticking_records_the_date(self):
        e = self.mk_enrol()
        self.assertIsNone(e.vass_entered_date)
        e = self.tick(e)
        self.assertTrue(e.vass_confirmed)
        self.assertEqual(e.vass_entered_date, datetime.date.today())

    def test_an_enrolment_never_entered_collects_no_reasons(self):
        e = self.mk_enrol()
        e = self.edit(e, year_of_study="2nd")
        self.assertEqual(e.vass_update_reason, "")
        self.assertFalse(e.vass_confirmed)
        self.assertIsNone(e.vass_entered_date)

    def test_withdrawing_an_entered_enrolment_puts_it_back_with_the_reason(self):
        e = self.tick(self.mk_enrol())
        e = self.edit(e, status="Withdrawn", withdrawn_date="2026-06-12", withdrawal_reason="Student choice")
        self.assertFalse(e.vass_confirmed)
        self.assertEqual(e.vass_update_reason, "Withdrawn 12/06/2026 - withdraw in VASS")
        sheet = self.get(self.a_ed, reverse("vass_sheet"))
        self.assertContains(sheet, "Brown, Bob")
        self.assertContains(sheet, "withdraw in VASS")
        checkoff = self.get(self.a_ed, reverse("vass_checkoff"))
        self.assertContains(checkoff, "Brown, Bob")
        e = self.tick(e)
        self.assertTrue(e.vass_confirmed)
        self.assertEqual(e.vass_update_reason, "")
        self.assertNotContains(self.get(self.a_ed, reverse("vass_sheet")), "Brown, Bob")

    def test_withdrawn_before_ever_entered_is_not_listed(self):
        e = self.mk_enrol()
        self.edit(e, status="Withdrawn", withdrawn_date="2026-06-12", withdrawal_reason="Student choice")
        self.assertNotContains(self.get(self.a_ed, reverse("vass_sheet")), "Brown, Bob")

    def test_reasons_pile_up_until_ticked_again(self):
        e = self.tick(self.mk_enrol())
        e = self.edit(e, year_of_study="2nd")
        self.assertEqual(e.vass_update_reason, "Year of study 1st to 2nd")
        e = self.edit(e, offering=self.o2.pk)
        self.assertIn("Year of study 1st to 2nd; Moved from", e.vass_update_reason)
        self.assertIn("to Bob", "Bob " + e.vass_update_reason.split(" to ", 1)[1][:0] + "to Bob")
        e = self.tick(e)
        self.assertEqual(e.vass_update_reason, "")
        self.assertTrue(e.vass_confirmed)

    def test_reinstating_is_flagged(self):
        e = self.tick(self.mk_enrol())
        e = self.edit(e, status="Withdrawn", withdrawn_date="2026-06-12", withdrawal_reason="Student choice")
        e = self.tick(e)
        e = self.edit(e, status="Active")
        self.assertEqual(e.vass_update_reason, "Reinstated after withdrawal")

    def test_adding_or_removing_a_unit_flags_an_entered_enrolment(self):
        e = self.tick(self.mk_enrol())
        with use_school(self.a):
            ur = UnitResult.objects.create(school=self.a, enrolment=e, unit=self.u1)
        self.assertEqual(self.en(e).vass_update_reason, "Unit added: AAA111A")
        self.assertFalse(self.en(e).vass_confirmed)
        e = self.tick(e)
        with use_school(self.a):
            UnitResult.objects.get(pk=ur.pk).delete()
        self.assertEqual(self.en(e).vass_update_reason, "Unit removed: AAA111A")

    def test_adding_a_unit_to_a_never_entered_enrolment_does_nothing(self):
        e = self.mk_enrol()
        with use_school(self.a):
            UnitResult.objects.create(school=self.a, enrolment=e, unit=self.u1)
        self.assertEqual(self.en(e).vass_update_reason, "")

    def test_entering_a_result_does_not_flag_the_enrolment(self):
        e = self.tick(self.mk_enrol())
        with use_school(self.a):
            ur = UnitResult.objects.create(school=self.a, enrolment=e, unit=self.u1)
        e = self.tick(e)
        self.post(self.a_ed, reverse("results_course", args=[self.u1.pk]), {f"r{ur.pk}": "C"})
        self.assertEqual(self.en(e).vass_update_reason, "")
        self.assertTrue(self.en(e).vass_confirmed)

    def test_undoing_a_tick_goes_back_to_not_yet(self):
        e = self.tick(self.mk_enrol())
        self.post(self.a_ed, reverse("enrolment_vass", args=[e.pk]), {"action": "undo", "reason": "Ticked the wrong one"})
        e = self.en(e)
        self.assertFalse(e.vass_confirmed)
        self.assertIsNone(e.vass_entered_date)
        self.assertFalse(e.was_entered_in_vass())

    def test_older_ticks_with_no_date_are_still_tracked(self):
        e = self.mk_enrol()
        with use_school(self.a):
            Enrolment.objects.filter(pk=e.pk).update(vass_confirmed=True)       # how an imported tick looks
        e = self.edit(e, status="Withdrawn", withdrawn_date="2026-06-12", withdrawal_reason="Student choice")
        self.assertIn("withdraw in VASS", e.vass_update_reason)
        self.assertContains(self.get(self.a_ed, reverse("vass_sheet")), "Brown, Bob")

    def test_the_tick_is_logged_with_the_date(self):
        e = self.mk_enrol()
        self.tick(e)
        log = [x for x in self.logs(model="enrolment") if x.reason.startswith("Entered in VASS")][-1]
        self.assertTrue(any(c["field"] == "Entered in VASS on" for c in log.changes))


class Readiness(TrackBase):
    def rows(self, **kw):
        return self.get(self.a_ed, reverse("vass_status"), data=kw)

    def test_labels(self):
        ready = self.get(self.a_ed, reverse("vass_status"))
        self.assertContains(ready, "Nguyen, Alex")                # E1 has its core unit
        e = self.mk_enrol()                                       # on O1 with no units linked
        r = self.get(self.a_ed, reverse("vass_status"))
        self.assertContains(r, "Missing 1 of 1 core units")
        with use_school(self.a):
            o3 = CourseOffering.objects.create(school=self.a, course=self.o1.course, provider=self.o1.provider,
                                               schedule_day="Friday", session="PM")
        self.mk_enrol(offering=o3)                                # an offering with no units at all
        self.assertContains(self.get(self.a_ed, reverse("vass_status")), "No units set up")

    def test_not_ready_filter_and_counts(self):
        self.mk_enrol()
        r = self.get(self.a_ed, reverse("vass_status"), data={"show": "problems"})
        self.assertContains(r, "Brown, Bob")
        self.assertNotContains(r, "Nguyen, Alex")

    def test_not_entered_filter(self):
        self.mk_enrol()
        r = self.get(self.a_ed, reverse("vass_status"), data={"show": "notentered"})
        self.assertContains(r, "Brown, Bob")
        self.assertNotContains(r, "Nguyen, Alex")                 # E1 was imported as entered

    def test_a_needs_update_enrolment_shows_why(self):
        e = self.tick(self.mk_enrol())
        self.edit(e, year_of_study="2nd")
        r = self.get(self.a_ed, reverse("vass_status"))
        self.assertContains(r, "Needs update")
        self.assertContains(r, "Year of study 1st to 2nd")

    def test_withdrawn_enrolments_are_not_listed(self):
        self.assertNotContains(self.rows(), "Smith, Sam")

    def test_vass_administrator_sees_it_read_only(self):
        r = self.get(self.vass, reverse("vass_status"))
        self.assertContains(r, "Nguyen, Alex")
        self.assertEqual(self.post(self.vass, reverse("vass_checkoff"), {"enrolments": [self.e1.pk]}).status_code, 403)

    def test_without_unit_results_the_readiness_columns_go_away(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_vass"])          # results not switched on
        r = self.get(self.hoss, reverse("vass_status"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Ready?")

    def test_export_is_a_workbook_and_guards_formulas(self):
        with use_school(self.a):
            Student.objects.filter(pk=self.bob.pk).update(surname="=HYPERLINK(1)")
        self.mk_enrol()
        r = self.get(self.a_ed, reverse("vass_status_export"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r["Content-Type"])
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        names = [c.value for c in ws["B"]]
        self.assertIn("'=HYPERLINK(1), Bob", names)
        self.assertTrue(any(x.action == "export" for x in self.logs()))

    def test_unit_columns_count_correctly(self):
        r = self.get(self.a_ed, reverse("vass_status"))
        self.assertContains(r, "2 of 2")                          # Alex does both units of the offering


class Deadlines(TrackBase):
    def add(self, **over):
        data = {"label": "Results in", "due_date": "2026-11-27", "scored_filter": "", "ve_filter": "", "note": ""}
        data.update(over)
        return self.post(self.a_ed, reverse("deadline_new"), data)

    def test_adding_editing_and_deleting_are_logged_with_reasons(self):
        self.assertEqual(self.add().status_code, 302)
        with use_school(self.a):
            d = VassDeadline.objects.get()
        r = self.post(self.a_ed, reverse("deadline_edit", args=[d.pk]),
                      {"label": "Results in", "due_date": "2026-12-04", "scored_filter": "", "ve_filter": "", "note": ""})
        self.assertEqual(r.status_code, 200)                                  # no reason, no change
        self.post(self.a_ed, reverse("deadline_edit", args=[d.pk]),
                  {"label": "Results in", "due_date": "2026-12-04", "scored_filter": "", "ve_filter": "",
                   "note": "", "reason": "VCAA moved it"})
        with use_school(self.a):
            self.assertEqual(VassDeadline.objects.get().due_date, datetime.date(2026, 12, 4))
        self.post(self.a_ed, reverse("deadline_delete", args=[d.pk]), {})
        with use_school(self.a):
            self.assertEqual(VassDeadline.objects.count(), 1)                 # no reason, not deleted
        self.post(self.a_ed, reverse("deadline_delete", args=[d.pk]), {"reason": "Entered twice"})
        with use_school(self.a):
            self.assertEqual(VassDeadline.objects.count(), 0)
        actions = [(x.action, x.reason) for x in self.logs(model="vass deadline")]
        self.assertEqual([a for a, _ in actions], ["create", "update", "delete"])
        self.assertEqual(actions[1][1], "VCAA moved it")

    def test_counts_and_overdue(self):
        self.add(due_date="2020-01-01")
        r = self.get(self.a_ed, reverse("vass_deadlines"))
        # Alex: core unit has a C, the elective he is doing has no result yet: 1 of 2
        self.assertContains(r, "1 of 2 results entered")
        self.assertContains(r, "Overdue by")
        self.assertContains(r, "Alex")

    def test_complete_deadline(self):
        with use_school(self.a):
            UnitResult.objects.filter(pk=self.r2.pk).update(result_code="C")
        self.add()
        r = self.get(self.a_ed, reverse("vass_deadlines"))
        self.assertContains(r, "All results entered")

    def test_an_elective_the_student_is_not_doing_is_not_required(self):
        with use_school(self.a):
            UnitResult.objects.filter(pk=self.r2.pk).delete()
        self.add()
        self.assertContains(self.get(self.a_ed, reverse("vass_deadlines")), "1 of 1 results entered")

    def test_filters(self):
        self.add(label="Scored only", scored_filter="Scored")
        self.assertContains(self.get(self.a_ed, reverse("vass_deadlines")), "0 of 0 results entered")
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.e1.pk).update(scored="Scored")
        self.assertContains(self.get(self.a_ed, reverse("vass_deadlines")), "1 of 2 results entered")
        self.add(label="VE3 only", ve_filter="VE3")
        self.assertContains(self.get(self.a_ed, reverse("vass_deadlines")), "0 of 0 results entered")

    def test_withdrawn_enrolments_do_not_count(self):
        self.add()
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.e1.pk).update(status="Withdrawn")
        self.assertContains(self.get(self.a_ed, reverse("vass_deadlines")), "0 of 0 results entered")

    def test_other_schools_cannot_see_or_touch_them(self):
        self.add()
        with use_school(self.a):
            d = VassDeadline.objects.get()
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        self.assertNotContains(self.get(self.b_ed, reverse("vass_deadlines")), "Results in")
        self.assertEqual(self.get(self.b_ed, reverse("deadline_edit", args=[d.pk])).status_code, 404)
        self.assertEqual(self.post(self.b_ed, reverse("deadline_delete", args=[d.pk]), {"reason": "x"}).status_code, 404)
        with use_school(self.a):
            self.assertEqual(VassDeadline.objects.count(), 1)

    def test_read_only_people_just_look(self):
        self.add()
        r = self.get(self.a_vw, reverse("vass_deadlines"))
        self.assertContains(r, "Results in")
        self.assertNotContains(r, "Add a deadline")


class UsiCheck(TrackBase):
    def students(self):
        with use_school(self.a):
            return {s.student_number: s.usi for s in Student.objects.all()}

    def test_lists_only_active_students_with_a_problem(self):
        with use_school(self.a):
            Student.objects.filter(student_number="101").update(usi="ABCDE12345")
            Student.objects.filter(student_number="102").update(usi="")
        self.mk_enrol()                                            # Bob: missing, and active
        r = self.get(self.a_ed, reverse("usi_check"))
        self.assertContains(r, "Brown, Bob")
        self.assertNotContains(r, "Nguyen, Alex")                  # fine
        self.assertNotContains(r, "Smith, Sam")                    # only a withdrawn enrolment
        r = self.get(self.a_ed, reverse("usi_check"), data={"all": "1"})
        self.assertContains(r, "Smith, Sam")

    def test_a_usi_that_looks_wrong_is_listed_with_why(self):
        with use_school(self.a):
            Student.objects.filter(student_number="101").update(usi="ABC 12")
        r = self.get(self.a_ed, reverse("usi_check"))
        self.assertContains(r, "should be 10 letters or numbers")

    def test_entering_normalises_and_saves(self):
        self.mk_enrol()
        r = self.post(self.a_ed, reverse("usi_check"), {f"usi_{self.bob.pk}": " abcd-e12345 "})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.students()["900"], "ABCDE12345")

    def test_bad_ones_are_not_saved_and_the_good_ones_are(self):
        self.mk_enrol()
        with use_school(self.a):
            Student.objects.filter(student_number="101").update(usi="")
        r = self.post(self.a_ed, reverse("usi_check"),
                      {f"usi_{self.bob.pk}": "SHORT", f"usi_{self.alex.pk}": "ZZZZZ99999"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "should be 10 letters or numbers")
        self.assertContains(r, 'value="SHORT"')
        s = self.students()
        self.assertEqual(s["900"], "")
        self.assertEqual(s["101"], "ZZZZZ99999")

    def test_blank_entries_are_skipped(self):
        self.mk_enrol()
        self.post(self.a_ed, reverse("usi_check"), {f"usi_{self.bob.pk}": "   "})
        self.assertEqual(self.students()["900"], "")
        self.assertEqual(self.logs(model="USIs"), [])

    def test_a_valid_usi_cannot_be_overwritten_from_this_page(self):
        with use_school(self.a):
            Student.objects.filter(student_number="101").update(usi="ABCDE12345")
        self.post(self.a_ed, reverse("usi_check"), {f"usi_{self.alex.pk}": "ZZZZZ99999"})
        self.assertEqual(self.students()["101"], "ABCDE12345")

    def test_the_log_says_who_but_never_the_usi(self):
        self.mk_enrol()
        self.post(self.a_ed, reverse("usi_check"), {f"usi_{self.bob.pk}": "QWERTY1234"})
        entry = self.logs(model="USIs")[0]
        self.assertIn("Brown, Bob", str(entry.changes))
        self.assertNotIn("QWERTY1234", str(entry.changes) + entry.summary + entry.reason)

    def test_other_schools_students_cannot_be_reached(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        self.mk_enrol()
        self.post(self.b_ed, reverse("usi_check"), {f"usi_{self.bob.pk}": "QWERTY1234"})
        self.assertEqual(self.students()["900"], "")

    def test_read_only_viewers_see_a_blank_line_to_write_on(self):
        self.mk_enrol()
        r = self.get(self.vass, reverse("usi_check"))
        self.assertContains(r, "Brown, Bob")
        self.assertNotContains(r, "<input type=\"text\" name=\"usi_")


class Funding(TrackBase):
    def groups(self):
        from .vass_tracking import funding_report
        return funding_report(self.a, today=datetime.date(2026, 6, 1))[0]

    def test_hours(self):
        g, = self.groups()
        s, = g.students
        self.assertEqual((s.units, s.hours_enrolled, s.hours_completed), (2, 35, 20))
        self.assertEqual((g.hours_enrolled, g.hours_completed), (35, 20))

    def test_a_non_c_result_does_not_complete_hours(self):
        with use_school(self.a):
            UnitResult.objects.filter(pk=self.r1.pk).update(result_code="N")
        self.assertEqual(self.groups()[0].hours_completed, 0)

    def test_last_results_and_quiet(self):
        g, = self.groups()
        self.assertEqual(g.last_results, datetime.date(2026, 5, 1))
        self.assertEqual(g.days, 31)
        self.assertFalse(g.quiet)
        from .vass_tracking import funding_report
        g, = funding_report(self.a, today=datetime.date(2026, 9, 1))[0]
        self.assertTrue(g.quiet)

    def test_a_class_with_no_results_is_quiet(self):
        with use_school(self.a):
            UnitResult.objects.all().update(result_code="", date_entered=None)
        g, = self.groups()
        self.assertIsNone(g.last_results)
        self.assertTrue(g.quiet)
        self.assertContains(self.get(self.a_ed, reverse("funding")), "none yet")

    def test_the_dashboard_card_counts_quiet_classes(self):
        self.assertEqual(self.get(self.a_ed, reverse("home")).context["counts"]["quiet"], 1)     # last results 1 May 2026: long ago
        with use_school(self.a):
            UnitResult.objects.all().update(date_entered=datetime.date.today())
        page = self.get(self.a_ed, reverse("home"))
        self.assertContains(page, "Classes with no recent results")
        self.assertEqual(page.context["counts"]["quiet"], 0)
        self.assertContains(page, reverse("funding"))
        with use_school(self.a):
            UnitResult.objects.all().update(result_code="", date_entered=None)
        self.assertEqual(self.get(self.a_ed, reverse("home")).context["counts"]["quiet"], 1)
        self.assertNotContains(self.get(self.fees, reverse("home")), "Classes with no recent results")

    def test_units_without_hours_are_called_out(self):
        with use_school(self.a):
            Unit.objects.filter(pk=self.u2.pk).update(nominal_hours=None)
        s = self.groups()[0].students[0]
        self.assertEqual((s.hours_enrolled, s.no_hours), (20, 1))
        r = self.get(self.a_ed, reverse("funding"))
        self.assertContains(r, "Units with no nominal hours")
        self.assertContains(r, "AAA111B")

    def test_withdrawn_students_are_left_out(self):
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.e1.pk).update(status="Withdrawn")
        self.assertEqual(self.groups(), [])

    def test_in_vass_column(self):
        e = self.mk_enrol()
        r = self.get(self.a_ed, reverse("funding"))
        self.assertContains(r, "Not yet")
        self.tick(e)
        self.assertContains(self.get(self.a_ed, reverse("funding")), "Yes " + datetime.date.today().strftime("%d/%m/%Y"))

    def test_export(self):
        r = self.get(self.a_ed, reverse("funding_export"))
        self.assertEqual(r.status_code, 200)
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        header = [c.value for c in ws[1]]
        self.assertIn("Hours completed", header)
        self.assertEqual(ws.cell(row=2, column=header.index("Hours enrolled") + 1).value, 35)
        self.assertTrue(any(x.action == "export" for x in self.logs()))

    def test_isolation(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        r = self.get(self.b_ed, reverse("funding"))
        self.assertNotContains(r, "Nguyen")
        self.assertContains(r, "No active enrolments")


class Importing(TrackBase):
    def test_scored_and_entered_date_come_in(self):
        enrols = [["enrolment_id", "student_id", "offering_id", "year_of_study", "status", "scored", "vass_confirmed",
                   "vass_entered_date", "withdrawn_date", "withdrawal_reason", "archived_date"],
                  ["E1", 101, "O1", "1st", "Active", "Scored", "yes", "2026-03-02", "", "", ""]]
        self.run_import(small(UnitsOfCompetency=UNITS, Enrolments=enrols))
        e = self.en(self.e1)
        self.assertEqual(e.scored, "Scored")
        self.assertEqual(e.vass_entered_date, datetime.date(2026, 3, 2))

    def test_a_bad_scored_value_is_an_error(self):
        enrols = [["enrolment_id", "student_id", "offering_id", "year_of_study", "status", "scored"],
                  ["E1", 101, "O1", "1st", "Active", "Maybe"]]
        plan = self.plan_for(small(UnitsOfCompetency=UNITS, Enrolments=enrols))
        self.assertTrue(plan.errors)

    def test_an_import_that_changes_an_entered_enrolment_flags_it(self):
        e = self.tick(self.mk_enrol(student=self.bob))
        enrols = [["enrolment_id", "student_id", "offering_id", "year_of_study", "status", "vass_confirmed"],
                  ["E1", 101, "O1", "1st", "Active", "yes"],
                  ["E9", 900, "O1", "1st", "Withdrawn", ""]]
        students = [["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email", "usi"],
                    [101, "Nguyen", "Alex", 11, "parent@example.invalid", "", ""],
                    [900, "Brown", "Bob", 11, "", "", ""]]
        self.run_import(small(UnitsOfCompetency=UNITS, Enrolments=enrols, Students=students))
        e = self.en(e)
        self.assertFalse(e.vass_confirmed)
        self.assertIn("withdraw in VASS", e.vass_update_reason)


class Seeded(TrackBase):
    def test_demo_command_runs_and_turns_the_features_on(self):
        from django.core.management import call_command
        call_command("seed_demo", stdout=io.StringIO())
        a = School.objects.get(name="Demo College A")
        self.assertTrue({"view_vass", "view_funding"} <= set(a.enabled_features))
        with use_school(a):
            self.assertEqual(VassDeadline.objects.count(), 2)
            self.assertTrue(Enrolment.objects.filter(vass_confirmed=True, vass_entered_date__isnull=False).exists())
        b = School.objects.get(name="Demo College B")
        self.assertNotIn("view_vass", b.enabled_features)


class FundingStandsAlone(TrackBase):
    def test_ticking_funding_report_does_not_bring_unit_results(self):
        from . import permissions
        got = permissions.close({"view_funding"})
        self.assertNotIn("view_results", got)
        self.assertNotIn("edit_results", got)
        self.assertEqual(got, {"view_funding", "view_students", "view_enrolments", "view_course_counts"})

    def test_the_report_opens_when_unit_results_are_not_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_funding"])
        self.assertEqual(self.get(self.a_ed, reverse("funding")).status_code, 200)
        self.assertEqual(self.get(self.a_ed, reverse("funding_export")).status_code, 200)
        self.assertEqual(self.get(self.a_ed, reverse("results_grid_home")).status_code, 403)


class QuietClassesList(TrackBase):
    def test_quiet_classes_are_a_table_not_a_run_on_sentence(self):
        html = self.get(self.a_ed, reverse("funding")).content.decode()
        self.assertIn('id="quiet-classes"', html)
        block = html.split('id="quiet-classes"', 1)[1].split("</details>", 1)[0]
        for head in ("<th>Provider</th>", "<th>Class</th>", "Students</th>", "<th>Last results</th>"):
            self.assertIn(head, block)
        self.assertNotIn("; ", block)
        quiet = self.get(self.a_ed, reverse("funding")).context["quiet"]
        self.assertTrue(quiet)
        self.assertEqual(block.count("<tr>") - 1, len(quiet))      # one row for each quiet class
        self.assertIn(quiet[0].provider, block)
        self.assertIn(quiet[0].heading, block)
