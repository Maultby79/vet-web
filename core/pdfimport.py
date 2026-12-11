"""Pages for importing results from provider PDFs and for keeping each provider's code mappings."""
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import changelog, pdf_parsers, pdf_results
from .models import CodeMapping, PdfImportBatch, Provider
from .tenancy import use_school
from .views import needs

MAX_FILES = 60
MAPS = dict(CodeMapping.MAPS_TO)


def _providers(school):
    return list(Provider.objects.for_school(school).order_by("name"))


@needs("import_results")
def pdf_upload(request):
    school = request.user.school
    providers = _providers(school)
    if request.method == "POST":
        provider = next((p for p in providers if str(p.pk) == request.POST.get("provider", "")), None)
        fmt = request.POST.get("format", "")
        files = request.FILES.getlist("pdfs")
        if provider is None:
            messages.error(request, "Choose which provider these results are from.")
        elif fmt not in pdf_parsers.FORMATS:
            messages.error(request, "Choose which kind of report these are.")
        elif not files:
            messages.error(request, "Choose at least one PDF.")
        elif len(files) > MAX_FILES:
            messages.error(request, f"Please upload no more than {MAX_FILES} PDFs at a time.")
        else:
            rows, info = [], []
            for f in files:
                entry = {"name": f.name[:120], "ok": False, "error": "", "course": "", "rows": 0}
                try:
                    report = pdf_parsers.read_report(fmt, f.read(pdf_parsers.MAX_BYTES + 1))
                except pdf_parsers.UnrecognisedFormat as exc:
                    entry["error"] = str(exc)
                else:
                    entry.update(ok=True, course=report.course_code, rows=len(report.rows))
                    rows += [{"course": report.course_code, "student_id": r.student_id or "",
                              "student_name": r.student_name, "unit": r.unit_code, "native": r.native_code}
                             for r in report.rows]
                info.append(entry)
            if not rows:
                return render(request, "core/pdf_upload.html", {"providers": providers, "formats": pdf_parsers.FORMATS,
                                                                "files": info, "fmt": fmt, "provider": provider})
            # one waiting preview per school: older ones hold student names, so they are emptied
            PdfImportBatch.objects.for_school(school).filter(status=PdfImportBatch.PREVIEW).update(
                status=PdfImportBatch.CANCELLED, rows=[], files=[])
            batch = PdfImportBatch.objects.create(school=school, user=request.user, provider=provider,
                                                  report_format=fmt, files=info, rows=rows)
            return redirect("pdf_preview", batch_id=batch.pk)
    return render(request, "core/pdf_upload.html", {"providers": providers, "formats": pdf_parsers.FORMATS,
                                                    "files": None, "fmt": "", "provider": None})


def _waiting(request, batch_id):
    return PdfImportBatch.objects.for_school(request.user.school).filter(
        pk=batch_id, status=PdfImportBatch.PREVIEW).select_related("provider").first()


@needs("import_results")
def pdf_preview(request, batch_id):
    school = request.user.school
    batch = _waiting(request, batch_id)
    if batch is None or batch.provider is None:
        messages.error(request, "That import is no longer waiting. Upload the PDFs again.")
        return redirect("pdf_upload")
    if request.method == "POST" and request.POST.get("step") == "mappings":
        _save_mappings(request, batch)
        return redirect("pdf_preview", batch_id=batch.pk)
    if request.method == "POST" and request.POST.get("step") == "confirm":
        added, changed = pdf_results.apply(request.user, school, batch.provider, batch.rows)
        batch.status, batch.summary = PdfImportBatch.APPLIED, {"added": added, "changed": changed}
        batch.rows = []
        batch.save(update_fields=["status", "summary", "rows"])
        messages.success(request, f"Imported: {added} unit{'s' if added != 1 else ''} added, "
                                  f"{changed} result{'s' if changed != 1 else ''} changed.")
        return redirect("pdf_upload")
    plan = pdf_results.classify(school, batch.provider, batch.rows)
    flagged = {}
    for label, why in plan["flagged"]:
        flagged.setdefault(why, []).append(label)
    grouped = sorted(((why, labels) for why, labels in flagged.items()), key=lambda x: -len(x[1]))
    return render(request, "core/pdf_preview.html", {
        "batch": batch, "plan": plan, "grouped": grouped, "maps": CodeMapping.MAPS_TO,
        "unmapped": sorted(plan["unmapped"].items(), key=lambda x: (-x[1], x[0].lower())),
        "format_name": pdf_parsers.FORMATS.get(batch.report_format, ("", None))[0],
        "ok_files": [f for f in batch.files if f["ok"]], "bad_files": [f for f in batch.files if not f["ok"]],
        "nothing": not (plan["add"] or plan["change"])})


def _save_mappings(request, batch):
    school, provider = request.user.school, batch.provider
    made = []
    with transaction.atomic(), use_school(school):
        have = {pdf_results.norm(m.native_code) for m in CodeMapping.objects.for_school(school).filter(provider=provider)}
        wanted = {pdf_results.norm(r["native"]): r["native"] for r in batch.rows}
        for i, native in enumerate(request.POST.getlist("native")):
            choice = request.POST.getlist("maps_to")[i] if i < len(request.POST.getlist("maps_to")) else "skip"
            key = pdf_results.norm(native)
            if choice == "skip" or choice not in MAPS or key not in wanted or key in have:
                continue
            m = CodeMapping.objects.create(school=school, provider=provider, native_code=wanted[key][:60], maps_to=choice)
            have.add(key)
            made.append(f"{m.native_code} -> {choice or 'blank'}")
        if made:
            changelog.record_changes(request.user, "create", model="code mapping", object_id=provider.pk,
                                     summary=f"{provider.name}: {len(made)} mapping{'s' if len(made) != 1 else ''} added",
                                     changes=[{"field": m, "old": "", "new": "added"} for m in made])
    messages.success(request, f"{len(made)} mapping{'s' if len(made) != 1 else ''} saved." if made
                     else "No mappings were chosen.")


@needs("import_results")
@require_POST
def pdf_cancel(request, batch_id):
    batch = _waiting(request, batch_id)
    if batch:
        batch.status, batch.rows, batch.files = PdfImportBatch.CANCELLED, [], []
        batch.save(update_fields=["status", "rows", "files"])
        messages.success(request, "Cancelled. Nothing was changed.")
    return redirect("pdf_upload")


# ------------------------------------------------------------------------------------------ code mappings

def _clean_native(text):
    return " ".join((text or "").split())[:60]


@needs("import_results")
def mappings(request):
    school = request.user.school
    error = ""
    if request.method == "POST":
        provider = Provider.objects.for_school(school).filter(pk=request.POST.get("provider", "0") or 0).first() \
            if request.POST.get("provider", "").isdigit() else None
        native, maps_to = _clean_native(request.POST.get("native_code")), request.POST.get("maps_to", "")
        if provider is None:
            error = "Choose a provider."
        elif not native:
            error = "Type the provider's word."
        elif maps_to not in MAPS:
            error = "Choose what it means."
        elif any(pdf_results.norm(m.native_code) == pdf_results.norm(native)
                 for m in CodeMapping.objects.for_school(school).filter(provider=provider)):
            error = f"{provider.name} already has a meaning for '{native}'. Change that one instead."
        else:
            m = CodeMapping.objects.create(school=school, provider=provider, native_code=native, maps_to=maps_to)
            changelog.record(request.user, "create", m, reason="")
            messages.success(request, f"Added: {provider.name} - {native} means {maps_to or 'blank'}.")
            return redirect("code_mappings")
    rows = list(CodeMapping.objects.for_school(school).select_related("provider"))
    groups = {}
    for m in rows:
        groups.setdefault(m.provider.name, []).append(m)
    return render(request, "core/code_mappings.html", {
        "groups": sorted(groups.items(), key=lambda g: g[0].lower()), "providers": _providers(school),
        "maps": CodeMapping.MAPS_TO, "error": error, "posted": request.POST if error else {}})


@needs("import_results")
@require_POST
def mapping_edit(request, pk):
    m = get_object_or_404(CodeMapping.objects.for_school(request.user.school).select_related("provider"), pk=pk)
    reason, maps_to = request.POST.get("reason", "").strip(), request.POST.get("maps_to", "")
    if maps_to not in MAPS:
        messages.error(request, "Choose what it means. Nothing was changed.")
    elif not reason:
        messages.error(request, "Say why you are changing it. Nothing was changed.")
    elif maps_to != m.maps_to:
        before = changelog.snapshot(m)
        m.maps_to = maps_to
        m.save(update_fields=["maps_to"])
        changelog.record(request.user, "update", m, before=before, reason=reason[:300])
        messages.success(request, "Changed. It applies to the next import, not to results already saved.")
    return redirect("code_mappings")


@needs("import_results")
@require_POST
def mapping_delete(request, pk):
    m = get_object_or_404(CodeMapping.objects.for_school(request.user.school).select_related("provider"), pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Say why you are deleting it. Nothing was deleted.")
    else:
        changelog.record(request.user, "delete", m, before=changelog.snapshot(m), reason=reason[:300])
        m.delete()
        messages.success(request, "Deleted.")
    return redirect("code_mappings")
