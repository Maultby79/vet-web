"""Importing results from provider PDFs: reading, matching, preview-before-save, mappings, and who may do it.
All PDFs here are made up on the spot (reportlab) from invented names."""
import io
import unittest

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from . import pdf_parsers
from .models import AuditLog, CodeMapping, CourseOffering, Enrolment, PdfImportBatch, Provider, School, Student, Unit, UnitResult
from .permissions import effective
from .tenancy import use_school
from .test_lifecycle import fresh_caps
from .test_schedules import SchedBase

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
except ImportError:                                            # pragma: no cover
    canvas = None

ON = ["view_results", "import_results"]


def make_pdf(lines):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for line in lines:
        c.drawString(40, y, line)
        y -= 16
    c.save()
    return buf.getvalue()


def gordon(student_id, name, course, rows):
    return make_pdf(["VETDSS TERM PROGRESS REPORT", f"STUDENT ID {student_id}", f"STUDENT NAME {name}",
                     f"COURSE {course} - Test course", "Code Unit Status Assessment",
                     *[f"{code} Some unit name {status}" for code, status in rows], "Status Assessment Outcome"])


def integrity(name, qual, rows):
    return make_pdf(["Assessment Progress Report", f"Student Name: {name}", f"Qualification: {qual} - Test course",
                     "Unit Code Unit Name Status Delivery Date Sign Off Date Hours",
                     *[f"{code} Some unit {status} 01/02/2026 03/04/2026 20" for code, status in rows],
                     "Unit Status Legend"])


def dbl(text):
    return "".join(ch * 2 for ch in text)


def ivet(course, units, rows):
    return make_pdf(["STUDENT PROGRESS", f"Course: {course} - Test course", dbl("Student") + " " + dbl("Status"),
                     " ".join(dbl(u) for u in units), *[f"{name} {' '.join(codes)}" for name, codes in rows]])


@unittest.skipIf(canvas is None, "reportlab isn't installed")
class PdfBase(SchedBase):
    def setUp(self):
        super().setUp()
        School.objects.filter(pk=self.a.pk).update(enabled_features=ON + ["view_vass"])
        self.a.refresh_from_db()
        self.o = self.offering("ZZZ10", "Monday", "PM")
        with use_school(self.a):
            self.prov = self.o.provider
            self.u1 = Unit.objects.create(school=self.a, offering=self.o, unit_code="BSBWHS211", unit_name="Work safely")
            self.u2 = Unit.objects.create(school=self.a, offering=self.o, unit_code="CPCCWHS1001", unit_name="Prepare")
        self.ann = self.student("5001", "Smith", first="Ann")
        self.en_ann = self.enrol(self.ann, offering=self.o)
        for native, maps in (("Passed+CM", "C"), ("Failed+NYC", "N"), ("Enrolled", "")):
            self.mapping(native, maps)

    def mapping(self, native, maps, prov=None):
        with use_school(self.a):
            return CodeMapping.objects.create(school=self.a, provider=prov or self.prov, native_code=native, maps_to=maps)

    def upload(self, user, *pdfs, fmt="The Gordon", prov=None):
        files = [SimpleUploadedFile(f"r{i}.pdf", p, content_type="application/pdf") for i, p in enumerate(pdfs)]
        return self.post(user, reverse("pdf_upload"), {"provider": (prov or self.prov).pk, "format": fmt, "pdfs": files})

    def batch(self):
        with use_school(self.a):
            return PdfImportBatch.objects.order_by("-id").first()

    def result(self, enrol, unit):
        with use_school(self.a):
            return UnitResult.objects.filter(enrolment=enrol, unit=unit).first()

    def go(self, *pdfs, fmt="The Gordon"):
        r = self.upload(self.a_ed, *pdfs, fmt=fmt)
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:300])
        return self.batch()

    def confirm(self, b):
        return self.post(self.a_ed, reverse("pdf_preview", args=[b.pk]), {"step": "confirm"})


class Parsers(PdfBase):
    def test_gordon(self):
        rep = pdf_parsers.read_report("The Gordon", gordon("5001", "Ann Smith", "ZZZ10",
                                      [("BSBWHS211", "Passed CM"), ("CPCCWHS1001", "Failed NYC")]))
        self.assertEqual(rep.course_code, "ZZZ10")
        self.assertEqual([(r.student_id, r.student_name, r.unit_code, r.native_code) for r in rep.rows],
                         [("5001", "Ann Smith", "BSBWHS211", "Passed+CM"), ("5001", "Ann Smith", "CPCCWHS1001", "Failed+NYC")])

    def test_integrity(self):
        rep = pdf_parsers.read_report("Integrity", integrity("Ann Smith", "ZZZ10", [("BSBWHS211", "COMPLETED"), ("CPCCWHS1001", "ENROLLED")]))
        self.assertEqual(rep.course_code, "ZZZ10")
        self.assertEqual([(r.student_name, r.unit_code, r.native_code) for r in rep.rows],
                         [("Ann Smith", "BSBWHS211", "COMPLETED"), ("Ann Smith", "CPCCWHS1001", "ENROLLED")])

    def test_ivet_reads_the_doubled_header_and_each_students_row(self):
        rep = pdf_parsers.read_report("iVET", ivet("ZZZ10", ["BSBWHS211", "CPCCWHS1001"], [("Ann Smith", ["C", "NYC"]), ("Bob Jones", ["IP", "C"])]))
        got = {(r.student_name, r.unit_code): r.native_code for r in rep.rows}
        self.assertEqual(got, {("Ann Smith", "BSBWHS211"): "C", ("Ann Smith", "CPCCWHS1001"): "NYC",
                               ("Bob Jones", "BSBWHS211"): "IP", ("Bob Jones", "CPCCWHS1001"): "C"})

    def test_refuses_what_is_not_the_chosen_layout(self):
        pdf = gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Passed CM")])
        for fmt in ("Integrity", "iVET"):
            with self.assertRaises(pdf_parsers.UnrecognisedFormat):
                pdf_parsers.read_report(fmt, pdf)
        with self.assertRaises(pdf_parsers.UnrecognisedFormat):
            pdf_parsers.read_report("Nonsense", pdf)

    def test_refuses_non_pdfs_damaged_pdfs_and_huge_files(self):
        for data in (b"just text", b"%PDF-1.4 broken", b"%PDF-" + b"0" * (pdf_parsers.MAX_BYTES + 5)):
            with self.assertRaises(pdf_parsers.UnrecognisedFormat):
                pdf_parsers.read_report("The Gordon", data)


class Gating(PdfBase):
    URLS = ["pdf_upload", "code_mappings"]

    def test_off_until_switched_on(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        for name in self.URLS:
            self.assertEqual(self.get(self.a_ed, reverse(name)).status_code, 403, name)

    def test_coordinator_only_by_default(self):
        self.assertEqual(self.get(self.a_ed, reverse("pdf_upload")).status_code, 200)
        for who in ("a_vw", "hoss", "vass", "fees", "tt", "ops"):
            for name in self.URLS:
                self.assertEqual(self.get(getattr(self, who), reverse(name)).status_code, 403, (who, name))
            self.assertEqual(self.upload(getattr(self, who), gordon("5001", "Ann Smith", "ZZZ10", [])).status_code, 403, who)

    def test_only_those_with_the_feature_can_confirm_or_cancel_a_waiting_import(self):
        b = self.go(gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Passed CM")]))
        for who in ("a_vw", "hoss", "vass"):
            u = getattr(self, who)
            for url, data in ((reverse("pdf_preview", args=[b.pk]), {"step": "confirm"}), (reverse("pdf_cancel", args=[b.pk]), {})):
                self.assertEqual(self.post(u, url, data).status_code, 403, who)
            self.assertEqual(self.get(u, reverse("pdf_preview", args=[b.pk])).status_code, 403, who)
        self.assertEqual(self.batch().status, PdfImportBatch.PREVIEW)
        self.assertIsNone(self.result(self.en_ann, self.u1))

    def test_release_screen_and_dependencies(self):
        School.objects.filter(pk=self.a.pk).update(enabled_features=["view_results"])
        self.assertContains(self.get(self.a_ed, reverse("staff_list")), "Results from provider PDFs")
        self.post(self.a_ed, reverse("release_enable", args=["import_results"]), {"roles": ["hoss"], "reason": "Ready"})
        self.assertIn("import_results", fresh_caps(self.hoss))
        self.assertNotIn("import_results", fresh_caps(self.a_vw))
        self.assertEqual(effective("fees", extra=["import_results"], enabled=[]), effective("fees"))
        self.assertTrue({"edit_results", "view_students", "view_enrolments"} <= effective("fees", extra=["import_results"], enabled=["import_results", "view_results"]))

    def test_the_sidebar_shows_it_only_to_those_who_have_it(self):
        self.assertContains(self.get(self.a_ed, reverse("home")), reverse("pdf_upload"))
        self.assertNotContains(self.get(self.hoss, reverse("home")), reverse("pdf_upload"))


class Import(PdfBase):
    def two_units(self, a="Passed CM", b="Failed NYC"):
        return gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", a), ("CPCCWHS1001", b)])

    def test_preview_saves_nothing(self):
        b = self.go(self.two_units())
        r = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk]))
        self.assertContains(r, "nothing has been saved yet")
        self.assertContains(r, "Smith")
        self.assertEqual(r.context["plan"]["add"].__len__(), 2)
        self.assertIsNone(self.result(self.en_ann, self.u1))
        self.assertEqual(self.batch().status, PdfImportBatch.PREVIEW)

    def test_confirm_adds_units_with_mapped_results_and_marks_the_source(self):
        b = self.go(self.two_units())
        self.assertEqual(self.confirm(b).status_code, 302)
        r1, r2 = self.result(self.en_ann, self.u1), self.result(self.en_ann, self.u2)
        self.assertEqual((r1.result_code, r1.source), ("C", "PDF import"))
        self.assertEqual((r2.result_code, r2.source), ("N", "PDF import"))
        self.assertIsNotNone(r1.date_entered)
        b = self.batch()
        self.assertEqual((b.status, b.summary, b.rows), (PdfImportBatch.APPLIED, {"added": 2, "changed": 0}, []))
        with use_school(self.a):
            log = AuditLog.objects.filter(model="unit results").order_by("-id").first()
        self.assertIn("PDF import", log.summary)

    def test_changing_an_existing_result_is_shown_old_to_new_and_logged(self):
        with use_school(self.a):
            UnitResult.objects.create(school=self.a, enrolment=self.en_ann, unit=self.u1, result_code="N")
        b = self.go(self.two_units())
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertEqual([(c["old"], c["code"]) for c in plan["change"]], [("N", "C")])
        self.confirm(b)
        self.assertEqual(self.result(self.en_ann, self.u1).result_code, "C")
        self.assertEqual(self.result(self.en_ann, self.u1).source, "PDF import")

    def test_changed_result_un_ticks_vass(self):
        with use_school(self.a):
            UnitResult.objects.create(school=self.a, enrolment=self.en_ann, unit=self.u1, result_code="N", vass_confirmed=True)
        self.confirm(self.go(self.two_units()))
        self.assertFalse(self.result(self.en_ann, self.u1).vass_confirmed)

    def test_same_results_change_nothing_and_blank_never_wipes_a_result(self):
        with use_school(self.a):
            UnitResult.objects.create(school=self.a, enrolment=self.en_ann, unit=self.u1, result_code="C")
            UnitResult.objects.create(school=self.a, enrolment=self.en_ann, unit=self.u2, result_code="N")
        b = self.go(self.two_units(a="Passed CM", b="Enrolled"))
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertEqual((len(plan["add"]), len(plan["change"]), plan["same"], plan["left"]), (0, 0, 1, 1))
        self.assertContains(self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])), "Nothing to save")
        self.confirm(b)
        self.assertEqual(self.result(self.en_ann, self.u2).result_code, "N")

    def test_blank_meaning_adds_the_unit_with_no_result(self):
        self.confirm(self.go(self.two_units(a="Enrolled", b="Enrolled")))
        r = self.result(self.en_ann, self.u1)
        self.assertEqual((r.result_code, r.source, r.date_entered), ("", "", None))

    def test_adding_a_unit_flags_an_entered_enrolment_for_vass(self):
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.en_ann.pk).update(vass_confirmed=True)
        self.confirm(self.go(self.two_units()))
        with use_school(self.a):
            e = Enrolment.objects.get(pk=self.en_ann.pk)
        self.assertFalse(e.vass_confirmed)

    def test_each_problem_is_named_and_the_rest_still_go_through(self):
        self.enrol(self.student("5002", "Jones", first="Bob"), offering=self.o)
        pdfs = [gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Passed CM"), ("NOPE0001", "Passed CM")]),
                gordon("9999", "Zed Nobody", "ZZZ10", [("BSBWHS211", "Passed CM")]),
                gordon("5002", "Bob Jones", "NOCOURSE", [("BSBWHS211", "Passed CM")]),
                gordon("5002", "Bob Jones", "ZZZ10", [("BSBWHS211", "Withdrawn")])]
        b = self.go(*pdfs)
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertEqual(len(plan["add"]), 1)
        whys = " | ".join(w for _, w in plan["flagged"])
        for bit in ("isn't in this class's unit list", "isn't on the student list", "isn't set up yet", "no meaning is set for 'Withdrawn'"):
            self.assertIn(bit, whys)
        self.confirm(b)
        self.assertEqual(self.result(self.en_ann, self.u1).result_code, "C")

    def test_a_student_not_enrolled_in_the_class_is_flagged_not_added(self):
        self.student("5003", "Lost", first="Lou")
        b = self.go(gordon("5003", "Lou Lost", "ZZZ10", [("BSBWHS211", "Passed CM")]))
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertEqual(len(plan["add"]), 0)
        self.assertIn("isn't enrolled in this class yet", plan["flagged"][0][1])

    def test_another_providers_class_of_the_same_course_is_never_used(self):
        with use_school(self.a):
            other = Provider.objects.create(school=self.a, name="Other RTO")
            o2 = CourseOffering.objects.create(school=self.a, course=self.o.course, provider=other, schedule_day="Friday", session="AM")
            Unit.objects.create(school=self.a, offering=o2, unit_code="BSBWHS211", unit_name="Work safely")
        cat = self.student("5004", "Cat", first="Cat")
        self.enrol(cat, offering=o2)
        b = self.go(gordon("5004", "Cat Cat", "ZZZ10", [("BSBWHS211", "Passed CM")]))
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertEqual(len(plan["add"]), 0)
        self.assertIn("isn't enrolled in this class yet", plan["flagged"][0][1])

    def test_conflicting_duplicate_rows_are_flagged(self):
        b = self.go(self.two_units(), self.two_units(a="Failed NYC"))
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertTrue(any("twice with different results" in w for _, w in plan["flagged"]))
        self.assertEqual(len(plan["add"]), 1)                                  # only the unit both agree on
        self.assertEqual(len([w for _, w in plan["flagged"] if "twice" in w]), 2)  # both disagreeing rows are held back

    def test_students_are_matched_by_name_for_integrity_and_ivet(self):
        b = self.go(integrity("Ann Smith", "ZZZ10", [("BSBWHS211", "COMPLETED")]), fmt="Integrity")
        self.assertEqual(len(self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]["flagged"]), 1)   # no meaning for COMPLETED yet
        self.mapping("COMPLETED", "C")
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertEqual([(c["student"], c["code"]) for c in plan["add"]], [(str(self.ann), "C")])

    def test_two_students_with_the_same_name_are_never_guessed(self):
        self.student("5009", "Smith", first="Ann")
        b = self.go(integrity("Ann Smith", "ZZZ10", [("BSBWHS211", "COMPLETED")]), fmt="Integrity")
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertIn("more than one student", plan["flagged"][0][1])

    def test_unreadable_files_are_named_and_do_not_stop_the_good_ones(self):
        b = self.go(b"not a pdf at all", self.two_units())
        r = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk]))
        self.assertContains(r, "could not be read")
        self.assertContains(r, "That isn&#x27;t a PDF file.")

    def test_nothing_readable_shows_why_and_makes_no_batch(self):
        r = self.upload(self.a_ed, b"junk")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Nothing could be read")
        self.assertIsNone(self.batch())

    def test_form_mistakes(self):
        for data in ({"format": "The Gordon"}, {"provider": self.prov.pk, "format": "Bad"}, {"provider": self.prov.pk, "format": "The Gordon"}):
            r = self.post(self.a_ed, reverse("pdf_upload"), data)
            self.assertEqual(r.status_code, 200)
            self.assertIsNone(self.batch())

    def test_cancel_changes_nothing_and_forgets_the_names(self):
        b = self.go(self.two_units())
        self.post(self.a_ed, reverse("pdf_cancel", args=[b.pk]))
        b = self.batch()
        self.assertEqual((b.status, b.rows, b.files), (PdfImportBatch.CANCELLED, [], []))
        self.assertIsNone(self.result(self.en_ann, self.u1))
        self.assertEqual(self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).status_code, 302)

    def test_a_new_upload_cancels_the_older_waiting_one(self):
        first = self.go(self.two_units())
        self.go(self.two_units())
        with use_school(self.a):
            first.refresh_from_db()
        self.assertEqual((first.status, first.rows), (PdfImportBatch.CANCELLED, []))

    def test_cannot_confirm_twice(self):
        b = self.go(self.two_units())
        self.confirm(b)
        self.flush()
        self.confirm(b)
        with use_school(self.a):
            self.assertEqual(UnitResult.objects.filter(enrolment=self.en_ann).count(), 2)
            self.assertEqual(AuditLog.objects.filter(summary__startswith="PDF import").count(), 1)       # the second try did nothing

    def test_archived_enrolments_are_not_touched(self):
        with use_school(self.a):
            Enrolment.objects.filter(pk=self.en_ann.pk).update(archived_date="2026-01-01", archive_reason="x")
        b = self.go(self.two_units())
        plan = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["plan"]
        self.assertEqual(len(plan["add"]), 0)


class MappingsInPreview(PdfBase):
    def test_unmapped_words_are_listed_and_saving_them_updates_the_preview(self):
        b = self.go(gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Exempt")]))
        r = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk]))
        self.assertEqual([n for n, _ in r.context["unmapped"]], ["Exempt"])
        self.post(self.a_ed, reverse("pdf_preview", args=[b.pk]), {"step": "mappings", "native": ["Exempt"], "maps_to": ["C"]})
        with use_school(self.a):
            self.assertEqual(CodeMapping.objects.get(provider=self.prov, native_code="Exempt").maps_to, "C")
            self.assertTrue(AuditLog.objects.filter(model="code mapping").exists())
        r = self.get(self.a_ed, reverse("pdf_preview", args=[b.pk]))
        self.assertEqual(len(r.context["plan"]["add"]), 1)
        self.assertFalse(r.context["unmapped"])

    def test_skip_saves_nothing_and_the_browser_cannot_invent_words_or_meanings(self):
        b = self.go(gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Exempt")]))
        self.post(self.a_ed, reverse("pdf_preview", args=[b.pk]), {"step": "mappings", "native": ["Exempt"], "maps_to": ["skip"]})
        self.post(self.a_ed, reverse("pdf_preview", args=[b.pk]), {"step": "mappings", "native": ["Exempt"], "maps_to": ["Z"]})
        self.post(self.a_ed, reverse("pdf_preview", args=[b.pk]), {"step": "mappings", "native": ["NotInThePdf"], "maps_to": ["C"]})
        with use_school(self.a):
            self.assertFalse(CodeMapping.objects.filter(native_code__in=["Exempt", "NotInThePdf"]).exists())

    def test_matching_ignores_case_and_spacing(self):
        self.mapping("Credited  Ex", "C")
        b = self.go(gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Credited")]))
        self.assertTrue(self.get(self.a_ed, reverse("pdf_preview", args=[b.pk])).context["unmapped"])


class MappingsPage(PdfBase):
    def test_add_edit_delete_with_reasons_and_logging(self):
        r = self.post(self.a_ed, reverse("code_mappings"), {"provider": self.prov.pk, "native_code": "  Exempt  ", "maps_to": "C"})
        self.assertEqual(r.status_code, 302)
        with use_school(self.a):
            m = CodeMapping.objects.get(native_code="Exempt")
        self.assertEqual(self.post(self.a_ed, reverse("mapping_edit", args=[m.pk]), {"maps_to": "N", "reason": ""}).status_code, 302)
        with use_school(self.a):
            self.assertEqual(CodeMapping.objects.get(pk=m.pk).maps_to, "C")            # no reason: unchanged
        self.post(self.a_ed, reverse("mapping_edit", args=[m.pk]), {"maps_to": "N", "reason": "Provider confirmed"})
        with use_school(self.a):
            self.assertEqual(CodeMapping.objects.get(pk=m.pk).maps_to, "N")
            self.assertTrue(AuditLog.objects.filter(model="code mapping", reason="Provider confirmed").exists())
        self.post(self.a_ed, reverse("mapping_delete", args=[m.pk]), {"reason": ""})
        with use_school(self.a):
            self.assertTrue(CodeMapping.objects.filter(pk=m.pk).exists())
        self.post(self.a_ed, reverse("mapping_delete", args=[m.pk]), {"reason": "Wrong word"})
        with use_school(self.a):
            self.assertFalse(CodeMapping.objects.filter(pk=m.pk).exists())
            self.assertTrue(AuditLog.objects.filter(model="code mapping", action="delete", reason="Wrong word").exists())

    def test_bad_input_is_refused(self):
        for data in ({"provider": "", "native_code": "x", "maps_to": "C"}, {"provider": self.prov.pk, "native_code": " ", "maps_to": "C"},
                     {"provider": self.prov.pk, "native_code": "x", "maps_to": "Q"},
                     {"provider": self.prov.pk, "native_code": "passed+cm", "maps_to": "N"}):               # already has one (any case)
            r = self.post(self.a_ed, reverse("code_mappings"), data)
            self.assertEqual(r.status_code, 200, data)
            self.assertTrue(r.context["error"], data)
        with use_school(self.a):
            self.assertEqual(CodeMapping.objects.count(), 3)

    def test_a_blank_meaning_is_allowed_and_a_changed_mapping_leaves_saved_results_alone(self):
        self.post(self.a_ed, reverse("code_mappings"), {"provider": self.prov.pk, "native_code": "Waiting", "maps_to": ""})
        with use_school(self.a):
            self.assertEqual(CodeMapping.objects.get(native_code="Waiting").maps_to, "")
        self.confirm(self.go(gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Passed CM")])))
        with use_school(self.a):
            m = CodeMapping.objects.get(native_code="Passed+CM")
        self.post(self.a_ed, reverse("mapping_edit", args=[m.pk]), {"maps_to": "N", "reason": "Test"})
        self.assertEqual(self.result(self.en_ann, self.u1).result_code, "C")


class SchoolsStayApart(PdfBase):
    def test_other_schools_cannot_see_use_or_change_anything(self):
        mine = self.mapping("Exempt", "C")
        b = self.go(self.upload_ok())
        School.objects.filter(pk=self.b.pk).update(enabled_features=ON)
        self.b.refresh_from_db()
        self.assertContains(self.get(self.b_ed, reverse("code_mappings")), "None yet")
        self.assertNotContains(self.get(self.b_ed, reverse("code_mappings")), "Exempt")
        self.assertEqual(self.post(self.b_ed, reverse("mapping_edit", args=[mine.pk]), {"maps_to": "N", "reason": "x"}).status_code, 404)
        self.assertEqual(self.post(self.b_ed, reverse("mapping_delete", args=[mine.pk]), {"reason": "x"}).status_code, 404)
        self.assertEqual(self.get(self.b_ed, reverse("pdf_preview", args=[b.pk])).status_code, 302)
        self.assertEqual(self.post(self.b_ed, reverse("pdf_preview", args=[b.pk]), {"step": "confirm"}).status_code, 302)
        self.assertIsNone(self.result(self.en_ann, self.u1))
        # and a provider from school A can't be chosen by school B
        r = self.post(self.b_ed, reverse("pdf_upload"), {"provider": self.prov.pk, "format": "The Gordon",
                      "pdfs": [SimpleUploadedFile("r.pdf", self.upload_ok(), content_type="application/pdf")]})
        self.assertEqual(r.status_code, 200)

    def upload_ok(self):
        return gordon("5001", "Ann Smith", "ZZZ10", [("BSBWHS211", "Passed CM")])

    def test_the_database_itself_hides_other_schools_rows(self):
        self.mapping("Exempt", "C")
        self.go(self.upload_ok())
        with use_school(self.b):
            self.assertEqual(CodeMapping.objects.count(), 0)
            self.assertEqual(PdfImportBatch.objects.count(), 0)
