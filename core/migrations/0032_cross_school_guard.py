"""A database-level guard: every school-owned row that points at another school-owned row (an enrolment at its
student, a result at its unit ...) or at a login (who raised a flag, who made a note ...) must point at one of THE
SAME SCHOOL. Postgres' own foreign-key checks ignore row-level security, so without this a bug in application code
could link one school's record to another's by id. Checked inside the same statement, so the wrong write is refused,
not repaired later."""
from django.db import migrations

# (table, column, target table). Generated from the models; core/test_cross_school_guard.py fails if a new
# school-owned foreign key is added without being listed here.
LINKS = [
    ("core_attendancerecord", "enrolment_id", "core_enrolment"),
    ("core_campus", "provider_id", "core_provider"),
    ("core_codemapping", "provider_id", "core_provider"),
    ("core_courseoffering", "course_id", "core_course"),
    ("core_courseoffering", "provider_id", "core_provider"),
    ("core_courseoffering", "campus_id", "core_campus"),
    ("core_enrolment", "student_id", "core_student"),
    ("core_enrolment", "offering_id", "core_courseoffering"),
    ("core_feestick", "enrolment_id", "core_enrolment"),
    ("core_importchange", "batch_id", "core_importbatch"),
    ("core_pdfimportbatch", "provider_id", "core_provider"),
    ("core_studentnote", "student_id", "core_student"),
    ("core_studentnote", "provider_id", "core_provider"),
    ("core_unit", "offering_id", "core_courseoffering"),
    ("core_unitresult", "enrolment_id", "core_enrolment"),
    ("core_unitresult", "unit_id", "core_unit"),
    # who did it: the login must belong to the same school
    ("core_attendancerecord", "taken_by_id", "core_user"),
    ("core_feestick", "ticked_by_id", "core_user"),
    ("core_flag", "raised_by_id", "core_user"),
    ("core_flag", "resolved_by_id", "core_user"),
    ("core_importbatch", "user_id", "core_user"),
    ("core_pdfimportbatch", "user_id", "core_user"),
    ("core_studentnote", "created_by_id", "core_user"),
]

FUNCTION = """
CREATE OR REPLACE FUNCTION core_check_same_school() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    pointed text;
    owner bigint;
BEGIN
    pointed := to_jsonb(NEW) ->> TG_ARGV[1];
    IF pointed IS NULL THEN
        RETURN NEW;
    END IF;
    EXECUTE format('SELECT school_id FROM %I WHERE id = $1', TG_ARGV[0]) INTO owner USING pointed::bigint;
    IF owner IS DISTINCT FROM NEW.school_id THEN
        RAISE EXCEPTION 'Cross-school link refused: %.% points at a record of another school',
            TG_TABLE_NAME, TG_ARGV[1] USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
"""

forward, backward = [FUNCTION], []
for table, col, target in LINKS:
    name = f"core_guard_{table.removeprefix('core_')}_{col}"
    forward += [
        f"CREATE TRIGGER {name}_ins BEFORE INSERT ON {table} FOR EACH ROW "
        f"WHEN (NEW.{col} IS NOT NULL) EXECUTE FUNCTION core_check_same_school('{target}', '{col}');",
        f"CREATE TRIGGER {name}_upd BEFORE UPDATE OF {col} ON {table} FOR EACH ROW "
        f"WHEN (NEW.{col} IS NOT NULL AND OLD.{col} IS DISTINCT FROM NEW.{col}) "
        f"EXECUTE FUNCTION core_check_same_school('{target}', '{col}');",
    ]
    backward += [f"DROP TRIGGER IF EXISTS {name}_ins ON {table};", f"DROP TRIGGER IF EXISTS {name}_upd ON {table};"]
backward.append("DROP FUNCTION IF EXISTS core_check_same_school();")


class Migration(migrations.Migration):
    dependencies = [("core", "0031_adminaccesslog_append_only")]
    operations = [migrations.RunSQL(sql=forward, reverse_sql=backward)]
