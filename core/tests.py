from django.db import DatabaseError, connection, transaction
from django.test import TestCase
from django.urls import reverse

from .bus import bus_table
from .models import (AuditLog, Campus, Cluster, Course, CourseOffering, Destination, Enrolment,
                     Provider, School, Student, User)
from .tenancy import use_school

PW = "a-long-test-password-1"


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.cluster = Cluster.objects.create(name="C1")
        cls.dest = Destination.objects.create(cluster=cls.cluster, name="Hub")
        cls.dest2 = Destination.objects.create(cluster=cls.cluster, name="Skills")
        cls.a = School.objects.create(name="School A", cluster=cls.cluster, share_bus_numbers=True)
        cls.b = School.objects.create(name="School B", cluster=cls.cluster, share_bus_numbers=True)
        cls.c = School.objects.create(name="School C", cluster=cls.cluster, share_bus_numbers=False)
        mk = lambda name, **kw: User.objects.create_user(name, password=PW, **kw)
        cls.a_ed = mk("a_ed", role=User.EDITOR, school=cls.a)
        cls.a_vw = mk("a_vw", role=User.AP, school=cls.a)
        cls.b_ed = mk("b_ed", role=User.EDITOR, school=cls.b)
        cls.coord = mk("coord", role=User.CLUSTER, cluster=cls.cluster)
        cls.orphan = mk("orphan", role=User.AP)
        for school in (cls.a, cls.b, cls.c):
            with use_school(school):
                school.prov = Provider.objects.create(school=school, name="P", destination=cls.dest)
                school.crs = Course.objects.create(school=school, code="X1", name="Course")
        cls.a_off = cls._offering(cls.a, "Monday", "PM")
        cls.b_off = cls._offering(cls.b, "Monday", "PM")
        cls.c_off = cls._offering(cls.c, "Monday", "PM")
        cls.a_stu = cls._student(cls.a, "A1", "Secretname")
        cls.b_stu = cls._student(cls.b, "B1", "Hiddenname")

    @classmethod
    def _offering(cls, school, day, session, provider=None):
        with use_school(school):
            return CourseOffering.objects.create(school=school, course=school.crs,
                                                 provider=provider or school.prov,
                                                 schedule_day=day, session=session)

    @classmethod
    def _student(cls, school, num, surname):
        with use_school(school):
            return Student.objects.create(school=school, student_number=num, surname=surname,
                                          first_name="F", year_level="11")

    @classmethod
    def _provider(cls, school, **kw):
        with use_school(school):
            return Provider.objects.create(school=school, **kw)

    def enrol(self, school, student, offering, **kw):
        with use_school(school):
            return Enrolment.objects.create(school=school, student=student, offering=offering, **kw)

    def login(self, user):
        self.client.force_login(user)


class DatabaseRowLevelSecurity(Base):
    """The database itself must refuse cross-school access, whatever the app code does."""

    def test_unscoped_orm_query_still_only_returns_own_school(self):
        with use_school(self.a):
            names = set(Student.objects.all().values_list("surname", flat=True))  # no for_school()!
        self.assertEqual(names, {"Secretname"})

    def test_raw_sql_is_also_filtered(self):
        with use_school(self.b):
            with connection.cursor() as cur:
                cur.execute("SELECT surname FROM core_student")
                self.assertEqual([r[0] for r in cur.fetchall()], ["Hiddenname"])

    def test_no_context_sees_nothing(self):
        self.assertEqual(Student.objects.count(), 0)
        self.assertEqual(Enrolment.objects.count(), 0)
        self.assertEqual(Provider.objects.count(), 0)

    def test_cannot_insert_a_row_for_another_school(self):
        with use_school(self.a):
            with self.assertRaises(DatabaseError), transaction.atomic():
                Student.objects.create(school=self.b, student_number="EVIL", surname="x",
                                       first_name="x", year_level="10")

    def test_cannot_update_or_delete_another_schools_rows(self):
        with use_school(self.a):
            self.assertEqual(Student.objects.filter(pk=self.b_stu.pk).update(surname="Hacked"), 0)
            self.assertEqual(Student.objects.filter(pk=self.b_stu.pk).delete()[0], 0)
        with use_school(self.b):
            self.assertEqual(Student.objects.get(pk=self.b_stu.pk).surname, "Hiddenname")

    def test_every_tenant_table_has_forced_rls(self):
        tables = ["core_provider", "core_course", "core_campus", "core_courseoffering",
                  "core_student", "core_enrolment", "core_auditlog"]
        with connection.cursor() as cur:
            cur.execute("SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                        "WHERE relname = ANY(%s)", [tables])
            found = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        self.assertEqual(set(found), set(tables))
        self.assertTrue(all(v == (True, True) for v in found.values()), found)

    def test_app_login_is_not_a_superuser(self):
        # Superusers bypass RLS entirely, so the app must never connect as one.
        with connection.cursor() as cur:
            cur.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            self.assertEqual(cur.fetchone(), (False, False))


class TenantIsolation(Base):
    def test_list_shows_only_own_school(self):
        self.login(self.a_ed)
        html = self.client.get(reverse("entity_list", args=["students"])).content.decode()
        self.assertIn("Secretname", html)
        self.assertNotIn("Hiddenname", html)

    def test_cannot_open_edit_or_delete_other_schools_record(self):
        self.login(self.a_ed)
        self.assertEqual(self.client.get(reverse("entity_edit", args=["students", self.b_stu.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("entity_delete", args=["students", self.b_stu.pk])).status_code, 404)
        with use_school(self.b):
            self.assertTrue(Student.objects.filter(pk=self.b_stu.pk).exists())

    def test_forged_post_cannot_link_to_other_schools_record(self):
        self.login(self.a_ed)
        resp = self.client.post(reverse("entity_new", args=["enrolments"]), {
            "student": self.b_stu.pk, "offering": self.a_off.pk, "year_of_study": "1st", "status": "Active"})
        self.assertEqual(resp.status_code, 200)  # form re-rendered with an error
        with use_school(self.b):
            self.assertFalse(Enrolment.objects.filter(student=self.b_stu).exists())

    def test_forged_destination_from_other_cluster_rejected(self):
        other = Destination.objects.create(cluster=Cluster.objects.create(name="C2"), name="Elsewhere")
        self.login(self.a_ed)
        resp = self.client.post(reverse("entity_new", args=["providers"]),
                                {"name": "New", "destination": other.pk})
        self.assertEqual(resp.status_code, 200)
        with use_school(self.a):
            self.assertFalse(Provider.objects.filter(name="New").exists())

    def test_same_course_code_allowed_in_different_schools(self):
        total = 0
        for school in (self.a, self.b, self.c):
            with use_school(school):
                total += Course.objects.filter(code="X1").count()
        self.assertEqual(total, 3)

    def test_user_with_no_school_or_cluster_gets_403(self):
        self.login(self.orphan)
        self.assertEqual(self.client.get(reverse("home")).status_code, 403)
        self.assertEqual(self.client.get(reverse("entity_list", args=["students"])).status_code, 403)

    def test_context_is_cleared_after_each_request(self):
        self.login(self.a_ed)
        self.client.get(reverse("entity_list", args=["students"]))
        self.assertEqual(Student.objects.count(), 0)  # back to no context


class Roles(Base):
    def test_anonymous_redirected_to_login(self):
        resp = self.client.get(reverse("entity_list", args=["students"]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login/", resp.url)

    def test_assistant_principal_is_read_only(self):
        self.login(self.a_vw)
        self.assertEqual(self.client.get(reverse("entity_list", args=["students"])).status_code, 200)
        self.assertEqual(self.client.get(reverse("entity_new", args=["students"])).status_code, 403)
        self.assertEqual(self.client.post(reverse("entity_delete", args=["students", self.a_stu.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("school_settings"), {}).status_code, 403)
        with use_school(self.a):
            self.assertTrue(Student.objects.filter(pk=self.a_stu.pk).exists())

    def test_editor_can_create_and_it_is_audited(self):
        self.login(self.a_ed)
        resp = self.client.post(reverse("entity_new", args=["students"]), {
            "student_number": "A2", "surname": "Newkid", "first_name": "N", "year_level": "10"})
        self.assertEqual(resp.status_code, 302)
        with use_school(self.a):
            s = Student.objects.get(student_number="A2")
            self.assertEqual(s.school, self.a)
            self.assertTrue(AuditLog.objects.filter(school=self.a, action="create", model="student").exists())

    def test_delete_requires_post(self):
        self.login(self.a_ed)
        self.assertEqual(self.client.get(reverse("entity_delete", args=["students", self.a_stu.pk])).status_code, 405)

    def test_cluster_coordinator_cannot_see_student_records(self):
        self.login(self.coord)
        for key in ("students", "enrolments"):
            self.assertEqual(self.client.get(reverse("entity_list", args=[key])).status_code, 403)
        self.assertEqual(self.client.get(reverse("audit_log")).status_code, 403)

    def test_school_user_cannot_open_cluster_page(self):
        self.login(self.a_ed)
        self.assertEqual(self.client.get(reverse("cluster_bus")).status_code, 403)

    def test_coordinator_home_redirects_to_bus(self):
        self.login(self.coord)
        self.assertRedirects(self.client.get(reverse("home")), reverse("cluster_bus"))


class BusNumbers(Base):
    def test_counts_by_school_and_total(self):
        self.enrol(self.a, self.a_stu, self.a_off)
        self.enrol(self.a, self._student(self.a, "A9", "X"), self.a_off)
        self.enrol(self.b, self.b_stu, self.b_off)
        t = bus_table([self.a, self.b], self.cluster.destinations.all())
        self.assertEqual(len(t["slots"]), 1)
        slot = t["slots"][0]
        self.assertEqual(slot["label"], "Monday PM")
        self.assertEqual(slot["rows"][0]["counts"], [2, 1])
        self.assertEqual(slot["total"], 3)

    def test_withdrawn_local_and_online_are_excluded(self):
        local = self._provider(self.a, name="Local", is_local=True)
        self.enrol(self.a, self.a_stu, self.a_off, status="Withdrawn")
        self.enrol(self.a, self._student(self.a, "A5", "L"), self._offering(self.a, "Tuesday", "AM", provider=local))
        self.enrol(self.a, self._student(self.a, "A6", "O"), self._offering(self.a, "Online", "", provider=self.a.prov))
        self.assertEqual(bus_table([self.a], self.cluster.destinations.all())["slots"], [])

    def test_unmapped_provider_is_flagged_not_dropped(self):
        p = self._provider(self.a, name="NoDest")
        self.enrol(self.a, self.a_stu, self._offering(self.a, "Friday", "AM", provider=p))
        row = bus_table([self.a], self.cluster.destinations.all())["slots"][0]["rows"][0]
        self.assertTrue(row["unmapped"])
        self.assertEqual(row["total"], 1)

    def _gordon(self, school, name="The Gordon", suburb="Geelong"):
        with use_school(school):
            g = Provider.objects.create(school=school, name=name, location=suburb)
            city = Campus.objects.create(school=school, provider=g, name="City")
            east = Campus.objects.create(school=school, provider=g, name="East Campus", location="Belmont")
        return g, city, east

    def _at(self, school, provider, campus):
        with use_school(school):
            return CourseOffering.objects.create(school=school, course=school.crs, provider=provider, campus=campus,
                                                 schedule_day="Monday", session="AM")

    def test_places_build_themselves_from_provider_campus_and_suburb_with_no_destinations_at_all(self):
        g, city, east = self._gordon(self.a)
        self.enrol(self.a, self.a_stu, self._at(self.a, g, city))
        at_east = self._at(self.a, g, east)
        for n in ("A7", "A8"):
            self.enrol(self.a, self._student(self.a, n, n), at_east)
        rows = bus_table([self.a], [])["slots"][0]["rows"]
        self.assertEqual({r["destination"]: r["total"] for r in rows},
                         {"The Gordon - City (Geelong)": 1, "The Gordon - East Campus (Belmont)": 2})
        self.assertFalse(any(r["unmapped"] for r in rows))

    def test_a_place_without_a_suburb_is_flagged_and_listed_last(self):
        g, city, _east = self._gordon(self.a)
        bare = self._provider(self.a, name="Aardvark Training")
        self.enrol(self.a, self.a_stu, self._at(self.a, g, city))
        self.enrol(self.a, self._student(self.a, "A7", "Z"), self._offering(self.a, "Monday", "AM", provider=bare))
        rows = bus_table([self.a], [])["slots"][0]["rows"]
        self.assertEqual([r["destination"] for r in rows], ["The Gordon - City (Geelong)",
                                                              "Aardvark Training (no suburb set)"])
        self.assertEqual([r["unmapped"] for r in rows], [False, True])

    def test_the_same_place_typed_slightly_differently_by_two_schools_lines_up_in_the_cluster_view(self):
        ga, ca, _ = self._gordon(self.a, name="The Gordon", suburb="Geelong")
        gb, cb, _ = self._gordon(self.b, name="the gordon", suburb=" geelong")
        self.enrol(self.a, self.a_stu, self._at(self.a, ga, ca))
        self.enrol(self.b, self.b_stu, self._at(self.b, gb, cb))
        rows = bus_table([self.a, self.b], [])["slots"][0]["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["counts"], [1, 1])

    def test_the_school_bus_page_works_without_a_cluster(self):
        School.objects.filter(pk=self.a.pk).update(cluster=None)
        g, city, _east = self._gordon(self.a)
        self.enrol(self.a, self.a_stu, self._at(self.a, g, city))
        self.login(self.a_ed)
        page = self.client.get(reverse("school_bus"))
        self.assertContains(page, "The Gordon - City (Geelong)")
        self.assertNotContains(page, "isn't part of a cluster")

    def test_campus_destination_overrides_provider(self):
        with use_school(self.a):
            camp = Campus.objects.create(school=self.a, provider=self.a.prov, name="East", destination=self.dest2)
            off = CourseOffering.objects.create(school=self.a, course=self.a.crs, provider=self.a.prov,
                                                campus=camp, schedule_day="Thursday", session="AM")
        self.enrol(self.a, self.a_stu, off)
        row = bus_table([self.a], self.cluster.destinations.all())["slots"][0]["rows"][0]
        self.assertEqual(row["destination"], "Skills")

    def test_other_clusters_destination_counts_as_unmapped(self):
        stray = Destination.objects.create(cluster=Cluster.objects.create(name="C9"), name="Stray")
        p = self._provider(self.a, name="Strayed", destination=stray)
        self.enrol(self.a, self.a_stu, self._offering(self.a, "Friday", "PM", provider=p))
        row = bus_table([self.a], self.cluster.destinations.all())["slots"][0]["rows"][0]
        self.assertTrue(row["unmapped"])

    def test_cluster_page_has_counts_only_and_respects_consent(self):
        self.enrol(self.a, self.a_stu, self.a_off)
        self.enrol(self.b, self.b_stu, self.b_off)
        self.enrol(self.c, self._student(self.c, "C1", "Unsharedname"), self.c_off)
        self.login(self.coord)
        html = self.client.get(reverse("cluster_bus")).content.decode()
        self.assertIn("School A", html)
        self.assertIn("Monday PM", html)
        for name in ("Secretname", "Hiddenname", "Unsharedname"):
            self.assertNotIn(name, html)
        self.assertIn("Not yet sharing numbers: School C", html)
        t = bus_table(self.cluster.schools.filter(share_bus_numbers=True), self.cluster.destinations.all())
        self.assertEqual(t["slots"][0]["total"], 2)

    def test_toggling_consent_updates_cluster_view(self):
        self.enrol(self.a, self.a_stu, self.a_off)
        self.login(self.a_ed)
        self.client.post(reverse("school_settings"), {})  # unticked box = off
        self.a.refresh_from_db()
        self.assertFalse(self.a.share_bus_numbers)
        self.login(self.coord)
        html = self.client.get(reverse("cluster_bus")).content.decode()
        self.assertIn("Not yet sharing numbers: School A, School C", html)
        self.assertNotIn("Monday PM", html)

    def test_school_bus_page_shows_own_school_only(self):
        self.enrol(self.a, self.a_stu, self.a_off)
        self.enrol(self.b, self.b_stu, self.b_off)
        self.login(self.a_ed)
        html = self.client.get(reverse("school_bus")).content.decode()
        self.assertIn("School A", html)
        self.assertNotIn("School B", html)
