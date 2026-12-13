from django.db import migrations

FORWARD = [
    """CREATE OR REPLACE FUNCTION core_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'This record is append-only: rows cannot be changed or removed.';
    END $$;""",
    "CREATE TRIGGER adminaccesslog_append_only BEFORE UPDATE OR DELETE ON core_adminaccesslog "
    "FOR EACH ROW EXECUTE FUNCTION core_refuse_change();",
    "CREATE TRIGGER adminaccesslog_no_truncate BEFORE TRUNCATE ON core_adminaccesslog "
    "FOR EACH STATEMENT EXECUTE FUNCTION core_refuse_change();",
]
BACKWARD = [
    "DROP TRIGGER IF EXISTS adminaccesslog_no_truncate ON core_adminaccesslog;",
    "DROP TRIGGER IF EXISTS adminaccesslog_append_only ON core_adminaccesslog;",
    "DROP FUNCTION IF EXISTS core_refuse_change();",
]


class Migration(migrations.Migration):
    dependencies = [("core", "0030_adminaccesslog")]
    operations = [migrations.RunSQL(sql=FORWARD, reverse_sql=BACKWARD)]
