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


class Merge(EmailBase):
    """Each student's own details go into their message; identical details share one draft; nothing trusts the browser."""

    def setUp(self):
        super().setUp()
        with use_school(self.a):
            Student.objects.filter(pk=self.alex.pk).update(student_email="alex@example.invalid",
                                                           guardian_email="parent@example.invalid")
        self.bus = self.offering("EL1", "Wednesday", "PM")
        self.near = self.offering("CK1", "Thursday", "AM", local=True)
        self.s1 = self.kid("970", "Aaa", "aaa@example.invalid", "", year="11", offering=self.bus)
        self.s2 = self.kid("971", "Bbb", "bbb@example.invalid", "", year="11", offering=self.bus)
        self.s3 = self.kid("972", "Ccc", "ccc@example.invalid", "", year="11", offering=self.near)

    def merge(self, **data):
        base = {"group": "all", "merge": "on", "fields": ["course", "day", "time", "travel"],
                "bus_text": "Bus leaves at 8am.", "own_text": "Make your own way.", "body": "Hi.\n\n{details}\n\nBye",
                "to_parents": "", "record": ""}
        base.update(data)
        return self.prepare(**base)

    def audience(self, **params):
        return self.page(**params).context["audience"]

    def mails(self, draft):
        return unquote(draft["gmail"][0][0])

    def test_same_details_share_a_draft_and_different_ones_do_not(self):
        r = self.merge()
        drafts = r.context["drafts"]
        by_course = {d["details"].splitlines()[0]: d for d in drafts}
        shared = by_course["Course: Course EL1"]
        self.assertEqual({s.surname for s in shared["students"]}, {"Aaa", "Bbb"})
        self.assertIn("aaa@example.invalid,bbb@example.invalid", self.mails(shared))
        self.assertNotIn("ccc@example.invalid", self.mails(shared))
        self.assertIn("Day: Wednesday\nTime: PM (afternoon)\nGetting there: Bus leaves at 8am.", shared["details"])
        local = by_course["Course: Course CK1"]
        self.assertIn("Getting there: Make your own way.", local["details"])        # local class isn't a bus trip
        self.assertNotIn("Bus leaves", local["details"])

    def test_the_marker_is_replaced_and_an_absent_marker_appends(self):
        text = self.mails(self.merge(body="Hello {details} Cheers").context["drafts"][0])
        self.assertIn("Hello Course", text)
        self.assertNotIn("{details}", text)
        text = self.mails(self.merge(body="Hello there").context["drafts"][0])
        self.assertTrue("Hello there\n\nCourse: Course" in text)

    def test_only_ticked_details_appear_and_unknown_ticks_are_ignored(self):
        r = self.merge(fields=["course", "nonsense"])
        for d in r.context["drafts"]:
            self.assertTrue(all(line.startswith("Course:") for line in d["details"].splitlines()), d["details"])
        self.assertEqual(r.context["fields"], ["course"])

    def test_no_ticks_does_nothing(self):
        r = self.merge(fields=[])
        self.assertIsNone(r.context["drafts"])
        self.assertEqual(self.notes(), [])

    def test_two_classes_for_one_student_are_both_listed_in_day_order(self):
        self.enrol(self.s1, offering=self.near)
        r = self.merge()
        d = [d for d in r.context["drafts"] if any(s.surname == "Aaa" for s in d["students"])][0]
        self.assertEqual([s.surname for s in d["students"]], ["Aaa"])
        self.assertLess(d["details"].index("Course EL1"), d["details"].index("Course CK1"))   # Wednesday before Thursday

    def test_the_year_group_choices_and_their_details(self):
        two = self.kid("973", "Second", "second@example.invalid", "", offering=False)
        self.enrol(two, offering=self.bus, year="2nd")
        names = lambda g: {s.surname for s in self.audience(group=g)["students"]}  # noqa: E731
        self.assertIn("Second", names("all_2nd"))
        self.assertNotIn("Second", names("all_1st"))
        self.assertNotIn("Aaa", names("all_2nd"))
        self.assertIn("Aaa", names("all_1st"))
        r = self.merge(group="all_2nd")
        self.assertEqual([s.surname for d in r.context["drafts"] for s in d["students"]], ["Second"])

    def test_missing_day_or_time_is_reported_and_the_line_left_out(self):
        gap = self.offering("GP1", "", "")
        self.kid("974", "Gap", "gap@example.invalid", "", offering=gap)
        r = self.merge()
        self.assertTrue(any("no day set" in i for i in r.context["issues"]))
        self.assertTrue(any("no AM/PM set" in i for i in r.context["issues"]))

    def test_students_with_no_class_or_no_address_are_listed_not_emailed(self):
        self.kid("975", "Loner", "", "", offering=self.offering("LN1", "Friday", "AM"))
        r = self.merge()
        self.assertTrue(any("Loner" in x and "no email" in x for x in r.context["no_details"]))
        self.assertNotIn("Loner", "".join(s.surname for d in r.context["drafts"] for s in d["students"]))

    def test_notes_are_written_for_those_emailed_only(self):
        self.kid("976", "Loner", "", "", offering=self.offering("LN1", "Friday", "AM"))
        self.merge(record="on")
        with use_school(self.a):
            who = {n.student.surname for n in StudentNote.objects.filter(text__startswith="Emailed").select_related("student")}
        self.assertEqual(who, {"Aaa", "Bbb", "Ccc", "Nguyen"})

    def test_the_browser_cannot_supply_details_or_addresses(self):
        r = self.merge(details="Course: Fake", addresses="evil@example.invalid")
        blob = "".join(self.mails(d) for d in r.context["drafts"])
        self.assertNotIn("evil", blob)
        self.assertNotIn("Fake", blob)

    def test_the_notes_are_trimmed_and_encoded(self):
        r = self.merge(bus_text="x&y=<script>" + "z" * 900)
        d = [d for d in r.context["drafts"] if "Bus" not in d["details"] and "Getting there: x" in d["details"]]
        self.assertTrue(d)
        self.assertLessEqual(len(d[0]["details"].split("Getting there: ")[1].splitlines()[0]), 600)
        self.assertNotIn("<script>", d[0]["gmail"][0][0])                       # percent-encoded in the link

    def test_a_merge_with_the_switch_off_is_the_ordinary_single_draft(self):
        r = self.prepare(group="all", body="Dear families")
        self.assertIsNone(r.context["drafts"])
        self.assertEqual(len(r.context["links"]["gmail"]), 1)

    def test_people_who_cannot_see_the_timetable_cannot_merge_it_in(self):
        from .models import User
        User.objects.filter(pk=self.fees.pk).update(extra_capabilities=["send_email"])
        r = self.get(self.fees, reverse("email_page"))
        self.assertEqual([k for k, _l in r.context["field_choices"]], ["course", "rto", "where"])
        r = self.post(self.fees, reverse("email_page"), {
            "step": "prepare", "group": "all", "merge": "on", "fields": ["course", "day", "time", "travel"],
            "bus_text": "Secret bus", "to_students": "on", "subject": "s", "body": "{details}"})
        blob = "".join(d["details"] for d in r.context["drafts"])
        self.assertIn("Course:", blob)
        self.assertNotIn("Day:", blob)
        self.assertNotIn("Secret bus", blob)
