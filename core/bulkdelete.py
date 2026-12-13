"""Delete every record of one kind (all students, all providers, all courses ...) in one go.

Only the VET Coordinator can do it. It shows exactly what would go, including what hangs off those records (deleting
all providers also removes their offerings and the enrolments in them), and needs a reason and a typed word before it
does anything. It always covers the whole school's records of that kind, archived ones included, whatever the list
page was filtered to. The audit log keeps one line saying who did it, when, why and how many."""
from collections import Counter

from django.contrib import messages
from django.db import transaction
from django.db.models.deletion import Collector
from django.shortcuts import redirect, render
from django.urls import reverse

from . import changelog
from .models import ImportChange
from .tenancy import use_school
from .views import _entity, _need_view, needs

WORD = "DELETE"


def _everything(model, school):
    """All of the school's rows of this kind, archived ones too."""
    manager = getattr(model, "everything", None) or model.objects
    return manager.for_school(school)


def impact(model, school):
    """{model: how many rows} that deleting every record of this kind would remove, the records themselves first."""
    qs = _everything(model, school)
    collector = Collector(using=qs.db)
    collector.collect(qs)
    counts = Counter()
    for m, objs in collector.data.items():
        counts[m] += len(objs)
    for fast in collector.fast_deletes:
        counts[fast.model] += fast.count()
    out = [(model, counts.pop(model, 0))]
    out += sorted(((m, n) for m, n in counts.items() if n), key=lambda p: str(p[0]._meta.verbose_name_plural))
    return out


@needs("manage_users")
def delete_all(request, key):
    model, _form, label, _columns, _related = _entity(key)
    _need_view(request.user, key)
    school = request.user.school
    with use_school(school):
        rows = impact(model, school)
        mine = rows[0][1]
        if request.method == "POST":
            reason = request.POST.get("reason", "").strip()
            typed = request.POST.get("confirm", "").strip()
            if not mine:
                messages.error(request, f"There are no {label.lower()} to delete.")
            elif not reason:
                messages.error(request, "Say why you are deleting everything. Nothing was deleted.")
            elif typed != WORD:
                messages.error(request, f"Type {WORD} in capital letters to confirm. Nothing was deleted.")
            else:
                with transaction.atomic():
                    _everything(model, school).delete()
                    ImportChange.objects.for_school(school).filter(model=model.__name__).delete()
                also = ", ".join(f"{n} {m._meta.verbose_name_plural}" for m, n in rows[1:])
                changelog.record_changes(
                    request.user, "delete", model=label, object_id="", reason=reason,
                    summary=f"Deleted all {label.lower()}: {mine}" + (f" (and with them {also})" if also else ""),
                    changes=[])
                messages.success(request, f"Deleted all {mine} {label.lower()}.")
                return redirect("entity_list", key=key)
            return redirect("entity_delete_all", key=key)
    return render(request, "core/bulk_delete.html", {
        "key": key, "label": label, "mine": mine, "word": WORD,
        "also": [(m._meta.verbose_name_plural, n) for m, n in rows[1:]]})
