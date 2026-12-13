"""At-risk report: the three rules, the school's own levels, concern notes only for people who may see notes."""
import datetime
import io

from django.urls import reverse
from openpyxl import load_workbook

from . import school_settings
from .at_risk import build
from .models import AttendanceRecord, AuditLog, Enrolment, School, StudentNote, Unit, UnitResult, User
from .tenancy import use_school
from .test_attendance import AttBase, D1, D2, D3, TODAY

ON = ["view_results", "view_attendance", "view_at_risk"]


class RiskBase(AttBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ON)
        self.a.refresh_from_db()
        with use_school(self.a):
            self.unit = Unit.objects.create(school=self.a, offering=self.o, unit_code="UNIT0001", unit_name="Unit")

    def rolls(self, bob_statuses):
        """One roll a week for Bob (Ann always present), oldest first."""
        for i, status in enumerate(bob_statuses):
            self.roll(TODAY - datetime.timedelta(days=len(bob_statuses) - i), bob=status)

    def note(self, student, category, days_ago=1, text="x"):
        with use_school(self.a):
            StudentNote.objects.create(school=self.a, student=student, category=category, text=text,
                                       date=TODAY - datetime.timedelta(days=days_ago))

    def result(self, enrol, code="C"):
        with use_school(self.a):
            UnitResult.objects.create(school=self.a, enrolment=enrol, unit=self.unit, result_code=code)

    def report(self, user=None, notes=True):
        return {r["e"].student.surname: r for r in build(self.a, True, notes)}

    def page(self, user=None):
        return self.get(user or self.a_ed, reverse("at_risk"))


class Rules(RiskBase):
    def test_attendance_alone_under_the_level(self):
        self.rolls(["Absent", "Present", "Absent"])               # 33%
        r = self.report()
        self.assertEqual(list(r), ["Brown"])
        self.assertEqual(r["Brown"]["reasons"], ["Attendance 33.3% (under 70%)"])
        self.assertEqual(r["Brown"]["rolls"], 3)

    def test_not_judged_until_enough_rolls(self):
        self.rolls(["Absent", "Absent"])                          # 0% but only 2 rolls
        self.assertEqual(self.report(), {})
        self.roll(TODAY, bob="Absent")
        self.assertEqual(list(self.report()), ["Brown"])

    def test_no_roll_taken_is_never_at_risk(self):
        self.assertEqual(self.report(), {})

    def test_between_the_levels_needs_a_recent_concern_note(self):
        self.rolls(["Present", "Present", "Present", "Absent"])   # 75%
        self.assertEqual(self.report(), {})
        self.note(self.bob, "Academic Concern", days_ago=3)
        r = self.report()
        self.assertEqual(r["Brown"]["reasons"], ["Attendance 75% (under 80%) with a concern note"])
        self.assertEqual(len(r["Brown"]["concerns"]), 1)
        self.assertTrue(r["Brown"]["concerns"][0].startswith("Academic ("))

    def test_behavioural_counts_attendance_concern_does_not_and_old_notes_do_not(self):
        self.rolls(["Present", "Present", "Present", "Absent"])
        self.note(self.bob, "Attendance Concern")
        self.note(self.bob, "", text="plain note")
        self.note(self.bob, "Academic Concern", days_ago=71)      # older than 10 weeks
        self.assertEqual(self.report(), {})
        self.note(self.bob, "Behavioural Concern", days_ago=69)
        self.assertEqual(list(self.report()), ["Brown"])

    def test_a_concern_note_alone_does_not_flag_without_low_attendance(self):
        self.rolls(["Present"] * 4)
        self.note(self.bob, "Academic Concern")
        self.assertEqual(self.report(), {})

    def test_the_two_attendance_rules_never_double_count(self):
        self.rolls(["Absent", "Absent", "Present", "Present"])    # 50%
        self.note(self.bob, "Academic Concern")
        self.assertEqual(len(self.report()["Brown"]["reasons"]), 1)

    def test_no_results_while_classmates_have_some(self):
        self.result(self.e_ann)
        r = self.report()
        self.assertEqual(list(r), ["Brown"])
        self.assertEqual(r["Brown"]["reasons"], ["No results yet - classmates have results"])

    def test_nobody_flagged_when_nobody_has_results_and_a_blank_result_is_not_a_result(self):
        self.assertEqual(self.report(), {})
        self.result(self.e_ann, code="")
        self.assertEqual(self.report(), {})

    def test_results_are_judged_per_class(self):
        other = self.offering("RSK20", "Monday", "AM")
        dan = self.student("8004", "Dunn", first="Dan")
        self.enrol(dan, offering=other)
        self.result(self.e_ann)
        self.assertNotIn("Dunn", self.report())

    def test_one_row_per_class_with_every_reason(self):
        self.result(self.e_ann)
        self.rolls(["Absent", "Absent", "Absent"])
        self.assertEqual(len(self.report()["Brown"]["reasons"]), 2)

    def test_withdrawn_students_are_left_out(self):
        self.rolls(["Absent"] * 3)
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.e_bob.pk).update(status="Withdrawn")
        self.assertEqual(self.report(), {})


class Levels(RiskBase):
    def test_the_school_can_change_the_levels(self):
        self.rolls(["Present", "Absent", "Present", "Present"])   # 75%
        self.assertEqual(self.report(), {})
        school_settings.save(self.a, {"risk_attendance_alone": 80})
        self.assertEqual(list(self.report()), ["Brown"])
        school_settings.save(self.a, {"risk_min_sessions": 5})
        self.assertEqual(self.report(), {})

    def test_results_rule_can_be_switched_off(self):
        self.result(self.e_ann)
        school_settings.save(self.a, {"risk_no_results": False})
        self.assertEqual(self.report(), {})

    def test_concern_window_is_the_schools_own(self):
        self.rolls(["Present", "Present", "Present", "Absent"])
        self.note(self.bob, "Academic Concern", days_ago=80)           # 11 weeks ago: outside the standard 10
        self.assertEqual(self.report(), {})
        school_settings.save(self.a, {"risk_concern_weeks": 12})
        self.assertEqual(list(self.report()), ["Brown"])

    def test_settings_fall_back_to_defaults_for_junk(self):
        School.objects.filter(pk=self.a.pk).update(settings={"risk_attendance_alone": "high", "risk_min_sessions": 999,
                                                             "risk_no_results": 1, "risk_concern_weeks": True, "junk": 5})
        self.a.refresh_from_db()
        self.assertEqual(school_settings.get(self.a), school_settings.DEFAULTS)
        School.objects.filter(pk=self.a.pk).update(settings=["not", "a", "dict"])
        self.a.refresh_from_db()
        self.assertEqual(school_settings.get(self.a), school_settings.DEFAULTS)

    def test_save_ignores_unknown_keys(self):
        school_settings.save(self.a, {"risk_min_sessions": 4, "evil": "x"})
        self.a.refresh_from_db()
        self.assertEqual(self.a.settings["risk_min_sessions"], 4)
        self.assertNotIn("evil", self.a.settings)

    def levels(self, user=None, **over):
        data = {"risk_attendance_with_concern": "85", "risk_concern_weeks": "8", "risk_attendance_alone": "60",
                "risk_min_sessions": "4", "risk_no_results": "on", "reason": "Governance review"}
        data.update(over)
        return self.post(user or self.a_ed, reverse("at_risk_settings"), data)

    def test_the_coordinator_changes_levels_with_a_reason_and_it_is_logged(self):
        self.assertEqual(self.levels().status_code, 302)
        self.a.refresh_from_db()
        self.assertEqual({k: school_settings.get(self.a)[k] for k in ("risk_attendance_with_concern", "risk_attendance_alone", "risk_min_sessions")},
                         {"risk_attendance_with_concern": 85, "risk_attendance_alone": 60, "risk_min_sessions": 4})
        with use_school(self.a):
            log = AuditLog.objects.get(model="at-risk settings")
        self.assertEqual(log.reason, "Governance review")
        self.assertIn(("risk_attendance_alone", 70, 60), [(c["field"], c["old"], c["new"]) for c in log.changes])

    def test_bad_input_changes_nothing(self):
        for over in ({"reason": ""}, {"risk_attendance_alone": "abc"}, {"risk_attendance_alone": "101"}, {"risk_min_sessions": "0"},
                     {"risk_concern_weeks": "-1"}, {"risk_concern_weeks": ""}):
            r = self.levels(**over)
            self.assertEqual(r.status_code, 200, over)
        self.a.refresh_from_db()
        self.assertEqual(school_settings.get(self.a), school_settings.DEFAULTS)
        with use_school(self.a):
            self.assertFalse(AuditLog.objects.filter(model="at-risk settings").exists())

    def test_restore_defaults(self):
        school_settings.save(self.a, {"risk_attendance_alone": 40})
        self.post(self.a_ed, reverse("at_risk_settings"), {"restore": "1", "reason": "Back to standard",
                                                           "risk_attendance_alone": "1", "risk_attendance_with_concern": "1",
                                                           "risk_concern_weeks": "1", "risk_min_sessions": "1"})
        self.a.refresh_from_db()
        self.assertEqual(school_settings.get(self.a), school_settings.DEFAULTS)

    def test_unticking_the_results_rule_is_saved(self):
        data = {"risk_attendance_with_concern": "80", "risk_concern_weeks": "10", "risk_attendance_alone": "70",
                "risk_min_sessions": "3", "reason": "Not using results yet"}
        self.post(self.a_ed, reverse("at_risk_settings"), data)
        self.a.refresh_from_db()
        self.assertFalse(school_settings.get(self.a)["risk_no_results"])

    def test_only_those_allowed_may_change_levels(self):
        for who in ("a_vw", "hoss", "vass", "fees", "tt", "ops"):
            self.assertEqual(self.get(getattr(self, who), reverse("at_risk_settings")).status_code, 403, who)
            self.assertEqual(self.levels(user=getattr(self, who)).status_code, 403, who)
        self.a.refresh_from_db()
        self.assertEqual(school_settings.get(self.a), school_settings.DEFAULTS)


class Gating(RiskBase):
    URLS = ["at_risk", "at_risk_export"]

    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in self.URLS + ["at_risk_settings"]:
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)

    def test_who_sees_it(self):
        for who in ("a_ed", "a_vw", "hoss"):
            for name in self.URLS:
                self.assertEqual(self.get(getattr(self, who), reverse(name)).status_code, 200, (who, name))
        for who in ("vass", "fees", "tt", "ops"):
            for name in self.URLS:
                self.assertEqual(self.get(getattr(self, who), reverse(name)).status_code, 403, (who, name))

    def test_release_screen(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "At-risk students")


class Notes(RiskBase):
    def setUp(self):
        super().setUp()
        self.rolls(["Present", "Present", "Present", "Absent"])          # 75%
        self.note(self.bob, "Academic Concern", text="Struggling")

    def test_people_who_can_see_notes_get_the_concern_reason(self):
        page = self.page(self.hoss)
        self.assertContains(page, "with a concern note")
        self.assertContains(page, "Academic (")
        self.assertContains(self.page(self.a_ed), "with a concern note")

    def test_people_who_cannot_see_notes_never_learn_one_exists(self):
        page = self.page(self.a_vw)                                        # the assistant principal has no notes access
        self.assertNotContains(page, "Brown")
        self.assertNotContains(page, "concern")
        self.assertNotContains(page, "Concern")
        self.assertNotContains(page, "Struggling")
        sheet = load_workbook(io.BytesIO(self.get(self.a_vw, reverse("at_risk_export")).content)).active
        self.assertEqual(sheet.max_row, 1)                                  # headers only

    def test_their_report_still_shows_attendance_and_results_reasons(self):
        self.rolls_extra = [self.roll(D1 - datetime.timedelta(days=i), bob="Absent") for i in range(3, 6)]
        page = self.page(self.a_vw)
        self.assertContains(page, "Brown")
        self.assertNotContains(page, "Recent concern notes")


class Screens(RiskBase):
    def test_export_contents_and_log(self):
        self.rolls(["Absent"] * 3)
        r = self.get(self.a_ed, reverse("at_risk_export"))
        sheet = load_workbook(io.BytesIO(r.content)).active
        rows = [[c.value for c in row] for row in sheet.iter_rows(min_row=2)]
        self.assertEqual([(x[1], x[3], x[4]) for x in rows], [("Brown, Bob", 0, 3)])
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(model="at-risk report", action="export").exists())

    def test_dashboard_card_counts_students_not_rows(self):
        self.assertNotContains(self.get(self.a_ed, reverse("home")), "At risk")
        self.rolls(["Absent"] * 3)
        other = self.offering("RSK20", "Monday", "AM")
        self.enrol(self.bob, offering=other)
        self.roll(TODAY, bob="Absent", offering=other)
        self.assertEqual(self.get(self.a_ed, reverse("home")).context["counts"]["at_risk"], 1)
        self.assertContains(self.get(self.a_ed, reverse("home")), reverse("at_risk"))
        self.assertNotContains(self.get(self.fees, reverse("home")), reverse("at_risk"))

    def test_sidebar_and_reports_page(self):
        self.assertContains(self.get(self.a_ed, reverse("home")), reverse("at_risk"))
        self.assertContains(self.get(self.a_ed, reverse("reports")), reverse("at_risk"))
        self.assertNotContains(self.get(self.fees, reverse("reports")), reverse("at_risk"))

    def test_empty_message(self):
        self.assertContains(self.page(), "No one is at risk")

    def test_the_page_states_the_levels_in_use(self):
        school_settings.save(self.a, {"risk_attendance_alone": 55, "risk_min_sessions": 6})
        page = self.page()
        self.assertContains(page, "under 55%")
        self.assertContains(page, "6 rolls")


class SchoolsStayApart(RiskBase):
    def test_other_schools_have_their_own_report_and_levels(self):
        self.rolls(["Absent"] * 3)
        School.objects.filter(pk=self.b.pk).update(enabled_features=ON)
        self.b.refresh_from_db()
        self.assertEqual(self.get(self.b_ed, reverse("at_risk")).context["rows"], [])
        school_settings.save(self.a, {"risk_attendance_alone": 10})
        self.b.refresh_from_db()
        self.assertEqual(school_settings.get(self.b), school_settings.DEFAULTS)
        self.post(self.b_ed, reverse("at_risk_settings"), {"risk_attendance_with_concern": "80", "risk_concern_weeks": "10",
                                                           "risk_attendance_alone": "50", "risk_min_sessions": "3", "reason": "Ours"})
        self.a.refresh_from_db()
        self.assertEqual(school_settings.get(self.a)["risk_attendance_alone"], 10)
