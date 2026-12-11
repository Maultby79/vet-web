"""The fees checklist: who sees it, who ticks, that it lists the right rows in the right order and never shows when."""
import datetime
import io

from django.urls import reverse

from .models import CourseOffering, Enrolment, FeesTick, School, Student, User
from .permissions import effective
from .tenancy import use_school
from .test_lifecycle import LifeBase, fresh_caps

ALL = ["view_results", "view_vass", "view_funding", "view_lifecycle", "view_fees"]


class FeesBase(LifeBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ALL)
        self.a.refresh_from_db()

    def ticks(self):
        with use_school(self.a):
            return {t.enrolment_id: t for t in FeesTick.objects.all()}

    def save(self, user, shown, ticked, **kw):
        return self.post(user, reverse("fees_save"), {"shown": [e.pk for e in shown], "ticked": [e.pk for e in ticked], **kw})


class Gating(FeesBase):
    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in ("fees_checklist", "fees_export"):
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)
        self.assertEqual(self.post(self.a_ed, reverse("fees_save"), {}).status_code, 403)

    def test_who_sees_and_who_ticks(self):
        for who in ("a_ed", "a_vw", "hoss", "fees"):
            self.assertEqual(self.get(getattr(self, who), reverse("fees_checklist")).status_code, 200, who)
            self.assertEqual(self.get(getattr(self, who), reverse("fees_export")).status_code, 200, who)
        for who in ("tt", "ops", "vass"):
            self.assertEqual(self.get(getattr(self, who), reverse("fees_checklist")).status_code, 403, who)
        for who in ("a_vw", "hoss", "tt", "ops", "vass"):
            self.assertEqual(self.save(getattr(self, who), [self.e1], [self.e1]).status_code, 403, who)
        self.assertEqual(self.ticks(), {})
        self.assertEqual(self.save(self.fees, [self.e1], [self.e1]).status_code, 302)
        self.assertIn(self.e1.pk, self.ticks())

    def test_the_release_screen_offers_it_and_a_role_left_out_loses_the_tick(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Fees checklist")
        self.post(self.a_ed, reverse("release_enable", args=["view_fees"]), {"roles": ["fees"], "reason": "Ready"})
        self.assertEqual({"view_fees", "tick_fees"} <= fresh_caps(self.fees), True)
        self.assertNotIn("view_fees", fresh_caps(self.a_vw))

    def test_hidden_release_gives_nothing_extra(self):
        self.assertEqual(effective("operations", extra=["tick_fees"], enabled=[]), effective("operations"))

    def test_fees_role_still_never_sees_when(self):
        caps = fresh_caps(self.fees)
        self.assertNotIn("view_schedule", caps)
        r = self.get(self.fees, reverse("fees_checklist"))
        self.assertNotContains(r, "Tuesday")
        self.assertNotContains(r, "Timetable")
        self.assertNotContains(r, " AM")


class Listing(FeesBase):
    def test_lists_only_active_enrolments_in_provider_course_student_order(self):
        zed = self.student("801", "Zed")
        abe = self.student("802", "Abe")
        self.enrol(zed, offering=self.o1)
        self.enrol(abe, offering=self.o1)
        e_b = self.enrol(self.student("803", "Bee"), offering=self.o2)
        self.withdraw(e_b)
        self.flush()
        html = self.get(self.a_ed, reverse("fees_checklist")).content.decode()
        self.assertNotIn("Bee, X", html)                          # withdrawn: not listed
        self.assertNotIn("Smith, Sam", html)                      # withdrawn
        self.assertLess(html.index("Abe, X"), html.index("Zed, X"))

    def test_providers_come_first_then_students(self):
        with use_school(self.a):
            p1, p2 = sorted({self.o1.provider.name, self.o2.provider.name}, key=str.lower)
        first, second = (self.o1, self.o2) if self.o1.provider.name == p1 else (self.o2, self.o1)
        late = self.student("810", "Zzlast")           # surname sorts last but is with the first provider
        early = self.student("811", "Aafirst")         # surname sorts first but is with the second provider
        self.enrol(late, offering=first)
        self.enrol(early, offering=second)
        html = self.get(self.a_ed, reverse("fees_checklist")).content.decode()
        self.assertLess(html.index("Zzlast, X"), html.index("Aafirst, X"))
        self.assertLess(html.index(p1), html.index(p2))

    def test_archived_enrolments_are_not_listed(self):
        e = self.enrol(self.student("804", "Hidden"))
        self.withdraw(e)
        self.post(self.a_ed, reverse("archive_student", args=[e.student_id]), {"reason": "No VET next year"})
        self.flush()
        self.assertNotContains(self.get(self.a_ed, reverse("fees_checklist")), "Hidden")

    def test_filters(self):
        e = self.enrol(self.student("805", "Todo"))
        self.save(self.a_ed, [self.e1], [self.e1])
        self.flush()
        r = self.get(self.a_ed, reverse("fees_checklist"), data={"show": "todo"})
        self.assertContains(r, "Todo, X")
        self.assertNotContains(r, "Nguyen, Alex")
        r = self.get(self.a_ed, reverse("fees_checklist"), data={"provider": "No such provider"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Nguyen, Alex")                    # unknown provider falls back to all

    def test_other_school_sees_nothing_of_ours(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        r = self.get(self.b_ed, reverse("fees_checklist"))
        self.assertNotContains(r, "Nguyen")
        self.assertContains(r, "No active enrolments")


class Ticking(FeesBase):
    def test_tick_untick_and_log(self):
        self.save(self.fees, [self.e1], [self.e1])
        t = self.ticks()[self.e1.pk]
        self.assertEqual((t.ticked_on, t.ticked_by_id), (datetime.date.today(), self.fees.pk))
        self.assertTrue(any(x.model == "fees checklist" and "1 ticked" in x.summary for x in self.logs()))
        self.save(self.fees, [self.e1], [])
        self.assertEqual(self.ticks(), {})
        self.assertTrue(any("0 ticked, 1 unticked" in x.summary for x in self.logs()))

    def test_only_rows_that_were_on_the_page_change(self):
        other = self.enrol(self.student("806", "Other"))
        self.save(self.a_ed, [self.e1, other], [self.e1, other])
        self.save(self.a_ed, [self.e1], [self.e1])                  # `other` wasn't shown, so it's untouched
        self.assertEqual(set(self.ticks()), {self.e1.pk, other.pk})

    def test_unchanged_save_logs_nothing(self):
        self.save(self.a_ed, [self.e1], [self.e1])
        n = len(self.logs())
        self.save(self.a_ed, [self.e1], [self.e1])
        self.assertEqual(len(self.logs()), n)

    def test_cannot_tick_another_schools_or_a_withdrawn_enrolment(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        self.assertEqual(self.save(self.b_ed, [self.e1], [self.e1]).status_code, 302)
        self.assertEqual(self.ticks(), {})
        e = self.enrol(self.student("807", "Gone"))
        self.withdraw(e)
        self.save(self.a_ed, [e], [e])
        self.assertNotIn(e.pk, self.ticks())

    def test_junk_input_is_ignored(self):
        r = self.post(self.a_ed, reverse("fees_save"), {"shown": ["x", "", str(self.e1.pk)], "ticked": ["99999", "abc"]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.ticks(), {})

    def test_the_back_link_cannot_leave_the_site(self):
        for bad in ("https://evil.example/", "//evil.example", "/withdrawals/"):
            r = self.save(self.a_ed, [self.e1], [self.e1], back=bad)
            self.assertEqual(r["Location"], reverse("fees_checklist"), bad)
        r = self.save(self.a_ed, [self.e1], [self.e1], back="/fees/?show=todo")
        self.assertEqual(r["Location"], "/fees/?show=todo")

    def test_a_new_years_enrolment_starts_unticked(self):
        self.save(self.a_ed, [self.e1], [self.e1])
        self.roll("confirm")
        new = self.live(student=self.alex)[0]
        self.assertNotEqual(new.pk, self.e1.pk)
        self.assertNotIn(new.pk, self.ticks())

    def test_deleting_an_enrolment_removes_its_tick(self):
        e = self.enrol(self.student("808", "Del"))
        self.save(self.a_ed, [e], [e])
        with use_school(self.a):
            Enrolment.objects.filter(pk=e.pk).delete()
        self.assertNotIn(e.pk, self.ticks())


class Export(FeesBase):
    def test_excel_has_the_five_columns_and_the_tick(self):
        self.save(self.a_ed, [self.e1], [self.e1])
        r = self.get(self.fees, reverse("fees_export"))
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        rows = list(ws.values)
        self.assertEqual(rows[0], ("Student ID", "Student", "Year Level", "Provider", "Course", "Fees Organised"))
        mine = [x for x in rows if x[1] == "Nguyen, Alex"][0]
        self.assertEqual((mine[0], mine[5]), ("101", "✓"))
        self.assertEqual(len(rows) - 1, len(self.live(status="Active")))
        self.assertTrue(any(x.action == "export" and x.model == "fees checklist" for x in self.logs()))

    def test_formula_text_is_defused(self):
        with use_school(self.a):
            Student.objects.filter(pk=self.alex.pk).update(surname="=HYPERLINK(1)")
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(self.get(self.a_ed, reverse("fees_export")).content)).active
        self.assertTrue(any(str(v).startswith("'=") for v in [c.value for row in ws.iter_rows() for c in row]))
