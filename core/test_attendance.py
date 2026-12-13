"""Attendance as a class roll: who may take it, exceptions only, edit in place, no 0% for 'not taken', school isolation."""
import datetime
import io

from django.urls import reverse
from openpyxl import load_workbook

from .attendance import attendance_pct
from .models import AttendanceRecord, AuditLog, Enrolment, School, User
from .permissions import effective
from .tenancy import use_school
from .test_lifecycle import fresh_caps
from .test_schedules import SchedBase

ON = ["view_results", "view_attendance"]
TODAY = datetime.date.today()
D1, D2, D3 = TODAY - datetime.timedelta(days=14), TODAY - datetime.timedelta(days=7), TODAY - datetime.timedelta(days=1)


class AttBase(SchedBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ON)
        self.a.refresh_from_db()
        self.o = self.offering("ATT10", "Tuesday", "AM")
        self.ann, self.bob = self.student("6001", "Able", first="Ann"), self.student("6002", "Brown", first="Bob")
        self.e_ann, self.e_bob = self.enrol(self.ann, offering=self.o), self.enrol(self.bob, offering=self.o)

    def url(self, name="attendance_roll", offering=None, yos="1st"):
        return reverse(name, args=[(offering or self.o).pk, yos])

    def roll(self, on, user=None, offering=None, yos="1st", **status):
        data = {"date": on.isoformat()}
        for e, s in status.items():
            data[f"status_{getattr(self, 'e_' + e).pk}"] = s
        return self.post(user or self.a_ed, self.url(offering=offering, yos=yos), data)

    def recs(self, **kw):
        with use_school(self.a):
            return list(AttendanceRecord.objects.filter(**kw).order_by("date", "enrolment_id"))

    def status_of(self, who, on):
        with use_school(self.a):
            return AttendanceRecord.objects.get(enrolment=getattr(self, "e_" + who), date=on).status


class Maths(AttBase):
    def test_percentage(self):
        self.assertIsNone(attendance_pct([]))
        self.assertEqual(attendance_pct(["Present", "Late", "Left Early", "Absent"]), 75.0)
        self.assertEqual(attendance_pct(["Absent"]), 0.0)


class Gating(AttBase):
    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in ("attendance_home", "attendance_report", "attendance_report_export"):
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)
        self.assertEqual(self.get(self.a_ed, self.url()).status_code, 403)

    def test_who_sees_and_who_takes(self):
        for who in ("a_ed", "a_vw", "hoss"):
            self.assertEqual(self.get(getattr(self, who), reverse("attendance_home")).status_code, 200, who)
        for who in ("vass", "fees", "tt", "ops"):
            self.assertEqual(self.get(getattr(self, who), reverse("attendance_home")).status_code, 403, who)
        for who in ("a_vw", "hoss", "vass", "fees", "tt", "ops"):
            self.assertEqual(self.roll(TODAY, user=getattr(self, who), ann="Absent").status_code, 403, who)
            self.assertEqual(self.post(getattr(self, who), self.url("attendance_roll_delete"), {"date": TODAY.isoformat(), "reason": "x"}).status_code, 403, who)
        self.assertEqual(self.recs(), [])

    def test_release_screen_and_dependencies(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Attendance roll")
        self.post(self.a_ed, reverse("release_enable", args=["view_attendance"]), {"roles": ["hoss", "timetable"], "reason": "Ready"})
        self.assertTrue({"view_attendance"} <= fresh_caps(self.hoss))
        self.assertIn("view_attendance", fresh_caps(self.tt))                      # chosen when released
        self.assertNotIn("take_attendance", fresh_caps(self.hoss))
        self.assertNotIn("view_attendance", fresh_caps(self.fees))
        self.assertEqual(effective("fees", extra=["take_attendance"], enabled=[]), effective("fees"))
        self.assertTrue({"view_attendance", "view_students"} <= effective("fees", extra=["take_attendance"], enabled=["view_attendance"]))

    def test_sidebar(self):
        self.assertContains(self.get(self.a_ed, reverse("home")), reverse("attendance_home"))
        self.assertNotContains(self.get(self.fees, reverse("home")), reverse("attendance_home"))


class Roll(AttBase):
    def test_everyone_starts_present_and_only_exceptions_are_changed(self):
        page = self.get(self.a_ed, self.url())
        self.assertEqual({r["status"] for r in page.context["rows"]}, {"Present"})
        self.assertEqual(self.roll(D1, bob="Absent").status_code, 302)
        self.assertEqual([(r.enrolment_id, r.status) for r in self.recs()], [(self.e_ann.pk, "Present"), (self.e_bob.pk, "Absent")])
        self.assertEqual(self.recs()[0].taken_by, self.a_ed)

    def test_reopening_a_date_shows_it_and_saving_edits_in_place(self):
        self.roll(D1, bob="Absent")
        rows = self.get(self.a_ed, self.url() + f"?date={D1.isoformat()}").context["rows"]
        self.assertEqual({r["e"].pk: r["status"] for r in rows}, {self.e_ann.pk: "Present", self.e_bob.pk: "Absent"})
        self.roll(D1, bob="Late", ann="Left Early")
        self.assertEqual(len(self.recs()), 2)                                      # never a duplicate
        self.assertEqual((self.status_of("bob", D1), self.status_of("ann", D1)), ("Late", "Left Early"))
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(model="attendance", action="update").exists())

    def test_note_is_kept_trimmed_and_limited(self):
        self.post(self.a_ed, self.url(), {"date": D1.isoformat(), f"status_{self.e_bob.pk}": "Absent",
                                          f"note_{self.e_bob.pk}": "  sick   today  " + "x" * 300})
        note = self.recs(enrolment=self.e_bob)[0].note
        self.assertTrue(note.startswith("sick today xxx"))
        self.assertEqual(len(note), 200)

    def test_nonsense_status_is_treated_as_present(self):
        self.post(self.a_ed, self.url(), {"date": D1.isoformat(), f"status_{self.e_bob.pk}": "Hacked"})
        self.assertEqual(self.status_of("bob", D1), "Present")

    def test_future_dates_are_refused(self):
        tomorrow = TODAY + datetime.timedelta(days=1)
        r = self.roll(tomorrow, bob="Absent")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.recs(), [])
        self.assertEqual(self.get(self.a_ed, self.url() + f"?date={tomorrow.isoformat()}").context["on"], TODAY)

    def test_bad_dates_fall_back_to_today(self):
        self.assertEqual(self.get(self.a_ed, self.url() + "?date=nonsense").context["on"], TODAY)
        self.assertEqual(self.roll(TODAY, bob="Absent").status_code, 302)

    def test_only_active_students_of_that_class_and_year_are_on_the_roll(self):
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.e_bob.pk).update(status="Withdrawn")
        carl = self.student("6003", "Cole", first="Carl")
        self.enrol(carl, offering=self.o, year="2nd")
        self.assertEqual([r["e"].pk for r in self.get(self.a_ed, self.url()).context["rows"]], [self.e_ann.pk])
        self.assertEqual(len(self.get(self.a_ed, self.url(yos="2nd")).context["rows"]), 1)
        # a roll cannot reach a student outside the class by posting their id
        other = self.offering("ATT20", "Monday", "AM")
        dan = self.student("6004", "Dunn", first="Dan")
        e_dan = self.enrol(dan, offering=other)
        self.post(self.a_ed, self.url(), {"date": D1.isoformat(), f"status_{e_dan.pk}": "Absent"})
        self.assertEqual(self.recs(enrolment=e_dan), [])

    def test_class_with_no_active_students_is_not_found(self):
        empty = self.offering("ATT30", "Friday", "PM")
        self.assertEqual(self.get(self.a_ed, self.url(offering=empty)).status_code, 404)

    def test_percentages_and_no_roll_is_not_zero(self):
        rows = self.get(self.a_ed, self.url()).context["rows"]
        self.assertTrue(all(r["pct"] is None for r in rows))
        self.assertContains(self.get(self.a_ed, self.url()), "no rolls yet")
        self.roll(D1, bob="Absent")
        self.roll(D2)
        self.roll(D3, bob="Late")
        pct = {r["e"].pk: r["pct"] for r in self.get(self.a_ed, self.url()).context["rows"]}
        self.assertEqual(pct, {self.e_ann.pk: 100.0, self.e_bob.pk: 66.7})

    def test_past_rolls_listed_newest_first_with_absent_counts(self):
        self.roll(D1, bob="Absent")
        self.roll(D3)
        past = self.get(self.a_ed, self.url()).context["past"]
        self.assertEqual([(d["date"], d["absent"], d["n"]) for d in past], [(D3, 0, 2), (D1, 1, 2)])

    def test_another_classes_roll_on_the_same_day_does_not_make_this_one_a_correction(self):
        other = self.offering("ATT20", "Monday", "AM")
        self.enrol(self.student("6004", "Dunn", first="Dan"), offering=other)
        self.post(self.a_ed, self.url(offering=other), {"date": D1.isoformat()})
        self.roll(D1, bob="Absent")
        with use_school(self.a):
            self.assertEqual(sorted(AuditLog.objects.filter(model="attendance").values_list("action", flat=True)), ["create", "create"])

    def test_unchanged_resave_writes_no_second_log_entry(self):
        self.roll(D1, bob="Absent")
        self.roll(D1, bob="Absent")
        with use_school(self.a):
            self.assertEqual(AuditLog.objects.filter(model="attendance").count(), 1)

    def test_log_says_what_changed_and_counts(self):
        self.roll(D1, bob="Absent")
        with use_school(self.a):
            log = AuditLog.objects.filter(model="attendance").get()
        self.assertIn("1 absent", log.summary)
        self.assertEqual([(c["field"], c["new"]) for c in log.changes], [(str(self.bob), "Absent")])


class Remove(AttBase):
    def test_remove_needs_a_reason_and_is_logged(self):
        self.roll(D1, bob="Absent")
        url = self.url("attendance_roll_delete")
        self.post(self.a_ed, url, {"date": D1.isoformat(), "reason": ""})
        self.assertEqual(len(self.recs()), 2)
        self.post(self.a_ed, url, {"date": D1.isoformat(), "reason": "Wrong class"})
        self.assertEqual(self.recs(), [])
        with use_school(self.a):
            log = AuditLog.objects.filter(model="attendance", action="delete").get()
        self.assertEqual(log.reason, "Wrong class")
        self.assertIn("Roll removed", log.summary)

    def test_remove_only_touches_that_date_and_class(self):
        self.roll(D1, bob="Absent")
        self.roll(D2)
        self.post(self.a_ed, self.url("attendance_roll_delete"), {"date": D1.isoformat(), "reason": "Oops"})
        self.assertEqual({r.date for r in self.recs()}, {D2})


class Visibility(AttBase):
    def test_archived_enrolments_attendance_is_hidden_and_withdrawn_students_are_not_on_the_roll(self):
        self.roll(D1, bob="Absent")
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.e_bob.pk).update(archived_date=D1, archive_reason="Left")
        self.assertEqual(len(self.recs()), 1)
        with use_school(self.a):
            self.assertEqual(AttendanceRecord.everything.count(), 2)

    def test_an_enrolment_with_attendance_cannot_be_deleted(self):
        self.roll(D1)
        r = self.post(self.a_ed, reverse("entity_delete", args=["enrolments", self.e_bob.pk]), {"reason": "x"})
        self.assertEqual(r.status_code, 302)
        with use_school(self.a):
            self.assertTrue(Enrolment.objects.filter(pk=self.e_bob.pk).exists())

    def test_the_students_page_shows_attendance_only_to_those_with_the_feature(self):
        self.roll(D1, bob="Absent")
        page = self.get(self.a_ed, reverse("student_detail", args=[self.bob.pk]))
        self.assertContains(page, "Attendance")
        self.assertEqual(page.context["attendance"][0]["pct"], 0.0)
        self.assertContains(page, "Absent")
        User.objects.filter(pk=self.a_vw.pk).update(denied_capabilities=["view_attendance"])
        self.assertIsNone(self.get(self.a_vw, reverse("student_detail", args=[self.bob.pk])).context["attendance"])


class Report(AttBase):
    def mine(self, response):
        return next(g["rows"] for g in response.context["groups"] if g["o"].pk == self.o.pk)

    def test_lowest_first_and_no_roll_last_and_filters(self):
        self.roll(D1, bob="Absent")
        self.roll(D2, bob="Absent")
        self.enrol(self.student("6003", "Cole", first="Carl"), offering=self.o)      # joined after: no roll for them yet
        rows = self.mine(self.get(self.a_ed, reverse("attendance_report") + f"?class={self.o.pk}-1st"))
        self.assertEqual([(r["e"].student.surname, r["pct"], r["absent"]) for r in rows],
                         [("Brown", 0.0, 2), ("Able", 100.0, 0), ("Cole", None, 0)])
        self.assertEqual([r["e"].student.surname for r in rows], ["Brown", "Able", "Cole"])
        self.assertIsNone(rows[-1]["pct"])
        under = self.mine(self.get(self.a_ed, reverse("attendance_report") + f"?under=80&class={self.o.pk}-1st"))
        self.assertEqual([r["e"].student.surname for r in under], ["Brown"])

    def test_class_filter(self):
        other = self.offering("ATT20", "Monday", "AM")
        self.enrol(self.student("6004", "Dunn", first="Dan"), offering=other)
        r = self.get(self.a_ed, reverse("attendance_report") + f"?class={other.pk}-1st")
        self.assertEqual([g["o"].pk for g in r.context["groups"]], [other.pk])
        r = self.get(self.a_ed, reverse("attendance_report") + "?class=junk")
        self.assertEqual(len(r.context["groups"]), 3)                               # Alex's class from the shared set-up too

    def test_excel_download_is_logged(self):
        self.roll(D1, bob="Absent")
        r = self.get(self.a_ed, reverse("attendance_report_export") + f"?class={self.o.pk}-1st")
        sheet = load_workbook(io.BytesIO(r.content)).active
        rows = [[c.value for c in row] for row in sheet.iter_rows(min_row=2)]
        self.assertEqual([(x[2], x[3], x[4], x[7]) for x in rows], [("Brown, Bob", 1, 1, 0.0), ("Able, Ann", 1, 0, 100.0)])
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(model="attendance report", action="export").exists())

    def test_the_reports_page_lists_it(self):
        self.assertContains(self.get(self.a_ed, reverse("reports")), reverse("attendance_report"))
        self.assertNotContains(self.get(self.fees, reverse("reports")), reverse("attendance_report"))

    def test_without_schedule_access_no_day_or_session_shows_anywhere(self):
        User.objects.filter(pk=self.a_vw.pk).update(denied_capabilities=["view_schedule"])
        for name in ("attendance_home", "attendance_report"):
            self.assertNotContains(self.get(self.a_vw, reverse(name)), "Tuesday")
        self.assertNotContains(self.get(self.a_vw, self.url()), "Tuesday")


class SchoolsStayApart(AttBase):
    def test_other_schools_see_and_change_nothing(self):
        self.roll(D1, bob="Absent")
        School.objects.filter(pk=self.b.pk).update(enabled_features=ON)
        self.b.refresh_from_db()
        self.assertEqual(self.get(self.b_ed, self.url()).status_code, 404)
        self.assertEqual(self.post(self.b_ed, self.url(), {"date": D1.isoformat(), f"status_{self.e_ann.pk}": "Absent"}).status_code, 404)
        self.assertEqual(self.post(self.b_ed, self.url("attendance_roll_delete"), {"date": D1.isoformat(), "reason": "x"}).status_code, 404)
        self.assertEqual(self.get(self.b_ed, reverse("attendance_home")).context["classes"], [])
        self.assertEqual(len(self.recs()), 2)
        with use_school(self.b):
            self.assertEqual(AttendanceRecord.everything.count(), 0)
