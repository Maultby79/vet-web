"""Scored VET paperwork: what is outstanding for each scored or unscored student."""
import datetime
import io

from django.urls import reverse
from openpyxl import load_workbook

from .models import AuditLog, CourseOffering, Enrolment, School
from .scored import status_of
from .tenancy import use_school
from .test_lifecycle import fresh_caps
from .test_schedules import SchedBase

ON = ["view_results", "view_scored"]
DAY = datetime.date(2026, 5, 1)


class ScoredBase(SchedBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ON)
        self.a.refresh_from_db()
        self.seq = self.offering("SCR10", "Wednesday", "PM")
        self.plain = self.offering("PLN10", "Monday", "AM")
        with use_school(self.a):
            CourseOffering.objects.filter(pk=self.seq.pk).update(scored_sequence=True)

    def kid(self, number, surname, offering=None, **fields):
        e = self.enrol(self.student(number, surname, first="Kim"), offering=offering or self.seq)
        with use_school(self.a):
            Enrolment.objects.filter(pk=e.pk).update(**fields)
        return e

    def rows(self, user=None, **params):
        page = self.get(user or self.a_ed, reverse("scored_vet"), data=params)
        return {r["e"].student.surname: r for g in page.context["groups"] for r in g["rows"]}


class Status(ScoredBase):
    def test_every_status(self):
        cases = [(dict(), "Decide scored or unscored"),
                 (dict(scored="Unscored"), "Consent form needed"),
                 (dict(scored="Unscored", consent_form_date=DAY), "Complete"),
                 (dict(scored="Scored"), "Assessment plan to verify"),
                 (dict(scored="Scored", assessment_plan_date=DAY), "Complete")]
        for i, (fields, expected) in enumerate(cases):
            e = self.kid(f"91{i}", f"Case{i}", **fields)
            with use_school(self.a):
                got = status_of(Enrolment.objects.select_related("offering").get(pk=e.pk))
            self.assertEqual(got, expected, fields)

    def test_scored_in_a_course_without_a_scored_sequence(self):
        e = self.kid("950", "Odd", offering=self.plain, scored="Scored")
        with use_school(self.a):
            self.assertEqual(status_of(Enrolment.objects.select_related("offering").get(pk=e.pk)), "Course not marked as scored")

    def test_the_date_for_the_other_choice_does_not_count(self):
        e = self.kid("951", "Mixed", scored="Scored", consent_form_date=DAY)          # has a consent form, but is scored
        with use_school(self.a):
            self.assertEqual(status_of(Enrolment.objects.select_related("offering").get(pk=e.pk)), "Assessment plan to verify")


class Listing(ScoredBase):
    def test_who_is_listed(self):
        self.kid("901", "InSeq")                                                      # scored course, undecided
        self.kid("902", "Marked", offering=self.plain, scored="Scored")               # marked scored in an ordinary course
        self.kid("903", "Ordinary", offering=self.plain)                              # not scored-related at all
        self.kid("904", "Gone", scored="Unscored", status="Withdrawn")
        self.assertEqual(set(self.rows(show="all")), {"InSeq", "Marked"})

    def test_outstanding_only_by_default_and_everyone_on_request(self):
        self.kid("901", "Done", scored="Scored", assessment_plan_date=DAY)
        self.kid("902", "Todo", scored="Unscored")
        self.assertEqual(set(self.rows()), {"Todo"})
        self.assertEqual(set(self.rows(show="all")), {"Done", "Todo"})
        page = self.get(self.a_ed, reverse("scored_vet"))
        self.assertEqual((page.context["total"], page.context["outstanding"]), (2, 1))

    def test_what_each_row_shows(self):
        self.kid("901", "Signed", scored="Unscored", consent_form_date=DAY)
        self.kid("902", "Needs", scored="Scored")
        r = self.rows(show="all")
        self.assertEqual((r["Signed"]["consent"], r["Signed"]["plan"]), ("Signed 01/05/2026", "n/a"))
        self.assertEqual((r["Needs"]["consent"], r["Needs"]["plan"]), ("n/a", "Needed"))
        self.assertEqual(r["Needs"]["scored"], "Scored")

    def test_sorted_by_provider_class_then_surname(self):
        for n, s in (("901", "Zed"), ("902", "Abe")):
            self.kid(n, s)
        self.kid("903", "Mid", offering=self.plain, scored="Scored")
        page = self.get(self.a_ed, reverse("scored_vet"))
        self.assertEqual([g["provider"] for g in page.context["groups"]], ["Prov PLN10", "Prov SCR10"])
        self.assertEqual([r["e"].student.surname for r in page.context["groups"][1]["rows"]], ["Abe", "Zed"])

    def test_empty_messages(self):
        self.assertContains(self.get(self.a_ed, reverse("scored_vet")), "Nothing outstanding")
        self.assertContains(self.get(self.a_ed, reverse("scored_vet") + "?show=all"), "No scored students")

    def test_without_schedule_access_no_day_shows(self):
        from .models import User
        self.kid("901", "InSeq")
        User.objects.filter(pk=self.a_vw.pk).update(denied_capabilities=["view_schedule"])
        self.assertNotContains(self.get(self.a_vw, reverse("scored_vet")), "Wednesday")
        self.assertContains(self.get(self.a_ed, reverse("scored_vet")), "Wednesday")

    def test_excel_download_respects_the_filter_and_is_logged(self):
        self.kid("901", "Done", scored="Scored", assessment_plan_date=DAY)
        self.kid("902", "Todo", scored="Unscored")
        def names(**p):
            sheet = load_workbook(io.BytesIO(self.get(self.a_ed, reverse("scored_export"), data=p).content)).active
            return [row[3].value for row in sheet.iter_rows(min_row=2)]
        self.assertEqual(len(names()), 1)
        self.assertEqual(len(names(show="all")), 2)
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(model="scored VET report", action="export").exists())


class Gating(ScoredBase):
    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in ("scored_vet", "scored_export"):
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)

    def test_who_sees_it(self):
        for who in ("a_ed", "a_vw", "hoss"):
            self.assertEqual(self.get(getattr(self, who), reverse("scored_vet")).status_code, 200, who)
        for who in ("vass", "fees", "tt", "ops"):
            self.assertEqual(self.get(getattr(self, who), reverse("scored_vet")).status_code, 403, who)

    def test_update_link_only_for_those_who_can_edit(self):
        e = self.kid("901", "Todo")
        link = reverse("entity_edit", args=["enrolments", e.pk])
        self.assertContains(self.get(self.a_ed, reverse("scored_vet")), link)
        self.assertNotContains(self.get(self.a_vw, reverse("scored_vet")), link)

    def test_release_screen_and_sidebar(self):
        self.assertContains(self.get(self.a_ed, reverse("home")), reverse("scored_vet"))
        self.assertNotContains(self.get(self.fees, reverse("home")), reverse("scored_vet"))
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Scored VET paperwork")
        School.objects.filter(pk=self.a.pk).update(enabled_features=ON)
        self.assertContains(self.get(self.a_ed, reverse("reports")), reverse("scored_vet"))
        self.assertNotContains(self.get(self.fees, reverse("reports")), reverse("scored_vet"))


class EditingTheDates(ScoredBase):
    def test_the_enrolment_form_saves_both_dates_with_a_reason(self):
        e = self.kid("901", "Todo", scored="Unscored")
        data = {"student": e.student_id, "offering": e.offering_id, "year_of_study": "1st", "status": "Active", "scored": "Unscored",
                "consent_form_date": "2026-05-01", "assessment_plan_date": "", "reason": "Form came back"}
        r = self.post(self.a_ed, reverse("entity_edit", args=["enrolments", e.pk]), data)
        self.assertEqual(r.status_code, 302)
        with use_school(self.a):
            got = Enrolment.objects.get(pk=e.pk)
            log = AuditLog.objects.filter(model="enrolment", action="update").order_by("-id").first()
        self.assertEqual((got.consent_form_date, got.assessment_plan_date), (DAY, None))
        self.assertTrue(any(c["field"].lower().startswith("consent form") for c in log.changes))
        self.assertEqual(self.rows(show="all")["Todo"]["needed"], "Complete")


class SchoolsStayApart(ScoredBase):
    def test_other_schools_see_nothing(self):
        self.kid("901", "Todo")
        School.objects.filter(pk=self.b.pk).update(enabled_features=ON)
        self.b.refresh_from_db()
        self.assertEqual(self.get(self.b_ed, reverse("scored_vet")).context["groups"], [])


class ImportingTheDates(ScoredBase):
    def test_workbook_enrolments_bring_their_consent_and_plan_dates(self):
        from .test_import import small
        data = small(Enrolments=[["enrolment_id", "student_id", "offering_id", "year_of_study", "status", "scored",
                                  "consent_form_date", "assessment_plan_date"],
                                 ["E1", 101, "O1", "1st", "Active", "Unscored", "2026-05-01", ""],
                                 ["E2", "102", "O1", "1st", "Active", "Scored", "", "02/06/2026"]])
        self.run_import(data)
        with use_school(self.a):
            got = {e.student.student_number: (e.scored, e.consent_form_date, e.assessment_plan_date)
                   for e in Enrolment.objects.filter(student__student_number__in=["101", "102"], offering__schedule_day="Tuesday")}
        self.assertEqual(got["101"], ("Unscored", DAY, None))
        self.assertEqual(got["102"], ("Scored", None, datetime.date(2026, 6, 2)))
