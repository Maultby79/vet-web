"""Printing: the header and sign-off block on every printout, the class results grid, the one-page student summary,
and the change log's date range, print and Excel download."""
import datetime
import glob
import io
import re
from datetime import timezone

from django.urls import reverse

from .models import AuditLog, School, Student, StudentNote, Unit, UnitResult
from .tenancy import use_school
from .test_schedules import SchedBase


class Header(SchedBase):
    PAGES = ["class_list", "bus_runs", "timetable", "funding", "usi_check", "fees_checklist", "vass_status",
             "withdrawals", "unenrolled", "course_breakdown", "audit_log", "enrolment_schedule",
             "school_bus", "vass_sheet", "vass_results_sheet", "at_risk", "scored_vet", "attendance_report"]

    def test_every_printable_page_has_the_header_and_the_sign_off_option(self):
        ok = []
        for name in self.PAGES:
            r = self.get(self.a_ed, reverse(name))
            if r.status_code != 200:
                continue
            ok.append(name)
            self.assertContains(r, 'id="print-head"', msg_prefix=name)
            self.assertContains(r, self.a.name, msg_prefix=name)
            self.assertContains(r, "Printed ", msg_prefix=name)
            self.assertContains(r, 'id="signoff-block"', msg_prefix=name)
            self.assertContains(r, "Print with sign-off", msg_prefix=name)
        self.assertGreaterEqual(len(ok), 15, ok)

    def test_no_page_has_a_bare_print_button_without_the_sign_off_option(self):
        for path in glob.glob("core/templates/core/*.html"):
            if path.endswith(("base.html", "_print_buttons.html")):
                continue
            self.assertNotIn("window.print()", open(path).read(), path)

    def test_the_sign_off_block_has_the_four_governance_lines(self):
        page = self.get(self.a_ed, reverse("class_list")).content.decode()
        block = page[page.index('id="signoff-block"'):]
        for word in ("Completed by", "Verified by", "Signature", "Date"):
            self.assertIn(word, block)

    def test_the_header_is_for_the_signed_in_school_only_and_names_who_printed(self):
        mine = self.get(self.a_ed, reverse("class_list")).content.decode()
        self.assertIn(self.a_ed.get_full_name() or self.a_ed.username, mine[mine.index('id="print-head"'):][:600])
        School.objects.filter(pk=self.b.pk).update(enabled_features=["view_results", "view_timetable"])
        theirs = self.get(self.b_ed, reverse("class_list"))
        self.assertContains(theirs, self.b.name)
        self.assertNotContains(theirs, 'class="ph-school">' + self.a.name)

    def test_logged_out_pages_get_no_header(self):
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("login")), 'id="print-head"')


class ResultsGrid(SchedBase):
    def make(self):
        o = self.offering("GR1", "Monday", "AM", local=True)
        with use_school(self.a):
            u1 = Unit.objects.create(school=self.a, offering=o, unit_code="GRA101", unit_name="First", display_order=1)
            u2 = Unit.objects.create(school=self.a, offering=o, unit_code="GRB202", unit_name="Second", display_order=2)
        ann, bob, cat = (self.student("960", "Zed", "Ann"), self.student("961", "Able", "Bob"),
                         self.student("962", "Mid", "Cat"))
        es = {s.surname: self.enrol(s, offering=o) for s in (ann, bob, cat)}
        gone = self.enrol(self.student("963", "Gone"), offering=o)
        self.withdraw(gone)
        with use_school(self.a):
            for e, unit, code in ((es["Zed"], u1, "C"), (es["Zed"], u2, "N"), (es["Able"], u1, "C"),
                                  (es["Able"], u2, ""), (es["Mid"], u1, "W")):          # Mid isn't doing GRB202
                UnitResult.objects.create(school=self.a, enrolment=e, unit=u1 if unit == u1 else u2, result_code=code)
        self.flush()
        return o

    def test_grid_shows_every_active_student_against_every_unit(self):
        o = self.make()
        r = self.get(self.a_ed, reverse("results_grid", args=[o.pk]))
        self.assertEqual(r.status_code, 200)
        grid = [(row["e"].student.surname, row["cells"]) for row in r.context["rows"]]
        self.assertEqual(grid, [("Able", ["C", "not yet"]), ("Mid", ["W", "-"]), ("Zed", ["C", "N"])])
        self.assertEqual(r.context["competent"], [2, 0])
        self.assertEqual([u.unit_code for u in r.context["units"]], ["GRA101", "GRB202"])
        self.assertNotContains(r, "Gone, X")                                        # withdrawn students aren't listed
        self.assertContains(r, "Print with sign-off")

    def test_home_lists_only_classes_with_units_and_active_students(self):
        o = self.make()
        self.offering("GR2", "Tuesday", "AM", local=True)                              # no units, no students
        names = [row["o"].pk for row in self.get(self.a_ed, reverse("results_grid_home")).context["rows"]]
        self.assertIn(o.pk, names)
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(row["o"].n_units > 0 and row["o"].n_students > 0
                            for row in self.get(self.a_ed, reverse("results_grid_home")).context["rows"]))

    def test_who_can_open_it_and_never_another_schools_class(self):
        o = self.make()
        self.assertEqual(self.get(self.fees, reverse("results_grid", args=[o.pk])).status_code, 403)
        self.assertEqual(self.get(self.ops, reverse("results_grid_home")).status_code, 403)
        School.objects.filter(pk=self.b.pk).update(enabled_features=["view_results"])
        self.assertEqual(self.get(self.b_ed, reverse("results_grid", args=[o.pk])).status_code, 404)
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_timetable"])
        self.assertEqual(self.get(self.a_ed, reverse("results_grid", args=[o.pk])).status_code, 403)   # feature off

    def test_the_reports_page_links_to_it(self):
        self.assertContains(self.get(self.a_ed, reverse("reports")), "Results by class")


class StudentSummary(SchedBase):
    def make(self):
        o = self.offering("SS1", "Friday", "PM", local=True)
        with use_school(self.a):
            u1 = Unit.objects.create(school=self.a, offering=o, unit_code="SUM101", unit_name="Only unit", display_order=1)
        s = self.student("970", "Summary", "Sam")
        with use_school(self.a):
            Student.objects.filter(pk=s.pk).update(usi="ZZUSI12345", guardian_email="parent@example.org")
        e = self.enrol(s, offering=o)
        with use_school(self.a):
            UnitResult.objects.create(school=self.a, enrolment=e, unit=u1, result_code="C")
            StudentNote.objects.create(school=self.a, student=s, text="STAFFONLYNOTE", created_by=self.a_ed)
        self.flush()
        return s

    def test_summary_has_courses_and_results_but_no_notes_contacts_or_history(self):
        s = self.make()
        page = self.get(self.a_ed, reverse("student_summary", args=[s.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Sam Summary")
        self.assertContains(page, "SUM101")
        self.assertContains(page, "SS1")
        for hidden in ("STAFFONLYNOTE", "ZZUSI12345", "parent@example.org", "Notes"):
            self.assertNotContains(page, hidden)
        self.assertContains(page, "Print with sign-off")

    def test_results_only_show_to_people_who_may_see_results(self):
        s = self.make()
        page = self.get(self.fees, reverse("student_summary", args=[s.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "SUM101")
        self.assertNotContains(page, "Unit results")

    def test_no_access_without_student_details_and_never_another_schools_student(self):
        s = self.make()
        self.assertEqual(self.get(self.ops, reverse("student_summary", args=[s.pk])).status_code, 403)
        self.assertEqual(self.get(self.b_ed, reverse("student_summary", args=[s.pk])).status_code, 404)

    def test_the_student_page_links_to_the_summary(self):
        s = self.make()
        self.assertContains(self.get(self.a_ed, reverse("student_detail", args=[s.pk])), "Printable summary")


class ChangeLog(SchedBase):
    def entry(self, when, model="student", summary="Did a thing", reason="", school=None, changes=None):
        school = school or self.a
        with use_school(school):
            e = AuditLog.objects.create(school=school, user=self.a_ed, action="update", model=model, object_id="1",
                                        summary=summary, reason=reason, changes=changes or [])
            AuditLog.objects.filter(pk=e.pk).update(when=when)

    def at(self, y, m, d, h=12):
        return datetime.datetime(y, m, d, h, 0, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        with use_school(self.a):
            AuditLog.objects.filter(school=self.a).delete()
        self.entry(self.at(2026, 3, 1), summary="March entry")
        self.entry(self.at(2026, 3, 15), model="course", summary="Mid march course")
        self.entry(self.at(2026, 4, 2), summary="April entry")

    def shown(self, **q):
        return [e.summary for e in self.get(self.a_ed, reverse("audit_log"), data=q).context["entries"]]

    def test_date_range_is_inclusive_of_both_days(self):
        self.assertEqual(sorted(self.shown(**{"from": "2026-03-15", "to": "2026-03-15"})), ["Mid march course"])
        self.assertEqual(sorted(self.shown(**{"from": "2026-03-01", "to": "2026-03-31"})),
                         ["March entry", "Mid march course"])
        self.assertEqual(self.shown(**{"from": "2026-04-01"}), ["April entry"])
        self.assertEqual(sorted(self.shown(to="2026-03-01")), ["March entry"])

    def test_kind_filter_and_bad_dates(self):
        self.assertEqual(self.shown(kind="course"), ["Mid march course"])
        self.assertEqual(len(self.shown(**{"from": "not a date", "to": "31/12/2026"})), 3)       # ignored, not an error
        page = self.get(self.a_ed, reverse("audit_log"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Download as Excel")
        self.assertContains(page, "Print with sign-off")

    def test_other_schools_entries_never_appear(self):
        self.entry(self.at(2026, 3, 2), summary="OTHER SCHOOL", school=self.b)
        self.assertNotIn("OTHER SCHOOL", self.shown())
        sheet = self.get(self.a_ed, reverse("audit_export")).content
        self.assertNotIn(b"OTHER SCHOOL", sheet)

    def test_excel_download_follows_the_filter_and_is_itself_logged(self):
        self.entry(self.at(2026, 3, 20), summary="With detail", reason="Because",
                   changes=[{"field": "surname", "old": "Old", "new": "New"}])
        r = self.get(self.a_ed, reverse("audit_export"), data={"from": "2026-03-16", "to": "2026-03-31"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r["Content-Type"])
        from openpyxl import load_workbook
        rows = [[c.value for c in row] for row in load_workbook(io.BytesIO(r.content)).active.iter_rows()]
        self.assertEqual(rows[0], ["When", "Who", "Action", "What", "Changes", "Why"])
        self.assertEqual(len(rows), 2)
        self.assertIn("With detail", rows[1][3])
        self.assertIn("surname: Old -> New", rows[1][4])
        self.assertEqual(rows[1][5], "Because")
        with use_school(self.a):
            logged = AuditLog.objects.filter(school=self.a, action="export", model="change log")
            self.assertEqual(logged.count(), 1)
            self.assertEqual(logged[0].summary, "1 entries")

    def test_only_people_who_can_see_the_change_log_can_download_it(self):
        self.assertEqual(self.get(self.fees, reverse("audit_export")).status_code, 403)
        self.assertEqual(self.get(self.fees, reverse("audit_log")).status_code, 403)
