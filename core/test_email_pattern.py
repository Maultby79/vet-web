"""Filling in missing student emails from the school's pattern."""
import datetime

from django.urls import reverse

from . import school_settings
from .email_pattern import accuracy, default_school_year, finishing_year, guess_domain, make_email, suggest, valid_pattern
from .models import AuditLog, School, Student
from .permissions import effective
from .tenancy import use_school
from .test_lifecycle import fresh_caps
from .test_schedules import SchedBase

ON = ["view_results", "fill_emails"]
PATTERN = "{surname}{initial}{yy}@school.vic.edu.au"


class Pure(SchedBase):
    def stu(self, surname="Jennings", first="Mia", year="11", number="1", email=""):
        return Student(student_number=number, surname=surname, first_name=first, year_level=year, student_email=email)

    def test_finishing_year(self):
        self.assertEqual(finishing_year("12", 2027), 2027)
        self.assertEqual(finishing_year("11", 2027), 2028)
        self.assertEqual(finishing_year("Year 10", 2027), 2029)
        self.assertIsNone(finishing_year("", 2027))
        self.assertIsNone(finishing_year("abc", 2027))

    def test_the_default_school_year_rolls_over_in_november(self):
        self.assertEqual(default_school_year(datetime.date(2026, 10, 31)), 2026)
        self.assertEqual(default_school_year(datetime.date(2026, 11, 1)), 2027)

    def test_make_email(self):
        self.assertEqual(make_email(self.stu(year="12"), PATTERN, 2027), "jenningsm27@school.vic.edu.au")
        self.assertEqual(make_email(self.stu(year="11"), PATTERN, 2027), "jenningsm28@school.vic.edu.au")
        self.assertEqual(make_email(self.stu("O'Brien-Smith", "Jo-Ann"), "{first}.{surname}@x.com.au", 2027), "joann.obriensmith@x.com.au")
        self.assertEqual(make_email(self.stu(), "{surname}{initial}{yyyy}{id}@x.au", 2027), "jenningsm20281@x.au")
        self.assertEqual(make_email(self.stu("Verylongsurname"), PATTERN, 2027, max_surname=6), "verylom28@school.vic.edu.au")
        self.assertIsNone(make_email(self.stu(year=""), PATTERN, 2027))
        self.assertIsNone(make_email(self.stu(surname="!!!"), PATTERN, 2027))
        self.assertIsNone(make_email(self.stu(), "", 2027))

    def test_suggestions_flag_what_the_pattern_gets_wrong(self):
        students = [self.stu("Jennings", "Mia", number="1"), self.stu("Jenkins", "Max", number="2", email="existing@x.au"),
                    self.stu("Smith-Jones", "Ann", number="3"), self.stu("Lee", "Tom", year="", number="4"),
                    self.stu("Park", "Sam", number="5"), self.stu("Parker", "Sue", number="6"),
                    self.stu("Pa", "Rk", number="7")]
        by = {s.student_number: (email, flag) for s, email, flag in suggest(students, PATTERN, 2027)}
        self.assertNotIn("2", by)                                                   # already has one: never touched
        self.assertEqual(by["1"], ("jenningsm28@school.vic.edu.au", ""))
        self.assertIn("two-part", by["3"][1])
        self.assertEqual(by["4"][0], "")
        self.assertIn("No year level", by["4"][1])
        self.assertEqual(by["5"][1], "")

    def test_clashes_are_flagged_for_both_students_and_against_addresses_already_on_file(self):
        students = [self.stu("Smith", "Anna", number="1"), self.stu("Smith", "Alex", number="2"),
                    self.stu("Jones", "Bo", number="3"), self.stu("Other", "Zed", number="4", email="jonesb28@school.vic.edu.au")]
        by = {s.student_number: f for s, _e, f in suggest(students, PATTERN, 2027)}
        self.assertIn("Same address", by["1"])
        self.assertIn("Same address", by["2"])
        self.assertIn("Same address", by["3"])

    def test_accuracy_against_what_is_on_file(self):
        students = [self.stu("Jennings", "Mia", number="1", email="jenningsm28@school.vic.edu.au"),
                    self.stu("Park", "Sam", number="2", email="park.s@school.vic.edu.au"),
                    self.stu("Lee", "Tom", year="", number="3", email="lee@x.au"), self.stu("No", "Email", number="4")]
        matches, total, misses = accuracy(students, PATTERN, 2027)
        self.assertEqual((matches, total), (1, 2))                                    # the one with no year level can't be compared
        self.assertEqual(len(misses), 1)

    def test_domain_guess_and_pattern_validity(self):
        self.assertEqual(guess_domain([self.stu(email="a@Ignatius.vic.edu.au"), self.stu(email="b@ignatius.vic.edu.au"), self.stu(email="c@x.au")]),
                         "ignatius.vic.edu.au")
        self.assertEqual(guess_domain([self.stu()]), "yourschool.vic.edu.au")
        for good in (PATTERN, "{id}@a.b"):
            self.assertTrue(valid_pattern(good), good)
        for bad in ("", "no-at-sign", "a@b", "a b@c.d", "a@@c.d", "@c.d", "a@b@c.d", "a@c.d\nbcc: x@y.z"):
            self.assertFalse(valid_pattern(bad), repr(bad))


class Page(SchedBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ON)
        self.a.refresh_from_db()
        self.year = default_school_year()
        self.ann = self.student("8001", "Able", first="Ann", year="11")
        self.bob = self.student("8002", "Brown", first="Bob", year="12")
        self.ben = self.student("8003", "Bowen", first="Ben", year="12")
        self.carl = self.student("8004", "Cole", first="Carl", year="12")
        with use_school(self.a):
            Student.objects.filter(pk=self.carl.pk).update(student_email="colec99@school.vic.edu.au")
        self.url = reverse("fill_emails")

    def email_of(self, s):
        with use_school(self.a):
            return Student.objects.get(pk=s.pk).student_email

    def page(self, user=None, **params):
        params.setdefault("pattern", PATTERN)
        return self.get(user or self.a_ed, self.url, data=params)

    def fill(self, picks, reason="Filled for next year", user=None, **over):
        data = {"step": "fill", "pattern": PATTERN, "year": self.year, "max_surname": 0, "reason": reason,
                "fill": [s.pk for s in picks]}
        for s in picks:
            data[f"email_{s.pk}"] = make_email(s, PATTERN, self.year)
        data.update(over)
        return self.post(user or self.a_ed, self.url, data)

    def test_page_lists_only_students_without_an_email_with_flags(self):
        rows = {r["s"].surname: r for r in self.page().context["rows"]}
        self.assertTrue({"Able", "Brown", "Bowen"} <= set(rows))
        self.assertNotIn("Cole", rows)
        self.assertEqual(rows["Able"]["email"], make_email(self.ann, PATTERN, self.year))

    def test_accuracy_is_shown(self):
        page = self.page()
        self.assertEqual((page.context["matches"], page.context["compared"]), (0, 1))
        self.assertContains(page, "pattern gives")

    def test_filling_saves_only_the_ticked_and_logs_each_with_a_reason(self):
        self.assertEqual(self.fill([self.ann, self.bob]).status_code, 302)
        self.assertEqual(self.email_of(self.ann), make_email(self.ann, PATTERN, self.year))
        self.assertEqual(self.email_of(self.bob), make_email(self.bob, PATTERN, self.year))
        self.assertEqual(self.email_of(self.ben), "")
        with use_school(self.a):
            log = AuditLog.objects.filter(model="student", summary__startswith="Filled in").get()
        self.assertEqual(log.reason, "Filled for next year")
        self.assertEqual(len(log.changes), 2)

    def test_an_address_already_on_file_is_never_replaced(self):
        self.fill([self.carl], **{f"email_{self.carl.pk}": "hacked@x.au"})
        self.assertEqual(self.email_of(self.carl), "colec99@school.vic.edu.au")

    def test_a_typed_change_to_a_suggestion_is_respected_and_bad_or_duplicate_ones_are_refused(self):
        self.fill([self.ann], **{f"email_{self.ann.pk}": "  Ann.Able@School.vic.edu.au "})
        self.assertEqual(self.email_of(self.ann), "ann.able@school.vic.edu.au")
        self.fill([self.bob], **{f"email_{self.bob.pk}": "not an email"})
        self.fill([self.ben], **{f"email_{self.ben.pk}": "ann.able@school.vic.edu.au"})            # already taken
        self.assertEqual((self.email_of(self.bob), self.email_of(self.ben)), ("", ""))

    def test_two_students_given_the_same_address_in_one_go_only_the_first_is_saved(self):
        self.fill([self.ann, self.bob], **{f"email_{self.ann.pk}": "same@x.au", f"email_{self.bob.pk}": "same@x.au"})
        self.assertEqual(sorted([self.email_of(self.ann), self.email_of(self.bob)]), ["", "same@x.au"])

    def test_a_reason_is_needed(self):
        r = self.fill([self.ann], reason="  ")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.email_of(self.ann), "")

    def test_students_who_are_not_in_the_list_cannot_be_reached_by_posting_an_id(self):
        r = self.fill([self.ann], fill=[self.ann.pk, 999999, "junk"])
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.email_of(self.ann), make_email(self.ann, PATTERN, self.year))

    def test_a_bad_pattern_is_refused(self):
        r = self.post(self.a_ed, self.url, {"step": "fill", "pattern": "nonsense", "year": self.year, "reason": "x", "fill": [self.ann.pk],
                                            f"email_{self.ann.pk}": "a@b.co"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.email_of(self.ann), "")

    def test_remember_the_pattern(self):
        self.post(self.a_ed, self.url, {"step": "pattern", "pattern": "{surname}{initial}@x.vic.edu.au", "max_surname": "8",
                                        "year": self.year, "reason": "Our standard"})
        self.a.refresh_from_db()
        s = school_settings.get(self.a)
        self.assertEqual((s["email_pattern"], s["email_pattern_max_surname"]), ("{surname}{initial}@x.vic.edu.au", 8))
        with use_school(self.a):
            self.assertTrue(AuditLog.objects.filter(model="email pattern", reason="Our standard").exists())
        rows = self.get(self.a_ed, self.url).context["rows"]                    # now the page starts from it, with no query string
        self.assertEqual({r["email"] for r in rows if r["s"].surname == "Able"}, {"ablea@x.vic.edu.au"})

    def test_without_a_saved_pattern_one_is_worked_out_from_the_addresses_on_file(self):
        self.assertEqual(self.get(self.a_ed, self.url).context["pattern"], "{surname}{initial}{yy}@school.vic.edu.au")

    def test_off_until_switched_on_and_coordinator_only(self):
        for who in ("a_vw", "hoss", "vass", "fees", "tt", "ops"):
            self.assertEqual(self.get(getattr(self, who), self.url).status_code, 403, who)
            self.assertEqual(self.fill([self.ann], user=getattr(self, who)).status_code, 403, who)
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertEqual(self.get(self.a_ed, self.url).status_code, 403)
        self.assertEqual(self.email_of(self.ann), "")

    def test_release_and_dependencies(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Fill in student emails")
        self.post(self.a_ed, reverse("release_enable", args=["fill_emails"]), {"roles": ["hoss"], "reason": "Ready"})
        self.assertIn("fill_emails", fresh_caps(self.hoss))
        self.assertEqual(effective("fees", extra=["fill_emails"], enabled=[]), effective("fees"))

    def test_sidebar(self):
        self.assertContains(self.get(self.a_ed, reverse("home")), self.url)
        self.assertNotContains(self.get(self.fees, reverse("home")), self.url)

    def test_other_schools_are_untouched(self):
        School.objects.filter(pk=self.b.pk).update(enabled_features=ON)
        self.b.refresh_from_db()
        other = self.student("8101", "Zulu", first="Zed", school=self.b)
        self.assertNotIn("Able", {r["s"].surname for r in self.get(self.b_ed, self.url).context["rows"]})
        self.post(self.b_ed, self.url, {"step": "fill", "pattern": PATTERN, "year": self.year, "reason": "x",
                                        "fill": [self.ann.pk], f"email_{self.ann.pk}": "stolen@x.au"})
        self.assertEqual(self.email_of(self.ann), "")                            # school A's student can't be reached from B
        self.fill([other], user=self.b_ed)
        with use_school(self.b):
            self.assertEqual(Student.objects.get(pk=other.pk).student_email, make_email(other, PATTERN, self.year))
