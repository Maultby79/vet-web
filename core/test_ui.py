from django.urls import reverse

from .models import Enrolment, Student
from .test_import import ImportBase, PW, small
from .tenancy import use_school


class Screens(ImportBase):
    def setUp(self):
        self.run_import(small())
        self.client.force_login(self.a_ed)

    def test_dashboard_cards_link_to_filtered_lists(self):
        page = self.client.get(reverse("home"))
        self.assertContains(page, "?vass=no")
        self.assertContains(page, "?usi=missing")
        self.assertContains(page, "Coordinator dashboard")

    def test_filters_show_only_matching_records(self):
        page = self.client.get(reverse("entity_list", args=["students"]) + "?usi=missing")
        self.assertContains(page, "Students missing a USI")
        with use_school(self.a):
            Student.objects.filter(student_number="101").update(usi="1234567890")
        page = self.client.get(reverse("entity_list", args=["students"]) + "?usi=missing")
        self.assertNotContains(page, "Nguyen")
        self.assertContains(page, "Smith")

    def test_vass_filter(self):
        page = self.client.get(reverse("entity_list", args=["enrolments"]) + "?vass=no")
        self.assertContains(page, "Active enrolments not yet in VASS")
        self.assertNotContains(page, "Nguyen")        # that enrolment is already confirmed in VASS

    def test_enrolments_are_grouped_under_their_offering(self):
        page = self.client.get(reverse("entity_list", args=["enrolments"]))
        self.assertContains(page, 'class="group"')
        self.assertContains(page, "AAA111 — Cert II Alpha @ Alpha Training — North (Tuesday AM)")

    def test_search_finds_students_courses_and_providers(self):
        for q, expect in (("nguyen", "Nguyen"), ("AAA111", "Alpha Training"), ("alpha", "Alpha Training")):
            page = self.client.get(reverse("search"), {"q": q})
            self.assertContains(page, expect)
        self.assertContains(self.client.get(reverse("search"), {"q": "zzzz"}), "Nothing found")

    def test_search_never_shows_another_schools_records(self):
        self.client.force_login(self.b_ed)
        page = self.client.get(reverse("search"), {"q": "Nguyen"})
        self.assertContains(page, "Nothing found")          # the search box echoes the word, but no record shows
        self.assertNotContains(page, "Nguyen, Alex")

    def test_cluster_coordinator_gets_no_search_or_student_pages(self):
        from .models import User
        coord = User.objects.create_user("uic", password=PW, role=User.CLUSTER)
        self.client.force_login(coord)
        self.assertEqual(self.client.get(reverse("search")).status_code, 403)

    def test_setup_pages_have_a_tab_bar(self):
        page = self.client.get(reverse("entity_list", args=["providers"]))
        for name in ("Providers", "Courses", "Campuses", "Course offerings"):
            self.assertContains(page, name)

    def test_import_preview_uses_readable_names(self):
        from .test_import import small as sm
        data = sm(Courses=[["course_id", "course_name"], ["AAA111", "Cert II Alpha"], ["NEW999", "New Course"]])
        with use_school(self.a):
            from . import importer
            plan = importer.build_plan(self.a, importer.parse_workbook("w.xlsx", data))
        labels = [o.label for o in plan.ops if o.action == "create"]
        self.assertIn("NEW999 - New Course", labels)
        self.assertFalse(any(l != l.strip() or l.islower() for l in labels if l))


class SidebarGroups(Screens):
    """The sidebar is grouped under headings; the heading you're working in is open and the rest are closed."""
    def setUp(self):
        super().setUp()
        from .models import School
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results", "view_vass"])

    def groups(self, url, user=None):
        import re
        self.client.force_login(user or self.a_ed)
        html = self.client.get(url).content.decode()
        return {re.search(r"<summary>(.*?)</summary>", g).group(1): g.startswith(" open") or g.startswith("open")
                for g in re.findall(r'<details class="grp" (.*?)</details>', html, re.S)}

    def test_the_heading_for_the_current_page_is_open_and_the_others_closed(self):
        g = self.groups(reverse("entity_list", args=["students"]))
        self.assertEqual([k for k, v in g.items() if v], ["Records"])
        self.assertEqual(set(g), {"Records", "Classes &amp; attendance", "Results", "VASS &amp; funding",
                                  "Year, email &amp; reports", "Admin"})
        g = self.groups(reverse("staff_list"))
        self.assertEqual([k for k, v in g.items() if v], ["Admin"])

    def test_every_link_is_still_there_inside_a_heading(self):
        html = self.client.get(reverse("home")).content.decode()
        self.assertEqual(html.count('<details class="grp"'), 6)
        for url in (reverse("entity_list", args=["providers"]), reverse("entity_list", args=["students"]), reverse("audit_log"),
                    reverse("school_settings"), reverse("reports"), reverse("vass_sheet")):
            self.assertContains(self.client.get(reverse("home")), f'href="{url}"')

    def test_a_heading_with_nothing_in_it_for_you_is_not_shown(self):
        from .models import User
        viewer = User.objects.create_user("sb_viewer", password=PW, role=User.FEES, school=self.a)
        g = self.groups(reverse("home"), viewer)
        self.assertNotIn("Admin", g)
        self.assertNotIn("Results", g)
        self.assertIn("Year, email &amp; reports", g)
