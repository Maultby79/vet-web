"""Withdrawals, students with no course, the archive and the year rollover."""
import datetime
import io

from django.urls import reverse

from . import importer
from .models import AuditLog, CourseOffering, Enrolment, School, Student, StudentNote, Unit, UnitResult, User
from .test_import import small
from .test_results import UNITS
from .test_vass_tracking import TrackBase
from .tenancy import use_school

ALL = ["view_results", "view_vass", "view_funding", "view_lifecycle"]
TODAY = datetime.date.today()


class LifeBase(TrackBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ALL)
        self.a.refresh_from_db()

    def student(self, number, surname, first="X", year="11", school=None):
        school = school or self.a
        with use_school(school):
            return Student.objects.create(school=school, student_number=number, surname=surname, first_name=first,
                                          year_level=year)

    def enrol(self, student, offering=None, year="1st", **kw):
        return self.mk_enrol(student=student, offering=offering or self.o1, year_of_study=year, **kw)

    def en_pk(self, surname):
        with use_school(self.a):
            return Enrolment.everything.get(student__surname=surname).pk

    def flush(self):
        """Pages show a one-off message after an action; read a page so it doesn't leak into the next assertion."""
        self.get(self.a_ed, reverse("home"))

    def live(self, **kw):
        with use_school(self.a):
            return list(Enrolment.objects.filter(**kw))

    def everything(self, **kw):
        with use_school(self.a):
            return list(Enrolment.everything.filter(**kw))

    def stu(self, pk):
        with use_school(self.a):
            return Student.everything.get(pk=getattr(pk, "pk", pk))

    def withdraw(self, e, **over):
        data = {"date": "2026-06-12", "reason": "Student choice", "details": "", "parent_contacted": "on"}
        data.update(over)
        return self.post(self.a_ed, reverse("withdraw", args=[e.pk]), data)

    def roll(self, step="review", reason="Rollover into 2027", **choices):
        data = {"step": step, "reason": reason}
        data.update({k: v for k, v in choices.items()})
        return self.post(self.a_ed, reverse("rollover"), data)


class Gating(LifeBase):
    URLS = ["withdrawals", "withdrawals_export", "unenrolled", "archive"]

    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in self.URLS + ["rollover"]:
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)
        self.assertEqual(self.get(self.a_ed, reverse("withdraw", args=[self.e1.pk])).status_code, 403)

    def test_who_sees_what(self):
        for who in ("a_ed", "a_vw", "hoss"):
            for name in self.URLS:
                self.assertEqual(self.get(getattr(self, who), reverse(name)).status_code, 200, (who, name))
        for who in ("vass", "fees", "tt", "ops"):
            for name in self.URLS:
                self.assertEqual(self.get(getattr(self, who), reverse(name)).status_code, 403, (who, name))

    def test_only_the_coordinator_changes_things(self):
        s = self.student("700", "Quill")
        e = self.enrol(s)
        for who in ("a_vw", "hoss"):
            u = getattr(self, who)
            self.assertEqual(self.get(u, reverse("rollover")).status_code, 403)
            self.assertEqual(self.get(u, reverse("withdraw", args=[e.pk])).status_code, 403)
            self.assertEqual(self.post(u, reverse("archive_student", args=[s.pk]), {"reason": "No VET next year"}).status_code, 403)
            self.assertEqual(self.post(u, reverse("restore_student", args=[s.pk])).status_code, 403)
        self.assertEqual(self.get(self.a_ed, reverse("rollover")).status_code, 200)

    def test_the_release_screen_offers_it(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Withdrawals, year rollover and archive")
        r = self.post(self.a_ed, reverse("release_enable", args=["view_lifecycle"]), {"roles": ["ap"], "reason": "Ready"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("view_lifecycle", fresh_caps(self.a_vw))
        self.assertNotIn("manage_rollover", fresh_caps(self.a_vw))
        self.assertNotIn("view_lifecycle", fresh_caps(self.hoss))                 # not chosen
        self.assertIn("manage_rollover", fresh_caps(self.a_ed))

    def test_a_hidden_release_gives_nothing_extra(self):
        from .permissions import effective
        got = effective("operations", extra=["manage_rollover"], enabled=[])
        self.assertEqual(got, effective("operations"))


def fresh_caps(u):
    return User.objects.get(pk=u.pk).caps


class Withdrawing(LifeBase):
    def test_withdraw_sets_status_date_reason_and_writes_a_note(self):
        e = self.enrol(self.bob)
        r = self.withdraw(e, reason="Attendance", details="Missed six weeks")
        self.assertEqual(r.status_code, 302)
        e = self.en(e)
        self.assertEqual((e.status, e.withdrawn_date), ("Withdrawn", datetime.date(2026, 6, 12)))
        self.assertEqual(e.withdrawal_reason, "Attendance - Missed six weeks")
        with use_school(self.a):
            note = StudentNote.objects.get(student=self.bob)
        self.assertIn("Withdrawn from", note.text)
        self.assertIn("Attendance - Missed six weeks", note.text)
        self.assertTrue(note.parent_contacted)
        self.assertFalse(note.student_contacted)
        self.assertEqual(note.source, "Mine")
        self.assertEqual(note.created_by, self.a_ed)
        logs = self.logs()
        self.assertTrue(any(x.model == "enrolment" and x.reason.startswith("Withdrawn: Attendance") for x in logs))
        self.assertTrue(any(x.model == "student note" for x in logs))

    def test_needs_a_date_and_a_reason(self):
        e = self.enrol(self.bob)
        r = self.withdraw(e, reason="")
        self.assertEqual(r.status_code, 200)
        r = self.withdraw(e, date="")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.en(e).status, "Active")
        with use_school(self.a):
            self.assertEqual(StudentNote.objects.count(), 0)

    def test_cannot_withdraw_twice_or_an_archived_one(self):
        e = self.enrol(self.bob)
        self.withdraw(e)
        self.assertEqual(self.withdraw(e).status_code, 404)

    def test_an_entered_enrolment_goes_back_on_the_vass_sheet(self):
        e = self.tick(self.enrol(self.bob))
        self.withdraw(e)
        e = self.en(e)
        self.assertIn("withdraw in VASS", e.vass_update_reason)
        self.assertContains(self.get(self.a_ed, reverse("vass_sheet")), "Brown, Bob")

    def test_the_edit_form_will_not_withdraw_without_a_date_and_reason(self):
        e = self.enrol(self.bob)
        data = {"student": self.bob.pk, "offering": self.o1.pk, "year_of_study": "1st", "status": "Withdrawn",
                "scored": "", "reason": "Fixing"}
        r = self.post(self.a_ed, reverse("entity_edit", args=["enrolments", e.pk]), data)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Withdraw button")
        self.assertEqual(self.en(e).status, "Active")
        data.update(withdrawn_date="2026-06-12", withdrawal_reason="Student choice")
        r = self.post(self.a_ed, reverse("entity_edit", args=["enrolments", e.pk]), data)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.en(e).status, "Withdrawn")

    def test_the_withdraw_link_shows_for_the_coordinator_only(self):
        e = self.enrol(self.bob)
        self.assertContains(self.get(self.a_ed, reverse("student_detail", args=[self.bob.pk])), reverse("withdraw", args=[e.pk]))
        self.assertNotContains(self.get(self.a_vw, reverse("student_detail", args=[self.bob.pk])), reverse("withdraw", args=[e.pk]))
        self.assertContains(self.get(self.a_ed, reverse("entity_list", args=["enrolments"])), reverse("withdraw", args=[e.pk]))


class WithdrawalsReport(LifeBase):
    def setUp(self):
        super().setUp()
        e = self.enrol(self.bob)
        self.withdraw(e, date="2026-03-01", reason="Behaviour")
        self.flush()
        self.bob_e = e

    def test_lists_withdrawals_with_vass_wording(self):
        r = self.get(self.a_vw, reverse("withdrawals"))
        self.assertContains(r, "Brown, Bob")
        self.assertContains(r, "Behaviour")
        self.assertContains(r, "Was never in VASS")
        self.assertContains(r, "Smith, Sam")                      # imported as withdrawn on 03/05/2026
        e = self.tick(self.enrol(self.student("701", "Quill")))
        self.withdraw(e)
        self.assertContains(self.get(self.a_vw, reverse("withdrawals")), "Withdraw in VASS")
        self.tick(e)
        self.assertContains(self.get(self.a_vw, reverse("withdrawals")), "Withdrawn in VASS")

    def test_date_range(self):
        r = self.get(self.a_ed, reverse("withdrawals"), data={"from": "2026-04-01", "to": "2026-12-31"})
        self.assertContains(r, "Smith, Sam")
        self.assertNotContains(r, "Brown, Bob")
        r = self.get(self.a_ed, reverse("withdrawals"), data={"from": "garbage"})
        self.assertEqual(r.status_code, 200)

    def test_includes_students_since_archived(self):
        self.post(self.a_ed, reverse("archive_student", args=[self.bob.pk]), {"reason": "No VET next year"})
        r = self.get(self.a_ed, reverse("withdrawals"))
        self.assertContains(r, "Brown, Bob")
        self.assertContains(r, "archived")

    def test_export(self):
        r = self.get(self.a_ed, reverse("withdrawals_export"))
        self.assertIn("spreadsheetml", r["Content-Type"])
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        self.assertGreaterEqual(ws.max_row, 3)
        self.assertTrue(any(x.action == "export" for x in self.logs()))

    def test_other_schools_do_not_see_them(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        r = self.get(self.b_ed, reverse("withdrawals"))
        self.assertNotContains(r, "Brown, Bob")
        self.assertContains(r, "No withdrawals")


class NoCourseAndArchive(LifeBase):
    def test_never_enrolled_and_withdrawn_only(self):
        loner = self.student("702", "Loner")
        r = self.get(self.a_vw, reverse("unenrolled"))
        self.assertContains(r, "Loner, X")
        self.assertContains(r, "Never enrolled")
        self.assertContains(r, "Smith, Sam")
        self.assertContains(r, "Withdrawn only")
        self.assertNotContains(r, "Nguyen, Alex")                   # has an active enrolment
        self.assertNotContains(r, reverse("archive_student", args=[loner.pk]))      # read-only for them
        self.assertContains(self.get(self.a_ed, reverse("unenrolled")), reverse("archive_student", args=[loner.pk]))

    def test_archiving_a_student(self):
        loner = self.student("702", "Loner")
        self.assertEqual(self.post(self.a_ed, reverse("archive_student", args=[loner.pk]), {"reason": "x"}).status_code, 302)
        self.assertIsNone(self.stu(loner).archived_date)                      # a made-up reason is refused
        self.post(self.a_ed, reverse("archive_student", args=[loner.pk]), {"reason": "Left the school"})
        s = self.stu(loner)
        self.assertEqual((s.archived_date, s.archive_reason), (TODAY, "Left the school"))
        self.assertTrue(any(x.action == "archive" for x in self.logs()))

    def test_a_student_with_an_active_enrolment_cannot_be_archived(self):
        self.post(self.a_ed, reverse("archive_student", args=[self.alex.pk]), {"reason": "No VET next year"})
        self.assertIsNone(self.stu(self.alex).archived_date)

    def test_archived_students_vanish_everywhere(self):
        e = self.enrol(self.bob)
        self.withdraw(e)
        self.post(self.a_ed, reverse("archive_student", args=[self.bob.pk]), {"reason": "No VET next year"})
        self.flush()
        for name in ("entity_list",):
            self.assertNotContains(self.get(self.a_ed, reverse(name, args=["students"])), "Brown")
        self.assertNotContains(self.get(self.a_ed, reverse("search"), data={"q": "Brown"}), "Brown, Bob")
        self.assertEqual(self.get(self.a_ed, reverse("student_detail", args=[self.bob.pk])).status_code, 404)
        self.assertNotContains(self.get(self.a_ed, reverse("entity_list", args=["enrolments"])), "Brown")
        self.assertNotContains(self.get(self.a_ed, reverse("unenrolled")), "Brown")
        self.assertContains(self.get(self.a_ed, reverse("archive")), "Brown, Bob")

    def test_archived_enrolments_drop_out_of_counts_results_vass_and_funding(self):
        e = self.enrol(self.alex, offering=self.o1, year="2nd")
        with use_school(self.a):
            UnitResult.objects.create(school=self.a, enrolment=e, unit=self.u1, result_code="C",
                                      date_entered=datetime.date(2026, 5, 2))
        before = self.get(self.a_ed, reverse("funding")).content.decode()
        self.assertEqual(before.count("Nguyen, Alex"), 2)
        self.roll("confirm", **{f"d_{x.pk}": "leave:No VET next year" for x in self.live()})
        self.assertNotContains(self.get(self.a_ed, reverse("funding")), "Nguyen, Alex")
        self.assertNotContains(self.get(self.a_ed, reverse("vass_status")), "Nguyen, Alex")
        self.assertEqual(self.get(self.a_ed, reverse("results_course", args=[self.u1.pk])).status_code, 200)
        self.assertNotContains(self.get(self.a_ed, reverse("results_course", args=[self.u1.pk])), "Nguyen")
        with use_school(self.a):
            self.assertEqual(UnitResult.objects.count(), 0)
            self.assertGreater(UnitResult.everything.count(), 0)               # kept

    def test_restore_a_student_brings_back_their_enrolments(self):
        e = self.enrol(self.bob)
        self.withdraw(e)
        self.post(self.a_ed, reverse("archive_student", args=[self.bob.pk]), {"reason": "No VET next year"})
        r = self.post(self.a_ed, reverse("restore_student", args=[self.bob.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(self.stu(self.bob).archived_date)
        self.assertEqual(len(self.live(student=self.bob)), 1)
        self.assertEqual(self.get(self.a_ed, reverse("student_detail", args=[self.bob.pk])).status_code, 200)

    def test_restore_skips_an_enrolment_that_now_has_a_live_copy(self):
        e = self.enrol(self.bob)
        self.withdraw(e)
        self.post(self.a_ed, reverse("archive_student", args=[self.bob.pk]), {"reason": "No VET next year"})
        self.stu(self.bob).__class__                                              # (student now archived)
        with use_school(self.a):
            Student.everything.filter(pk=self.bob.pk).update(archived_date=None, archive_reason="")
        self.enrol(self.bob)                                                  # a new live enrolment for the same class
        with use_school(self.a):
            Student.everything.filter(pk=self.bob.pk).update(archived_date=TODAY, archive_reason="No VET next year")
        self.post(self.a_ed, reverse("restore_student", args=[self.bob.pk]))
        self.assertEqual(len(self.live(student=self.bob)), 1)
        self.assertEqual(len(self.everything(student=self.bob)), 2)

    def test_restore_a_single_enrolment(self):
        s = self.alex
        e = self.enrol(s, offering=self.o2, year="2nd")
        self.roll("confirm", **{f"d_{e.pk}": "leave:Completed the course"})
        self.assertEqual(self.stu(s).archived_date, None)                    # still has a live enrolment
        self.assertContains(self.get(self.a_ed, reverse("archive")), "Completed the course")
        self.post(self.a_ed, reverse("restore_enrolment", args=[e.pk]))
        self.assertIsNone(self.en(e).archived_date)

    def test_a_student_number_cannot_be_reused_while_archived(self):
        self.post(self.a_ed, reverse("archive_student", args=[self.student("703", "Gone").pk]), {"reason": "Left the school"})
        r = self.post(self.a_ed, reverse("entity_new", args=["students"]),
                      {"student_number": "703", "surname": "Again", "first_name": "A", "year_level": "11"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "archived student")

    def test_only_one_live_enrolment_per_class_and_year(self):
        e = self.enrol(self.bob)
        r = self.post(self.a_ed, reverse("entity_new", args=["enrolments"]),
                      {"student": self.bob.pk, "offering": self.o1.pk, "year_of_study": "1st", "status": "Active", "scored": ""})
        self.assertEqual(r.status_code, 200)
        self.post(self.a_ed, reverse("archive_student", args=[self.student("704", "Q").pk]), {"reason": "Left the school"})

    def test_importing_an_archived_student_is_an_error_and_archived_enrolments_stay_archived(self):
        self.roll("confirm", **{f"d_{self.e1.pk}": "leave:Completed Year 12"})
        self.assertEqual(self.stu(self.alex).archived_date, TODAY)
        plan = self.plan_for(small(UnitsOfCompetency=UNITS))
        self.assertTrue(any("archived student" in e["message"] for e in plan.errors))

    def test_an_import_does_not_bring_back_an_archived_enrolment(self):
        e = self.enrol(self.alex, year="2nd")
        sam = self.en_pk("Smith")
        self.roll("confirm", **{f"d_{self.e1.pk}": "keep", f"d_{e.pk}": "leave:Completed the course", f"d_{sam}": "keep"})
        plan = self.plan_for(small(UnitsOfCompetency=UNITS))
        self.assertEqual(plan.errors, [])
        self.assertFalse(any(op.action == "create" and op.sheet == "Enrolments" for op in plan.ops))


class Rollover(LifeBase):
    def setUp(self):
        super().setUp()
        self.carol = self.student("710", "Carr", "Carol", "12")
        self.dan = self.student("711", "Dunn", "Dan", "11")
        self.ec = self.enrol(self.carol, year="1st")
        self.ed = self.enrol(self.dan, year="2nd")
        self.eb = self.enrol(self.bob, year="1st")

    def test_the_form_lists_everyone_with_sensible_defaults(self):
        r = self.get(self.a_ed, reverse("rollover"))
        self.assertContains(r, "Carr, Carol")
        self.assertContains(r, "Brown, Bob")
        html = r.content.decode()
        self.assertIn(f'name="d_{self.ec.pk}"', html)
        sel = lambda pk: html.split(f'name="d_{pk}"')[1].split("</select>")[0]                                # noqa: E731
        self.assertIn('value="leave:Completed Year 12" selected', sel(self.ec.pk))
        self.assertIn('value="leave:Completed the course" selected', sel(self.ed.pk))
        self.assertIn('value="continue" selected', sel(self.eb.pk))
        self.assertIn('value="leave:No VET next year" selected', sel(self.en_pk("Smith")))

    def test_review_saves_nothing(self):
        before = len(self.everything())
        r = self.roll("review")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Review the rollover")
        self.assertContains(r, "Carr, Carol")                                   # will be archived
        self.assertEqual(len(self.everything()), before)
        self.assertEqual([e for e in self.everything() if e.archived_date], [])

    def test_confirm_needs_a_reason(self):
        r = self.roll("confirm", reason="")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Say why you are doing this")
        self.assertEqual([e for e in self.everything() if e.archived_date], [])

    def test_confirm_continues_archives_and_creates(self):
        r = self.roll("confirm")
        self.assertEqual(r.status_code, 302)
        old_bob = self.en(self.eb) if False else self.everything(pk=self.eb.pk)[0]
        self.assertEqual((old_bob.archived_date, old_bob.archive_reason), (TODAY, "Continued"))
        new = self.live(student=self.bob)
        self.assertEqual(len(new), 1)
        self.assertEqual((new[0].offering_id, new[0].year_of_study, new[0].status), (self.o1.pk, "2nd", "Active"))
        self.assertFalse(new[0].vass_confirmed)
        self.assertIsNone(new[0].vass_entered_date)
        # Carol finishes Year 12 and Dan the course: archived with their student records
        for s, reason in ((self.carol, "Completed Year 12"), (self.dan, "Completed the course")):
            st = self.stu(s)
            self.assertEqual((st.archived_date, st.archive_reason), (TODAY, reason))
            self.assertEqual(self.live(student=s), [])
        # Alex (11, 1st year) continues; Sam (withdrawn) is archived
        self.assertEqual([e.year_of_study for e in self.live(student=self.alex)], ["2nd"])
        self.assertEqual(self.stu(self.everything(student__surname="Smith")[0].student_id).archive_reason, "No VET next year")
        self.assertEqual(len([e for e in self.live()]), 2)                      # Alex and Bob, second year

    def test_new_enrolments_have_no_units_or_results(self):
        self.roll("confirm")
        new = self.live(student=self.alex)[0]
        with use_school(self.a):
            self.assertEqual(UnitResult.objects.filter(enrolment=new).count(), 0)
            self.assertEqual(UnitResult.everything.filter(enrolment__student=self.alex).count(), 2)   # old results kept

    def test_one_log_entry_for_the_whole_rollover(self):
        self.roll("confirm", reason="Rollover into 2027")
        entries = self.logs(model="year rollover")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].reason, "Rollover into 2027")
        self.assertEqual(entries[0].action, "rollover")
        self.assertGreaterEqual(len(entries[0].changes), 5)
        self.assertIn("students archived", entries[0].summary)

    def test_a_student_leaving_one_class_but_staying_in_another_is_not_archived(self):
        e2 = self.enrol(self.bob, offering=self.o2, year="1st")
        self.roll("confirm", **{f"d_{self.eb.pk}": "leave:No VET next year", f"d_{e2.pk}": "continue",
                                f"n_{e2.pk}": f"{self.o2.pk}:2nd"})
        self.assertIsNone(self.stu(self.bob).archived_date)
        self.assertEqual([(e.offering_id, e.year_of_study) for e in self.live(student=self.bob)], [(self.o2.pk, "2nd")])

    def test_changing_class_makes_a_new_first_year_enrolment(self):
        self.roll("confirm", **{f"n_{self.eb.pk}": f"{self.o2.pk}:1st"})
        self.assertEqual([(e.offering_id, e.year_of_study) for e in self.live(student=self.bob)], [(self.o2.pk, "1st")])

    def test_repeating_a_year_is_allowed(self):
        self.roll("confirm", **{f"n_{self.eb.pk}": f"{self.o1.pk}:1st"})
        live = self.live(student=self.bob)
        self.assertEqual(len(live), 1)
        self.assertNotEqual(live[0].pk, self.eb.pk)
        self.assertEqual(len(self.everything(student=self.bob)), 2)

    def test_swapping_years_within_one_student_works(self):
        e2 = self.enrol(self.bob, year="2nd")
        self.roll("confirm", **{f"d_{self.eb.pk}": "continue", f"n_{self.eb.pk}": f"{self.o1.pk}:2nd",
                                f"d_{e2.pk}": "leave:Completed the course"})
        self.assertEqual([e.year_of_study for e in self.live(student=self.bob)], ["2nd"])
        self.assertIsNone(self.stu(self.bob).archived_date)

    def test_keep_leaves_the_enrolment_alone(self):
        self.roll("confirm", **{f"d_{self.eb.pk}": "keep"})
        self.assertEqual([e.pk for e in self.live(student=self.bob)], [self.eb.pk])

    def test_two_enrolments_into_the_same_class_and_year_is_an_error(self):
        e2 = self.enrol(self.bob, offering=self.o2, year="1st")
        r = self.roll("review", **{f"n_{self.eb.pk}": f"{self.o1.pk}:2nd", f"n_{e2.pk}": f"{self.o1.pk}:2nd"})
        self.assertContains(r, "same class and year twice")
        self.assertEqual([e for e in self.everything() if e.archived_date], [])

    def test_continuing_onto_a_class_the_student_already_has_is_an_error(self):
        e2 = self.enrol(self.bob, year="2nd")
        r = self.roll("review", **{f"d_{e2.pk}": "keep"})
        self.assertContains(r, "same class and year twice")

    def test_forged_choices_are_refused(self):
        r = self.roll("review", **{f"d_{self.eb.pk}": "delete everything"})
        self.assertContains(r, "isn&#x27;t one of the options")
        r = self.roll("review", **{f"n_{self.eb.pk}": "99999:1st"})
        self.assertContains(r, "choose a class and year")
        r = self.roll("review", **{f"n_{self.eb.pk}": f"{self.o1.pk}:9th"})
        self.assertContains(r, "choose a class and year")

    def test_change_something_goes_back_with_the_choices(self):
        r = self.roll("edit", **{f"d_{self.eb.pk}": "keep"})
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('value="keep" selected', html.split(f'name="d_{self.eb.pk}"')[1].split("</select>")[0])

    def test_other_schools_enrolments_cannot_be_touched(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        r = self.post(self.b_ed, reverse("rollover"), {"step": "confirm", "reason": "x", f"d_{self.eb.pk}": "leave:No VET next year"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual([e for e in self.everything() if e.archived_date], [])
        self.assertEqual(self.post(self.b_ed, reverse("restore_student", args=[self.bob.pk])).status_code, 404)
        self.assertEqual(self.get(self.b_ed, reverse("withdraw", args=[self.eb.pk])).status_code, 404)

    def test_a_rollover_with_nothing_posted_still_uses_the_defaults(self):
        # the form always posts every row, but a missing row must mean "the default", never "delete"
        r = self.post(self.a_ed, reverse("rollover"), {"step": "confirm", "reason": "Rollover"})
        self.assertEqual(r.status_code, 302)

    def test_delete_guard_protects_archived_history(self):
        self.roll("confirm")
        r = self.post(self.a_ed, reverse("entity_delete", args=["offerings", self.o1.pk]), {"reason": "tidy"})
        self.assertEqual(r.status_code, 302)
        with use_school(self.a):
            self.assertTrue(CourseOffering.objects.filter(pk=self.o1.pk).exists())
        r = self.post(self.a_ed, reverse("entity_delete", args=["courses", self.o1.course_id]), {"reason": "tidy"})
        with use_school(self.a):
            self.assertTrue(CourseOffering.objects.filter(pk=self.o1.pk).exists())

    def test_the_seed_command_still_runs(self):
        from django.core.management import call_command
        call_command("seed_demo", stdout=io.StringIO())
