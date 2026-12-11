"""Each role does what its school said it should: Timetable sees when, Fees doesn't, Operations sees only buses,
Assistant principals read everything and change nothing, VASS administrators tick things off without editing."""
import datetime
from django.urls import reverse

from .models import AuditLog, Enrolment, StudentNote, User
from .test_import import ImportBase, PW, small
from .tenancy import use_school
from .views import offering_heading


class RoleBase(ImportBase):
    def setUp(self):
        self.run_import(small())
        mk = lambda n, role: User.objects.create_user(n, password=PW, role=role, school=self.a)  # noqa: E731
        self.tt = mk("r_tt", User.TIMETABLE)
        self.fees = mk("r_fees", User.FEES)
        self.ops = mk("r_ops", User.OPERATIONS)
        self.ap = mk("r_ap", User.AP)
        self.vass = mk("r_vass", User.VASS)
        with use_school(self.a):
            self.enrol = Enrolment.objects.for_school(self.a).filter(vass_confirmed=False).first()
            self.student = self.enrol.student
            StudentNote.objects.create(school=self.a, student=self.student, text="Private welfare note", created_by=self.a_ed)
            off = self.enrol.offering
            self.when = f"{off.schedule_day} {off.session}".strip()      # e.g. "Tuesday AM" for this student's class
            self.provider_name = off.provider.name

    def get(self, user, url, **kw):
        self.client.force_login(user)
        return self.client.get(url, **kw)

    def enrol_url(self):
        return reverse("entity_list", args=["enrolments"])


class Timetable(RoleBase):
    def test_sees_who_when_and_where(self):
        page = self.get(self.tt, self.enrol_url())
        self.assertContains(page, "Alpha Training")
        self.assertContains(page, self.when)
        page = self.get(self.tt, reverse("entity_list", args=["offerings"]))
        self.assertContains(page, "<th>Day</th>")
        self.assertContains(self.get(self.tt, reverse("student_detail", args=[self.student.pk])), self.when)

    def test_read_only_and_nothing_else(self):
        self.assertEqual(self.get(self.tt, reverse("entity_new", args=["students"])).status_code, 403)
        self.assertEqual(self.get(self.tt, reverse("school_bus")).status_code, 403)
        self.assertEqual(self.get(self.tt, reverse("audit_log")).status_code, 403)
        self.assertEqual(self.get(self.tt, reverse("note_new", args=[self.student.pk])).status_code, 403)
        self.assertNotContains(self.get(self.tt, reverse("student_detail", args=[self.student.pk])), "Private welfare note")
        self.assertEqual(self.client.post(reverse("enrolment_vass", args=[self.enrol.pk])).status_code, 403)


class Fees(RoleBase):
    def test_sees_who_does_what_and_where(self):
        page = self.get(self.fees, self.enrol_url())
        self.assertContains(page, "Smith")
        self.assertContains(page, "AAA111")
        self.assertContains(page, "Alpha Training")
        self.assertContains(page, "North")                         # where

    def test_never_sees_when_on_any_page(self):
        urls = [self.enrol_url(), reverse("entity_list", args=["offerings"]),
                reverse("student_detail", args=[self.student.pk]),
                reverse("search"), reverse("entity_list", args=["students"])]
        for url in urls:
            kw = {"data": {"q": "alpha"}} if url == reverse("search") else {}
            page = self.get(self.fees, url, **kw)
            self.assertEqual(page.status_code, 200, url)
            for word in (self.when, "Session", "<th>Day</th>"):
                self.assertNotContains(page, word, msg_prefix=f"{url}: ")

    def test_enrolment_grouping_heading_has_no_schedule(self):
        self.assertContains(self.get(self.fees, self.enrol_url()), "AAA111 — Cert II Alpha @ Alpha Training — North")
        self.assertNotContains(self.get(self.fees, self.enrol_url()), "(Tuesday AM)")

    def test_cannot_use_bus_notes_or_change_anything(self):
        self.assertEqual(self.get(self.fees, reverse("school_bus")).status_code, 403)
        self.assertNotContains(self.get(self.fees, reverse("student_detail", args=[self.student.pk])), "Private welfare note")
        self.assertEqual(self.get(self.fees, reverse("entity_edit", args=["enrolments", self.enrol.pk])).status_code, 403)


class Operations(RoleBase):
    def test_sees_the_bus_breakdown(self):
        self.assertEqual(self.get(self.ops, reverse("school_bus")).status_code, 200)

    def test_home_goes_straight_to_the_bus_page(self):
        self.client.force_login(self.ops)
        self.assertRedirects(self.client.get(reverse("home")), reverse("school_bus"))

    def test_sees_no_students_enrolments_or_search(self):
        for url in (reverse("entity_list", args=["students"]), self.enrol_url(),
                    reverse("entity_list", args=["offerings"]), reverse("entity_list", args=["providers"]),
                    reverse("student_detail", args=[self.student.pk]), reverse("search"), reverse("audit_log")):
            self.assertEqual(self.get(self.ops, url).status_code, 403, url)

    def test_sidebar_shows_only_the_bus(self):
        page = self.get(self.ops, reverse("school_bus"))
        self.assertContains(page, "Bus Runs")
        self.assertContains(page, "Course breakdown")
        for word in ("Student Roster", ">Enrolments<", "Providers &amp; Courses", "Dashboard", "Search"):
            self.assertNotContains(page, word)

    def test_sees_enrolment_numbers_per_course_and_nothing_personal(self):
        page = self.get(self.ops, reverse("course_breakdown"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "AAA111")
        self.assertContains(page, "Cert II Alpha")
        self.assertContains(page, "Alpha Training")
        self.assertContains(page, self.when)                       # they already see when on the bus page
        for private in ("Smith", "Nguyen", "Private welfare note", "101", "USI"):
            self.assertNotContains(page, private)

    def test_course_counts_are_right(self):
        with use_school(self.a):
            course = self.enrol.offering.course
            active = Enrolment.objects.for_school(self.a).filter(status="Active", offering__course=course).count()
        page = self.get(self.ops, reverse("course_breakdown"))
        self.assertContains(page, f"{course.code} — {course.name}")
        self.assertContains(page, f"{active} enrolled")

    def test_breakdown_never_counts_another_schools_students(self):
        self.run_import(small(), school=self.b, user=self.b_ed)
        with use_school(self.a):
            total_a = Enrolment.objects.for_school(self.a).filter(status="Active").count()
        page = self.get(self.ops, reverse("course_breakdown"))
        self.assertContains(page, f"{total_a} active enrolment")


class AssistantPrincipal(RoleBase):
    def test_reads_everything_except_notes(self):
        for url in (reverse("entity_list", args=["students"]), self.enrol_url(), reverse("entity_list", args=["offerings"]),
                    reverse("school_bus"), reverse("audit_log"), reverse("home"),
                    reverse("student_detail", args=[self.student.pk])):
            self.assertEqual(self.get(self.ap, url).status_code, 200, url)
        page = self.get(self.ap, reverse("student_detail", args=[self.student.pk]))
        self.assertContains(page, self.when)

    def test_never_sees_student_notes(self):
        page = self.get(self.ap, reverse("student_detail", args=[self.student.pk]))
        self.assertNotContains(page, "Private welfare note")
        self.assertNotContains(page, "<h2>Notes</h2>")
        self.assertEqual(self.get(self.ap, reverse("note_new", args=[self.student.pk])).status_code, 403)

    def test_changes_nothing(self):
        self.client.force_login(self.ap)
        for url in (reverse("entity_new", args=["students"]), reverse("entity_edit", args=["students", self.student.pk]),
                    reverse("import_upload"), reverse("school_settings"), reverse("staff_list"),
                    reverse("note_new", args=[self.student.pk])):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        for url in (reverse("entity_delete", args=["students", self.student.pk]), reverse("enrolment_vass", args=[self.enrol.pk])):
            self.assertEqual(self.client.post(url, {"reason": "x"}).status_code, 403, url)
        with use_school(self.a):
            self.assertFalse(Enrolment.objects.get(pk=self.enrol.pk).vass_confirmed)

    def test_no_edit_buttons_shown(self):
        page = self.get(self.ap, reverse("entity_list", args=["students"]))
        self.assertNotContains(page, "Add new")
        self.assertNotContains(page, ">Edit<")


class VassTick(RoleBase):
    """Only the VET Coordinator ticks an enrolment as entered in VASS."""
    def tick(self, user=None, enrol=None, **data):
        self.client.force_login(user or self.a_ed)
        return self.client.post(reverse("enrolment_vass", args=[(enrol or self.enrol).pk]), data)

    def state(self):
        with use_school(self.a):
            return Enrolment.objects.get(pk=self.enrol.pk)

    def logs(self):
        with use_school(self.a):
            return list(AuditLog.objects.filter(school=self.a, model="enrolment"))

    def test_tick_marks_entered_and_is_logged_automatically(self):
        r = self.tick(next=self.enrol_url())
        self.assertRedirects(r, self.enrol_url())
        self.assertTrue(self.state().vass_confirmed)
        (entry,) = self.logs()
        self.assertEqual(entry.reason, "Entered in VASS")
        self.assertEqual(entry.user, self.a_ed)
        self.assertEqual(entry.changes, [{"field": "Entered into VASS", "old": "No", "new": "Yes"},
                                         {"field": "Entered in VASS on", "old": "", "new": datetime.date.today().isoformat()}])

    def test_tick_changes_nothing_else_even_if_more_is_posted(self):
        before = self.state()
        self.tick(status="Withdrawn", year_of_study="3rd", student=self.a_ed.pk, vass_confirmed="")
        after = self.state()
        self.assertEqual((after.status, after.year_of_study, after.student_id, after.offering_id),
                         (before.status, before.year_of_study, before.student_id, before.offering_id))
        self.assertTrue(after.vass_confirmed)

    def test_ticking_twice_logs_once(self):
        self.tick()
        self.tick()
        self.assertEqual(len(self.logs()), 1)

    def test_undo_needs_a_reason(self):
        self.tick()
        self.tick(action="undo")
        self.assertTrue(self.state().vass_confirmed)
        self.tick(action="undo", reason="  ")
        self.assertTrue(self.state().vass_confirmed)
        self.tick(action="undo", reason="Entered against the wrong student")
        self.assertFalse(self.state().vass_confirmed)
        self.assertEqual(self.logs()[0].reason, "Entered against the wrong student")

    def test_the_vass_administrator_cannot_tick_anything(self):
        self.assertEqual(self.tick(user=self.vass).status_code, 403)
        self.assertEqual(self.tick(user=self.vass, action="undo", reason="x").status_code, 403)
        self.assertFalse(self.state().vass_confirmed)
        self.assertEqual(self.logs(), [])

    def test_vass_administrator_cannot_edit_or_delete_enrolments(self):
        self.client.force_login(self.vass)
        self.assertEqual(self.client.get(reverse("entity_edit", args=["enrolments", self.enrol.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("entity_delete", args=["enrolments", self.enrol.pk]), {"reason": "x"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("entity_new", args=["enrolments"])).status_code, 403)
        self.assertNotContains(self.client.get(self.enrol_url()), ">Edit<")

    def test_other_schools_enrolments_cannot_be_ticked(self):
        from .test_import import small as sm
        self.run_import(sm(), school=self.b, user=self.b_ed)
        with use_school(self.b):
            Enrolment.objects.for_school(self.b).update(vass_confirmed=False)
            theirs = Enrolment.objects.for_school(self.b).first()
        self.assertEqual(self.tick(enrol=theirs).status_code, 404)
        with use_school(self.b):
            self.assertFalse(Enrolment.objects.get(pk=theirs.pk).vass_confirmed)

    def test_redirect_cannot_leave_the_site(self):
        r = self.tick(next="https://evil.example/phish")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.url.startswith("/"))
        r = self.tick(next="//evil.example/phish")
        self.assertTrue(r.url.startswith("/") and not r.url.startswith("//"))

    def test_get_is_not_allowed(self):
        self.client.force_login(self.a_ed)
        self.assertEqual(self.client.get(reverse("enrolment_vass", args=[self.enrol.pk])).status_code, 405)

    def test_vet_coordinator_ticks_with_the_button(self):
        page = self.get(self.a_ed, self.enrol_url())
        self.assertContains(page, "Entered in VASS")
        self.tick()
        self.assertTrue(self.state().vass_confirmed)

    def test_only_people_with_the_feature_see_the_button(self):
        for u in (self.tt, self.fees, self.ap, self.vass):
            self.assertNotContains(self.get(u, self.enrol_url()), "Entered in VASS")

class VassDoubleCheck(RoleBase):
    """The VASS administrator marks a printed sheet by hand; the VET Coordinator ticks the same enrolments in the app."""
    def setUp(self):
        super().setUp()
        self.sheet = reverse("vass_sheet")
        self.checkoff = reverse("vass_checkoff")
        with use_school(self.a):                      # the fixture's active enrolment starts out already ticked
            Enrolment.objects.for_school(self.a).filter(status="Active").update(vass_confirmed=False)
            self.enrol = Enrolment.objects.for_school(self.a).filter(vass_confirmed=False, status="Active").first()
            self.student = self.enrol.student

    def logs(self, model):
        with use_school(self.a):
            return list(AuditLog.objects.filter(school=self.a, model=model))

    def ticked(self):
        with use_school(self.a):
            return set(Enrolment.objects.for_school(self.a).filter(vass_confirmed=True).values_list("pk", flat=True))

    def test_vass_administrator_gets_a_sheet_with_what_they_need_to_enter(self):
        page = self.get(self.vass, self.sheet)
        self.assertContains(page, "VASS entry sheet")
        self.assertContains(page, self.student.student_number)
        self.assertContains(page, self.student.surname)
        self.assertContains(page, "Alpha Training")
        self.assertContains(page, 'class="box"')                       # a box to mark by hand
        self.assertContains(page, "Checked in the app by")

    def test_the_sheet_changes_nothing_and_has_no_tick_buttons(self):
        before = self.ticked()
        page = self.get(self.vass, self.sheet)
        self.assertEqual(self.ticked(), before)
        self.assertNotContains(page, 'name="enrolments"')
        self.assertNotContains(page, "Entered in VASS")
        self.assertNotContains(page, "Check off a returned sheet")
        self.assertNotContains(page, self.when)                          # no "when" for someone who can't see it

    def test_the_sheet_lists_only_active_enrolments_not_yet_entered(self):
        with use_school(self.a):
            withdrawn = Enrolment.objects.for_school(self.a).filter(status="Withdrawn", vass_confirmed=False).first()
            self.assertIsNotNone(withdrawn)
            gone = withdrawn.student.student_number
        page = self.get(self.vass, self.sheet)
        self.assertContains(page, f"<td>{self.student.student_number}</td>")
        self.assertNotContains(page, f"<td>{gone}</td>")                      # withdrawn: nothing to enter
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.enrol.pk).update(vass_confirmed=True)       # already entered
        page = self.get(self.vass, self.sheet)
        self.assertNotContains(page, f"<td>{self.student.student_number}</td>")
        self.assertContains(page, "Nothing is waiting to be entered in VASS.")

    def test_printing_is_recorded_in_the_change_log(self):
        self.get(self.vass, self.sheet)
        (entry,) = self.logs("VASS sheet")
        self.assertEqual((entry.action, entry.user), ("print", self.vass))
        self.assertIn("enrolment", entry.summary)

    def test_only_people_who_can_see_enrolments_get_the_sheet(self):
        self.assertEqual(self.get(self.ops, self.sheet).status_code, 403)
        for u in (self.vass, self.tt, self.fees, self.ap, self.a_ed):
            self.assertEqual(self.get(u, self.sheet).status_code, 200)

    def test_only_the_vet_coordinator_sees_the_check_off_page(self):
        for u in (self.vass, self.ap, self.tt, self.fees, self.ops):
            self.assertEqual(self.get(u, self.checkoff).status_code, 403)
            self.client.force_login(u)
            self.assertEqual(self.client.post(self.checkoff, {"enrolments": [self.enrol.pk]}).status_code, 403)
        self.assertEqual(self.ticked() & {self.enrol.pk}, set())
        page = self.get(self.a_ed, self.checkoff)
        self.assertContains(page, self.student.student_number)
        self.assertContains(self.get(self.a_ed, self.sheet), "Check off a returned sheet")

    def test_coordinator_ticks_what_the_sheet_showed_and_each_is_logged(self):
        self.client.force_login(self.a_ed)
        r = self.client.post(self.checkoff, {"enrolments": [self.enrol.pk]})
        self.assertRedirects(r, self.checkoff)
        self.assertIn(self.enrol.pk, self.ticked())
        (entry,) = self.logs("enrolment")
        self.assertEqual(entry.user, self.a_ed)
        self.assertEqual(entry.reason, "Entered in VASS (checked against printed sheet)")
        self.assertEqual(entry.changes, [{"field": "Entered into VASS", "old": "No", "new": "Yes"},
                                         {"field": "Entered in VASS on", "old": "", "new": datetime.date.today().isoformat()}])

    def test_only_ticked_boxes_are_ticked(self):
        with use_school(self.a):
            others = [e.pk for e in Enrolment.objects.for_school(self.a).filter(vass_confirmed=False).exclude(pk=self.enrol.pk)]
        self.client.force_login(self.a_ed)
        self.client.post(self.checkoff, {"enrolments": [self.enrol.pk]})
        self.assertEqual(self.ticked() & set(others), set())

    def test_check_off_ignores_other_schools_withdrawn_and_junk(self):
        from .test_import import small as sm
        self.run_import(sm(), school=self.b, user=self.b_ed)
        with use_school(self.b):
            theirs = Enrolment.objects.for_school(self.b).first()
            Enrolment.objects.filter(pk=theirs.pk).update(vass_confirmed=False)
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.enrol.pk).update(status="Withdrawn")
        self.client.force_login(self.a_ed)
        r = self.client.post(self.checkoff, {"enrolments": [theirs.pk, self.enrol.pk, "abc", ""]})
        self.assertRedirects(r, self.checkoff)
        with use_school(self.b):
            self.assertFalse(Enrolment.objects.get(pk=theirs.pk).vass_confirmed)
        self.assertNotIn(self.enrol.pk, self.ticked())
        self.assertEqual(self.logs("enrolment"), [])

    def test_ticking_again_does_not_log_twice(self):
        self.client.force_login(self.a_ed)
        self.client.post(self.checkoff, {"enrolments": [self.enrol.pk]})
        self.client.post(self.checkoff, {"enrolments": [self.enrol.pk]})
        self.assertEqual(len(self.logs("enrolment")), 1)

    def test_a_coordinator_can_grant_the_vass_administrator_the_tick(self):
        User.objects.filter(pk=self.vass.pk).update(extra_capabilities=["confirm_vass"])
        self.client.force_login(User.objects.get(pk=self.vass.pk))
        self.assertEqual(self.client.get(self.checkoff).status_code, 200)

    def test_sidebar_links_follow_the_features(self):
        self.assertContains(self.get(self.vass, self.enrol_url()), "VASS sheet (print)")
        self.assertNotContains(self.get(self.vass, self.enrol_url()), "Check off VASS")
        self.assertContains(self.get(self.a_ed, self.enrol_url()), "Check off VASS")
        self.assertNotContains(self.get(self.ops, reverse("school_bus")), "VASS sheet")

    def test_head_of_senior_school_can_look_but_not_change(self):
        hoss = User.objects.create_user("r_hoss2", password=PW, role=User.HOSS, school=self.a)
        self.assertEqual(self.get(hoss, self.sheet).status_code, 200)
        self.assertEqual(self.get(hoss, self.checkoff).status_code, 403)
        self.assertEqual(self.get(hoss, reverse("entity_new", args=["students"])).status_code, 403)


class BreakdownVisibility(RoleBase):
    def test_who_can_open_the_breakdown(self):
        for u in (self.tt, self.fees, self.ap, self.vass, self.ops, self.a_ed):
            self.assertEqual(self.get(u, reverse("course_breakdown")).status_code, 200, u.username)

    def test_someone_with_it_switched_off_cannot_open_it(self):
        nobody = User.objects.create_user("r_nobody", password=PW, role=User.FEES, school=self.a,
                                          denied_capabilities=["view_students", "view_enrolments", "view_course_counts"])
        self.assertEqual(nobody.caps, set())
        self.assertEqual(self.get(nobody, reverse("course_breakdown")).status_code, 403)

    def test_fees_and_vass_see_numbers_but_not_when(self):
        for u in (self.fees, self.vass):
            page = self.get(u, reverse("course_breakdown"))
            self.assertContains(page, "AAA111")
            self.assertNotContains(page, self.when)
            self.assertNotContains(page, "<th>Day</th>")

    def test_timetable_and_ap_see_when_on_the_breakdown(self):
        for u in (self.tt, self.ap):
            self.assertContains(self.get(u, reverse("course_breakdown")), self.when)


class FeesStudentRecord(RoleBase):
    def test_fees_can_open_the_full_student_record(self):
        with use_school(self.a):
            self.student.guardian_email = "parent@example.org"
            self.student.usi = "ABC1234567"
            self.student.save()
        page = self.get(self.fees, reverse("student_detail", args=[self.student.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.student.surname)
        self.assertContains(page, "parent@example.org")
        self.assertContains(page, "ABC1234567")
        self.assertContains(page, self.provider_name)
        self.assertNotContains(page, self.when)
        self.assertNotContains(page, "Private welfare note")
        self.assertEqual(self.get(self.fees, reverse("entity_edit", args=["students", self.student.pk])).status_code, 403)

    def test_fees_roster_links_to_the_record(self):
        page = self.get(self.fees, reverse("entity_list", args=["students"]))
        self.assertContains(page, reverse("student_detail", args=[self.student.pk]))


class HeadOfSeniorSchool(RoleBase):
    def setUp(self):
        super().setUp()
        self.hoss = User.objects.create_user("r_hoss", password=PW, role=User.HOSS, school=self.a)

    def test_has_assistant_principal_access(self):
        for url in (reverse("entity_list", args=["students"]), self.enrol_url(), reverse("school_bus"),
                    reverse("audit_log"), reverse("course_breakdown"), reverse("home"),
                    reverse("student_detail", args=[self.student.pk])):
            self.assertEqual(self.get(self.hoss, url).status_code, 200, url)
        self.assertContains(self.get(self.hoss, reverse("student_detail", args=[self.student.pk])), self.when)

    def test_reads_every_note_about_every_student(self):
        with use_school(self.a):
            other = Enrolment.objects.for_school(self.a).exclude(student=self.student).first().student
            StudentNote.objects.create(school=self.a, student=other, text="Spoke with parent about attendance",
                                       parent_contacted=True, created_by=self.a_ed)
            StudentNote.objects.create(school=self.a, student=other, text="Checked in with student",
                                       student_contacted=True, source="Provider", category="Academic Concern",
                                       created_by=self.a_ed)
        self.assertContains(self.get(self.hoss, reverse("student_detail", args=[self.student.pk])), "Private welfare note")
        page = self.get(self.hoss, reverse("student_detail", args=[other.pk]))
        self.assertContains(page, "Spoke with parent about attendance")
        self.assertContains(page, "Checked in with student")
        self.assertContains(page, "Parent contacted")
        self.assertContains(page, "Student contacted")

    def test_cannot_write_notes_or_change_anything(self):
        self.client.force_login(self.hoss)
        page = self.client.get(reverse("student_detail", args=[self.student.pk]))
        self.assertNotContains(page, "Add a note")
        for url in (reverse("note_new", args=[self.student.pk]), reverse("entity_edit", args=["students", self.student.pk]),
                    reverse("import_upload"), reverse("staff_list"), reverse("school_settings")):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(self.client.post(reverse("enrolment_vass", args=[self.enrol.pk])).status_code, 403)

    def test_other_schools_notes_stay_hidden(self):
        self.run_import(small(), school=self.b, user=self.b_ed)
        with use_school(self.b):
            theirs = Enrolment.objects.for_school(self.b).first().student
            StudentNote.objects.create(school=self.b, student=theirs, text="B school secret", created_by=self.b_ed)
        self.assertEqual(self.get(self.hoss, reverse("student_detail", args=[theirs.pk])).status_code, 404)
