"""Units of competency and unit results: who can see and enter them, how results are entered and logged, the VASS
results double check, and importing them from the desktop workbook."""
import datetime

from django.db import connection
from django.urls import reverse

from . import importer
from .models import AuditLog, CourseOffering, Enrolment, ImportBatch, School, Student, Unit, UnitResult, User
from .test_import import PW, ImportBase, small
from .tenancy import use_school

UNITS = [["uoc_id", "offering_id", "unit_code", "unit_name", "display_order", "unit_type", "nominal_hours"],
         ["U1", "O1", "AAA111A", "Core unit one", 1, "Core", 20],
         ["U2", "O1", "AAA111B", "Elective unit two", 2, "Elective", 15],
         ["U3", "O2", "AAA111A", "Core unit one", 1, "Core", 20]]
RESULTS = [["result_id", "enrolment_id", "uoc_id", "result_code", "date_entered", "source"],
           ["R1", "E1", "U1", "C", "2026-05-01", "PDF"],
           ["R2", "E1", "U2", "", "", ""],
           ["R3", "E2", "U3", "W", "", ""],
           ["R4", "E3", "U1", "N", "", ""]]          # E3 is archived: skipped


def with_results(**over):
    return small(UnitsOfCompetency=UNITS, UnitResults=RESULTS, **over)


def fresh(user):
    return User.objects.get(pk=user.pk)


class ResultsBase(ImportBase):
    release = True

    def setUp(self):
        mk = lambda n, role, school=None: User.objects.create_user(n, password=PW, role=role, school=school or self.a)  # noqa: E731
        self.hoss, self.vass = mk("res_hoss", User.HOSS), mk("res_vass", User.VASS)
        self.fees, self.tt, self.ops = mk("res_fees", User.FEES), mk("res_tt", User.TIMETABLE), mk("res_ops", User.OPERATIONS)
        if self.release:
            School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.a.refresh_from_db()
        self.run_import(with_results())
        with use_school(self.a):
            self.o1 = CourseOffering.objects.get(schedule_day="Tuesday")
            self.e1 = Enrolment.objects.get(student__student_number="101")
            self.alex = self.e1.student
            if not self.release:
                return
            self.u1 = Unit.objects.get(offering=self.o1, unit_code="AAA111A")
            self.u2 = Unit.objects.get(offering=self.o1, unit_code="AAA111B")
            self.r1 = UnitResult.objects.get(enrolment=self.e1, unit=self.u1)
            self.r2 = UnitResult.objects.get(enrolment=self.e1, unit=self.u2)

    def get(self, user, url, **kw):
        self.client.force_login(user)
        return self.client.get(url, **kw)

    def post(self, user, url, data=None, **kw):
        self.client.force_login(user)
        return self.client.post(url, data or {}, **kw)

    def enable_b(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=["view_results"])
        self.b.refresh_from_db()

    def set_vass(self, obj, value):
        with use_school(self.a):
            UnitResult.objects.filter(pk=obj.pk).update(vass_confirmed=value)

    def res(self, obj):
        with use_school(self.a):
            return UnitResult.objects.get(pk=getattr(obj, "pk", obj))

    def logs(self, school=None, **kw):
        school = school or self.a
        with use_school(school):
            return list(AuditLog.objects.filter(school=school, **kw).order_by("id"))


class Gating(ResultsBase):
    release = False

    def test_nobody_has_it_until_the_coordinator_switches_it_on(self):
        for u in (self.a_ed, self.a_vw, self.hoss, self.vass):
            caps = fresh(u).caps
            self.assertFalse({"view_results", "edit_results"} & caps)
        for url in (reverse("results_home"), reverse("vass_results_sheet"), reverse("entity_list", args=["units"]),
                    reverse("units_bulk"), reverse("enrol_with_units")):
            self.assertEqual(self.get(self.a_ed, url).status_code, 403, url)

    def test_the_release_screen_gives_each_chosen_role_what_its_bundle_includes(self):
        self.client.force_login(self.a_ed)
        self.assertContains(self.client.get(reverse("staff_list")), "Unit results")
        r = self.client.post(reverse("release_enable", args=["view_results"]),
                             {"roles": ["ap", "vass", "fees"], "reason": "Ready for 2027"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(School.objects.get(pk=self.a.pk).enabled_features, ["view_results"])
        self.assertEqual(fresh(self.a_ed).caps >= {"view_results", "edit_results"}, True)
        self.assertIn("view_results", fresh(self.a_vw).caps)
        self.assertIn("view_results", fresh(self.vass).caps)
        self.assertIn("view_results", fresh(self.fees).caps)              # chosen, even though not standard
        self.assertNotIn("view_results", fresh(self.hoss).caps)           # not chosen
        for u in (self.a_vw, self.vass, self.fees):
            self.assertNotIn("edit_results", fresh(u).caps)               # only the coordinator enters results
        self.assertNotContains(self.client.get(reverse("staff_list")), "/staff/release/view_results/")

    def test_it_stays_off_at_other_schools(self):
        self.client.force_login(self.a_ed)
        self.client.post(reverse("release_enable", args=["view_results"]), {"roles": ["ap"], "reason": "x"})
        self.assertEqual(School.objects.get(pk=self.b.pk).enabled_features, [])
        self.assertNotIn("view_results", fresh(self.b_ed).caps)
        self.assertEqual(self.get(self.b_ed, reverse("results_home")).status_code, 403)

    def test_the_importer_leaves_units_and_results_out_until_then(self):
        self.assertEqual(self.count(Unit), 0)
        self.assertEqual(self.count(UnitResult), 0)
        plan = self.plan_for(with_results(), self.a)
        self.assertEqual(plan.held_back, {"UnitsOfCompetency": 3, "UnitResults": 4})
        self.assertNotIn("UnitsOfCompetency", plan.counts())


class Visibility(ResultsBase):
    def test_who_can_see_results_by_default(self):
        self.assertTrue({"view_results", "edit_results"} <= fresh(self.a_ed).caps)
        for u in (self.a_vw, self.hoss, self.vass):
            self.assertIn("view_results", fresh(u).caps)
            self.assertNotIn("edit_results", fresh(u).caps)
        for u in (self.fees, self.tt, self.ops):
            self.assertNotIn("view_results", fresh(u).caps)

    def test_student_page_shows_results_only_to_those_who_may(self):
        url = reverse("student_detail", args=[self.alex.pk])
        for u in (self.a_ed, self.a_vw, self.hoss, self.vass):
            page = self.get(u, url)
            self.assertContains(page, "Unit results")
            self.assertContains(page, "AAA111A")
        self.assertContains(self.get(self.a_ed, url), "Enter results")
        self.assertNotContains(self.get(self.a_vw, url), "Enter results")
        for u in (self.fees, self.tt):
            page = self.get(u, url)
            self.assertNotContains(page, "Unit results")
            self.assertNotContains(page, "AAA111A")

    def test_read_only_roles_cannot_enter_or_change_anything(self):
        urls = [reverse("results_home"), reverse("results_course", args=[self.u1.pk]),
                reverse("results_student", args=[self.alex.pk]), reverse("enrol_with_units"), reverse("units_bulk"),
                reverse("entity_new", args=["units"])]
        for u in (self.a_vw, self.hoss, self.vass, self.fees):
            for url in urls:
                self.assertEqual(self.get(u, url).status_code, 403, (u.username, url))
            self.assertEqual(self.post(u, reverse("results_course", args=[self.u1.pk]), {f"r_{self.r1.pk}": "N"}).status_code, 403)
        self.assertEqual(self.res(self.r1).result_code, "C")

    def test_units_list_is_readable_by_those_with_results_but_not_others(self):
        url = reverse("entity_list", args=["units"])
        self.assertContains(self.get(self.a_vw, url), "Core unit one")
        self.assertNotContains(self.get(self.a_vw, url), "Add new")
        for u in (self.fees, self.tt, self.ops):
            self.assertEqual(self.get(u, url).status_code, 403)

    def test_sidebar_links_follow_the_features(self):
        home = reverse("entity_list", args=["enrolments"])
        page = self.get(self.a_ed, home)
        for text in ("Enter results", "VASS results sheet", "Check off results"):
            self.assertContains(page, text)
        page = self.get(self.vass, home)
        self.assertContains(page, "VASS results sheet")
        self.assertNotContains(page, "Enter results")
        self.assertNotContains(page, "Check off results")
        self.assertNotContains(self.get(self.fees, home), "VASS results sheet")


class UnitScreens(ResultsBase):
    def test_add_a_unit_with_the_ordinary_form(self):
        r = self.post(self.a_ed, reverse("entity_new", args=["units"]),
                      {"offering": self.o1.pk, "unit_code": "AAA111C", "unit_name": "Third", "unit_type": "Core",
                       "nominal_hours": 30})
        self.assertRedirects(r, reverse("entity_list", args=["units"]))
        with use_school(self.a):
            self.assertEqual(Unit.objects.get(unit_code="AAA111C").nominal_hours, 30)

    def test_a_unit_code_can_only_be_used_once_per_offering_and_other_schools_offerings_are_refused(self):
        r = self.post(self.a_ed, reverse("entity_new", args=["units"]),
                      {"offering": self.o1.pk, "unit_code": "AAA111A", "unit_name": "Again"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.count(Unit), 3)
        self.run_import(small(), school=self.b, user=self.b_ed)
        with use_school(self.b):
            theirs = CourseOffering.objects.for_school(self.b).first()
        r = self.post(self.a_ed, reverse("entity_new", args=["units"]),
                      {"offering": theirs.pk, "unit_code": "ZZZ", "unit_name": "Sneaky"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.count(Unit), 3)

    def bulk(self, rows, offering=None, user=None, n=15):
        data = {"offering": (offering or self.o1).pk, "rows": n}
        for i, (code, name, kind, hours) in enumerate(rows):
            data.update({f"code_{i}": code, f"name_{i}": name, f"type_{i}": kind, f"hours_{i}": hours})
        return self.post(user or self.a_ed, reverse("units_bulk"), data)

    def test_bulk_add_creates_units_in_order_and_logs_them(self):
        r = self.bulk([("NEW1", "New one", "Core", "10"), ("", "", "", ""), ("NEW2", "New two", "Elective", "")])
        self.assertRedirects(r, reverse("entity_list", args=["units"]))
        with use_school(self.a):
            a, b = Unit.objects.get(unit_code="NEW1"), Unit.objects.get(unit_code="NEW2")
        self.assertEqual((a.display_order, b.display_order), (3, 4))        # continues after the existing two
        self.assertEqual((a.unit_type, a.nominal_hours, b.nominal_hours), ("Core", 10, None))
        self.assertEqual(len(self.logs(model="unit", action="create")), 2)

    def test_bulk_add_writes_nothing_if_any_row_is_wrong(self):
        for rows, words in [([("OK1", "Fine", "", ""), ("HALF", "", "", "")], "Row 2"),
                            ([("OK1", "Fine", "", ""), ("OK1", "Same code", "", "")], "already"),
                            ([("AAA111A", "Exists", "", "")], "already"),
                            ([("OK1", "Fine", "Optional", "")], "Core or Elective"),
                            ([("OK1", "Fine", "", "lots")], "whole number"),
                            ([], "nothing to add")]:
            r = self.bulk(rows)
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, words, msg_prefix=str(rows))
            self.assertEqual(self.count(Unit), 3)

    def test_bulk_add_cannot_target_another_schools_offering(self):
        self.run_import(small(), school=self.b, user=self.b_ed)
        with use_school(self.b):
            theirs = CourseOffering.objects.for_school(self.b).first()
        r = self.bulk([("X1", "Sneaky", "", "")], offering=theirs)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.count(Unit), 3)
        self.assertEqual(self.count(Unit, self.b), 0)

    def test_duplicate_codes_in_the_other_forms_show_an_error_instead_of_crashing(self):
        r = self.post(self.a_ed, reverse("entity_new", args=["students"]),
                      {"student_number": "101", "surname": "Dup", "first_name": "Student", "year_level": "11"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "already exists")
        self.assertEqual(self.count(Student), 2)
        r = self.post(self.a_ed, reverse("entity_new", args=["units"]),
                      {"offering": self.o1.pk, "unit_code": "AAA111A", "unit_name": "Again"})
        self.assertContains(r, "already exists")

    def test_a_unit_with_results_entered_cannot_be_deleted_but_an_unused_one_can(self):
        r = self.post(self.a_ed, reverse("entity_delete", args=["units", self.u1.pk]), {"reason": "tidy"})
        self.assertRedirects(r, reverse("entity_edit", args=["units", self.u1.pk]))
        self.assertEqual(self.count(Unit), 3)
        r = self.post(self.a_ed, reverse("entity_delete", args=["units", self.u2.pk]), {"reason": "Not offered"})
        self.assertRedirects(r, reverse("entity_list", args=["units"]))
        self.assertEqual(self.count(Unit), 2)

    def test_an_enrolment_with_results_cannot_be_deleted(self):
        r = self.post(self.a_ed, reverse("entity_delete", args=["enrolments", self.e1.pk]), {"reason": "oops"})
        self.assertRedirects(r, reverse("entity_edit", args=["enrolments", self.e1.pk]))
        with use_school(self.a):
            self.assertTrue(Enrolment.objects.filter(pk=self.e1.pk).exists())
            self.assertEqual(UnitResult.objects.filter(enrolment=self.e1).count(), 2)


class EnrolWithUnits(ResultsBase):
    def setUp(self):
        super().setUp()
        with use_school(self.a):
            self.sam = Student.objects.get(student_number="102")

    def page(self, **q):
        return self.get(self.a_ed, reverse("enrol_with_units") + "?" + "&".join(f"{k}={v}" for k, v in q.items()))

    def test_core_units_come_pre_ticked_and_electives_do_not(self):
        page = self.page(student=self.sam.pk, offering=self.o1.pk, year="1st")
        html = page.content.decode()
        core = html.index(f'name="units" value="{self.u1.pk}"')
        self.assertIn("checked", html[core:html.index(">", core)])
        elective = html.index(f'name="units" value="{self.u2.pk}"')
        self.assertNotIn("checked", html[elective:html.index(">", elective)])
        self.assertContains(page, "Not enrolled yet")

    def test_it_enrols_and_assigns_the_ticked_units_in_one_step(self):
        r = self.post(self.a_ed, reverse("enrol_with_units"), {
            "student": self.sam.pk, "offering": self.o1.pk, "year": "2nd", "save": "1", "units": [self.u1.pk, self.u2.pk]})
        self.assertRedirects(r, reverse("results_student", args=[self.sam.pk]))
        with use_school(self.a):
            e = Enrolment.objects.get(student=self.sam, offering=self.o1, year_of_study="2nd")
            self.assertEqual(set(UnitResult.objects.filter(enrolment=e).values_list("unit_id", "result_code")),
                             {(self.u1.pk, ""), (self.u2.pk, "")})
        self.assertEqual(len(self.logs(model="enrolment", action="create")), 1)
        (entry,) = self.logs(model="unit results", action="create")
        self.assertEqual([c["field"] for c in entry.changes], ["AAA111A", "AAA111B"])

    def test_units_already_assigned_cannot_be_added_twice(self):
        page = self.page(student=self.alex.pk, offering=self.o1.pk, year="1st")
        self.assertContains(page, "Already")
        r = self.post(self.a_ed, reverse("enrol_with_units"), {
            "student": self.alex.pk, "offering": self.o1.pk, "year": "1st", "save": "1", "units": [self.u1.pk, self.u2.pk]})
        self.assertEqual(r.status_code, 200)                              # "No new units were ticked"
        self.assertEqual(self.count(UnitResult), 3)
        self.assertEqual(self.res(self.r1).result_code, "C")

    def test_it_never_touches_another_schools_students_or_offerings(self):
        self.run_import(small(UnitsOfCompetency=UNITS), school=self.b, user=self.b_ed)
        with use_school(self.b):
            theirs = Student.objects.for_school(self.b).first()
        before_b = self.count(Enrolment, self.b)
        page = self.page(student=theirs.pk, offering=self.o1.pk)
        self.assertNotContains(page, "Show units</button></form>\n<h2>")
        self.post(self.a_ed, reverse("enrol_with_units"), {"student": theirs.pk, "offering": self.o1.pk, "save": "1",
                                                           "units": [self.u1.pk]})
        self.assertEqual(self.count(Enrolment, self.b), before_b)
        with use_school(self.a):
            self.assertFalse(Enrolment.objects.filter(student_id=theirs.pk).exists())


class EnteringResults(ResultsBase):
    def course_url(self):
        return reverse("results_course", args=[self.u1.pk])

    def test_by_course_sets_results_without_asking_for_a_reason_and_logs_each_change(self):
        r = self.post(self.a_ed, reverse("results_course", args=[self.u2.pk]), {f"r_{self.r2.pk}": "c"})
        self.assertRedirects(r, reverse("results_course", args=[self.u2.pk]))
        got = self.res(self.r2)
        self.assertEqual((got.result_code, got.date_entered, got.source),
                         ("C", datetime.date.today(), "Entered in app"))
        (entry,) = self.logs(model="unit results", action="update")
        self.assertEqual(entry.user, self.a_ed)
        self.assertEqual(entry.reason, "")
        self.assertEqual(entry.changes, [{"field": "Nguyen, Alex — AAA111B", "old": "-", "new": "C"}])

    def test_s_means_c_and_other_letters_are_refused_without_saving_anything(self):
        self.post(self.a_ed, self.course_url(), {f"r_{self.r1.pk}": "N"})
        self.post(self.a_ed, reverse("results_course", args=[self.u2.pk]), {f"r_{self.r2.pk}": "S"})
        self.assertEqual(self.res(self.r2).result_code, "C")
        self.post(self.a_ed, reverse("results_course", args=[self.u2.pk]), {f"r_{self.r2.pk}": "Z"})
        self.assertEqual(self.res(self.r2).result_code, "C")
        r = self.post(self.a_ed, self.course_url(), {f"r_{self.r1.pk}": "Q"})
        self.assertContains(r, "Results must be C, N, W or blank")
        self.assertEqual(self.res(self.r1).result_code, "N")          # bad value: nothing changed

    def test_clearing_a_result_and_saving_the_same_value_again(self):
        self.post(self.a_ed, self.course_url(), {f"r_{self.r1.pk}": ""})
        got = self.res(self.r1)
        self.assertEqual((got.result_code, got.date_entered), ("", None))
        before = len(self.logs(model="unit results"))
        self.post(self.a_ed, self.course_url(), {f"r_{self.r1.pk}": ""})
        self.assertEqual(len(self.logs(model="unit results")), before)       # nothing changed, nothing logged

    def test_by_student_works_the_same_way(self):
        r = self.post(self.a_ed, reverse("results_student", args=[self.alex.pk]),
                      {f"r_{self.r1.pk}": "N", f"r_{self.r2.pk}": "C"})
        self.assertRedirects(r, reverse("results_student", args=[self.alex.pk]))
        self.assertEqual((self.res(self.r1).result_code, self.res(self.r2).result_code), ("N", "C"))
        (entry,) = self.logs(model="unit results", action="update")
        self.assertEqual(len(entry.changes), 2)

    def test_changing_a_result_already_ticked_in_vass_puts_it_back_on_the_sheet(self):
        self.set_vass(self.r1, True)
        self.post(self.a_ed, self.course_url(), {f"r_{self.r1.pk}": "C"})        # same value: stays ticked
        self.assertTrue(self.res(self.r1).vass_confirmed)
        self.post(self.a_ed, self.course_url(), {f"r_{self.r1.pk}": "N"})
        self.assertFalse(self.res(self.r1).vass_confirmed)

    def test_other_schools_results_and_withdrawn_students_are_not_in_the_grid(self):
        page = self.get(self.a_ed, reverse("results_course", args=[self.u1.pk]))
        self.assertContains(page, "Nguyen")
        self.enable_b()
        self.run_import(with_results(), school=self.b, user=self.b_ed)
        with use_school(self.b):
            theirs = UnitResult.objects.for_school(self.b).first()
        self.post(self.a_ed, self.course_url(), {f"r_{theirs.pk}": "N"})
        with use_school(self.b):
            self.assertEqual(UnitResult.objects.get(pk=theirs.pk).result_code, theirs.result_code)
        # Sam's withdrawn enrolment unit (U3) is not part of the active class grid
        with use_school(self.a):
            u3 = Unit.objects.get(unit_code="AAA111A", offering__schedule_day="Timetable")
        self.assertNotContains(self.get(self.a_ed, reverse("results_course", args=[u3.pk])), "Smith")

    def test_students_given_the_course_but_not_the_unit_are_listed_with_a_link(self):
        with use_school(self.a):
            Enrolment.objects.create(school=self.a, student=Student.objects.get(student_number="102"),
                                     offering=self.o1, year_of_study="2nd")
        page = self.get(self.a_ed, self.course_url())
        self.assertContains(page, "not given this unit")
        self.assertContains(page, "Smith, Sam")


class VassResultsDoubleCheck(ResultsBase):
    def sheet(self, user=None):
        return self.get(user or self.vass, reverse("vass_results_sheet"))

    def test_the_sheet_lists_resulted_results_not_yet_ticked_with_the_vass_code(self):
        page = self.sheet()
        self.assertContains(page, "VASS results sheet")
        self.assertContains(page, "Nguyen, Alex")
        self.assertContains(page, "<strong>S</strong>")                   # C is written S on VASS
        self.assertContains(page, "<strong>W</strong>")
        self.assertContains(page, 'class="box"')
        self.assertContains(page, "Checked in the app by")
        self.assertNotContains(page, "AAA111B")                           # blank result: nothing to enter yet

    def test_ticked_results_drop_off_and_nothing_is_changed_by_looking(self):
        self.set_vass(self.r1, True)
        page = self.sheet()
        self.assertNotContains(page, "Nguyen, Alex")
        self.assertNotContains(page, 'name="results"')
        self.assertTrue(self.res(self.r1).vass_confirmed)

    def test_printing_is_logged_and_who_can_print(self):
        self.sheet()
        (entry,) = self.logs(model="VASS results sheet")
        self.assertEqual((entry.action, entry.user), ("print", self.vass))
        for u in (self.a_ed, self.a_vw, self.hoss):
            self.assertEqual(self.sheet(u).status_code, 200)
        for u in (self.fees, self.tt, self.ops):
            self.assertEqual(self.sheet(u).status_code, 403)

    def test_only_the_vet_coordinator_can_check_off(self):
        url = reverse("vass_results_checkoff")
        for u in (self.vass, self.a_vw, self.hoss, self.fees):
            self.assertEqual(self.get(u, url).status_code, 403)
            self.assertEqual(self.post(u, url, {"results": [self.r1.pk]}).status_code, 403)
        self.assertFalse(self.res(self.r1).vass_confirmed)
        self.assertContains(self.get(self.a_ed, url), "Nguyen, Alex")

    def test_check_off_ticks_only_the_selected_and_writes_one_log_entry_listing_them(self):
        url = reverse("vass_results_checkoff")
        r = self.post(self.a_ed, url, {"results": [self.r1.pk]})
        self.assertRedirects(r, url)
        self.assertTrue(self.res(self.r1).vass_confirmed)
        with use_school(self.a):
            others = UnitResult.objects.exclude(pk=self.r1.pk).filter(vass_confirmed=True).count()
        self.assertEqual(others, 0)
        (entry,) = self.logs(model="unit results", reason="Entered in VASS (checked against printed sheet)")
        self.assertEqual(entry.user, self.a_ed)
        self.assertEqual(entry.changes, [{"field": "Nguyen, Alex — AAA111A", "old": "Not in VASS", "new": "In VASS"}])

    def test_check_off_ignores_blank_results_already_ticked_other_schools_and_junk(self):
        self.enable_b()
        self.run_import(with_results(), school=self.b, user=self.b_ed)
        with use_school(self.b):
            theirs = UnitResult.objects.for_school(self.b).exclude(result_code="").first()
        url = reverse("vass_results_checkoff")
        self.post(self.a_ed, url, {"results": [self.r2.pk, theirs.pk, "abc", ""]})
        self.assertFalse(self.res(self.r2).vass_confirmed)                # blank result: nothing was entered
        with use_school(self.b):
            self.assertFalse(UnitResult.objects.get(pk=theirs.pk).vass_confirmed)
        self.assertEqual(self.logs(reason="Entered in VASS (checked against printed sheet)"), [])
        self.set_vass(self.r1, True)
        self.post(self.a_ed, url, {"results": [self.r1.pk]})
        self.assertEqual(self.logs(reason="Entered in VASS (checked against printed sheet)"), [])

    def test_a_coordinator_can_grant_a_vass_administrator_the_check_off(self):
        User.objects.filter(pk=self.vass.pk).update(extra_capabilities=["confirm_vass"])
        self.assertEqual(self.get(fresh(self.vass), reverse("vass_results_checkoff")).status_code, 200)


class Importing(ResultsBase):
    def test_units_and_results_come_in_and_link_up(self):
        self.assertEqual(self.count(Unit), 3)
        self.assertEqual(self.count(UnitResult), 3)                       # R4 is on an archived enrolment
        got = self.res(self.r1)
        self.assertEqual((got.result_code, got.date_entered, got.source), ("C", datetime.date(2026, 5, 1), "PDF"))
        self.assertEqual((self.u1.unit_type, self.u1.nominal_hours, self.u1.display_order), ("Core", 20, 1))
        with use_school(self.a):
            self.assertEqual(UnitResult.objects.get(enrolment__student__student_number="102").result_code, "W")

    def test_a_second_import_of_the_same_file_changes_nothing(self):
        plan = self.plan_for(with_results())
        self.assertEqual(plan.errors, [])
        for sheet in ("UnitsOfCompetency", "UnitResults"):
            self.assertEqual(plan.counts()[sheet], {"create": 0, "update": 0, "unchanged": 3})
        self.assertEqual(plan.skipped_archived_results, 1)

    def test_s_is_read_as_c_and_blank_never_overwrites(self):
        data = small(UnitsOfCompetency=UNITS, UnitResults=[RESULTS[0], ["R1", "E1", "U1", "", "", ""],
                                                           ["R2", "E1", "U2", "S", "", ""]])
        self.run_import(data)
        self.assertEqual(self.res(self.r1).result_code, "C")              # blank in the file kept what was there
        self.assertEqual(self.res(self.r2).result_code, "C")              # S -> C

    def test_a_changed_result_goes_back_on_the_vass_sheet(self):
        self.set_vass(self.r1, True)
        self.run_import(small(UnitsOfCompetency=UNITS, UnitResults=[RESULTS[0], ["R1", "E1", "U1", "N", "", ""]]))
        got = self.res(self.r1)
        self.assertEqual((got.result_code, got.vass_confirmed), ("N", False))

    def test_bad_references_are_reported_with_row_numbers(self):
        for rows, words in [([RESULTS[0], ["R9", "E1", "U9", "C", "", ""]], "uoc_id: 'U9'"),
                            ([RESULTS[0], ["R9", "E9", "U1", "C", "", ""]], "enrolment_id: 'E9'"),
                            ([RESULTS[0], ["R9", "E1", "U3", "C", "", ""]], "different course offering"),
                            ([RESULTS[0], ["R9", "E1", "U1", "X", "", ""]], "is not one of")]:
            plan = self.plan_for(small(UnitsOfCompetency=UNITS, UnitResults=rows))
            self.assertTrue(plan.errors, rows)
            self.assertIn(words, plan.errors[0]["message"])
            self.assertEqual((plan.errors[0]["sheet"], plan.errors[0]["row"]), ("UnitResults", 2))

    def test_duplicate_unit_codes_in_one_offering_are_an_error(self):
        dup = UNITS + [["U4", "O1", "AAA111A", "Again", 3, "", ""]]
        plan = self.plan_for(small(UnitsOfCompetency=dup))
        self.assertIn("duplicate", plan.errors[0]["message"])

    def test_undo_removes_the_units_and_results_it_added_and_leaves_the_rest(self):
        self.enable_b()
        self.run_import(small(), school=self.b, user=self.b_ed)               # base records first
        with use_school(self.b):
            batch = ImportBatch.objects.create(school=self.b, user=self.b_ed, filename="2.xlsx")
            plan = importer.build_plan(self.b, importer.parse_workbook("2.xlsx", with_results()))
            importer.apply_plan(self.b, self.b_ed, batch, plan)
            self.assertEqual((Unit.objects.for_school(self.b).count(), UnitResult.objects.for_school(self.b).count()), (3, 3))
            importer.undo_batch(self.b, self.b_ed, batch)
            self.assertEqual((Unit.objects.for_school(self.b).count(), UnitResult.objects.for_school(self.b).count()), (0, 0))
            self.assertEqual(Enrolment.objects.for_school(self.b).count(), 2)       # from the first import: untouched

    def test_undo_is_refused_if_results_were_added_by_hand_to_what_it_created(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=["view_results"])
        self.b.refresh_from_db()
        batch = self.run_import(small(UnitsOfCompetency=UNITS), school=self.b, user=self.b_ed)
        with use_school(self.b):
            e = Enrolment.objects.for_school(self.b).first()
            u = Unit.objects.for_school(self.b).filter(offering=e.offering).first()
            UnitResult.objects.create(school=self.b, enrolment=e, unit=u, result_code="C")
            with self.assertRaises(importer.UndoBlocked):
                importer.undo_batch(self.b, self.b_ed, batch)


class Isolation(ResultsBase):
    def test_the_database_itself_hides_other_schools_units_and_results(self):
        self.enable_b()
        self.run_import(with_results(), school=self.b, user=self.b_ed)
        for table in ("core_unit", "core_unitresult"):
            with use_school(self.b):
                with connection.cursor() as c:
                    c.execute(f"select count(*) from {table} where school_id = %s", [self.a.pk])
                    self.assertEqual(c.fetchone()[0], 0, table)       # B cannot see A's rows
            with use_school(self.a):
                with connection.cursor() as c:
                    c.execute(f"select count(*) from {table}")
                    self.assertGreater(c.fetchone()[0], 0, table)
            with connection.cursor() as c:                                  # no school at all
                c.execute(f"select count(*) from {table}")
                self.assertEqual(c.fetchone()[0], 0, table)
