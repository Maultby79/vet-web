from django.db import migrations


def load_providers(apps, schema_editor):
    from core.library_data import PROVIDERS
    Provider = apps.get_model("core", "LibraryProvider")
    for name, abbr in PROVIDERS:
        Provider.objects.get_or_create(name=name, defaults={"abbreviation": abbr})


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0036_library_provider"),
    ]

    operations = [
        migrations.RunPython(load_providers, migrations.RunPython.noop),
    ]
