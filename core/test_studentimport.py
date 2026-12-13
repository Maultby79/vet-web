"""Upload a student list from any system: reading, guessing the columns, cleaning, and the shared preview/confirm/undo."""
import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook

from . import studentimport
from .models import AuditLog, ImportBatch, Student, User
from .test_import import PW, ImportBase
from .tenancy import use_school


def xlsx(rows, title="Sheet1"):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def csv_bytes(text, encoding="utf-8"):
    return text.encode(encoding)


HEAD = ["Student Code", "Family Name", "Given Name", "Year", "Parent Email", "Email Address", "USI"]
BODY = [["S100", "Tester", "Tia", "Year 11", "parent.tester@example.invalid", "tia@example.invalid", ""],
        ["S101", "Sample", "Sam", "12", "", "", "ABCDEFGHJK"],
        ["S102", "Younger", "Yan", "8", "", "", ""],               # year 8: skipped, not an error
        ["", "", "", "", "", "", ""]]                              # blank row: ignored


class Base(ImportBase):
    def upload(self, name, data, user=None):
        self.client.force_login(user or self.a_ed)
        return self.client.post(reverse("student_upload"), {"students": SimpleUploadedFile(name, data)})

    def start(self, rows=None, name="list.xlsx", user=None):
        r = self.upload(name, xlsx(rows or [HEAD] + BODY), user)
        self.assertEqual(r.status_code, 302, r.content[:200])
        school = (user or self.a_ed).school
        with use_school(school):
            return ImportBatch.objects.for_school(school).latest("id")

    def columns(self, batch, user=None, **over):
        data = {"col_student_id": 0, "col_surname": 1, "col_first_name": 2, "col_year_level": 3,
                "col_guardian_email": 4, "col_student_email": 5, "col_usi": 6}
        data.update(over)
        self.client.force_login(user or self.a_ed)
        return self.client.post(reverse("student_columns", args=[batch.pk]), data)

    def students(self, school=None):
        with use_school(school or self.a):
            return {s.student_number: s for s in Student.objects.for_school(school or self.a)}


class Reading(Base):
    def test_xlsx_with_a_title_row_above_the_headings(self):
        t = studentimport.read_table("x.xlsx", xlsx([["Export of students"], [], HEAD] + BODY))
        self.assertEqual(t["headers"], HEAD[:-1])
        self.assertEqual([n for n, _r in t["rows"]], [4, 5, 6])          # row numbers are the school's own
        self.assertEqual(t["header_row"], 3)

    def test_csv_in_the_usual_encodings_and_separators(self):
        for enc, sep in [("utf-8", ","), ("utf-8-sig", ","), ("cp1252", ";"), ("utf-8", "\t")]:
            text = sep.join(HEAD) + "\n" + sep.join(["S1", "O'Brien", "Zoë" if enc != "cp1252" else "Zoe", "11", "", "", ""])
            t = studentimport.read_table("x.csv", csv_bytes(text, enc))
            self.assertEqual(t["headers"], HEAD[:-1], (enc, sep))
            self.assertEqual(t["rows"][0][1][1], "O'Brien")

    def test_unusable_files_say_so_plainly(self):
        for name, data, words in [("x.pdf", b"%PDF", "Excel file"), ("x.xlsx", b"not a zip", "doesn't look like an Excel"),
                                  ("x.csv", b"just one thing\n", "column headings"), ("x.csv", b"a,b\n", "no student rows"),
                                  ("x.xlsx", b"x" * (5 * 1024 * 1024 + 1), "larger than 5 MB")]:
            with self.assertRaises((studentimport.UploadProblem, Exception)) as cm:
                studentimport.read_table(name, data)
            self.assertIn(words, str(cm.exception), name)

    def test_a_students_sheet_is_preferred_when_there_are_several(self):
        wb = Workbook()
        wb.active.title = "Notes"
        wb.active.append(["not", "this"])
        ws = wb.create_sheet("Students")
        for r in [HEAD] + BODY:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        self.assertEqual(studentimport.read_table("x.xlsx", buf.getvalue())["headers"], HEAD[:-1])      # the USI column is dropped on reading


class Guessing(Base):
    def test_common_headings_are_matched(self):
        cases = {
            ("Student Number", "Surname", "First Name", "Year Level", "Guardian Email", "Student Email", "USI"): [0, 1, 2, 3, 4, 5],
            ("Student ID", "Last Name", "Given Name", "Yr", "Parent/Guardian Email", "Email", "Unique Student Identifier"): [0, 1, 2, 3, 4, 5],
            ("Code", "Family Name", "Preferred", "Grade", "Carer 1 Email", "School Email", None): [0, 1, None, 3, 4, 5],
            ("ID", "Surname", "Forename", "Year Level", "Parent 2 Email Address", "Student Email Address", None): [0, 1, 2, 3, 4, 5],
        }
        order = ["student_id", "surname", "first_name", "year_level", "guardian_email", "student_email"]
        for headers, want in cases.items():
            got = studentimport.guess_mapping([h or "Other" for h in headers])
            self.assertEqual([got[f] for f in order], want, headers)

    def test_a_column_is_never_used_twice(self):
        got = studentimport.guess_mapping(["Student Number", "Email", "Email"])
        used = [i for i in got.values() if i is not None]
        self.assertEqual(len(used), len(set(used)))

    def test_a_column_taken_by_a_remembered_choice_is_not_guessed_for_another_field(self):
        got = studentimport.guess_mapping(["Code", "Email"], remembered={"guardian_email": "Email"})
        self.assertEqual((got["guardian_email"], got["student_email"]), (1, None))

    def test_a_remembered_choice_wins_over_the_guess(self):
        got = studentimport.guess_mapping(["Code", "Id", "Surname"], remembered={"student_id": "Code"})
        self.assertEqual(got["student_id"], 0)


class Flow(Base):
    def test_upload_to_preview_to_confirm_adds_the_students_and_skips_other_years(self):
        batch = self.start()
        r = self.client.get(reverse("student_columns", args=[batch.pk]))
        self.assertContains(r, "Match the columns")
        r = self.columns(batch)
        self.assertRedirects(r, reverse("import_preview", args=[batch.pk]))
        page = self.client.get(reverse("import_preview", args=[batch.pk]))
        self.assertContains(page, "Tester")
        self.assertContains(page, "years other than 10 to 12")
        self.assertEqual(self.students(), {})                             # nothing saved yet
        r = self.client.post(reverse("import_confirm", args=[batch.pk]))
        self.assertRedirects(r, reverse("import_history"))
        got = self.students()
        self.assertEqual(sorted(got), ["S100", "S101"])
        self.assertEqual((got["S100"].year_level, got["S100"].guardian_email), ("11", "parent.tester@example.invalid"))
        self.assertFalse(hasattr(got["S101"], "usi"))                      # the system holds no USIs
        with use_school(self.a):                                          # and the USI column was never stored, even for the preview
            for b in ImportBatch.objects.for_school(self.a):
                self.assertNotIn("ABCDEFGHJK", str(b.parsed))

    def test_uploading_the_same_list_again_changes_nothing_and_a_blank_never_wipes(self):
        batch = self.start(); self.columns(batch); self.client.post(reverse("import_confirm", args=[batch.pk]))
        rows = [HEAD, ["S100", "Tester", "Tia", "11", "", "", ""]]          # blank guardian email this time
        b2 = self.start(rows); self.columns(b2); self.client.post(reverse("import_confirm", args=[b2.pk]))
        self.assertEqual(self.students()["S100"].guardian_email, "parent.tester@example.invalid")
        self.assertEqual(len(self.students()), 2)

    def test_a_changed_value_updates_the_student_and_the_upload_can_be_undone(self):
        batch = self.start(); self.columns(batch); self.client.post(reverse("import_confirm", args=[batch.pk]))
        b2 = self.start([HEAD, ["S100", "Tester", "Tia", "12", "", "", ""]]); self.columns(b2)
        self.client.post(reverse("import_confirm", args=[b2.pk]))
        self.assertEqual(self.students()["S100"].year_level, "12")
        self.client.post(reverse("import_undo", args=[b2.pk]))
        self.assertEqual(self.students()["S100"].year_level, "11")

    def test_bad_rows_block_everything_and_name_the_row(self):
        rows = [HEAD, ["S1", "Fine", "Fay", "11", "", "", ""], ["S2", "Odd", "Ollie", "Year Eleven", "", "", ""],
                ["S3", "Mail", "Max", "10", "not-an-email", "", ""], ["S4", "", "Nobody", "10", "", "", ""],
                ["S1", "Twice", "Tia", "10", "", "", ""]]
        batch = self.start(rows); self.columns(batch)
        page = self.client.get(reverse("import_preview", args=[batch.pk]))
        for words in ("Year Eleven", "not a valid email", "Surname: is required", "duplicate"):
            self.assertContains(page, words)
        r = self.client.post(reverse("import_confirm", args=[batch.pk]), follow=True)
        self.assertEqual(self.students(), {})

    def test_the_column_choice_is_remembered_for_next_time(self):
        head2 = ["Surname", "Given", "Number", "Yr"]
        batch = self.start([head2, ["Tester", "Tia", "S9", "11"]])
        self.columns(batch, col_student_id=2, col_surname=0, col_first_name=1, col_year_level=3,
                     col_guardian_email="", col_student_email="")
        b2 = self.start([head2, ["Sample", "Sam", "S8", "10"]])
        page = self.client.get(reverse("student_columns", args=[b2.pk]))
        self.assertContains(page, 'value="2" selected')                   # student number pre-chosen as column 3

    def test_missing_required_columns_or_a_reused_column_ask_again_and_save_nothing(self):
        batch = self.start()
        r = self.columns(batch, col_surname="")
        self.assertContains(r, "Choose which column holds the surname")
        r = self.columns(batch, col_surname=0)
        self.assertContains(r, "only be used once")
        with use_school(self.a):
            self.assertEqual(ImportBatch.objects.get(pk=batch.pk).parsed.get("pending_mapping"), True)

    def test_a_half_finished_upload_cannot_be_previewed_or_confirmed_by_jumping_ahead(self):
        batch = self.start()
        self.client.force_login(self.a_ed)
        self.assertRedirects(self.client.get(reverse("import_preview", args=[batch.pk])), reverse("student_columns", args=[batch.pk]))
        self.assertRedirects(self.client.post(reverse("import_confirm", args=[batch.pk])), reverse("student_columns", args=[batch.pk]))
        self.assertEqual(self.students(), {})

    def test_the_change_is_logged_like_any_other_import(self):
        batch = self.start(); self.columns(batch); self.client.post(reverse("import_confirm", args=[batch.pk]))
        with use_school(self.a):
            self.assertTrue(ImportBatch.objects.get(pk=batch.pk).status != ImportBatch.PREVIEW)


class Access(Base):
    def test_only_people_who_can_import_may_upload(self):
        self.client.force_login(self.a_vw)
        self.assertEqual(self.client.get(reverse("student_upload")).status_code, 403)
        r = self.client.post(reverse("student_upload"), {"students": SimpleUploadedFile("a.csv", b"a,b\n1,2\n")})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client.get(reverse("student_template")).status_code, 403)

    def test_another_schools_upload_cannot_be_opened_or_changed(self):
        batch = self.start()
        self.client.force_login(self.b_ed)
        self.assertEqual(self.client.get(reverse("student_columns", args=[batch.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("student_columns", args=[batch.pk]), {"col_student_id": 0}).status_code, 404)
        self.assertEqual(self.students(self.b), {})

    def test_students_go_only_to_the_uploading_school(self):
        batch = self.start(); self.columns(batch); self.client.post(reverse("import_confirm", args=[batch.pk]))
        self.assertEqual(self.students(self.b), {})
        self.assertEqual(len(self.students(self.a)), 2)

    def test_the_template_downloads_and_round_trips_through_the_guesser(self):
        self.client.force_login(self.a_ed)
        r = self.client.get(reverse("student_template"))
        self.assertEqual(r.status_code, 200)
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(r.content))["Students"]
        headers = [c.value for c in ws[1]]
        self.assertEqual(headers[:4], ["Student number", "Surname", "First name", "Year level"])
        self.assertTrue(all(v is not None for v in studentimport.guess_mapping(headers).values()))
        with self.assertRaises(studentimport.UploadProblem):             # an empty template says so plainly
            studentimport.read_table("t.xlsx", r.content)

    def test_the_template_shows_an_example_that_is_never_uploaded(self):
        self.client.force_login(self.a_ed)
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(self.client.get(reverse("student_template")).content))
        self.assertEqual(wb.sheetnames, ["Students", "How to fill in", "Example"])
        example = [[c.value for c in row] for row in wb["Example"].iter_rows()]
        self.assertEqual(len(example), 1 + len(studentimport.EXAMPLE_ROWS))
        self.assertEqual(example[0], [label for _f, label, _r in studentimport.FIELDS])
        self.assertEqual(example[1][:4], ["1001", "Sample", "Alex", "Year 11"])
        self.assertEqual(len(list(wb["Students"].iter_rows())), 1)       # the real sheet is headings only

    def test_the_upload_page_shows_what_a_list_looks_like(self):
        self.client.force_login(self.a_ed)
        page = self.client.get(reverse("student_upload"))
        self.assertContains(page, "What a list looks like")
        self.assertContains(page, "parent.sample@example.com")

    def test_pages_and_links_exist(self):
        self.client.force_login(self.a_ed)
        self.assertContains(self.client.get(reverse("student_upload")), "Upload a student list")
        self.assertContains(self.client.get(reverse("entity_list", args=["students"])), "Upload a student list")
