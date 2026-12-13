from django.db import migrations

TABLES = ["core_rolesetting"]

forward, backward = [], []
for t in TABLES:
    forward += [
        f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;",
        f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY;",
        f"CREATE POLICY tenant_isolation ON {t} USING (school_id = core_current_school()) "
        f"WITH CHECK (school_id = core_current_school());",
    ]
    backward += [
        f"DROP POLICY IF EXISTS tenant_isolation ON {t};",
        f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY;",
        f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY;",
    ]


class Migration(migrations.Migration):
    dependencies = [("core", "0012_role_settings_and_enabled_features")]
    operations = [migrations.RunSQL(sql=forward, reverse_sql=backward[::-1])]
