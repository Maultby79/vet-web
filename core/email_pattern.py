"""Filling in missing student email addresses from the school's own pattern (modelled on the desktop app's Phase 47).

Schools' patterns differ, so the pattern is a setting. Saint Ignatius' is surname + first initial + finishing year:
jenningsm28@ignatius.vic.edu.au. Placeholders:
    {surname}  surname, letters only, lower case (cut to N letters if the school sets that)
    {first}    first name, letters only          {initial}  first letter of the first name
    {yy}       finishing year, 2 digits (Year 12 in 2027 -> 27)      {yyyy}  finishing year, 4 digits
    {id}       the student number
The cases a pattern is known to get wrong are flagged rather than guessed at: hyphenated or two-part surnames (the school
kept one part, not consistently), two students the pattern would give the SAME address (the school adds a letter), and no
year level. Only students with NO student email are filled: an address already on file is never replaced."""
import datetime
import re
from collections import Counter

from django.contrib import messages
from django.shortcuts import redirect, render

from . import changelog, school_settings
from .models import Student
from .tenancy import use_school
from .views import needs

PLACEHOLDERS = ("{surname}", "{first}", "{initial}", "{yy}", "{yyyy}", "{id}")
MAX_ROWS = 2000


def _letters(text):
    return re.sub(r"[^a-z]", "", str(text or "").lower())


def default_school_year(today=None):
    """Year levels are usually set up for NEXT year from November on."""
    today = today or datetime.date.today()
    return today.year + 1 if today.month >= 11 else today.year


def guess_domain(students):
    """The most common domain among student emails already on file."""
    domains = Counter(s.student_email.split("@", 1)[1].lower() for s in students if "@" in (s.student_email or ""))
    return domains.most_common(1)[0][0] if domains else "yourschool.vic.edu.au"


def finishing_year(year_level, school_year):
    try:
        return school_year + 12 - int(str(year_level).strip().lower().replace("year", "").strip())
    except (TypeError, ValueError):
        return None


def make_email(student, pattern, school_year, max_surname=0):
    fy = finishing_year(student.year_level, school_year)
    surname, first = _letters(student.surname), _letters(student.first_name)
    if fy is None or not surname or not pattern:
        return None
    if max_surname:
        surname = surname[:max_surname]
    return (pattern.replace("{surname}", surname).replace("{first}", first).replace("{initial}", first[:1])
            .replace("{yyyy}", f"{fy}").replace("{yy}", f"{fy % 100:02d}")
            .replace("{id}", student.student_number or "").lower())


def valid_pattern(pattern):
    """A usable pattern has exactly one '@' with something before it and a dotted domain after it, no spaces."""
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", pattern or ""))


def suggest(students, pattern, school_year, max_surname=0):
    """[(student, email, flag)] for every student without an email, flagged where the pattern is known to slip."""
    taken = Counter(s.student_email.strip().lower() for s in students if (s.student_email or "").strip())
    out = []
    for s in students:
        if (s.student_email or "").strip():
            continue
        email = make_email(s, pattern, school_year, max_surname)
        if not email:
            out.append([s, "", "No year level - can't work out the finishing year"])
            continue
        flag = "Hyphenated or two-part surname - the school may use only one part" if re.search(r"[-'\s]", s.surname.strip()) else ""
        out.append([s, email, flag])
    counts = Counter(email for _s, email, _f in out if email)
    for row in out:
        if row[1] and (counts[row[1]] > 1 or taken[row[1]]):
            row[2] = "Same address as another student - the school usually adds a letter"
    out.sort(key=lambda r: (r[0].surname.lower(), r[0].first_name.lower()))
    return out


def accuracy(students, pattern, school_year, max_surname=0):
    """How the pattern does against addresses already on file: (matches, compared, [what it got wrong])."""
    matches, total, misses = 0, 0, []
    for s in students:
        real = (s.student_email or "").strip().lower()
        guess = make_email(s, pattern, school_year, max_surname) if real else None
        if guess is None:
            continue
        total += 1
        if guess == real:
            matches += 1
        else:
            misses.append(f"{s.surname}, {s.first_name}: {real} (pattern gives {guess})")
    return matches, total, misses


def _students(school):
    with use_school(school):
        return list(Student.objects.for_school(school))


def _year(text):
    return int(text) if str(text).isdigit() and 2000 <= int(text) <= 2100 else default_school_year()


@needs("fill_emails")
def fill_emails(request):
    user, school = request.user, request.user.school
    saved = school_settings.get(school)
    students = _students(school)
    source = request.POST if request.method == "POST" else request.GET
    pattern = (source.get("pattern") if "pattern" in source else saved["email_pattern"]).strip()
    pattern = pattern or "{surname}{initial}{yy}@" + guess_domain(students)
    max_surname = int(source["max_surname"]) if str(source.get("max_surname", "")).isdigit() and int(source["max_surname"]) <= 30 \
        else saved["email_pattern_max_surname"]
    year = _year(source.get("year", ""))
    error = ""
    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()[:300]
        if not valid_pattern(pattern):
            error = "That doesn't look like an email pattern. It needs one @ and a domain, for example {surname}{initial}{yy}@school.vic.edu.au."
        elif not reason:
            error = "Say why you are doing this (it is kept in the change log)."
        elif request.POST.get("step") == "pattern":
            old = {"email_pattern": saved["email_pattern"], "email_pattern_max_surname": saved["email_pattern_max_surname"]}
            new = {"email_pattern": pattern, "email_pattern_max_surname": max_surname}
            changes = [{"field": k, "old": old[k], "new": v} for k, v in new.items() if old[k] != v]
            if changes:
                school_settings.save(school, new)
                changelog.record_changes(user, "update", model="email pattern", object_id=school.pk,
                                         summary="Student email pattern changed", changes=changes, reason=reason)
            messages.success(request, "Pattern saved." if changes else "Nothing was different.")
            return redirect("fill_emails")
        else:
            chosen = request.POST.getlist("fill")
            made = _apply(user, school, students, chosen, request.POST, reason)
            messages.success(request, f"{made} email address{'es' if made != 1 else ''} filled in.")
            return redirect("fill_emails")
    rows = suggest(students, pattern, year, max_surname)
    shown = rows[:MAX_ROWS]
    matches, compared, misses = accuracy(students, pattern, year, max_surname)
    return render(request, "core/fill_emails.html", {
        "rows": [{"s": s, "email": email, "flag": flag} for s, email, flag in shown], "more": max(0, len(rows) - len(shown)),
        "pattern": pattern, "max_surname": max_surname, "year": year, "error": error, "placeholders": PLACEHOLDERS,
        "matches": matches, "compared": compared, "misses": misses[:10], "more_misses": max(0, len(misses) - 10),
        "pct": round(100 * matches / compared) if compared else None, "have": sum(1 for s in students if s.student_email.strip()),
        "total": len(students), "saved": saved["email_pattern"]})


def _apply(user, school, students, chosen_ids, post, reason):
    """Save the chosen addresses, only into students who still have none. Returns how many."""
    by_id = {str(s.pk): s for s in students}
    taken = {s.student_email.strip().lower() for s in students if s.student_email.strip()}
    changes, made = [], 0
    with use_school(school):
        for sid in chosen_ids:
            s = by_id.get(sid)
            email = " ".join(post.get(f"email_{sid}", "").split()).lower()
            if s is None or s.student_email.strip() or not valid_pattern(email) or email in taken or len(email) > 254:
                continue
            Student.objects.for_school(school).filter(pk=s.pk, student_email="").update(student_email=email)
            taken.add(email)
            changes.append({"field": f"{s.surname}, {s.first_name} ({s.student_number})", "old": "", "new": email})
            made += 1
        if made:
            changelog.record_changes(user, "update", model="student", object_id="", summary=f"Filled in {made} student email addresses",
                                     changes=changes, reason=reason)
    return made
