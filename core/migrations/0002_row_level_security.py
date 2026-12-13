from django.db import migrations

TABLES = ["core_provider", "core_course", "core_campus", "core_courseoffering",
          "core_student", "core_enrolment", "core_auditlog"]

FUNCTION = """
CREATE OR REPLACE FUNCTION core_current_school() RETURNS bigint
LANGUAGE sql STABLE AS $$ SELECT NULLIF(current_setting('app.school_id', true), '')::bigint $$;
"""

forward = [FUNCTION]
backward = []
for t in TABLES:
    forward += [
        f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;",
        # FORCE: the table owner (our app's own login) is subject to the policy too.
        f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY;",
        f"CREATE POLICY tenant_isolation ON {t} USING (school_id = core_current_school()) "
        f"WITH CHECK (school_id = core_current_school());",
    ]
    backward += [
        f"DROP POLICY IF EXISTS tenant_isolation ON {t};",
        f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY;",
        f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY;",
    ]
backward.append("DROP FUNCTION IF EXISTS core_current_school();")


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [migrations.RunSQL(sql=forward, reverse_sql=backward)]
