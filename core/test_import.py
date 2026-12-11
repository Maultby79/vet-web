import io
import zipfile
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from . import importer
from .management.commands.make_demo_workbook import build
from .models import (AuditLog, Campus, Course, CourseOffering, Enrolment, ImportBatch, ImportChange,
                     Provider, School, Student, User)
from .tenancy import use_school

PW = "a-long-test-password-1"


def workbook_bytes(sheets):
    """sheets: {name: [header, row, row...]} -> .xlsx bytes."""
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def small(**over):
    """A tiny valid workbook; pass sheet=rows to replace a sheet."""
    sheets = {
        "Providers": [["provider_id", "name", "abbreviation", "is_local", "location"],
                      ["P1", "Alpha Training", "AT", "no", "Alphaville"], ["P2", "On Site", "", "yes", ""]],
        "Courses": [["course_id", "course_name"], ["AAA111", "Cert II Alpha"]],
        "Campuses": [["campus_id", "provider_id", "name", "location"], ["C1", "P1", "North", "Alphaville N"]],
        "CourseOfferings": [["offering_id", "course_id", "provider_id", "campus_id", "schedule_day", "session",
                             "ve_classification", "scored_sequence"],
                            ["O1", "AAA111", "P1", "C1", "Tuesday", "AM", "VE2", "no"],
                            ["O2", "AAA111", "P2", "", "Timetable", "", "", ""]],
        "Students": [["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email", "usi"],
                     [101, "Nguyen", "Alex", 11, "parent@example.invalid", "", ""],
                     ["102", "Smith", "Sam", "Year 12", "", "", ""]],
        "Enrolments": [["enrolment_id", "student_id", "offering_id", "year_of_study", "status", "vass_confirmed",
                        "withdrawn_date", "withdrawal_reason", "archived_date"],
                       ["E1", 101, "O1", "1st", "Active", "yes", "", "", ""],
                       ["E2", "102", "O2", "2nd", "Withdrawn", "", "03/05/2026", "Moved", ""],
                       ["E3", "102", "O1", "1st", "Active", "", "", "", "2025-12-01"]],
    }
    sheets.update(over)
    return workbook_bytes(sheets)


class ImportBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = School.objects.create(name="Import A")
        cls.b = School.objects.create(name="Import B")
        mk = lambda n, **kw: User.objects.create_user(n, password=PW, **kw)  # noqa: E731
        cls.a_ed = mk("ia_ed", role=User.EDITOR, school=cls.a)
        cls.a_vw = mk("ia_vw", role=User.AP, school=cls.a)
        cls.b_ed = mk("ib_ed", role=User.EDITOR, school=cls.b)

    def run_import(self, data, school=None, user=None, name="w.xlsx"):
        school, user = school or self.a, user or self.a_ed
        with use_school(school):
            parsed = importer.parse_workbook(name, data)
            plan = importer.build_plan(school, parsed)
            self.assertEqual(plan.errors, [])
            batch = ImportBatch.objects.create(school=school, user=user, filename=name,
                                               summary={"not_imported": parsed["not_imported"]})
            importer.apply_plan(school, user, batch, plan)
            return batch

    def plan_for(self, data, school=None):
        school = school or self.a
        with use_school(school):
            return importer.build_plan(school, importer.parse_workbook("w.xlsx", data))

    def count(self, model, school=None):
        school = school or self.a
        with use_school(school):
            return model.objects.for_school(school).count()


class Reading(ImportBase):
    def test_demo_workbook_parses_clean(self):
        build("/tmp/_demo_test.xlsx", students=30)
        with open("/tmp/_demo_test.xlsx", "rb") as f:
            data = f.read()
        plan = self.plan_for(data)
        self.assertEqual(plan.errors, [])
        counts = plan.counts()
        self.assertEqual(counts["Students"]["create"], 30)
        self.assertEqual(counts["Providers"]["create"], 3)

    def test_numbers_and_year_words_are_cleaned(self):
        self.run_import(small())
        with use_school(self.a):
            self.assertEqual(Student.objects.get(student_number="101").year_level, "11")
            self.assertEqual(Student.objects.get(student_number="102").year_level, "12")

    def test_everything_imports_and_links_up(self):
        self.run_import(small())
        self.assertEqual(self.count(Provider), 2)
        self.assertEqual(self.count(Campus), 1)
        self.assertEqual(self.count(CourseOffering), 2)
        self.assertEqual(self.count(Student), 2)
        self.assertEqual(self.count(Enrolment), 2)      # the archived one is skipped
        with use_school(self.a):
            e = Enrolment.objects.get(student__student_number="102")
            self.assertEqual(e.status, "Withdrawn")
            self.assertEqual(str(e.withdrawn_date), "2026-05-03")
            self.assertEqual(e.offering.provider.name, "On Site")
            self.assertTrue(Provider.objects.get(name="On Site").is_local)
            self.assertEqual(Enrolment.objects.get(student__student_number="101").offering.campus.name, "North")

    def test_archived_enrolments_skipped_and_counted(self):
        plan = self.plan_for(small())
        self.assertEqual(plan.skipped_archived, 1)

    def test_unsupported_sheets_reported_not_imported(self):
        data = small(StudentNotes=[["note_id", "student_id", "text"], ["N1", "101", "x"], ["N2", "101", "y"]])
        with use_school(self.a):
            parsed = importer.parse_workbook("w.xlsx", data)
        self.assertEqual(parsed["not_imported"], {"StudentNotes": 2})

    def test_extra_columns_are_ignored(self):
        data = small(Courses=[["course_id", "course_name", "secret_extra"], ["AAA111", "Cert II Alpha", "zzz"]])
        self.assertEqual(self.plan_for(data).errors, [])


class Idempotency(ImportBase):
    def test_second_import_changes_nothing(self):
        self.run_import(small())
        plan = self.plan_for(small())
        for sheet, c in plan.counts().items():
            self.assertEqual((c["create"], c["update"]), (0, 0), sheet)

    def test_updates_show_before_and_after(self):
        self.run_import(small())
        changed = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email",
                                   "student_email", "usi"],
                                  ["101", "Nguyen", "Alex", "12", "", "", ""], ["102", "Smith", "Sam", "12", "", "", ""]])
        plan = self.plan_for(changed)
        ops = [o for o in plan.ops if o.action == "update"]
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0].diff, {"year_level": ("11", "12")})

    def test_blank_cell_never_overwrites_existing_value(self):
        self.run_import(small())
        blank = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email",
                                 "student_email", "usi"],
                                ["101", "Nguyen", "Alex", "11", "", "", ""], ["102", "Smith", "Sam", "12", "", "", ""]])
        self.run_import(blank)
        with use_school(self.a):
            self.assertEqual(Student.objects.get(student_number="101").guardian_email, "parent@example.invalid")

    def test_never_deletes(self):
        self.run_import(small())
        fewer = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email",
                                 "student_email", "usi"], ["101", "Nguyen", "Alex", "11", "", "", ""]],
                      Enrolments=[["enrolment_id", "student_id", "offering_id", "year_of_study", "status",
                                   "vass_confirmed", "withdrawn_date", "withdrawal_reason", "archived_date"]])
        self.run_import(fewer)
        self.assertEqual(self.count(Student), 2)
        self.assertEqual(self.count(Enrolment), 2)

    def test_matching_ignores_letter_case(self):
        self.run_import(small())
        shouty = small(Providers=[["provider_id", "name", "abbreviation", "is_local", "location"],
                                  ["P1", "ALPHA TRAINING", "AT", "no", "Alphaville"],
                                  ["P2", "On Site", "", "yes", ""]])
        self.run_import(shouty)
        self.assertEqual(self.count(Provider), 2)


class Validation(ImportBase):
    def errors(self, data):
        return [(e["sheet"], e["row"], e["message"]) for e in self.plan_for(data).errors]

    def test_bad_year_email_and_date_are_reported_with_row_numbers(self):
        bad = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email", "usi"],
                              ["101", "N", "A", "9", "not-an-email", "", ""]])
        msgs = " ".join(m for _s, _r, m in self.errors(bad))
        self.assertIn("year_level", msgs)
        self.assertIn("guardian_email", msgs)
        student_errors = [(s, r, m) for s, r, m in self.errors(bad) if s == "Students"]
        self.assertTrue(student_errors and all(r == 2 for _s, r, _m in student_errors))
        # the enrolment of the invalid student 101 doesn't add a second, confusing error
        self.assertFalse(any("'101'" in m for s, _r, m in self.errors(bad) if s == "Enrolments"))

    def test_required_missing(self):
        bad = small(Courses=[["course_id", "course_name"], ["AAA111", ""]])
        self.assertTrue(any("course_name: is required" in m for _s, _r, m in self.errors(bad)))

    def test_dangling_references_are_errors(self):
        bad = small(Enrolments=[["enrolment_id", "student_id", "offering_id", "year_of_study", "status",
                                 "vass_confirmed", "withdrawn_date", "withdrawal_reason", "archived_date"],
                                ["E1", "999", "O1", "1st", "Active", "", "", "", ""],
                                ["E2", "101", "NOPE", "1st", "Active", "", "", "", ""]])
        msgs = [m for _s, _r, m in self.errors(bad)]
        self.assertTrue(any("student_id" in m for m in msgs))
        self.assertTrue(any("offering_id" in m for m in msgs))

    def test_duplicate_student_is_an_error(self):
        bad = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email", "usi"],
                              ["101", "N", "A", "11", "", "", ""], ["101", "N", "B", "11", "", "", ""]])
        self.assertTrue(any("duplicate" in m for _s, _r, m in self.errors(bad)))

    def test_missing_required_column(self):
        bad = small(Students=[["student_id", "surname"], ["101", "N"]])
        self.assertTrue(any("missing column" in m for _s, _r, m in self.errors(bad)))

    def test_campus_of_wrong_provider(self):
        bad = small(CourseOfferings=[["offering_id", "course_id", "provider_id", "campus_id", "schedule_day",
                                      "session", "ve_classification", "scored_sequence"],
                                     ["O1", "AAA111", "P2", "C1", "Tuesday", "AM", "", ""]],
                    Enrolments=[["enrolment_id", "student_id", "offering_id", "year_of_study", "status",
                                 "vass_confirmed", "withdrawn_date", "withdrawal_reason", "archived_date"]])
        self.assertTrue(any("different provider" in m for _s, _r, m in self.errors(bad)))

    def test_bad_values_never_reach_the_database(self):
        self.assertEqual(self.count(Student), 0)
        bad = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email", "usi"],
                              ["101", "N", "A", "9", "", "", ""]])
        self.assertTrue(self.plan_for(bad).errors)
        self.assertEqual(self.count(Student), 0)

    def test_too_long_text(self):
        bad = small(Providers=[["provider_id", "name", "abbreviation", "is_local", "location"],
                               ["P1", "x" * 300, "", "", ""]])
        self.assertTrue(any("longer than" in m for _s, _r, m in self.errors(bad)))


class FileSafety(ImportBase):
    def parse(self, name, data):
        return importer.parse_workbook(name, data)

    def test_wrong_extension(self):
        with self.assertRaises(importer.ImportProblem):
            self.parse("data.csv", b"a,b")

    def test_not_a_zip(self):
        with self.assertRaises(importer.ImportProblem):
            self.parse("w.xlsx", b"this is not a workbook")

    def test_zip_without_workbook(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("hello.txt", "hi")
        with self.assertRaises(importer.ImportProblem):
            self.parse("w.xlsx", buf.getvalue())

    def test_macro_workbook_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/workbook.xml", "<x/>")
            z.writestr("xl/vbaProject.bin", "x")
        with self.assertRaises(importer.ImportProblem) as cm:
            self.parse("w.xlsx", buf.getvalue())
        self.assertIn("macro", str(cm.exception))

    def test_oversized_refused(self):
        with self.assertRaises(importer.ImportProblem):
            self.parse("w.xlsx", b"0" * (importer.MAX_BYTES + 1))

    def test_zip_bomb_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "<x/>")
            z.writestr("xl/big.xml", b"0" * (importer.MAX_UNCOMPRESSED + 10))
        self.assertLess(len(buf.getvalue()), importer.MAX_BYTES)
        with self.assertRaises(importer.ImportProblem):
            self.parse("w.xlsx", buf.getvalue())

    def test_workbook_with_no_known_sheets(self):
        with self.assertRaises(importer.ImportProblem):
            self.parse("w.xlsx", workbook_bytes({"Random": [["a"], ["b"]]}))

    def test_formula_cells_are_never_evaluated_or_stored_as_formulas(self):
        data = small(Courses=[["course_id", "course_name"], ["AAA111", "=1+1"]])
        # Read as cached values only: a never-calculated formula comes through empty, so it is refused as missing.
        self.assertTrue(any("course_name: is required" in e["message"] for e in self.plan_for(data).errors))


class Pages(ImportBase):
    def upload(self, data, name="w.xlsx"):
        return self.client.post(reverse("import_upload"),
                                {"workbook": SimpleUploadedFile(name, data)})

    def test_full_flow_through_the_pages(self):
        self.client.force_login(self.a_ed)
        r = self.upload(small())
        self.assertEqual(r.status_code, 302)
        with use_school(self.a):
            batch = ImportBatch.objects.for_school(self.a).get()
        page = self.client.get(reverse("import_preview", args=[batch.pk]))
        self.assertContains(page, "What would happen")
        self.assertContains(page, "Import now")
        self.assertEqual(self.count(Student), 0)                      # preview saves nothing
        r = self.client.post(reverse("import_confirm", args=[batch.pk]))
        self.assertRedirects(r, reverse("import_history"))
        self.assertEqual(self.count(Student), 2)
        with use_school(self.a):
            batch.refresh_from_db()
            self.assertEqual(batch.status, ImportBatch.APPLIED)
            self.assertEqual(batch.parsed, {})                         # student details not kept
            self.assertTrue(AuditLog.objects.filter(action="import", school=self.a).exists())

    def test_problems_block_import_button_and_confirm(self):
        self.client.force_login(self.a_ed)
        bad = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email", "usi"],
                              ["101", "N", "A", "9", "", "", ""]])
        self.upload(bad)
        with use_school(self.a):
            batch = ImportBatch.objects.for_school(self.a).get()
        page = self.client.get(reverse("import_preview", args=[batch.pk]))
        self.assertContains(page, "can't be imported yet")
        self.assertNotContains(page, "Import now")
        self.client.post(reverse("import_confirm", args=[batch.pk]))
        self.assertEqual(self.count(Student), 0)

    def test_cancel_discards(self):
        self.client.force_login(self.a_ed)
        self.upload(small())
        with use_school(self.a):
            batch = ImportBatch.objects.for_school(self.a).get()
        self.client.post(reverse("import_cancel", args=[batch.pk]))
        with use_school(self.a):
            batch.refresh_from_db()
        self.assertEqual((batch.status, batch.parsed), (ImportBatch.CANCELLED, {}))
        r = self.client.post(reverse("import_confirm", args=[batch.pk]))
        self.assertEqual(self.count(Student), 0)

    def test_expired_preview_cannot_be_confirmed(self):
        self.client.force_login(self.a_ed)
        self.upload(small())
        with use_school(self.a):
            batch = ImportBatch.objects.for_school(self.a).get()
            ImportBatch.objects.filter(pk=batch.pk).update(created=timezone.now() - timedelta(hours=2))
        self.client.post(reverse("import_confirm", args=[batch.pk]))
        self.assertEqual(self.count(Student), 0)

    def test_new_upload_replaces_waiting_preview(self):
        self.client.force_login(self.a_ed)
        self.upload(small())
        self.upload(small())
        with use_school(self.a):
            self.assertEqual(ImportBatch.objects.for_school(self.a).filter(status="preview").count(), 1)

    def test_bad_file_shows_message_and_creates_nothing(self):
        self.client.force_login(self.a_ed)
        r = self.upload(b"not a workbook", "w.xlsx")
        self.assertEqual(r.status_code, 302)
        with use_school(self.a):
            self.assertEqual(ImportBatch.objects.for_school(self.a).count(), 0)

    def test_read_only_user_cannot_import(self):
        self.client.force_login(self.a_vw)
        self.assertEqual(self.client.get(reverse("import_upload")).status_code, 403)
        self.assertEqual(self.upload(small()).status_code, 403)
        self.assertEqual(self.count(Student), 0)

    def test_cluster_coordinator_and_anonymous_cannot_import(self):
        coord = User.objects.create_user("ic", password=PW, role=User.CLUSTER)
        self.client.force_login(coord)
        self.assertEqual(self.client.get(reverse("import_upload")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("import_upload")).status_code, 302)

    def test_other_school_cannot_see_or_use_a_batch(self):
        self.client.force_login(self.a_ed)
        self.upload(small())
        with use_school(self.a):
            batch = ImportBatch.objects.for_school(self.a).get()
        self.client.force_login(self.b_ed)
        self.assertEqual(self.client.get(reverse("import_preview", args=[batch.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("import_confirm", args=[batch.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("import_undo", args=[batch.pk])).status_code, 404)
        self.assertEqual(self.count(Student, self.b), 0)

    def test_confirm_requires_post(self):
        self.client.force_login(self.a_ed)
        self.upload(small())
        with use_school(self.a):
            batch = ImportBatch.objects.for_school(self.a).get()
        self.assertEqual(self.client.get(reverse("import_confirm", args=[batch.pk])).status_code, 405)

    def test_import_into_a_does_not_touch_b(self):
        with use_school(self.b):
            Student.objects.create(school=self.b, student_number="101", surname="Bee", first_name="B",
                                   year_level="10")
        self.run_import(small())
        with use_school(self.b):
            s = Student.objects.get(student_number="101")
            self.assertEqual(s.surname, "Bee")                         # same number, different school: untouched
            self.assertEqual(Student.objects.for_school(self.b).count(), 1)
        self.assertEqual(self.count(Student), 2)

    def test_batch_rows_are_hidden_from_other_schools_by_the_database(self):
        batch = self.run_import(small())
        with use_school(self.b):
            self.assertEqual(ImportBatch.objects.count(), 0)
            self.assertEqual(ImportChange.objects.count(), 0)
        with use_school(self.a):
            self.assertEqual(ImportBatch.objects.filter(pk=batch.pk).count(), 1)

    def test_history_page_lists_and_offers_undo_only_on_latest(self):
        first = self.run_import(small())
        extra = small(Courses=[["course_id", "course_name"], ["AAA111", "Cert II Alpha"], ["BBB222", "Cert II Beta"]])
        second = self.run_import(extra)
        self.client.force_login(self.a_ed)
        page = self.client.get(reverse("import_history"))
        self.assertContains(page, reverse("import_undo", args=[second.pk]))
        self.assertNotContains(page, reverse("import_undo", args=[first.pk]))


class Undo(ImportBase):
    def test_undo_removes_what_was_added(self):
        batch = self.run_import(small())
        with use_school(self.a):
            result = importer.undo_batch(self.a, self.a_ed, batch)
        self.assertGreater(result["removed"], 0)
        for model in (Provider, Course, Campus, CourseOffering, Student, Enrolment):
            self.assertEqual(self.count(model), 0, model)

    def test_undo_restores_updated_fields(self):
        self.run_import(small())
        changed = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email",
                                   "student_email", "usi"],
                                  ["101", "Nguyen", "Alex", "12", "", "", ""], ["102", "Smith", "Sam", "12", "", "", ""]])
        batch = self.run_import(changed)
        with use_school(self.a):
            self.assertEqual(Student.objects.get(student_number="101").year_level, "12")
            importer.undo_batch(self.a, self.a_ed, batch)
            self.assertEqual(Student.objects.get(student_number="101").year_level, "11")
        self.assertEqual(self.count(Student), 2)

    def test_edit_made_after_import_is_left_alone(self):
        self.run_import(small())
        changed = small(Students=[["student_id", "surname", "first_name", "year_level", "guardian_email",
                                   "student_email", "usi"],
                                  ["101", "Nguyen", "Alex", "12", "", "", ""], ["102", "Smith", "Sam", "12", "", "", ""]])
        batch = self.run_import(changed)
        with use_school(self.a):
            Student.objects.filter(student_number="101").update(year_level="10")   # someone edits afterwards
            result = importer.undo_batch(self.a, self.a_ed, batch)
            self.assertEqual(Student.objects.get(student_number="101").year_level, "10")
        self.assertEqual(result["left_alone"], 1)

    def test_only_latest_import_can_be_undone(self):
        first = self.run_import(small())
        self.run_import(small(Courses=[["course_id", "course_name"], ["AAA111", "Cert II Alpha"], ["BBB222", "B"]]))
        with use_school(self.a), self.assertRaises(importer.UndoBlocked):
            importer.undo_batch(self.a, self.a_ed, first)

    def test_undo_blocked_if_later_records_depend_on_import(self):
        batch = self.run_import(small())
        with use_school(self.a):
            offering = CourseOffering.objects.first()
            extra = Student.objects.create(school=self.a, student_number="900", surname="Late",
                                           first_name="L", year_level="10")
            Enrolment.objects.create(school=self.a, student=extra, offering=offering)
            with self.assertRaises(importer.UndoBlocked):
                importer.undo_batch(self.a, self.a_ed, batch)
        self.assertEqual(self.count(Student), 3)               # nothing was removed

    def test_cannot_undo_twice(self):
        batch = self.run_import(small())
        with use_school(self.a):
            importer.undo_batch(self.a, self.a_ed, batch)
            batch.refresh_from_db()
            with self.assertRaises(importer.UndoBlocked):
                importer.undo_batch(self.a, self.a_ed, batch)

    def test_undo_works_through_the_page(self):
        batch = self.run_import(small())
        self.client.force_login(self.a_ed)
        r = self.client.post(reverse("import_undo", args=[batch.pk]))
        self.assertRedirects(r, reverse("import_history"))
        self.assertEqual(self.count(Student), 0)

    def test_read_only_user_cannot_undo(self):
        batch = self.run_import(small())
        self.client.force_login(self.a_vw)
        self.assertEqual(self.client.post(reverse("import_undo", args=[batch.pk])).status_code, 403)
        self.assertEqual(self.count(Student), 2)
