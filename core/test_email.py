"""Emailing students and parents: choosing who, never sending, never trusting the browser."""
import re
from urllib.parse import unquote

from django.urls import reverse

from .emailing import build_audience, gmail_links, mailto_links, split_addresses
from .models import AuditLog, School, Student, StudentNote
from .permissions import effective
from .tenancy import use_school
from .test_schedules import ALL, SchedBase
from .test_lifecycle import fresh_caps


class EmailBase(SchedBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ALL)
        self.a.refresh_from_db()

    def kid(self, number, surname, own="", guardian="", year="11", offering=None, **kw):
        s = self.student(number, surname, year=year)
        with use_school(self.a):
            Student.objects.filter(pk=s.pk).update(student_email=own, guardian_email=guardian)
        if offering is not False:
            self.enrol(s, offering=offering or self.o1, **kw)
        return s

    def page(self, user=None, **params):
        return self.get(user or self.a_ed, reverse("email_page"), data=params)

    def prepare(self, user=None, **data):
        body = {"step": "prepare", "group": "class", "value": str(self.o1.pk), "to_students": "on", "to_parents": "on",
                "subject": "Bus change", "body": "Dear families", "record": "on", **data}
        return self.post(user or self.a_ed, reverse("email_page"), body)

    def notes(self):
        with use_school(self.a):
            return list(StudentNote.objects.filter(text__startswith="Emailed"))


class Gating(EmailBase):
    def test_off_until_switched_on_and_coordinator_only_by_default(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertEqual(self.page().status_code, 403)
        School.objects.filter(pk=self.a.pk).update(enabled_features=ALL)
        self.assertEqual(self.page().status_code, 200)
        for who in ("a_vw", "hoss", "tt", "fees", "ops", "vass"):
            self.assertEqual(self.get(getattr(self, who), reverse("email_page")).status_code, 403, who)
            self.assertEqual(self.post(getattr(self, who), reverse("email_page"), {"step": "prepare"}).status_code, 403, who)

    def test_release_and_dependencies(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Email students and parents")
        self.post(self.a_ed, reverse("release_enable", args=["send_email"]), {"roles": ["hoss"], "reason": "Ready"})
        self.assertIn("send_email", fresh_caps(self.hoss))                     # chosen when it was released
        self.assertNotIn("send_email", fresh_caps(self.a_vw))                  # not chosen
        self.assertEqual(effective("fees", extra=["send_email"], enabled=[]), effective("fees"))
        self.assertTrue({"view_students", "view_enrolments"} <= effective("fees", extra=["send_email"], enabled=["send_email"]))

    def test_a_person_given_it_but_not_when_cannot_use_day_groups(self):
        from .models import User
        User.objects.filter(pk=self.fees.pk).update(extra_capabilities=["send_email"])
        r = self.get(self.fees, reverse("email_page"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "A day of study")
        self.assertNotContains(r, "bus timeslot")
        self.assertNotContains(r, "Tuesday")                                  # class names without the day
        r = self.get(self.fees, reverse("email_page"), data={"group": "day", "value": "Tuesday"})
        self.assertEqual(r.context["group"], "class")                         # falls back, never trusts the browser


class Groups(EmailBase):
    def setUp(self):
        super().setUp()
        with use_school(self.a):
            Student.objects.filter(pk=self.alex.pk).update(student_email="alex@example.invalid",
                                                           guardian_email="parent@example.invalid; other@example.invalid",
                                                           year_level="11")
        self.cara = self.kid("950", "Cara", "cara@example.invalid", "cara.p@example.invalid", year="10", offering=self.o2)

    def audience(self, **params):
        r = self.page(**params)
        return r.context["audience"]

    def test_a_class_uses_active_students_only(self):
        gone = self.kid("951", "Gone", "gone@example.invalid", "gone.p@example.invalid")
        self.withdraw(self.live(student=gone)[0])
        a = self.audience(group="class", value=self.o1.pk)
        self.assertEqual([s.surname for s in a["students"]], ["Nguyen"])
        self.assertNotIn("gone@example.invalid", a["addresses"])

    def test_each_group_type(self):
        with use_school(self.a):
            prov, course = self.o1.provider_id, self.o1.course_id
        cases = [("class", self.o2.pk, {"Cara"}), ("provider", prov, {"Nguyen"}), ("course", course, {"Nguyen", "Cara"}),
                 ("year_level", "10", {"Cara"}), ("day", "Tuesday", {"Nguyen"}), ("bus_slot", "Tuesday|AM", {"Nguyen"}),
                 ("all", "", {"Nguyen", "Cara"})]
        for group, value, expected in cases:
            got = {s.surname for s in self.audience(group=group, value=value)["students"]}
            self.assertEqual(got, expected, group)

    def test_year_of_study_filter(self):
        two = self.kid("952", "Second", "", "", offering=False)
        self.enrol(two, offering=self.o1, year="2nd")
        both = {s.surname for s in self.audience(group="class", value=self.o1.pk)["students"]}
        first = {s.surname for s in self.audience(group="class", value=self.o1.pk, year="1st")["students"]}
        second = {s.surname for s in self.audience(group="class", value=self.o1.pk, year="2nd")["students"]}
        self.assertEqual((both, first, second), ({"Nguyen", "Second"}, {"Nguyen"}, {"Second"}))

    def test_bus_slot_excludes_local_and_timetable_classes(self):
        self.assertEqual(self.audience(group="bus_slot", value="Timetable|")["students"], [])
        self.assertEqual({v for v, _l in self.page(group="bus_slot").context["options"]}, {"Tuesday|AM"})

    def test_individuals_include_anyone_not_archived(self):
        loner = self.student("953", "Loner")
        a = self.audience(group="students", students=[loner.pk, self.cara.pk])
        self.assertEqual([s.surname for s in a["students"]], ["Cara", "Loner"])
        self.post(self.a_ed, reverse("archive_student", args=[loner.pk]), {"reason": "Left the school"})
        self.flush()
        self.assertEqual([s.surname for s in self.audience(group="students", students=[loner.pk])["students"]], [])

    def test_students_and_parents_switches_and_missing_list(self):
        both = self.audience(group="class", value=self.o1.pk, step="pick", to_students="on", to_parents="on")
        self.assertEqual(both["addresses"], ["alex@example.invalid", "parent@example.invalid", "other@example.invalid"])
        only_parents = self.audience(group="class", value=self.o1.pk, step="pick", to_parents="on")
        self.assertEqual(only_parents["addresses"], ["parent@example.invalid", "other@example.invalid"])
        nobody = self.audience(group="class", value=self.o1.pk, step="pick")
        self.assertEqual(nobody["addresses"], [])
        with use_school(self.a):
            Student.objects.filter(pk=self.alex.pk).update(student_email="", guardian_email="")
        a = self.audience(group="class", value=self.o1.pk)
        self.assertEqual(sorted(a["missing"]), ["Nguyen, Alex - no parent email", "Nguyen, Alex - no student email"][::1])

    def test_siblings_share_one_address_case_insensitively(self):
        self.kid("954", "Twin", "", "PARENT@example.invalid", offering=self.o1)
        a = self.audience(group="class", value=self.o1.pk, step="pick", to_parents="on")
        self.assertEqual([x.lower() for x in a["addresses"]].count("parent@example.invalid"), 1)

    def test_values_outside_the_options_are_ignored(self):
        self.assertEqual(self.audience(group="class", value="99999")["students"], [])
        self.assertEqual(self.audience(group="class", value="abc")["students"], [])
        self.assertEqual(self.audience(group="nonsense", value=self.o1.pk)["students"][0].surname, "Nguyen")
        self.assertEqual(self.page(group="class", value=self.o1.pk, year="9th").context["year"], "")

    def test_another_schools_students_and_classes_never_appear(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        r = self.get(self.b_ed, reverse("email_page"), data={"group": "students", "students": [self.alex.pk, self.cara.pk]})
        self.assertEqual(r.context["audience"]["students"], [])
        self.assertNotContains(r, "Nguyen")
        r = self.get(self.b_ed, reverse("email_page"), data={"group": "class", "value": self.o1.pk})
        self.assertEqual(r.context["audience"]["addresses"], [])
        r = self.post(self.b_ed, reverse("email_page"), {"step": "prepare", "group": "class", "value": self.o1.pk,
                                                          "subject": "x", "record": "on"})
        self.assertEqual(self.notes(), [])


class Preparing(EmailBase):
    def setUp(self):
        super().setUp()
        with use_school(self.a):
            Student.objects.filter(pk=self.alex.pk).update(student_email="alex@example.invalid",
                                                           guardian_email="parent@example.invalid")

    def test_prepare_builds_bcc_drafts_and_writes_notes_and_a_log_entry(self):
        r = self.prepare()
        self.assertEqual(r.status_code, 200)
        gmail, mail = r.context["links"]["gmail"][0][0], r.context["links"]["mail"][0][0]
        self.assertTrue(gmail.startswith("https://mail.google.com/mail/?view=cm&fs=1&bcc="))
        self.assertIn("alex@example.invalid,parent@example.invalid", unquote(gmail))
        self.assertIn("su=Bus%20change", gmail)
        self.assertTrue(mail.startswith("mailto:?bcc="))
        self.assertNotIn("&to=", gmail)                                        # everyone is bcc, nobody in "to"
        self.assertContains(r, "Nothing has been sent")
        n = self.notes()
        self.assertEqual(len(n), 1)
        self.assertEqual((n[0].text, n[0].source, n[0].parent_contacted, n[0].student_contacted),
                         ("Emailed student and parents: Bus change", "Mine", True, True))
        log = [x for x in self.logs() if x.action == "email"]
        self.assertEqual(len(log), 1)
        self.assertNotIn("example.invalid", str(log[0].summary) + str(log[0].changes))   # no addresses in the log

    def test_no_note_when_not_asked_and_one_note_per_student(self):
        self.kid("960", "Two", "", "two.p@example.invalid")
        self.prepare(record="")
        self.assertEqual(self.notes(), [])
        self.prepare()
        self.assertEqual(len(self.notes()), 2)

    def test_nobody_to_email_does_nothing(self):
        r = self.prepare(to_students="", to_parents="")
        self.assertIsNone(r.context["links"])
        self.assertEqual(self.notes(), [])
        self.assertFalse([x for x in self.logs() if x.action == "email"])

    def test_the_browser_cannot_supply_addresses(self):
        r = self.prepare(addresses="evil@example.invalid", bcc="evil@example.invalid", to="evil@example.invalid")
        blob = "".join(u for u, _n in r.context["links"]["gmail"] + r.context["links"]["mail"])
        self.assertNotIn("evil", blob)

    def test_subject_and_message_are_encoded_not_injected(self):
        r = self.prepare(subject="A&bcc=evil@example.invalid", body="line1\nline2 & <b>x</b>")
        gmail = r.context["links"]["gmail"][0][0]
        self.assertNotIn("&bcc=evil", gmail)
        self.assertIn("su=A%26bcc%3Devil%40example.invalid", gmail)
        self.assertNotContains(r, "<b>x</b>")                                  # escaped on the page

    def test_gmail_account_is_validated_and_remembered(self):
        r = self.prepare(account="me@school.invalid")
        self.assertIn("authuser=me%40school.invalid", r.context["links"]["gmail"][0][0])
        self.assertContains(self.page(), "me@school.invalid")
        r = self.prepare(account="not an address&x=1")
        self.assertNotIn("authuser", r.context["links"]["gmail"][0][0])

    def test_big_groups_split_into_several_drafts_under_the_limits(self):
        addrs = [f"family{i:03d}.with.a.long.name@example.invalid" for i in range(200)]
        for fn, limit in ((mailto_links, 1900), (gmail_links, 7000)):
            parts = fn(addrs, "Subject", "Body text")
            self.assertGreater(len(parts), 1)
            self.assertTrue(all(len(u) <= limit for u, _n in parts))
            self.assertEqual(sum(n for _u, n in parts), 200)
        self.assertEqual(len(mailto_links(addrs[:5], "S", "B")), 1)

    def test_splitting_and_dedupe_helpers(self):
        self.assertEqual(split_addresses("mum@x.invalid; dad@y.invalid, junk, <z@w.invalid>"),
                         ["mum@x.invalid", "dad@y.invalid", "z@w.invalid"])
        self.assertEqual(split_addresses(""), [])
        a = build_audience([], True, True)
        self.assertEqual(a["addresses"], [])

    def test_get_never_writes_anything(self):
        self.page(group="class", value=self.o1.pk, step="prepare", subject="x", record="on")
        self.assertEqual(self.notes(), [])
        self.assertFalse([x for x in self.logs() if x.action == "email"])

    def test_csrf_is_enforced(self):
        from django.test import Client
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.a_ed)
        self.assertEqual(c.post(reverse("email_page"), {"step": "prepare", "group": "all", "subject": "x"}).status_code, 403)
        self.assertEqual(self.notes(), [])
