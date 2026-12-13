"""Load (or refresh) the shared starter lists of courses, providers and RTOs from core/library_data.py.

It only ever adds and updates the library. It never removes anything, and it never touches what a school has already
copied, because a school's courses are its own."""
from django.core.management.base import BaseCommand

from core.library_data import COURSES, PROVIDERS, RTOS
from core.models import LibraryCourse, LibraryProvider, LibraryRto


def load():
    made = changed = 0
    for code, name in COURSES:
        obj, created = LibraryCourse.objects.get_or_create(code=code, defaults={"name": name})
        if created:
            made += 1
        elif obj.name != name:
            obj.name = name
            obj.save(update_fields=["name"])
            changed += 1
    for name, rto in RTOS:
        obj, created = LibraryRto.objects.get_or_create(name=name, defaults={"rto_code": rto})
        if created:
            made += 1
        elif obj.rto_code != rto:
            obj.rto_code = rto
            obj.save(update_fields=["rto_code"])
            changed += 1
    for name, abbr in PROVIDERS:
        obj, created = LibraryProvider.objects.get_or_create(name=name, defaults={"abbreviation": abbr})
        if created:
            made += 1
        elif obj.abbreviation != abbr:
            obj.abbreviation = abbr
            obj.save(update_fields=["abbreviation"])
            changed += 1
    return made, changed


class Command(BaseCommand):
    help = "Add or update the shared starter lists of courses, providers and RTOs."

    def handle(self, *args, **options):
        made, changed = load()
        self.stdout.write(f"Library loaded: {made} added, {changed} updated.")
