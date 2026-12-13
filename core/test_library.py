"""The shared starter lists, 'Add courses from the list', and the quick ways to add units (paste and copy)."""
from io import StringIO

from django.core.management import call_command
from django.urls import reverse

from . import library
from .models import AuditLog, Course, CourseOffering, LibraryCourse, LibraryProvider, LibraryRto, Provider, Unit, User
from .test_import import PW
from .test_results import ResultsBase
from .tenancy import use_school


class Lists(ResultsBase):
    def test_the_lists_are_loaded_and_hold_no_school_data(self):
        self.assertEqual(LibraryCourse.objects.count(), 35)
        self.assertEqual(LibraryRto.objects.count(), 16)
        ivet = LibraryRto.objects.get(name="iVET")
        self.assertEqual(ivet.rto_code, "")     # no invented code: each school enters the real one
        self.assertEqual(LibraryProvider.objects.count(), 11)
        for model in (LibraryCourse, LibraryRto, LibraryProvider):
            self.assertNotIn("school", {f.name for f in model._meta.get_fields()})
        self.assertFalse(LibraryCourse.objects.filter(code__in=["CUA30915", "CUA20120", "AHC204022", "SIS20115"]).exists())
        self.assertTrue(LibraryRto.objects.filter(name__startswith="Collarts", rto_code="0109").exists())
        for c in LibraryCourse.objects.all():                         # tidy: no spaces in codes, no stray notes in names
            self.assertNotIn(" ", c.code)
            self.assertNotIn("SBAT", c.name)
            self.assertNotIn("ll ", c.name.replace("Cert", ""))

    def test_ivet_is_an_rto_only_and_the_gordon_is_both_a_provider_and_an_rto(self):
        self.assertFalse(LibraryProvider.objects.filter(name="iVET").exists())      # the school is the provider for iVET's course
        self.assertTrue(LibraryRto.objects.filter(name="iVET").exists())
        self.assertEqual(LibraryProvider.objects.get(name="The Gordon").abbreviation, "Gordon")
        self.assertTrue(LibraryRto.objects.filter(name__icontains="Gordon", rto_code="3044").exists())

    def test_the_load_command_adds_and_updates_but_never_removes(self):
        LibraryCourse.objects.filter(code="ACM20121").update(name="Old wording")
        LibraryCourse.objects.create(code="ZZZ99999", name="Added by hand")
        out = StringIO()
        call_command("load_library", stdout=out)
        self.assertEqual(LibraryCourse.objects.get(code="ACM20121").name, "Certificate II in Animal Care")
        self.assertTrue(LibraryCourse.objects.filter(code="ZZZ99999").exists())
        call_command("load_library", stdout=out)                      # twice is harmless
        self.assertEqual(LibraryCourse.objects.count(), 36)
        self.assertEqual(LibraryProvider.objects.count(), 11)

    def test_changing_the_library_never_changes_a_schools_own_copy(self):
        self.post(self.a_ed, reverse("library_courses"), {"course": ["ACM20121"]})
        LibraryCourse.objects.filter(code="ACM20121").update(name="Renamed in the library")
        call_command("load_library", stdout=StringIO())
        with use_school(self.a):
            self.assertEqual(Course.objects.get(code="ACM20121").name, "Certificate II in Animal Care")


class AddCourses(ResultsBase):
    def test_the_page_lists_the_courses_and_greys_out_ones_the_school_has(self):
        r = self.get(self.a_ed, reverse("library_courses"))
        self.assertContains(r, "Certificate II in Animal Care")
        with use_school(self.a):
            Course.objects.create(school=self.a, code="ACM20121", name="My own wording")
        r = self.get(self.a_ed, reverse("library_courses"))
        self.assertContains(r, "already added")

    def test_ticked_courses_become_the_schools_own_logged_copies(self):
        r = self.post(self.a_ed, reverse("library_courses"), {"course": ["ACM20121", "BSB30120"]})
        self.assertRedirects(r, reverse("entity_list", args=["courses"]))
        with use_school(self.a):
            self.assertEqual(Course.objects.get(code="BSB30120").name, "Certificate III in Business")
            self.assertEqual(Course.objects.get(code="ACM20121").school_id, self.a.pk)
        self.assertEqual(len(self.logs(model="course", action="create")), 2)

    def test_a_course_the_school_already_has_is_never_duplicated_or_overwritten(self):
        with use_school(self.a):
            Course.objects.create(school=self.a, code="BSB30120", name="Business (our name)")
        r = self.post(self.a_ed, reverse("library_courses"), {"course": ["BSB30120"]})
        self.assertContains(r, "Tick at least one course you don&#x27;t already have")
        with use_school(self.a):
            self.assertEqual(Course.objects.filter(code="BSB30120").count(), 1)
            self.assertEqual(Course.objects.get(code="BSB30120").name, "Business (our name)")

    def test_unknown_codes_and_nothing_ticked_add_nothing(self):
        before = self.count(Course)
        for data in ({}, {"course": ["NOPE0001"]}):
            self.post(self.a_ed, reverse("library_courses"), data)
        self.assertEqual(self.count(Course), before)

    def test_one_school_ticking_courses_never_touches_another(self):
        before_a = self.count(Course, self.a)
        self.post(self.b_ed, reverse("library_courses"), {"course": ["ACM20121"]})
        self.assertEqual(self.count(Course, self.a), before_a)
        self.assertEqual(self.count(Course, self.b), 1)

    def test_only_people_who_can_edit_records_may_use_it(self):
        self.assertEqual(self.get(self.a_vw, reverse("library_courses")).status_code, 403)
        self.assertEqual(self.post(self.a_vw, reverse("library_courses"), {"course": ["ACM20121"]}).status_code, 403)
        self.assertEqual(self.get(self.fees, reverse("library_courses")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("library_courses")).status_code, 302)    # signed out: sent to sign in


class Parsing(ResultsBase):
    def test_plain_lines_in_the_usual_shapes(self):
        rows, errors = library.parse_units(
            "CPCCWHS1001 Prepare to work safely in the construction industry\n"
            "\n"
            "  BSBWHS211 - Contribute to health and safety of self and others  \n"
            "vu23217: Apply structural principles (Core)\n"
            "SITXFSA005, Use hygienic practices - Elective")
        self.assertEqual(errors, [])
        self.assertEqual([(r[1], r[2], r[3]) for r in rows], [
            ("CPCCWHS1001", "Prepare to work safely in the construction industry", ""),
            ("BSBWHS211", "Contribute to health and safety of self and others", ""),
            ("VU23217", "Apply structural principles", "Core"),
            ("SITXFSA005", "Use hygienic practices", "Elective")])

    def test_tab_separated_columns_from_a_spreadsheet_keep_type_and_hours(self):
        rows, errors = library.parse_units("CPCCWHS1001\tPrepare to work safely\tCore\t20\nBSBWHS211\tHealth and safety\tE\t15")
        self.assertEqual(errors, [])
        self.assertEqual([(r[1], r[3], r[4]) for r in rows], [("CPCCWHS1001", "Core", 20), ("BSBWHS211", "Elective", 15)])

    def test_each_problem_names_its_line_and_nothing_is_returned_as_good(self):
        for text, words in [("Prepare to work safely", "Line 1"),
                            ("CPCCWHS1001", "no unit name"),
                            ("CPCCWHS1001 One\nCPCCWHS1001 Two", "twice"),
                            ("12345 Numbers only", "Line 1"),
                            ("", "nothing to read"),
                            ("\n".join(f"AAA{n:04d} Unit {n}" for n in range(library.MAX_LINES + 1)), "smaller groups")]:
            rows, errors = library.parse_units(text)
            self.assertTrue(errors and any(words in e for e in errors), (text[:30], errors))

    def test_odd_input_is_just_text_never_code(self):
        rows, errors = library.parse_units("AAA1111 <script>alert(1)</script>\nBBB2222 '; DROP TABLE core_unit; --")
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][2], "<script>alert(1)</script>")


class PasteUnits(ResultsBase):
    URL = "units_paste"

    def paste(self, text, stage="", user=None, offering=None):
        data = {"offering": (offering or self.o1).pk, "text": text}
        if stage:
            data["stage"] = stage
        return self.post(user or self.a_ed, reverse(self.URL), data)

    def units(self, offering=None):
        with use_school(self.a):
            return list(Unit.objects.filter(offering=offering or self.o1).order_by("display_order", "unit_code")
                        .values_list("unit_code", "unit_name", "unit_type", "nominal_hours", "display_order"))

    def test_preview_saves_nothing_and_shows_what_will_be_added(self):
        before = self.units()
        r = self.paste("NEW0001 First new unit (Core)\nNEW0002 Second new unit")
        self.assertContains(r, "Check these 2 units")
        self.assertContains(r, "First new unit")
        self.assertEqual(self.units(), before)

    def test_saving_adds_the_units_in_order_after_the_existing_ones_and_logs_them(self):
        r = self.paste("NEW0001 First new unit (Core)\nNEW0002 Second new unit", stage="save")
        self.assertRedirects(r, reverse("entity_list", args=["units"]))
        added = [u for u in self.units() if u[0].startswith("NEW")]
        self.assertEqual(added, [("NEW0001", "First new unit", "Core", None, 3), ("NEW0002", "Second new unit", "", None, 4)])
        self.assertEqual(len(self.logs(model="unit", action="create")), 2)

    def test_any_bad_line_stops_everything_and_says_which(self):
        before = self.units()
        for text, words in [("NEW0001 Fine\nnot a unit line", "Line 2"), ("AAA111A Already here", "already"),
                            ("NEW0001 One\nNEW0001 Two", "twice")]:
            r = self.paste(text, stage="save")
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, words)
            self.assertContains(r, "Nothing has been saved")
        self.assertEqual(self.units(), before)

    def test_a_pasted_unit_can_use_a_code_another_offering_already_has(self):
        with use_school(self.a):
            o2 = CourseOffering.objects.get(schedule_day="Timetable")
        self.paste("AAA111B Same code, other offering", stage="save", offering=o2)
        self.assertIn("AAA111B", [u[0] for u in self.units(o2)])

    def test_another_schools_offering_cannot_be_chosen(self):
        self.post(self.b_ed, reverse("library_courses"), {"course": ["ACM20121"]})
        before = self.units()
        self.client.force_login(self.b_ed)
        self.enable_b()
        r = self.client.post(reverse(self.URL), {"offering": self.o1.pk, "text": "HACK0001 Not allowed", "stage": "save"})
        self.assertEqual(r.status_code, 200)                           # page shows no offering chosen, saves nothing
        self.assertEqual(self.units(), before)
        with use_school(self.b):
            self.assertFalse(Unit.objects.filter(unit_code="HACK0001").exists())

    def test_gated_like_the_other_unit_pages(self):
        self.assertEqual(self.get(self.a_vw, reverse(self.URL)).status_code, 403)        # can't edit records
        self.assertEqual(self.get(self.fees, reverse(self.URL)).status_code, 403)
        self.assertEqual(self.get(self.b_ed, reverse(self.URL)).status_code, 403)        # school B hasn't got unit results on

    def test_the_text_is_shown_safely(self):
        r = self.paste("NEW0001 <b>bold</b> unit")
        self.assertContains(r, "&lt;b&gt;bold&lt;/b&gt; unit")
        self.assertNotContains(r, "<b>bold</b> unit")


class CopyUnits(ResultsBase):
    def copy(self, src, dst, user=None):
        return self.post(user or self.a_ed, reverse("units_copy"), {"source": src.pk, "target": dst.pk})

    def setUp(self):
        super().setUp()
        with use_school(self.a):
            self.o2 = CourseOffering.objects.get(schedule_day="Timetable")
            Unit.objects.filter(offering=self.o2).delete()

    def test_copies_units_with_type_and_hours_but_not_results(self):
        r = self.copy(self.o1, self.o2)
        self.assertRedirects(r, reverse("entity_list", args=["units"]))
        with use_school(self.a):
            got = list(Unit.objects.filter(offering=self.o2).order_by("display_order")
                       .values_list("unit_code", "unit_type", "nominal_hours", "display_order"))
        self.assertEqual(got, [("AAA111A", "Core", 20, 1), ("AAA111B", "Elective", 15, 2)])
        self.assertEqual(len(self.logs(model="unit", action="create")), 2)

    def test_units_the_target_already_has_are_skipped_and_copying_twice_adds_nothing(self):
        self.copy(self.o1, self.o2)
        r = self.copy(self.o1, self.o2)
        self.assertContains(r, "Nothing to copy")
        with use_school(self.a):
            self.assertEqual(Unit.objects.filter(offering=self.o2).count(), 2)

    def test_same_offering_or_missing_choice_does_nothing(self):
        self.copy(self.o1, self.o1)
        self.post(self.a_ed, reverse("units_copy"), {"source": self.o1.pk})
        with use_school(self.a):
            self.assertEqual(Unit.objects.filter(offering=self.o1).count(), 2)

    def test_another_schools_offering_cannot_be_copied_from_or_to(self):
        self.enable_b()
        with use_school(self.b):
            from .models import Course, Provider
            c = Course.objects.create(school=self.b, code="BBB1", name="B course")
            p = Provider.objects.create(school=self.b, name="B prov")
            ob = CourseOffering.objects.create(school=self.b, course=c, provider=p)
        self.copy(ob, self.o2)                    # school A's editor naming school B's offering
        self.copy(self.o1, ob)
        with use_school(self.a):
            self.assertEqual(Unit.objects.filter(offering=self.o2).count(), 0)
        with use_school(self.b):
            self.assertEqual(Unit.objects.count(), 0)


class Rtos(ResultsBase):
    """An RTO (whose qualification it is) is separate from a provider (where the class is delivered)."""

    def test_ticked_rtos_become_the_schools_own_logged_copies_with_their_codes(self):
        r = self.post(self.a_ed, reverse("library_rtos"), {"rto": ["Box Hill Institute", "Collarts (Australian College of the Arts)"]})
        self.assertRedirects(r, reverse("entity_list", args=["rtos"]))
        from .models import Rto
        with use_school(self.a):
            self.assertEqual(Rto.objects.get(name="Box Hill Institute").rto_code, "4687")
            self.assertEqual(Rto.objects.get(name__startswith="Collarts").rto_code, "0109")
        self.assertEqual(len(self.logs(model="RTO", action="create")), 2)

    def test_an_rto_the_school_has_is_not_duplicated_and_other_schools_are_untouched(self):
        from .models import Rto
        self.post(self.a_ed, reverse("library_rtos"), {"rto": ["Box Hill Institute"]})
        r = self.post(self.a_ed, reverse("library_rtos"), {"rto": ["Box Hill Institute"]})
        self.assertContains(r, "Tick at least one RTO")
        self.assertEqual(self.count(Rto, self.a), 1)
        self.assertEqual(self.count(Rto, self.b), 0)

    def test_the_rto_list_page_and_its_permissions(self):
        self.assertContains(self.get(self.a_ed, reverse("library_rtos")), "Box Hill Institute")
        self.assertEqual(self.get(self.a_vw, reverse("library_rtos")).status_code, 403)
        self.assertEqual(self.get(self.fees, reverse("library_rtos")).status_code, 403)
        self.post(self.a_ed, reverse("library_rtos"), {"rto": ["Box Hill Institute"]})
        r = self.get(self.a_ed, reverse("entity_list", args=["rtos"]))
        self.assertContains(r, "Box Hill Institute")
        self.assertContains(r, "4687")
        self.assertContains(self.get(self.a_ed, reverse("entity_list", args=["offerings"])), "RTO")

    def test_an_offering_can_carry_both_a_provider_and_an_rto(self):
        from .models import Rto
        with use_school(self.a):
            rto = Rto.objects.create(school=self.a, name="Test RTO", rto_code="9999")
        r = self.post(self.a_ed, reverse("entity_edit", args=["offerings", self.o1.pk]),
                      {"course": self.o1.course_id, "provider": self.o1.provider_id, "rto": rto.pk,
                       "campus": self.o1.campus_id or "", "schedule_day": self.o1.schedule_day,
                       "session": self.o1.session, "ve_classification": self.o1.ve_classification,
                       "reason": "Recording the RTO"})
        self.assertEqual(r.status_code, 302, r.context["form"].errors if r.context else "")
        with use_school(self.a):
            o = CourseOffering.objects.get(pk=self.o1.pk)
            self.assertEqual((o.provider.name, o.rto.name), ("Alpha Training", "Test RTO"))

    def test_a_forged_form_cannot_attach_another_schools_rto(self):
        from .models import Rto
        with use_school(self.b):
            theirs = Rto.objects.create(school=self.b, name="B RTO", rto_code="1")
        r = self.post(self.a_ed, reverse("entity_edit", args=["offerings", self.o1.pk]),
                      {"course": self.o1.course_id, "provider": self.o1.provider_id, "rto": theirs.pk,
                       "campus": self.o1.campus_id or "", "schedule_day": self.o1.schedule_day,
                       "session": self.o1.session, "ve_classification": self.o1.ve_classification,
                       "reason": "Recording the RTO"})
        self.assertEqual(r.status_code, 200)                     # form shows an error, saves nothing
        self.assertIn("rto", r.context["form"].errors)           # refused because of the RTO, not for another reason
        with use_school(self.a):
            self.assertIsNone(CourseOffering.objects.get(pk=self.o1.pk).rto_id)

    def test_the_database_itself_refuses_a_link_to_another_schools_rto_and_hides_it(self):
        from django.db import IntegrityError, transaction
        from .models import Rto
        with use_school(self.b):
            theirs = Rto.objects.create(school=self.b, name="B RTO", rto_code="1")
        with use_school(self.a):
            self.assertEqual(Rto.objects.count(), 0)             # row-level security hides it
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    CourseOffering.objects.filter(pk=self.o1.pk).update(rto_id=theirs.pk)

    def test_deleting_an_rto_keeps_its_offerings(self):
        from .models import Rto
        with use_school(self.a):
            rto = Rto.objects.create(school=self.a, name="Gone RTO")
            CourseOffering.objects.filter(pk=self.o1.pk).update(rto=rto)
            rto.delete()
            self.assertIsNone(CourseOffering.objects.get(pk=self.o1.pk).rto_id)


class Providers(ResultsBase):
    """A provider is where the class is delivered (Bellarine); the RTO is whose qualification it is (Collarts)."""

    def test_ticked_providers_become_the_schools_own_logged_copies_with_their_short_codes(self):
        r = self.post(self.a_ed, reverse("library_providers"),
                      {"provider": ["Bellarine Secondary College", "Geelong Industry Trade Training Centre"],
                       "suburb__Bellarine Secondary College": " Clifton Springs ",
                       "local__Geelong Industry Trade Training Centre": "on"})
        self.assertRedirects(r, reverse("entity_list", args=["providers"]))
        with use_school(self.a):
            bsc = Provider.objects.get(name="Bellarine Secondary College")
            self.assertEqual((bsc.abbreviation, bsc.location, bsc.is_local), ("BSC", "Clifton Springs", False))
            gittc = Provider.objects.get(name__startswith="Geelong Industry")
            self.assertEqual((gittc.abbreviation, gittc.location, gittc.is_local), ("GITTC", "", True))
        self.assertEqual(len(self.logs(model="provider", action="create")), 2)

    def test_a_ticked_provider_needs_a_suburb_unless_it_is_at_our_school_and_nothing_is_added_otherwise(self):
        before = self.count(Provider)
        r = self.post(self.a_ed, reverse("library_providers"),
                      {"provider": ["Bellarine Secondary College", "Covenant College"],
                       "suburb__Covenant College": "Grovedale"})
        self.assertContains(r, "Add a suburb for Bellarine Secondary College")
        self.assertEqual(self.count(Provider), before)                    # all or nothing
        self.assertContains(r, 'value="Grovedale"')                       # what was typed is kept

    def test_the_picklist_has_a_suburb_box_and_an_at_our_school_tick_for_each_provider(self):
        page = self.get(self.a_ed, reverse("library_providers"))
        self.assertContains(page, 'name="suburb__Covenant College"')
        self.assertContains(page, 'name="local__Covenant College"')

    def test_the_provider_form_needs_a_suburb_unless_local_and_hides_destination_without_a_cluster(self):
        from .forms import ProviderForm
        base = {"name": "Test Provider", "abbreviation": "TP"}
        form = ProviderForm(base, school=self.a)
        self.assertFalse(form.is_valid())
        self.assertIn("location", form.errors)
        self.assertTrue(ProviderForm({**base, "location": "Geelong"}, school=self.a).is_valid())
        self.assertTrue(ProviderForm({**base, "is_local": "on"}, school=self.a).is_valid())
        self.assertNotIn("destination", form.fields)

    def test_the_providers_list_shows_the_suburb_and_prompts_for_a_missing_one(self):
        with use_school(self.a):
            Provider.objects.create(school=self.a, name="Has Suburb", location="Newtown")
            Provider.objects.create(school=self.a, name="No Suburb")
            Provider.objects.create(school=self.a, name="At School", is_local=True)
        page = self.get(self.a_ed, reverse("entity_list", args=["providers"]))
        self.assertContains(page, "Newtown")
        self.assertContains(page, "Add a suburb", count=1)                # only the non-local one without a suburb

    def test_a_provider_the_school_has_is_never_duplicated_or_overwritten_and_other_schools_are_untouched(self):
        with use_school(self.a):
            Provider.objects.create(school=self.a, name="Covenant College", abbreviation="Our name", is_local=True)
        r = self.post(self.a_ed, reverse("library_providers"), {"provider": ["Covenant College"],
                                                                "suburb__Covenant College": "Grovedale"})
        self.assertContains(r, "Tick at least one provider")
        with use_school(self.a):
            p = Provider.objects.get(name="Covenant College")
            self.assertEqual((p.abbreviation, p.is_local), ("Our name", True))
        self.assertEqual(self.count(Provider, self.b), 0)

    def test_page_lists_the_providers_and_only_record_editors_may_use_it(self):
        self.assertContains(self.get(self.a_ed, reverse("library_providers")), "Surf Coast Secondary College")
        self.assertContains(self.get(self.a_ed, reverse("entity_list", args=["providers"])), "Add providers from the list")
        self.assertEqual(self.get(self.a_vw, reverse("library_providers")).status_code, 403)
        self.assertEqual(self.post(self.a_vw, reverse("library_providers"), {"provider": ["Covenant College"]}).status_code, 403)
        self.assertEqual(self.get(self.fees, reverse("library_providers")).status_code, 403)

    def test_a_provider_and_an_rto_are_separate_lists(self):
        names = {p.name for p in LibraryProvider.objects.all()} & {r.name for r in LibraryRto.objects.all()}
        self.assertEqual(names, set())
