"""Loading a backup back in: every table returns identical, only into an empty school, all or nothing."""
import datetime
import hashlib
import io
import json
import os
import tempfile
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import Client, TestCase
from django.urls import reverse

from core import backup, changelog, restore
from core.models import (AttendanceRecord, AuditLog, Branding, Campus, CodeMapping, Enrolment, FeesTick, Flag,
                         ImportBatch, ImportChange, PdfImportBatch, Provider, RoleSetting, Rto, School, Student,
                         StudentNote, TwoFactor, User)
from core.offboarding import empty_school, export_school, model_order, school_counts, tenant_models
from core.tenancy import use_school

PW = "correct horse battery"


def exported(school):
    """{file name: text} of a school's export, without the parts that change on every run."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "x.zip")
        with use_school(school):
            export_school(school, path)
        with zipfile.ZipFile(path) as z:
            return {n: z.read(n).decode() for n in z.namelist() if n not in ("manifest.json", "README.txt")}


def without_last_login(text):
    """The user list minus the 'last_login' column (signing in to run the restore changes it, legitimately)."""
    import csv
    rows = list(csv.reader(io.StringIO(text)))
    i = rows[0].index("last_login")
    for r in rows:
        del r[i]
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue()


def comparable(files):
    return {n: (without_last_login(t) if n == "core_user.csv" else t) for n, t in files.items()}


def forge(data, edit):
    """A backup with the same password but edited contents (checksums kept consistent, so only the load can object)."""
    z = zipfile.ZipFile(io.BytesIO(backup.unlock(data, PW)))
    files = {n: z.read(n).decode() for n in z.namelist()}
    edit(files)
    manifest = json.loads(files["manifest.json"])
    for name, info in manifest["files"].items():
        if name in files:
            info["sha256"] = hashlib.sha256(files[name].encode()).hexdigest()
    files["manifest.json"] = json.dumps(manifest)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as w:
        for n, t in files.items():
            w.writestr(n, t)
    return backup.lock(out.getvalue(), PW)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=io.StringIO())
        cls.school = School.objects.get(name="Demo College A")
        for u in User.objects.filter(school=cls.school):
            u.email = f"{u.username.replace('.', '-')}@example.org"
            u.save()
        cls.ed = User.objects.get(username="a.editor")
        cls.ap = User.objects.get(username="a.ap")
        cls.fees = User.objects.get(username="a.fees")
        s = cls.school
        with use_school(s):
            prov = Provider.objects.filter(school=s).first()
            student = Student.objects.filter(school=s).first()
            enrol = Enrolment.objects.filter(school=s, student=student).first() or Enrolment.objects.filter(school=s).first()
            Rto.objects.create(school=s, name="Demo RTO", rto_code="12345")
            Campus.objects.create(school=s, provider=prov, name="Main campus", location="Geelong")
            RoleSetting.objects.create(school=s, role="fees", features=["view_students", "tick_fees"])
            Branding.objects.create(school=s, tagline="Demo tagline", primary_color="#112233", logo=b"\x89PNG\r\n\x1a\nxx",
                                    logo_type="png")
            batch = ImportBatch.objects.create(school=s, user=cls.ed, filename="a.xlsx", parsed={"a": [1, 2]},
                                               summary={"created": 1})
            ImportChange.objects.create(school=s, batch=batch, model="Student", object_id=student.pk, action="updated",
                                        previous={"student_email": ""}, after={"student_email": "X"})
            StudentNote.objects.create(school=s, student=student, text="Line one\nLine two, with \"quotes\"",
                                       provider=prov, created_by=cls.ed, category="")
            FeesTick.objects.create(school=s, enrolment=enrol, ticked_by=cls.fees, ticked_on=datetime.date(2026, 3, 3))
            CodeMapping.objects.create(school=s, provider=prov, native_code="Competent", maps_to="C")
            PdfImportBatch.objects.create(school=s, user=cls.ed, provider=prov, report_format="x",
                                          files=[{"name": "a.pdf"}], rows=[{"unit": "U1"}], summary={"n": 1})
            AttendanceRecord.objects.create(school=s, enrolment=enrol, date=datetime.date(2026, 5, 4), status="Present",
                                            taken_by=cls.ed)
            Flag.objects.create(school=s, entity="students", record_id=student.pk, record_label="A Student",
                                note="Looks wrong", raised_by=cls.fees, resolved_by=cls.ed)
            changelog.record_changes(cls.ed, "update", model="student", object_id=student.pk, summary="edited",
                                     changes=[{"field": "Student email", "old": "", "new": "X"}], reason="test")
        School.objects.filter(pk=s.pk).update(settings={"require_2fa_all": True}, share_bus_numbers=True)
        cls.school.refresh_from_db()

    def make(self, password=PW):
        return backup.make_backup(self.school, password)[0]

    def post(self, data, user=None, password=PW, understood=True, name="x.vetbackup"):
        c = Client()
        c.force_login(user or self.ed)
        body = {"file": SimpleUploadedFile(name, data), "password": password}
        if understood:
            body["understood"] = "on"
        return c.post(reverse("restore"), body)

    def counts(self, school=None):
        c = school_counts(school or self.school)
        c.pop("change log entries", None)
        return c


class RoundTrip(Base):
    def test_the_test_data_covers_every_table(self):
        with use_school(self.school):
            for m in tenant_models():
                self.assertGreater(m._base_manager.filter(school=self.school).count(), 0, m.__name__)

    def test_wipe_then_restore_brings_back_every_table_exactly(self):
        before = exported(self.school)
        data = self.make()
        empty_school(self.school)
        self.assertEqual(self.counts(), {})
        r = self.post(data)
        self.assertContains(r, "Backup restored")
        after = exported(self.school)
        before, after = comparable(before), comparable(after)
        for name, text in before.items():
            if name == "core_auditlog.csv":
                continue
            self.assertEqual(after[name], text, name)
        self.assertEqual(set(after), set(before))

    def test_the_change_log_is_not_doubled_and_gains_one_entry_for_the_restore(self):
        with use_school(self.school):
            before = AuditLog.objects.filter(school=self.school).count()
        data = self.make()
        empty_school(self.school)                 # the change log is kept by an emptying
        self.post(data)
        with use_school(self.school):
            entries = AuditLog.objects.filter(school=self.school)
            self.assertEqual(entries.count(), before + 1)
            self.assertEqual(entries.filter(action="restore").count(), 1)

    def test_the_change_log_comes_back_when_it_was_lost_too(self):
        data = self.make()
        empty_school(self.school)
        with use_school(self.school):
            logged = AuditLog.objects.filter(school=self.school).count()
            AuditLog.objects.filter(school=self.school).delete()
        self.post(data)
        with use_school(self.school):
            self.assertEqual(AuditLog.objects.filter(school=self.school).count(), logged + 1)
            self.assertTrue(AuditLog.objects.filter(school=self.school, summary="edited", reason="test").exists())

    def test_record_numbers_are_kept_and_new_records_continue_after_them(self):
        with use_school(self.school):
            ids = set(Student.objects.filter(school=self.school).values_list("pk", flat=True))
            note = StudentNote.objects.get(school=self.school)
            note_student, flag_ref = note.student_id, Flag.objects.get(school=self.school).record_id
        data = self.make()
        for other in School.objects.exclude(pk=self.school.pk):
            empty_school(other)                   # a rebuilt server holds no one else's records
        empty_school(self.school)
        with connection.cursor() as cur:          # ... and its numbering starts again from 1
            cur.execute("SELECT setval(pg_get_serial_sequence('core_student', 'id'), 1, false)")
        self.post(data)
        with use_school(self.school):
            self.assertEqual(set(Student.objects.filter(school=self.school).values_list("pk", flat=True)), ids)
            self.assertEqual(StudentNote.objects.get(school=self.school).student_id, note_student)
            self.assertEqual(Flag.objects.get(school=self.school).record_id, flag_ref)
            fresh = Student.objects.create(school=self.school, student_number="NEW1", surname="Newman",
                                           first_name="N", year_level="10")
            self.assertGreater(fresh.pk, max(ids))

    def test_settings_and_switched_on_features_come_back(self):
        data = self.make()
        enabled = list(School.objects.get(pk=self.school.pk).enabled_features)
        self.assertTrue(enabled)
        empty_school(self.school)
        School.objects.filter(pk=self.school.pk).update(enabled_features=[], settings={}, share_bus_numbers=False)
        self.post(data)
        back = School.objects.get(pk=self.school.pk)
        self.assertEqual(back.enabled_features, enabled)
        self.assertEqual(back.settings, {"require_2fa_all": True})
        self.assertTrue(back.share_bus_numbers)

    def test_the_done_page_reports_what_came_back(self):
        data = self.make()
        empty_school(self.school)
        r = self.post(data)
        self.assertContains(r, "students")
        self.assertContains(r, "Staff &amp; access")


class Refusals(Base):
    def test_a_school_that_already_has_records_is_refused_and_left_alone(self):
        before = exported(self.school)
        r = self.post(self.make())
        self.assertContains(r, "only be loaded into an empty school")
        self.assertEqual(comparable(exported(self.school)), comparable(before))

    def test_the_page_says_why_when_the_school_is_not_empty_and_shows_the_form_when_it_is(self):
        c = Client()
        c.force_login(self.ed)
        page = c.get(reverse("restore"))
        self.assertContains(page, "already has records")
        self.assertNotContains(page, 'type="file"')
        empty_school(self.school)
        page = c.get(reverse("restore"))
        self.assertContains(page, 'type="file"')

    def test_wrong_password_a_foreign_file_and_a_flipped_byte_change_nothing(self):
        data = self.make()
        empty_school(self.school)
        flipped = bytearray(data)
        flipped[-3] ^= 1
        for bad, password in ((data, "not the password"), (b"hello", PW), (bytes(flipped), PW)):
            r = self.post(bad, password=password)
            self.assertNotContains(r, "Backup restored")
            self.assertEqual(self.counts(), {})

    def test_the_tick_box_and_the_file_are_both_needed(self):
        data = self.make()
        empty_school(self.school)
        self.assertContains(self.post(data, understood=False), "Tick the box")
        c = Client()
        c.force_login(self.ed)
        self.assertContains(c.post(reverse("restore"), {"password": PW, "understood": "on"}), "Choose the backup file")
        self.assertEqual(self.counts(), {})

    def test_only_the_coordinator_can_restore(self):
        data = self.make()
        empty_school(self.school)
        c = Client()
        c.force_login(self.ap)
        self.assertEqual(c.get(reverse("restore")).status_code, 403)
        self.assertEqual(self.post(data, user=self.ap).status_code, 403)
        self.assertEqual(self.counts(), {})

    def test_a_backup_that_does_not_fit_together_is_refused_and_leaves_the_school_empty(self):
        data = self.make()
        empty_school(self.school)

        def break_a_link(files):
            lines = files["core_enrolment.csv"].splitlines()
            head = lines[0].split(",")
            i = head.index("student_id")
            row = lines[1].split(",")
            row[i] = "99999999"
            lines[1] = ",".join(row)
            files["core_enrolment.csv"] = "\n".join(lines) + "\n"
        r = self.post(forge(data, break_a_link))
        self.assertContains(r, "fit together")
        self.assertEqual(self.counts(), {})

    def test_a_newer_backup_with_an_unknown_table_is_refused(self):
        data = self.make()
        empty_school(self.school)

        def add_table(files):
            files["core_hologram.csv"] = "id\n1\n"
            m = json.loads(files["manifest.json"])
            m["files"]["core_hologram.csv"] = {"rows": 1, "sha256": ""}
            files["manifest.json"] = json.dumps(m)
        self.assertContains(self.post(forge(data, add_table)), "newer version")
        self.assertEqual(self.counts(), {})

    def test_a_backup_cannot_be_loaded_into_another_school_that_shares_its_record_numbers(self):
        data = self.make()
        fresh = School.objects.create(name="Fresh College")
        boss = User.objects.create_user("fresh.ed", email="fresh.ed@example.org", role="editor", school=fresh,
                                        password="pw-for-tests-only")
        r = self.post(data, user=boss)
        self.assertContains(r, "fit together")
        self.assertEqual(self.counts(fresh), {})


class People(Base):
    def forge_and_restore(self, edit, delete=()):
        data = forge(self.make(), edit)
        empty_school(self.school)
        for u in delete:
            u.delete()
        return self.post(data)

    def test_missing_staff_come_back_with_no_sign_in_and_the_coordinator_keeps_theirs(self):
        data = self.make()
        empty_school(self.school)
        fees_email = self.fees.email
        self.fees.delete()
        two = TwoFactor.objects.filter(user=self.ed).count()
        r = self.post(data)
        self.assertContains(r, "fees")
        back = User.objects.get(email=fees_email)
        self.assertFalse(back.has_usable_password())
        self.assertEqual((back.role, back.school_id, back.is_superuser, back.is_staff), ("fees", self.school.pk, False, False))
        self.assertEqual(User.objects.filter(email=self.ed.email).count(), 1)
        self.assertEqual(TwoFactor.objects.filter(user=self.ed).count(), two)

    def test_nobody_becomes_an_administrator_whatever_the_file_says(self):
        def promote(files):
            lines = files["core_user.csv"].splitlines()
            head = lines[0].split(",")
            for n, line in enumerate(lines[1:], start=1):
                cells = line.split(",")
                for col in ("is_superuser", "is_staff"):
                    if col in head:
                        cells[head.index(col)] = "True"
                lines[n] = ",".join(cells)
            files["core_user.csv"] = "\n".join(lines) + "\n"
        self.forge_and_restore(promote, delete=[self.fees])
        back = User.objects.get(email=self.fees.email)
        self.assertFalse(back.is_superuser)
        self.assertFalse(back.is_staff)

    def test_an_email_that_belongs_to_another_school_is_not_taken_over_and_their_work_is_kept_unnamed(self):
        email = self.fees.email
        other = School.objects.get(name="Demo College B")
        data = self.make()
        empty_school(self.school)
        self.fees.delete()
        User.objects.create_user("elsewhere", email=email, role="fees", school=other, password="pw-for-tests-only")
        r = self.post(data)
        self.assertContains(r, "already belongs to another account")
        self.assertEqual(User.objects.get(email=email).school_id, other.pk)
        with use_school(self.school):
            flag = Flag.objects.get(school=self.school)
            self.assertIsNone(flag.raised_by)
            self.assertEqual(flag.note, "Looks wrong")


class ResetCommand(Base):
    def run_cmd(self, *args):
        out = io.StringIO()
        call_command("reset_school_data", *args, stdout=out)
        return out.getvalue()

    def test_preview_changes_nothing(self):
        before = self.counts()
        text = self.run_cmd("--school", self.school.name, "--reason", "testing")
        self.assertIn("Preview only", text)
        self.assertEqual(self.counts(), before)

    def test_the_exact_name_is_required(self):
        with self.assertRaises(CommandError):
            self.run_cmd("--school", self.school.name, "--reason", "testing", "--confirm-name", "demo college a", "--yes")
        self.assertTrue(self.counts())

    def test_it_empties_the_records_but_keeps_the_school_people_features_and_log(self):
        people = User.objects.filter(school=self.school).count()
        enabled = School.objects.get(pk=self.school.pk).enabled_features
        with use_school(self.school):
            logged = AuditLog.objects.filter(school=self.school).count()
        self.run_cmd("--school", self.school.name, "--reason", "testing restore", "--confirm-name", self.school.name, "--yes")
        self.assertEqual(self.counts(), {})
        self.assertEqual(User.objects.filter(school=self.school).count(), people)
        self.assertEqual(School.objects.get(pk=self.school.pk).enabled_features, enabled)
        with use_school(self.school):
            self.assertEqual(AuditLog.objects.filter(school=self.school).count(), logged + 1)
            self.assertEqual(AuditLog.objects.get(school=self.school, action="reset").reason, "testing restore")

    def test_other_schools_are_untouched(self):
        other = School.objects.get(name="Demo College B")
        before = self.counts(other)
        self.run_cmd("--school", self.school.name, "--reason", "testing", "--confirm-name", self.school.name, "--yes")
        self.assertEqual(self.counts(other), before)
