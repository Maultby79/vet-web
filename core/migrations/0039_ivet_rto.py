from django.db import migrations


def load_rto(apps, schema_editor):
    """iVET is an RTO (the school is the provider that delivers its course under auspice), so it moves from the
    shared provider list to the shared RTO list. Providers a school has already ticked are that school's own rows
    and are left alone."""
    LibraryRto = apps.get_model("core", "LibraryRto")
    LibraryRto.objects.get_or_create(name="iVET", defaults={"rto_code": ""})
    apps.get_model("core", "LibraryProvider").objects.filter(name="iVET").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0038_branding"),
    ]

    operations = [
        migrations.RunPython(load_rto, migrations.RunPython.noop),
    ]
