"""Weekly timetable, bus runs, class lists, enrolment schedule and the reports page."""
import io

from django.urls import reverse

from .models import Course, CourseOffering, Enrolment, Provider, School, Student, User
from .permissions import effective
from .tenancy import use_school
from .test_lifecycle import LifeBase, fresh_caps

ALL = ["view_results", "view_vass", "view_funding", "view_lifecycle", "view_fees", "view_timetable", "send_email"]


class SchedBase(LifeBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ALL)
        self.a.refresh_from_db()

    def offering(self, code, day="", session="", provider=None, campus=None, local=False):
        with use_school(self.a):
            prov = provider or Provider.objects.create(school=self.a, name=f"Prov {code}", is_local=local)
            course = Course.objects.create(school=self.a, code=code, name=f"Course {code}")
            return CourseOffering.objects.create(school=self.a, course=course, provider=prov, campus=campus,
                                                 schedule_day=day, session=session)


class Gating(SchedBase):
    COUNTS = ["timetable", "timetable_export", "bus_runs", "bus_runs_export"]
    NAMES = ["class_list", "class_list_export", "enrolment_schedule", "enrolment_schedule_export"]

    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in self.COUNTS + self.NAMES:
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)

    def test_who_sees_what(self):
        everything = {"a_ed": self.COUNTS + self.NAMES, "a_vw": self.COUNTS + self.NAMES, "hoss": self.COUNTS + self.NAMES,
                      "tt": self.COUNTS + self.NAMES, "ops": self.COUNTS}
        for who, allowed in everything.items():
            for name in self.COUNTS + self.NAMES:
                code = self.get(getattr(self, who), reverse(name)).status_code
                self.assertEqual(code, 200 if name in allowed else 403, (who, name))
        for who in ("fees", "vass"):
            for name in self.COUNTS + self.NAMES:
                self.assertEqual(self.get(getattr(self, who), reverse(name)).status_code, 403, (who, name))

    def test_the_release_screen_and_hidden_gives_nothing_extra(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Timetable, bus runs and class lists")
        self.post(self.a_ed, reverse("release_enable", args=["view_timetable"]), {"roles": ["timetable", "operations"], "reason": "Ready"})
        self.assertTrue({"view_timetable", "view_roster"} <= fresh_caps(self.tt))
        self.assertIn("view_timetable", fresh_caps(self.ops))
        self.assertNotIn("view_roster", fresh_caps(self.ops))
        self.assertNotIn("view_students", fresh_caps(self.ops))             # still numbers only
        self.assertEqual(effective("fees", extra=["view_roster"], enabled=[]), effective("fees"))

    def test_roster_pages_need_to_see_when_for_the_schedule_only(self):
        # someone with class lists but not "when"
        User.objects.filter(pk=self.fees.pk).update(extra_capabilities=["view_roster"])
        r = self.get(self.fees, reverse("class_list"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Tuesday")
        self.assertEqual(self.get(self.fees, reverse("enrolment_schedule")).status_code, 403)
        self.assertEqual(self.get(self.fees, reverse("enrolment_schedule_export")).status_code, 403)


class Timetable(SchedBase):
    def test_lists_scheduled_classes_in_week_order_with_counts_and_bus(self):
        wed = self.offering("WED1", "Wednesday", "PM")
        mon = self.offering("MON1", "Monday", "PM", local=True)
        self.offering("NONE1")                                                   # no day: left out, mentioned
        self.enrol(self.student("901", "Wed"), offering=wed)
        self.enrol(self.student("902", "Mon"), offering=mon)
        r = self.get(self.tt, reverse("timetable"))
        html = r.content.decode()
        self.assertLess(html.index("Course MON1"), html.index("Course WED1"))        # Monday before Wednesday
        self.assertLess(html.index("Tuesday"), html.index("Course WED1"))
        self.assertNotIn("Course NONE1", html)
        self.assertContains(r, "1 class with no day set")
        rows = {x["course"]: x for x in __import__("core.schedules", fromlist=["x"]).timetable_rows(self.a)}
        self.assertTrue(rows["WED1 - Course WED1"]["bus"])
        self.assertFalse(rows["MON1 - Course MON1"]["bus"])                    # local provider
        self.assertEqual(rows["WED1 - Course WED1"]["students"], 1)

    def test_timetable_and_online_never_need_a_bus_and_withdrawn_are_not_counted(self):
        from . import schedules
        tt = self.offering("TT1", "Timetable")
        on = self.offering("ON1", "Online")
        e = self.enrol(self.student("903", "Gone"), offering=tt)
        self.withdraw(e)
        rows = {x["course"]: x for x in schedules.timetable_rows(self.a)}
        self.assertFalse(rows["TT1 - Course TT1"]["bus"])
        self.assertFalse(rows["ON1 - Course ON1"]["bus"])
        self.assertEqual(rows["TT1 - Course TT1"]["students"], 0)

    def test_numbers_only_for_operations(self):
        r = self.get(self.ops, reverse("timetable"))
        self.assertNotContains(r, "Nguyen")

    def test_export_and_other_school(self):
        import openpyxl
        r = self.get(self.tt, reverse("timetable_export"))
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        self.assertEqual([c.value for c in ws[1]], ["Day", "Session", "Course", "Provider", "Campus", "Students", "Bus needed"])
        self.assertTrue(any(x.model == "timetable" and x.action == "export" for x in self.logs()))
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        self.assertContains(self.get(self.b_ed, reverse("timetable")), "No classes have a day set")


class BusRuns(SchedBase):
    def test_distinct_students_double_booking_and_not_counted(self):
        from . import schedules
        a1 = self.offering("BUSA", "Monday", "AM")
        a2 = self.offering("BUSB", "Monday", "AM")
        with use_school(self.a):
            same = a1.provider
        both = self.student("910", "Both")
        self.enrol(both, offering=a1)
        self.enrol(both, offering=a2)
        self.enrol(self.student("911", "Solo"), offering=a2)
        nodate = self.offering("NODAY", "", "")
        self.enrol(self.student("912", "Lost"), offering=nodate)
        slots, not_counted = schedules.bus_runs(self.a)
        mon = [s for s in slots if s["label"] == "Monday AM"][0]
        self.assertEqual(mon["students"], 2)                                    # Both and Solo, not 3
        self.assertEqual(mon["double_booked"], 1)
        self.assertEqual([n["students"] for n in not_counted], [1])
        self.assertTrue(any("NODAY" in n["heading"] for n in not_counted))
        self.assertIn("Tuesday AM - ", [s["label"] + " - " for s in slots if s["label"].startswith("Tuesday")][0])

    def test_local_timetable_and_online_classes_are_not_bus_runs(self):
        from . import schedules
        self.enrol(self.student("913", "Loc"), offering=self.offering("LOC", "Monday", "AM", local=True))
        self.enrol(self.student("914", "Tt"), offering=self.offering("TTX", "Timetable", "AM"))
        labels = [s["label"] for s in schedules.bus_runs(self.a)[0]]
        self.assertNotIn("Monday AM", labels)

    def test_names_show_for_everyone_with_bus_runs_but_never_contact_details(self):
        with use_school(self.a):
            Student.objects.filter(pk=self.alex.pk).update(student_email="alex@example.invalid",
                                                           guardian_email="parent@example.invalid")
        self.enrol(self.student("915", "Zorro"), offering=self.offering("ZZ", "Monday", "PM"))
        for who in (self.tt, self.ops, self.a_ed):
            r = self.get(who, reverse("bus_runs"))
            self.assertContains(r, "Zorro")
            self.assertContains(r, "Nguyen, Alex")
            self.assertNotContains(r, "example.invalid")
        import openpyxl
        for who in (self.ops, self.tt):
            ws = openpyxl.load_workbook(io.BytesIO(self.get(who, reverse("bus_runs_export")).content)).active
            self.assertIn("Students", [c.value for c in ws[1]])
            self.assertNotIn("example.invalid", str(list(ws.values)))

    def test_email_links_only_for_people_who_may_email(self):
        self.assertContains(self.get(self.a_ed, reverse("bus_runs")), "Email these students")
        self.assertContains(self.get(self.a_ed, reverse("bus_runs")), "group=bus_slot")
        self.assertNotContains(self.get(self.tt, reverse("bus_runs")), "Email these students")
        self.assertNotContains(self.get(self.ops, reverse("bus_runs")), "Email this class")

    def test_withdrawn_and_archived_students_are_not_counted(self):
        from . import schedules
        o = self.offering("WD", "Friday", "AM")
        e = self.enrol(self.student("916", "Wd"), offering=o)
        self.withdraw(e)
        self.assertEqual([s for s in schedules.bus_runs(self.a)[0] if s["label"] == "Friday AM"], [])


class Rosters(SchedBase):
    def test_class_list_active_students_sorted_by_surname(self):
        o = self.offering("CL1", "Thursday", "AM", local=True)
        for n, sn in (("920", "Zane"), ("921", "Adams")):
            self.enrol(self.student(n, sn), offering=o)
        gone = self.enrol(self.student("922", "Withdrawn"), offering=o)
        self.withdraw(gone)
        self.flush()
        r = self.get(self.tt, reverse("class_list"), data={"offering": o.pk})
        html = r.content.decode()
        self.assertLess(html.index("Adams, X"), html.index("Zane, X"))
        self.assertNotIn("Withdrawn, X", html)
        self.assertNotContains(r, "Nguyen")                                    # only the chosen class
        self.assertContains(self.get(self.tt, reverse("class_list")), "Nguyen, Alex")
        self.assertEqual(self.get(self.tt, reverse("class_list"), data={"offering": "junk"}).status_code, 200)

    def summary(self, who=None):
        return self.get(who or self.tt, reverse("class_list")).context["summary"]

    def test_summary_counts_students_per_class_and_once_per_provider(self):
        local = self.offering("IN1", "Monday", "AM", local=True)
        with use_school(self.a):
            prov = local.provider
            other_course = Course.objects.create(school=self.a, code="IN2", name="Course IN2")
            second = CourseOffering.objects.create(school=self.a, course=other_course, provider=prov,
                                                   schedule_day="Tuesday", session="PM")
        ext = self.offering("EX1", "Wednesday", "AM")
        shared = self.student("930", "Shared")
        self.enrol(shared, offering=local)
        self.enrol(shared, offering=second)                       # same student, two classes, same provider
        self.enrol(self.student("931", "Only"), offering=local)
        self.enrol(self.student("932", "Outside"), offering=ext)
        gone = self.enrol(self.student("933", "Gone"), offering=local)
        self.withdraw(gone)                                       # withdrawn students are not counted
        self.flush()
        got = {g["provider"].name: g for g in self.summary()}
        mine = got[prov.name]
        self.assertEqual((mine["students"], mine["places"]), (2, 3))
        self.assertEqual(sorted(len(c["rows"]) for c in mine["classes"]), [1, 2])
        self.assertEqual(got[ext.provider.name]["students"], 1)
        r = self.get(self.tt, reverse("class_list"))
        with use_school(self.a):
            distinct = Enrolment.objects.filter(status=Enrolment.ACTIVE).values("student_id").distinct().count()
        self.assertEqual(r.context["all_students"], distinct)
        self.assertEqual(sum(g["students"] for g in r.context["summary"]) >= r.context["all_students"], True)
        self.assertContains(r, "(at our school)")

    def test_summary_lists_providers_at_our_school_first(self):
        far = self.offering("ZZ1", "Monday", "AM")
        near = self.offering("ZZ2", "Monday", "AM", local=True)
        self.enrol(self.student("940", "Far"), offering=far)
        self.enrol(self.student("941", "Near"), offering=near)
        self.flush()
        names = [g["provider"].name for g in self.summary() if g["provider"].name in
                 (far.provider.name, near.provider.name)]
        self.assertEqual(names, [near.provider.name, far.provider.name])

    def test_summary_is_not_narrowed_by_the_class_filter_and_never_leaks_across_schools(self):
        o = self.offering("CL9", "Thursday", "AM", local=True)
        self.enrol(self.student("950", "Kept"), offering=o)
        self.flush()
        r = self.get(self.tt, reverse("class_list"), data={"offering": o.pk})
        self.assertGreaterEqual(len(r.context["summary"]), 2)     # still every provider
        self.assertEqual(r.context["all_students"], self.get(self.tt, reverse("class_list")).context["all_students"])
        self.assertGreater(r.context["all_students"], 1)          # the whole school, not just the chosen class
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        other = self.get(self.b_ed, reverse("class_list"))
        self.assertEqual(other.status_code, 200)
        self.assertNotContains(other, o.provider.name)
        self.assertEqual([g for g in other.context["summary"] if g["provider"].school_id != self.b.pk], [])

    def test_enrolment_schedule_order_and_export(self):
        import openpyxl
        mon = self.offering("MS", "Monday", "AM", local=True)
        self.enrol(self.student("930", "Early"), offering=mon)
        html = self.get(self.tt, reverse("enrolment_schedule")).content.decode()
        self.assertLess(html.index("Early, X"), html.index("Nguyen, Alex"))     # Monday before Tuesday
        self.assertNotIn("Smith, Sam", html)                                      # withdrawn
        ws = openpyxl.load_workbook(io.BytesIO(self.get(self.tt, reverse("enrolment_schedule_export")).content)).active
        self.assertEqual([c.value for c in ws[1]], ["Student ID", "Student", "Provider", "Course", "Day", "Session"])
        self.assertEqual(ws.cell(row=2, column=2).value, "Early, X")

    def test_class_list_export_and_other_school(self):
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(self.get(self.tt, reverse("class_list_export")).content)).active
        self.assertEqual([c.value for c in ws[1]][:3], ["Class", "Student ID", "Student"])
        School.objects.filter(pk=self.b.pk).update(enabled_features=ALL)
        self.assertNotContains(self.get(self.b_ed, reverse("class_list")), "Nguyen")

    def test_archived_students_disappear(self):
        e = self.enrol(self.student("931", "Arch"), offering=self.o1)
        self.withdraw(e)
        self.post(self.a_ed, reverse("archive_student", args=[e.student_id]), {"reason": "No VET next year"})
        self.flush()
        for name in ("class_list", "enrolment_schedule"):
            self.assertNotContains(self.get(self.tt, reverse(name)), "Arch, X")

    def test_formula_names_are_defused_in_excel(self):
        with use_school(self.a):
            Student.objects.filter(pk=self.alex.pk).update(surname="=HYPERLINK(1)")
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(self.get(self.tt, reverse("class_list_export")).content)).active
        self.assertTrue(any(str(c.value).startswith("'=") for row in ws.iter_rows() for c in row))


class ReportsPage(SchedBase):
    def test_each_person_sees_only_their_reports(self):
        r = self.get(self.ops, reverse("reports"))
        self.assertContains(r, "Weekly timetable")
        self.assertContains(r, "Bus numbers")
        self.assertNotContains(r, "Class lists")
        self.assertNotContains(r, "Funding report")
        r = self.get(self.fees, reverse("reports"))
        self.assertContains(r, "Fees checklist")
        self.assertNotContains(r, "Weekly timetable")
        r = self.get(self.tt, reverse("reports"))
        self.assertContains(r, "Enrolment schedule")
        r = self.get(self.a_ed, reverse("reports"))
        for t in ("Class lists", "Weekly timetable", "Funding report", "Withdrawals", "Fees checklist"):
            self.assertContains(r, t)

    def test_every_card_opens_for_the_person_who_sees_it(self):
        from . import schedules
        for who in ("a_ed", "a_vw", "hoss", "tt", "fees", "ops", "vass"):
            user = getattr(self, who)
            for c in schedules.report_cards(User.objects.get(pk=user.pk)):
                self.assertEqual(self.get(user, reverse(c["url"])).status_code, 200, (who, c["url"]))

    def test_cluster_users_are_refused(self):
        from .models import Cluster
        cluster = Cluster.objects.create(name="Cl")
        u = User.objects.create_user("clu1", password="x" * 12, role=User.CLUSTER, cluster=cluster)
        self.assertEqual(self.get(u, reverse("reports")).status_code, 403)
